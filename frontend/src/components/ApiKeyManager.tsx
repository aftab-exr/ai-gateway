import { useCallback, useEffect, useState } from "react";
import { gatewayApi } from "../api/client";
import type { KeySummary } from "../types/gateway";
import { RawButton, RawCard, RawCheckbox, RawInput, RawTable, StatusChip } from "./rawblock/Primitives";

interface Props {
  adminToken: string;
  byokEnabled?: boolean;
  onUseGatewayKey: (rawKey: string) => void;
}

export function ApiKeyManager({ adminToken, byokEnabled = false, onUseGatewayKey }: Props) {
  const [byok, setByok] = useState(byokEnabled);
  const [keys, setKeys] = useState<KeySummary[]>([]);
  const [name, setName] = useState("portfolio-demo-client");
  const [rpmLimit, setRpmLimit] = useState("60");
  const [dailyLimit, setDailyLimit] = useState("1000");
  const [newlyCreatedKey, setNewlyCreatedKey] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const loadKeys = useCallback(async () => {
    if (!adminToken.trim()) {
      setError("ENTER X-ADMIN-TOKEN IN TOP BAR TO MANAGE GATEWAY API KEYS.");
      return;
    }
    try {
      const list = await gatewayApi.listKeys(adminToken.trim());
      setKeys(list);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load API keys");
    }
  }, [adminToken]);

  useEffect(() => {
    void loadKeys();
  }, [loadKeys]);

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!adminToken.trim() || !name.trim()) return;
    setSubmitting(true);
    setCopied(false);
    try {
      const created = await gatewayApi.createKey(adminToken.trim(), {
        name: name.trim(),
        byok: byokEnabled && byok,
        rpm_limit: Number(rpmLimit) || 60,
        daily_limit: Number(dailyLimit) || 1000,
      });
      setNewlyCreatedKey(created.key);
      onUseGatewayKey(created.key);
      setName("");
      await loadKeys();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create API key");
    } finally {
      setSubmitting(false);
    }
  };

  const handleRevoke = async (keyId: string) => {
    if (!adminToken.trim() || !window.confirm("Revoke this key? Clients using it will stop working.")) return;
    try {
      await gatewayApi.revokeKey(adminToken.trim(), keyId);
      await loadKeys();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to revoke API key");
    }
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "20px" }}>
      {error && <div className="rb-banner rb-banner--error">KEY ADMIN // {error}</div>}

      {newlyCreatedKey && (
        <div className="rb-banner rb-banner--blue">
          <div>
            <div style={{ fontWeight: 800, fontSize: "12px" }}>
              ONE-TIME SECRET KEY ISSUED (AUTO-LOADED INTO PLAYGROUND BAR):
            </div>
            <div style={{ fontSize: "15px", fontWeight: 800, marginTop: "4px" }}>
              {newlyCreatedKey}
            </div>
          </div>
          <div style={{ display: "flex", gap: "8px" }}>
            <RawButton
              variant="blue"
              size="sm"
              onClick={() => {
                void navigator.clipboard.writeText(newlyCreatedKey).then(() => setCopied(true)).catch(() => setError("Clipboard unavailable. Copy the key manually."));
              }}
            >
              {copied ? "COPIED" : "COPY SECRET"}
            </RawButton>
            <RawButton size="sm" onClick={() => setNewlyCreatedKey(null)}>
              DISMISS
            </RawButton>
          </div>
        </div>
      )}

      <RawCard
        title="Issue New Gateway API Key"
        subtitle="Hashed client keys with per-key request caps. Isolated keys use only their own provider credentials."
        heavy
        invertedHeader
      >
        <form
          onSubmit={(e) => void handleCreate(e)}
          style={{
            display: "grid",
            gridTemplateColumns: "repeat(auto-fit, minmax(200px, 1fr))",
            gap: "12px",
            alignItems: "end",
          }}
        >
          <RawInput
            label="Client / Service Name"
            placeholder="e.g. mobile-app-prod"
            value={name}
            onChange={(e) => setName(e.target.value)}
            required
          />
          <RawInput
            label="RPM Limit (Req/Min)"
            type="number"
            min={1}
            value={rpmLimit}
            onChange={(e) => setRpmLimit(e.target.value)}
            required
          />
          <RawInput
            label="Daily Quota (Req/Day)"
            type="number"
            min={1}
            value={dailyLimit}
            onChange={(e) => setDailyLimit(e.target.value)}
            required
          />
          {byokEnabled && <div><RawCheckbox label="Isolated BYOK key" checked={byok} onChange={setByok}/><p>Connect provider keys in Providers after creation.</p></div>}
          <RawButton type="submit" variant="primary" disabled={submitting}>
            {submitting ? "ISSUING..." : "+ GENERATE KEY"}
          </RawButton>
        </form>
      </RawCard>

      <RawCard
        title="Active & Revoked Gateway Keys"
        subtitle="Raw secrets are never stored or retrievable after creation"
        heavy
        rightSlot={
          <RawButton size="sm" onClick={() => void loadKeys()}>
            REFRESH
          </RawButton>
        }
      >
        {keys.length === 0 ? (
          <div>NO GATEWAY KEYS ISSUED YET.</div>
        ) : (
          <RawTable
            headers={["NAME", "PREFIX", "STATUS", "QUOTAS", "CREATED", "LAST USED", "ACTION"]}
          >
            {keys.map((k) => {
              const isRevoked = k.revoked_at !== null;
              return (
                <tr key={k.id}>
                  <td style={{ fontWeight: 800 }}>{k.name}<div style={{fontSize:11,fontWeight:400}}>{k.byok?"Isolated BYOK":"Shared server"}</div></td>
                  <td>
                    <code>{k.key_prefix}...</code>
                  </td>
                  <td>
                    <StatusChip
                      tone={isRevoked ? "error" : "ok"}
                      label={isRevoked ? "REVOKED" : "ACTIVE"}
                    />
                  </td>
                  <td>
                    {k.rpm_limit} RPM / {k.daily_limit} DAY
                  </td>
                  <td>{new Date(k.created_at).toLocaleDateString()}</td>
                  <td>{k.last_used_at ? new Date(k.last_used_at).toLocaleString() : "NEVER"}</td>
                  <td>
                    <RawButton
                      variant="danger"
                      size="sm"
                      disabled={isRevoked}
                      onClick={() => void handleRevoke(k.id)}
                    >
                      {isRevoked ? "REVOKED" : "REVOKE"}
                    </RawButton>
                  </td>
                </tr>
              );
            })}
          </RawTable>
        )}
      </RawCard>
    </div>
  );
}