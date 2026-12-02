# backend/app/providers/openrouter.py
import httpx

from app.providers.openai_compat import OpenAICompatibleProvider


class OpenRouterProvider(OpenAICompatibleProvider):
    def __init__(
        self,
        name: str,
        base_url: str,
        api_key: str,
        http_client: httpx.AsyncClient,
        *,
        default_timeout: float = 40.0,
    ) -> None:
        super().__init__(
            name=name,
            base_url=base_url,
            api_key=api_key,
            http_client=http_client,
            default_timeout=default_timeout,
            default_headers={
                "HTTP-Referer": "https://github.com/ai-gateway",
                "X-Title": "AI Gateway",
            },
        )