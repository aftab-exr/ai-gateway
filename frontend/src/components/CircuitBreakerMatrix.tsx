import { useCallback, useEffect, useRef, useState } from "react";
import { gatewayApi } from "../api/client";
import type { ProviderHealthItem } from "../types/gateway";
import { RawButton, RawCard, StatusChip } from "./rawblock/Primitives";

export function CircuitBreakerMatrix() {
  const [providers,setProviders]=useState<ProviderHealthItem[]>([]);
  const [loading,setLoading]=useState(true);
  const [error,setError]=useState<string|null>(null);
  const [lastUpdated,setLastUpdated]=useState("—");
  const pending=useRef(false);
  const refresh=useCallback(async()=>{
    if(pending.current)return;
    pending.current=true;
    try {const data=await gatewayApi.getProvidersHealth();setProviders(data.providers);setError(null);setLastUpdated(new Date().toLocaleTimeString());}
    catch(err){setError(err instanceof Error?err.message:"Unable to load providers");}
    finally{setLoading(false);pending.current=false;}
  },[]);
  useEffect(()=>{void refresh();const id=window.setInterval(refresh,5000);return()=>window.clearInterval(id);},[refresh]);
  const active=providers.filter(p=>p.configured);
  const closed=active.filter(p=>p.breaker_state==="closed").length;
  const open=active.filter(p=>p.breaker_state==="open").length;
  const value=(v:string|number)=>loading||error?"—":v;
  return <div style={{display:"grid",gap:20}}>
    <div className="rb-grid-4">
      {[["Configured providers",value(active.length+" / "+providers.length)],["Closed circuits",value(closed)],["Open circuits",value(open)],["Last refreshed",lastUpdated]].map(([label,v])=><div className="rb-kpi" key={label}><div className="rb-kpi-label">{label}</div><div className="rb-kpi-value">{v}</div></div>)}
    </div>
    {error&&<div className="rb-banner rb-banner--error" role="alert">Provider telemetry unavailable. {error}</div>}
    <RawCard title="Shared server providers" subtitle="Server-wide circuits, not isolated BYOK accounts. See Providers for your own connections." rightSlot={<RawButton size="sm" onClick={()=>void refresh()}>↻ Refresh</RawButton>}>
      {loading?<div className="rb-grid-3" role="status" aria-label="Loading providers">{[0,1,2].map(i=><div key={i} className="skeleton"/>)}</div>:providers.length===0?<p>{error?"Try refreshing when the backend is available.":"No providers returned."}</p>:<div className="rb-grid-3">{providers.map(p=>{
        const tone=p.breaker_state==="open"?"open":p.breaker_state==="half_open"?"half_open":"closed";
        const retry=p.open_until==null?null:Math.max(0,Math.ceil((Date.parse(p.open_until)-Date.now())/1000));
        return <article className="provider-card" key={p.provider}><div className="provider-head"><h4>{p.provider}</h4><StatusChip tone={p.configured?tone:"muted"} label={!p.configured?"Not configured":p.breaker_state.replace("_"," ")}/></div>
          <div className="provider-metrics"><div><span>Successes</span><strong>{p.success_count}</strong></div><div><span>Failures</span><strong>{p.failure_count}</strong></div></div>
          <div className="provider-note">{!p.configured?"Configure the provider API key on the server.":p.breaker_state==="open"?retry==null?"Circuit open":`Cooldown · retry in ${retry}s`:p.breaker_state==="half_open"?"Recovery probe in progress":"Eligible for routing"}</div>
        </article>;
      })}</div>}
    </RawCard>
    <RawCard title="Connect an application" subtitle="One endpoint for all configured providers"><div className="copy-row"><span className="rb-chip rb-chip--blue">POST</span><code>/v1/chat/completions</code></div><p>Create a client API key, then use the Integrations page to copy an SDK example.</p></RawCard>
  </div>;
}
