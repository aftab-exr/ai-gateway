"""Isolated media APIs. Existing chat routes and aliases remain unchanged."""

from __future__ import annotations

import base64
import io
import time
import uuid
import wave
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, File, Form, Header, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from app.api.byok import require_byok
from app.core.auth import GatewayKeyDep
from app.core.config import Settings
from app.services import media as m
from app.services.byok import ByokService, Profile
from app.services.usage import BackgroundUsageLogger, RequestLogEntry

router = APIRouter(prefix="/v1", tags=["media"])
Consent = Annotated[bool, Header(alias="X-Media-Allow-Charges")]
ModelID = Annotated[str, Field(min_length=1, max_length=244)]
Prompt = Annotated[str, Field(min_length=1, max_length=8000)]


class MediaBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: ModelID


class ImageBody(MediaBody):
    prompt: Prompt
    aspect_ratio: Literal["1:1", "16:9", "9:16"] | None = None


class VideoBody(MediaBody):
    prompt: Prompt
    duration: int | None = Field(default=None, ge=1, le=15)
    aspect_ratio: Literal["16:9", "9:16", "1:1"] | None = None
    resolution: Literal["480p", "720p", "1080p"] | None = None
    # Reference image (no arbitrary URL fetching by the gateway).
    image: str | None = Field(default=None, max_length=7_000_000)


class SpeechBody(MediaBody):
    input: Prompt
    voice: str = Field(min_length=1, max_length=200)
    response_format: Literal["wav", "mp3", "pcm", "flac", "opus"] = "wav"


async def context(request: Request, key: GatewayKeyDep) -> tuple[ByokService, Profile, Settings]:
    svc = require_byok(request, key)
    return svc, await svc.read(key.id), request.app.state.settings


def log(request: Request, key: GatewayKeyDep, model: m.MediaModel, started: float) -> None:
    logger: BackgroundUsageLogger | None = getattr(request.app.state, "usage_logger", None)
    if logger is not None:
        logger.enqueue(
            RequestLogEntry(
                request_id=uuid.uuid4(),
                key_id=key.id,
                requested_model=f"{model.kind}:{model.id}",
                served_provider=model.provider,
                served_model=model.model,
                status="success",
                http_status=200,
                error_kind=None,
                stream=False,
                prompt_tokens=0,
                completion_tokens=0,
                total_tokens=0,
                usage_estimated=False,
                latency_ms=int((time.monotonic() - started) * 1000),
                time_to_first_token_ms=None,
                attempts_count=1,
                fallback_used=False,
            )
        )


@router.get("/media/models", response_model=m.MediaCatalog)
async def models(request: Request, key: GatewayKeyDep, kind: m.Kind = "image") -> m.MediaCatalog:
    svc, profile, settings = await context(request, key)
    return await m.discover(svc, profile, settings, kind)


def base(svc: ByokService, provider: str) -> str:
    return svc.config.providers[provider].base_url.rstrip("/")


def local_base(settings: Settings, kind: m.Kind) -> str:
    url = settings.nvidia_image_nim_url if kind == "image" else settings.nvidia_video_nim_url
    if settings.gateway_mode != "local" or not url:
        raise m.fail("Local NIM is not configured.")
    return url.rstrip("/")


@router.post("/images/generations")
async def images(
    body: ImageBody,
    request: Request,
    key: GatewayKeyDep,
    x_media_allow_charges: Consent = False,
) -> dict[str, Any]:
    started = time.monotonic()
    svc, profile, settings = await context(request, key)
    model = await m.select(svc, profile, settings, "image", body.model, x_media_allow_charges)
    payload: dict[str, Any] = {"model": model.model, "prompt": body.prompt}
    if body.aspect_ratio:
        payload["aspect_ratio"] = body.aspect_ratio
    if model.provider == "openrouter":
        res = await m.upstream(
            svc.http,
            "POST",
            base(svc, "openrouter") + "/images",
            m.bearer(profile.credentials["openrouter"]),
            json=payload,
            timeout=180,
        )
        result = m.image_data(m.object_json(res).get("data"))
    elif model.provider == "gemini":
        fmt: dict[str, Any] = {"type": "image"}
        if body.aspect_ratio:
            fmt["aspect_ratio"] = body.aspect_ratio
        data = await m.gemini_interaction(
            svc,
            profile.credentials["gemini"],
            {
                "model": model.model,
                "input": body.prompt,
                "response_format": fmt,
            },
        )
        result = m.image_data(m.gemini_parts(data, "image"))
    elif model.provider == "nvidia":
        width, height = {"16:9": (1024, 576), "9:16": (576, 1024)}.get(
            body.aspect_ratio or "", (1024, 1024)
        )
        res = await m.upstream(
            svc.http,
            "POST",
            m.NVIDIA_IMAGE,
            m.bearer(profile.credentials["nvidia"]),
            timeout=180,
            json={"prompt": body.prompt, "width": width, "height": height, "steps": 4},
        )
        data = m.object_json(res)
        # NVIDIA GenAI endpoints may return artifacts or image data URLs.
        raw: Any
        if isinstance(data.get("image"), list):
            raw = [{"data": item} for item in data["image"]]
        else:
            raw = data.get("artifacts") or data.get("data") or data
        result = m.image_data(raw, nvidia=True)
    else:
        payload.pop("aspect_ratio", None)
        res = await m.upstream(
            svc.http,
            "POST",
            local_base(settings, "image") + "/images/generations",
            {},
            json=payload,
            timeout=180,
        )
        result = m.image_data(m.object_json(res).get("data"))
    log(request, key, model, started)
    return {"created": int(time.time()), "data": result}


