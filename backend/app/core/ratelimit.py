import math
import time
from collections.abc import Awaitable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol


class RateLimitRedisLike(Protocol):
    def eval(self, script: str, numkeys: int, *keys_and_args: Any) -> Awaitable[Any]: ...


@dataclass(frozen=True)
class RateLimitDecision:
    allowed: bool
    retry_after_seconds: int | None
    limit_type: str | None
    rpm_remaining: int
    daily_remaining: int


# Atomic check-and-increment for both fixed 60s RPM window and UTC daily quota.
# Avoids incrementing the daily counter when RPM is rejected (and vice versa).
_RATE_LIMIT_LUA = """
local rpm_key = KEYS[1]
local day_key = KEYS[2]
local rpm_limit = tonumber(ARGV[1])
local daily_limit = tonumber(ARGV[2])
local rpm_ttl = tonumber(ARGV[3])
local day_ttl = tonumber(ARGV[4])

local cur_rpm = tonumber(redis.call('GET', rpm_key) or '0')
if cur_rpm >= rpm_limit then
    local ttl = redis.call('TTL', rpm_key)
    if ttl < 1 then ttl = rpm_ttl end
    return {0, 1, ttl, 0, math.max(0, daily_limit - tonumber(redis.call('GET', day_key) or '0'))}
end

local cur_day = tonumber(redis.call('GET', day_key) or '0')
if cur_day >= daily_limit then
    local ttl = redis.call('TTL', day_key)
    if ttl < 1 then ttl = day_ttl end
    return {0, 2, ttl, math.max(0, rpm_limit - cur_rpm), 0}
end

local new_rpm = redis.call('INCR', rpm_key)
if new_rpm == 1 then
    redis.call('EXPIRE', rpm_key, rpm_ttl)
end

local new_day = redis.call('INCR', day_key)
if new_day == 1 then
    redis.call('EXPIRE', day_key, day_ttl)
end

return {1, 0, 0, math.max(0, rpm_limit - new_rpm), math.max(0, daily_limit - new_day)}
"""


def seconds_until_utc_midnight(now: datetime | None = None) -> int:
    current = now or datetime.now(UTC)
    next_midnight = (current + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max(1, math.ceil((next_midnight - current).total_seconds()))


class RedisRateLimiter:
    def __init__(
        self,
        redis: RateLimitRedisLike,
        *,
        key_prefix: str = "gw:rl",
    ) -> None:
        self.redis = redis
        self.key_prefix = key_prefix

    async def check_and_consume(
        self,
        key_id: str,
        *,
        rpm_limit: int,
        daily_limit: int,
    ) -> RateLimitDecision:
        now_dt = datetime.now(UTC)
        minute_bucket = int(time.time() // 60)
        day_bucket = now_dt.strftime("%Y-%m-%d")

        rpm_key = f"{self.key_prefix}:rpm:{key_id}:{minute_bucket}"
        day_key = f"{self.key_prefix}:day:{key_id}:{day_bucket}"

        rpm_ttl = max(1, 60 - int(time.time() % 60))
        day_ttl = seconds_until_utc_midnight(now_dt)

        raw = await self.redis.eval(
            _RATE_LIMIT_LUA,
            2,
            rpm_key,
            day_key,
            str(rpm_limit),
            str(daily_limit),
            str(rpm_ttl),
            str(day_ttl),
        )
        allowed = int(raw[0]) == 1
        reject_reason = int(raw[1])
        retry_after = int(raw[2]) if not allowed else None
        rpm_remaining = int(raw[3])
        daily_remaining = int(raw[4])

        limit_type: str | None = None
        if reject_reason == 1:
            limit_type = "rpm_limit_exceeded"
        elif reject_reason == 2:
            limit_type = "daily_quota_exceeded"

        return RateLimitDecision(
            allowed=allowed,
            retry_after_seconds=retry_after,
            limit_type=limit_type,
            rpm_remaining=rpm_remaining,
            daily_remaining=daily_remaining,
        )


class RateLimiter(Protocol):
    async def check_and_consume(
        self,
        key_id: str,
        *,
        rpm_limit: int,
        daily_limit: int,
    ) -> RateLimitDecision: ...


class MemoryRateLimiter:
    """Single-process limiter with the same fixed UTC windows as Redis."""

    def __init__(self) -> None:
        self.minute: dict[str, int] = {}
        self.daily: dict[str, int] = {}
        self.minute_bucket = -1
        self.day_bucket = ""

    async def check_and_consume(
        self,
        key_id: str,
        *,
        rpm_limit: int,
        daily_limit: int,
    ) -> RateLimitDecision:
        now = datetime.now(UTC)
        minute_bucket = int(now.timestamp() // 60)
        day_bucket = now.date().isoformat()
        if minute_bucket != self.minute_bucket:
            self.minute.clear()
            self.minute_bucket = minute_bucket
        if day_bucket != self.day_bucket:
            self.daily.clear()
            self.day_bucket = day_bucket
        rpm = self.minute.get(key_id, 0)
        day = self.daily.get(key_id, 0)
        rpm_left = max(0, rpm_limit - rpm)
        day_left = max(0, daily_limit - day)
        if not rpm_left:
            return RateLimitDecision(False, 60 - now.second, "rpm_limit_exceeded", 0, day_left)
        if not day_left:
            return RateLimitDecision(
                False, seconds_until_utc_midnight(now), "daily_quota_exceeded", rpm_left, 0
            )
        self.minute[key_id] = rpm + 1
        self.daily[key_id] = day + 1
        return RateLimitDecision(True, None, None, rpm_left - 1, day_left - 1)
