import asyncio
import contextlib
import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql.elements import ColumnElement

from app.db.models import ProviderAttempt, RequestLog
from app.services.fallback import AttemptRecord

logger = logging.getLogger(__name__)

UsageGroupBy = Literal["provider", "model", "day"]


@dataclass(frozen=True)
class RequestLogEntry:
    request_id: uuid.UUID
    key_id: uuid.UUID | None
    requested_model: str
    served_provider: str | None
    served_model: str | None
    status: str
    http_status: int
    error_kind: str | None
    stream: bool
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    usage_estimated: bool
    latency_ms: int
    time_to_first_token_ms: int | None
    attempts_count: int
    fallback_used: bool
    attempt_records: list[AttemptRecord] = field(default_factory=list)
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))


@dataclass(frozen=True)
class UsageAggregateRow:
    group_key: str
    request_count: int
    success_count: int
    error_count: int
    fallback_count: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    avg_latency_ms: float


class UsageStore(Protocol):
    async def persist_entry(self, entry: RequestLogEntry) -> None: ...

    async def aggregate_usage(
        self,
        *,
        key_id: uuid.UUID | None = None,
        from_dt: datetime | None = None,
        to_dt: datetime | None = None,
        group_by: UsageGroupBy = "provider",
    ) -> list[UsageAggregateRow]: ...

    async def list_recent_requests(
        self,
        *,
        limit: int = 50,
        key_id: uuid.UUID | None = None,
    ) -> list[RequestLogEntry]: ...


