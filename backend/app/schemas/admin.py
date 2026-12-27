import uuid
from datetime import datetime

from pydantic import BaseModel, Field


class CreateKeyRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    rpm_limit: int | None = Field(default=None, ge=1, le=100_000)
    daily_limit: int | None = Field(default=None, ge=1, le=10_000_000)
    byok: bool = False


class KeySummaryResponse(BaseModel):
    id: uuid.UUID
    name: str
    key_prefix: str
    rpm_limit: int
    daily_limit: int
    created_at: datetime
    revoked_at: datetime | None
    last_used_at: datetime | None
    byok: bool = False


class CreateKeyResponse(KeySummaryResponse):
    key: str


class UsageGroupItem(BaseModel):
    group_key: str
    request_count: int
    success_count: int
    error_count: int
    fallback_count: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    avg_latency_ms: float


class UsageReportResponse(BaseModel):
    group_by: str
    items: list[UsageGroupItem]


class AttemptDetailItem(BaseModel):
    attempt_no: int
    provider: str
    model: str
    outcome: str
    latency_ms: int
    error_message: str | None


class RequestLogItem(BaseModel):
    request_id: uuid.UUID
    key_id: uuid.UUID | None
    created_at: datetime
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
    attempts: int
    fallback_used: bool
    attempt_details: list[AttemptDetailItem]