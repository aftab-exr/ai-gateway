from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.core.auth import GatewayKeyDep
from app.core.config import GatewayConfig
from app.providers.base import Provider

router = APIRouter(prefix="/v1", tags=["models"])


class ModelInfo(BaseModel):
    id: str
    object: str = "model"
    owned_by: str = "ai-gateway"
    targets: list[str]


class ModelListResponse(BaseModel):
    object: str = "list"
    data: list[ModelInfo]


@router.get("/models", response_model=ModelListResponse)
async def list_models(
    request: Request,
    _key: GatewayKeyDep,
) -> ModelListResponse:
    gateway_config: GatewayConfig = request.app.state.gateway_config
    providers: dict[str, Provider] = request.app.state.providers

    items: list[ModelInfo] = []
    for alias, targets in gateway_config.aliases.items():
        active_targets = [
            f"{t.provider}/{t.model}" for t in targets if t.provider in providers
        ]
        items.append(ModelInfo(id=alias, targets=active_targets))

    return ModelListResponse(data=items)