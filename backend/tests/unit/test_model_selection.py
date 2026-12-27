import httpx

from app.core.config import AliasTarget, GatewayConfig, ProviderConfig
from app.schemas.openai import ChatCompletionRequest
from app.services.model_catalog import (
    DiscoveredModel,
    ModelCatalog,
    RequestBudget,
    aggregate_limit,
    enrich_model,
    parse_catalog,
    request_budget,
    resolve_alias,
)


def model(
    provider: str,
    model_id: str,
    context: int | None,
    output: int | None = None,
    *,
    tools: bool | None = True,
) -> DiscoveredModel:
    return DiscoveredModel(
        id=f"{provider}/{model_id}",
        provider=provider,
        model=model_id,
        name=model_id,
        context_length=context,
        max_output_tokens=output,
        supports_tools=tools,
    )


def test_context_and_output_budget_filters_aliases_not_preferred_unsafe_targets() -> None:
    cfg = GatewayConfig(aliases={"auto": [AliasTarget(provider="groq", model="small")]})
    small = model("groq", "small", 4096, 2048)
    large = model("groq", "large", 65536, 8192)
    unknown = model("nvidia", "unknown", None, None)
    no_tools = model("gemini", "no-tools", 131072, 8192, tools=False)
    enough = model("openrouter", "enough", 32768, 4096)
    short_output = model("gemini", "short-output", 131072, 1024)
    models = [small, large, unknown, no_tools, enough, short_output]
    actual = resolve_alias(
        cfg, "auto", models, "allow_unverified", tools=True, budget=RequestBudget(16000, 4096)
    )
    assert [m.id for m in actual] == ["groq/large", "openrouter/enough", "nvidia/unknown"]
    assert aggregate_limit(actual, "context_length") is None
    long = resolve_alias(
        cfg, "coding-long", models, "allow_unverified", budget=RequestBudget(16000, 4096)
    )
    assert [m.id for m in long] == ["groq/large", "openrouter/enough"]
    assert aggregate_limit(long, "context_length") == 32768
    assert aggregate_limit(long, "max_output_tokens") == 4096


def test_request_budget_counts_tools_and_history() -> None:
    body = ChatCompletionRequest.model_validate(
        {
            "model": "coding",
            "messages": [
                {"role": "user", "content": "Read repository"},
                {"role": "tool", "content": "x" * 12000, "tool_call_id": "call1"},
            ],
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": "read",
                        "parameters": {"type": "object", "description": "x" * 3000},
                    },
                }
            ],
            "max_tokens": 4096,
        }
    )
    budget = request_budget(body)
    assert budget.output == 4096
    assert budget.context > 9000


def test_public_metadata_is_exact_and_never_changes_pricing_or_provider_limits() -> None:
    raw = parse_catalog(
        "nvidia",
        {
            "data": [
                {"id": "vendor/model", "context_length": 16384, "supports_tools": False},
                {"id": "vendor/embedding-model"},
            ]
        },
    )
    assert len(raw) == 1 and raw[0].pricing == "unknown"
    public = {
        "nvidia": {
            "models": {
                "vendor/model": {
                    "tool_call": True,
                    "limit": {"context": 128000, "output": 8192},
                    "cost": {"input": 0, "output": 0},
                },
                "vendor/model2": {"tool_call": True, "limit": {"context": 128000}},
            }
        }
    }
    enriched = enrich_model(raw[0], public)
    assert enriched.context_length == 16384 and enriched.supports_tools is False
    assert enriched.max_output_tokens == 8192 and enriched.pricing == "unknown"
    assert (
        enrich_model(model("nvidia", "different", None, tools=None), public).supports_tools is None
    )
    assert resolve_alias(GatewayConfig(), "free", [enriched], "any") == []


async def test_optional_metadata_does_not_block_discovery_and_sends_no_credentials() -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.host)
        if request.url.host == "models.dev":
            assert "Authorization" not in request.headers
            return httpx.Response(503)
        assert request.headers["Authorization"] == "Bearer test-nim"
        return httpx.Response(200, json={"data": [{"id": "vendor/model"}]})

    cfg = GatewayConfig(
        providers={
            "nvidia": ProviderConfig(
                base_url="https://integrate.api.nvidia.com/v1", api_key_env="NVIDIA_API_KEY"
            )
        }
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        catalog = ModelCatalog(cfg, http)
        result = await catalog.discover("a", {"nvidia": "test-nim"})
        again = await catalog.discover("a", {"nvidia": "test-nim"})
        assert result[0].models[0].id == "nvidia/vendor/model"
        assert again[0].models[0].supports_tools is None
        assert calls.count("models.dev") == 1
