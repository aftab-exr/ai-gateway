"""Encrypted key-scoped storage. BYOK never inherits the server environment keys."""

import hashlib
import json
import uuid
from dataclasses import dataclass
from typing import cast

import httpx
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import GatewayConfig
from app.core.errors import GatewayError
from app.db.models import ByokProfile, GatewayKey, ProviderCredential
from app.providers.base import Provider
from app.providers.registry import build_provider_registry
from app.schemas.openai import ChatCompletionRequest
from app.services.fallback import CircuitBreakerHook
from app.services.model_catalog import (
    BYOK_ALIASES,
    PROVIDERS,
    DiscoveredModel,
    ModelCatalog,
    PricingPolicy,
    model_not_available,
    policy_allows,
    request_budget,
    resolve_alias,
)
from app.services.router import RouteTarget


@dataclass
class Profile:
    policy: PricingPolicy
    credentials: dict[str, str]


class ScopedBreaker:
    """Namespace circuit state by credential and key; never cross tenant boundaries."""

    def __init__(
        self,
        breaker: CircuitBreakerHook,
        scope: str,
        credentials: dict[str, str],
    ) -> None:
        self.breaker = breaker
        self.scope = scope
        self.fingerprints = {
            name: hashlib.sha256(secret.encode()).hexdigest()[:24]
            for name, secret in credentials.items()
        }

    def name(self, provider: str) -> str:
        return f"byok:{self.scope}:{provider}:{self.fingerprints[provider]}"

    async def is_open(self, provider: str) -> bool:
        return await self.breaker.is_open(self.name(provider))

    async def record_success(self, provider: str) -> None:
        await self.breaker.record_success(self.name(provider))

    async def record_failure(
        self,
        provider: str,
        *,
        retry_after_seconds: int | None = None,
    ) -> None:
        await self.breaker.record_failure(
            self.name(provider),
            retry_after_seconds=retry_after_seconds,
        )


class ByokService:
    def __init__(
        self,
        factory: async_sessionmaker[AsyncSession],
        config: GatewayConfig,
        http: httpx.AsyncClient,
        encryption_key: str,
        *,
        cache_seconds: int = 300,
        metadata_enabled: bool = True,
    ) -> None:
        self.factory = factory
        self.cipher = Fernet(encryption_key.encode())
        self.config = config
        self.http = http
        self.catalog = ModelCatalog(config, http, cache_seconds, metadata_enabled=metadata_enabled)

    def _encrypt(self, key_id: uuid.UUID, provider: str, secret: str) -> str:
        data = json.dumps([str(key_id), provider, secret]).encode()
        return self.cipher.encrypt(data).decode()

    def _decrypt(self, row: ProviderCredential) -> str:
        try:
            key_id, provider, key = json.loads(self.cipher.decrypt(row.ciphertext.encode()))
            if key_id != str(row.key_id) or provider != row.provider or not isinstance(key, str):
                raise ValueError("Credential scope mismatch")
            return key
        except (InvalidToken, TypeError, ValueError) as exc:
            raise GatewayError(
                "Provider credential cannot be decrypted. Check the encryption key.",
                status_code=503,
                error_type="service_unavailable",
                code="byok_decryption_error",
            ) from exc

    async def read(self, key_id: uuid.UUID) -> Profile:
        async with self.factory() as session:
            profile = await session.get(ByokProfile, key_id)
            if profile is None:
                raise GatewayError(
                    "This client key is not a BYOK key.",
                    status_code=403,
                    error_type="permission_error",
                    code="not_byok",
                )
            rows = (
                await session.scalars(
                    select(ProviderCredential).where(ProviderCredential.key_id == key_id)
                )
            ).all()
            return Profile(
                cast(PricingPolicy, profile.pricing_policy),
                {
                    row.provider: self._decrypt(row)
                    for row in rows
                    if row.provider in PROVIDERS and row.provider in self.config.providers
                },
            )

    def _check_provider(self, provider: str) -> None:
        if provider not in PROVIDERS or provider not in self.config.providers:
            raise GatewayError(
                "Unsupported BYOK provider",
                status_code=400,
                error_type="invalid_request_error",
                code="unsupported_provider",
            )

    async def connect(self, key_id: uuid.UUID, provider: str, secret: str) -> int:
        self._check_provider(provider)
        if not secret:
            raise GatewayError(
                "Provider API key must not be empty",
                status_code=400,
                error_type="invalid_request_error",
                code="empty_provider_key",
            )
        await self.read(key_id)
        result = await self.catalog.fetch(
            str(key_id),
            provider,
            secret,
            refresh=True,
            validate=True,
        )
        if result.error:
            raise GatewayError(
                result.error,
                status_code=400,
                error_type="invalid_request_error",
                code="provider_validation_failed",
            )
        async with self.factory() as session:
            key = await session.get(GatewayKey, key_id)
            if key is None or key.revoked_at is not None:
                raise GatewayError(
                    "Key has been revoked",
                    status_code=401,
                    error_type="authentication_error",
                    code="invalid_api_key",
                )
            row = await session.get(ProviderCredential, (key_id, provider))
            if row is None:
                session.add(
                    ProviderCredential(
                        key_id=key_id,
                        provider=provider,
                        ciphertext=self._encrypt(key_id, provider, secret),
                    )
                )
            else:
                row.ciphertext = self._encrypt(key_id, provider, secret)
            await session.commit()
        return len(result.models)

    async def disconnect(self, key_id: uuid.UUID, provider: str) -> None:
        self._check_provider(provider)
        async with self.factory() as session:
            row = await session.get(ProviderCredential, (key_id, provider))
            if row:
                await session.delete(row)
                await session.commit()
        self.catalog.invalidate(str(key_id), provider)

    async def set_policy(self, key_id: uuid.UUID, policy: PricingPolicy) -> None:
        async with self.factory() as session:
            profile = await session.get(ByokProfile, key_id)
            if profile is None:
                raise model_not_available()
            profile.pricing_policy = policy
            await session.commit()

    async def models(
        self,
        key_id: uuid.UUID,
        profile: Profile,
        *,
        refresh: bool = False,
    ) -> list[DiscoveredModel]:
        results = await self.catalog.discover(str(key_id), profile.credentials, refresh=refresh)
        return [model for res in results for model in res.models]

    def registry(self, profile: Profile) -> dict[str, Provider]:
        # Explicit override mapping is exclusive, including when empty.
        return build_provider_registry(
            self.config,
            None,
            self.http,
            credentials=profile.credentials,
        )

    async def resolve(
        self,
        key_id: uuid.UUID,
        profile: Profile,
        body: ChatCompletionRequest,
    ) -> list[RouteTarget]:
        models = await self.models(key_id, profile)
        if body.model in self.config.aliases or body.model in BYOK_ALIASES:
            vision = any(
                isinstance(m.content, list)
                and any(part.get("type") == "image_url" for part in m.content)
                for m in body.messages
            )
            selected = resolve_alias(
                self.config,
                body.model,
                models,
                profile.policy,
                tools=bool(body.tools),
                vision=vision,
                budget=request_budget(body),
            )
        else:
            selected = [
                m for m in models if m.id == body.model and policy_allows(m, profile.policy)
            ]
        if not selected:
            raise model_not_available()
        registry = self.registry(profile)
        return [
            RouteTarget(
                provider_name=m.provider,
                provider=registry[m.provider],
                model=m.model,
                timeout_seconds=self.config.providers[m.provider].timeout_seconds,
            )
            for m in selected
            if m.provider in registry
        ]
