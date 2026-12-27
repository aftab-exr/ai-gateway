from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from redis.asyncio import Redis
from sqlalchemy import text
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response

from app.api.admin import router as admin_router
from app.api.byok import router as byok_router
from app.api.chat import router as chat_router
from app.api.health import router as health_router
from app.api.media import router as media_router
from app.api.models import router as models_router
from app.core.auth import SqlAlchemyGatewayKeyStore
from app.core.config import Settings, get_settings, load_gateway_config
from app.core.errors import GatewayError, handle_gateway_error
from app.core.ratelimit import MemoryRateLimiter, RedisRateLimiter
from app.db.session import build_async_engine, build_session_factory, init_db
from app.providers.registry import build_provider_registry
from app.services.byok import ByokService
from app.services.circuit_breaker import MemoryCircuitBreaker, RedisCircuitBreaker
from app.services.usage import BackgroundUsageLogger, SqlAlchemyUsageStore

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = app.state.settings
    cfg = load_gateway_config(settings.gateway_config_path)

    local = settings.gateway_mode == "local"

    async with AsyncExitStack() as stack:
        engine = build_async_engine(settings.database_url)
        stack.push_async_callback(engine.dispose)
        session_factory = build_session_factory(engine)
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        await init_db(engine)

        redis = None
        if not local:
            redis = Redis.from_url(
                settings.redis_url,
                encoding="utf-8",
                decode_responses=True,
                socket_connect_timeout=5.0,
                socket_timeout=5.0,
                health_check_interval=30,
            )
            stack.push_async_callback(redis.aclose)
            await redis.ping()

        placeholder = getattr(app.state, "http_client", None)
        if placeholder is not None:
            await placeholder.aclose()
        http_client = await stack.enter_async_context(
            httpx.AsyncClient(
                limits=httpx.Limits(max_connections=200, max_keepalive_connections=50),
                follow_redirects=False,
            )
        )

        key_store = SqlAlchemyGatewayKeyStore(session_factory)
        usage_store = SqlAlchemyUsageStore(session_factory)
        usage_logger = BackgroundUsageLogger(usage_store)
        usage_logger.start()
        stack.push_async_callback(usage_logger.stop)

        app.state.gateway_config = cfg
        app.state.db_engine = engine
        app.state.session_factory = session_factory
        app.state.redis = redis
        app.state.http_client = http_client
        app.state.key_store = key_store
        app.state.usage_store = usage_store
        app.state.usage_logger = usage_logger
        app.state.rate_limiter = RedisRateLimiter(redis) if redis else MemoryRateLimiter()
        app.state.circuit_breaker = (
            RedisCircuitBreaker(redis, config=cfg.resilience.breaker)
            if redis
            else MemoryCircuitBreaker(cfg.resilience.breaker)
        )
        app.state.providers = build_provider_registry(cfg, settings, http_client)
        app.state.byok_service = (
            ByokService(
                session_factory,
                cfg,
                http_client,
                settings.byok_encryption_key.get_secret_value(),
                cache_seconds=settings.model_cache_seconds,
                metadata_enabled=settings.model_metadata_enabled,
            )
            if settings.byok_encryption_key
            else None
        )
        logger.info(
            "Gateway ready (mode=%s, BYOK=%s)",
            settings.gateway_mode,
            app.state.byok_service is not None,
        )
        yield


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
            "X-Request-Id",
            "X-Gateway-Provider",
            "X-Gateway-Model",
            "X-Gateway-Attempts",
            "X-Gateway-Fallback",
            "Retry-After",
        ],
    )

    media_slots = asyncio.Semaphore(2)

    @app.middleware("http")
    async def media_limits(request: Request, call_next: RequestResponseEndpoint) -> Response:
        # Scope media response protection to media routes, including job polls.
        path = request.url.path
        is_media = path.startswith(("/v1/media/", "/v1/images/", "/v1/videos", "/v1/audio/"))
        if not is_media:
            return await call_next(request)
        if request.method == "POST":
            size = request.headers.get("content-length", "0")
            if not size.isdigit() or int(size) > 12 * 1024 * 1024:
                return JSONResponse(
                    status_code=413, content={"error": {"message": "Media request too large."}}
                )
            if media_slots.locked():
                return JSONResponse(
                    status_code=429,
                    content={"error": {"message": "Media service busy; retry later."}},
                )
            async with media_slots:
                response = await call_next(request)
        else:
            response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    app.add_exception_handler(GatewayError, handle_gateway_error)  # type: ignore[arg-type]

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        # Keep the conventional 422 structure but omit values/contexts that may be secrets.
        return JSONResponse(
            status_code=422,
            content={
                "detail": [
                    {"loc": list(err["loc"]), "type": err["type"], "msg": err["msg"]}
                    for err in exc.errors()
                ]
            },
        )

    app.include_router(health_router)
    app.include_router(models_router)
    app.include_router(chat_router)
    app.include_router(admin_router)
    app.include_router(byok_router)
    app.include_router(media_router)

    if resolved_settings.static_ui_dir:
        ui = Path(resolved_settings.static_ui_dir)
        app.mount("/", StaticFiles(directory=ui, html=True), name="ui")

    return app


app = create_app()
