import { useCallback, useEffect, useState } from "react";
import { gatewayApi } from "../api/client";
import type { ProviderHealthItem } from "../types/gateway";
import { RawButton, RawCard, StatusChip } from "./rawblock/Primitives";

export function CircuitBreakerMatrix() {
  const [providers, setProviders] = useState<ProviderHealthItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [lastUpdated, setLastUpdated] = useState<string>("--:--:--");

  const refresh = useCallback(async () => {
    try {
      const data = await gatewayApi.getProvidersHealth();
      setProviders(data.providers);
      setError(null);
      setLastUpdated(new Date().toLocaleTimeString());
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to fetch provider telemetry");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
    const id = window.setInterval(() => {
      void refresh();
    }, 3000);
    return () => window.clearInterval(id);
  }, [refresh]);

  const activeCount = providers.filter((p) => p.configured).length;
  const openCount = providers.filter((p) => p.breaker_state === "open").length;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "20px" }}>
      <div className="rb-grid-4">
        <div className="rb-kpi">
          <div className="rb-kpi-label">Configured Providers</div>
          <div className="rb-kpi-value">
            {activeCount} / {providers.length}
          </div>
        </div>
        <div className="rb-kpi">
          <div className="rb-kpi-label">Open Circuit Breakers</div>
          <div className="rb-kpi-value" style={{ color: openCount > 0 ? "var(--rb-red)" : "inherit" }}>
            {openCount}
          </div>
        </div>
        <div className="rb-kpi">
          <div className="rb-kpi-label">Polling Interval</div>
          <div className="rb-kpi-value">3.0s</div>
        </div>
        <div className="rb-kpi">
          <div className="rb-kpi-label">Last Sync</div>
          <div className="rb-kpi-value" style={{ fontSize: "22px" }}>
            {lastUpdated}
          </div>
        </div>
      </div>

      {error && <div className="rb-banner rb-banner--error">ERROR // {error}</div>}

      <RawCard
        title="Upstream Provider Circuit Breaker Matrix"
        subtitle="Redis atomic state machine (CLOSED -> OPEN -> HALF_OPEN)"
        heavy
        invertedHeader
        rightSlot={
          <RawButton size="sm" onClick={() => void refresh()}>
            SYNC NOW
          </RawButton>
        }
      >
        {loading && providers.length === 0 ? (
          <div>LOADING PROVIDER TELEMETRY...</div>
        ) : (
          <div className="rb-grid-3">
            {providers.map((p) => {
              const tone =
                p.breaker_state === "open"
                  ? "open"
                  : p.breaker_state === "half_open"
                    ? "half_open"
                    : "closed";

              return (
                <div
                  key={p.provider}
                  style={{
                    border: "3px solid #000000",
                    padding: "16px",
                    background: p.configured ? "#ffffff" : "#f4f4f4",
                    display: "flex",
                    flexDirection: "column",
                    gap: "12px",
                  }}
                >
                  <div
                    style={{
                      display: "flex",
                      justifyContent: "space-between",
                      alignItems: "center",
                      borderBottom: "3px solid #000000",
                      paddingBottom: "10px",
                    }}
                  >
                    <h4 style={{ fontSize: "18px", fontWeight: 700 }}>{p.provider}</h4>
                    <StatusChip
                      tone={p.configured ? tone : "muted"}
                      label={p.configured ? p.breaker_state.toUpperCase() : "UNCONFIGURED"}
                    />
                  </div>

                  <div
                    style={{
                      display: "grid",
                      gridTemplateColumns: "1fr 1fr",
                      gap: "10px",
                    }}
                  >
                    <div style={{ border: "2px solid #000000", padding: "8px" }}>
                      <div style={{ fontSize: "10px", fontWeight: 800 }}>FAILURES</div>
                      <div style={{ fontSize: "20px", fontWeight: 800 }}>{p.failure_count}</div>
                    </div>
                    <div style={{ border: "2px solid #000000", padding: "8px" }}>
                      <div style={{ fontSize: "10px", fontWeight: 800 }}>SUCCESSES</div>
                      <div style={{ fontSize: "20px", fontWeight: 800 }}>{p.success_count}</div>
                    </div>
                  </div>

                  <div style={{ fontSize: "11px", fontWeight: 700 }}>
                    {p.breaker_state === "open" && p.retry_after_seconds !== null ? (
                      <span style={{ color: "var(--rb-red)" }}>
                        COOLDOWN ACTIVE: RETRY IN {p.retry_after_seconds}s
                      </span>
                    ) : p.configured ? (
                      <span>READY FOR ROUTING TRAFFIC</span>
                    ) : (
                      <span>SET API KEY IN .ENV TO ENABLE</span>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </RawCard>
    </div>
  );
}