def reference_image(value: str) -> tuple[str, str]:
    header, sep, encoded = value.partition(",")
    mime = header.removeprefix("data:").removesuffix(";base64")
    if (
        not sep
        or mime not in {"image/png", "image/jpeg", "image/webp"}
        or (header != f"data:{mime};base64")
    ):
        raise m.fail("Use a PNG, JPEG or WebP base64 data URL as reference image.")
    raw = m.safe_b64(encoded)
    if len(raw) > 5 * 1024 * 1024:
        raise m.fail("Reference image must be at most 5 MiB.", "media_limit", 413)
    return mime, encoded


@router.post("/videos")
async def videos(
    body: VideoBody,
    request: Request,
    key: GatewayKeyDep,
    x_media_allow_charges: Consent = False,
) -> dict[str, Any]:
    started = time.monotonic()
    svc, profile, settings = await context(request, key)
    model = await m.select(svc, profile, settings, "video", body.model, x_media_allow_charges)
    ref = reference_image(body.image) if body.image else None
    if model.provider == "openrouter":
        payload = body.model_dump(exclude_none=True, exclude={"image"})
        payload["model"] = model.model
        if ref:
            payload["frame_images"] = [
                {"type": "image_url", "frame_type": "first_frame", "image_url": {"url": body.image}}
            ]
        r = await m.upstream(
            svc.http,
            "POST",
            base(svc, "openrouter") + "/videos",
            m.bearer(profile.credentials["openrouter"]),
            json=payload,
            timeout=60,
        )
        data = m.object_json(r)
        remote_id = data.get("id")
        if not isinstance(remote_id, str):
            raise m.fail("Provider did not return a video job ID.", "media_upstream", 502)
        token = m.job_token(svc, str(key.id), profile.credentials["openrouter"], remote_id)
        result = m.video_status(data, token)
    elif model.provider == "gemini":
        prompt = body.prompt
        if body.duration:
            prompt += f" Target duration: {body.duration} seconds."
        inputs = [{"type": "text", "text": prompt}]
        if ref:
            inputs.insert(0, {"type": "image", "mime_type": ref[0], "data": ref[1]})
        video_format: dict[str, Any] = {"type": "video"}
        if body.aspect_ratio:
            video_format["aspect_ratio"] = body.aspect_ratio
        data = await m.gemini_interaction(
            svc,
            profile.credentials["gemini"],
            {
                "model": model.model,
                "input": inputs,
                "response_format": video_format,
            },
        )
        parts = m.gemini_parts(data, "video")
        if not parts:
            raise m.fail("Gemini did not return inline video data.", "media_upstream", 502)
        binary = m.safe_b64(parts[-1].get("data"))
        result = {
            "status": "completed",
            "data": [{"b64_json": base64.b64encode(binary).decode(), "media_type": "video/mp4"}],
        }
    else:
        nim_payload: dict[str, Any] = {
            "model": model.model,
            "prompt": body.prompt,
            "seconds": body.duration or 4,
            "size": "832x480",
        }
        if ref:
            nim_payload["input_reference"] = body.image
        res = await m.upstream(
            svc.http,
            "POST",
            local_base(settings, "video") + "/videos/generations",
            {},
            json=nim_payload,
            timeout=180,
        )
        nim_data = m.object_json(res).get("data")
        if not isinstance(nim_data, dict):
            raise m.fail("NIM did not return inline video data.", "media_upstream", 502)
        binary = m.safe_b64(nim_data.get("b64_json"))
        result = {
            "status": "completed",
            "data": [{"b64_json": base64.b64encode(binary).decode(), "media_type": "video/mp4"}],
        }
    log(request, key, model, started)
    return result


@router.get("/videos/{token}")
async def poll_video(token: str, request: Request, key: GatewayKeyDep) -> dict[str, Any]:
    svc, profile, _ = await context(request, key)
    secret = profile.credentials.get("openrouter")
    if not secret:
        raise m.fail(
            "Connect the original OpenRouter account to poll video.",
            "media_job_not_found",
            404,
        )
    remote = m.job_id(svc, str(key.id), secret, token)
    # Fixed configured provider origin; never accept client-provided polling URLs.
    data = await m.upstream(
        svc.http, "GET", base(svc, "openrouter") + "/videos/" + remote, m.bearer(secret), timeout=20
    )
    return m.video_status(m.object_json(data), token)


