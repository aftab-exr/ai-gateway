"""On-demand discovery for isolated provider credentials (no generation calls)."""

import asyncio
import hashlib
import time
from collections import OrderedDict
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

import httpx
from pydantic import BaseModel

from app.core.config import GatewayConfig
from app.core.errors import GatewayError

PricingPolicy = Literal["verified_free", "allow_unverified", "any"]
Pricing = Literal["catalog_free", "paid", "unknown"]
PROVIDERS = ("groq", "gemini", "openrouter")


class DiscoveredModel(BaseModel):
    id: str
    provider: str
    model: str
    name: str
    pricing: Pricing = "unknown"
    context_length: int | None = None
    supports_tools: bool | None = None
    supports_vision: bool | None = None


@dataclass
class CatalogResult:
    models: list[DiscoveredModel]
    error: str | None = None


def _pricing(provider: str, row: dict[str, Any]) -> Pricing:
    if provider != "openrouter":
        # A catalog entry from Groq/Gemini cannot identify the account's billing tier.
        return "unknown"
    price = row.get("pricing")
    if not isinstance(price, dict) or not {"prompt", "completion"} <= price.keys():
        return "unknown"
    try:
        values = [Decimal(str(v)) for v in price.values()]
        if not values or any(not v.is_finite() or v < 0 for v in values):
            return "unknown"
        if not all(v == 0 for v in values):
            return "paid"
        model_id = row.get("id", "")
        return (
            "catalog_free"
            if model_id.endswith(":free") or model_id == "openrouter/free"
            else "unknown"
        )
    except (InvalidOperation, ValueError, TypeError):
        return "unknown"


def parse_catalog(provider: str, data: Any) -> list[DiscoveredModel]:
    if not isinstance(data, dict) or not isinstance(data.get("data"), list):
        raise ValueError("Invalid model catalog")
    items: dict[str, DiscoveredModel] = {}
    for row in data["data"]:
        if not isinstance(row, dict):
            continue
        model = row.get("id")
        if not isinstance(model, str) or not model or len(model) > 240:
            continue
        if provider == "gemini":
            model = model.removeprefix("models/")
        if row.get("active") is False:
            continue
        architecture = row.get("architecture")
        output = architecture.get("output_modalities", []) if isinstance(architecture, dict) else []
        inputs = architecture.get("input_modalities", []) if isinstance(architecture, dict) else []
        if output and "text" not in output:
            continue
        # Groq/Gemini's compatibility list can also contain non-chat models.
        if any(
            term in model.lower()
            for term in (
                "embed",
                "whisper",
                "tts",
                "speech",
                "rerank",
                "imagen",
                "veo",
                "transcri",
            )
        ):
            continue
        params = row.get("supported_parameters")
        tools = "tools" in params if isinstance(params, list) else None
        context = row.get("context_length") or row.get("context_window")
        title = row.get("name")
        item = DiscoveredModel(
            id=f"{provider}/{model}",
            provider=provider,
            model=model,
            name=title[:180] if isinstance(title, str) else model,
            pricing=_pricing(provider, row),
            context_length=context if isinstance(context, int) and context > 0 else None,
            supports_tools=tools,
            supports_vision=("image" in inputs) if inputs else None,
        )
        items[item.id] = item
        if len(items) >= 2000:
            break
    return list(items.values())


