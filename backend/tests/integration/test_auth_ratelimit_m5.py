import asyncio
from typing import Any

import httpx
import respx
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings, get_gateway_config
from app.core.ratelimit import RedisRateLimiter
from app.main import create_app
from app.providers.registry import build_provider_registry
from tests.conftest import InMemoryGatewayKeyStore


class InMemoryRateLimitRedis:
    """Thread/coroutine-safe in-memory Redis double implementing the rate-limit Lua script."""

    def __init__(self) -> None:
        self.counters: dict[str, int] = {}
        self.ttls: dict[str, int] = {}

    async def eval(self, script: str, numkeys: int, *keys_and_args: Any) -> Any:
        rpm_key = str(keys_and_args[0])
        day_key = str(keys_and_args[1])
        rpm_limit = int(keys_and_args[2])
        daily_limit = int(keys_and_args[3])
        rpm_ttl = int(keys_and_args[4])
        day_ttl = int(keys_and_args[5])

        cur_rpm = self.counters.get(rpm_key, 0)
        if cur_rpm >= rpm_limit:
            cur_day = self.counters.get(day_key, 0)
            return [0, 1, self.ttls.get(rpm_key, rpm_ttl), 0, max(0, daily_limit - cur_day)]

        cur_day = self.counters.get(day_key, 0)
        if cur_day >= daily_limit:
            return [0, 2, self.ttls.get(day_key, day_ttl), max(0, rpm_limit - cur_rpm), 0]

        new_rpm = cur_rpm + 1
        self.counters[rpm_key] = new_rpm
        if new_rpm == 1:
            self.ttls[rpm_key] = rpm_ttl

        new_day = cur_day + 1
        self.counters[day_key] = new_day
        if new_day == 1:
            self.ttls[day_key] = day_ttl

        return [1, 0, 0, max(0, rpm_limit - new_rpm), max(0, daily_limit - new_day)]


async def _build_auth_app() -> tuple[Any, InMemoryGatewayKeyStore]:
    settings = Settings(
        admin_token="super-secret-admin",
        groq_api_key="gsk-test",
        gemini_api_key=None,
        openrouter_api_key=None,
    )
    app = create_app(settings=settings)
    cfg = get_gateway_config()
    key_store = InMemoryGatewayKeyStore()
    fake_redis = InMemoryRateLimitRedis()

    http = httpx.AsyncClient()
    app.state.gateway_config = cfg
    app.state.http_client = http
    app.state.key_store = key_store
    app.state.providers = build_provider_registry(cfg, settings, http)
    app.state.rate_limiter = RedisRateLimiter(redis=fake_redis)
    return app, key_store


async def test_admin_key_lifecycle_and_auth_enforcement() -> None:
    app, key_store = await _build_auth_app()
    transport = ASGITransport(app=app)

    try:
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 1. Admin endpoint rejects missing/wrong token
            unauth = await client.get("/admin/keys")
            assert unauth.status_code == 401

            # 2. Mint a new gateway key
            create_res = await client.post(
                "/admin/keys",
                headers={"X-Admin-Token": "super-secret-admin"},
                json={"name": "prod-app", "rpm_limit": 5, "daily_limit": 50},
            )
            assert create_res.status_code == 201
            created = create_res.json()
            raw_key: str = created["key"]
            key_id: str = created["id"]
            assert raw_key.startswith("gw_live_")
            assert len(raw_key) >= 40
            assert created["key_prefix"] == raw_key[:8]

            # Raw key is never stored in the key store
            assert raw_key not in str(key_store.hashes_by_id.values())

            # 3. Listing keys never exposes raw key or hash
            list_res = await client.get(
                "/admin/keys",
                headers={"X-Admin-Token": "super-secret-admin"},
            )
            assert list_res.status_code == 200
            items = list_res.json()
            assert len(items) == 1
            assert "key" not in items[0]
            assert "key_hash" not in items[0]

            # 4. Missing or invalid gateway key returns 401 on /v1/chat/completions
            no_key = await client.post(
                "/v1/chat/completions",
                json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
            )
            assert no_key.status_code == 401

            bad_key = await client.post(
                "/v1/chat/completions",
                headers={"Authorization": "Bearer gw_live_invalid_token"},
                json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
            )
            assert bad_key.status_code == 401

            # 5. Revoking key immediately blocks subsequent requests
            del_res = await client.delete(
                f"/admin/keys/{key_id}",
                headers={"X-Admin-Token": "super-secret-admin"},
            )
            assert del_res.status_code == 200
            assert del_res.json()["revoked_at"] is not None

            revoked_call = await client.post(
                "/v1/chat/completions",
                headers={"Authorization": f"Bearer {raw_key}"},
                json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
            )
            assert revoked_call.status_code == 401
    finally:
        await app.state.http_client.aclose()


@respx.mock
async def test_rate_limiter_enforces_concurrent_rpm_and_daily_quota() -> None:
    app, _ = await _build_auth_app()
    transport = ASGITransport(app=app)

    respx.post("https://api.groq.com/openai/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "chatcmpl-rl-1",
                "created": 1700000000,
                "model": "llama-3.3-70b-versatile",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3},
            },
        )
    )

    try:
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            # Key with RPM=3, daily=10 -> 5 concurrent requests should allow exactly 3 and 429 two
            rpm_key_res = await client.post(
                "/admin/keys",
                headers={"X-Admin-Token": "super-secret-admin"},
                json={"name": "burst-client", "rpm_limit": 3, "daily_limit": 10},
            )
            rpm_raw_key = rpm_key_res.json()["key"]

            responses = await asyncio.gather(
                *[
                    client.post(
                        "/v1/chat/completions",
                        headers={"Authorization": f"Bearer {rpm_raw_key}"},
                        json={"model": "auto", "messages": [{"role": "user", "content": "ping"}]},
                    )
                    for _ in range(5)
                ]
            )
            statuses = sorted(r.status_code for r in responses)
            assert statuses == [200, 200, 200, 429, 429]
            for r in responses:
                if r.status_code == 429:
                    assert int(r.headers["Retry-After"]) >= 1
                    assert r.json()["error"]["code"] == "rate_limit_exceeded"

            daily_key_res = await client.post(
                "/admin/keys",
                headers={"X-Admin-Token": "super-secret-admin"},
                json={"name": "daily-capped-client", "rpm_limit": 10, "daily_limit": 2},
            )
            daily_raw_key = daily_key_res.json()["key"]

            for expected_status in (200, 200, 429):
                res = await client.post(
                    "/v1/chat/completions",
                    headers={"Authorization": f"Bearer {daily_raw_key}"},
                    json={"model": "auto", "messages": [{"role": "user", "content": "ping"}]},
                )
                assert res.status_code == expected_status
    finally:
        await app.state.http_client.aclose()