@router.get("/videos/{token}/content", response_class=Response)
async def video_content(token: str, request: Request, key: GatewayKeyDep) -> Response:
    svc, profile, _ = await context(request, key)
    secret = profile.credentials.get("openrouter")
    if not secret:
        raise m.fail("Connect the original OpenRouter account.", "media_job_not_found", 404)
    remote = m.job_id(svc, str(key.id), secret, token)
    response = await m.upstream(
        svc.http,
        "GET",
        base(svc, "openrouter") + "/videos/" + remote + "/content",
        m.bearer(secret),
        params={"index": 0},
        timeout=60,
    )
    mime = response.headers.get("content-type", "").split(";")[0]
    if mime != "video/mp4":
        raise m.fail("Provider did not return an MP4 video.", "media_upstream", 502)
    return Response(response.content, media_type=mime, headers={"Cache-Control": "no-store"})


def wav(raw: bytes, sample_rate: int) -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(sample_rate)
        f.writeframes(raw)
    return output.getvalue()


@router.post("/audio/speech", response_class=Response)
async def speech(
    body: SpeechBody,
    request: Request,
    key: GatewayKeyDep,
    x_media_allow_charges: Consent = False,
) -> Response:
    started = time.monotonic()
    svc, profile, settings = await context(request, key)
    model = await m.select(svc, profile, settings, "tts", body.model, x_media_allow_charges)
    if model.provider == "gemini":
        data = await m.gemini_interaction(
            svc,
            profile.credentials["gemini"],
            {
                "model": model.model,
                "input": [
                    {"type": "user_input", "content": [{"type": "text", "text": body.input}]}
                ],
                "response_format": {"type": "audio"},
                "generation_config": {"speech_config": [{"voice": body.voice}]},
            },
        )
        parts = m.gemini_parts(data, "audio")
        if not parts:
            raise m.fail("Gemini returned no audio.", "media_upstream", 502)
        content = m.safe_b64(parts[-1].get("data"))
        if not content.startswith(b"RIFF"):
            content = wav(content, 24000)
        mime = "audio/wav"
    else:
        payload = body.model_dump()
        payload["model"] = model.model
        if model.provider == "groq":
            payload["response_format"] = "wav"
        res = await m.upstream(
            svc.http,
            "POST",
            base(svc, model.provider) + "/audio/speech",
            m.bearer(profile.credentials[model.provider]),
            json=payload,
            timeout=120,
        )
        content = res.content
        mime = res.headers.get("content-type", "").split(";")[0].lower()
        if payload["response_format"] == "pcm" and model.model.startswith("heygen/"):
            content, mime = wav(content, 44100), "audio/wav"
        elif mime in ("application/octet-stream", ""):
            mime = {
                "wav": "audio/wav",
                "mp3": "audio/mpeg",
                "flac": "audio/flac",
                "opus": "audio/ogg",
                "pcm": "application/octet-stream",
            }[payload["response_format"]]
        if mime not in m.AUDIO_TYPES:
            raise m.fail(
                "Unsupported audio format. Choose WAV or MP3 where supported.",
                "media_upstream",
                502,
            )
    log(request, key, model, started)
    return Response(
        content,
        media_type=mime,
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.post("/audio/transcriptions")
async def transcriptions(
    request: Request,
    key: GatewayKeyDep,
    model: Annotated[str, Form(max_length=244)],
    file: Annotated[UploadFile, File()],
    language: Annotated[str | None, Form(max_length=20)] = None,
    x_media_allow_charges: Consent = False,
) -> dict[str, Any]:
    started = time.monotonic()
    svc, profile, settings = await context(request, key)
    chosen = await m.select(svc, profile, settings, "stt", model, x_media_allow_charges)
    name = Path(file.filename or "audio.wav").name
    suffix = Path(name).suffix.lower()
    if suffix not in (".wav", ".mp3", ".m4a", ".flac", ".ogg", ".webm", ".mp4", ".aac", ".mpeg"):
        await file.close()
        raise m.fail("Unsupported file extension. Upload a supported audio file.")
    try:
        data = await file.read(m.MAX_AUDIO + 1)
    finally:
        await file.close()
    if not data or len(data) > m.MAX_AUDIO:
        raise m.fail("Upload a non-empty recording up to 10 MiB.", "media_limit", 413)
    params = {"model": chosen.model, "response_format": "json"}
    if language:
        params["language"] = language
    response = await m.upstream(
        svc.http,
        "POST",
        base(svc, chosen.provider) + "/audio/transcriptions",
        m.bearer(profile.credentials[chosen.provider]),
        timeout=120,
        data=params,
        files={"file": (f"recording{suffix}", data, "application/octet-stream")},
        max_bytes=2 * 1024 * 1024,
    )
    result = m.object_json(response)
    if not isinstance(result.get("text"), str):
        raise m.fail("Provider returned no transcription.", "media_upstream", 502)
    log(request, key, chosen, started)
    return {"text": result["text"]}
