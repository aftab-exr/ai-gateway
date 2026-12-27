"""Media discovery and transport. Never route media through chat or retry a generation."""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import json
import re
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any, Literal, TypeGuard
from urllib.parse import urlsplit

import httpx
from cryptography.fernet import InvalidToken
from pydantic import BaseModel

from app.core.config import Settings
from app.core.errors import GatewayError
from app.services.byok import ByokService, Profile
from app.services.model_catalog import Pricing, PricingPolicy

Kind = Literal["image", "video", "tts", "stt"]
OR_PATHS: dict[Kind, str] = {
    "image": "/images/models",
    "video": "/videos/models",
    "tts": "/audio/speech/models",
    "stt": "/audio/transcriptions/models",
}
GEMINI = "https://generativelanguage.googleapis.com/v1beta"
NVIDIA_IMAGE = "https://ai.api.nvidia.com/v1/genai/black-forest-labs/flux.2-klein-4b"
NVIDIA_IMAGE_MODEL = "black-forest-labs/flux.2-klein-4b"
MAX_RESPONSE = 40 * 1024 * 1024
MAX_AUDIO = 10 * 1024 * 1024
ID_PATTERN = re.compile(r"^[A-Za-z0-9_.:/-]{1,230}$")
IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}
AUDIO_TYPES = {
    "audio/wav",
    "audio/x-wav",
    "audio/mpeg",
    "audio/mp3",
    "audio/ogg",
    "audio/flac",
    "audio/x-flac",
    "audio/webm",
}


class MediaModel(BaseModel):
    id: str
    provider: str
    model: str
    name: str
    kind: Kind
    pricing: Pricing
    note: str = ""
    voices: list[str] = []
    formats: list[str] = []
    durations: list[int] = []
    resolutions: list[str] = []
    aspect_ratios: list[str] = []
    pricing_skus: dict[str, str] = {}
    # Operator-only local NIM configured separately from hosted NVIDIA API.
    local_nim: bool = False


class MediaCatalog(BaseModel):
    data: list[MediaModel]
    errors: dict[str, str]
    pricing_policy: PricingPolicy


def fail(message: str, code: str = "media_invalid", status: int = 400) -> GatewayError:
    return GatewayError(message, status_code=status, error_type="media_error", code=code)


def bearer(secret: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {secret}"}


def rows(data: Any, field: str = "data") -> list[dict[str, Any]]:
    value = data.get(field) if isinstance(data, dict) else None
    if not isinstance(value, list):
        raise fail("Upstream media catalog returned an invalid response.", "media_upstream", 502)
    return [item for item in value if isinstance(item, dict)][:2000]


def valid_id(value: Any) -> TypeGuard[str]:
    return isinstance(value, str) and bool(ID_PATTERN.fullmatch(value)) and ".." not in value


def strings(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)][:200]


def values(params: Any, name: str) -> list[str]:
    if not isinstance(params, dict):
        return []
    entry = params.get(name)
    return strings(entry.get("values")) if isinstance(entry, dict) else strings(entry)


def pricing_skus(row: Mapping[str, Any]) -> dict[str, str]:
    raw = row.get("pricing_skus")
    if not isinstance(raw, dict):
        raw = row.get("pricing")
    return {str(k)[:100]: str(v)[:100] for k, v in raw.items()} if isinstance(raw, dict) else {}


def or_price(kind: Kind, name: str, prices: Mapping[str, str]) -> Pricing:
    try:
        amounts = [Decimal(v) for v in prices.values()]
        if any(not v.is_finite() or v != 0 for v in amounts):
            return "paid"
    except (InvalidOperation, ValueError):
        return "paid"
    # OpenRouter documents explicit free variants for images and audio. Video
    # requires both a free variant and a zero-valued media pricing SKU list.
    if name.endswith(":free") and (
        kind != "video" or bool(amounts) and all(v.is_finite() and v == 0 for v in amounts)
    ):
        return "catalog_free"
    # Do not infer free generation from text token prices or absent pricing.
    return "paid"


def allowed(model: MediaModel, policy: PricingPolicy) -> bool:
    return (
        model.pricing == "catalog_free"
        or policy == "any"
        or (model.pricing == "unknown" and policy == "allow_unverified")
    )


