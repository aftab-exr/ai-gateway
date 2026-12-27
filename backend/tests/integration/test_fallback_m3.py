from collections.abc import AsyncIterator

import httpx
import pytest
import respx
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings, get_gateway_config
from app.main import create_app
from app.providers.base import Provider
from app.providers.registry import build_provider_registry
from app.schemas.openai import (
    ChatCompletionChunk,
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatMessage,
    Choice,
    Usage,
)
from tests.conftest import InMemoryGatewayKeyStore


@pytest.fixture
async def multi_provider_client() -> AsyncIterator[AsyncClient]:
    settings = Settings(
        admin_token="test-admin-token",
        groq_api_key="test-groq-key",
        gemini_api_key="test-gemini-key",
        openrouter_api_key="test-openrouter-key",
    )
    app = create_app(settings=settings)
    gateway_config = get_gateway_config()
    key_store = InMemoryGatewayKeyStore()
    _, raw_key = await key_store.create_key(name="m3-test", rpm_limit=100, daily_limit=1000)

    async with httpx.AsyncClient() as upstream_client:
        app.state.gateway_config = gateway_config
        app.state.http_client = upstream_client
        app.state.key_store = key_store
        app.state.providers = build_provider_registry(
            gateway_config, settings, upstream_client
        )
        transport = ASGITransport(app=app)
        async with AsyncClient(
            transport=transport,
            base_url="http://testserver",
            headers={"Authorization": f"Bearer {raw_key}"},
        ) as ac:
            yield ac

@respx.mock
@pytest.mark.parametrize("failure_status", [429, 500, 503])
async def test_fallback_on_429_and_5xx(
    multi_provider_client: AsyncClient,
    failure_status: int,
) -> None:
    respx.post("https://api.groq.com/openai/v1/chat/completions").mock(
        return_value=httpx.Response(
            failure_status,
            headers={"Retry-After": "10"} if failure_status == 429 else {},
            json={"error": {"message": "primary failed"}},
        )
    )
    respx.post(
        "https://openrouter.ai/api/v1/chat/completions"
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "chatcmpl-router-1",
                "created": 1700000000,
                "model": "openrouter/free",
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": "Served by OpenRouter fallback",
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 8, "completion_tokens": 5, "total_tokens": 13},
            },
        )
    )

    resp = await multi_provider_client.post(
        "/v1/chat/completions",
        json={"model": "auto", "messages": [{"role": "user", "content": "Hello"}]},
    )

    assert resp.status_code == 200
    assert resp.headers["X-Gateway-Provider"] == "openrouter"
    assert resp.headers["X-Gateway-Model"] == "openrouter/free"
    assert resp.headers["X-Gateway-Attempts"] == "2"
    assert resp.headers["X-Gateway-Fallback"] == "true"
    assert resp.json()["choices"][0]["message"]["content"] == "Served by OpenRouter fallback"


@respx.mock
async def test_fallback_on_timeout(multi_provider_client: AsyncClient) -> None:
    respx.post("https://api.groq.com/openai/v1/chat/completions").mock(
        side_effect=httpx.ReadTimeout("timed out")
    )
    respx.post(
        "https://openrouter.ai/api/v1/chat/completions"
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "chatcmpl-router-2",
                "created": 1700000000,
                "model": "openrouter/free",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "Recovered after timeout"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 6, "completion_tokens": 4, "total_tokens": 10},
            },
        )
    )

    resp = await multi_provider_client.post(
        "/v1/chat/completions",
        json={"model": "auto", "messages": [{"role": "user", "content": "Hello"}]},
    )

    assert resp.status_code == 200
    assert resp.headers["X-Gateway-Provider"] == "openrouter"
    assert resp.headers["X-Gateway-Fallback"] == "true"
    assert resp.headers["X-Gateway-Attempts"] == "2"


