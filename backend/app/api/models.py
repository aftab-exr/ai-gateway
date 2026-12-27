from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.api.byok import require_byok
from app.core.auth import GatewayKeyDep
from app.core.config import GatewayConfig
from app.providers.base import Provider
from app.services.model_catalog import BYOK_ALIASES, aggregate_limit, policy_allows, resolve_alias

router = APIRouter(prefix="/v1", tags=["models"])


class ModelInfo(BaseModel):
    id: str
    object: str = "model"
    owned_by: str = "ai-gateway"
    targets: list[str]
    name: str | None = None
    is_alias: bool = False
    max_output_tokens: int | None = None
    metadata_source: str | None = None
    pricing: str | None = None
    supports_tools: bool | None = None
    supports_vision: bool | None = None
    context_length: int | None = None


class ModelListResponse(BaseModel):
    object: str = "list"
    data: list[ModelInfo]


@router.get("/models", response_model=ModelListResponse)
async def list_models(
    request: Request,
    key: GatewayKeyDep,
) -> ModelListResponse:
    gateway_config: GatewayConfig = request.app.state.gateway_config
    providers: dict[str, Provider] = request.app.state.providers

    items: list[ModelInfo] = []
    if key.byok:
        svc = require_byok(request, key)
        profile = await svc.read(key.id)
        discovered = await svc.models(key.id, profile)
        for alias in dict.fromkeys([*gateway_config.aliases, *BYOK_ALIASES]):
            targets = resolve_alias(gateway_config, alias, discovered, profile.policy)
            if targets:
                items.append(
                    ModelInfo(
                        id=alias,
                        is_alias=True,
                        targets=[m.id for m in targets],
                        context_length=aggregate_limit(targets, "context_length"),
                        max_output_tokens=aggregate_limit(targets, "max_output_tokens"),
                        supports_tools=True
                        if all(m.supports_tools is True for m in targets)
                        else None,
                        supports_vision=True
                        if all(m.supports_vision is True for m in targets)
                        else None,
                        metadata_source="alias target limits",
                    )
                )
        for model in discovered:
            if policy_allows(model, profile.policy):
                items.append(
                    ModelInfo(
                        id=model.id,
                        name=model.name,
                        owned_by=model.provider,
                        targets=[model.id],
                        max_output_tokens=model.max_output_tokens,
                        metadata_source=model.metadata_source,
                        pricing=model.pricing,
                        supports_tools=model.supports_tools,
                        supports_vision=model.supports_vision,
                        context_length=model.context_length,
                    )
                )
        return ModelListResponse(data=items)
    for alias, configured_targets in gateway_config.aliases.items():
        active_targets = [
            f"{t.provider}/{t.model}" for t in configured_targets if t.provider in providers
        ]
        items.append(ModelInfo(id=alias, is_alias=True, targets=active_targets))

    return ModelListResponse(data=items)