def model_entry(
    provider: str, model: str, kind: Kind, pricing: Pricing, **kwargs: Any
) -> MediaModel:
    return MediaModel(
        id=f"{provider}/{model}",
        provider=provider,
        model=model,
        name=str(kwargs.pop("name", model))[:180],
        kind=kind,
        pricing=pricing,
        **kwargs,
    )


async def upstream(
    http: httpx.AsyncClient,
    method: str,
    url: str,
    headers: dict[str, str],
    *,
    timeout: float = 30,
    max_bytes: int = MAX_RESPONSE,
    **kwargs: Any,
) -> httpx.Response:
    """Bound memory; never relay raw provider errors, secrets or redirects."""
    try:
        async with http.stream(
            method,
            url,
            headers=headers,
            timeout=timeout,
            follow_redirects=False,
            **kwargs,
        ) as response:
            if not response.is_success:
                status = response.status_code
                code = status if status in (400, 401, 402, 403, 404, 413, 429) else 502
                raise fail(
                    f"Provider returned HTTP {status}. Check model access, parameters, "
                    "quota and billing. Generation is never automatically retried.",
                    "media_upstream",
                    code,
                )
            data = bytearray()
            async for chunk in response.aiter_bytes():
                data.extend(chunk)
                if len(data) > max_bytes:
                    raise fail("Media response exceeds the gateway size limit.", "media_limit", 413)
            return httpx.Response(
                status_code=response.status_code,
                headers={"content-type": response.headers.get("content-type", "")},
                content=bytes(data),
            )
    except httpx.HTTPError as exc:
        raise fail(
            "Provider connection interrupted or timed out. It may have accepted the job; "
            "check provider usage before retrying.",
            "media_upstream",
            502,
        ) from exc


def object_json(response: httpx.Response) -> dict[str, Any]:
    try:
        data = response.json()
        if isinstance(data, dict):
            return data
    except ValueError:
        pass
    raise fail("Unexpected upstream response.", "media_upstream", 502)


def gemini_headers(secret: str) -> dict[str, str]:
    return {"x-goog-api-key": secret, "Api-Revision": "2026-05-20"}


