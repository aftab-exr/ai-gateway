"""On-demand discovery for isolated provider credentials (no generation calls)."""

import asyncio
import hashlib
import json
import math
import time
from collections import OrderedDict
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

import httpx
from pydantic import BaseModel

from app.core.config import GatewayConfig
from app.core.errors import GatewayError
from app.schemas.openai import ChatCompletionRequest
from app.services.model_metadata import PublicModelMetadata, lookup, positive_int

PricingPolicy = Literal["verified_free", "allow_unverified", "any"]
Pricing = Literal["catalog_free", "paid", "unknown"]
ProviderName = Literal["groq", "gemini", "openrouter", "nvidia"]
PROVIDERS = ("groq", "gemini", "openrouter", "nvidia")
BYOK_ALIASES = ("free", "coding", "coding-long")
LONG_CONTEXT = 32768


class DiscoveredModel(BaseModel):
    id: str
    provider: str
    model: str
    name: str
    pricing: Pricing = "unknown"
    context_length: int | None = None
    max_output_tokens: int | None = None
    metadata_source: str = "provider"
    supports_tools: bool | None = None
    supports_vision: bool | None = None


@dataclass
class CatalogResult:
    models: list[DiscoveredModel]
    error: str | None = None


def _pricing(provider: str, row: dict[str, Any]) -> Pricing:
    if provider != "openrouter":
        # Model catalogs cannot identify the account's billing tier.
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
                "orpheus",
                "nano-banana",
                "gemini-omni",
            )
        ):
            continue
        if provider == "gemini" and model.endswith("-image"):
            continue
        params = row.get("supported_parameters")
        tools = "tools" in params if isinstance(params, list) else None
        capabilities = row.get("capabilities")
        if tools is None:
            candidate = row.get("supports_tools")
            if not isinstance(candidate, bool) and isinstance(capabilities, dict):
                candidate = capabilities.get("tool_call")
            tools = candidate if isinstance(candidate, bool) else None
        context = positive_int(row.get("context_length")) or positive_int(row.get("context_window"))
        top = row.get("top_provider")
        output_limit = (
            positive_int(row.get("max_completion_tokens"))
            or positive_int(row.get("max_output_tokens"))
            or (positive_int(top.get("max_completion_tokens")) if isinstance(top, dict) else None)
        )
        title = row.get("name")
        item = DiscoveredModel(
            id=f"{provider}/{model}",
            provider=provider,
            model=model,
            name=title[:180] if isinstance(title, str) else model,
            pricing=_pricing(provider, row),
            context_length=context,
            max_output_tokens=output_limit,
            supports_tools=tools,
            supports_vision=("image" in inputs) if inputs else None,
        )
        items[item.id] = item
        if len(items) >= 2000:
            break
    return list(items.values())


class ModelCatalog:
    def __init__(
        self,
        config: GatewayConfig,
        http: httpx.AsyncClient,
        ttl: int = 300,
        *,
        metadata_enabled: bool = True,
    ) -> None:
        self.config = config
        self.http = http
        self.ttl = ttl
        self.metadata_enabled = metadata_enabled
        self.metadata = PublicModelMetadata()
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
        results = await asyncio.gather(
            *(
                self.fetch(scope, provider, key, refresh=refresh)
                for provider, key in credentials.items()
            )
        )
        if not self.metadata_enabled or not any(result.models for result in results):
            return results
        # Public metadata can *only* enrich models the authenticated provider returned.
        public = await self.metadata.get(self.http)
        return [
            CatalogResult([enrich_model(model, public) for model in result.models], result.error)
            for result in results
        ]

    def invalidate(self, scope: str, provider: str) -> None:
        for key in list(self.cache):
            if key[:2] == (scope, provider):
                del self.cache[key]


