import hashlib
import secrets
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from app.core.auth import AuthenticatedKey
from app.core.config import Settings, get_gateway_config
from app.main import create_app
from app.providers.registry import build_provider_registry

TEST_GATEWAY_KEY = "gw_live_test_default_key_000000000000"


@pytest.fixture(autouse=True)
def _isolate_provider_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("GROQ_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(var, raising=False)


@dataclass
class _StoredKeyRecord:
    id: uuid.UUID
    name: str
    key_prefix: str
    key_hash: str
    rpm_limit: int
    daily_limit: int
    created_at: datetime
    revoked_at: datetime | None = None
    last_used_at: datetime | None = None
    byok: bool = False

    def to_authenticated_key(self) -> AuthenticatedKey:
        return AuthenticatedKey(
            id=self.id,
            name=self.name,
            key_prefix=self.key_prefix,
            rpm_limit=self.rpm_limit,
            daily_limit=self.daily_limit,
            created_at=self.created_at,
            revoked_at=self.revoked_at,
            last_used_at=self.last_used_at,
            byok=self.byok,
        )


class InMemoryGatewayKeyStore:
    def __init__(self) -> None:
        self._records_by_hash: dict[str, _StoredKeyRecord] = {}
        self._records_by_id: dict[uuid.UUID, _StoredKeyRecord] = {}

    @property
    def hashes_by_id(self) -> dict[uuid.UUID, str]:
        return {rec.id: rec.key_hash for rec in self._records_by_id.values()}

    @staticmethod
    def _hash(raw_key: str) -> str:
        return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()

    def seed_raw_key(
        self,
        raw_key: str,
        *,
        name: str = "test-key",
        rpm_limit: int = 1000,
        daily_limit: int = 10_000,
    ) -> _StoredKeyRecord:
        key_hash = self._hash(raw_key)
        record = _StoredKeyRecord(
            id=uuid.uuid4(),
            name=name,
            key_prefix=raw_key[:8],
            key_hash=key_hash,
            rpm_limit=rpm_limit,
            daily_limit=daily_limit,
            created_at=datetime.now(UTC),
            revoked_at=None,
            last_used_at=None,
        )
        self._records_by_hash[key_hash] = record
        self._records_by_id[record.id] = record
        return record

    async def create_key(
        self,
        *,
        name: str,
        rpm_limit: int = 60,
        daily_limit: int = 1000,
        byok: bool = False,
    ) -> tuple[_StoredKeyRecord, str]:
        raw_key = f"gw_live_{secrets.token_urlsafe(24)}"
        record = self.seed_raw_key(
            raw_key,
            name=name,
            rpm_limit=rpm_limit,
            daily_limit=daily_limit,
        )
        record.byok = byok
        return record, raw_key

    async def lookup_by_hash(self, key_hash: str) -> AuthenticatedKey | None:
        rec = self._records_by_hash.get(key_hash)
        if rec is None or rec.revoked_at is not None:
            return None
        return rec.to_authenticated_key()

    async def get_by_raw_key(self, raw_key: str) -> AuthenticatedKey | None:
        return await self.lookup_by_hash(self._hash(raw_key))

    async def list_keys(self) -> list[_StoredKeyRecord]:
        return sorted(
            self._records_by_id.values(),
            key=lambda r: r.created_at,
            reverse=True,
        )

    async def revoke_key(self, key_id: uuid.UUID) -> _StoredKeyRecord | None:
        existing = self._records_by_id.get(key_id)
        if existing is None:
            return None
        existing.revoked_at = datetime.now(UTC)
        return existing

    async def touch_last_used(self, key_id: uuid.UUID) -> None:
        existing = self._records_by_id.get(key_id)
        if existing is not None:
            existing.last_used_at = datetime.now(UTC)


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    settings = Settings(
        admin_token="test-admin-token",
        groq_api_key="gsk-test-key",
        gemini_api_key=None,
        openrouter_api_key=None,
    )
    app = create_app(settings=settings)
    cfg = get_gateway_config()

    key_store = InMemoryGatewayKeyStore()
    key_store.seed_raw_key(TEST_GATEWAY_KEY, name="default-test-client")

    async with httpx.AsyncClient() as http:
        app.state.gateway_config = cfg
        app.state.http_client = http
        app.state.key_store = key_store
        app.state.providers = build_provider_registry(cfg, settings, http)

        transport = ASGITransport(app=app)
        async with AsyncClient(
            transport=transport,
            base_url="http://testserver",
            headers={"Authorization": f"Bearer {TEST_GATEWAY_KEY}"},
        ) as async_client:
            yield async_client