def gemini_parts(data: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for step in data.get("steps", []):
        if not isinstance(step, dict) or step.get("type") != "model_output":
            continue
        for part in step.get("content", []):
            if isinstance(part, dict) and part.get("type") == kind:
                result.append(part)
    return result


async def gemini_interaction(
    svc: ByokService,
    secret: str,
    body: dict[str, Any],
) -> dict[str, Any]:
    r = await upstream(
        svc.http, "POST", GEMINI + "/interactions", gemini_headers(secret), json=body, timeout=180
    )
    return object_json(r)


async def discover(
    svc: ByokService,
    profile: Profile,
    settings: Settings,
    kind: Kind,
) -> MediaCatalog:
    models: list[MediaModel] = []
    errors: dict[str, str] = {}

    async def provider_models(provider: str, secret: str) -> list[MediaModel]:
        if provider == "openrouter":
            base = svc.config.providers[provider].base_url.rstrip("/")
            r = await upstream(
                svc.http, "GET", base + OR_PATHS[kind], bearer(secret), max_bytes=8 * 1024 * 1024
            )
            out = []
            for row in rows(object_json(r)):
                mid = row.get("id")
                if not valid_id(mid):
                    continue
                params = row.get("supported_parameters")
                prices = pricing_skus(row)
                out.append(
                    model_entry(
                        provider,
                        mid,
                        kind,
                        or_price(kind, mid, prices),
                        name=row.get("name") or mid,
                        pricing_skus=prices,
                        voices=values(params, "voice"),
                        formats=values(params, "response_format"),
                        durations=[
                            v
                            for v in (row.get("supported_durations") or [])
                            if isinstance(v, int) and not isinstance(v, bool) and 0 < v <= 60
                        ],
                        resolutions=strings(row.get("supported_resolutions")),
                        aspect_ratios=strings(row.get("supported_aspect_ratios")),
                        note="Explicit free catalog variant"
                        if or_price(kind, mid, prices) == "catalog_free"
                        else "Provider charges may apply; inspect model pricing.",
                    )
                )
            return out
        if provider == "groq" and kind in ("tts", "stt"):
            base = svc.config.providers[provider].base_url.rstrip("/")
            res = await upstream(svc.http, "GET", base + "/models", bearer(secret))
            result = []
            for row in rows(object_json(res)):
                mid = row.get("id")
                if not valid_id(mid) or row.get("active") is False:
                    continue
                if kind == "stt" and mid in ("whisper-large-v3", "whisper-large-v3-turbo"):
                    result.append(
                        model_entry(
                            provider,
                            mid,
                            kind,
                            "unknown",
                            note="Groq free-tier quota may apply; account-dependent.",
                        )
                    )
                elif kind == "tts" and mid in (
                    "canopylabs/orpheus-v1-english",
                    "canopylabs/orpheus-arabic-saudi",
                ):
                    result.append(
                        model_entry(
                            provider,
                            mid,
                            kind,
                            "unknown",
                            formats=["wav"],
                            voices=["troy"] if mid.endswith("english") else [],
                            note="Check Groq TTS terms, available voices and account quota.",
                        )
                    )
            return result
        if provider == "gemini" and kind in ("image", "video", "tts"):
            # Native Gemini list; not the OpenAI chat-compatibility catalog.
            r = await upstream(
                svc.http,
                "GET",
                GEMINI + "/models",
                gemini_headers(secret),
                params={"pageSize": 1000},
            )
            result = []
            for row in rows(object_json(r), "models"):
                mid = str(row.get("name", "")).removeprefix("models/")
                if not valid_id(mid):
                    continue
                if kind == "image" and (
                    "nano-banana" in mid or (mid.startswith("gemini-") and mid.endswith("-image"))
                ):
                    result.append(model_entry(provider, mid, kind, "paid"))
                elif kind == "video" and mid == "gemini-omni-1.2-flash":
                    result.append(
                        model_entry(
                            provider,
                            mid,
                            kind,
                            "paid",
                            note="Gemini Omni generates video with audio.",
                        )
                    )
                elif kind == "tts" and mid.startswith("gemini-") and mid.endswith("-tts"):
                    result.append(
                        model_entry(
                            provider,
                            mid,
                            kind,
                            "unknown",
                            voices=["Kore", "Puck", "Charon"],
                            formats=["wav"],
                        )
                    )
            if kind == "video" and not result:
                result.append(
                    model_entry(
                        provider,
                        "gemini-omni-1.2-flash",
                        kind,
                        "paid",
                        note="Documented Interactions model; account access not confirmed.",
                    )
                )
            return result
        if provider == "nvidia":
            result = []
            if kind == "image":
                # Catalog-documented trial endpoint; account entitlement cannot be
                # inferred and checking it with a POST would consume credits.
                result.append(
                    model_entry(
                        provider,
                        NVIDIA_IMAGE_MODEL,
                        kind,
                        "unknown",
                        note="NVIDIA hosted trial (availability/quota not verified for your key).",
                    )
                )
            return result
        return []

    async def load(provider: str, secret: str) -> None:
        try:
            models.extend(await provider_models(provider, secret))
        except (GatewayError, ValueError, TypeError, KeyError):
            errors[provider] = "Media catalog unavailable; refresh or check provider configuration."

    async def load_local_nim() -> None:
        # Only Community Lite operators may configure a private NIM. No cloud
        # credential is required or forwarded to an operator-configured origin.
        nim_base = (
            settings.nvidia_image_nim_url
            if kind == "image"
            else settings.nvidia_video_nim_url
            if kind == "video"
            else None
        )
        if settings.gateway_mode != "local" or not nim_base:
            return
        try:
            r = await upstream(svc.http, "GET", nim_base.rstrip("/") + "/models", {})
            for row in rows(object_json(r)):
                mid = row.get("id")
                if valid_id(mid):
                    models.append(
                        model_entry(
                            "nvidia-local",
                            mid,
                            kind,
                            "unknown",
                            local_nim=True,
                            note="Self-hosted NIM; GPU/hosting costs may apply.",
                            durations=[4] if kind == "video" else [],
                            resolutions=["480p"] if kind == "video" else [],
                        )
                    )
        except (GatewayError, ValueError, TypeError, KeyError):
            errors["nvidia-local"] = "Private NIM unavailable; check the configured GPU service."

    await asyncio.gather(load_local_nim(), *(load(p, s) for p, s in profile.credentials.items()))

    return MediaCatalog(
        data=sorted(
            models,
            key=lambda m: (
                {"catalog_free": 0, "unknown": 1, "paid": 2}[m.pricing],
                m.id,
            ),
        ),
        errors=errors,
        pricing_policy=profile.policy,
    )


async def select(
    svc: ByokService,
    profile: Profile,
    settings: Settings,
    kind: Kind,
    model_id: str,
    consent: bool,
) -> MediaModel:
    catalog = await discover(svc, profile, settings, kind)
    chosen = next((m for m in catalog.data if m.id == model_id), None)
    if chosen is None:
        raise fail("Model not found in your connected media catalog.", "media_model_unavailable")
    if not allowed(chosen, profile.policy):
        raise fail(
            "Your BYOK pricing policy blocks this model. Change it in Providers.",
            "media_policy",
            403,
        )
    if chosen.pricing != "catalog_free" and not consent:
        raise fail(
            "This request may incur charges. Explicit X-Media-Allow-Charges: true required.",
            "media_consent_required",
            403,
        )
    return chosen


def safe_b64(value: Any) -> bytes:
    if not isinstance(value, str) or len(value) > MAX_RESPONSE:
        raise fail("Invalid or oversized media data.", "media_upstream", 502)
    try:
        return base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise fail("Invalid encoded media data.", "media_upstream", 502) from exc


def image_data(data: Any, *, nvidia: bool = False) -> list[dict[str, str]]:
    if not isinstance(data, list):
        data = [data]
    result = []
    for row in data[:4]:
        if not isinstance(row, dict):
            continue
        encoded = row.get("b64_json") or row.get("data") or row.get("base64")
        media = row.get("media_type") or row.get("mime_type") or "image/png"
        if nvidia and isinstance(encoded, str) and encoded.startswith("data:image/"):
            signature, _, encoded = encoded.partition(",")
            media = signature.removeprefix("data:").split(";")[0]
        if media in IMAGE_TYPES and encoded:
            binary = safe_b64(encoded)
            if binary:
                result.append({"b64_json": str(encoded), "media_type": str(media)})
    if not result:
        raise fail("Provider returned no supported raster image.", "media_upstream", 502)
    return result


def job_token(svc: ByokService, key_id: str, secret: str, remote_id: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,230}", remote_id):
        raise fail("Invalid provider video job ID.", "media_upstream", 502)
    data = [key_id, hashlib.sha256(secret.encode()).hexdigest(), remote_id]
    return svc.cipher.encrypt(json.dumps(data).encode()).decode()


def job_id(svc: ByokService, key_id: str, secret: str, token: str) -> str:
    try:
        owner, fingerprint, remote = json.loads(svc.cipher.decrypt(token.encode(), ttl=172800))
        if (
            owner != key_id
            or fingerprint != hashlib.sha256(secret.encode()).hexdigest()
            or not isinstance(remote, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,230}", remote)
        ):
            raise ValueError("Job scope mismatch")
        return str(remote)
    except (TypeError, ValueError, InvalidToken) as exc:
        raise fail("Unknown or expired video job.", "media_job_not_found", 404) from exc


def video_status(data: dict[str, Any], token: str) -> dict[str, Any]:
    status = data.get("status")
    if status not in (
        "queued",
        "pending",
        "processing",
        "in_progress",
        "running",
        "completed",
        "failed",
        "cancelled",
        "expired",
        "submitted",
    ):
        status = "processing"
    urls = []
    # Only provider-signed URLs are returned to the owning client. Never send
    # keys or perform server-side requests to arbitrary provider-returned URLs.
    for url in strings(data.get("urls"))[:4]:
        parsed = urlsplit(url)
        if (
            parsed.scheme == "https"
            and parsed.hostname
            and not parsed.username
            and not parsed.password
        ):
            urls.append(url)
    return {"id": token, "status": status, "urls": urls if status == "completed" else []}
