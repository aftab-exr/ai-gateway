from dataclasses import dataclass

from app.core.config import GatewayConfig
from app.core.errors import GatewayError
from app.providers.base import Provider


@dataclass(frozen=True)
class RouteTarget:
    provider_name: str
    provider: Provider
    model: str
    timeout_seconds: float


class Router:
    def __init__(
        self,
        gateway_config: GatewayConfig,
        providers: dict[str, Provider],
    ) -> None:
        self.gateway_config = gateway_config
        self.providers = providers

    def resolve(self, requested_model: str) -> list[RouteTarget]:
        # 1. Alias routing -> ordered list of active configured targets
        if requested_model in self.gateway_config.aliases:
            targets: list[RouteTarget] = []
            for alias_target in self.gateway_config.aliases[requested_model]:
                provider = self.providers.get(alias_target.provider)
                if provider is None:
                    continue
                provider_cfg = self.gateway_config.providers.get(alias_target.provider)
                timeout = provider_cfg.timeout_seconds if provider_cfg else 30.0
                targets.append(
                    RouteTarget(
                        provider_name=alias_target.provider,
                        provider=provider,
                        model=alias_target.model,
                        timeout_seconds=timeout,
                    )
                )
            if not targets:
                raise GatewayError(
                    f"No configured provider available for alias '{requested_model}'",
                    status_code=503,
                    error_type="service_unavailable",
                    code="no_providers_available",
                )
            return targets

        # 2. Explicit provider/model routing (split on first '/' only for OpenRouter IDs)
        if "/" in requested_model:
            provider_name, upstream_model = requested_model.split("/", 1)
            if provider_name and upstream_model:
                if provider_name in self.providers:
                    provider_cfg = self.gateway_config.providers.get(provider_name)
                    timeout = provider_cfg.timeout_seconds if provider_cfg else 30.0
                    return [
                        RouteTarget(
                            provider_name=provider_name,
                            provider=self.providers[provider_name],
                            model=upstream_model,
                            timeout_seconds=timeout,
                        )
                    ]
                if provider_name in self.gateway_config.providers:
                    raise GatewayError(
                        f"Provider '{provider_name}' is configured but missing an API key",
                        status_code=503,
                        error_type="service_unavailable",
                        code="provider_not_configured",
                    )

        raise GatewayError(
            f"Unknown model or alias: '{requested_model}'",
            status_code=400,
            error_type="invalid_request_error",
            code="model_not_found",
        )