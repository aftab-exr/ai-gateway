# backend/app/providers/gemini.py
from typing import Any

from app.providers.openai_compat import OpenAICompatibleProvider


class GeminiProvider(OpenAICompatibleProvider):
    def sanitize_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        # Gemini's OpenAI compatibility layer does not support frequency/presence penalties
        payload.pop("frequency_penalty", None)
        payload.pop("presence_penalty", None)
        return payload