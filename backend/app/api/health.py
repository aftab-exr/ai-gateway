from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.core.config import GatewayConfig, Settings
from app.providers.base import Provider
from app.services.circuit_breaker import BreakerState, MemoryCircuitBreaker, RedisCircuitBreaker

router = APIRouter(tags=["health"])


@router.get("/health")
async def health_check(request: Request) -> JSONResponse:
    settings: Settings = request.app.state.settings
    providers: dict[str, Provider] = getattr(request.app.state, "providers", {})

    checks: dict[str, Any] = {
        "status": "ok",
        "service": settings.app_name,
        "mode": settings.gateway_mode,
        "byok_enabled": getattr(request.app.state, "byok_service", None) is not None,
        "timestamp": datetime.now(UTC).isoformat(),
        "configured_providers": list(providers.keys()),
    }
    healthy = True

    engine = getattr(request.app.state, "db_engine", None)
    if engine is not None:
        db_name = "sqlite" if settings.gateway_mode == "local" else "postgres"
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            checks[db_name] = "ok"
        except Exception:
            checks[db_name] = "unreachable"
            healthy = False

    redis = getattr(request.app.state, "redis", None)
    if redis is not None:
        try:
            await redis.ping()
            checks["redis"] = "ok"
        except Exception:
            checks["redis"] = "unreachable"
            healthy = False

    if not healthy:
        checks["status"] = "degraded"
        return JSONResponse(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, content=checks)

    return JSONResponse(status_code=status.HTTP_200_OK, content=checks)


@router.get("/health/providers")
async def provider_health(request: Request) -> dict[str, list[dict[str, Any]]]:
    cfg: GatewayConfig = request.app.state.gateway_config
    providers: dict[str, Provider] = getattr(request.app.state, "providers", {})
    breaker: RedisCircuitBreaker | MemoryCircuitBreaker | None = getattr(
        request.app.state, "circuit_breaker", None
    )

    items: list[dict[str, Any]] = []
    for name in cfg.providers:
        configured = name in providers
        if breaker is not None:
            st = await breaker.get_status(name, configured=configured)
            items.append(
                {
                    "provider": st.provider,
                    "configured": st.configured,
                    "breaker_state": st.state.value,
                    "consecutive_failures": st.consecutive_failures,
                    "open_until": st.open_until,
                    "last_error_at": st.last_error_at,
                    "success_count": st.success_count,
                    "failure_count": st.failure_count,
                }
            )
        else:
            items.append(
                {
                    "provider": name,
                    "configured": configured,
                    "breaker_state": BreakerState.CLOSED.value,
                    "consecutive_failures": 0,
                    "open_until": None,
                    "last_error_at": None,
                    "success_count": 0,
                    "failure_count": 0,
                }
            )

    return {"providers": items}