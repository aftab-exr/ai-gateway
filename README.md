# AI Gateway — Multi-Provider LLM Routing & Resilience Control Plane

An OpenAI-compatible AI Gateway built with **FastAPI**, **Redis**, **PostgreSQL**, and a **React + TypeScript** control plane. It routes `/v1/chat/completions` traffic across multiple LLM providers (Groq, Google Gemini, OpenRouter, or any OpenAI-compatible endpoint) with atomic circuit breakers, automatic failover, sliding-window rate limits, SSE streaming, and asynchronous usage telemetry.

## Architecture

- **OpenAI Drop-In API (`/v1/chat/completions`, `/v1/models`)**: Works with standard OpenAI SDKs by changing `base_url` and `api_key`.
- **Config-Driven Routing (`backend/config/providers.yaml`)**: Supports model aliases (`auto`, `fast`, `smart`) with ordered fallback chains as well as explicit `provider/model` targeting.
- **Redis Circuit Breakers & Rate Limiting**:
  - Per-provider `CLOSED -> OPEN -> HALF_OPEN` state machine backed by Redis with `Retry-After` honoring.
  - Per-key atomic RPM sliding window (`ZSET` + Lua) and daily quota counters (`INCR` + `EXPIREAT`).
- **Resilient SSE Streaming**: Buffers only until the first upstream chunk arrives—enabling transparent provider failover before headers commit—while tracking Time-To-First-Token (TTFT) and cleanly cancelling upstream streams on client disconnect.
- **Non-Blocking Telemetry**: Decouples PostgreSQL writes (`request_logs` and `provider_attempts`) from the hot path via an `asyncio.Queue` background worker.

## Quickstart (Development)

1. Copy environment variables and add at least one upstream provider key:
   ```bash
   cp .env.example .env
   # Set GROQ_API_KEY, GEMINI_API_KEY, or OPENROUTER_API_KEY