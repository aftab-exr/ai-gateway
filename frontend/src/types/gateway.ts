export interface HealthResponse {
    status: string;
    service: string;
    configured_providers: string[];
    postgres?: string;
    redis?: string;
    sqlite?: string;
    mode?: "local" | "server";
    byok_enabled?: boolean;
  }
  
  export interface ProviderHealthItem {
    provider: string;
    configured: boolean;
    breaker_state: "closed" | "open" | "half_open" | string;
    failure_count: number;
    success_count: number;
    open_until: string | null;
    consecutive_failures: number;
  }
  
  export interface ProvidersHealthResponse {
    providers: ProviderHealthItem[];
  }
  
  export interface ModelInfo {
    id: string;
    object: string;
    owned_by: string;
    targets: string[];
    name?: string | null;
    is_alias?: boolean;
    max_output_tokens?: number | null;
    metadata_source?: string | null;
    pricing?: "catalog_free" | "paid" | "unknown" | null;
    supports_tools?: boolean | null;
    supports_vision?: boolean | null;
    context_length?: number | null;
  }
  
  export interface ModelListResponse {
    object: string;
    data: ModelInfo[];
  }
  
  export interface KeySummary {
    id: string;
    name: string;
    key_prefix: string;
    rpm_limit: number;
    daily_limit: number;
    created_at: string;
    revoked_at: string | null;
    last_used_at: string | null;
    byok?: boolean;
  }
  
  export interface CreateKeyResponse extends KeySummary {
    key: string;
  }
  
  export interface UsageGroupItem {
    group_key: string;
    request_count: number;
    success_count: number;
    error_count: number;
    fallback_count: number;
    prompt_tokens: number;
    completion_tokens: number;
    total_tokens: number;
    avg_latency_ms: number;
  }
  
  export interface UsageReportResponse {
    group_by: "provider" | "model" | "day" | string;
    items: UsageGroupItem[];
  }
  
  export interface AttemptDetailItem {
    attempt_no: number;
    provider: string;
    model: string;
    outcome: string;
    latency_ms: number;
    error_message: string | null;
  }
  
  export interface RequestLogItem {
    request_id: string;
    key_id: string | null;
    created_at: string;
    requested_model: string;
    served_provider: string | null;
    served_model: string | null;
    status: string;
    http_status: number;
    error_kind: string | null;
    stream: boolean;
    prompt_tokens: number;
    completion_tokens: number;
    total_tokens: number;
    usage_estimated: boolean;
    latency_ms: number;
    time_to_first_token_ms: number | null;
    attempts: number;
    fallback_used: boolean;
    attempt_details: AttemptDetailItem[];
  }
  
  export interface PlaygroundTelemetry {
    requestId: string;
    servedProvider: string;
    servedModel: string;
    attempts: string;
    fallbackUsed: boolean;
    ttftMs: number | null;
    totalLatencyMs: number;
    streamMode: boolean;
  }

export type PricingPolicy = "verified_free" | "allow_unverified" | "any";
export type ByokProvider = "groq" | "gemini" | "openrouter" | "nvidia";
export interface ByokProviderStatus {
  provider: ByokProvider;
  connected: boolean;
  model_count: number | null;
  error: string | null;
}
export interface ByokStatus {
  pricing_policy: PricingPolicy;
  providers: ByokProviderStatus[];
}
