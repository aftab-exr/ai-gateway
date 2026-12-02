import { Fragment, useCallback, useEffect, useState } from "react";
import { gatewayApi } from "../api/client";
import type { RequestLogItem, UsageGroupItem } from "../types/gateway";
import { FilterChip, RawButton, RawCard, RawTable, StatusChip } from "./rawblock/Primitives";

interface Props {
  adminToken: string;
}

export function UsageTelemetryPanel({ adminToken }: Props) {
  const [groupBy, setGroupBy] = useState<"provider" | "model" | "day">("provider");
  const [usageItems, setUsageItems] = useState<UsageGroupItem[]>([]);
  const [requests, setRequests] = useState<RequestLogItem[]>([]);
  const [expandedReqId, setExpandedReqId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const loadTelemetry = useCallback(async () => {
    if (!adminToken.trim()) {
      setError("ENTER X-ADMIN-TOKEN IN TOP BAR TO LOAD USAGE TELEMETRY.");
      return;
    }
    setLoading(true);
    try {
      const [usageRes, reqRes] = await Promise.all([
        gatewayApi.getUsage(adminToken.trim(), { group_by: groupBy }),
        gatewayApi.listRequests(adminToken.trim(), { limit: 30 }),
      ]);
      setUsageItems(usageRes.items);
      setRequests(reqRes);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load usage telemetry");
    } finally {
      setLoading(false);
    }
  }, [adminToken, groupBy]);

  useEffect(() => {
    void loadTelemetry();
  }, [loadTelemetry]);

  const totalRequests = usageItems.reduce((acc, i) => acc + i.request_count, 0);
  const totalTokens = usageItems.reduce((acc, i) => acc + i.total_tokens, 0);
  const totalFallbacks = usageItems.reduce((acc, i) => acc + i.fallback_count, 0);

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "20px" }}>
      {error && <div className="rb-banner rb-banner--error">TELEMETRY // {error}</div>}

      <div className="rb-grid-4">
        <div className="rb-kpi">
          <div className="rb-kpi-label">Logged Requests</div>
          <div className="rb-kpi-value">{totalRequests.toLocaleString()}</div>
        </div>
        <div className="rb-kpi">
          <div className="rb-kpi-label">Total Tokens Processed</div>
          <div className="rb-kpi-value">{totalTokens.toLocaleString()}</div>
        </div>
        <div className="rb-kpi">
          <div className="rb-kpi-label">Fallback Recoveries</div>
          <div className="rb-kpi-value" style={{ color: "var(--rb-blue)" }}>
            {totalFallbacks.toLocaleString()}
          </div>
        </div>
        <div className="rb-kpi">
          <div className="rb-kpi-label">Aggregation Dimension</div>
          <div className="rb-kpi-value">{groupBy.toUpperCase()}</div>
        </div>
      </div>

      <RawCard
        title="Aggregated Usage & Token Telemetry"
        subtitle="PostgreSQL request_logs rollups"
        heavy
        invertedHeader
        rightSlot={
          <div style={{ display: "flex", gap: "8px", flexWrap: "wrap" }}>
            <FilterChip
              label="BY PROVIDER"
              selected={groupBy === "provider"}
              onClick={() => setGroupBy("provider")}
            />
            <FilterChip
              label="BY MODEL"
              selected={groupBy === "model"}
              onClick={() => setGroupBy("model")}
            />
            <FilterChip
              label="BY DAY"
              selected={groupBy === "day"}
              onClick={() => setGroupBy("day")}
            />
            <RawButton size="sm" onClick={() => void loadTelemetry()} disabled={loading}>
              {loading ? "LOADING..." : "REFRESH"}
            </RawButton>
          </div>
        }
      >
        {usageItems.length === 0 ? (
          <div>NO LOGGED REQUESTS YET. SEND TRAFFIC VIA PLAYGROUND OR /V1/CHAT/COMPLETIONS.</div>
        ) : (
          <RawTable
            headers={[
              groupBy.toUpperCase(),
              "REQUESTS",
              "SUCCESS",
              "ERRORS",
              "FALLBACKS",
              "PROMPT TOK",
              "COMPLETION TOK",
              "TOTAL TOK",
              "AVG LATENCY",
            ]}
          >
            {usageItems.map((row) => (
              <tr key={row.group_key}>
                <td style={{ fontWeight: 800 }}>{row.group_key}</td>
                <td>{row.request_count}</td>
                <td>{row.success_count}</td>
                <td style={{ color: row.error_count > 0 ? "var(--rb-red)" : "inherit" }}>
                  {row.error_count}
                </td>
                <td style={{ fontWeight: 700, color: "var(--rb-blue)" }}>{row.fallback_count}</td>
                <td>{row.prompt_tokens.toLocaleString()}</td>
                <td>{row.completion_tokens.toLocaleString()}</td>
                <td style={{ fontWeight: 800 }}>{row.total_tokens.toLocaleString()}</td>
                <td>{row.avg_latency_ms.toFixed(1)} ms</td>
              </tr>
            ))}
          </RawTable>
        )}
      </RawCard>

      <RawCard
        title="Recent Request & Attempt Waterfall"
        subtitle="Click any row to inspect per-provider fallback attempts"
        heavy
      >
        {requests.length === 0 ? (
          <div>NO RECENT REQUEST LOGS AVAILABLE.</div>
        ) : (
          <RawTable
            headers={[
              "TIMESTAMP",
              "STATUS",
              "MODE",
              "REQUESTED -> SERVED",
              "ATTEMPTS",
              "TOKENS",
              "TTFT / TOTAL",
              "TRACE",
            ]}
          >
            {requests.map((r) => {
              const isExpanded = expandedReqId === r.request_id;
              return (
                <Fragment key={r.request_id}>
                  <tr
                    style={{ cursor: "pointer" }}
                    onClick={() => setExpandedReqId(isExpanded ? null : r.request_id)}
                  >
                    <td style={{ whiteSpace: "nowrap" }}>
                      {new Date(r.created_at).toLocaleTimeString()}
                    </td>
                    <td>
                      <StatusChip
                        tone={r.status === "success" ? "ok" : "error"}
                        label={`${r.http_status} ${r.status}`}
                      />
                    </td>
                    <td>
                      <StatusChip
                        tone={r.stream ? "blue" : "muted"}
                        label={r.stream ? "SSE STREAM" : "JSON"}
                      />
                    </td>
                    <td>
                      <div style={{ fontWeight: 800 }}>{r.requested_model}</div>
                      <div style={{ fontSize: "11px" }}>
                        {r.served_provider ? `${r.served_provider}/${r.served_model}` : r.error_kind}
                      </div>
                    </td>
                    <td>
                      <span style={{ fontWeight: 800 }}>{r.attempts}</span>{" "}
                      {r.fallback_used && <StatusChip tone="warn" label="FALLBACK" />}
                    </td>
                    <td>
                      {r.total_tokens} {r.usage_estimated ? "(est)" : ""}
                    </td>
                    <td style={{ whiteSpace: "nowrap" }}>
                      {r.time_to_first_token_ms !== null ? `${r.time_to_first_token_ms}ms / ` : ""}
                      <strong>{r.latency_ms}ms</strong>
                    </td>
                    <td>
                      <RawButton size="sm">{isExpanded ? "HIDE" : "INSPECT"}</RawButton>
                    </td>
                  </tr>
                  {isExpanded && (
                    <tr>
                      <td colSpan={8} style={{ background: "#f7f7f7", padding: "12px" }}>
                        <div style={{ fontWeight: 800, marginBottom: "8px" }}>
                          REQUEST ID: {r.request_id}
                        </div>
                        {r.attempt_details.length === 0 ? (
                          <div>NO PROVIDER ATTEMPTS RECORDED.</div>
                        ) : (
                          <div style={{ display: "flex", flexDirection: "column", gap: "6px" }}>
                            {r.attempt_details.map((att) => (
                              <div
                                key={att.attempt_no}
                                style={{
                                  border: "2px solid #000000",
                                  background: "#ffffff",
                                  padding: "8px 10px",
                                  display: "flex",
                                  flexWrap: "wrap",
                                  justifyContent: "space-between",
                                  gap: "8px",
                                }}
                              >
                                <span>
                                  <strong>#{att.attempt_no}</strong> {att.provider}/{att.model}
                                </span>
                                <span>
                                  OUTCOME: <strong>{att.outcome.toUpperCase()}</strong> ({att.latency_ms}ms)
                                </span>
                                {att.error_message && (
                                  <span style={{ color: "var(--rb-red)", width: "100%" }}>
                                    {att.error_message}
                                  </span>
                                )}
                              </div>
                            ))}
                          </div>
                        )}
                      </td>
                    </tr>
                  )}
                </Fragment>
              );
            })}
          </RawTable>
        )}
      </RawCard>
    </div>
  );
}