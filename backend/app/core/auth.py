import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Protocol

from fastapi import Depends, Header, Request
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.errors import GatewayError
from app.core.ratelimit import RateLimiter
from app.core.security import constant_time_equals, generate_gateway_key, hash_api_key
from app.db.models import ByokProfile, GatewayKey, ProviderCredential


@dataclass(frozen=True)
class AuthenticatedKey:
    id: uuid.UUID
    name: str
    key_prefix: str
    rpm_limit: int
    daily_limit: int
    created_at: datetime
    revoked_at: datetime | None
    last_used_at: datetime | None
    byok: bool = False


class GatewayKeyStore(Protocol):
    async def create_key(
        self,
        *,
        name: str,
        rpm_limit: int,
        daily_limit: int,
        byok: bool = False,
    ) -> tuple[AuthenticatedKey, str]: ...

    async def list_keys(self) -> list[AuthenticatedKey]: ...

    async def revoke_key(self, key_id: uuid.UUID) -> AuthenticatedKey | None: ...

    async def get_by_raw_key(self, raw_key: str) -> AuthenticatedKey | None: ...

    async def touch_last_used(self, key_id: uuid.UUID) -> None: ...


class SqlAlchemyGatewayKeyStore:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self.session_factory = session_factory

    @staticmethod
    def _to_record(row: GatewayKey, byok: bool = False) -> AuthenticatedKey:
        return AuthenticatedKey(
            id=row.id,
            name=row.name,
            key_prefix=row.key_prefix,
            rpm_limit=row.rpm_limit,
            daily_limit=row.daily_limit,
            created_at=row.created_at,
            revoked_at=row.revoked_at,
            last_used_at=row.last_used_at,
            byok=byok,
        )

    async def create_key(
        self,
        *,
        name: str,
        rpm_limit: int,
        daily_limit: int,
        byok: bool = False,
    ) -> tuple[AuthenticatedKey, str]:
        generated = generate_gateway_key()
        row = GatewayKey(
            name=name,
            key_prefix=generated.key_prefix,
            key_hash=generated.key_hash,
            rpm_limit=rpm_limit,
            daily_limit=daily_limit,
        )
        async with self.session_factory() as session:
            session.add(row)
            await session.flush()
            if byok:
                session.add(ByokProfile(key_id=row.id))
            await session.commit()
            await session.refresh(row)
        return self._to_record(row, byok), generated.raw_key

    async def list_keys(self) -> list[AuthenticatedKey]:
        async with self.session_factory() as session:
            stmt = select(GatewayKey).order_by(GatewayKey.created_at.desc())
            rows = (await session.scalars(stmt)).all()
            isolated = set((await session.scalars(select(ByokProfile.key_id))).all())
        return [self._to_record(r, r.id in isolated) for r in rows]

    async def revoke_key(self, key_id: uuid.UUID) -> AuthenticatedKey | None:
        async with self.session_factory() as session:
            row = await session.get(GatewayKey, key_id)
            if row is None:
                return None
            profile = await session.get(ByokProfile, key_id)
            if row.revoked_at is None:
                row.revoked_at = datetime.now(UTC)
                await session.execute(
                    delete(ProviderCredential).where(ProviderCredential.key_id == key_id)
                )
                await session.commit()
                await session.refresh(row)
            return self._to_record(row, profile is not None)

    async def get_by_raw_key(self, raw_key: str) -> AuthenticatedKey | None:
        candidate_hash = hash_api_key(raw_key)
        async with self.session_factory() as session:
            stmt = select(GatewayKey).where(GatewayKey.key_hash == candidate_hash)
            row = await session.scalar(stmt)
            if row is None:
                return None
            if not constant_time_equals(row.key_hash, candidate_hash):
                return None
            profile = await session.get(ByokProfile, row.id)
            return self._to_record(row, profile is not None)

    async def touch_last_used(self, key_id: uuid.UUID) -> None:
        async with self.session_factory() as session:
            stmt = (
                update(GatewayKey)
                .where(GatewayKey.id == key_id)
                .values(last_used_at=datetime.now(UTC))
            )
            await session.execute(stmt)
            await session.commit()


def get_key_store(request: Request) -> GatewayKeyStore:
    store: GatewayKeyStore = request.app.state.key_store
    return store


KeyStoreDep = Annotated[GatewayKeyStore, Depends(get_key_store)]


async def require_admin_token(
    request: Request,
    x_admin_token: Annotated[str | None, Header(alias="X-Admin-Token")] = None,
) -> None:
    settings: Settings = request.app.state.settings
    if not x_admin_token or not constant_time_equals(x_admin_token, settings.admin_token):
        raise GatewayError(
            "Invalid or missing admin token",
            status_code=401,
            error_type="authentication_error",
            code="invalid_admin_token",
        )


async def require_gateway_key(
    request: Request,
    key_store: KeyStoreDep,
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
) -> AuthenticatedKey:
    if not authorization or not authorization.startswith("Bearer "):
        raise GatewayError(
            "Missing or malformed Authorization header",
            status_code=401,
            error_type="authentication_error",
            code="missing_api_key",
        )

    raw_key = authorization.removeprefix("Bearer ").strip()
    if not raw_key:
        raise GatewayError(
            "Empty API key",
            status_code=401,
            error_type="authentication_error",
            code="invalid_api_key",
        )

    key_record = await key_store.get_by_raw_key(raw_key)
    if key_record is None or key_record.revoked_at is not None:
        raise GatewayError(
            "Invalid or revoked gateway API key",
            status_code=401,
            error_type="authentication_error",
            code="invalid_api_key",
        )

    rate_limiter: RateLimiter | None = getattr(request.app.state, "rate_limiter", None)
    if rate_limiter is not None:
        decision = await rate_limiter.check_and_consume(
            str(key_record.id),
            rpm_limit=key_record.rpm_limit,
            daily_limit=key_record.daily_limit,
        )
        if not decision.allowed:
            retry_after = str(decision.retry_after_seconds or 60)
            raise GatewayError(
                f"Gateway rate limit exceeded ({decision.limit_type})",
                status_code=429,
                error_type="rate_limit_error",
                code="rate_limit_exceeded",
                headers={"Retry-After": retry_after},
            )

    await key_store.touch_last_used(key_record.id)
    request.state.gateway_key = key_record
    return key_record


GatewayKeyDep = Annotated[AuthenticatedKey, Depends(require_gateway_key)]