@respx.mock
async def test_no_fallback_on_400_bad_request(multi_provider_client: AsyncClient) -> None:
    groq_route = respx.post("https://api.groq.com/openai/v1/chat/completions").mock(
        return_value=httpx.Response(
            400,
            json={"error": {"message": "Invalid temperature parameter"}},
        )
    )
    gemini_route = respx.post(
        "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    ).mock(return_value=httpx.Response(200, json={}))

    resp = await multi_provider_client.post(
        "/v1/chat/completions",
        json={"model": "auto", "messages": [{"role": "user", "content": "Hello"}]},
    )

    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "bad_request"
    assert groq_route.called
    assert not gemini_route.called


@respx.mock
async def test_all_providers_fail_returns_502(multi_provider_client: AsyncClient) -> None:
    respx.post("https://api.groq.com/openai/v1/chat/completions").mock(
        return_value=httpx.Response(503, json={"error": {"message": "down"}})
    )
    respx.post(
        "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    ).mock(return_value=httpx.Response(429, json={"error": {"message": "quota"}}))
    respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
        return_value=httpx.Response(502, json={"error": {"message": "bad gateway"}})
    )

    resp = await multi_provider_client.post(
        "/v1/chat/completions",
        json={"model": "auto", "messages": [{"role": "user", "content": "Hello"}]},
    )

    assert resp.status_code == 502
    assert resp.json()["error"]["code"] == "all_providers_failed"


async def test_all_breakers_open_returns_503(multi_provider_client: AsyncClient) -> None:
    class AlwaysOpenBreaker:
        async def is_open(self, provider: str) -> bool:
            return True

        async def record_success(self, provider: str) -> None:
            pass

        async def record_failure(
            self, provider: str, *, retry_after_seconds: int | None = None
        ) -> None:
            pass

    transport = multi_provider_client._transport
    assert hasattr(transport, "app")
    transport.app.state.circuit_breaker = AlwaysOpenBreaker()  # type: ignore[attr-defined]

    resp = await multi_provider_client.post(
        "/v1/chat/completions",
        json={"model": "auto", "messages": [{"role": "user", "content": "Hello"}]},
    )

    assert resp.status_code == 503
    assert resp.json()["error"]["code"] == "no_providers_available"


async def test_provider_agnostic_custom_provider_works_without_code_changes(
    multi_provider_client: AsyncClient,
) -> None:
    class FakeCustomProvider(Provider):
        name = "custom_local"

        async def chat(
            self,
            req: ChatCompletionRequest,
            model: str,
            *,
            timeout: float | None = None,
        ) -> ChatCompletionResponse:
            return ChatCompletionResponse(
                id="chatcmpl-custom-1",
                created=1700000000,
                model=model,
                choices=[
                    Choice(
                        index=0,
                        message=ChatMessage(role="assistant", content="Custom provider reply"),
                        finish_reason="stop",
                    )
                ],
                usage=Usage(prompt_tokens=4, completion_tokens=3, total_tokens=7),
            )

        async def chat_stream(
            self,
            req: ChatCompletionRequest,
            model: str,
            *,
            timeout: float | None = None,
        ) -> AsyncIterator[ChatCompletionChunk]:
            raise NotImplementedError
            yield  # pragma: no cover

        async def health_check(self) -> bool:
            return True

    transport = multi_provider_client._transport
    assert hasattr(transport, "app")
    transport.app.state.providers["custom_local"] = FakeCustomProvider()  # type: ignore[attr-defined]

    resp = await multi_provider_client.post(
        "/v1/chat/completions",
        json={
            "model": "custom_local/tiny-llama-1b",
            "messages": [{"role": "user", "content": "Ping"}],
        },
    )

    assert resp.status_code == 200
    assert resp.headers["X-Gateway-Provider"] == "custom_local"
    assert resp.headers["X-Gateway-Model"] == "tiny-llama-1b"
    assert resp.json()["choices"][0]["message"]["content"] == "Custom provider reply"