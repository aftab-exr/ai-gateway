import { useCallback, useEffect, useRef, useState } from "react";
import { gatewayApi } from "../api/client";
import { exportModel, gatewayBaseUrl, type ExportFormat } from "../api/connection";
import type { ByokProvider, ByokStatus, ModelInfo, PricingPolicy } from "../types/gateway";
import { RawButton, RawCard, RawInput, RawTable, StatusChip } from "./rawblock/Primitives";

const labels: Record<ByokProvider, string> = {groq:"Groq", gemini:"Google Gemini", openrouter:"OpenRouter", nvidia:"NVIDIA NIM"};
const links: Record<ByokProvider,string> = {
  groq:"https://console.groq.com/keys",
  gemini:"https://aistudio.google.com/apikey",
  openrouter:"https://openrouter.ai/keys",
  nvidia:"https://build.nvidia.com/",
};

export function ProviderConnections({gatewayKey}:{gatewayKey:string}) {
  const [status,setStatus]=useState<ByokStatus|null>(null);
  const [models,setModels]=useState<ModelInfo[]>([]);
  const [drafts,setDrafts]=useState<Partial<Record<ByokProvider,string>>>({});
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState("");
  const [filter,setFilter]=useState("");
  const [providerFilter,setProviderFilter]=useState("all");
  const [toolsOnly,setToolsOnly]=useState(false);
  const [minContext,setMinContext]=useState(0);
  const [sortBy,setSortBy]=useState("context");
  const [selectedId,setSelectedId]=useState("");
  const [copyNotice,setCopyNotice]=useState("");
  const [exportFormat,setExportFormat]=useState<ExportFormat>("generic");
  const selected=models.find(m=>m.id===selectedId);
  const configPanel=useRef<HTMLDivElement>(null);
  useEffect(()=>{if(selectedId)configPanel.current?.scrollIntoView({block:"nearest"});},[selectedId]);
  const visibleModels=models.filter(m=>
    (m.id+" "+(m.name||"")).toLowerCase().includes(filter.toLowerCase()) &&
    (providerFilter==="all" || (providerFilter==="aliases" ? m.is_alias || !m.pricing : m.owned_by===providerFilter || m.id.startsWith(providerFilter+"/"))) &&
    (!toolsOnly || m.supports_tools===true) &&
    (!minContext || (m.context_length||0)>=minContext)
  ).sort((a,b)=>sortBy==="name"?a.id.localeCompare(b.id):
    (Number(b.is_alias||!b.pricing)-Number(a.is_alias||!a.pricing)) ||
    ((b.context_length||0)-(a.context_length||0)) || a.id.localeCompare(b.id));
  const copy=async (value:string,notice:string)=>{
    try{await navigator.clipboard.writeText(value);setCopyNotice(notice);}
    catch{setCopyNotice("Clipboard unavailable; select and copy the displayed connection details.");}
  };
  const [message,setMessage]=useState("");
  const load=useCallback(async (refresh=false)=>{
    setBusy(true);setError("");setMessage("");
    try {
      const state=refresh?await gatewayApi.byokRefresh(gatewayKey):await gatewayApi.byokStatus(gatewayKey);
      setStatus(state);
      const data=await gatewayApi.listModels(gatewayKey);
      setModels(data.data);
      if(refresh)setMessage("Provider catalogs refreshed.");
    } catch(err) {setError(err instanceof Error?err.message:"Unable to load connections");}
    finally{setBusy(false);}
  },[gatewayKey]);
  useEffect(()=>{void load();},[load]);
  const perform=async (run:()=>Promise<unknown>,notice:string)=>{
    setBusy(true);setError("");setMessage("");
    try {await run();await load();setMessage(notice);}
    catch(err){setError(err instanceof Error?err.message:"Operation failed");}
    finally{setBusy(false);}
  };
  const changePolicy=(policy:PricingPolicy)=>{
    if(policy!=="verified_free"&&!window.confirm(
      policy==="any"?"This permits paid models. Continue?":
      "Groq, Gemini and NVIDIA account pricing cannot be verified by their model catalogs. Confirm your own account quotas and billing settings before continuing."
    ))return;
    void perform(()=>gatewayApi.byokPolicy(gatewayKey,policy),"Pricing policy updated.");
  };
  return <div className="integration-grid">
    {error&&<div className="rb-banner rb-banner--error" role="alert">{error}</div>}
    {message&&<p role="status">{message}</p>}
    {status?<><RawCard title="Connected providers" subtitle="Only this client's encrypted keys are used. They are never returned to the browser." rightSlot={<RawButton disabled={busy} onClick={()=>void load(true)}>Refresh catalogs</RawButton>}>
      <div className="provider-connections-grid">{status.providers.map(p=><article className="provider-card" key={p.provider}>
        <div className="provider-head"><h4>{labels[p.provider]}</h4><StatusChip tone={p.connected?"ok":"muted"} label={p.connected?"Connected":"Not connected"}/></div>
        {p.error&&<p role="alert" style={{color:"var(--rb-red)"}}>{p.error}</p>}
        {typeof p.model_count==="number"&&<p>{p.model_count} discovered models</p>}
        <form onSubmit={e=>{e.preventDefault();const secret=drafts[p.provider]?.trim();if(!secret)return;
          // Clear local provider secret immediately, even if validation fails.
          setDrafts(d=>({...d,[p.provider]:""}));
          void perform(()=>gatewayApi.byokConnect(gatewayKey,p.provider,secret),`${labels[p.provider]} connected.`);
        }} className="integration-grid">
          <RawInput label={p.connected?"Replace API key":"Provider API key"} id={`provider-${p.provider}`} type="password" autoComplete="off" required value={drafts[p.provider]||""} onChange={e=>setDrafts(d=>({...d,[p.provider]:e.target.value}))}/>
          <div className="copy-row"><RawButton type="submit" variant="primary" disabled={busy}>{p.connected?"Replace":"Connect"}</RawButton>{p.connected&&<RawButton type="button" variant="danger" disabled={busy} onClick={()=>{if(window.confirm("Disconnect this provider?"))void perform(()=>gatewayApi.byokDisconnect(gatewayKey,p.provider),`${labels[p.provider]} disconnected.`);}}>Disconnect</RawButton>}</div>
        </form>
        <a href={links[p.provider]} target="_blank" rel="noreferrer" style={{color:"var(--rb-blue)",fontSize:12}}>Get provider key ↗</a>
      </article>)}</div>
    </RawCard>
    <RawCard title="Pricing policy" subtitle="Choose which models the gateway can send requests to. Catalog pricing does not guarantee account-level free access.">
      <div className="rb-field"><label className="rb-label" htmlFor="pricing-policy">Routing policy</label><select id="pricing-policy" className="rb-select" value={status.pricing_policy} disabled={busy} onChange={e=>changePolicy(e.target.value as PricingPolicy)}>
        <option value="verified_free">Catalog-free models only (default)</option>
        <option value="allow_unverified">Catalog-free + unverified account pricing</option>
        <option value="any">All models, including paid</option>
      </select></div>
      <p>Groq, Gemini and NVIDIA model lists do not reveal your account's billing tier. Enable unverified pricing only if you have checked your own provider settings. The free alias always uses catalog-free models.</p>
    </RawCard>
    <RawCard title="Available models" subtitle="Search or filter eligible IDs. Context and tool metadata may come from the provider or public Models.dev catalog, not live inference tests.">
      <div className="model-filter-grid">
        <RawInput label="Search models" placeholder="Model, provider or alias" value={filter} onChange={e=>setFilter(e.target.value)}/>
        <div className="rb-field"><label className="rb-label" htmlFor="model-provider">Provider</label><select className="rb-select" id="model-provider" value={providerFilter} onChange={e=>setProviderFilter(e.target.value)}>
          <option value="all">All providers</option><option value="aliases">Routing aliases</option>
          {Object.entries(labels).map(([id,label])=><option key={id} value={id}>{label}</option>)}
        </select></div>
        <div className="rb-field"><label className="rb-label" htmlFor="model-context">Minimum context</label><select id="model-context" className="rb-select" value={minContext} onChange={e=>setMinContext(Number(e.target.value))}>
          <option value={0}>Any / unknown</option><option value={16384}>16K tokens</option><option value={32768}>32K tokens</option><option value={65536}>64K tokens</option><option value={131072}>128K tokens</option>
        </select></div>
        <div className="rb-field"><label className="rb-label" htmlFor="model-sort">Sort</label><select id="model-sort" className="rb-select" value={sortBy} onChange={e=>setSortBy(e.target.value)}><option value="context">Largest context first</option><option value="name">Model ID</option></select></div>
        <label className="model-tools"><input type="checkbox" checked={toolsOnly} onChange={e=>setToolsOnly(e.target.checked)}/> Tool-capable only</label>
      </div>
      <p>{visibleModels.length} of {models.length} eligible model IDs and aliases</p>
      {selected&&<div className="model-selection" ref={configPanel}>
        <div><h4>Model connection details</h4><code>{selected.id}</code></div>
        <div className="rb-field"><span className="rb-label">API base URL · OpenAI Chat Completions</span><div className="copy-row"><code>{gatewayBaseUrl()}</code><RawButton size="sm" onClick={()=>void copy(gatewayBaseUrl(),"API base URL copied.")}>Copy URL</RawButton></div></div>
        <div className="model-selection-stats"><span>Context: <strong>{selected.context_length?.toLocaleString()||"Unknown"}</strong></span><span>Max output: <strong>{selected.max_output_tokens?.toLocaleString()||"Unknown"}</strong></span><span>Tools: <strong>{selected.supports_tools===true?"Reported supported":selected.supports_tools===false?"Not supported":"Unknown"}</strong></span></div>
        <p>{selected.is_alias||!selected.pricing?"Alias limits are the lowest reported limit across its selected targets, or unknown if any are missing. For multi-step agents, a fixed model avoids switching providers.":"Use the exact model ID for stable agent sessions."} {selected.supports_tools!==true?"Confirm tool support in the provider documentation before enabling agent tools.":""}</p>
        <p>Use your gateway client key in your application. Enter it separately; no credentials are included in exports.</p>
        <div className="copy-row"><RawButton onClick={()=>void copy(selected.id,"Model ID copied.")}>Copy model ID</RawButton><RawButton onClick={()=>void copy(exportModel(selected,"generic"),"Connection details copied.")}>Copy connection details</RawButton></div>
        <details className="client-export"><summary>Optional client configuration</summary>
          <div className="rb-field"><label className="rb-label" htmlFor="client-export-format">Export format</label><select id="client-export-format" className="rb-select" value={exportFormat} onChange={e=>{setExportFormat(e.target.value as ExportFormat);setCopyNotice("");}}>
            <option value="generic">Generic model details (JSON)</option>
            <option value="continue">Continue (VS Code) — YAML</option>
            <option value="opencode">OpenCode — JSON</option>
            <option value="zed">Zed — model JSON</option>
          </select></div>
          <p>{exportFormat==="continue"?"Merge into your Continue config.yaml and set GATEWAY_API_KEY as a private Continue secret.":exportFormat==="opencode"?"Merge into your OpenCode config (current custom-provider schema) and set GATEWAY_API_KEY in its environment.":exportFormat==="zed"?"Merge the model into the provider's available_models and enter the API base URL and key in Zed settings.": "Informational JSON for any application; not a universal import format."} {exportFormat!=="generic"?"Check your installed client's configuration format and confirm tool and token limits.":""}</p>
          {exportFormat==="zed"&&!selected.context_length?<p>Confirm this model's context window before exporting its Zed settings.</p>:<><pre className="rb-terminal config-preview">{exportModel(selected,exportFormat)}</pre><RawButton onClick={()=>void copy(exportModel(selected,exportFormat),"Configuration copied. Keep your gateway key private.")}>Copy configuration</RawButton></>}
        </details>
        {copyNotice&&<p role="status">{copyNotice}</p>}
      </div>}
      {visibleModels.length===0?<p>{models.length===0?"No eligible models yet. Connect a provider or review the pricing policy.":"No models match these filters."}</p>:<RawTable headers={["Model ID","Pricing","Tool calls","Context","Max output","Select"]}>{visibleModels.map(m=><tr key={m.id}><td><code>{m.id}</code>{(m.is_alias||!m.pricing)&&<p>{m.targets.join(" → ")}</p>}{m.metadata_source&&<small>{m.metadata_source}</small>}</td><td>{m.pricing==="catalog_free"?"Catalog-free":m.pricing||"Alias"}</td><td>{m.supports_tools===true?"Yes":m.supports_tools===false?"No":"Unknown"}</td><td>{m.context_length?.toLocaleString()||"—"}</td><td>{m.max_output_tokens?.toLocaleString()||"—"}</td><td><RawButton size="sm" aria-pressed={selectedId===m.id} onClick={()=>{setSelectedId(m.id);setCopyNotice("");}}>Select</RawButton></td></tr>)}</RawTable>}
    </RawCard></>:busy?<div role="status" className="skeleton" aria-label="Loading providers"/>:<RawCard title="Connect an isolated client"><p>Use a gateway key marked BYOK. Shared keys retain the original server-wide behavior.</p><RawButton onClick={()=>void load()}>Retry</RawButton></RawCard>}
  </div>;
}
