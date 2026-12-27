import { useEffect, useRef, useState } from "react";
import { gatewayApi } from "../api/client";
import type { ModelInfo, PlaygroundTelemetry } from "../types/gateway";
import { RawButton, RawCard, RawCheckbox, RawInput, StatusChip } from "./rawblock/Primitives";

interface Props {
  gatewayKey: string;
}

export function RoutingPlayground({ gatewayKey }: Props) {
  const [models, setModels] = useState<ModelInfo[]>([]);
  const [model, setModel] = useState("");
  const [modelSearch, setModelSearch] = useState("");
  const [manual, setManual] = useState(false);
  const [manualId, setManualId] = useState("");
  const [catalogLoading, setCatalogLoading] = useState(false);
  const [catalogError, setCatalogError] = useState<string | null>(null);
  const [catalogRevision, setCatalogRevision] = useState(0);
  const [temperature, setTemperature] = useState("0.2");
  const [stream, setStream] = useState(true);
  const [systemPrompt, setSystemPrompt] = useState(
    "You are a concise systems engineering assistant.",
  );
  const [prompt, setPrompt] = useState(
    "Explain circuit breaker half-open probing in two crisp sentences.",
  );
  const [output, setOutput] = useState("");
  const [telemetry, setTelemetry] = useState<PlaygroundTelemetry | null>(null);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    setModel("");
    setModelSearch("");
    setManual(false);
    setManualId("");
  }, [gatewayKey]);

  useEffect(() => {
    setModels([]);
    setCatalogError(null);
    setCatalogLoading(Boolean(gatewayKey.trim()));
    if (!gatewayKey.trim()) return;
    let active = true;
    gatewayApi
      .listModels(gatewayKey.trim())
      .then((res) => {
        if (!active) return;
        setModels(res.data);
        setModel(previous => res.data.some(m => m.id === previous) ? previous :
          res.data.find(m => m.id === "auto")?.id || res.data[0]?.id || "");
      })
      .catch((err) => {
        if (!active) return;
        setModel("");
        setCatalogError(err instanceof Error ? err.message : "Unable to load models");
      })
      .finally(() => { if (active) setCatalogLoading(false); });
    return () => { active = false; };
  }, [gatewayKey, catalogRevision]);
  useEffect(() => () => abortRef.current?.abort(), []);

  const effectiveModel = manual ? manualId.trim() : model;
  const selectedModel = models.find(m => m.id === effectiveModel);
  const providerNames: Record<string, string> = {gemini:"Google Gemini",groq:"Groq",openrouter:"OpenRouter",nvidia:"NVIDIA NIM"};
  const visibleModels = models.filter(m => (m.id + " " + (m.name || "") + " " + (m.owned_by || "")).toLowerCase().includes(modelSearch.trim().toLowerCase()));
  const groups = new Map<string, ModelInfo[]>();
  for (const m of visibleModels) {
    const provider = m.id.split("/")[0];
    const group = m.is_alias || !m.id.includes("/") ? "Routing aliases" : providerNames[provider] || provider;
    const items = groups.get(group);
    if (items) items.push(m);
    else groups.set(group, [m]);
  }
  const currentOutsideFilter = Boolean(model && selectedModel && !visibleModels.some(m => m.id === model));
  const canSend = Boolean(gatewayKey.trim() && effectiveModel && (manual || (!catalogLoading && selectedModel)));

  const handleSend = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!gatewayKey.trim()) {
      setError("ENTER A GATEWAY BEARER KEY IN THE TOP BAR FIRST.");
      return;
    }
    if (!prompt.trim()) return;
    if (!canSend) {
      setError("SELECT AN AVAILABLE MODEL OR ENTER AN EXACT MODEL ID.");
      return;
    }

    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    setRunning(true);
    setError(null);
    setOutput("");
    setTelemetry(null);

    try {
      await gatewayApi.runChatCompletion({
        gatewayKey: gatewayKey.trim(),
        model: effectiveModel,
        prompt,
        systemPrompt,
        temperature: Number(temperature),
        stream,
        signal: controller.signal,
        onToken: (chunk) => { if (abortRef.current === controller) setOutput((prev) => prev + chunk); },
        onTelemetry: (meta) => { if (abortRef.current === controller) setTelemetry(meta); },
      });
    } catch (err) {
      if (abortRef.current === controller && (err as Error).name !== "AbortError") {
        setError(err instanceof Error ? err.message : "Completion request failed");
      }
    } finally {
      if (abortRef.current === controller) { setRunning(false); abortRef.current = null; }
    }
  };

  const handleAbort = () => {
    abortRef.current?.abort();
    abortRef.current = null;
    setRunning(false);
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "20px" }}>
      {error && <div className="rb-banner rb-banner--error">GATEWAY ERROR // {error}</div>}

      <RawCard
        title="Live Routing & Streaming Playground"
        subtitle="POST /v1/chat/completions with real-time X-Gateway-* routing headers & SSE token stream"
        heavy
        invertedHeader
      >
        <form
          onSubmit={(e) => void handleSend(e)}
          style={{ display: "flex", flexDirection: "column", gap: "14px" }}
        >
          <div className="playground-model-picker">
            <div className="copy-row">
              <h4>Choose a model</h4>
              <RawButton size="sm" type="button" disabled={!gatewayKey.trim() || catalogLoading || running} onClick={() => setCatalogRevision(v => v + 1)}>{catalogLoading ? "Loading models…" : "Reload models"}</RawButton>
            </div>
            {!gatewayKey.trim() ? <p role="status">Enter your gateway client key in Credentials to load available models.</p> :
              catalogError ? <p role="alert" className="rb-banner rb-banner--error">Models could not load: {catalogError}. Check your gateway key and connection, then reload.</p> :
              catalogLoading ? <p role="status">Loading eligible models…</p> :
              <p role="status">{models.length ? `${visibleModels.length} of ${models.length} available model IDs and aliases` : "No eligible models. Connect a provider or refresh catalogs and review the pricing policy in Providers."}</p>}
            {!manual ? <>
              <RawInput label="Search models" placeholder="Search by model name, ID or provider" value={modelSearch} onChange={e => setModelSearch(e.target.value)} disabled={!gatewayKey.trim() || catalogLoading || Boolean(catalogError)} />
              <div className="rb-field">
                <label className="rb-label" htmlFor="pg-model">Model alias or provider/model</label>
                <select id="pg-model" className="rb-select" value={model} disabled={catalogLoading || !models.length || running} onChange={e => setModel(e.target.value)}>
                  {!model && <option value="">Select a model</option>}
                  {currentOutsideFilter && <optgroup label="Current selection (outside search)"><option value={model}>{model}</option></optgroup>}
                  {Array.from(groups).map(([group, items]) => <optgroup label={group} key={group}>{items.map(m => <option key={m.id} value={m.id}>{m.id}{m.pricing === "catalog_free" ? " · Catalog-free" : m.pricing === "paid" ? " · Paid" : m.pricing === "unknown" ? " · Pricing unknown" : ""}</option>)}</optgroup>)}
                </select>
              </div>
              {modelSearch && !visibleModels.length && models.length > 0 && <p>No model matches your search. Clear the search to see all eligible models.</p>}
            </> : <RawInput label="Exact model ID" value={manualId} onChange={e=>setManualId(e.target.value)} placeholder="provider/model or routing alias" disabled={running}/>}
            <div className="copy-row">
              <RawButton size="sm" type="button" disabled={running} onClick={()=>{if (!manual) setManualId(model);setManual(!manual);}}>{manual?"Choose from model list":"Enter model ID manually"}</RawButton>
              {modelSearch && !manual && <RawButton size="sm" type="button" onClick={()=>setModelSearch("")}>Clear search</RawButton>}
            </div>
            <p>Models shown come from your gateway key's eligible catalog. For strictly advertised-free testing, choose <code>free</code> if listed. To discover more models, refresh catalogs in Providers. Manual IDs still follow backend routing and pricing rules.</p>
          </div>
          <div className="playground-options">
            <RawInput
              label="Temperature"
              type="number"
              step="0.1"
              min="0"
              max="2"
              value={temperature}
              onChange={(e) => setTemperature(e.target.value)}
            />

            <div style={{ paddingBottom: "8px" }}>
              <RawCheckbox label="SSE Streaming (stream: true)" checked={stream} onChange={setStream} />
            </div>
          </div>

          {selectedModel && <p>Selected model: {selectedModel.context_length?.toLocaleString()||"unknown"} context tokens · {selectedModel.max_output_tokens?.toLocaleString()||"unknown"} max output · tools {selectedModel.supports_tools===true?"reported supported":selectedModel.supports_tools===false?"not supported":"unknown"}</p>}
          <RawInput
            label="System Instruction"
            value={systemPrompt}
            onChange={(e) => setSystemPrompt(e.target.value)}
          />

          <div className="rb-field">
            <label className="rb-label" htmlFor="pg-prompt">
              User Prompt
            </label>
            <textarea
              id="pg-prompt"
              className="rb-textarea"
              rows={3}
              value={prompt}
              onChange={(e) => setPrompt(e.target.value)}
              required
            />
          </div>

          <div style={{ display: "flex", gap: "10px" }}>
            <RawButton type="submit" variant="primary" disabled={running || !canSend}>
              {running ? "STREAMING..." : "EXECUTE REQUEST"}
            </RawButton>
            {running && (
              <RawButton type="button" variant="danger" onClick={handleAbort}>
                ABORT STREAM
              </RawButton>
            )}
          </div>
        </form>
      </RawCard>

      {telemetry && (
        <div className="rb-grid-4">
          <div className="rb-kpi">
            <div className="rb-kpi-label">Served Provider / Model</div>
            <div style={{ fontSize: "15px", fontWeight: 800, marginTop: "6px" }}>
              {telemetry.servedProvider} / {telemetry.servedModel}
            </div>
          </div>
          <div className="rb-kpi">
            <div className="rb-kpi-label">Routing Path</div>
            <div style={{ marginTop: "8px", display: "flex", gap: "8px", alignItems: "center" }}>
              <StatusChip
                tone={telemetry.fallbackUsed ? "warn" : "ok"}
                label={telemetry.fallbackUsed ? "FALLBACK TRIGGERED" : "PRIMARY HIT"}
              />
              <span style={{ fontWeight: 800 }}>{telemetry.attempts} ATTEMPT(S)</span>
            </div>
          </div>
          <div className="rb-kpi">
            <div className="rb-kpi-label">TTFT / Total Latency</div>
            <div className="rb-kpi-value" style={{ fontSize: "22px" }}>
              {telemetry.ttftMs !== null ? `${telemetry.ttftMs}ms` : "--"} /{" "}
              {telemetry.totalLatencyMs}ms
            </div>
          </div>
          <div className="rb-kpi">
            <div className="rb-kpi-label">X-Request-Id</div>
            <div style={{ fontSize: "11px", fontWeight: 700, marginTop: "8px", wordBreak: "break-all" }}>
              {telemetry.requestId}
            </div>
          </div>
        </div>
      )}

      <RawCard title="Gateway Output Stream" heavy>
        <div className="rb-terminal">
          {output || (running ? "AWAITING FIRST CHUNK..." : "// OUTPUT WILL APPEAR HERE")}
        </div>
      </RawCard>
    </div>
  );
}