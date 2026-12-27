from __future__ import annotations

from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


def build_async_engine(database_url: str, *, echo: bool = False) -> AsyncEngine:
    if database_url.startswith("sqlite+aiosqlite:"):
        engine = create_async_engine(database_url, echo=echo, connect_args={"timeout": 15})

        @event.listens_for(engine.sync_engine, "connect")
        def _sqlite_pragmas(connection: object, _: object) -> None:
            # SQLAlchemy provides a DBAPI-compatible adapter for aiosqlite.
            cursor = connection.cursor()  # type: ignore[attr-defined]
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.close()

        return engine

    return create_async_engine(
        database_url,
        echo=echo,
        # Verify connection health before checkout (prevents stale Render sockets)
        pool_pre_ping=True,
        # Fit comfortably within Render free/starter Postgres connection caps
        pool_size=5,
        max_overflow=10,
        pool_timeout=15.0,
        # Recycle connections every 5 minutes before cloud NAT/proxy drops them
        pool_recycle=300,
    )


def build_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )


async def init_db(engine: AsyncEngine) -> None:
    """Idempotently create database tables on startup if they do not exist."""
    import app.db.models  # noqa: F401

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)