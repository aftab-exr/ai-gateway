import logging
import os

import httpx

from app.core.config import GatewayConfig, Settings
from app.providers.base import Provider
from app.providers.gemini import GeminiProvider
from app.providers.groq import GroqProvider
from app.providers.openai_compat import OpenAICompatibleProvider
from app.providers.openrouter import OpenRouterProvider

logger = logging.getLogger(__name__)


def _resolve_api_key(env_name: str, settings: Settings) -> str | None:
    attr_value = getattr(settings, env_name.lower(), None)
    if isinstance(attr_value, str) and attr_value.strip():
        return attr_value.strip()
    env_value = os.getenv(env_name)
    if env_value and env_value.strip():
        return env_value.strip()
    return None


def build_provider_registry(
    gateway_config: GatewayConfig,
    settings: Settings | None,
    http_client: httpx.AsyncClient,
    *, credentials: dict[str, str] | None = None,
) -> dict[str, Provider]:
    registry: dict[str, Provider] = {}

    for name, cfg in gateway_config.providers.items():
        api_key = (
            credentials.get(name) if credentials is not None else
            _resolve_api_key(cfg.api_key_env, settings) if settings is not None else None
        )
        if not api_key:
            if credentials is not None:
                continue
            logger.warning(
                "Skipping provider '%s': missing API key in env '%s'",
                name,
                cfg.api_key_env,
            )
            continue

        if name == "groq":
            provider: Provider = GroqProvider(
                name=name,
                base_url=cfg.base_url,
                api_key=api_key,
                http_client=http_client,
                default_timeout=cfg.timeout_seconds,
            )
        elif name == "gemini":
            provider = GeminiProvider(
                name=name,
                base_url=cfg.base_url,
                api_key=api_key,
                http_client=http_client,
                default_timeout=cfg.timeout_seconds,
            )
        elif name == "openrouter":
            provider = OpenRouterProvider(
                name=name,
                base_url=cfg.base_url,
                api_key=api_key,
                http_client=http_client,
                default_timeout=cfg.timeout_seconds,
            )
        else:
            provider = OpenAICompatibleProvider(
                name=name,
                base_url=cfg.base_url,
                api_key=api_key,
                http_client=http_client,
                default_timeout=cfg.timeout_seconds,
            )

        registry[name] = provider

    return registry