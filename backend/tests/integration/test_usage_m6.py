import uuid
from datetime import datetime

import httpx
import respx
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings, get_gateway_config
from app.main import create_app
from app.providers.registry import build_provider_registry
from app.services.usage import (
    BackgroundUsageLogger,
    RequestLogEntry,
    UsageAggregateRow,
    UsageGroupBy,
)
from tests.conftest import InMemoryGatewayKeyStore


class InMemoryUsageStore:
    def __init__(self) -> None:
        self.entries: list[RequestLogEntry] = []

    async def persist_entry(self, entry: RequestLogEntry) -> None:
        self.entries.append(entry)

    async def aggregate_usage(
        self,
        *,
        key_id: uuid.UUID | None = None,
        from_dt: datetime | None = None,
        to_dt: datetime | None = None,
        group_by: UsageGroupBy = "provider",
    ) -> list[UsageAggregateRow]:
        filtered = [
            e
            for e in self.entries
            if (key_id is None or e.key_id == key_id)
            and (from_dt is None or e.created_at >= from_dt)
            and (to_dt is None or e.created_at <= to_dt)
        ]
        buckets: dict[str, list[RequestLogEntry]] = {}
        for item in filtered:
            if group_by == "model":
                key = item.served_model or item.requested_model
            elif group_by == "day":
                key = item.created_at.strftime("%Y-%m-%d")
            else:
                key = item.served_provider or "none"
            buckets.setdefault(key, []).append(item)

        rows: list[UsageAggregateRow] = []
        for g_key, items in buckets.items():
            req_count = len(items)
            rows.append(
                UsageAggregateRow(
                    group_key=g_key,
                    request_count=req_count,
                    success_count=sum(1 for i in items if i.status == "success"),
                    error_count=sum(1 for i in items if i.status != "success"),
                    fallback_count=sum(1 for i in items if i.fallback_used),
                    prompt_tokens=sum(i.prompt_tokens for i in items),
                    completion_tokens=sum(i.completion_tokens for i in items),
                    total_tokens=sum(i.total_tokens for i in items),
                    avg_latency_ms=round(
                        sum(i.latency_ms for i in items) / max(1, req_count), 2
                    ),
                )
            )
        return sorted(rows, key=lambda r: r.request_count, reverse=True)

    async def list_recent_requests(
        self,
        *,
        limit: int = 50,
        key_id: uuid.UUID | None = None,
    ) -> list[RequestLogEntry]:
        filtered = [e for e in self.entries if key_id is None or e.key_id == key_id]
        return list(reversed(filtered))[:limit]


@respx.mock
async def test_usage_and_attempts_logged_for_fallback_and_aggregated_in_admin() -> None:
    settings = Settings(
        admin_token="test-admin-token",
        groq_api_key="gsk-test",
        gemini_api_key="gem-test",
        openrouter_api_key=None,
    )
    app = create_app(settings=settings)
    cfg = get_gateway_config()
    key_store = InMemoryGatewayKeyStore()
    key_rec, raw_key = await key_store.create_key(
        name="analytics-app", rpm_limit=50, daily_limit=500
    )
    usage_store = InMemoryUsageStore()
    usage_logger = BackgroundUsageLogger(usage_store)
    usage_logger.start()

    respx.post("https://api.groq.com/openai/v1/chat/completions").mock(
        return_value=httpx.Response(503, json={"error": {"message": "groq overloaded"}})
    )
    respx.post(
        "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "chatcmpl-gem-usage",
                "created": 1700000000,
                "model": "gemini-2.5-flash",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "Tracked response"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 12, "completion_tokens": 6, "total_tokens": 18},
            },
        )
    )

    try:
        async with httpx.AsyncClient() as http:
            app.state.gateway_config = cfg
            app.state.http_client = http
            app.state.key_store = key_store
            app.state.usage_store = usage_store
            app.state.usage_logger = usage_logger
            app.state.providers = build_provider_registry(cfg, settings, http)

            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://testserver") as client:
                chat_res = await client.post(
                    "/v1/chat/completions",
                    headers={"Authorization": f"Bearer {raw_key}"},
                    json={"model": "auto", "messages": [{"role": "user", "content": "Log me"}]},
                )
                assert chat_res.status_code == 200
                req_id = chat_res.headers["X-Request-Id"]

                await usage_logger.flush()

                # Verify persisted request_logs + provider_attempts rows
                assert len(usage_store.entries) == 1
                logged = usage_store.entries[0]
                assert str(logged.request_id) == req_id
                assert logged.key_id == key_rec.id
                assert logged.served_provider == "gemini"
                assert logged.fallback_used is True
                assert logged.total_tokens == 18
                assert [a.outcome for a in logged.attempt_records] == ["unavailable", "success"]

                # Verify /admin/usage aggregation by provider
                usage_res = await client.get(
                    "/admin/usage",
                    params={"group_by": "provider", "key_id": str(key_rec.id)},
                    headers={"X-Admin-Token": "test-admin-token"},
                )
                assert usage_res.status_code == 200
                report = usage_res.json()
                assert report["group_by"] == "provider"
                assert len(report["items"]) == 1
                assert report["items"][0]["group_key"] == "gemini"
                assert report["items"][0]["fallback_count"] == 1
                assert report["items"][0]["total_tokens"] == 18

                # Verify /admin/requests recent feed includes attempt breakdown
                reqs_res = await client.get(
                    "/admin/requests",
                    headers={"X-Admin-Token": "test-admin-token"},
                )
                assert reqs_res.status_code == 200
                recent = reqs_res.json()
                assert len(recent) == 1
                assert len(recent[0]["attempt_details"]) == 2
    finally:
        await usage_logger.stop()