from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from enum import StrEnum

from app.schemas.openai import (
    ChatCompletionChunk,
    ChatCompletionRequest,
    ChatCompletionResponse,
)


class ProviderErrorKind(StrEnum):
    RATE_LIMITED = "rate_limited"
    UNAVAILABLE = "unavailable"
    AUTH = "auth"
    BAD_REQUEST = "bad_request"
    CONTENT_FILTER = "content_filter"
    CONTEXT_TOO_LONG = "context_too_long"

    @property
    def is_retriable(self) -> bool:
        return self in {
            ProviderErrorKind.RATE_LIMITED,
            ProviderErrorKind.UNAVAILABLE,
            ProviderErrorKind.AUTH,
            ProviderErrorKind.CONTEXT_TOO_LONG,
        }

    @property
    def counts_toward_breaker(self) -> bool:
        return self in {
            ProviderErrorKind.RATE_LIMITED,
            ProviderErrorKind.UNAVAILABLE,
            ProviderErrorKind.AUTH,
        }


class ProviderError(Exception):
    def __init__(
        self,
        kind: ProviderErrorKind,
        provider: str,
        message: str,
        *,
        status_code: int | None = None,
        retry_after_seconds: int | None = None,
    ) -> None:
        super().__init__(f"[{provider}] {kind.value}: {message}")
        self.kind = kind
        self.provider = provider
        self.message = message
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds


class Provider(ABC):
    name: str

    @abstractmethod
    async def chat(
        self,
        req: ChatCompletionRequest,
        model: str,
        *,
        timeout: float | None = None,
    ) -> ChatCompletionResponse: ...

    @abstractmethod
    def chat_stream(
        self,
        req: ChatCompletionRequest,
        model: str,
        *,
        timeout: float | None = None,
    ) -> AsyncIterator[ChatCompletionChunk]: ...

    @abstractmethod
    async def health_check(self) -> bool: ...