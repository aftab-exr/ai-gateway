from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import yaml
from cryptography.fernet import Fernet
from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ProviderConfig(BaseModel):
    type: str = "openai_compat"
    base_url: str
    api_key_env: str
    timeout_seconds: float = 30.0


class AliasTarget(BaseModel):
    provider: str
    model: str


ProviderDefinitionConfig = ProviderConfig
AliasTargetConfig = AliasTarget


class BreakerConfig(BaseModel):
    failure_threshold: int = 3
    open_seconds: int = 30
    half_open_max_calls: int = 1


class ResilienceConfig(BaseModel):
    max_attempts: int = 3
    byok_max_attempts: int | None = Field(default=None, ge=1, le=10)
    total_timeout_seconds: float = 60.0
    retry_same_target_on_429: bool = False
    breaker: BreakerConfig = Field(default_factory=BreakerConfig)


class GatewayConfig(BaseModel):
    providers: dict[str, ProviderConfig] = Field(default_factory=dict)
    aliases: dict[str, list[AliasTarget]] = Field(default_factory=dict)
    resilience: ResilienceConfig = Field(default_factory=ResilienceConfig)


_FORBIDDEN_PROD_TOKENS = {
    "",
    "changeme",
    "secret",
    "admin",
    "test-admin-token",
    "super-secret-admin",
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    gateway_mode: Literal["server", "local"] = "server"
    byok_encryption_key: SecretStr | None = None
    static_ui_dir: str | None = None
    model_cache_seconds: int = Field(default=300, ge=15, le=3600)
    model_metadata_enabled: bool = True

    environment: Literal["development", "staging", "production"] = "development"
    app_name: str = "AI Gateway"
    log_level: str = "INFO"

    # Security & CORS
    admin_token: str = "test-admin-token"
    allowed_origins: str = "*"

    # Default rate limits applied when /admin/keys omits explicit overrides
    default_rpm_limit: int = 60
    default_daily_limit: int = 1000

    # Infrastructure (Render injects postgres:// or postgresql://)
    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/ai_gateway"
    redis_url: str = "redis://localhost:6379/0"

    # Upstream provider API keys
    groq_api_key: str | None = None
    gemini_api_key: str | None = None
    openrouter_api_key: str | None = None
    nvidia_api_key: str | None = None
    # Private, operator-configured NIM services (Community Lite only; no cloud key forwarded).
    nvidia_image_nim_url: str | None = None
    nvidia_video_nim_url: str | None = None

    # Config path relative to backend/
    gateway_config_path: str = "config/providers.yaml"

    @field_validator("nvidia_image_nim_url", "nvidia_video_nim_url")
    @classmethod
    def _validate_nim_url(cls, value: str | None) -> str | None:
        if not value:
            return None
        parsed = urlsplit(value)
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or parsed.path.rstrip("/") != "/v1"
        ):
            raise ValueError("Private NIM URL must be an HTTP(S) origin ending in /v1.")
        return value.rstrip("/")

    @field_validator("database_url", mode="before")
    @classmethod
    def _normalize_async_database_url(cls, v: str) -> str:
        url = v.strip()
        if url.startswith("postgres://"):
            return url.replace("postgres://", "postgresql+asyncpg://", 1)
        if url.startswith("postgresql://") and "+asyncpg" not in url:
            return url.replace("postgresql://", "postgresql+asyncpg://", 1)
        return url

    @field_validator("redis_url", mode="before")
    @classmethod
    def _normalize_redis_url(cls, v: str) -> str:
        return v.strip()

    @property
    def cors_origins_list(self) -> list[str]:
        raw = self.allowed_origins.strip()
        if raw == "*":
            return ["*"]
        return [origin.strip() for origin in raw.split(",") if origin.strip()]

    @model_validator(mode="after")
    def _validate_production_readiness(self) -> Settings:
        if self.byok_encryption_key is not None:
            try:
                Fernet(self.byok_encryption_key.get_secret_value().encode())
            except (ValueError, TypeError) as exc:
                raise ValueError("BYOK_ENCRYPTION_KEY must be a valid Fernet key.") from exc
        if self.gateway_mode == "local" and not self.database_url.startswith("sqlite+aiosqlite:"):
            raise ValueError("Local mode requires a sqlite+aiosqlite DATABASE_URL.")
        if self.environment == "production":
            token = self.admin_token.strip()
            if token.lower() in _FORBIDDEN_PROD_TOKENS or len(token) < 24:
                raise ValueError(
                    "ENVIRONMENT=production requires ADMIN_TOKEN to be at least 24 characters "
                    "and not a default/placeholder token."
                )

            if not any(
                [
                    self.groq_api_key,
                    self.gemini_api_key,
                    self.openrouter_api_key,
                    self.nvidia_api_key,
                    self.byok_encryption_key,
                ]
            ):
                raise ValueError(
                    "Production requires a configured provider key or BYOK_ENCRYPTION_KEY."
                )

            if self.gateway_mode == "server" and (
                "localhost" in self.database_url or "127.0.0.1" in self.database_url
            ):
                raise ValueError("ENVIRONMENT=production cannot use localhost DATABASE_URL.")

            if self.gateway_mode == "server" and (
                "localhost" in self.redis_url or "127.0.0.1" in self.redis_url
            ):
                raise ValueError("ENVIRONMENT=production cannot use localhost REDIS_URL.")

        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def load_gateway_config(path: str | Path | None = None) -> GatewayConfig:
    cfg_path = Path(path or get_settings().gateway_config_path)
    if not cfg_path.is_absolute():
        cfg_path = Path(__file__).resolve().parents[2] / cfg_path

    raw_data = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    return GatewayConfig.model_validate(raw_data)


def get_gateway_config(path: str | Path | None = None) -> GatewayConfig:
    return load_gateway_config(path)
