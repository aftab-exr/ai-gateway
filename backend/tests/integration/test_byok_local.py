"""Real SQLite lifespan, mocked upstreams: no live API quota or Redis needed."""

import json
from pathlib import Path

import httpx
from cryptography.fernet import Fernet
from sqlalchemy import select

from app.core.config import Settings
from app.db.models import ProviderCredential
from app.main import create_app
from app.providers.registry import build_provider_registry

ADMIN = "isolated-test-admin"
AUTH = {"X-Admin-Token": ADMIN}


def header(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


async def test_local_byok_lifecycle_and_isolation(tmp_path: Path) -> None:
    calls: list[tuple[str, str, str]] = []
    catalog_version = 1

    def upstream(request: httpx.Request) -> httpx.Response:
        secret = request.headers.get("Authorization", "").removeprefix("Bearer ")
        path = request.url.path
        calls.append((request.url.host or "", path, secret))
        if request.url.host == "models.dev":
            assert not request.headers.get("Authorization")
            return httpx.Response(
                200,
                json={
                    "nvidia": {
                        "models": {
                            "mock/nim-chat": {
                                "tool_call": True,
                                "limit": {"context": 131072, "output": 8192},
                            },
                            "not-in-provider-list": {
                                "tool_call": True,
                                "limit": {"context": 90000},
                            },
                        }
                    }
                },
            )
        if path.endswith("/key"):
            return httpx.Response(200, json={"data": {"label": "mock"}})
        if path.endswith("/models"):
            if request.url.host == "api.groq.com":
                return httpx.Response(
                    200,
                    json={
                        "data": [
                            {"id": f"{secret}-chat-{catalog_version}", "context_window": 32000},
                            {"id": "whisper-not-chat"},
                        ]
                    },
                )
            if request.url.host == "integrate.api.nvidia.com":
                return httpx.Response(
                    200, json={"data": [{"id": "mock/nim-chat"}, {"id": "mock/nim-embedding"}]}
                )
            if request.url.host == "generativelanguage.googleapis.com":
                return httpx.Response(200, json={"data": [{"id": "models/gemini-test"}]})
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "mock/coder:free",
                            "pricing": {"prompt": "0", "completion": "0"},
                            "supported_parameters": ["tools"],
                            "context_length": 50000,
                        },
                        {"id": "mock/paid", "pricing": {"prompt": "0.1", "completion": "0"}},
                    ]
                },
            )
        if path.endswith("/chat/completions"):
            body = json.loads(request.content)
            if secret == "account-a" and body["model"].endswith("chat-2"):
                return httpx.Response(429, json={"error": {"message": "quota"}})
            if body.get("stream"):
                frame = {
                    "id": "mock",
                    "choices": [
                        {"index": 0, "delta": {"content": secret}, "finish_reason": "stop"},
                    ],
                }
                return httpx.Response(200, content=f"data: {json.dumps(frame)}\n\ndata: [DONE]\n\n")
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {"role": "assistant", "content": secret},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                },
            )
        raise AssertionError(request.url)

    settings = Settings(
        gateway_mode="local",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'test.db'}",
        admin_token=ADMIN,
        byok_encryption_key=Fernet.generate_key().decode(),
        groq_api_key="shared-secret",
        gemini_api_key=None,
        openrouter_api_key=None,
    )
    app = create_app(settings)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as provider_http,
    ):
        svc = app.state.byok_service
        svc.http = provider_http
        svc.catalog.http = provider_http
        app.state.providers = build_provider_registry(
            app.state.gateway_config,
            settings,
            provider_http,
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            health = (await client.get("/health")).json()
            assert health["sqlite"] == "ok" and health["mode"] == "local"
            assert "redis" not in health

            async def create(name: str, isolated: bool = True) -> str:
                res = await client.post(
                    "/admin/keys",
                    headers=AUTH,
                    json={
                        "name": name,
                        "byok": isolated,
                        "rpm_limit": 1000,
                    },
                )
                assert res.status_code == 201, res.text
                assert res.json()["byok"] is isolated
                return str(res.json()["key"])

            a, b, legacy = await create("a"), await create("b"), await create("old", False)
            # Isolated empty account fails closed, not to the configured shared provider.
            request = {"model": "auto", "messages": [{"role": "user", "content": "test"}]}
            no_key = await client.post("/v1/chat/completions", headers=header(a), json=request)
            assert no_key.status_code == 400 and not calls
            assert (
                await client.get("/v1/byok/providers", headers=header(legacy))
            ).status_code == 403
            assert (await client.get("/v1/byok/providers")).status_code == 401
            for bearer, secret in [(a, "account-a"), (b, "account-b")]:
                res = await client.put(
                    "/v1/byok/providers/groq", headers=header(bearer), json={"api_key": secret}
                )
                assert res.status_code == 200, res.text
                assert secret not in res.text
                # Unknown account pricing is blocked until explicitly opted in.
                listing = await client.get("/v1/models", headers=header(bearer))
                assert listing.json()["data"] == []
                res = await client.put(
                    "/v1/byok/policy",
                    headers=header(bearer),
                    json={"pricing_policy": "allow_unverified"},
                )
                assert res.status_code == 200

            res = await client.put(
                "/v1/byok/providers/openrouter", headers=header(a), json={"api_key": "router-a"}
            )
            assert res.status_code == 200, res.text
            models_a = (await client.get("/v1/models", headers=header(a))).json()["data"]
            ids_a = {m["id"] for m in models_a}
            assert "groq/account-a-chat-1" in ids_a
            assert "groq/account-b-chat-1" not in ids_a
            assert "openrouter/mock/coder:free" in ids_a and "openrouter/mock/paid" not in ids_a
            assert "free" in ids_a and "coding" in ids_a
            assert not any("whisper" in i for i in ids_a)
            models_b = (await client.get("/v1/models", headers=header(b))).json()["data"]
            assert "groq/account-b-chat-1" in {m["id"] for m in models_b}
            wrong_key = await client.post(
                "/v1/chat/completions",
                headers=header(b),
                json={
                    **request,
                    "model": "groq/account-a-chat-1",
                },
            )
            assert wrong_key.status_code == 400
            for bearer, secret in [(a, "account-a"), (b, "account-b"), (legacy, "shared-secret")]:
                res = await client.post(
                    "/v1/chat/completions", headers=header(bearer), json=request
                )
                assert res.status_code == 200, res.text
                assert res.json()["choices"][0]["message"]["content"] == secret
            nim = await client.put(
                "/v1/byok/providers/nvidia", headers=header(b), json={"api_key": "nim-b"}
            )
            assert nim.status_code == 200, nim.text
            nim_models = (await client.get("/v1/models", headers=header(b))).json()["data"]
            nim_info = next(m for m in nim_models if m["id"] == "nvidia/mock/nim-chat")
            assert nim_info["context_length"] == 131072
            assert nim_info["supports_tools"] is True
            assert nim_info["metadata_source"] == "provider + models.dev"
            assert nim_info["pricing"] == "unknown"
            assert not any("not-in-provider-list" in m["id"] for m in nim_models)
            assert not any("embedding" in m["id"] for m in nim_models)
            long_alias = next(m for m in nim_models if m["id"] == "coding-long")
            assert long_alias["context_length"] == 131072
            assert long_alias["max_output_tokens"] == 8192
            nim_chat = await client.post(
                "/v1/chat/completions",
                headers=header(b),
                json={**request, "model": "coding-long"},
            )
            assert nim_chat.status_code == 200, nim_chat.text
            assert nim_chat.headers["X-Gateway-Provider"] == "nvidia"
            assert nim_chat.json()["choices"][0]["message"]["content"] == "nim-b"
            assert not any(
                m["id"].startswith("nvidia/")
                for m in (await client.get("/v1/models", headers=header(a))).json()["data"]
            )
            await client.delete("/v1/byok/providers/nvidia", headers=header(b))
            gemini = await client.put(
                "/v1/byok/providers/gemini", headers=header(b), json={"api_key": "gemini-b"}
            )
            assert gemini.status_code == 200, gemini.text
            gemini_chat = await client.post(
                "/v1/chat/completions",
                headers=header(b),
                json={**request, "model": "gemini/gemini-test"},
            )
            assert gemini_chat.status_code == 200, gemini_chat.text
            assert gemini_chat.json()["choices"][0]["message"]["content"] == "gemini-b"
            await client.delete("/v1/byok/providers/gemini", headers=header(b))
            strict_free = await client.post(
                "/v1/chat/completions",
                headers=header(a),
                json={
                    **request,
                    "model": "free",
                },
            )
            assert strict_free.headers["X-Gateway-Provider"] == "openrouter"
            paid = await client.post(
                "/v1/chat/completions",
                headers=header(a),
                json={
                    **request,
                    "model": "openrouter/mock/paid",
                },
            )
            assert paid.status_code == 400

            # Catalog cache keeps old data until explicitly refreshed.
            catalog_version = 2
            stale = (await client.get("/v1/models", headers=header(a))).json()["data"]
            assert "groq/account-a-chat-1" in {m["id"] for m in stale}
            refresh = await client.post("/v1/byok/refresh", headers=header(a))
            assert refresh.status_code == 200
            fresh = (await client.get("/v1/models", headers=header(a))).json()["data"]
            assert "groq/account-a-chat-2" in {m["id"] for m in fresh}
            assert "groq/account-a-chat-1" not in {m["id"] for m in fresh}

            failover = await client.post("/v1/chat/completions", headers=header(a), json=request)
            assert failover.status_code == 200
            assert failover.headers["X-Gateway-Provider"] == "openrouter"
            assert failover.headers["X-Gateway-Fallback"] == "true"
            stream = await client.post(
                "/v1/chat/completions",
                headers=header(b),
                json={
                    **request,
                    "stream": True,
                },
            )
            assert stream.status_code == 200 and "account-b" in stream.text
            assert "[DONE]" in stream.text
            # SQLite durable telemetry, including daily aggregation.
            await app.state.usage_logger.flush()
            usage = await client.get("/admin/usage?group_by=day", headers=AUTH)
            assert usage.status_code == 200 and usage.json()["items"]
            keys = (await client.get("/admin/keys", headers=AUTH)).json()
            aid = next(k["id"] for k in keys if k["name"] == "a")
            async with app.state.session_factory() as session:
                rows = (await session.scalars(select(ProviderCredential))).all()
                assert len(rows) == 3
                assert all("account-a" not in r.ciphertext for r in rows)
                assert all("router-a" not in r.ciphertext for r in rows)
            await client.delete(f"/admin/keys/{aid}", headers=AUTH)
            assert (await client.get("/v1/models", headers=header(a))).status_code == 401
            async with app.state.session_factory() as session:
                rows = (await session.scalars(select(ProviderCredential))).all()
                assert len(rows) == 1
            await client.delete("/v1/byok/providers/groq", headers=header(b))
            no_fallback = await client.post("/v1/chat/completions", headers=header(b), json=request)
            assert no_fallback.status_code == 400
