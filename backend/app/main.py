from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from redis.asyncio import Redis
from sqlalchemy import text

from app.api.admin import router as admin_router
from app.api.chat import router as chat_router
from app.api.health import router as health_router
from app.api.models import router as models_router
from app.core.auth import SqlAlchemyGatewayKeyStore
from app.core.config import Settings, get_settings, load_gateway_config
from app.core.errors import GatewayError, handle_gateway_error
from app.core.ratelimit import RedisRateLimiter
from app.db.session import build_async_engine, build_session_factory, init_db
from app.providers.registry import build_provider_registry
from app.services.circuit_breaker import RedisCircuitBreaker
from app.services.usage import BackgroundUsageLogger, SqlAlchemyUsageStore

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = app.state.settings
    cfg = load_gateway_config(settings.gateway_config_path)

    # 1. Connect to PostgreSQL & idempotently ensure tables exist
    engine = build_async_engine(settings.database_url)
    session_factory = build_session_factory(engine)
    async with engine.connect() as conn:
        await conn.execute(text("SELECT 1"))
    await init_db(engine)
    logger.info("PostgreSQL connected and schema verified.")

    # 2. Connect to Redis & verify reachability
    redis = Redis.from_url(
        settings.redis_url,
        encoding="utf-8",
        decode_responses=True,
        socket_connect_timeout=5.0,
        socket_timeout=5.0,
        health_check_interval=30,
    )
    await redis.ping()
    logger.info("Redis connected.")

    # 3. Close any pre-lifespan placeholder client and open pooled production HTTPX client
    placeholder_http: httpx.AsyncClient | None = getattr(app.state, "http_client", None)
    if placeholder_http is not None:
        await placeholder_http.aclose()

    http_client = httpx.AsyncClient(
        limits=httpx.Limits(max_connections=200, max_keepalive_connections=50),
        follow_redirects=False,
    )

    # 4. Wire stores, rate limiter, circuit breaker, providers, and background usage logger
    key_store = SqlAlchemyGatewayKeyStore(session_factory)
    usage_store = SqlAlchemyUsageStore(session_factory)
    usage_logger = BackgroundUsageLogger(usage_store)
    usage_logger.start()

    app.state.gateway_config = cfg
    app.state.db_engine = engine
    app.state.session_factory = session_factory
    app.state.redis = redis
    app.state.http_client = http_client
    app.state.key_store = key_store
    app.state.usage_store = usage_store
    app.state.usage_logger = usage_logger
    app.state.rate_limiter = RedisRateLimiter(redis=redis)
    app.state.circuit_breaker = RedisCircuitBreaker(
        redis=redis,
        config=cfg.resilience.breaker,
    )
    app.state.providers = build_provider_registry(cfg, settings, http_client)

    logger.info(
        "AI Gateway ready (env=%s, active_providers=%s)",
        settings.environment,
        list(app.state.providers.keys()),
    )

    try:
        yield
    finally:
        # 5. Graceful shutdown drain on SIGTERM
        logger.info("Shutting down AI Gateway; flushing usage logs and closing pools...")
        await usage_logger.stop()
        await http_client.aclose()
        await redis.aclose()
        await engine.dispose()
        logger.info("Shutdown complete.")


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved_settings = settings or get_settings()
    cfg = load_gateway_config(resolved_settings.gateway_config_path)

    app = FastAPI(
        title=resolved_settings.app_name,
        version="1.0.0",
        lifespan=lifespan,
        docs_url=None if resolved_settings.environment == "production" else "/docs",
        redoc_url=None if resolved_settings.environment == "production" else "/redoc",
    )

    placeholder_http = httpx.AsyncClient()
    app.state.settings = resolved_settings
    app.state.gateway_config = cfg
    app.state.http_client = placeholder_http
    app.state.providers = build_provider_registry(cfg, resolved_settings, placeholder_http)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.cors_origins_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=[
            "X-Request-Id", "X-Gateway-Provider", "X-Gateway-Model",
            "X-Gateway-Attempts", "X-Gateway-Fallback", "Retry-After",
        ],
    )

    app.add_exception_handler(GatewayError, handle_gateway_error)  # type: ignore[arg-type]

    app.include_router(health_router)
    app.include_router(models_router)
    app.include_router(chat_router)
    app.include_router(admin_router)

    return app


app = create_app()