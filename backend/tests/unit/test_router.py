import httpx
import pytest

from app.core.config import AliasTarget, GatewayConfig, ProviderConfig
from app.core.errors import GatewayError
from app.providers.base import Provider
from app.providers.openai_compat import OpenAICompatibleProvider
from app.services.router import Router


def _make_providers(http: httpx.AsyncClient) -> dict[str, Provider]:
    return {
        "groq": OpenAICompatibleProvider(
            name="groq",
            base_url="https://api.groq.com/openai/v1",
            api_key="gsk-test",
            http_client=http,
        ),
        "gemini": OpenAICompatibleProvider(
            name="gemini",
            base_url="https://generativelanguage.googleapis.com/v1beta/openai",
            api_key="gem-test",
            http_client=http,
        ),
    }


async def test_router_resolves_alias_in_configured_order() -> None:
    cfg = GatewayConfig(
        providers={
            "groq": ProviderConfig(
                base_url="https://api.groq.com/openai/v1",
                api_key_env="GROQ_API_KEY",
                timeout_seconds=15.0,
            ),
            "gemini": ProviderConfig(
                base_url="https://generativelanguage.googleapis.com/v1beta/openai",
                api_key_env="GEMINI_API_KEY",
                timeout_seconds=25.0,
            ),
            "openrouter": ProviderConfig(
                base_url="https://openrouter.ai/api/v1",
                api_key_env="OPENROUTER_API_KEY",
                timeout_seconds=35.0,
            ),
        },
        aliases={
            "auto": [
                AliasTarget(provider="groq", model="llama-3.3-70b-versatile"),
                AliasTarget(provider="openrouter", model="unconfigured/model:free"),
                AliasTarget(provider="gemini", model="gemini-2.5-flash"),
            ]
        },
    )

    async with httpx.AsyncClient() as http:
        router = Router(cfg, _make_providers(http))
        targets = router.resolve("auto")

    assert [(t.provider_name, t.model, t.timeout_seconds) for t in targets] == [
        ("groq", "llama-3.3-70b-versatile", 15.0),
        ("gemini", "gemini-2.5-flash", 25.0),
    ]


async def test_router_explicit_mode_returns_single_target() -> None:
    cfg = GatewayConfig(
        providers={
            "groq": ProviderConfig(
                base_url="https://api.groq.com/openai/v1",
                api_key_env="GROQ_API_KEY",
            )
        }
    )
    async with httpx.AsyncClient() as http:
        router = Router(cfg, _make_providers(http))
        targets = router.resolve("groq/llama-3.1-8b-instant")

    assert len(targets) == 1
    assert targets[0].provider_name == "groq"
    assert targets[0].model == "llama-3.1-8b-instant"


async def test_router_raises_400_on_unknown_model() -> None:
    cfg = GatewayConfig()
    async with httpx.AsyncClient() as http:
        router = Router(cfg, _make_providers(http))
        with pytest.raises(GatewayError) as exc_info:
            router.resolve("nonexistent-alias")

    assert exc_info.value.status_code == 400