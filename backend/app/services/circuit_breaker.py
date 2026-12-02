import time
from collections.abc import Awaitable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Protocol

from app.core.config import BreakerConfig


class BreakerState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


@dataclass(frozen=True)
class ProviderBreakerStatus:
    provider: str
    configured: bool
    state: BreakerState
    consecutive_failures: int
    open_until: str | None
    last_error_at: str | None
    success_count: int
    failure_count: int

class AsyncRedisLike(Protocol):
    def hgetall(self, name: str) -> Awaitable[dict[Any, Any]]: ...

    def eval(self, script: str, numkeys: int, *keys_and_args: Any) -> Awaitable[Any]: ...


# Atomic transition: checks if open; if cooldown expired, moves to half_open and claims probe slot.
# Returns 1 if blocked (open), 0 if allowed (closed or permitted half_open probe).
_CHECK_AND_CLAIM_LUA = """
local key = KEYS[1]
local now = tonumber(ARGV[1])
local half_open_max = tonumber(ARGV[2])

local state = redis.call('HGET', key, 'state') or 'closed'
if state == 'closed' then
    return 0
end

if state == 'open' then
    local open_until = tonumber(redis.call('HGET', key, 'open_until') or '0')
    if now >= open_until then
        redis.call('HSET', key, 'state', 'half_open', 'half_open_inflight', 1)
        return 0
    end
    return 1
end

if state == 'half_open' then
    local inflight = tonumber(redis.call('HGET', key, 'half_open_inflight') or '0')
    if inflight < half_open_max then
        redis.call('HINCRBY', key, 'half_open_inflight', 1)
        return 0
    end
    return 1
end

return 0
"""

_RECORD_SUCCESS_LUA = """
local key = KEYS[1]
redis.call('HSET', key,
    'state', 'closed',
    'consecutive_failures', 0,
    'half_open_inflight', 0
)
redis.call('HDEL', key, 'open_until')
redis.call('HINCRBY', key, 'success_total', 1)
return 1
"""

_RECORD_FAILURE_LUA = """
local key = KEYS[1]
local now = tonumber(ARGV[1])
local threshold = tonumber(ARGV[2])
local cooldown = tonumber(ARGV[3])
local has_retry_after = tonumber(ARGV[4])
local last_error_iso = ARGV[5]

local state = redis.call('HGET', key, 'state') or 'closed'
local failures = redis.call('HINCRBY', key, 'consecutive_failures', 1)
redis.call('HINCRBY', key, 'failure_total', 1)
redis.call('HSET', key, 'last_error_at', last_error_iso)

if state == 'half_open' or failures >= threshold or has_retry_after == 1 then
    local open_until = now + cooldown
    redis.call('HSET', key,
        'state', 'open',
        'open_until', tostring(open_until),
        'half_open_inflight', 0
    )
end
return failures
"""


class RedisCircuitBreaker:
    def __init__(
        self,
        redis: AsyncRedisLike,
        config: BreakerConfig,
        *,
        key_prefix: str = "gw:cb",
    ) -> None:
        self.redis = redis
        self.config = config
        self.key_prefix = key_prefix

    def _key(self, provider: str) -> str:
        return f"{self.key_prefix}:{provider}"

    async def is_open(self, provider: str) -> bool:
        now = time.time()
        blocked = await self.redis.eval(
            _CHECK_AND_CLAIM_LUA,
            1,
            self._key(provider),
            str(now),
            str(self.config.half_open_max_calls),
        )
        return int(blocked) == 1

    async def record_success(self, provider: str) -> None:
        await self.redis.eval(
            _RECORD_SUCCESS_LUA,
            1,
            self._key(provider),
        )

    async def record_failure(
        self,
        provider: str,
        *,
        retry_after_seconds: int | None = None,
    ) -> None:
        now = time.time()
        cooldown = (
            float(retry_after_seconds)
            if retry_after_seconds is not None
            else float(self.config.open_seconds)
        )
        has_retry_after = 1 if retry_after_seconds is not None else 0
        last_error_iso = datetime.now(UTC).isoformat()

        await self.redis.eval(
            _RECORD_FAILURE_LUA,
            1,
            self._key(provider),
            str(now),
            str(self.config.failure_threshold),
            str(cooldown),
            str(has_retry_after),
            last_error_iso,
        )

    async def get_status(self, provider: str, *, configured: bool) -> ProviderBreakerStatus:
        raw = await self.redis.hgetall(self._key(provider))
        decoded: dict[str, str] = {
            (k.decode() if isinstance(k, bytes) else str(k)): (
                v.decode() if isinstance(v, bytes) else str(v)
            )
            for k, v in raw.items()
        }

        state_str = decoded.get("state", BreakerState.CLOSED.value)
        open_until_ts = float(decoded["open_until"]) if "open_until" in decoded else None

        # Reflect expired open cooldown accurately in read-only status checks
        if (
            state_str == BreakerState.OPEN.value
            and open_until_ts is not None
            and time.time() >= open_until_ts
        ):
            state_str = BreakerState.HALF_OPEN.value

        open_until_iso = (
            datetime.fromtimestamp(open_until_ts, tz=UTC).isoformat()
            if open_until_ts is not None and state_str == BreakerState.OPEN.value
            else None
        )

        return ProviderBreakerStatus(
            provider=provider,
            configured=configured,
            state=BreakerState(state_str),
            consecutive_failures=int(decoded.get("consecutive_failures", 0)),
            open_until=open_until_iso,
            last_error_at=decoded.get("last_error_at"),
            success_count=int(decoded.get("success_total", 0)),
            failure_count=int(decoded.get("failure_total", 0)),
        )