import hashlib
import hmac
import secrets
from dataclasses import dataclass

KEY_PREFIX_TAG = "gw_live_"
DISPLAY_PREFIX_LEN = 8


@dataclass(frozen=True)
class GeneratedGatewayKey:
    raw_key: str
    key_prefix: str
    key_hash: str


def hash_api_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def generate_gateway_key() -> GeneratedGatewayKey:
    token = secrets.token_urlsafe(32)
    raw_key = f"{KEY_PREFIX_TAG}{token}"
    return GeneratedGatewayKey(
        raw_key=raw_key,
        key_prefix=raw_key[:DISPLAY_PREFIX_LEN],
        key_hash=hash_api_key(raw_key),
    )


def constant_time_equals(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))