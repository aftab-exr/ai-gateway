import time
import uuid

from fastapi import APIRouter, Request, Response
from fastapi.responses import StreamingResponse

from app.api.byok import require_byok
from app.core.auth import GatewayKeyDep
from app.core.config import GatewayConfig
from app.core.errors import GatewayError
from app.providers.base import Provider
from app.schemas.openai import ChatCompletionRequest, ChatCompletionResponse
from app.services.byok import ScopedBreaker
from app.services.fallback import (
    AttemptRecord,
    CircuitBreakerHook,
    FallbackExecutor,
    StreamCompletionStats,
)
from app.services.router import Router
from app.services.usage import BackgroundUsageLogger, RequestLogEntry

router = APIRouter(prefix="/v1", tags=["chat"])


def _parse_request_uuid(raw_id: str) -> uuid.UUID:
    try:
        return uuid.UUID(raw_id)
    except ValueError:
        return uuid.uuid4()


@router.post("/chat/completions", response_model=None)
async def create_chat_completion(
    body: ChatCompletionRequest,
    request: Request,
    response: Response,
    key: GatewayKeyDep,
) -> ChatCompletionResponse | StreamingResponse:
    req_start = time.monotonic()
    raw_request_id = request.headers.get("X-Request-Id")
    request_uuid = _parse_request_uuid(raw_request_id) if raw_request_id else uuid.uuid4()
    request_id = str(request_uuid)
    request.state.request_id = request_id

    gateway_config: GatewayConfig = request.app.state.gateway_config
    providers: dict[str, Provider] = request.app.state.providers
    breaker: CircuitBreakerHook | None = getattr(request.app.state, "circuit_breaker", None)
    usage_logger: BackgroundUsageLogger | None = getattr(request.app.state, "usage_logger", None)

    chat_router = Router(gateway_config=gateway_config, providers=providers)
    try:
        if key.byok:
            service = require_byok(request, key)
            profile = await service.read(key.id)
            targets = await service.resolve(key.id, profile, body)
            if breaker is not None:
                breaker = ScopedBreaker(breaker, str(key.id), profile.credentials)
        else:
            targets = chat_router.resolve(body.model)
        resilience = gateway_config.resilience
        if key.byok and resilience.byok_max_attempts is not None:
            resilience = resilience.model_copy(
                update={"max_attempts": resilience.byok_max_attempts}
            )
        executor = FallbackExecutor(resilience=resilience, breaker=breaker)

        if body.stream:

            def _log_stream_completion(stats: StreamCompletionStats) -> None:
                if usage_logger is None:
                    return
                usage_logger.enqueue(
                    RequestLogEntry(
                        request_id=request_uuid,
                        key_id=key.id,
                        requested_model=body.model,
                        served_provider=stats.served_provider,
                        served_model=stats.served_model,
                        status=stats.status,
                        http_status=stats.http_status,
                        error_kind=stats.error_kind,
                        stream=True,
                        prompt_tokens=stats.prompt_tokens,
                        completion_tokens=stats.completion_tokens,
                        total_tokens=stats.total_tokens,
                        usage_estimated=stats.usage_estimated,
                        latency_ms=stats.latency_ms,
                        time_to_first_token_ms=stats.time_to_first_token_ms,
                        attempts_count=len(stats.attempts),
                        fallback_used=stats.fallback_used,
                        attempt_records=stats.attempts,
                    )
                )

            stream_session = await executor.execute_stream(
                body,
                targets,
                on_complete=_log_stream_completion,
            )
            return StreamingResponse(
                stream_session.sse_events(),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no",
                    "X-Request-Id": request_id,
                    "X-Gateway-Provider": stream_session.served_provider,
                    "X-Gateway-Model": stream_session.served_model,
                    "X-Gateway-Attempts": str(stream_session.providers_tried),
                    "X-Gateway-Fallback": "true" if stream_session.fallback_used else "false",
                },
            )

        result = await executor.execute(body, targets)
    except GatewayError as exc:
        if usage_logger is not None:
            recorded_attempts: list[AttemptRecord] = getattr(exc, "attempts", [])
            usage_logger.enqueue(
                RequestLogEntry(
                    request_id=request_uuid,
                    key_id=key.id,
                    requested_model=body.model,
                    served_provider=None,
                    served_model=None,
                    status="error",
                    http_status=exc.status_code,
                    error_kind=exc.code,
                    stream=body.stream,
                    prompt_tokens=0,
                    completion_tokens=0,
                    total_tokens=0,
                    usage_estimated=False,
                    latency_ms=int((time.monotonic() - req_start) * 1000),
                    time_to_first_token_ms=None,
                    attempts_count=len(recorded_attempts),
                    fallback_used=len(recorded_attempts) > 1,
                    attempt_records=recorded_attempts,
                )
            )
        raise

    if usage_logger is not None:
        usage_logger.enqueue(
            RequestLogEntry(
                request_id=request_uuid,
                key_id=key.id,
                requested_model=body.model,
                served_provider=result.served_provider,
                served_model=result.served_model,
                status="success",
                http_status=200,
                error_kind=None,
                stream=False,
                prompt_tokens=result.response.usage.prompt_tokens,
                completion_tokens=result.response.usage.completion_tokens,
                total_tokens=result.response.usage.total_tokens,
                usage_estimated=result.response.usage_estimated,
                latency_ms=result.total_latency_ms,
                time_to_first_token_ms=None,
                attempts_count=len(result.attempts),
                fallback_used=result.fallback_used,
                attempt_records=result.attempts,
            )
        )

    response.headers["X-Request-Id"] = request_id
    response.headers["X-Gateway-Provider"] = result.served_provider
    response.headers["X-Gateway-Model"] = result.served_model
    response.headers["X-Gateway-Attempts"] = str(result.providers_tried)
    response.headers["X-Gateway-Fallback"] = "true" if result.fallback_used else "false"
    return result.response
