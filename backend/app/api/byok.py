from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field, SecretStr

from app.core.auth import AuthenticatedKey, GatewayKeyDep
from app.core.errors import GatewayError
from app.services.byok import ByokService
from app.services.model_catalog import PROVIDERS, PricingPolicy

router = APIRouter(prefix="/v1/byok", tags=["byok"])


class ConnectRequest(BaseModel):
    api_key: SecretStr = Field(min_length=1, max_length=4096)


class PolicyRequest(BaseModel):
    pricing_policy: PricingPolicy


class ProviderStatus(BaseModel):
    provider: str
    connected: bool
    model_count: int | None = None
    error: str | None = None


class ByokStatus(BaseModel):
    pricing_policy: PricingPolicy
    providers: list[ProviderStatus]


def require_byok(request: Request, key: AuthenticatedKey) -> ByokService:
    if not key.byok:
        raise GatewayError(
            "This client key uses shared server credentials. Create a BYOK key first.",
            status_code=403,
            error_type="permission_error",
            code="not_byok",
        )
    svc: ByokService | None = getattr(request.app.state, "byok_service", None)
    if svc is None:
        raise GatewayError(
            "BYOK is disabled: configure BYOK_ENCRYPTION_KEY",
            status_code=503,
            error_type="service_unavailable",
            code="byok_disabled",
        )
    return svc


@router.get("/providers", response_model=ByokStatus)
async def status(request: Request, key: GatewayKeyDep) -> ByokStatus:
    svc = require_byok(request, key)
    profile = await svc.read(key.id)
    # Status is cheap; model discovery happens on /models or explicit refresh.
    return ByokStatus(
        pricing_policy=profile.policy,
        providers=[
            ProviderStatus(provider=p, connected=p in profile.credentials)
            for p in PROVIDERS
            if p in svc.config.providers
        ],
    )


@router.post("/refresh", response_model=ByokStatus)
async def refresh(request: Request, key: GatewayKeyDep) -> ByokStatus:
    svc = require_byok(request, key)
    profile = await svc.read(key.id)
    results = await svc.catalog.discover(str(key.id), profile.credentials, refresh=True)
    by_provider = dict(zip(profile.credentials.keys(), results, strict=True))
    return ByokStatus(
        pricing_policy=profile.policy,
        providers=[
            ProviderStatus(
                provider=p,
                connected=p in profile.credentials,
                model_count=len(by_provider[p].models) if p in by_provider else None,
                error=by_provider[p].error if p in by_provider else None,
            )
            for p in PROVIDERS
            if p in svc.config.providers
        ],
    )


@router.put("/providers/{provider}", response_model=ProviderStatus)
async def connect(
    provider: Literal["groq", "gemini", "openrouter"],
    body: ConnectRequest,
    request: Request,
    key: GatewayKeyDep,
) -> ProviderStatus:
    svc = require_byok(request, key)
    count = await svc.connect(key.id, provider, body.api_key.get_secret_value().strip())
    return ProviderStatus(provider=provider, connected=True, model_count=count)


@router.delete("/providers/{provider}", response_model=ProviderStatus)
async def disconnect(
    provider: Literal["groq", "gemini", "openrouter"],
    request: Request,
    key: GatewayKeyDep,
) -> ProviderStatus:
    svc = require_byok(request, key)
    await svc.disconnect(key.id, provider)
    return ProviderStatus(provider=provider, connected=False)


@router.put("/policy", response_model=PolicyRequest)
async def set_policy(
    body: PolicyRequest,
    request: Request,
    key: GatewayKeyDep,
) -> PolicyRequest:
    svc = require_byok(request, key)
    await svc.set_policy(key.id, body.pricing_policy)
    return body
