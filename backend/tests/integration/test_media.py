"""Media API tests with isolated real local profiles and mocked provider calls."""

import base64
import json
from pathlib import Path

import httpx
from cryptography.fernet import Fernet

from app.core.config import Settings
from app.main import create_app
from app.services.media import or_price

ADMIN = {"X-Admin-Token": "media-test-admin"}
CONSENT = {"X-Media-Allow-Charges": "true"}
PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jUq0AAAAASUVORK5CYII="


def test_conservative_pricing() -> None:
    assert or_price("image", "x:free", {"image": "0"}) == "catalog_free"
    assert or_price("video", "x:free", {}) == "paid"
    assert or_price("video", "x:free", {"duration": "0"}) == "catalog_free"
    assert or_price("image", "x:free", {"image": "0.01"}) == "paid"
    assert or_price("tts", "x:free", {"bad": "NaN"}) == "paid"


async def test_media_lifecycle(tmp_path: Path) -> None:
    generations: list[tuple[str, str]] = []

    def upstream(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        auth = req.headers.get("authorization", "")
        host = req.url.host
        if host == "nim":
            assert not auth
            if path == "/v1/models":
                return httpx.Response(200, json={"data": [{"id": "wan-test"}]})
            if path == "/v1/videos/generations":
                assert json.loads(req.content)["seconds"] == 4
                return httpx.Response(200, json={"data": {"b64_json": "AAAA"}})
        if path.endswith("/key"):
            return httpx.Response(200, json={"data": {"label": "mock"}})
        if path.endswith("/images/models"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "mock/image:free", "pricing_skus": {"image": "0"}},
                        {"id": "mock/paid", "pricing_skus": {"image": "0.1"}},
                    ]
                },
            )
        if path.endswith("/videos/models"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "mock/video", "pricing_skus": {"duration": "0.5"}},
                        {"id": "mock/video:free"},
                    ]
                },
            )
        if path.endswith("/audio/speech/models"):
            return httpx.Response(200, json={"data": [{"id": "mock/speech:free"}]})
        if path.endswith("/audio/transcriptions/models"):
            return httpx.Response(200, json={"data": [{"id": "mock/stt:free"}]})
        if path.endswith("/models"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "whisper-large-v3-turbo"},
                        {"id": "canopylabs/orpheus-v1-english"},
                        {"id": "mock/chat"},
                    ]
                },
            )
        if req.method == "POST":
            generations.append((path, auth))
            if path == "/api/v1/images":
                body = json.loads(req.content)
                if body["prompt"] == "quota":
                    return httpx.Response(429, json={"error": {"message": auth}})
                return httpx.Response(200, json={"data": [{"b64_json": PNG}]})
            if path == "/api/v1/videos":
                return httpx.Response(200, json={"id": "job123", "status": "queued"})
            if path.endswith("/audio/speech"):
                return httpx.Response(
                    200, content=b"RIFFtest", headers={"content-type": "audio/wav"}
                )
            if path.endswith("/audio/transcriptions"):
                assert b"recording.wav" in req.content and b"some-audio" in req.content
                return httpx.Response(200, json={"text": "Hello world"})
        if path == "/api/v1/videos/job123":
            return httpx.Response(200, json={"status": "completed"})
        if path == "/api/v1/videos/job123/content":
            return httpx.Response(200, content=b"mock-video", headers={"content-type": "video/mp4"})
        raise AssertionError(str(req.url))

    settings = Settings(
        gateway_mode="local",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'media.db'}",
        admin_token=ADMIN["X-Admin-Token"],
        byok_encryption_key=Fernet.generate_key().decode(),
        groq_api_key=None,
        gemini_api_key=None,
        openrouter_api_key=None,
        nvidia_api_key=None,
        model_metadata_enabled=False,
        nvidia_video_nim_url="http://nim:8000/v1",
    )
    app = create_app(settings)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as provider_http,
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        app.state.byok_service.http = provider_http
        app.state.byok_service.catalog.http = provider_http

        async def create(name: str, byok: bool = True) -> dict[str, str]:
            r = await client.post(
                "/admin/keys",
                headers=ADMIN,
                json={
                    "name": name,
                    "byok": byok,
                    "rpm_limit": 1000,
                },
            )
            assert r.status_code == 201, r.text
            return {"Authorization": "Bearer " + r.json()["key"]}

        a, b, legacy = await create("a"), await create("b"), await create("legacy", False)
        for headers, secret in [(a, "a-secret"), (b, "b-secret")]:
            r = await client.put(
                "/v1/byok/providers/openrouter", headers=headers, json={"api_key": secret}
            )
            assert r.status_code == 200, r.text
        r = await client.put("/v1/byok/providers/groq", headers=a, json={"api_key": "groq-a"})
        assert r.status_code == 200, r.text
        assert (await client.get("/v1/media/models", headers=legacy)).status_code == 403
        assert (await client.get("/v1/media/models")).status_code == 401
        catalog = await client.get("/v1/media/models?kind=image", headers=a)
        assert catalog.status_code == 200, catalog.text
        assert catalog.headers["cache-control"] == "no-store"
        assert {m["id"] for m in catalog.json()["data"]} == {
            "openrouter/mock/image:free",
            "openrouter/mock/paid",
        }
        assert not generations

        image = {"model": "openrouter/mock/image:free", "prompt": "a tree"}
        r = await client.post("/v1/images/generations", headers=a, json=image)
        assert r.status_code == 200, r.text
        assert base64.b64decode(r.json()["data"][0]["b64_json"]) == base64.b64decode(PNG)
        r = await client.post(
            "/v1/images/generations", headers=a, json={**image, "prompt": "quota"}
        )
        assert r.status_code == 429 and "a-secret" not in r.text
        assert len(generations) == 2
        paid = {**image, "model": "openrouter/mock/paid"}
        assert (
            await client.post("/v1/images/generations", headers={**a, **CONSENT}, json=paid)
        ).status_code == 403

        async def policy(value: str) -> None:
            r = await client.put("/v1/byok/policy", headers=a, json={"pricing_policy": value})
            assert r.status_code == 200, r.text

        await policy("allow_unverified")
        groq = {"model": "groq/canopylabs/orpheus-v1-english", "input": "hello", "voice": "troy"}
        assert (await client.post("/v1/audio/speech", headers=a, json=groq)).status_code == 403
        speech = await client.post("/v1/audio/speech", headers={**a, **CONSENT}, json=groq)
        assert speech.status_code == 200 and speech.content == b"RIFFtest"
        r = await client.post(
            "/v1/audio/transcriptions",
            headers={**a, **CONSENT},
            data={"model": "groq/whisper-large-v3-turbo"},
            files={"file": ("test.wav", b"some-audio")},
        )
        assert r.status_code == 200 and r.json()["text"] == "Hello world", r.text

        nim = await client.post(
            "/v1/videos",
            headers={**a, **CONSENT},
            json={"model": "nvidia-local/wan-test", "prompt": "a tree"},
        )
        assert nim.status_code == 200 and nim.json()["status"] == "completed", nim.text
        await policy("any")
        assert (
            await client.post("/v1/images/generations", headers=a, json=paid)
        ).status_code == 403
        assert (
            await client.post("/v1/images/generations", headers={**a, **CONSENT}, json=paid)
        ).status_code == 200
        video = {"model": "openrouter/mock/video", "prompt": "a tree"}
        r = await client.post("/v1/videos", headers={**a, **CONSENT}, json=video)
        assert r.status_code == 200, r.text
        token = r.json()["id"]
        assert token != "job123" and r.json()["status"] == "queued"
        assert (await client.get(f"/v1/videos/{token}", headers=b)).status_code == 404
        assert (await client.get(f"/v1/videos/{token}/content", headers=b)).status_code == 404
        r = await client.get(f"/v1/videos/{token}", headers=a)
        assert r.status_code == 200 and r.json()["status"] == "completed"
        r = await client.get(f"/v1/videos/{token}/content", headers=a)
        assert r.status_code == 200 and r.content == b"mock-video"
        r = await client.put("/v1/byok/providers/openrouter", headers=a, json={"api_key": "new-a"})
        assert r.status_code == 200
        assert (await client.get(f"/v1/videos/{token}", headers=a)).status_code == 404
