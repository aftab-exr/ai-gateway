import httpx
import respx
from httpx import AsyncClient


@respx.mock
async def test_chat_completions_happy_path_with_alias(client: AsyncClient) -> None:
    respx.post("https://api.groq.com/openai/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "chatcmpl-123",
                "object": "chat.completion",
                "created": 1700000000,
                "model": "openai/gpt-oss-120b",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "Gateway works."},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14},
            },
        )
    )

    response = await client.post(
        "/v1/chat/completions",
        json={
            "model": "auto",
            "messages": [{"role": "user", "content": "Hello"}],
            "unknown_extra_field": "ignored_gracefully",
        },
    )

    assert response.status_code == 200
    assert response.headers["X-Gateway-Provider"] == "groq"
    assert response.headers["X-Gateway-Model"] == "openai/gpt-oss-120b"
    assert response.headers["X-Gateway-Attempts"] == "1"
    assert response.headers["X-Gateway-Fallback"] == "false"
    assert "X-Request-Id" in response.headers

    data = response.json()
    assert data["choices"][0]["message"]["content"] == "Gateway works."
    assert data["usage"]["total_tokens"] == 14


@respx.mock
async def test_chat_completions_explicit_openrouter_slash_model(client: AsyncClient) -> None:
    # Add openrouter dynamically to verify first-slash splitting on models containing '/'
    from app.providers.openrouter import OpenRouterProvider

    transport = client._transport
    assert hasattr(transport, "app")
    app = transport.app  # type: ignore[attr-defined]
    app.state.providers["openrouter"] = OpenRouterProvider(
        name="openrouter",
        base_url="https://openrouter.ai/api/v1",
        api_key="or-test-key",
        http_client=app.state.http_client,
    )

    respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "chatcmpl-or-1",
                "created": 1700000000,
                "model": "meta-llama/llama-3.3-70b-instruct:free",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "OpenRouter ok"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
            },
        )
    )

    response = await client.post(
        "/v1/chat/completions",
        json={
            "model": "openrouter/meta-llama/llama-3.3-70b-instruct:free",
            "messages": [{"role": "user", "content": "Test slash routing"}],
        },
    )

    assert response.status_code == 200
    assert response.headers["X-Gateway-Provider"] == "openrouter"
    assert response.headers["X-Gateway-Model"] == "meta-llama/llama-3.3-70b-instruct:free"


async def test_models_endpoint_lists_active_targets(client: AsyncClient) -> None:
    response = await client.get("/v1/models")
    assert response.status_code == 200
    body = response.json()
    auto_entry = next(item for item in body["data"] if item["id"] == "auto")
    assert auto_entry["targets"] == ["groq/openai/gpt-oss-120b"]