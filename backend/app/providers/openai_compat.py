import json
import math
import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx
from pydantic import ValidationError

from app.providers.base import Provider, ProviderError, ProviderErrorKind
from app.schemas.openai import (
    ChatCompletionChunk,
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatMessage,
    Choice,
    ChunkChoice,
    DeltaMessage,
    Usage,
)

MAX_RETRY_AFTER_SECONDS = 120


def parse_retry_after(header_value: str | None) -> int | None:
    if not header_value:
        return None
    raw = header_value.strip()
    if raw.isdigit():
        return min(MAX_RETRY_AFTER_SECONDS, max(1, int(raw)))
    try:
        target_dt = parsedate_to_datetime(raw)
        if target_dt.tzinfo is None:
            target_dt = target_dt.replace(tzinfo=UTC)
        delta = math.ceil((target_dt - datetime.now(UTC)).total_seconds())
        return min(MAX_RETRY_AFTER_SECONDS, max(1, delta))
    except (TypeError, ValueError):
        return None


def estimate_prompt_tokens(req: ChatCompletionRequest) -> int:
    total_chars = 0
    for m in req.messages:
        if isinstance(m.content, str):
            total_chars += len(m.content)
        elif isinstance(m.content, list):
            total_chars += sum(len(str(part)) for part in m.content)
    return max(1, total_chars // 4)


def estimate_text_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, len(text) // 4)


class OpenAICompatibleProvider(Provider):
    def __init__(
        self,
        *,
        name: str,
        base_url: str,
        api_key: str,
        http_client: httpx.AsyncClient,
        default_timeout: float = 30.0,
        default_headers: dict[str, str] | None = None,
    ) -> None:
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.http_client = http_client
        self.default_timeout = default_timeout
        self.default_headers = default_headers or {}

    def _build_headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            **self.default_headers,
        }

    def _build_payload(
        self,
        req: ChatCompletionRequest,
        model: str,
        *,
        stream: bool,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": model,
            "messages": [m.model_dump(exclude_none=True) for m in req.messages],
            "stream": stream,
        }
        if req.temperature is not None:
            payload["temperature"] = req.temperature
        if req.max_tokens is not None:
            payload["max_tokens"] = req.max_tokens
        if req.top_p is not None:
            payload["top_p"] = req.top_p
        if req.stop is not None:
            payload["stop"] = req.stop
        # Forward supported Chat Completions controls instead of silently
        # dropping tool definitions or structured response options.
        for field in (
            "tools", "tool_choice", "parallel_tool_calls", "response_format",
            "max_completion_tokens",
        ):
            value = getattr(req, field)
            if value is not None:
                payload[field] = value
        if stream and req.stream_options is not None:
            payload["stream_options"] = req.stream_options
        return payload

    def _classify_http_error(
        self,
        status_code: int,
        headers: httpx.Headers,
        raw_body: bytes,
    ) -> ProviderError:
        retry_after = parse_retry_after(headers.get("Retry-After"))
        message = f"Upstream HTTP {status_code}"
        try:
            parsed = json.loads(raw_body.decode("utf-8", errors="replace"))
            if isinstance(parsed, list) and parsed:
                parsed = parsed[0]
            if isinstance(parsed, dict):
                err_obj = parsed.get("error")
                if isinstance(err_obj, dict) and err_obj.get("message"):
                    message = str(err_obj["message"])
                elif parsed.get("message"):
                    message = str(parsed["message"])
        except json.JSONDecodeError:
            snippet = raw_body.decode("utf-8", errors="replace").strip()
            if snippet:
                message = snippet[:300]

        message = message.replace(self.api_key, "[redacted]") if self.api_key else message

        if status_code == 429:
            return ProviderError(
                kind=ProviderErrorKind.RATE_LIMITED,
                message=message,
                provider=self.name,
                status_code=status_code,
                retry_after_seconds=retry_after,
            )
        if status_code in (401, 403):
            return ProviderError(
                kind=ProviderErrorKind.AUTH,
                message=message,
                provider=self.name,
                status_code=status_code,
            )
        if status_code in (400, 404, 422):
            return ProviderError(
                kind=ProviderErrorKind.BAD_REQUEST,
                message=message,
                provider=self.name,
                status_code=status_code,
            )
        return ProviderError(
            kind=ProviderErrorKind.UNAVAILABLE,
            message=message,
            provider=self.name,
            status_code=status_code,
            retry_after_seconds=retry_after,
        )

    async def chat(
        self,
        req: ChatCompletionRequest,
        model: str,
        *,
        timeout: float | None = None,
    ) -> ChatCompletionResponse:
        effective_timeout = timeout if timeout is not None else self.default_timeout
        payload = self._build_payload(req, model, stream=False)

        try:
            resp = await self.http_client.post(
                f"{self.base_url}/chat/completions",
                json=payload,
                headers=self._build_headers(),
                timeout=effective_timeout,
            )
        except httpx.TimeoutException as exc:
            raise ProviderError(
                kind=ProviderErrorKind.UNAVAILABLE,
                message=f"Upstream request timed out after {effective_timeout:.2f}s",
                provider=self.name,
            ) from exc
        except httpx.RequestError as exc:
            raise ProviderError(
                kind=ProviderErrorKind.UNAVAILABLE,
                message=f"Upstream connection error: {exc}",
                provider=self.name,
            ) from exc

        if resp.status_code >= 400:
            raise self._classify_http_error(resp.status_code, resp.headers, resp.content)

        data = resp.json()
        raw_choices = data.get("choices") or []
        choices: list[Choice] = []
        for idx, item in enumerate(raw_choices):
            msg = item.get("message") or {}
            choices.append(
                Choice(
                    index=int(item.get("index", idx)),
                    message=ChatMessage.model_validate({
                        **msg, "role": msg.get("role") or "assistant",
                    }),
                    finish_reason=item.get("finish_reason") or "stop",
                )
            )

        raw_usage = data.get("usage")
        if isinstance(raw_usage, dict) and "total_tokens" in raw_usage:
            prompt_tokens = int(raw_usage.get("prompt_tokens", 0))
            completion_tokens = int(raw_usage.get("completion_tokens", 0))
            total_tokens = int(raw_usage.get("total_tokens", prompt_tokens + completion_tokens))
            usage = Usage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
            )
            usage_estimated = False
        else:
            prompt_tokens = estimate_prompt_tokens(req)
            completion_text = "".join(
                c.message.content if isinstance(c.message.content, str) else "" for c in choices
            )
            completion_tokens = estimate_text_tokens(completion_text)
            usage = Usage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=prompt_tokens + completion_tokens,
            )
            usage_estimated = True

        return ChatCompletionResponse(
            id=str(data.get("id") or f"chatcmpl-{uuid.uuid4().hex}"),
            created=int(data.get("created") or int(time.time())),
            model=model,
            choices=choices,
            usage=usage,
            usage_estimated=usage_estimated,
        )

    async def chat_stream(
        self,
        req: ChatCompletionRequest,
        model: str,
        *,
        timeout: float | None = None,
    ) -> AsyncIterator[ChatCompletionChunk]:
        effective_timeout = timeout if timeout is not None else self.default_timeout
        payload = self._build_payload(req, model, stream=True)
        default_chunk_id = f"chatcmpl-{uuid.uuid4().hex}"
        default_created = int(time.time())

        try:
            async with self.http_client.stream(
                "POST",
                f"{self.base_url}/chat/completions",
                json=payload,
                headers=self._build_headers(),
                timeout=effective_timeout,
            ) as resp:
                if resp.status_code >= 400:
                    error_body = await resp.aread()
                    raise self._classify_http_error(resp.status_code, resp.headers, error_body)

                async for raw_line in resp.aiter_lines():
                    line = raw_line.strip()
                    if not line or line.startswith(":"):
                        continue
                    if not line.startswith("data:"):
                        continue

                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        break

                    try:
                        parsed = json.loads(data_str)
                    except json.JSONDecodeError as exc:
                        raise ProviderError(
                            kind=ProviderErrorKind.UNAVAILABLE,
                            message="Malformed JSON frame in upstream SSE stream",
                            provider=self.name,
                        ) from exc

                    if not isinstance(parsed, dict):
                        continue

                    if "error" in parsed and not parsed.get("choices"):
                        err_val = parsed["error"]
                        err_msg = (
                            str(err_val.get("message", "Upstream stream error"))
                            if isinstance(err_val, dict)
                            else str(err_val)
                        )
                        raise ProviderError(
                            kind=ProviderErrorKind.UNAVAILABLE,
                            message=(err_msg.replace(self.api_key, "[redacted]")
                                     if self.api_key else err_msg),
                            provider=self.name,
                        )

                    raw_choices = parsed.get("choices") or []
                    chunk_choices: list[ChunkChoice] = []
                    for idx, item in enumerate(raw_choices):
                        delta = item.get("delta") or {}
                        chunk_choices.append(
                            ChunkChoice(
                                index=int(item.get("index", idx)),
                                delta=DeltaMessage.model_validate(delta),
                                finish_reason=item.get("finish_reason"),
                            )
                        )

                    chunk_usage: Usage | None = None
                    raw_usage = parsed.get("usage")
                    if isinstance(raw_usage, dict) and "total_tokens" in raw_usage:
                        p_tok = int(raw_usage.get("prompt_tokens", 0))
                        c_tok = int(raw_usage.get("completion_tokens", 0))
                        t_tok = int(raw_usage.get("total_tokens", p_tok + c_tok))
                        chunk_usage = Usage(
                            prompt_tokens=p_tok,
                            completion_tokens=c_tok,
                            total_tokens=t_tok,
                        )

                    yield ChatCompletionChunk(
                        id=str(parsed.get("id") or default_chunk_id),
                        created=int(parsed.get("created") or default_created),
                        model=str(parsed.get("model") or model),
                        choices=chunk_choices,
                        usage=chunk_usage,
                    )
        except ProviderError:
            raise
        except (ValidationError, ValueError, TypeError, AttributeError) as exc:
            raise ProviderError(
                kind=ProviderErrorKind.UNAVAILABLE,
                message="Invalid upstream streaming response",
                provider=self.name,
            ) from exc
        except httpx.TimeoutException as exc:
            raise ProviderError(
                kind=ProviderErrorKind.UNAVAILABLE,
                message=f"Upstream stream timed out after {effective_timeout:.2f}s",
                provider=self.name,
            ) from exc
        except httpx.RequestError as exc:
            raise ProviderError(
                kind=ProviderErrorKind.UNAVAILABLE,
                message=f"Upstream stream connection error: {exc}",
                provider=self.name,
            ) from exc

    async def health_check(self) -> bool:
        try:
            resp = await self.http_client.get(
                f"{self.base_url}/models",
                headers=self._build_headers(),
                timeout=5.0,
            )
            return resp.status_code < 500
        except httpx.HTTPError:
            return False