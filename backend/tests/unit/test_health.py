from pathlib import Path

from httpx import AsyncClient

from app.core.config import load_gateway_config


async def test_health_endpoint_returns_ok(client: AsyncClient) -> None:
    response = await client.get("/health")
    assert response.status_code == 200

    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["service"] == "AI Gateway"
    assert "timestamp" in payload
    assert payload["configured_providers"] == ["groq"]


async def test_cors_headers_on_preflight(client: AsyncClient) -> None:
    response = await client.options(
        "/health",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"


def test_load_gateway_config_parses_providers_yaml() -> None:
    cfg = load_gateway_config(Path("config/providers.yaml"))
    assert "groq" in cfg.providers
    assert "auto" in cfg.aliases
    assert cfg.resilience.max_attempts == 3
    assert cfg.resilience.breaker.failure_threshold == 3