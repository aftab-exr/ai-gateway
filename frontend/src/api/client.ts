import type {
    CreateKeyResponse,
    ByokProvider,
    ByokProviderStatus,
    ByokStatus,
    PricingPolicy,
    HealthResponse,
    KeySummary,
    ModelListResponse,
    PlaygroundTelemetry,
    ProvidersHealthResponse,
    RequestLogItem,
    UsageReportResponse,
  } from "../types/gateway";
  
  export const API_BASE = ((import.meta.env.VITE_API_BASE_URL as string | undefined) || "http://localhost:8000").replace(/\/$/, "");
  
  async function parseError(res: Response): Promise<string> {
    try {
      const data = await res.json();
      if (data?.error?.message) {
        return `[${res.status}] ${data.error.code || "error"}: ${data.error.message}`;
      }
      if (data?.detail) {
        return `[${res.status}] ${JSON.stringify(data.detail)}`;
      }
    } catch {
      // ignore non-json body
    }
    return `HTTP ${res.status} ${res.statusText}`;
  }
  
  async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
    const res = await fetch(`${API_BASE}${path}`, init);
    if (!res.ok) {
      throw new Error(await parseError(res));
    }
    return (await res.json()) as T;
  }
  
  export const gatewayApi = {
    byokStatus(key: string): Promise<ByokStatus> {
      return requestJson("/v1/byok/providers", { headers: { Authorization: `Bearer ${key}` } });
    },
    byokRefresh(key: string): Promise<ByokStatus> {
      return requestJson("/v1/byok/refresh", {method:"POST", headers: { Authorization: `Bearer ${key}` }});
    },
    byokConnect(key: string, provider: ByokProvider, secret: string): Promise<ByokProviderStatus> {
      return requestJson(`/v1/byok/providers/${provider}`, {
        method: "PUT", headers: {"Content-Type":"application/json", Authorization: `Bearer ${key}`},
        body: JSON.stringify({api_key:secret}),
      });
    },
    byokDisconnect(key: string, provider: ByokProvider): Promise<ByokProviderStatus> {
      return requestJson(`/v1/byok/providers/${provider}`, {
        method:"DELETE", headers:{Authorization:`Bearer ${key}`},
      });
    },
    byokPolicy(key: string, pricing_policy: PricingPolicy): Promise<{pricing_policy:PricingPolicy}> {
      return requestJson("/v1/byok/policy", {
        method:"PUT",headers:{"Content-Type":"application/json",Authorization:`Bearer ${key}`},
        body:JSON.stringify({pricing_policy}),
      });
    },
    getHealth(): Promise<HealthResponse> {
      return requestJson<HealthResponse>("/health", { signal: AbortSignal.timeout(20000) });
    },
  
    getProvidersHealth(): Promise<ProvidersHealthResponse> {
      return requestJson<ProvidersHealthResponse>("/health/providers", { signal: AbortSignal.timeout(20000) });
    },
  
    listModels(gatewayKey: string): Promise<ModelListResponse> {
      return requestJson<ModelListResponse>("/v1/models", {
        headers: { Authorization: `Bearer ${gatewayKey}` },
      });
    },
  
    listKeys(adminToken: string): Promise<KeySummary[]> {
      return requestJson<KeySummary[]>("/admin/keys", {
        headers: { "X-Admin-Token": adminToken },
      });
    },
  
    createKey(
      adminToken: string,
      payload: { name: string; rpm_limit?: number; daily_limit?: number; byok?: boolean },
    ): Promise<CreateKeyResponse> {
      return requestJson<CreateKeyResponse>("/admin/keys", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Admin-Token": adminToken,
        },
        body: JSON.stringify(payload),
      });
    },
  
    revokeKey(adminToken: string, keyId: string): Promise<KeySummary> {
      return requestJson<KeySummary>(`/admin/keys/${keyId}`, {
        method: "DELETE",
        headers: { "X-Admin-Token": adminToken },
      });
    },
  
    getUsage(
      adminToken: string,
      params: { group_by: "provider" | "model" | "day"; key_id?: string },
    ): Promise<UsageReportResponse> {
      const qs = new URLSearchParams({ group_by: params.group_by });
      if (params.key_id) {
        qs.set("key_id", params.key_id);
      }
      return requestJson<UsageReportResponse>(`/admin/usage?${qs.toString()}`, {
        headers: { "X-Admin-Token": adminToken },
      });
    },
  
    listRequests(
      adminToken: string,
      params: { limit?: number; key_id?: string } = {},
    ): Promise<RequestLogItem[]> {
      const qs = new URLSearchParams();
      if (params.limit) qs.set("limit", String(params.limit));
      if (params.key_id) qs.set("key_id", params.key_id);
      return requestJson<RequestLogItem[]>(`/admin/requests?${qs.toString()}`, {
        headers: { "X-Admin-Token": adminToken },
      });
    },
  
    async runChatCompletion(params: {
      gatewayKey: string;
      model: string;
      prompt: string;
      systemPrompt?: string;
      temperature: number;
      stream: boolean;
      signal?: AbortSignal;
      onToken: (chunkText: string) => void;
      onTelemetry: (telemetry: PlaygroundTelemetry) => void;
    }): Promise<void> {
      const startedAt = performance.now();
      const messages: Array<{ role: string; content: string }> = [];
      if (params.systemPrompt && params.systemPrompt.trim()) {
        messages.push({ role: "system", content: params.systemPrompt.trim() });
      }
      messages.push({ role: "user", content: params.prompt });
  
      const res = await fetch(`${API_BASE}/v1/chat/completions`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${params.gatewayKey}`,
        },
        body: JSON.stringify({
          model: params.model,
          messages,
          temperature: params.temperature,
          stream: params.stream,
        }),
        signal: params.signal,
      });
  
      if (!res.ok) {
        throw new Error(await parseError(res));
      }
  
      const baseTelemetry: PlaygroundTelemetry = {
        requestId: res.headers.get("X-Request-Id") || "n/a",
        servedProvider: res.headers.get("X-Gateway-Provider") || "unknown",
        servedModel: res.headers.get("X-Gateway-Model") || params.model,
        attempts: res.headers.get("X-Gateway-Attempts") || "1",
        fallbackUsed: res.headers.get("X-Gateway-Fallback") === "true",
        ttftMs: null,
        totalLatencyMs: 0,
        streamMode: params.stream,
      };
  
      if (!params.stream) {
        const data = await res.json();
        const content = data?.choices?.[0]?.message?.content ?? "";
        const totalMs = Math.round(performance.now() - startedAt);
        params.onToken(content);
        params.onTelemetry({
          ...baseTelemetry,
          ttftMs: totalMs,
          totalLatencyMs: totalMs,
        });
        return;
      }
  
      params.onTelemetry(baseTelemetry);
  
      if (!res.body) {
        throw new Error("ReadableStream not supported by browser response");
      }
  
      const reader = res.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buffer = "";
      let firstTokenMs: number | null = null;
  
      try {
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
  
        const lines = buffer.split("\n");
        buffer = lines.pop() ?? "";
  
        for (const rawLine of lines) {
          const line = rawLine.trim();
          if (!line.startsWith("data:")) continue;
          const payloadStr = line.slice(5).trim();
          if (payloadStr === "[DONE]") {
            const totalMs = Math.round(performance.now() - startedAt);
            params.onTelemetry({
              ...baseTelemetry,
              ttftMs: firstTokenMs,
              totalLatencyMs: totalMs,
            });
            return;
          }
          const parsed = JSON.parse(payloadStr);
          if (parsed?.error) {
            throw new Error(parsed.error.message || "Stream interrupted mid-flight");
          }
          const delta = parsed?.choices?.[0]?.delta?.content;
          if (typeof delta === "string" && delta.length > 0) {
            if (firstTokenMs === null) {
              firstTokenMs = Math.round(performance.now() - startedAt);
              params.onTelemetry({
                ...baseTelemetry,
                ttftMs: firstTokenMs,
                totalLatencyMs: firstTokenMs,
              });
            }
            params.onToken(delta);
          }
        }
      }
  
      throw new Error("Stream ended before [DONE]; response may be incomplete.");
      } finally {
        await reader.cancel().catch(() => {});
        reader.releaseLock();
      }
    },
  };