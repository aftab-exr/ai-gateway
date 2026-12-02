import contextlib
import json
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import NoReturn, Protocol

from app.core.config import ResilienceConfig
from app.core.errors import GatewayError
from app.providers.base import ProviderError, ProviderErrorKind
from app.providers.openai_compat import estimate_prompt_tokens, estimate_text_tokens
from app.schemas.openai import (
    ChatCompletionChunk,
    ChatCompletionRequest,
    ChatCompletionResponse,
    Usage,
)
from app.services.router import RouteTarget

MAX_ERROR_MESSAGE_LEN = 500


class CircuitBreakerHook(Protocol):
    async def is_open(self, provider: str) -> bool: ...

    async def record_success(self, provider: str) -> None: ...

    async def record_failure(
        self,
        provider: str,
        *,
        retry_after_seconds: int | None = None,
    ) -> None: ...


@dataclass(frozen=True)
class AttemptRecord:
    attempt_no: int
    provider: str
    model: str
    outcome: str
    latency_ms: int
    error_message: str | None = None


@dataclass(frozen=True)
class FallbackResult:
    response: ChatCompletionResponse
    served_provider: str
    served_model: str
    attempts: list[AttemptRecord]
    providers_tried: int
    fallback_used: bool
    total_latency_ms: int


@dataclass(frozen=True)
class StreamCompletionStats:
    served_provider: str
    served_model: str
    status: str
    http_status: int
    error_kind: str | None
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    usage_estimated: bool
    latency_ms: int
    time_to_first_token_ms: int
    attempts: list[AttemptRecord]
    fallback_used: bool


StreamCompleteCallback = Callable[[StreamCompletionStats], None]


@dataclass
class StreamSession:
    served_provider: str
    served_model: str
    attempts: list[AttemptRecord]
    providers_tried: int
    fallback_used: bool
    ttft_ms: int
    _first_chunk: ChatCompletionChunk
    _upstream_iter: AsyncIterator[ChatCompletionChunk]
    _request: ChatCompletionRequest
    _start_time: float
    _on_complete: StreamCompleteCallback | None = None

    async def sse_events(self) -> AsyncIterator[str]:
        accumulated_text: list[str] = []
        explicit_usage: Usage | None = None
        status = "success"
        error_kind: str | None = None
        logged = False

        def _process_chunk(chunk: ChatCompletionChunk) -> str:
            nonlocal explicit_usage
            for choice in chunk.choices:
                if choice.delta.content:
                    accumulated_text.append(choice.delta.content)
            if chunk.usage is not None:
                explicit_usage = chunk.usage
            return f"data: {chunk.model_dump_json(exclude_none=True)}\n\n"

        try:
            yield _process_chunk(self._first_chunk)

            async for chunk in self._upstream_iter:
                yield _process_chunk(chunk)

            yield "data: [DONE]\n\n"
        except ProviderError as exc:
            status = "error"
            error_kind = "stream_interrupted"
            err_payload = {
                "error": {
                    "message": exc.message[:MAX_ERROR_MESSAGE_LEN],
                    "type": "server_error",
                    "code": "stream_interrupted",
                }
            }
            yield f"data: {json.dumps(err_payload)}\n\n"
            yield "data: [DONE]\n\n"
        except BaseException:
            status = "error"
            error_kind = "client_disconnected"
            raise
        finally:
            aclose = getattr(self._upstream_iter, "aclose", None)
            if callable(aclose):
                with contextlib.suppress(Exception):
                    await aclose()

            if not logged and self._on_complete is not None:
                logged = True
                if explicit_usage is not None:
                    prompt_tokens = explicit_usage.prompt_tokens
                    completion_tokens = explicit_usage.completion_tokens
                    total_tokens = explicit_usage.total_tokens
                    usage_estimated = False
                else:
                    prompt_tokens = estimate_prompt_tokens(self._request)
                    completion_tokens = estimate_text_tokens("".join(accumulated_text))
                    total_tokens = prompt_tokens + completion_tokens
                    usage_estimated = True

                total_latency_ms = int((time.monotonic() - self._start_time) * 1000)
                self._on_complete(
                    StreamCompletionStats(
                        served_provider=self.served_provider,
                        served_model=self.served_model,
                        status=status,
                        http_status=200,
                        error_kind=error_kind,
                        prompt_tokens=prompt_tokens,
                        completion_tokens=completion_tokens,
                        total_tokens=total_tokens,
                        usage_estimated=usage_estimated,
                        latency_ms=total_latency_ms,
                        time_to_first_token_ms=self.ttft_ms,
                        attempts=self.attempts,
                        fallback_used=self.fallback_used,
                    )
                )


