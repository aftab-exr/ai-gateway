"""Optional, credential-free metadata enrichment from the public Models.dev catalog."""

import asyncio
import json
import time
from typing import Any

import httpx

METADATA_URL = "https://models.dev/api.json"
MAX_CATALOG_BYTES = 16 * 1024 * 1024
PROVIDER_IDS = {"groq": "groq", "gemini": "google", "openrouter": "openrouter", "nvidia": "nvidia"}


class PublicModelMetadata:
    """One bounded, cached public download per process, never per credential."""

    def __init__(self) -> None:
        self.data: dict[str, Any] = {}
        self.expires = 0.0
        self.lock = asyncio.Lock()

    async def get(self, http: httpx.AsyncClient) -> dict[str, Any]:
        if time.monotonic() < self.expires:
            return self.data
        async with self.lock:
            if time.monotonic() < self.expires:
                return self.data
            try:
                # No provider keys, model IDs, prompts or account details are sent.
                async with (
                    asyncio.timeout(8),
                    http.stream(
                        "GET", METADATA_URL, headers={"Accept": "application/json"}, timeout=5
                    ) as response,
                ):
                    response.raise_for_status()
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        data.extend(chunk)
                        if len(data) > MAX_CATALOG_BYTES:
                            raise ValueError("Public catalog too large")
                parsed = json.loads(data)
                if not isinstance(parsed, dict):
                    raise ValueError("Invalid public catalog")
                self.data = parsed
                self.expires = time.monotonic() + 3600
            except (httpx.HTTPError, ValueError, TimeoutError):
                # Metadata is advisory: failure cannot stop provider discovery.
                self.expires = time.monotonic() + 60
            return self.data


def lookup(data: dict[str, Any], provider: str, model_id: str) -> dict[str, Any]:
    """Exact provider + model match only; do not guess from names or strip versions."""
    source = data.get(PROVIDER_IDS.get(provider, ""), {})
    entries = source.get("models", {}) if isinstance(source, dict) else {}
    entry = entries.get(model_id) if isinstance(entries, dict) else None
    return entry if isinstance(entry, dict) else {}


def positive_int(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and 0 < value <= 100_000_000:
        return value
    return None