class SqlAlchemyUsageStore:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self.session_factory = session_factory
        self.sqlite = bool(session_factory.kw["bind"].dialect.name == "sqlite")

    async def persist_entry(self, entry: RequestLogEntry) -> None:
        async with self.session_factory() as session:
            log_row = RequestLog(
                id=entry.request_id,
                key_id=entry.key_id,
                created_at=entry.created_at,
                requested_model=entry.requested_model,
                served_provider=entry.served_provider,
                served_model=entry.served_model,
                status=entry.status,
                http_status=entry.http_status,
                error_kind=entry.error_kind,
                stream=entry.stream,
                prompt_tokens=entry.prompt_tokens,
                completion_tokens=entry.completion_tokens,
                total_tokens=entry.total_tokens,
                usage_estimated=entry.usage_estimated,
                latency_ms=entry.latency_ms,
                time_to_first_token_ms=entry.time_to_first_token_ms,
                attempts=entry.attempts_count,
                fallback_used=entry.fallback_used,
            )
            session.add(log_row)
            await session.flush()

            for attempt in entry.attempt_records:
                session.add(
                    ProviderAttempt(
                        request_id=entry.request_id,
                        attempt_no=attempt.attempt_no,
                        provider=attempt.provider,
                        model=attempt.model,
                        outcome=attempt.outcome,
                        latency_ms=attempt.latency_ms,
                        error_message=attempt.error_message,
                    )
                )
            await session.commit()

    async def aggregate_usage(
        self,
        *,
        key_id: uuid.UUID | None = None,
        from_dt: datetime | None = None,
        to_dt: datetime | None = None,
        group_by: UsageGroupBy = "provider",
    ) -> list[UsageAggregateRow]:
        group_expr: ColumnElement[Any]
        if group_by == "model":
            group_expr = func.coalesce(RequestLog.served_model, RequestLog.requested_model)
        elif group_by == "day":
            group_expr = (
                func.strftime("%Y-%m-%d", RequestLog.created_at) if self.sqlite
                else func.to_char(func.timezone("UTC", RequestLog.created_at), "YYYY-MM-DD")
            )
        else:
            group_expr = func.coalesce(RequestLog.served_provider, "none")

        stmt = (
            select(
                group_expr.label("group_key"),
                func.count(RequestLog.id).label("request_count"),
                func.sum(case((RequestLog.status == "success", 1), else_=0)).label(
                    "success_count"
                ),
                func.sum(case((RequestLog.status != "success", 1), else_=0)).label("error_count"),
                func.sum(case((RequestLog.fallback_used.is_(True), 1), else_=0)).label(
                    "fallback_count"
                ),
                func.coalesce(func.sum(RequestLog.prompt_tokens), 0).label("prompt_tokens"),
                func.coalesce(func.sum(RequestLog.completion_tokens), 0).label(
                    "completion_tokens"
                ),
                func.coalesce(func.sum(RequestLog.total_tokens), 0).label("total_tokens"),
                func.coalesce(func.avg(RequestLog.latency_ms), 0.0).label("avg_latency_ms"),
            )
            .group_by(group_expr)
            .order_by(func.count(RequestLog.id).desc())
        )

        if key_id is not None:
            stmt = stmt.where(RequestLog.key_id == key_id)
        if from_dt is not None:
            stmt = stmt.where(RequestLog.created_at >= from_dt)
        if to_dt is not None:
            stmt = stmt.where(RequestLog.created_at <= to_dt)

        async with self.session_factory() as session:
            rows = (await session.execute(stmt)).all()

        return [
            UsageAggregateRow(
                group_key=str(r.group_key),
                request_count=int(r.request_count or 0),
                success_count=int(r.success_count or 0),
                error_count=int(r.error_count or 0),
                fallback_count=int(r.fallback_count or 0),
                prompt_tokens=int(r.prompt_tokens or 0),
                completion_tokens=int(r.completion_tokens or 0),
                total_tokens=int(r.total_tokens or 0),
                avg_latency_ms=round(float(r.avg_latency_ms or 0.0), 2),
            )
            for r in rows
        ]

    async def list_recent_requests(
        self,
        *,
        limit: int = 50,
        key_id: uuid.UUID | None = None,
    ) -> list[RequestLogEntry]:
        stmt = select(RequestLog).order_by(RequestLog.created_at.desc()).limit(limit)
        if key_id is not None:
            stmt = stmt.where(RequestLog.key_id == key_id)

        async with self.session_factory() as session:
            logs = (await session.scalars(stmt)).all()
            if not logs:
                return []

            log_ids = [row.id for row in logs]
            att_stmt = (
                select(ProviderAttempt)
                .where(ProviderAttempt.request_id.in_(log_ids))
                .order_by(ProviderAttempt.attempt_no.asc())
            )
            attempts = (await session.scalars(att_stmt)).all()

        attempts_by_req: dict[uuid.UUID, list[AttemptRecord]] = {}
        for att in attempts:
            attempts_by_req.setdefault(att.request_id, []).append(
                AttemptRecord(
                    attempt_no=att.attempt_no,
                    provider=att.provider,
                    model=att.model,
                    outcome=att.outcome,
                    latency_ms=att.latency_ms,
                    error_message=att.error_message,
                )
            )

        return [
            RequestLogEntry(
                request_id=row.id,
                key_id=row.key_id,
                created_at=row.created_at,
                requested_model=row.requested_model,
                served_provider=row.served_provider,
                served_model=row.served_model,
                status=row.status,
                http_status=row.http_status,
                error_kind=row.error_kind,
                stream=row.stream,
                prompt_tokens=row.prompt_tokens,
                completion_tokens=row.completion_tokens,
                total_tokens=row.total_tokens,
                usage_estimated=row.usage_estimated,
                latency_ms=row.latency_ms,
                time_to_first_token_ms=row.time_to_first_token_ms,
                attempts_count=row.attempts,
                fallback_used=row.fallback_used,
                attempt_records=attempts_by_req.get(row.id, []),
            )
            for row in logs
        ]


class BackgroundUsageLogger:
    """Decouples DB telemetry writes from the hot request path via an asyncio.Queue."""

    def __init__(self, store: UsageStore, *, max_queue_size: int = 10_000) -> None:
        self.store = store
        self.queue: asyncio.Queue[RequestLogEntry] = asyncio.Queue(maxsize=max_queue_size)
        self._worker_task: asyncio.Task[None] | None = None

    def start(self) -> None:
        if self._worker_task is None or self._worker_task.done():
            self._worker_task = asyncio.create_task(self._worker_loop())

    async def stop(self) -> None:
        await self.flush()
        if self._worker_task is not None:
            self._worker_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._worker_task
            self._worker_task = None

    def enqueue(self, entry: RequestLogEntry) -> None:
        try:
            self.queue.put_nowait(entry)
        except asyncio.QueueFull:
            logger.warning("Usage log queue full; dropping entry for request %s", entry.request_id)

    async def flush(self) -> None:
        if self._worker_task is not None and not self._worker_task.done():
            await self.queue.join()
            return
        while not self.queue.empty():
            entry = self.queue.get_nowait()
            try:
                await self.store.persist_entry(entry)
            finally:
                self.queue.task_done()

    async def _worker_loop(self) -> None:
        while True:
            entry = await self.queue.get()
            try:
                await self.store.persist_entry(entry)
            except Exception:
                logger.exception("Failed to persist usage entry for request %s", entry.request_id)
            finally:
                self.queue.task_done()