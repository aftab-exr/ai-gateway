import json
from collections.abc import AsyncIterator

import httpx
import respx
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings, get_gateway_config
from app.main import create_app
from app.providers.registry import build_provider_registry
from app.services.usage import BackgroundUsageLogger
from tests.conftest import InMemoryGatewayKeyStore
from tests.integration.test_usage_m6 import InMemoryUsageStore


def _sse_bytes(frames: list[dict[str, object] | str]) -> bytes:
    lines: list[str] = []
    for frame in frames:
        if isinstance(frame, str):
            lines.append(f"data: {frame}\n\n")
        else:
            lines.append(f"data: {json.dumps(frame)}\n\n")
    return "".join(lines).encode("utf-8")


@respx.mock
async def test_streaming_pre_first_chunk_fallback_and_usage_logging() -> None:
    settings = Settings(
        admin_token="test-admin-token",
        groq_api_key="gsk-test",
        gemini_api_key="gem-test",
        openrouter_api_key=None,
    )
    app = create_app(settings=settings)
    cfg = get_gateway_config()
    key_store = InMemoryGatewayKeyStore()
    _, raw_key = await key_store.create_key(name="stream-client", rpm_limit=50, daily_limit=500)
    usage_store = InMemoryUsageStore()
    usage_logger = BackgroundUsageLogger(usage_store)
    usage_logger.start()

    # Primary fails before emitting any chunk -> should seamlessly fall back to Gemini
    respx.post("https://api.groq.com/openai/v1/chat/completions").mock(
        return_value=httpx.Response(503, json={"error": {"message": "primary down"}})
    )

    gemini_stream = _sse_bytes(
        [
            {
                "id": "chatcmpl-stream-1",
                "created": 1700000000,
                "model": "gemini-2.5-flash",
                "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}],
            },
            {
                "id": "chatcmpl-stream-1",
                "created": 1700000000,
                "model": "gemini-2.5-flash",
                "choices": [{"index": 0, "delta": {"content": "Hello "}, "finish_reason": None}],
            },
            {
                "id": "chatcmpl-stream-1",
                "created": 1700000000,
                "model": "gemini-2.5-flash",
                "choices": [{"index": 0, "delta": {"content": "world!"}, "finish_reason": "stop"}],
            },
            "[DONE]",
        ]
    )
    respx.post(
        "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    ).mock(
        return_value=httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=gemini_stream,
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
                chunks: list[str] = []
                async with client.stream(
                    "POST",
                    "/v1/chat/completions",
                    headers={"Authorization": f"Bearer {raw_key}"},
                    json={
                        "model": "auto",
                        "stream": True,
                        "messages": [{"role": "user", "content": "Say hi"}],
                    },
                ) as resp:
                    assert resp.status_code == 200
                    assert resp.headers["content-type"].startswith("text/event-stream")
                    assert resp.headers["X-Gateway-Provider"] == "gemini"
                    assert resp.headers["X-Gateway-Model"] == "gemini-2.5-flash"
                    assert resp.headers["X-Gateway-Attempts"] == "2"
                    assert resp.headers["X-Gateway-Fallback"] == "true"

                    async for line in resp.aiter_lines():
                        if line.startswith("data: "):
                            chunks.append(line[6:])

                assert chunks[-1] == "[DONE]"
                parsed_events = [json.loads(c) for c in chunks[:-1]]
                assembled = "".join(
                    e["choices"][0]["delta"].get("content", "") for e in parsed_events
                )
                assert assembled == "Hello world!"

                await usage_logger.flush()
                assert len(usage_store.entries) == 1
                logged = usage_store.entries[0]
                assert logged.stream is True
                assert logged.served_provider == "gemini"
                assert logged.fallback_used is True
                assert logged.time_to_first_token_ms is not None
                assert logged.time_to_first_token_ms >= 0
                assert logged.completion_tokens == 3  # len("Hello world!") // 4
    finally:
        await usage_logger.stop()


@respx.mock
async def test_streaming_mid_stream_error_terminates_cleanly_without_fallback() -> None:
    settings = Settings(
        admin_token="test-admin-token",
        groq_api_key="gsk-test",
        gemini_api_key="gem-test",
        openrouter_api_key=None,
    )
    app = create_app(settings=settings)
    cfg = get_gateway_config()
    key_store = InMemoryGatewayKeyStore()
    _, raw_key = await key_store.create_key(name="midstream-client", rpm_limit=50, daily_limit=500)
    usage_store = InMemoryUsageStore()
    usage_logger = BackgroundUsageLogger(usage_store)
    usage_logger.start()

    # Groq yields 1 valid chunk, then injects an error frame mid-stream
    broken_stream = _sse_bytes(
        [
            {
                "id": "chatcmpl-mid-1",
                "created": 1700000000,
                "model": "llama-3.3-70b-versatile",
                "choices": [{"index": 0, "delta": {"content": "Partial "}, "finish_reason": None}],
            },
            {"error": {"message": "Upstream connection reset mid-stream"}},
        ]
    )
    respx.post("https://api.groq.com/openai/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=broken_stream,
        )
    )
    gemini_route = respx.post(
        "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    ).mock(return_value=httpx.Response(200))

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
                events: list[str] = []
                async with client.stream(
                    "POST",
                    "/v1/chat/completions",
                    headers={"Authorization": f"Bearer {raw_key}"},
                    json={
                        "model": "auto",
                        "stream": True,
                        "messages": [{"role": "user", "content": "Stream test"}],
                    },
                ) as resp:
                    assert resp.status_code == 200
                    assert resp.headers["X-Gateway-Provider"] == "groq"
                    assert resp.headers["X-Gateway-Fallback"] == "false"

                    async for line in resp.aiter_lines():
                        if line.startswith("data: "):
                            events.append(line[6:])

                # Gemini fallback must NOT have been called after first chunk was emitted
                assert not gemini_route.called
                assert events[-1] == "[DONE]"
                err_event = json.loads(events[-2])
                assert err_event["error"]["code"] == "stream_interrupted"

                await usage_logger.flush()
                assert len(usage_store.entries) == 1
                assert usage_store.entries[0].status == "error"
                assert usage_store.entries[0].error_kind == "stream_interrupted"
    finally:
        await usage_logger.stop()


@respx.mock
async def test_streaming_client_disconnect_closes_upstream_cleanly() -> None:
    settings = Settings(
        admin_token="test-admin-token",
        groq_api_key="gsk-test",
        gemini_api_key=None,
        openrouter_api_key=None,
    )
    app = create_app(settings=settings)
    cfg = get_gateway_config()
    key_store = InMemoryGatewayKeyStore()
    _, raw_key = await key_store.create_key(name="disconnect-client", rpm_limit=50, daily_limit=500)

    upstream_closed = False

    class InfiniteByteStream(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield _sse_bytes(
                [
                    {
                        "id": "chatcmpl-inf-1",
                        "created": 1700000000,
                        "model": "llama-3.3-70b-versatile",
                        "choices": [
                            {"index": 0, "delta": {"content": "chunk-1"}, "finish_reason": None}
                        ],
                    }
                ]
            )
            yield _sse_bytes(
                [
                    {
                        "id": "chatcmpl-inf-1",
                        "created": 1700000000,
                        "model": "llama-3.3-70b-versatile",
                        "choices": [
                            {"index": 0, "delta": {"content": "chunk-2"}, "finish_reason": None}
                        ],
                    }
                ]
            )

        async def aclose(self) -> None:
            nonlocal upstream_closed
            upstream_closed = True

    respx.post("https://api.groq.com/openai/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            stream=InfiniteByteStream(),
        )
    )

    async with httpx.AsyncClient() as http:
        app.state.gateway_config = cfg
        app.state.http_client = http
        app.state.key_store = key_store
        app.state.providers = build_provider_registry(cfg, settings, http)

        transport = ASGITransport(app=app)
        async with (
            AsyncClient(transport=transport, base_url="http://testserver") as client,
            client.stream(
                "POST",
                "/v1/chat/completions",
                headers={"Authorization": f"Bearer {raw_key}"},
                json={
                    "model": "auto",
                    "stream": True,
                    "messages": [{"role": "user", "content": "Disconnect early"}],
                },
            ) as resp,
        ):
            assert resp.status_code == 200
            async for line in resp.aiter_lines():
                if line.startswith("data: "):
                    # Client disconnects immediately after reading the first chunk
                    break

    assert upstream_closed is True