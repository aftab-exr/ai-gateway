"""Run against Vite preview with mocked API responses; no real credentials required."""
import datetime
import json
import os

from playwright.sync_api import sync_playwright, expect

BASE = os.environ.get("UI_URL", "http://127.0.0.1:4173")
API = "**/api/**"
now = datetime.datetime.now(datetime.timezone.utc)
key = {"id": "mock-id", "name": "coding-test", "key_prefix": "gw_live_test",
       "rpm_limit": 60, "daily_limit": 1000, "created_at": now.isoformat(),
       "revoked_at": None, "last_used_at": None, "byok":True}
providers = [
    {"provider": "groq", "configured": True, "breaker_state": "closed", "success_count": 42, "failure_count": 0, "open_until": None},
    {"provider": "gemini", "configured": True, "breaker_state": "open", "success_count": 17, "failure_count": 3, "open_until": (now+datetime.timedelta(seconds=60)).isoformat()},
    {"provider": "openrouter", "configured": False, "breaker_state": "closed", "success_count": 0, "failure_count": 0, "open_until": None},
]

def main():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH") or None, args=["--no-sandbox"])
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        errors = []
        keys = []
        sent = []
        connections = [{"provider":name,"connected":False} for name in ("groq","gemini","openrouter","nvidia")]
        policy = "verified_free"
        playground_catalog = None
        catalog_fail = False
        media_calls = []
        def route(r):
            nonlocal policy
            path = r.request.url.split("/api/")[1].split("?")[0]
            data = {}
            if path == "health": data = {"status":"ok","service":"gateway","configured_providers":["groq","gemini"],"mode":"local","byok_enabled":True}
            elif path == "health/providers": data = {"providers":providers}
            elif path == "v1/models":
                data = {"data":[{"id":"auto","targets":["groq/model"]}]}
                if connections[3]["connected"]:
                    data["data"].extend([
                        {"id":"nvidia/mock-coder","owned_by":"nvidia","targets":["nvidia/mock-coder"],"pricing":"unknown","supports_tools":True,"context_length":131072,"max_output_tokens":8192,"metadata_source":"provider + models.dev"},
                        {"id":"coding-long","is_alias":True,"targets":["nvidia/mock-coder"],"supports_tools":True,"context_length":131072,"max_output_tokens":8192}
                    ])
                if connections[0]["connected"]:
                    data["data"].append({"id":"groq/discovered-model","targets":["groq/discovered-model"],"pricing":"unknown","supports_tools":None,"context_length":8192})
                if catalog_fail:
                    return r.fulfill(status=503,json={"error":{"message":"Catalog unavailable"}})
                if playground_catalog is not None:
                    data = {"data":playground_catalog}
            elif path in ("v1/byok/providers","v1/byok/refresh"):
                data={"providers":connections,"pricing_policy":policy}
            elif path.startswith("v1/byok/providers/"):
                provider=path.split("/")[-1]
                item=next(p for p in connections if p["provider"]==provider)
                item["connected"]=r.request.method=="PUT"
                if item["connected"]: assert r.request.post_data_json["api_key"]==f"mock-{provider}"
                data=item
            elif path=="v1/byok/policy":
                policy=r.request.post_data_json["pricing_policy"]
                data={"pricing_policy":policy}
            elif path == "admin/keys":
                if r.request.method == "POST":
                    keys.append(key.copy())
                    data = {**key,"key":"gw_live_test_secret"}
                else: data = keys
            elif path == "admin/keys/mock-id":
                keys[0]["revoked_at"] = now.isoformat()
                data = keys[0]
            elif path == "admin/usage": data={"items":[]}
            elif path == "admin/requests": data=[]
            elif path == "v1/media/models":
                kind=r.request.url.split("kind=")[-1]
                models=[{"id":f"openrouter/mock/{kind}:free","model":f"mock/{kind}:free","name":f"Mock {kind}","provider":"openrouter","kind":kind,"pricing":"catalog_free","note":"Mock test model","voices":["voice"],"formats":["wav"],"durations":[4],"resolutions":["480p"],"aspect_ratios":["1:1"],"pricing_skus":{},"local_nim":False}]
                models.append({**models[0],"id":f"openrouter/mock/{kind}-paid","pricing":"paid"})
                data={"data":models,"errors":{},"pricing_policy":"any"}
            elif path == "v1/images/generations":
                media_calls.append((path,r.request.headers,r.request.post_data_json))
                data={"data":[{"media_type":"image/png","b64_json":"iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jUq0AAAAASUVORK5CYII="}]}
            elif path == "v1/videos":
                media_calls.append((path,r.request.headers,r.request.post_data_json))
                data={"id":"private-test-job","status":"queued"}
            elif path == "v1/videos/private-test-job":
                data={"id":"private-test-job","status":"completed","urls":[]}
            elif path == "v1/videos/private-test-job/content":
                return r.fulfill(content_type="video/mp4",body=b"fake-video")
            elif path == "v1/audio/speech":
                media_calls.append((path,r.request.headers,r.request.post_data_json))
                return r.fulfill(content_type="audio/wav",body=b"RIFFtest")
            elif path == "v1/audio/transcriptions":
                media_calls.append((path,r.request.headers,r.request.post_data))
                data={"text":"Mock transcript"}
            elif path == "v1/chat/completions":
                sent.append(r.request.post_data_json)
                if sent[-1]["stream"]:
                    frame=json.dumps({"choices":[{"delta":{"content":"Mock answer"}}]})
                    return r.fulfill(status=200,content_type="text/event-stream",body=f"data: {frame}\n\ndata: [DONE]\n\n",headers={"X-Gateway-Provider":"openrouter","X-Gateway-Model":"mock-model:free","X-Request-Id":"mock-request"})
                data = {"choices":[{"message":{"content":"JSON answer"}}]}
            else: return r.fulfill(status=404)
            r.fulfill(json=data)
        page.route(API,route)
        page.on("pageerror",lambda err: errors.append(str(err)))
        page.goto(BASE)
        expect(page).to_have_title("Muxvane — Open-source AI Gateway")
        expect(page.locator(".rb-brand-title")).to_have_text("Muxvane")
        expect(page.locator(".rb-brand-mark")).to_be_visible()
        assert page.locator(".rb-brand-mark").evaluate("(img) => img.complete && img.naturalWidth > 0")
        expect(page.get_by_text("Operational")).to_be_visible()
        expect(page.get_by_text("Cooldown · retry in",exact=False)).to_be_visible()
        expect(page.get_by_text("Not configured",exact=True)).to_be_visible()
        page.screenshot(path="/tmp/gateway-desktop.png",full_page=True)
        page.get_by_role("button",name="Toggle color theme").click()
        expect(page.locator("html")).to_have_attribute("data-theme","dark")
        page.screenshot(path="/tmp/gateway-dark.png",full_page=True)
        page.get_by_role("button",name="API keys",exact=True).click()
        page.get_by_role("button",name="Enter credentials").click()
        page.get_by_label("Admin token").fill("mock-admin")
        page.get_by_role("button",name="Apply").click()
        expect(page.get_by_role("checkbox",name="Isolated BYOK key")).to_be_visible()
        page.get_by_role("button",name="GENERATE KEY",exact=False).click()
        expect(page.get_by_text("gw_live_test_secret",exact=True)).to_be_visible()
        page.get_by_role("button",name="Providers",exact=True).click()
        expect(page.get_by_text("Connected providers",exact=True)).to_be_visible()
        page.locator("#provider-groq").fill("mock-groq")
        page.get_by_role("button",name="Connect",exact=True).first.click()
        expect(page.get_by_text("groq/discovered-model",exact=True)).to_be_visible()
        page.get_by_role("button",name="Refresh catalogs").click()
        expect(page.get_by_text("Provider catalogs refreshed.")).to_be_visible()
        page.once("dialog",lambda msg: msg.accept())
        page.get_by_label("Routing policy").select_option("allow_unverified")
        expect(page.get_by_label("Routing policy")).to_have_value("allow_unverified")
        page.locator("#provider-nvidia").fill("mock-nvidia")
        page.locator("#provider-nvidia").locator("..").locator("..").get_by_role("button",name="Connect",exact=True).click()
        expect(page.get_by_role("heading",name="NVIDIA NIM",exact=True)).to_be_visible()
        expect(page.locator("code").filter(has_text="nvidia/mock-coder").first).to_be_visible()
        page.get_by_label("Provider",exact=True).select_option("nvidia")
        page.get_by_label("Tool-capable only").check()
        page.get_by_label("Minimum context").select_option("32768")
        expect(page.get_by_text("1 of 4 eligible model IDs and aliases")).to_be_visible()
        page.get_by_role("button",name="Select",exact=True).click()
        expect(page.get_by_text("Model connection details",exact=True)).to_be_visible()
        expect(page.get_by_role("button",name="Copy connection details")).to_be_enabled()
        expect(page.get_by_role("button",name="Copy configuration",exact=True)).not_to_be_visible()
        page.context.grant_permissions(["clipboard-read","clipboard-write"])
        page.get_by_role("button",name="Copy connection details").click()
        expect(page.get_by_text("Connection details copied.",exact=True)).to_be_visible()
        settings=json.loads(page.evaluate("navigator.clipboard.readText()"))
        assert settings["model"]=="nvidia/mock-coder" and settings["context_length"]==131072
        assert settings["supports_tools"] is True and settings["max_output_tokens"]==8192
        assert settings["base_url"].endswith("/v1") and settings["protocol"]=="OpenAI Chat Completions"
        assert "api_key" not in settings and "gw_live_test_secret" not in str(settings)
        page.evaluate("window.scrollTo(0, 0)")
        page.screenshot(path="/tmp/gateway-model-connection.png",full_page=True)
        page.get_by_text("Optional client configuration",exact=True).click()
        page.get_by_label("Export format").select_option("continue")
        page.get_by_role("button",name="Copy configuration",exact=True).click()
        expect(page.get_by_text("Configuration copied.",exact=False)).to_be_visible()
        snippet=page.evaluate("navigator.clipboard.readText()")
        assert 'name: "Muxvane"' in snippet and 'model: "nvidia/mock-coder"' in snippet and "useResponsesApi: false" in snippet
        assert "${{ secrets.GATEWAY_API_KEY }}" in snippet and "gw_live_test_secret" not in snippet
        page.get_by_label("Export format").select_option("opencode")
        page.get_by_role("button",name="Copy configuration",exact=True).click()
        expect(page.get_by_text("Configuration copied.",exact=False)).to_be_visible()
        config=json.loads(page.evaluate("navigator.clipboard.readText()"))
        assert config["providers"]["ai-gateway"]["models"]["selected"]["modelID"]=="nvidia/mock-coder"
        assert config["providers"]["ai-gateway"]["env"]==["GATEWAY_API_KEY"]
        page.get_by_label("Export format").select_option("zed")
        page.get_by_role("button",name="Copy configuration",exact=True).click()
        expect(page.get_by_text("Configuration copied.",exact=False)).to_be_visible()
        settings=json.loads(page.evaluate("navigator.clipboard.readText()"))
        assert settings["name"]=="nvidia/mock-coder" and settings["max_tokens"]==131072
        assert settings["capabilities"]["tools"] is True and "api_key" not in settings
        page.get_by_label("Export format").select_option("generic")
        page.get_by_text("Optional client configuration",exact=True).click()
        page.get_by_label("Provider",exact=True).select_option("all")
        page.get_by_label("Tool-capable only").uncheck()
        page.get_by_label("Minimum context").select_option("0")
        page.evaluate("window.scrollTo(0, 0)")
        page.screenshot(path="/tmp/gateway-byok.png",full_page=True)
        page.screenshot(path="/tmp/muxvane-portfolio.png")
        page.once("dialog",lambda msg: msg.accept())
        page.locator("#provider-nvidia").locator("..").locator("..").get_by_role("button",name="Disconnect",exact=True).click()
        expect(page.locator("code").filter(has_text="nvidia/mock-coder").first).not_to_be_visible()
        page.once("dialog",lambda msg: msg.accept())
        page.get_by_role("button",name="Disconnect",exact=True).click()
        expect(page.get_by_text("groq/discovered-model",exact=True)).not_to_be_visible()
        playground_catalog = [
            *[{"id":alias,"is_alias":True,"targets":["openrouter/mock-model:free"],"supports_tools":True}
              for alias in ("auto","fast","smart","free","coding","coding-long")],
            {"id":"openrouter/mock-model:free","owned_by":"openrouter","targets":["openrouter/mock-model:free"],"pricing":"catalog_free","context_length":32768,"supports_tools":True},
            {"id":"openrouter/openrouter/free","owned_by":"openrouter","targets":["openrouter/openrouter/free"],"pricing":"catalog_free"},
        ]
        page.get_by_role("button",name="Playground").click()
        picker=page.get_by_label("Model alias or provider/model")
        expect(picker).to_have_value("auto")
        expect(picker.locator("option")).to_have_count(8)
        expect(page.get_by_text("8 of 8 available model IDs and aliases")).to_be_visible()
        page.get_by_label("Search models").fill("mock-model")
        expect(picker.locator("option")).to_have_count(2)
        expect(picker).to_have_value("auto")
        page.get_by_label("Search models").fill("no-such-model")
        expect(page.get_by_text("No model matches your search.",exact=False)).to_be_visible()
        page.get_by_role("button",name="Clear search",exact=True).click()
        expect(picker.locator("option")).to_have_count(8)
        picker.select_option("free")
        page.get_by_role("button",name="Reload models",exact=True).click()
        expect(picker).to_have_value("free")
        expect(picker.locator("option")).to_have_count(8)
        page.get_by_label("Temperature").fill("0")
        page.get_by_role("button",name="EXECUTE REQUEST").click()
        expect(page.get_by_text("Mock answer",exact=True)).to_be_visible()
        assert sent[-1]["temperature"] == 0 and sent[-1]["model"] == "free"
        page.evaluate("window.scrollTo(0, 0)")
        page.screenshot(path="/tmp/gateway-playground-model-picker.png",full_page=True)
        page.get_by_role("checkbox",name="SSE Streaming (stream: true)").click()
        page.get_by_role("button",name="Enter model ID manually",exact=True).click()
        page.get_by_label("Exact model ID").fill("openrouter/mock-model:free")
        page.get_by_role("button",name="EXECUTE REQUEST").click()
        expect(page.get_by_text("JSON answer",exact=True)).to_be_visible()
        assert sent[-1]["model"] == "openrouter/mock-model:free"
        page.get_by_role("button",name="Choose from model list",exact=True).click()
        expect(picker).to_have_value("free")
        saved_catalog = playground_catalog
        playground_catalog = []
        page.get_by_role("button",name="Reload models",exact=True).click()
        expect(page.get_by_text("No eligible models.",exact=False)).to_be_visible()
        expect(page.get_by_role("button",name="EXECUTE REQUEST")).to_be_disabled()
        catalog_fail = True
        page.get_by_role("button",name="Reload models",exact=True).click()
        expect(page.get_by_text("Models could not load:",exact=False)).to_be_visible()
        expect(page.get_by_role("button",name="EXECUTE REQUEST")).to_be_disabled()
        catalog_fail = False
        playground_catalog = saved_catalog
        page.get_by_role("button",name="Reload models",exact=True).click()
        expect(picker.locator("option")).to_have_count(8)
        expect(picker).to_have_value("auto")
        page.set_viewport_size({"width":390,"height":844})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.set_viewport_size({"width":1280,"height":900})
        page.get_by_role("button",name="Media Studio",exact=True).click()
        media_model=page.get_by_label("Model",exact=True)
        expect(media_model).to_have_value("openrouter/mock/image:free")
        page.get_by_label("Prompt",exact=True).fill("A mountain at sunrise")
        page.get_by_role("button",name="Generate image",exact=True).click()
        expect(page.get_by_role("img",name="Generated image")).to_be_visible()
        assert "x-media-allow-charges" not in media_calls[-1][1]
        media_model.select_option("openrouter/mock/image-paid")
        expect(page.get_by_role("button",name="Generate image",exact=True)).to_be_disabled()
        page.get_by_label("Catalog-free only").check()
        expect(media_model).to_have_value("openrouter/mock/image:free")
        page.get_by_label("Catalog-free only").uncheck()
        page.get_by_role("button",name="Video",exact=False).first.click()
        expect(media_model).to_have_value("openrouter/mock/video:free")
        media_model.select_option("openrouter/mock/video-paid")
        page.get_by_label("I understand this request",exact=False).check()
        page.get_by_role("button",name="Generate video",exact=True).click()
        expect(page.get_by_label("Private job ID (save to resume polling)")).to_have_value("private-test-job")
        assert media_calls[-1][1]["x-media-allow-charges"]=="true"
        expect(page.get_by_role("button",name="Generate video",exact=True)).to_be_disabled()
        page.get_by_role("button",name="Refresh job status").click()
        expect(page.locator("video")).to_be_visible()
        page.get_by_role("button",name="Text to speech",exact=False).click()
        expect(media_model).to_have_value("openrouter/mock/tts:free")
        page.get_by_label("Text to speak").fill("Hello")
        page.get_by_role("button",name="Generate speech",exact=True).click()
        expect(page.locator("audio")).to_be_visible()
        page.get_by_role("button",name="Speech to text",exact=False).click()
        expect(media_model).to_have_value("openrouter/mock/stt:free")
        page.get_by_label("Audio recording (up to 10 MiB)").set_input_files({"name":"sample.wav","mimeType":"audio/wav","buffer":b"sample-audio"})
        page.get_by_role("button",name="Transcribe audio",exact=True).click()
        expect(page.get_by_text("Mock transcript",exact=True)).to_be_visible()
        page.screenshot(path="/tmp/muxvane-media-studio.png",full_page=True)
        page.set_viewport_size({"width":390,"height":844})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.set_viewport_size({"width":1280,"height":900})
        page.get_by_role("button",name="Usage & logs").click()
        expect(page.get_by_text("NO RECENT REQUEST LOGS AVAILABLE.")).to_be_visible()
        page.screenshot(path="/tmp/muxvane-usage.png",full_page=True)
        page.get_by_role("button",name="API keys",exact=True).click()
        page.once("dialog",lambda msg: msg.accept())
        page.get_by_role("button",name="REVOKE",exact=True).click()
        expect(page.get_by_text("REVOKED",exact=True).first).to_be_visible()
        page.screenshot(path="/tmp/muxvane-api-keys.png",full_page=True)
        page.get_by_role("button",name="Integrations").click()
        expect(page.get_by_text("OpenAI Chat Completions",exact=False).first).to_be_visible()
        for client in ("VS Code · Cline","VS Code · Continue","Cursor","OpenCode","Zed","Other clients & SDKs"):
            expect(page.get_by_role("heading",name=client,exact=True)).to_be_visible()
        page.screenshot(path="/tmp/gateway-client-integrations.png",full_page=True)
        page.get_by_role("button",name="Python").click()
        expect(page.get_by_text("client = OpenAI",exact=False)).to_be_visible()
        page.set_viewport_size({"width":390,"height":844})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        expect(page.get_by_role("heading",name="Cursor",exact=True)).to_be_visible()
        page.get_by_role("button",name="Overview").click()
        expect(page.get_by_text("Shared server providers")).to_be_visible()
        page.screenshot(path="/tmp/gateway-mobile.png",full_page=True)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), page.evaluate("({width: innerWidth, scroll: document.documentElement.scrollWidth})")
        page.reload()
        assert page.evaluate("localStorage.getItem('gw_admin_token') === null && localStorage.getItem('gw_api_key') === null")
        page.get_by_role("button",name="API keys",exact=True).click()
        expect(page.get_by_text("Admin credentials required")).to_be_visible()
        assert not errors, errors
        browser.close()
        print("PASS: health, dark mode, credentials, isolated BYOK key, provider connection, NVIDIA NIM, model filters, generic connection export, optional client exports, all client guides, catalog, policy, disconnect, searchable model picker, free routing, catalog empty/error/retry, manual model, streaming, JSON, usage, revocation, integrations, four media modes, billing consent, video job polling, mobile, storage")
if __name__ == "__main__":
    main()