class FallbackExecutor:
    def __init__(
        self,
        resilience: ResilienceConfig,
        breaker: CircuitBreakerHook | None = None,
    ) -> None:
        self.resilience = resilience
        self.breaker = breaker

    async def execute(
        self,
        req: ChatCompletionRequest,
        targets: list[RouteTarget],
    ) -> FallbackResult:
        start_time = time.monotonic()
        deadline = start_time + self.resilience.total_timeout_seconds

        attempts: list[AttemptRecord] = []
        providers_tried = 0
        skipped_by_breaker = 0
        deadline_exceeded = False
        attempt_no = 0

        for target in targets[: self.resilience.max_attempts]:
            attempt_no += 1

            if self.breaker is not None and await self.breaker.is_open(target.provider_name):
                skipped_by_breaker += 1
                attempts.append(
                    AttemptRecord(
                        attempt_no=attempt_no,
                        provider=target.provider_name,
                        model=target.model,
                        outcome="skipped_breaker",
                        latency_ms=0,
                        error_message="Circuit breaker is open",
                    )
                )
                continue

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                deadline_exceeded = True
                break

            attempt_timeout = min(target.timeout_seconds, remaining)
            attempt_start = time.monotonic()
            providers_tried += 1

            try:
                completion = await target.provider.chat(
                    req,
                    target.model,
                    timeout=attempt_timeout,
                )
            except ProviderError as exc:
                latency_ms = int((time.monotonic() - attempt_start) * 1000)
                truncated_msg = exc.message[:MAX_ERROR_MESSAGE_LEN]
                attempts.append(
                    AttemptRecord(
                        attempt_no=attempt_no,
                        provider=target.provider_name,
                        model=target.model,
                        outcome=exc.kind.value,
                        latency_ms=latency_ms,
                        error_message=truncated_msg,
                    )
                )

                if exc.kind in (ProviderErrorKind.BAD_REQUEST, ProviderErrorKind.CONTENT_FILTER):
                    err = GatewayError(
                        exc.message,
                        status_code=400,
                        error_type="invalid_request_error",
                        code=exc.kind.value,
                    )
                    err.attempts = attempts  # type: ignore[attr-defined]
                    raise err from exc

                if self.breaker is not None and exc.kind.counts_toward_breaker:
                    await self.breaker.record_failure(
                        target.provider_name,
                        retry_after_seconds=exc.retry_after_seconds,
                    )
                continue

            latency_ms = int((time.monotonic() - attempt_start) * 1000)
            if self.breaker is not None:
                await self.breaker.record_success(target.provider_name)

            attempts.append(
                AttemptRecord(
                    attempt_no=attempt_no,
                    provider=target.provider_name,
                    model=completion.model,
                    outcome="success",
                    latency_ms=latency_ms,
                )
            )

            total_latency_ms = int((time.monotonic() - start_time) * 1000)
            fallback_used = attempt_no > 1

            return FallbackResult(
                response=completion,
                served_provider=target.provider_name,
                served_model=completion.model,
                attempts=attempts,
                providers_tried=providers_tried,
                fallback_used=fallback_used,
                total_latency_ms=total_latency_ms,
            )

        self._raise_exhausted_error(
            attempts=attempts,
            deadline_exceeded=deadline_exceeded,
            skipped_by_breaker=skipped_by_breaker,
            providers_tried=providers_tried,
        )

    async def execute_stream(
        self,
        req: ChatCompletionRequest,
        targets: list[RouteTarget],
        *,
        on_complete: StreamCompleteCallback | None = None,
    ) -> StreamSession:
        start_time = time.monotonic()
        deadline = start_time + self.resilience.total_timeout_seconds

        attempts: list[AttemptRecord] = []
        providers_tried = 0
        skipped_by_breaker = 0
        deadline_exceeded = False
        attempt_no = 0

        for target in targets[: self.resilience.max_attempts]:
            attempt_no += 1

            if self.breaker is not None and await self.breaker.is_open(target.provider_name):
                skipped_by_breaker += 1
                attempts.append(
                    AttemptRecord(
                        attempt_no=attempt_no,
                        provider=target.provider_name,
                        model=target.model,
                        outcome="skipped_breaker",
                        latency_ms=0,
                        error_message="Circuit breaker is open",
                    )
                )
                continue

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                deadline_exceeded = True
                break

            attempt_timeout = min(target.timeout_seconds, remaining)
            attempt_start = time.monotonic()
            providers_tried += 1

            upstream_iter = target.provider.chat_stream(
                req,
                target.model,
                timeout=attempt_timeout,
            ).__aiter__()

            try:
                first_chunk = await upstream_iter.__anext__()
            except StopAsyncIteration:
                latency_ms = int((time.monotonic() - attempt_start) * 1000)
                attempts.append(
                    AttemptRecord(
                        attempt_no=attempt_no,
                        provider=target.provider_name,
                        model=target.model,
                        outcome=ProviderErrorKind.UNAVAILABLE.value,
                        latency_ms=latency_ms,
                        error_message="Upstream closed stream before emitting first chunk",
                    )
                )
                if self.breaker is not None:
                    await self.breaker.record_failure(target.provider_name)
                continue
            except ProviderError as exc:
                aclose = getattr(upstream_iter, "aclose", None)
                if callable(aclose):
                    with contextlib.suppress(Exception):
                        await aclose()

                latency_ms = int((time.monotonic() - attempt_start) * 1000)
                truncated_msg = exc.message[:MAX_ERROR_MESSAGE_LEN]
                attempts.append(
                    AttemptRecord(
                        attempt_no=attempt_no,
                        provider=target.provider_name,
                        model=target.model,
                        outcome=exc.kind.value,
                        latency_ms=latency_ms,
                        error_message=truncated_msg,
                    )
                )

                if exc.kind in (ProviderErrorKind.BAD_REQUEST, ProviderErrorKind.CONTENT_FILTER):
                    err = GatewayError(
                        exc.message,
                        status_code=400,
                        error_type="invalid_request_error",
                        code=exc.kind.value,
                    )
                    err.attempts = attempts  # type: ignore[attr-defined]
                    raise err from exc

                if self.breaker is not None and exc.kind.counts_toward_breaker:
                    await self.breaker.record_failure(
                        target.provider_name,
                        retry_after_seconds=exc.retry_after_seconds,
                    )
                continue

            ttft_ms = int((time.monotonic() - start_time) * 1000)
            first_chunk_latency_ms = int((time.monotonic() - attempt_start) * 1000)

            if self.breaker is not None:
                await self.breaker.record_success(target.provider_name)

            served_model = first_chunk.model or target.model
            attempts.append(
                AttemptRecord(
                    attempt_no=attempt_no,
                    provider=target.provider_name,
                    model=served_model,
                    outcome="success",
                    latency_ms=first_chunk_latency_ms,
                )
            )

            return StreamSession(
                served_provider=target.provider_name,
                served_model=served_model,
                attempts=attempts,
                providers_tried=providers_tried,
                fallback_used=attempt_no > 1,
                ttft_ms=ttft_ms,
                _first_chunk=first_chunk,
                _upstream_iter=upstream_iter,
                _request=req,
                _start_time=start_time,
                _on_complete=on_complete,
            )

        self._raise_exhausted_error(
            attempts=attempts,
            deadline_exceeded=deadline_exceeded,
            skipped_by_breaker=skipped_by_breaker,
            providers_tried=providers_tried,
        )

    @staticmethod
    def _raise_exhausted_error(
        *,
        attempts: list[AttemptRecord],
        deadline_exceeded: bool,
        skipped_by_breaker: int,
        providers_tried: int,
    ) -> NoReturn:
        if deadline_exceeded:
            err = GatewayError(
                "Total gateway timeout budget exceeded",
                status_code=504,
                error_type="timeout_error",
                code="gateway_timeout",
            )
            err.attempts = attempts  # type: ignore[attr-defined]
            raise err

        if skipped_by_breaker > 0 and providers_tried == 0:
            err = GatewayError(
                "No providers available (all circuit breakers open)",
                status_code=503,
                error_type="service_unavailable",
                code="no_providers_available",
            )
            err.attempts = attempts  # type: ignore[attr-defined]
            raise err

        err = GatewayError(
            "All upstream providers failed to fulfill the request",
            status_code=502,
            error_type="bad_gateway",
            code="all_providers_failed",
        )
        err.attempts = attempts  # type: ignore[attr-defined]
        raise err