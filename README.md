# Muxvane — Hybrid Open-Source BYOK AI Gateway

![Muxvane — Many models. One direction.](docs/branding/muxvane-lockup.svg)

**Many models. One direction.**

One OpenAI-compatible API for Groq, Google Gemini, OpenRouter and NVIDIA NIM. Bring your own provider keys, discover models automatically, route with fallback, and observe usage in a single dashboard. Licensed under MIT.

**[Live dashboard](https://ai-gateway-ui.onrender.com/)** · [Dashboard guide & screenshots](#dashboard-guide--screenshots) · [Quick start](#quick-start--no-render-postgresql-or-redis-needed) · [API reference](#api-reference)

![Muxvane Overview showing the provider health dashboard](docs/screenshots/muxvane-overview.png)
*Local demo with illustrative provider health data. A closed circuit means a configured provider is eligible for routing; it does not prove a successful inference request.*

Muxvane is the new identity of AI Gateway. Existing repository and deployment URLs, OpenAI-compatible endpoints, API keys, model aliases, environment variables and stored data are unchanged. The backend health service identifier remains compatible. [Brand assets and usage](docs/branding/README.md).


| Runtime | Storage | Rate limiting and circuit breakers | Intended use |
| --- | --- | --- | --- |
| Community Lite (local) | Persistent SQLite | In-memory, single worker | Personal coding, local tools, self-hosting |
| Server (existing default) | PostgreSQL | Redis | Hosted, multi-user deployments |

Both runtimes support existing admin-issued shared keys and **isolated BYOK (bring your own key)** client keys. A BYOK key can never use server credentials or another client's provider keys. Existing shared keys still use the configured provider keys and aliases in `backend/config/providers.yaml`.

## Quick start — no Render, PostgreSQL or Redis needed

Clone this repository, then run:

```bash
python3 scripts/setup_local.py
docker compose -f compose.local.yml up -d --build
```

On Fedora with Podman and a Compose provider, use `podman compose -f compose.local.yml up -d --build` instead.

1. Open http://localhost:8000. The API and dashboard run on the same port.
2. Read your private `ADMIN_TOKEN` from `.env.local` and enter it under credentials.
3. In **API keys**, create an **Isolated BYOK key** and save its one-time token.
4. In **Providers**, connect your own Groq, Gemini, OpenRouter and/or NVIDIA NIM API keys.
5. Follow [After connecting your providers](#after-connecting-your-providers) to select a routing policy, test inference, and configure a coding client.

The local container binds to loopback by default; SQLite data lives in a named volume.
Back up both that volume and `.env.local` securely. Do not lose or publish the encryption key.
Local rate-limit and breaker counters reset on restart; use one worker only. Container builds are
not a requirement for local development.

### Native local development

```bash
python3 scripts/setup_local.py
cd frontend
pnpm install --frozen-lockfile
VITE_API_BASE_URL=/ pnpm build
cd ../backend
python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
set -a
source ../.env.local
set +a
GATEWAY_MODE=local ENVIRONMENT=production DATABASE_URL=sqlite+aiosqlite:///./gateway.db STATIC_UI_DIR=../frontend/dist uvicorn app.main:app --host 127.0.0.1 --port 8000
```

## Dashboard guide & screenshots

The dashboard has seven pages and a session credentials panel. All screenshots are captured from the current Muxvane application UI running locally with simulated API responses. No real credentials, private requests, or billed inference calls are included.

### 1. Overview — gateway and provider health

Use this page to check the backend connection, number of configured upstream providers, circuit states, success/failure counts, and last refresh time. Select **Refresh** to update the server-wide health data, or **Test a model** to launch the Playground.

- **Closed:** provider is eligible for routing.
- **Open:** temporarily skipped after repeated failures; cooldown is in effect.
- **Half-open:** a limited probe can test whether the upstream provider has recovered.

This page displays *shared server* provider circuits, not an isolated BYOK client's circuit or quota state. It is available without an admin token.

### 2. Providers — bring your own API keys and discover models

![Current Providers dashboard with four provider cards, model filters and universal connection details (demo data)](docs/screenshots/muxvane-providers.png)
*Current local UI with editor-independent connection details, using simulated provider responses. No actual provider keys or inference quota were used.*

For an isolated BYOK gateway key, this page is the place to manage your upstream accounts.

1. In **Credentials**, enter an isolated gateway client key. If you self-host, create one in **API keys** first; on a hosted instance, request one from its administrator.
2. Paste your upstream key into the Groq, Gemini, OpenRouter or NVIDIA NIM connection form, then select **Connect**. The gateway checks catalog access and encrypts the key for storage. Catalog access does not prove the key can perform inference. It does not return the provider secret to the UI.
3. Use **Replace** to rotate a provider key, **Disconnect** to remove it, or **Refresh catalogs** to refresh discovered model IDs.
4. Review the pricing policy: catalog-free only, catalog-free plus unverified account pricing, or all models (including paid). Search the eligible models by ID, provider or alias. Filter by provider, tool capability or minimum context; sort by context or model ID. Choose **Select** to see reported context/output limits and copy an exact model ID, API base URL or editor-independent model details. Optional client-specific exports are available separately.

The `free` alias remains strictly catalog-free. Groq, Gemini and NVIDIA account pricing is unverified by catalog data; check your provider billing preferences before opting in. Model listings do not guarantee quota or access to inference. The public demo website may need its operator to enable BYOK using `BYOK_ENCRYPTION_KEY`.

### 3. Playground — send a test request

![Playground showing the searchable model picker, explicit free alias selection and response telemetry (demo data)](docs/screenshots/muxvane-playground.png)

Enter a gateway client key in **Credentials**, then select an alias or exact `provider/model-id` from the model dropdown. The separate search field filters the eligible list; it does not change the selected model. Clear search to see every returned model, grouped by provider and routing aliases. The count includes aliases; **Reload models** reloads the eligible list without changing your pricing policy. If no models are returned, check provider connections, refresh catalogs in Providers, and check the active routing policy. Catalog errors appear in the Playground rather than silently hiding the list. An optional manual model ID field preserves direct requests; the backend still enforces BYOK pricing and access rules.

For strictly advertised-free testing, select `free` when available. The gateway does not relabel unknown-pricing models as free. Set a temperature and system instruction, and enter your user prompt. Select **Execute request** to send an OpenAI-compatible Chat Completions request.

- **SSE streaming:** renders text as chunks arrive; turn it off to receive a normal JSON response. **Abort stream** cancels the browser request during streaming.
- **Routing telemetry:** shows which provider/model actually handled the request, attempt count, whether fallback occurred, time to first token, total latency and the request ID.
- **Output:** displays the returned model response or a gateway error.

Fallback is possible before the first streamed response chunk. A mid-stream failure cannot safely switch to another model without corrupting the response. This page does not bypass upstream quota or billing.

### 4. Usage & logs — observe token usage and failover

![Usage and logs dashboard with empty demo telemetry](docs/screenshots/muxvane-usage.png)

Requires the administrator token. The page summarizes logged requests, total tokens, fallback recoveries, success/error counts and average latency. Switch **By provider**, **By model** or **By day** to change aggregation. Select **Refresh** to reload telemetry.

Use **Inspect** on a recent request to expand the per-provider attempt waterfall, including the selected model, outcome, latency and any recorded error. Correlate the request with its ID from the Playground or API response headers. Token estimates may be shown for streamed responses when authoritative provider usage is unavailable. Local mode stores logs in SQLite; server mode uses PostgreSQL.

### 5. API keys — create, limit and revoke clients

![API keys dashboard with an illustrative revoked key](docs/screenshots/muxvane-api-keys.png)

Requires the administrator token. Create a scoped gateway key by supplying a service name, requests-per-minute (RPM) limit and daily quota. Enable **Isolated BYOK key** when BYOK is configured to issue a key that can use only its own provider credentials. Shared server keys retain the original server-wide provider routing.

The full generated client key is shown only at creation. Save it privately and use it in client applications, or enter it in the **Credentials** panel. Existing keys are listed by prefix, type, status, quota, creation time and last activity. Select **Revoke** to invalidate a client key; revoking an isolated key also removes its stored provider credentials. Do not expose the admin token or share a BYOK key with untrusted applications, as it can also manage its own provider connections.

### 6. Integrations — connect coding tools and applications

![Integrations page showing generic connection details, quick start and editor guides](docs/screenshots/muxvane-integrations.png)

Copy the displayed **Base URL**, then select **cURL** or **Python** for a ready-to-adapt request example. For local instances, the URL is `http://localhost:8000/v1`; for the hosted deployment, it is `https://ai-gateway-api-vezd.onrender.com/v1`.

Configure an OpenAI-compatible Chat Completions client with your gateway client key and a model returned by `GET /v1/models` (for BYOK, `coding`/ `coding-long` are available only when catalog metadata reports tool support). This works with compatible custom coding tools, scripts, applications and agents. The page includes setup guides for VS Code extensions, Cursor, OpenCode, Zed and other clients. Tools that require native OpenAI Responses, Anthropic Messages, or embeddings endpoints are not supported. External clients may have additional restrictions.

### 7. Media Studio — image, video and audio

Open **Media Studio** after entering your isolated BYOK client key. Existing provider connections
are reused, with separate media-specific discovery rather than putting non-chat models into
the coding or Playground menus. Search models, filter explicit catalog-free variants, submit
a prompt or upload a recording, and preview/download the result.

| Mode | Providers implemented | Free access |
| --- | --- | --- |
| Image | OpenRouter, Gemini native Interactions, NVIDIA hosted FLUX.2 Klein trial, private NIM | Explicit OpenRouter free variants if present; NVIDIA trial entitlement is account-dependent |
| Video | OpenRouter asynchronous video jobs, Gemini Omni, private NVIDIA Wan-compatible NIM | No guaranteed hosted free video API. A free catalog option must have an explicit free ID and zero pricing SKUs |
| Text to speech | OpenRouter, Groq Orpheus, Gemini TTS | Explicit OpenRouter free variants if present; Groq/Gemini depend on account |
| Speech to text | OpenRouter, Groq Whisper | Groq free quota may apply; check the provider dashboard |

Media discovery does not perform billable test generations. Catalog access does not prove inference
entitlement. The existing BYOK pricing policy still applies; **each** paid or unverified media
request also requires explicit consent. No charged fallback or automatic generation retries.
Media submissions log successful request metadata without prompts, uploads, output content or
estimated spend. Speech upload is limited to 10 MiB, reference images to 5 MiB, upstream results
to 40 MiB, and concurrent submissions to two per worker. The browser holds media in session
memory. OpenRouter private video job IDs are bound to the gateway key and the original provider
credential, expire after 48 hours, and can be pasted to resume status checks. Signed download links
have provider-defined expiry. Long synchronous requests may time out on hosted platforms.

**API examples** (use the exact model ID from your catalog and your BYOK gateway key):

```bash
BASE=http://localhost:8000
read -rs -p 'Gateway client key: ' GATEWAY_API_KEY; echo
curl -sS "$BASE/v1/media/models?kind=image" -H "Authorization: Bearer $GATEWAY_API_KEY"
# Repeat kind=video, kind=tts, kind=stt.
# For an explicitly catalog-free image ID:
curl -sS "$BASE/v1/images/generations" \
  -H "Authorization: Bearer $GATEWAY_API_KEY" -H 'Content-Type: application/json' \
  -d '{"model":"openrouter/REPLACE_WITH_DISCOVERED_MODEL_ID","prompt":"A mountain at sunrise"}'
# For transcription after allowing unverified account pricing in Providers:
curl -sS "$BASE/v1/audio/transcriptions" \
  -H "Authorization: Bearer $GATEWAY_API_KEY" -H 'X-Media-Allow-Charges: true' \
  -F 'model=groq/whisper-large-v3-turbo' -F 'file=@recording.wav'
```

Endpoints: `GET /v1/media/models?kind=image|video|tts|stt`, `POST /v1/images/generations`,
`POST /v1/videos`, `GET /v1/videos/{job_id}`, `GET /v1/videos/{job_id}/content`,
`POST /v1/audio/speech`, `POST /v1/audio/transcriptions`. Image responses contain base64
raster data; speech returns audio bytes; transcripts return JSON text; videos return inline
MP4 or an asynchronous job. Paid and account-unverified requests must include
`X-Media-Allow-Charges: true` and have an appropriate BYOK policy.

**Free video alternatives:** public [Wan demos on Hugging Face Spaces](https://huggingface.co/spaces?q=wan)
can offer limited GPU time, but are not a guaranteed free API. For a GPU you administer, NVIDIA
[Visual GenAI NIM](https://docs.nvidia.com/nim/visual-genai/latest/getting-started.html)
can serve a private endpoint. Set `NVIDIA_VIDEO_NIM_URL=http://your-private-nim:8000/v1`
(and optionally `NVIDIA_IMAGE_NIM_URL`) in Community Lite, restart, and discover models.
Only local operators can configure these URLs; no cloud key is sent to the private service.
A suitable GPU and hosting resources are required; open model weights do not mean free inference.
An NVIDIA cloud API key alone does not establish hosted video access.

### Credentials and appearance

Use **Credentials** in the header to enter the administrator token (for API keys and usage) and/or gateway client key (for BYOK and the Playground). Select **Apply** to activate the credentials, or **Clear** to remove them. They stay in browser memory for the session and are cleared when the page reloads.

The **Dark / Light** button switches the dashboard theme and remembers that theme preference. The same controls work across all seven pages.

![Dark-mode Overview (demo data)](docs/screenshots/muxvane-dark.png)

## Automatic discovery and safe model selection

BYOK keys discover current provider models from their model catalog endpoints, cache results
per key and provider for five minutes (configurable), and refresh on demand after the TTL or
through **Refresh catalogs**. Connecting a provider checks catalog access without a chat request; NVIDIA catalog access does not prove inference entitlement.
No recurring keep-alive or catalog polling is needed. The catalog does not guarantee every model
will accept inference, tool calls or a particular account quota.

- **Catalog-free only** (default): routes only explicitly free OpenRouter variants with zero
  advertised pricing. Unknown pricing and paid models are excluded.
- **Catalog-free + unverified pricing**: also permits models whose account pricing cannot be
  established from the catalog, including Groq, Gemini and NVIDIA. Verify your provider billing settings first.
- **All models**: explicit opt-in to paid model routing as well.

The `free` alias always applies strict catalog-free filtering, even under a permissive policy.
`auto`, `fast` and `smart` use eligible discovered models, with preference for configured
candidates; `coding` requires reported tool-call support and prefers larger context. `coding-long` additionally requires a reported context of at least 32,768 tokens. These aliases are routing preferences,
not quality benchmarks. Explicit model IDs use `provider/model-id`. Discover the exact IDs via
`GET /v1/models`. Free tiers have their own rate limits, account restrictions and terms; the
gateway does not create or multiply quota, guarantee zero charges or bypass provider restrictions.

### After connecting your providers

1. In **Providers**, confirm each desired connection is marked **Connected**, then click **Refresh catalogs**. A connection only confirms that the key can access its model catalog.
2. Check the provider's actual account quota and billing terms. Keep **Catalog-free models only** for strict advertised-free routing. To include Groq, Gemini and NVIDIA models whose catalog pricing is unknown, explicitly choose **Catalog-free + unverified account pricing** only after checking their account terms. Connecting all providers does not combine their quotas into an unlimited plan.
3. Open **Playground** and test a short text prompt with `auto`. Test one eligible exact model ID from each connected provider to verify actual inference. Inspect the returned provider, model, latency and fallback information. For coding, compare `coding` and `coding-long` when those aliases are listed.
4. Back on **Providers**, enable **Tool-capable only**, select a minimum context of 64K (or 32K if no results), and choose an exact model. Check its reported context/output limits. Select **Copy connection details** or copy the model ID and API base URL. Use the optional client configuration exports if appropriate for your installed editor. The client uses the gateway key, not the upstream keys.
5. In your preferred coding client, start a new thread using that model and try a read-only task: “Inspect README.md and the project structure. Summarize the architecture; do not modify files.” Confirm actual tool calls and results before allowing edits. If the client reaches its context limit, use its compaction function (if available) or start another thread with a summary. Use smaller scoped tasks instead of reading an entire large repository at once.

| Use case | Suggested model choice |
| --- | --- |
| Quick explanations or simple snippets | `fast` or an eligible exact model |
| General chat and automatic fallback | `auto` |
| Coding agent with tool calls | `coding` or a tested exact tool-capable model |
| Larger codebase or longer agent session | `coding-long` or a tested exact long-context model |
| Strict advertised-free routing | `free` |

An exact model ID pins the provider/model. Aliases may use different eligible providers across requests, so prefer an exact model for a multi-step agent. Model selection depends on the discovered catalog and routing policy; no alias guarantees quality, free usage or unlimited fallback. Review **Usage & logs** with the admin token to track requests and failures.

### NVIDIA NIM and context-aware coding

For NVIDIA's hosted API, use your own [NVIDIA Build key](https://build.nvidia.com/) in the
**NVIDIA NIM** card. No local NVIDIA GPU is needed. The gateway uses
`https://integrate.api.nvidia.com/v1` with the user's key, and discovers model IDs through
`/v1/models`. The IDs are prefixed with `nvidia/` in the gateway, e.g.
`nvidia/<vendor>/<model-name>`. This is the hosted NVIDIA API, not a self-hosted NIM container.
A successful catalog lookup does not guarantee inference entitlement or account quota.
NVIDIA cost is classified as **unknown**; opt in to unverified pricing only if you have
checked your own NVIDIA account limits. The strict `free` alias never uses unknown pricing.
For shared server mode, optionally set `NVIDIA_API_KEY`; legacy aliases are unchanged, and
explicit `nvidia/<vendor>/<model-name>` routing is available.

**Model selection for coding:** 

- `coding` ranks tool-capable candidates by reported context and output limits.
- `coding-long` only includes tool-capable candidates with a reported context of at least 32,768 tokens.
- Both use one candidate per provider. The default BYOK attempt budget is four providers
  (`resilience.byok_max_attempts`), bounded by the existing total time budget; legacy server
  requests retain their original attempt limit. An explicit model ID remains pinned to its provider.
- Alias routing estimates the prompt budget using the serialized message history, including
  tool schemas/results and requested output. Known non-fitting context/output limits are
  excluded; unknown context is deprioritized rather than treated as unlimited. This is a
  heuristic, not exact tokenization. Upstreams may still reject a request, and the gateway
  will never truncate user messages or silently increase their context.
- Provider catalogs remain authoritative for **availability**. Missing capabilities and
  context/output metadata can optionally be enriched from the public, community-maintained
  [Models.dev](https://models.dev/) catalog, using **exact provider/model IDs only**. The
  credential-free download is bounded and cached for one hour; outages do not block discovery.
  The UI identifies enriched metadata. It is advisory, not a live inference or tool-call
  test, and is never used to determine billing or add undiscovered models.
  Disable this extra public metadata request with `MODEL_METADATA_ENABLED=false`.

### Connect any compatible coding editor

The gateway is editor-independent. To connect a compatible client, choose **Select** for an
eligible model in Providers and copy its API base URL, exact model ID and reported limits.
The default **Copy connection details** export is informational JSON, not a universal import
format. Enter the isolated gateway client key separately. Never copy upstream keys or the admin
token into a coding editor.

| Client | Setup |
| --- | --- |
| VS Code + Cline | Select the [OpenAI Compatible provider](https://docs.cline.bot/provider-config/openai-compatible) and enter the URL, gateway key and exact model ID. Configure confirmed model limits. |
| VS Code + Continue | Add an [OpenAI-compatible model](https://docs.continue.dev/customize/model-providers/top-level/openai) in config.yaml, using apiBase and useResponsesApi: false. The optional YAML export references a private GATEWAY_API_KEY [Continue secret](https://docs.continue.dev/faqs). |
| Cursor | A custom OpenAI endpoint may be configurable under model settings if supported by your account/version. See [Cursor's custom endpoint discussion](https://forum.cursor.com/t/can-the-api-key-and-base-url-corresponding-to-a-custom-model-be-set-separately-when-adding-a-cursor/137108). Its override can affect other models. Agent and remote/local endpoint support are not guaranteed; do not expose an unauthenticated gateway. |
| OpenCode | Use its [custom provider configuration](https://opencode.ai/docs/providers/) with OpenAI-compatible Chat Completions; optional JSON export targets the current providers/package/settings schema. Verify the version you installed and provide GATEWAY_API_KEY privately. |
| Zed | Add an [OpenAI-compatible provider](https://zed.dev/docs/ai/use-api-access) in Agent Settings. Optionally export the model JSON into available_models. |
| Other agents, scripts, applications | Enter custom base URL, key and model in any client supporting OpenAI Chat Completions. See the cURL/Python examples. |

All optional exports omit actual credentials. Client-specific examples use the detected gateway
URL and exact model ID; they do not configure or test the external client for you. Use reported
context and output limits conservatively; unknown limits must be checked manually. A remote client
must be able to reach the endpoint (a cloud service cannot reach your laptop's localhost).
For consistent long agent sessions, pin an exact model with known tool support and test real tool
calls. The gateway does not increase a client's configured token limit or remove upstream limits.

To update an existing local installation without losing keys or usage logs:

```bash
git pull --ff-only origin main
podman-compose -f compose.local.yml up -d --build --force-recreate
curl http://localhost:8000/health
```

Do not delete the named volume or regenerate `.env.local`; the existing SQLite data and
encryption key are reused. After the dashboard reloads, enter the same isolated gateway
client key in **Credentials**, then connect NVIDIA and refresh catalogs. If the NVIDIA card is
missing after an update, check that you are on the latest `main`, verify `podman ps` and
`ss -ltnp 'sport = :8000'`, and hard-refresh the browser. A listening port is normal when the
correct gateway is running; a second service or stale container can serve an old build. Do not
terminate unrelated processes or remove the data volume to fix a port conflict.

### API use for coding

Set your own generated gateway key in `GATEWAY_API_KEY` (not the upstream key):

```bash
curl http://localhost:8000/v1/models -H "Authorization: Bearer $GATEWAY_API_KEY"
curl http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer $GATEWAY_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"model":"auto","messages":[{"role":"user","content":"Write a Python function that validates an email address."}]}'
```

In a coding client that supports custom OpenAI-compatible Chat Completions endpoints, use
base URL `http://localhost:8000/v1`, your gateway key, and a model returned by the catalog.
Agentic coding requires compatible tool-calling models. Native OpenAI Responses and Anthropic Messages
endpoints are not implemented by this gateway.

### Hosted server mode

Continue using the existing PostgreSQL/Redis deployment instructions below. Set `BYOK_ENCRYPTION_KEY`
to a private, persistent Fernet key (the setup script generates one). Existing shared provider
environment variables remain optional when BYOK is enabled. Existing databases gain new tables;
existing keys retain their shared behavior. Do not roll back the BYOK schema while isolated
keys exist. A gateway administrator provisions isolated keys; there is no anonymous signup.
A client key can manage its own provider credentials, so share it only with trusted clients.
TLS, strong admin credentials, database backups, monitoring and abuse controls remain the
operator's responsibility. The server can decrypt credentials for routing; it is not a zero-knowledge vault.

## BYOK management API

All endpoints below use the isolated gateway key in the Bearer header.

| Method | Path | Body |
| --- | --- | --- |
| GET | `/v1/byok/providers` | — |
| PUT | `/v1/byok/providers/{groq,gemini,openrouter,nvidia}` | `{"api_key":"..."}` |
| DELETE | `/v1/byok/providers/{groq,gemini,openrouter,nvidia}` | — |
| POST | `/v1/byok/refresh` | — |
| PUT | `/v1/byok/policy` | `{"pricing_policy":"verified_free"}` |

Admin key creation accepts `"byok": true`. Omitting it preserves the legacy shared-key flow.
The gateway returns no raw provider secrets from the management API; encrypted credentials are
deleted when an isolated key is revoked. Do not use a public instance you do not trust with your keys.

The original server architecture, usage telemetry, SSE failover and API documentation follow (some older diagrams and screenshots show the original three-provider configuration).

---

## Table of Contents

1. [What Problem Does It Solve?](#what-problem-does-it-solve)
2. [Why Do We Need This Service?](#why-do-we-need-this-service)
3. [How Is It Useful in Practice?](#how-is-it-useful-in-practice)
4. [How Does It Work? (Architecture & Request Lifecycle)](#how-does-it-work-architecture--request-lifecycle)
5. [Key Features](#key-features)
6. [Configuration (`providers.yaml`)](#configuration-providersyaml)
7. [API Reference](#api-reference)
8. [Local Development & Verification](#local-development--verification)
9. [Benchmark Results](#benchmark-results)
10. [Production Deployment (Render Blueprint)](#production-deployment-render-blueprint)

---

## What Problem Does It Solve?

Relying directly on a single LLM provider in production exposes your application to four recurring failure modes:

1. **Provider Outages & Rate-Limit Spikes (`429` / `502` / `503`):** Free and paid tiers alike throttle burst traffic or suffer regional downtime. When your primary model returns `429 Too Many Requests` or `503 Service Unavailable`, users see broken features unless your app implements retry and failover logic.
2. **Vendor & SDK Lock-In:** Switching from Groq to Gemini or OpenRouter normally means rewriting client code, re-mapping request/response payloads, handling differing error schemas, and redeploying every microservice.
3. **Uncontrolled Spend & Noisy-Neighbor Abuse:** Sharing raw upstream API keys across multiple apps, environments, or team members makes it impossible to enforce per-application rate limits (`RPM`), cap daily request quotas, or revoke a compromised key without rotating secrets everywhere.
4. **Zero Visibility into Latency, Failures & Token Usage:** Upstream dashboards rarely tell you *which internal app* burned your daily quota, how often your primary provider silently degraded, or what your true Time-To-First-Token (`TTFT`) looks like across models.

---

## Why Do We Need This Service?

| Without Muxvane | With Muxvane |
| :--- | :--- |
| Every app hardcodes provider URLs, API keys, and retry loops. | Apps point the standard **OpenAI SDK** (`base_url`) to one internal gateway URL using a scoped `gw_live_...` key. |
| A `429` or `503` from Groq crashes the user request immediately. | The gateway catches transient errors (`429`, `5xx`, timeouts) and fails over to Gemini or OpenRouter in milliseconds. |
| Repeated requests keep hammering a dead upstream provider, adding 20–30s of timeout latency per call. | A **Redis-backed Circuit Breaker** trips open after consecutive failures and routes straight to healthy fallbacks with `0ms` wasted latency. |
| One runaway script or frontend bug drains your entire upstream quota. | Atomic **Lua-scripted Redis Rate Limiting** enforces per-key `RPM` and UTC daily quotas before upstream calls are ever made. |
| Token usage and fallback telemetry slow down responses if written synchronously to Postgres. | An asynchronous **`BackgroundUsageLogger`** decouples database writes from the hot request path via an in-memory queue. |

---

## How Is It Useful in Practice?

* **Drop-In OpenAI Compatibility:** Works out of the box with the official `openai` Python/Node SDKs, LangChain, LlamaIndex, Vercel AI SDK, and `curl`. Change only `base_url` and `api_key`.
* **Semantic Model Aliases (`auto`, `fast`, `smart`):** Decouple product intent from specific vendor model IDs. Upgrade or swap underlying models in `backend/config/providers.yaml` without touching application code.
* **Explicit Provider Escape Hatch:** Need a specific model directly? Pass `<provider>/<model>` (e.g., `openrouter/meta-llama/llama-3.3-70b-instruct:free`) to bypass aliases and route deterministically.
* **Zero-Downtime Key Lifecycle Management:** Mint, inspect, and revoke scoped client keys (`gw_live_...`) via `/admin/keys`. Raw keys are hashed with SHA-256 before storage and are never persisted in plaintext.
* **Safe Streaming (`stream: true`) Failover:** If the primary provider fails *before* emitting the first SSE chunk, the gateway seamlessly fails over to the next provider. Once tokens start streaming to the client, mid-stream errors terminate cleanly without corrupting the response stream.

---

## How Does It Work? (Architecture & Request Lifecycle)

```text
┌──────────────────────┐
│  Client Application  │  (OpenAI SDK / Frontend / Microservice)
│  Bearer gw_live_...  │
└──────────┬───────────┘
           │  POST /v1/chat/completions
           ▼
┌──────────────────────────────────────────────────────────────────────┐
│                        Muxvane (FastAPI)                             │
│                                                                      │
│  1. Auth & Rate Limit ──► SHA-256 Key Lookup (PostgreSQL)            │
│                       ──► Atomic RPM + Daily Quota Check (Redis Lua) │
│                                                                      │
│  2. Model Router      ──► Resolves alias ("auto", "fast", "smart")   │
│                           or explicit "provider/model" target        │
│                                                                      │
│  3. Circuit Breaker   ──► Checks Redis state: CLOSED / OPEN /        │
│     & Fallback Engine     HALF_OPEN; enforces total timeout budget   │
│                                                                      │
│  4. Async Telemetry   ──► Enqueues RequestLog + ProviderAttempts     │
│                           to BackgroundUsageLogger (non-blocking)    │
└───────┬─────────────────────────┬─────────────────────────┬──────────┘
        │ Attempt 1               │ Fallback 2              │ Fallback 3
        ▼                         ▼                         ▼
┌───────────────┐         ┌───────────────┐         ┌───────────────┐
│     Groq      │         │ Google Gemini │         │  OpenRouter   │
│ (Primary)     │         │ (Secondary)   │         │ (Tertiary)    │
└───────────────┘         └───────────────┘         └───────────────┘
```

### Step-by-Step Request Flow

1. **Authentication & Key Verification (`app/core/auth.py`):**
   * Extracts the `Authorization: Bearer gw_live_...` header, hashes it using SHA-256, and verifies the key exists and has not been revoked (`revoked_at IS NULL`).
2. **Atomic Rate Limiting (`app/core/ratelimit.py`):**
   * Executes an atomic Redis `EVAL` Lua script checking both the 60-second Requests-Per-Minute (`RPM`) bucket and the UTC daily quota bucket.
   * Ensures a rejected `RPM` request never increments the daily counter, returning `429 Too Many Requests` with an accurate `Retry-After` header.
3. **Target Resolution (`app/services/router.py`):**
   * **Alias Mode:** Looks up aliases like `auto`, `fast`, or `smart` in `providers.yaml` and builds an ordered fallback chain of configured providers.
   * **Explicit Mode:** Splits `<provider>/<model>` on the first `/` (preserving slashes inside model IDs like `openrouter/meta-llama/llama-3.3-70b-instruct:free`).
   * Providers whose API keys are not configured in the environment are automatically skipped at boot.
4. **Circuit Breaker & Fallback Execution (`app/services/circuit_breaker.py`, `app/services/fallback.py`):**
   * Tracks per-provider health atomically in Redis (`CLOSED` $\rightarrow$ `OPEN` after `failure_threshold` errors or a `429 Retry-After` $\rightarrow$ `HALF_OPEN` single-probe recovery after `open_seconds`).
   * **Retryable failures** (`429`, `500`, `502`, `503`, `504`, network/read timeouts) trigger automatic failover to the next target within `total_timeout_seconds`.
   * **Non-retryable client errors** (`400 Bad Request`, content filter rejections) fail fast without wasting fallback quota or tripping circuit breakers.
5. **Response Headers & Asynchronous Telemetry (`app/services/usage.py`):**
   * Every response includes diagnostic headers:
     * `X-Request-Id`: Unique trace UUID
     * `X-Gateway-Provider`: Upstream provider that fulfilled the request
     * `X-Gateway-Model`: Actual upstream model served
     * `X-Gateway-Attempts`: Number of upstream attempts made
     * `X-Gateway-Fallback`: `true` if a backup target served the request
   * Request metrics (prompt/completion/total tokens, latency, TTFT, and per-attempt outcomes) are pushed to `BackgroundUsageLogger` and persisted to PostgreSQL (`request_logs` and `provider_attempts`) off the critical path.

---

## Key Features

* **OpenAI-Compatible Endpoints:** `POST /v1/chat/completions` (streaming & non-streaming) and `GET /v1/models`.
* **Provider-Agnostic Adapter Layer:** Add any new OpenAI-compatible provider purely via `config/providers.yaml` without modifying Python code.
* **Admin Control Plane (`/admin/*`):** Protected by `X-Admin-Token` using constant-time comparison (`hmac.compare_digest`) for key creation, listing, revocation, and usage aggregation (`group_by=provider|model|day`).
* **Deep Health Checks (`/health` & `/health/providers`):** Verifies live PostgreSQL and Redis connectivity plus real-time circuit breaker states (`closed`, `open`, `half_open`), failure counts, and cooldown timestamps.
* **Production Hardening:**
  * Automatic `postgres://` / `postgresql://` $\rightarrow$ `postgresql+asyncpg://` normalization.
  * SQLAlchemy connection pooling with `pool_pre_ping=True` and `pool_recycle=300` for cloud database stability.
  * Fail-fast startup validation rejecting default `ADMIN_TOKEN` values or missing provider keys in `ENVIRONMENT=production`.
  * Graceful `SIGTERM` lifespan drain flushing buffered usage logs before closing HTTP, Redis, and Postgres pools.

---

## Configuration (`providers.yaml`)

Routing chains, timeouts, and circuit-breaker thresholds live in `backend/config/providers.yaml`:

```yaml
providers:
  groq:
    type: openai_compat
    base_url: https://api.groq.com/openai/v1
    api_key_env: GROQ_API_KEY
    timeout_seconds: 20
  gemini:
    type: openai_compat
    base_url: https://generativelanguage.googleapis.com/v1beta/openai
    api_key_env: GEMINI_API_KEY
    timeout_seconds: 30
  openrouter:
    type: openai_compat
    base_url: https://openrouter.ai/api/v1
    api_key_env: OPENROUTER_API_KEY
    timeout_seconds: 40

aliases:
  auto:
    - { provider: groq, model: openai/gpt-oss-120b }
    - { provider: openrouter, model: openrouter/free }
    - { provider: gemini, model: gemini-2.5-flash }
  fast:
    - { provider: groq, model: openai/gpt-oss-20b }
    - { provider: openrouter, model: openrouter/free }
    - { provider: gemini, model: gemini-2.5-flash-lite }
  smart:
    - { provider: groq, model: openai/gpt-oss-120b }
    - { provider: groq, model: qwen/qwen3.8-27b }
    - { provider: openrouter, model: openrouter/free }
    - { provider: gemini, model: gemini-2.5-pro }

resilience:
  max_attempts: 3
  total_timeout_seconds: 60
  retry_same_target_on_429: false
  breaker:
    failure_threshold: 3
    open_seconds: 30
    half_open_max_calls: 1
```

---

## API Reference

### Client Endpoints (`Authorization: Bearer gw_live_...`)

* **`POST /v1/chat/completions`** — Standard OpenAI Chat Completions (supports `model: "auto" | "fast" | "smart" | "<provider>/<model>"` and `stream: true | false`).
* **`GET /v1/models`** — Lists all configured aliases and active provider/model targets.

#### Using with the Official OpenAI Python SDK

```python
from openai import OpenAI

client = OpenAI(
    base_url="https://your-gateway.onrender.com/v1",
    api_key="gw_live_...",
)

response = client.chat.completions.create(
    model="auto",
    messages=[{"role": "user", "content": "Explain circuit breakers in 2 sentences."}],
)
print(response.choices[0].message.content)
```

### Health & Observability Endpoints

* **`GET /health`** — Service liveness and backing dependency check (`postgres`, `redis`, `configured_providers`). Returns `503` if degraded.
* **`GET /health/providers`** — Live circuit breaker state, consecutive failures, and cooldown window per provider.

### Admin Endpoints (`X-Admin-Token: <ADMIN_TOKEN>`)

* **`POST /admin/keys`** — Mint a new scoped gateway API key (`name`, `rpm_limit`, `daily_limit`).
* **`GET /admin/keys`** — List all gateway keys and metadata (hashes are never exposed).
* **`DELETE /admin/keys/{key_id}`** — Immediately revoke a gateway key.
* **`GET /admin/usage`** — Aggregated token, request, error, fallback, and latency metrics (`?group_by=provider|model|day`).
* **`GET /admin/requests`** — Recent request logs with nested per-provider attempt traces.

---

## Local Development & Verification

### 1. Start the Stack

```bash
cp .env.example .env   # Add at least one provider API key
docker compose up -d --build
```

### 2. Run Linter, Type Checker, and Test Suite

```bash
make lint && make test
```

* **`ruff check .`** — Enforces formatting and lint rules.
* **`mypy app`** — Strict static type verification across all 32 backend modules.
* **`pytest -v`** — Runs the unit and integration tests (auth lifecycle, Redis Lua rate limiting, 429/5xx/timeout fallback, circuit breaker transitions, SSE pre-first-chunk fallback, client disconnect cleanup, and usage aggregation).

### 3. Run the Concurrency & Fault-Injection Benchmark

```bash
docker compose exec backend python -m scripts.benchmark
```

---

## Benchmark Results

Measured at `concurrency=25` across 300 requests per scenario:

| Scenario | Success Rate | Fallbacks Triggered | Throughput | p50 Overhead | p99 Overhead |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Healthy Primary** | `300 / 300` (`100%`) | `0` | `269.1 req/s` | `60.64 ms` | `126.38 ms` |
| **60% Primary `503` Fault Injection + Breaker Failover** | `300 / 300` (`100%`) | `300` | `263.1 req/s` | `57.62 ms` | `183.63 ms` |

---

## Production Deployment (Render Blueprint)

This repository includes a root `render.yaml` Blueprint and a multi-stage `backend/Dockerfile` (`prod` stage running as unprivileged `appuser` with dynamic `$PORT` binding and `--proxy-headers`):

1. Push this repository to GitHub (`main` branch).
2. In the **Render Dashboard**, select **New + → Blueprint** and connect your repository.
3. Render automatically provisions:
   * **`ai-gateway-db`** (Managed PostgreSQL)
   * **`ai-gateway-redis`** (Managed Redis with `maxmemoryPolicy: noeviction` so rate-limit and circuit-breaker keys are never evicted)
   * **`ai-gateway-api`** (Docker Web Service with `/health` check and auto-generated `ADMIN_TOKEN`)
4. Enter your upstream API keys (`GROQ_API_KEY`, `GEMINI_API_KEY`, `OPENROUTER_API_KEY`) when prompted and click **Apply**.
5. Once `/health` returns `200 OK`, mint your first production client key:

```bash
curl -X POST https://<your-service>.onrender.com/admin/keys \
  -H "X-Admin-Token: <RENDER_GENERATED_ADMIN_TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{"name": "prod-app", "rpm_limit": 60, "daily_limit": 2000}'
```
### Coding and application integrations

For the Render blueprint currently in this repository, the API base URL is
`https://ai-gateway-api-vezd.onrender.com/v1`. If Render assigns a different
service URL, use that actual URL and update the frontend's `/api/*` rewrite.
Check `/health` returns HTTP 200 before minting a key. The UI's Integrations
page shows the configured browser-facing base URL and cURL/Python examples.

Create an individual gateway key for each app or coding client. Keep the admin
token and upstream API keys server-side; enter the admin token only in the
control plane or a trusted admin script. Set `GATEWAY_API_KEY` privately in the
client's environment. The frontend no longer stores credentials across reloads.

Use an OpenAI-compatible **Chat Completions** client, its custom base URL option,
and an alias or explicit `provider/model`. Tool definitions, tool results,
tool-call responses and streaming tool deltas are supported by the adapter
when the chosen upstream model supports them. Prefer an explicit tool-capable
model for multi-step coding agents; switching models during an agent loop can
produce incompatible behavior. The gateway does not execute shell commands
or edit files itself. It does not implement `/v1/responses`, native Anthropic
Messages, embeddings, or every provider-specific parameter. Client/provider
compatibility needs verification before using an autonomous coding agent.

The gateway does not supply free model access: upstream keys, quotas, billing
and model availability still apply. RPM/daily request caps are not token or
currency budget caps.

### Browser smoke test (mocked API)

```bash
cd frontend
pnpm install --frozen-lockfile
VITE_API_BASE_URL=/api pnpm build
pnpm preview --host 127.0.0.1 --port 4173
# In a second terminal, from frontend:
python -m pip install playwright
python -m playwright install chromium
python tests/smoke.py
```

The smoke test covers credentials, key lifecycle, all four BYOK provider cards,
NVIDIA connection/disconnection, model filters, universal connection details, optional client exports, searchable Playground model selection, explicit free routing, catalog loading/error/retry and manual model IDs, streaming and JSON
completions, telemetry, integrations, theme and mobile layout against mocked
responses; it does not consume upstream quota. A separate production-style local test
also verified that the actual FastAPI BYOK provider endpoint and compiled dashboard expose
all four cards using a temporary SQLite database, with no upstream credentials.

### Deployment troubleshooting

If the static UI loads but the API health URL returns HTTP 502 with
`x-render-routing: no-deploy`, open the API service's Events and Logs in
Render. Verify that a deploy is active, PostgreSQL and Redis are available,
and startup has the production environment variables. Free PostgreSQL and
web-service lifecycle limits can affect availability. Do not recreate or
delete a database without checking backups. Once the API health check is 200,
verify the UI rewrite points to the live API hostname and test with a scoped
gateway key.