def enrich_model(model: DiscoveredModel, public: dict[str, Any]) -> DiscoveredModel:
    entry = lookup(public, model.provider, model.model)
    if not entry:
        return model
    limits = entry.get("limit")
    modalities = entry.get("modalities")
    updates: dict[str, Any] = {}
    if isinstance(limits, dict):
        if model.context_length is None and (context := positive_int(limits.get("context"))):
            updates["context_length"] = context
        if model.max_output_tokens is None and (output := positive_int(limits.get("output"))):
            updates["max_output_tokens"] = output
    if model.supports_tools is None and isinstance(entry.get("tool_call"), bool):
        updates["supports_tools"] = entry["tool_call"]
    if model.supports_vision is None and isinstance(modalities, dict):
        inputs = modalities.get("input")
        if isinstance(inputs, list):
            updates["supports_vision"] = "image" in inputs
    if not updates:
        return model
    # Do not ingest price/account entitlement or add models from a third party.
    updates["metadata_source"] = "provider + models.dev"
    return model.model_copy(update=updates)


@dataclass(frozen=True)
class RequestBudget:
    context: int
    output: int | None


def request_budget(body: ChatCompletionRequest) -> RequestBudget:
    # Tokenizers vary; count serialized text, tool schemas, and prior tool results.
    # Approximate routing guard, not tokenization or a provider quota calculation.
    messages = [m.model_dump(exclude_none=True) for m in body.messages]
    images = 0
    for message in messages:
        content = message.get("content")
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "image_url":
                    # Base64 transport bytes are not text tokens.
                    part["image_url"] = {"url": "[image]"}
                    images += 1
    payload = {"messages": messages, "tools": body.tools, "response_format": body.response_format}
    size = len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    requested = [
        n for n in (body.max_completion_tokens, body.max_tokens) if n is not None and n > 0
    ]
    output = max(requested) if requested else None
    return RequestBudget(math.ceil(size / 3) + 32 + 1024 * images + (output or 1024), output)


def aggregate_limit(
    models: list[DiscoveredModel], field: Literal["context_length", "max_output_tokens"]
) -> int | None:
    values = [
        model.context_length if field == "context_length" else model.max_output_tokens
        for model in models
    ]
    if not values or any(value is None for value in values):
        return None
    return min(value for value in values if value is not None)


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
    budget: RequestBudget | None = None,
) -> list[DiscoveredModel]:
    """Select one eligible model per provider, respecting the estimated request budget."""
    if alias == "free":
        policy = "verified_free"
    coding = alias in {"coding", "coding-long"}
    if coding:
        tools = True
    eligible = eligible_models(models, policy, tools=tools, vision=vision)
    if alias == "coding-long":
        eligible = [m for m in eligible if (m.context_length or 0) >= LONG_CONTEXT]
    if budget is not None:
        eligible = [
            m
            for m in eligible
            if (m.context_length is None or m.context_length >= budget.context)
            and (
                budget.output is None
                or m.max_output_tokens is None
                or m.max_output_tokens >= budget.output
            )
        ]
    prefs = config.aliases.get(alias, config.aliases.get("auto", []))
    order = list(dict.fromkeys([p.provider for p in prefs] + list(PROVIDERS)))
    by_id = {m.id: m for m in eligible}
    selected: list[DiscoveredModel] = []

    def coding_rank(m: DiscoveredModel) -> tuple[int, int, bool, str]:
        return (
            -(m.context_length or 0),
            -(m.max_output_tokens or 0),
            m.pricing != "catalog_free",
            m.id,
        )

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
        if coding:
            # A coding agent benefits from context more than arbitrary configured IDs.
            alternatives.sort(key=coding_rank)
            if alternatives:
                selected.append(alternatives[0])
            continue
        # Keep existing auto/fast/smart preferences, but skip known non-fitting targets.
        alternatives.sort(
            key=lambda m: (m.pricing != "catalog_free", -(m.context_length or 0), m.model)
        )
        if preferred is not None:
            selected.append(preferred)
        elif alternatives:
            selected.append(alternatives[0])
    if coding:
        selected.sort(key=coding_rank)
    # Unknown limits are not necessarily small; prefer reported fitting limits when possible.
    if budget is not None:
        selected.sort(key=lambda m: m.context_length is None)
    return selected


def model_not_available() -> GatewayError:
    return GatewayError(
        "No eligible discovered model. Connect a provider, refresh its catalog, "
        "review pricing/capabilities, or reduce the request context/output budget.",
        status_code=400,
        error_type="invalid_request_error",
        code="no_eligible_model",
    )
