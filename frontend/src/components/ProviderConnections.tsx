import { useCallback, useEffect, useState } from "react";
import { gatewayApi } from "../api/client";
import type { ByokProvider, ByokStatus, ModelInfo, PricingPolicy } from "../types/gateway";
import { RawButton, RawCard, RawInput, RawTable, StatusChip } from "./rawblock/Primitives";

const labels: Record<ByokProvider, string> = {groq:"Groq", gemini:"Google Gemini", openrouter:"OpenRouter"};
const links: Record<ByokProvider,string> = {
  groq:"https://console.groq.com/keys",
  gemini:"https://aistudio.google.com/apikey",
  openrouter:"https://openrouter.ai/keys",
};

export function ProviderConnections({gatewayKey}:{gatewayKey:string}) {
  const [status,setStatus]=useState<ByokStatus|null>(null);
  const [models,setModels]=useState<ModelInfo[]>([]);
  const [drafts,setDrafts]=useState<Partial<Record<ByokProvider,string>>>({});
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState("");
  const [filter,setFilter]=useState("");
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
      "Groq and Gemini account pricing cannot be verified by their model catalogs. Confirm your own account quotas and billing settings before continuing."
    ))return;
    void perform(()=>gatewayApi.byokPolicy(gatewayKey,policy),"Pricing policy updated.");
  };
  return <div className="integration-grid">
    {error&&<div className="rb-banner rb-banner--error" role="alert">{error}</div>}
    {message&&<p role="status">{message}</p>}
    {status?<><RawCard title="Connected providers" subtitle="Only this client's encrypted keys are used. They are never returned to the browser." rightSlot={<RawButton disabled={busy} onClick={()=>void load(true)}>Refresh catalogs</RawButton>}>
      <div className="rb-grid-3">{status.providers.map(p=><article className="provider-card" key={p.provider}>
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
      <p>Groq and Gemini model lists do not reveal your account's billing tier. Enable unverified pricing only if you have checked your own provider settings. The free alias always uses catalog-free models.</p>
    </RawCard>
    <RawCard title="Available models" subtitle="The same IDs are available from /v1/models. Catalogs refresh on demand and automatically after their cache expires.">
      <RawInput label="Search models" placeholder="Search model, provider or alias" value={filter} onChange={e=>setFilter(e.target.value)}/>
      <p>{models.length} eligible model IDs and aliases</p>
      {models.length===0?<p>No eligible models yet. Connect a provider or review the pricing policy.</p>:<RawTable headers={["Model ID","Pricing","Tool calls","Context"]}>{models.filter(m=>m.id.toLowerCase().includes(filter.toLowerCase())).map(m=><tr key={m.id}><td><code>{m.id}</code>{!m.pricing&&<p>{m.targets.join(" → ")}</p>}</td><td>{m.pricing==="catalog_free"?"Catalog-free":m.pricing||"Alias"}</td><td>{m.supports_tools===true?"Yes":m.supports_tools===false?"No":"Unknown"}</td><td>{m.context_length?.toLocaleString()||"—"}</td></tr>)}</RawTable>}
    </RawCard></>:busy?<div role="status" className="skeleton" aria-label="Loading providers"/>:<RawCard title="Connect an isolated client"><p>Use a gateway key marked BYOK. Shared keys retain the original server-wide behavior.</p><RawButton onClick={()=>void load()}>Retry</RawButton></RawCard>}
  </div>;
}
