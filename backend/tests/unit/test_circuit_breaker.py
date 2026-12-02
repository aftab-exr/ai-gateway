from typing import Any

import httpx
import pytest
import respx
from httpx import ASGITransport, AsyncClient

from app.core.config import BreakerConfig, Settings, get_gateway_config
from app.main import create_app
from app.providers.registry import build_provider_registry
from app.services.circuit_breaker import BreakerState, RedisCircuitBreaker
from tests.conftest import InMemoryGatewayKeyStore


class InMemoryAsyncRedis:
    """In-memory Redis test double matching the breaker's atomic Lua semantics."""

    def __init__(self) -> None:
        self.hashes: dict[str, dict[str, str]] = {}

    async def hgetall(self, name: str) -> dict[str, str]:
        return dict(self.hashes.get(name, {}))

    async def eval(self, script: str, numkeys: int, *keys_and_args: Any) -> Any:
        key = str(keys_and_args[0])
        args = [str(a) for a in keys_and_args[numkeys:]]
        h = self.hashes.setdefault(key, {})

        if "success_total" in script:
            h["state"] = "closed"
            h["consecutive_failures"] = "0"
            h["half_open_inflight"] = "0"
            h.pop("open_until", None)
            h["success_total"] = str(int(h.get("success_total", "0")) + 1)
            return 1

        if "failure_total" in script:
            now = float(args[0])
            threshold = int(args[1])
            cooldown = float(args[2])
            has_retry_after = int(args[3])
            last_error_iso = args[4]

            state = h.get("state", "closed")
            failures = int(h.get("consecutive_failures", "0")) + 1
            h["consecutive_failures"] = str(failures)
            h["failure_total"] = str(int(h.get("failure_total", "0")) + 1)
            h["last_error_at"] = last_error_iso

            if state == "half_open" or failures >= threshold or has_retry_after == 1:
                h["state"] = "open"
                h["open_until"] = str(now + cooldown)
                h["half_open_inflight"] = "0"
            return failures

        if "half_open_inflight" in script and "open_until" in script:
            now = float(args[0])
            half_open_max = int(args[1])
            state = h.get("state", "closed")
            if state == "closed":
                return 0
            if state == "open":
                if now >= float(h.get("open_until", "0")):
                    h["state"] = "half_open"
                    h["half_open_inflight"] = "1"
                    return 0
                return 1
            if state == "half_open":
                inflight = int(h.get("half_open_inflight", "0"))
                if inflight < half_open_max:
                    h["half_open_inflight"] = str(inflight + 1)
                    return 0
                return 1
            return 0

        raise AssertionError("Unexpected Lua script")


async def test_breaker_lifecycle_closed_open_half_open_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_redis = InMemoryAsyncRedis()
    breaker = RedisCircuitBreaker(
        redis=fake_redis,
        config=BreakerConfig(failure_threshold=3, open_seconds=30, half_open_max_calls=1),
    )

    now = 1_700_000_000.0
    monkeypatch.setattr("app.services.circuit_breaker.time.time", lambda: now)

    # 1. Initially closed
    assert await breaker.is_open("groq") is False

    # 2. Opens after 3 consecutive failures
    await breaker.record_failure("groq")
    await breaker.record_failure("groq")
    assert await breaker.is_open("groq") is False
    await breaker.record_failure("groq")
    assert await breaker.is_open("groq") is True

    # 3. Moves to half-open after cooldown; allows 1 probe, blocks concurrent second call
    now += 31.0
    assert await breaker.is_open("groq") is False  # probe 1 allowed
    assert await breaker.is_open("groq") is True   # probe 2 blocked while probe 1 in-flight

    # 4. Probe failure immediately re-opens breaker
    await breaker.record_failure("groq")
    assert await breaker.is_open("groq") is True

    # 5. Next cooldown -> half-open -> probe succeeds -> closes cleanly
    now += 31.0
    assert await breaker.is_open("groq") is False
    await breaker.record_success("groq")
    status = await breaker.get_status("groq", configured=True)
    assert status.state is BreakerState.CLOSED
    assert status.consecutive_failures == 0
    assert status.success_count == 1
    assert status.failure_count == 4


async def test_breaker_opens_immediately_on_retry_after_429(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_redis = InMemoryAsyncRedis()
    breaker = RedisCircuitBreaker(
        redis=fake_redis,
        config=BreakerConfig(failure_threshold=3, open_seconds=30, half_open_max_calls=1),
    )

    now = 1_700_000_000.0
    monkeypatch.setattr("app.services.circuit_breaker.time.time", lambda: now)

    await breaker.record_failure("groq", retry_after_seconds=12)
    assert await breaker.is_open("groq") is True

    now += 13.0
    assert await breaker.is_open("groq") is False


@respx.mock
async def test_health_providers_reflects_live_breaker_transitions() -> None:
    settings = Settings(
        admin_token="test-admin-token",
        groq_api_key="gsk-test",
        gemini_api_key="gem-test",
        openrouter_api_key=None,
    )
    app = create_app(settings=settings)
    cfg = get_gateway_config()
    fake_redis = InMemoryAsyncRedis()
    key_store = InMemoryGatewayKeyStore()
    _, raw_key = await key_store.create_key(name="m4-test", rpm_limit=100, daily_limit=1000)

    async with httpx.AsyncClient() as http:
        app.state.gateway_config = cfg
        app.state.http_client = http
        app.state.key_store = key_store
        app.state.providers = build_provider_registry(cfg, settings, http)
        app.state.circuit_breaker = RedisCircuitBreaker(
            redis=fake_redis,
            config=BreakerConfig(failure_threshold=2, open_seconds=30, half_open_max_calls=1),
        )

        respx.post("https://api.groq.com/openai/v1/chat/completions").mock(
            return_value=httpx.Response(503, json={"error": {"message": "unavailable"}})
        )
        respx.post(
            "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
        ).mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": "chatcmpl-gem-ok",
                    "created": 1700000000,
                    "model": "gemini-2.5-flash",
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

        transport = ASGITransport(app=app)
        async with AsyncClient(
            transport=transport,
            base_url="http://testserver",
            headers={"Authorization": f"Bearer {raw_key}"},
        ) as client:
            # Two requests fail on Groq -> trips Groq breaker open
            for _ in range(2):
                r = await client.post(
                    "/v1/chat/completions",
                    json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
                )
                assert r.status_code == 200
                assert r.headers["X-Gateway-Provider"] == "gemini"

            # Third request skips Groq without making an HTTP call to Groq
            r3 = await client.post(
                "/v1/chat/completions",
                json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
            )
            assert r3.status_code == 200
            assert r3.headers["X-Gateway-Attempts"] == "1"

            health_res = await client.get("/health/providers")
            assert health_res.status_code == 200
            by_name = {p["provider"]: p for p in health_res.json()["providers"]}

            assert by_name["groq"]["configured"] is True
            assert by_name["groq"]["breaker_state"] == "open"
            assert by_name["groq"]["failure_count"] == 2
            assert by_name["gemini"]["breaker_state"] == "closed"
            assert by_name["gemini"]["success_count"] == 3
            assert by_name["openrouter"]["configured"] is False