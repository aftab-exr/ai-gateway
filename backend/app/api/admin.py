import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from app.core.auth import AuthenticatedKey, KeyStoreDep, require_admin_token
from app.core.config import Settings
from app.core.errors import GatewayError
from app.schemas.admin import (
    AttemptDetailItem,
    CreateKeyRequest,
    CreateKeyResponse,
    KeySummaryResponse,
    RequestLogItem,
    UsageGroupItem,
    UsageReportResponse,
)
from app.services.usage import UsageGroupBy, UsageStore

router = APIRouter(
    prefix="/admin",
    tags=["admin"],
    dependencies=[Depends(require_admin_token)],
)


def get_usage_store(request: Request) -> UsageStore:
    store: UsageStore = request.app.state.usage_store
    return store


UsageStoreDep = Annotated[UsageStore, Depends(get_usage_store)]


def _to_summary(record: AuthenticatedKey) -> KeySummaryResponse:
    return KeySummaryResponse(
        id=record.id,
        name=record.name,
        key_prefix=record.key_prefix,
        rpm_limit=record.rpm_limit,
        daily_limit=record.daily_limit,
        created_at=record.created_at,
        revoked_at=record.revoked_at,
        last_used_at=record.last_used_at,
        byok=record.byok,
    )


@router.post("/keys", response_model=CreateKeyResponse, status_code=201)
async def create_api_key(
    body: CreateKeyRequest,
    request: Request,
    key_store: KeyStoreDep,
) -> CreateKeyResponse:
    settings: Settings = request.app.state.settings
    rpm_limit = body.rpm_limit if body.rpm_limit is not None else settings.default_rpm_limit
    daily_limit = (
        body.daily_limit if body.daily_limit is not None else settings.default_daily_limit
    )

    if body.byok:
        if getattr(request.app.state, "byok_service", None) is None:
            raise GatewayError(
                "BYOK is not enabled: configure BYOK_ENCRYPTION_KEY",
                status_code=503, error_type="service_unavailable", code="byok_disabled",
            )
        record, raw_key = await key_store.create_key(
            name=body.name, rpm_limit=rpm_limit, daily_limit=daily_limit, byok=True,
        )
    else:
        record, raw_key = await key_store.create_key(
            name=body.name, rpm_limit=rpm_limit, daily_limit=daily_limit,
        )
    return CreateKeyResponse(
        id=record.id,
        name=record.name,
        key_prefix=record.key_prefix,
        rpm_limit=record.rpm_limit,
        daily_limit=record.daily_limit,
        created_at=record.created_at,
        revoked_at=record.revoked_at,
        last_used_at=record.last_used_at,
        byok=record.byok,
        key=raw_key,
    )


@router.get("/keys", response_model=list[KeySummaryResponse])
async def list_api_keys(key_store: KeyStoreDep) -> list[KeySummaryResponse]:
    records = await key_store.list_keys()
    return [_to_summary(r) for r in records]


@router.delete("/keys/{key_id}", response_model=KeySummaryResponse)
async def revoke_api_key(
    key_id: uuid.UUID,
    key_store: KeyStoreDep,
) -> KeySummaryResponse:
    revoked = await key_store.revoke_key(key_id)
    if revoked is None:
        raise GatewayError(
            f"Gateway key '{key_id}' not found",
            status_code=404,
            error_type="not_found_error",
            code="key_not_found",
        )
    return _to_summary(revoked)


@router.get("/usage", response_model=UsageReportResponse)
async def get_usage_report(
    usage_store: UsageStoreDep,
    key_id: Annotated[uuid.UUID | None, Query()] = None,
    from_dt: Annotated[datetime | None, Query(alias="from")] = None,
    to_dt: Annotated[datetime | None, Query(alias="to")] = None,
    group_by: Annotated[UsageGroupBy, Query()] = "provider",
) -> UsageReportResponse:
    rows = await usage_store.aggregate_usage(
        key_id=key_id,
        from_dt=from_dt,
        to_dt=to_dt,
        group_by=group_by,
    )
    return UsageReportResponse(
        group_by=group_by,
        items=[
            UsageGroupItem(
                group_key=r.group_key,
                request_count=r.request_count,
                success_count=r.success_count,
                error_count=r.error_count,
                fallback_count=r.fallback_count,
                prompt_tokens=r.prompt_tokens,
                completion_tokens=r.completion_tokens,
                total_tokens=r.total_tokens,
                avg_latency_ms=r.avg_latency_ms,
            )
            for r in rows
        ],
    )


@router.get("/requests", response_model=list[RequestLogItem])
async def list_recent_requests(
    usage_store: UsageStoreDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    key_id: Annotated[uuid.UUID | None, Query()] = None,
) -> list[RequestLogItem]:
    entries = await usage_store.list_recent_requests(limit=limit, key_id=key_id)
    return [
        RequestLogItem(
            request_id=e.request_id,
            key_id=e.key_id,
            created_at=e.created_at,
            requested_model=e.requested_model,
            served_provider=e.served_provider,
            served_model=e.served_model,
            status=e.status,
            http_status=e.http_status,
            error_kind=e.error_kind,
            stream=e.stream,
            prompt_tokens=e.prompt_tokens,
            completion_tokens=e.completion_tokens,
            total_tokens=e.total_tokens,
            usage_estimated=e.usage_estimated,
            latency_ms=e.latency_ms,
            time_to_first_token_ms=e.time_to_first_token_ms,
            attempts=e.attempts_count,
            fallback_used=e.fallback_used,
            attempt_details=[
                AttemptDetailItem(
                    attempt_no=a.attempt_no,
                    provider=a.provider,
                    model=a.model,
                    outcome=a.outcome,
                    latency_ms=a.latency_ms,
                    error_message=a.error_message,
                )
                for a in e.attempt_records
            ],
        )
        for e in entries
    ]