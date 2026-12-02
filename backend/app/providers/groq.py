# backend/app/providers/groq.py
from typing import Any

from app.providers.openai_compat import OpenAICompatibleProvider


class GroqProvider(OpenAICompatibleProvider):
    def sanitize_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        # Groq rejects logprobs / unsupported penalty fields on some models
        payload.pop("logprobs", None)
        payload.pop("top_logprobs", None)
        return payload