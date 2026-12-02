import asyncio
import statistics
import time
from dataclasses import dataclass

import fakeredis.aioredis
import httpx
import respx
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings, get_gateway_config
from app.core.ratelimit import RedisRateLimiter
from app.main import create_app
from app.providers.registry import build_provider_registry
from app.services.circuit_breaker import RedisCircuitBreaker
from app.services.usage import BackgroundUsageLogger
from tests.conftest import InMemoryGatewayKeyStore
from tests.integration.test_usage_m6 import InMemoryUsageStore


@dataclass
class BenchSummary:
    scenario: str
    total_requests: int
    concurrency: int
    succeeded: int
    failed: int
    fallback_recoveries: int
    rps: float
    p50_ms: float
    p95_ms: float
    p99_ms: float


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, int(len(sorted_vals) * pct))
    return round(sorted_vals[idx], 2)


async def run_scenario(
    *,
    scenario: str,
    total_requests: int,
    concurrency: int,
    inject_primary_faults: bool,
) -> BenchSummary:
    settings = Settings(
        admin_token="bench-admin-token",
        groq_api_key="gsk-bench",
        gemini_api_key="gem-bench",
        openrouter_api_key=None,
    )
    app = create_app(settings=settings)
    cfg = get_gateway_config()

    redis = fakeredis.aioredis.FakeRedis(decode_responses=False)
    key_store = InMemoryGatewayKeyStore()
    _, raw_key = await key_store.create_key(
        name="bench-runner",
        rpm_limit=100_000,
        daily_limit=1_000_000,
    )
    usage_store = InMemoryUsageStore()
    usage_logger = BackgroundUsageLogger(usage_store, max_queue_size=50_000)
    usage_logger.start()

    latencies_ms: list[float] = []
    succeeded = 0
    failed = 0
    fallback_recoveries = 0
    call_counter = 0

    with respx.mock(assert_all_called=False) as mock_router:

        def _groq_side_effect(request: httpx.Request) -> httpx.Response:
            nonlocal call_counter
            call_counter += 1
            if inject_primary_faults and call_counter % 5 in (1, 2, 3):
                return httpx.Response(503, json={"error": {"message": "Injected 503 outage"}})
            return httpx.Response(
                200,
                json={
                    "id": f"chatcmpl-groq-{call_counter}",
                    "created": 1700000000,
                    "model": "llama-3.3-70b-versatile",
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": "OK"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12},
                },
            )

        mock_router.post("https://api.groq.com/openai/v1/chat/completions").mock(
            side_effect=_groq_side_effect
        )
        mock_router.post(
            "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
        ).mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": "chatcmpl-gem-fallback",
                    "created": 1700000000,
                    "model": "gemini-2.5-flash",
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": "Fallback OK"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13},
                },
            )
        )

        try:
            async with httpx.AsyncClient() as http:
                app.state.gateway_config = cfg
                app.state.http_client = http
                app.state.redis = redis
                app.state.key_store = key_store
                app.state.usage_store = usage_store
                app.state.usage_logger = usage_logger
                app.state.providers = build_provider_registry(cfg, settings, http)
                app.state.circuit_breaker = RedisCircuitBreaker(
                    redis=redis,
                    config=cfg.resilience.breaker,
                )
                app.state.rate_limiter = RedisRateLimiter(redis=redis)

                sem = asyncio.Semaphore(concurrency)
                transport = ASGITransport(app=app)

                async with AsyncClient(transport=transport, base_url="http://bench") as client:

                    async def _one_request() -> None:
                        nonlocal succeeded, failed, fallback_recoveries
                        async with sem:
                            t0 = time.perf_counter()
                            resp = await client.post(
                                "/v1/chat/completions",
                                headers={"Authorization": f"Bearer {raw_key}"},
                                json={
                                    "model": "auto",
                                    "messages": [{"role": "user", "content": "ping"}],
                                },
                            )
                            elapsed_ms = (time.perf_counter() - t0) * 1000.0
                            latencies_ms.append(elapsed_ms)
                            if resp.status_code == 200:
                                succeeded += 1
                                if resp.headers.get("X-Gateway-Fallback") == "true":
                                    fallback_recoveries += 1
                            else:
                                failed += 1

                    wall_start = time.perf_counter()
                    await asyncio.gather(*[_one_request() for _ in range(total_requests)])
                    wall_elapsed = time.perf_counter() - wall_start
                    await usage_logger.flush()
        finally:
            await usage_logger.stop()
            await redis.aclose()

    latencies_ms.sort()
    return BenchSummary(
        scenario=scenario,
        total_requests=total_requests,
        concurrency=concurrency,
        succeeded=succeeded,
        failed=failed,
        fallback_recoveries=fallback_recoveries,
        rps=round(total_requests / max(0.001, wall_elapsed), 1),
        p50_ms=round(statistics.median(latencies_ms), 2),
        p95_ms=_percentile(latencies_ms, 0.95),
        p99_ms=_percentile(latencies_ms, 0.99),
    )


async def main() -> None:
    s1 = await run_scenario(
        scenario="Healthy Primary (Gateway Overhead)",
        total_requests=300,
        concurrency=25,
        inject_primary_faults=False,
    )
    s2 = await run_scenario(
        scenario="60% Primary 503 Fault Injection + Breaker Failover",
        total_requests=300,
        concurrency=25,
        inject_primary_faults=True,
    )

    print("\n=== AI GATEWAY BENCHMARK REPORT ===")
    for s in (s1, s2):
        print(
            f"\n[{s.scenario}]\n"
            f"  Requests: {s.succeeded}/{s.total_requests} succeeded ({s.failed} failed) | "
            f"Fallbacks: {s.fallback_recoveries}\n"
            f"  Throughput: {s.rps} req/s (concurrency={s.concurrency})\n"
            f"  Gateway Latency Overhead: p50={s.p50_ms}ms | p95={s.p95_ms}ms | p99={s.p99_ms}ms"
        )


if __name__ == "__main__":
    asyncio.run(main())