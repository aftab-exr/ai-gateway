import httpx
import pytest
import respx

from app.core.config import Settings, get_gateway_config
from app.providers.base import ProviderError, ProviderErrorKind
from app.providers.openai_compat import OpenAICompatibleProvider
from app.providers.registry import build_provider_registry
from app.schemas.openai import ChatCompletionRequest, ChatMessage


@respx.mock
async def test_openai_compat_provider_normalizes_response_and_estimates_usage() -> None:
    respx.post("https://api.groq.com/openai/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "chatcmpl-upstream-1",
                "created": 1700000000,
                "model": "different-internal-name",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "Hello from Groq!"},
                        "finish_reason": "stop",
                    }
                ],
            },
        )
    )

    async with httpx.AsyncClient() as http:
        provider = OpenAICompatibleProvider(
            name="groq",
            base_url="https://api.groq.com/openai/v1",
            api_key="gsk_test",
            http_client=http,
        )
        req = ChatCompletionRequest(
            model="auto",
            messages=[ChatMessage(role="user", content="Hi there")],
        )
        result = await provider.chat(req, "llama-3.3-70b-versatile")

    assert result.model == "llama-3.3-70b-versatile"
    assert result.choices[0].message.content == "Hello from Groq!"
    assert result.usage_estimated is True
    assert result.usage.total_tokens > 0


@respx.mock
@pytest.mark.parametrize(
    ("status_code", "headers", "expected_kind", "expected_retry"),
    [
        (429, {"Retry-After": "15"}, ProviderErrorKind.RATE_LIMITED, 15),
        (503, {}, ProviderErrorKind.UNAVAILABLE, None),
        (401, {}, ProviderErrorKind.AUTH, None),
        (400, {}, ProviderErrorKind.BAD_REQUEST, None),
    ],
)
async def test_openai_compat_error_classification(
    status_code: int,
    headers: dict[str, str],
    expected_kind: ProviderErrorKind,
    expected_retry: int | None,
) -> None:
    respx.post("https://api.groq.com/openai/v1/chat/completions").mock(
        return_value=httpx.Response(
            status_code,
            headers=headers,
            json={"error": {"message": "upstream failure"}},
        )
    )

    async with httpx.AsyncClient() as http:
        provider = OpenAICompatibleProvider(
            name="groq",
            base_url="https://api.groq.com/openai/v1",
            api_key="gsk_test",
            http_client=http,
        )
        req = ChatCompletionRequest(
            model="auto",
            messages=[ChatMessage(role="user", content="Ping")],
        )
        with pytest.raises(ProviderError) as exc_info:
            await provider.chat(req, "llama-3.3-70b-versatile")

    assert exc_info.value.kind is expected_kind
    assert exc_info.value.retry_after_seconds == expected_retry


async def test_registry_skips_missing_api_keys() -> None:
    settings = Settings(groq_api_key="only-groq-set", gemini_api_key=None, openrouter_api_key=None)
    cfg = get_gateway_config()
    async with httpx.AsyncClient() as http:
        registry = build_provider_registry(cfg, settings, http)

    assert list(registry.keys()) == ["groq"]