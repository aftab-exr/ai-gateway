import { useEffect, useState } from "react";
import { gatewayApi } from "./api/client";
import { ApiKeyManager } from "./components/ApiKeyManager";
import { CircuitBreakerMatrix } from "./components/CircuitBreakerMatrix";
import { RawInput, StatusChip } from "./components/rawblock/Primitives";
import { RoutingPlayground } from "./components/RoutingPlayground";
import { UsageTelemetryPanel } from "./components/UsageTelemetryPanel";
import type { HealthResponse } from "./types/gateway";

type TabKey = "breakers" | "playground" | "usage" | "keys";

export function App() {
  const [activeTab, setActiveTab] = useState<TabKey>("breakers");
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [healthError, setHealthError] = useState(false);

  const [adminToken, setAdminToken] = useState<string>(
    () => localStorage.getItem("gw_admin_token") || "dev-admin-token",
  );
  const [gatewayKey, setGatewayKey] = useState<string>(
    () => localStorage.getItem("gw_api_key") || "",
  );

  useEffect(() => {
    localStorage.setItem("gw_admin_token", adminToken);
  }, [adminToken]);

  useEffect(() => {
    localStorage.setItem("gw_api_key", gatewayKey);
  }, [gatewayKey]);

  useEffect(() => {
    const check = () => {
      gatewayApi
        .getHealth()
        .then((res) => {
          setHealth(res);
          setHealthError(false);
        })
        .catch(() => setHealthError(true));
    };
    check();
    const id = window.setInterval(check, 10000);
    return () => window.clearInterval(id);
  }, []);

  return (
    <div className="rb-shell">
      <header className="rb-topbar">
        <div className="rb-brand">
          <div className="rb-brand-mark">GW</div>
          <div>
            <h1 className="rb-brand-title">AI GATEWAY CONTROL PLANE</h1>
            <div className="rb-brand-sub">
              MULTI-PROVIDER ROUTING • CIRCUIT BREAKERS • SSE STREAMING
            </div>
          </div>
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: "10px" }}>
          {healthError ? (
            <StatusChip tone="error" label="BACKEND OFFLINE" />
          ) : health ? (
            <StatusChip tone="ok" label={`ONLINE v${health.version}`} />
          ) : (
            <StatusChip tone="muted" label="CONNECTING..." />
          )}
        </div>
      </header>

      <section className="rb-authbar">
        <RawInput
          label="Admin Token (X-Admin-Token)"
          type="password"
          value={adminToken}
          onChange={(e) => setAdminToken(e.target.value)}
          placeholder="dev-admin-token"
        />
        <RawInput
          label="Gateway Client Key (Authorization: Bearer)"
          type="password"
          value={gatewayKey}
          onChange={(e) => setGatewayKey(e.target.value)}
          placeholder="gw_live_..."
        />
      </section>

      <nav className="rb-nav" aria-label="Control Plane Sections">
        <button
          type="button"
          className={`rb-nav-tab ${activeTab === "breakers" ? "is-active" : ""}`}
          onClick={() => setActiveTab("breakers")}
        >
          CIRCUIT BREAKERS
        </button>
        <button
          type="button"
          className={`rb-nav-tab ${activeTab === "playground" ? "is-active" : ""}`}
          onClick={() => setActiveTab("playground")}
        >
          ROUTING PLAYGROUND
        </button>
        <button
          type="button"
          className={`rb-nav-tab ${activeTab === "usage" ? "is-active" : ""}`}
          onClick={() => setActiveTab("usage")}
        >
          USAGE & LOGS
        </button>
        <button
          type="button"
          className={`rb-nav-tab ${activeTab === "keys" ? "is-active" : ""}`}
          onClick={() => setActiveTab("keys")}
        >
          API KEYS
        </button>
      </nav>

      <main className="rb-main">
        {activeTab === "breakers" && <CircuitBreakerMatrix />}
        {activeTab === "playground" && <RoutingPlayground gatewayKey={gatewayKey} />}
        {activeTab === "usage" && <UsageTelemetryPanel adminToken={adminToken} />}
        {activeTab === "keys" && (
          <ApiKeyManager
            adminToken={adminToken}
            onUseGatewayKey={(rawKey) => setGatewayKey(rawKey)}
          />
        )}
      </main>
    </div>
  );
}