class ModelCatalog:
    def __init__(self, config: GatewayConfig, http: httpx.AsyncClient, ttl: int = 300) -> None:
        self.config = config
        self.http = http
        self.ttl = ttl
        self.cache: OrderedDict[tuple[str, str, str], tuple[float, CatalogResult]] = OrderedDict()
        self.concurrent = asyncio.Semaphore(12)

    async def fetch(
        self,
        scope: str,
        provider: str,
        secret: str,
        *,
        refresh: bool = False,
        validate: bool = False,
    ) -> CatalogResult:
        cache_key = (scope, provider, hashlib.sha256(secret.encode()).hexdigest())
        cached = self.cache.get(cache_key)
        if not refresh and not validate and cached and cached[0] > time.monotonic():
            self.cache.move_to_end(cache_key)
            return cached[1]

        # Only server-configured provider origins are accepted; no user-defined URL.
        cfg = self.config.providers[provider]
        headers = {"Authorization": f"Bearer {secret}"}
        try:
            async with self.concurrent:
                if validate and provider == "openrouter":
                    check = await self.http.get(
                        cfg.base_url.rstrip("/") + "/key",
                        headers=headers,
                        timeout=10,
                    )
                    check.raise_for_status()
                response = await self.http.get(
                    cfg.base_url.rstrip("/") + "/models",
                    headers=headers,
                    timeout=10,
                )
                response.raise_for_status()
                result = CatalogResult(parse_catalog(provider, response.json()))
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            result = CatalogResult([], f"Provider catalog returned HTTP {code}")
        except (httpx.HTTPError, ValueError):
            result = CatalogResult([], "Provider catalog unavailable or invalid")
        # Do not expose provider error bodies or credentials.
        self.cache[cache_key] = (
            time.monotonic() + (self.ttl if result.error is None else 20),
            result,
        )
        self.cache.move_to_end(cache_key)
        while len(self.cache) > 256:
            self.cache.popitem(last=False)
        return result

    async def discover(
        self,
        scope: str,
        credentials: dict[str, str],
        *,
        refresh: bool = False,
    ) -> list[CatalogResult]:
        return await asyncio.gather(
            *(
                self.fetch(scope, provider, key, refresh=refresh)
                for provider, key in credentials.items()
            )
        )

    def invalidate(self, scope: str, provider: str) -> None:
        for key in list(self.cache):
            if key[:2] == (scope, provider):
                del self.cache[key]


def policy_allows(model: DiscoveredModel, policy: PricingPolicy) -> bool:
    if policy == "any":
        return True
    if policy == "allow_unverified":
        return model.pricing != "paid"
    return model.pricing == "catalog_free"


def eligible_models(
    models: list[DiscoveredModel],
    policy: PricingPolicy,
    *,
    tools: bool = False,
    vision: bool = False,
) -> list[DiscoveredModel]:
    return [
        model
        for model in models
        if policy_allows(model, policy)
        and (not tools or model.supports_tools is True)
        and (not vision or model.supports_vision is True)
    ]


def resolve_alias(
    config: GatewayConfig,
    alias: str,
    models: list[DiscoveredModel],
    policy: PricingPolicy,
    *,
    tools: bool = False,
    vision: bool = False,
) -> list[DiscoveredModel]:
    """Select one eligible model per provider; avoid retrying the same account."""
    if alias == "free":
        policy = "verified_free"
    if alias == "coding":
        tools = True
    eligible = eligible_models(models, policy, tools=tools, vision=vision)
    prefs = config.aliases.get(alias, config.aliases.get("auto", []))
    order = list(dict.fromkeys([p.provider for p in prefs] + list(PROVIDERS)))
    by_id = {m.id: m for m in eligible}
    selected: list[DiscoveredModel] = []
    for provider in order:
        preferred = next(
            (
                by_id[f"{p.provider}/{p.model}"]
                for p in prefs
                if p.provider == provider and f"{p.provider}/{p.model}" in by_id
            ),
            None,
        )
        alternatives = [m for m in eligible if m.provider == provider]
        # Stable deterministic selection, prioritizing catalog-free options.
        alternatives.sort(
            key=lambda m: (
                m.pricing != "catalog_free",
                -(m.context_length or 0),
                m.model,
            )
        )
        if preferred is not None:
            selected.append(preferred)
        elif alternatives:
            selected.append(alternatives[0])
    return selected


def model_not_available() -> GatewayError:
    return GatewayError(
        "No eligible discovered model. Connect a provider, refresh its catalog, "
        "or review the pricing/capability policy.",
        status_code=400,
        error_type="invalid_request_error",
        code="no_eligible_model",
    )
