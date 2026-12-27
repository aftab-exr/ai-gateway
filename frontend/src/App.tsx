import { useEffect, useState } from "react";
import { gatewayApi } from "./api/client";
import { clientGuides, gatewayBaseUrl } from "./api/connection";
import { ApiKeyManager } from "./components/ApiKeyManager";
import { ProviderConnections } from "./components/ProviderConnections";
import { CircuitBreakerMatrix } from "./components/CircuitBreakerMatrix";
import { RawInput, RawButton, RawCard, StatusChip } from "./components/rawblock/Primitives";
import { RoutingPlayground } from "./components/RoutingPlayground";
import { MediaStudio } from "./components/MediaStudio";
import { UsageTelemetryPanel } from "./components/UsageTelemetryPanel";
import type { HealthResponse } from "./types/gateway";

const pages = [
  {id: "breakers", label: "Overview", icon: "◫", desc: "Provider health and routing"},
  {id: "providers", label: "Providers", icon: "⊞", desc: "Connect your own API keys and discover eligible models"},
  {id: "playground", label: "Playground", icon: "›_", desc: "Test models and inspect responses"},
  {id: "media", label: "Media Studio", icon: "▷", desc: "Generate images, video, speech and transcriptions"},
  {id: "usage", label: "Usage & logs", icon: "▥", desc: "Inspect requests, latency and tokens"},
  {id: "keys", label: "API keys", icon: "⌘", desc: "Create and manage client credentials"},
  {id: "connect", label: "Integrations", icon: "↗", desc: "Connect your applications to the gateway"},
] as const;
type TabKey = (typeof pages)[number]["id"];

function Integrations() {
  const base = gatewayBaseUrl();
  const curl = 'curl ' + base + '/chat/completions \\\n  -H "Authorization: Bearer $GATEWAY_API_KEY" \\\n  -H "Content-Type: application/json" \\\n  -d \'{"model":"auto","messages":[{"role":"user","content":"Hello"}]}\'';
  const python = `import os
from openai import OpenAI

client = OpenAI(
    base_url="${base}",
    api_key=os.environ["GATEWAY_API_KEY"],
)
response = client.chat.completions.create(
    model="auto",
    messages=[{"role": "user", "content": "Write a Python function"}],
)
print(response.choices[0].message.content)`;
  const [mode, setMode] = useState<"curl" | "python">("curl");
  const [notice, setNotice] = useState("");
  const copy = async (value: string) => {
    try { await navigator.clipboard.writeText(value); setNotice("Copied to clipboard"); }
    catch { setNotice("Clipboard unavailable. Select and copy the text manually."); }
  };
  return <div className="integration-grid">
    <RawCard title="Connection details" subtitle="Use a scoped gateway key, not your upstream provider key.">
      <div className="rb-field"><label className="rb-label">Base URL</label><div className="copy-row"><code>{base}</code><RawButton size="sm" onClick={() => void copy(base)}>Copy URL</RawButton></div></div>
      <p>Protocol: OpenAI Chat Completions</p>
      <p>Models: <code>auto</code>, <code>fast</code>, <code>smart</code>, <code>coding</code>, <code>coding-long</code> (BYOK when available), or <code>provider/model</code>.</p>
      <p>Set <code>GATEWAY_API_KEY</code> in your terminal from the API keys page. Never commit it to Git.</p>
    </RawCard>
    <RawCard title="Quick start" subtitle="Choose an example to make your first request." rightSlot={<div className="copy-row"><RawButton size="sm" aria-pressed={mode==="curl"} onClick={()=>setMode("curl")}>cURL</RawButton><RawButton size="sm" aria-pressed={mode==="python"} onClick={()=>setMode("python")}>Python</RawButton></div>}>
      <pre className="rb-terminal">{mode==="curl"?curl:python}</pre>
      <RawButton onClick={()=>void copy(mode==="curl"?curl:python)}>Copy example</RawButton>
      <p role="status">{notice}</p>
    </RawCard>
    <RawCard title="Editors & applications" subtitle="Pick your preferred tool; no editor is required.">
      <p>Use the same base URL, gateway client key and exact model ID everywhere. Select a model in Providers for its limits and optional client configuration exports.</p>
      <div className="client-guide-grid">{clientGuides.map(guide=><article className="client-guide" key={guide.name}><h4>{guide.name}</h4><p>{guide.description}</p><a href={guide.href} target="_blank" rel="noreferrer">Setup guide ↗</a></article>)}</div>
      <p>Compatibility depends on the installed client and its supported API routes. Clients requiring OpenAI Responses, native Anthropic Messages or embeddings are not supported. Test streaming and tool calls before enabling an agent.</p>
    </RawCard>
  </div>;
}

export function App() {
  const [activeTab, setActiveTab] = useState<TabKey>("breakers");
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [healthError, setHealthError] = useState(false);
  // Never persist API credentials in browser storage.
  const [adminToken, setAdminToken] = useState("");
  const [gatewayKey, setGatewayKey] = useState("");
  const [adminDraft, setAdminDraft] = useState("");
  const [keyDraft, setKeyDraft] = useState("");
  const [settings, setSettings] = useState(false);
  const [theme, setTheme] = useState<"light" | "dark">(() => localStorage.getItem("gw_theme") === "dark" ? "dark" : "light");
  useEffect(() => {
    localStorage.removeItem("gw_admin_token");
    localStorage.removeItem("gw_api_key");
  }, []);
  useEffect(() => { document.documentElement.dataset.theme=theme; localStorage.setItem("gw_theme",theme); }, [theme]);
  useEffect(() => {
    let alive=true, pending=false;
    const check = async () => {
      if(pending)return;
      pending=true;
      try { const res=await gatewayApi.getHealth(); if(alive){setHealth(res);setHealthError(false);} }
      catch {if(alive)setHealthError(true);}
      finally {pending=false;}
    };
    void check();
    const id=window.setInterval(check,10000);
    return()=>{alive=false;window.clearInterval(id);};
  },[]);
  const page=pages.find(p=>p.id===activeTab)!;
  return <div className="rb-shell">
    <aside className="sidebar">
      <div className="rb-brand"><img className="rb-brand-mark" src="/muxvane-mark.svg" alt="" width={38} height={38}/><div><div className="rb-brand-title">Muxvane</div><div className="rb-brand-sub">{health?.mode==="local"?"Community Lite":"AI control plane"}</div></div></div>
      <nav className="rb-nav" aria-label="Control plane sections">
        {pages.map(p=><button key={p.id} type="button" aria-current={activeTab===p.id?"page":undefined} className={`rb-nav-tab ${activeTab===p.id?"is-active":""}`} onClick={()=>setActiveTab(p.id)}><span className="nav-icon" aria-hidden="true">{p.icon}</span>{p.label}</button>)}
      </nav>
      <div className="sidebar-foot"><span className="rb-brand-sub">Connection</span><StatusChip tone={healthError?"error":health?.status==="ok"?"ok":"muted"} label={healthError?"Unavailable":health?.status==="ok"?"Operational":"Checking…"}/><a href="https://github.com/aftab-exr/ai-gateway" target="_blank" rel="noreferrer">View source ↗</a></div>
    </aside>
    <div className="workspace">
      <header className="rb-topbar"><div className="breadcrumbs">Workspace <span>/</span> {page.label}</div><div className="top-actions"><button className="rb-btn" onClick={()=>setTheme(theme==="light"?"dark":"light")} aria-label="Toggle color theme">{theme==="light"?"☾ Dark":"☀ Light"}</button><RawButton onClick={()=>setSettings(!settings)} aria-expanded={settings}>Credentials {adminToken||gatewayKey?"•":""}</RawButton></div></header>
      <main className="rb-main">
        <div className="page-heading"><div><h1>{page.label}</h1><p>{page.desc}</p></div>{activeTab==="breakers"&&<RawButton variant="primary" onClick={()=>setActiveTab("playground")}>Test a model ↗</RawButton>}</div>
        {settings&&<section className="credentials-panel"><h2>Session credentials</h2><p>Keys are held in memory only and cleared on reload.</p><form className="rb-authbar" onSubmit={e=>{e.preventDefault();setAdminToken(adminDraft.trim());setGatewayKey(keyDraft.trim());setSettings(false);}}>
          <RawInput label="Admin token" type="password" value={adminDraft} onChange={e=>setAdminDraft(e.target.value)} autoComplete="off" placeholder="X-Admin-Token"/>
          <RawInput label="Gateway client key" type="password" value={keyDraft} onChange={e=>setKeyDraft(e.target.value)} autoComplete="off" placeholder="gw_live_…"/>
          <div className="copy-row"><RawButton type="submit" variant="primary">Apply</RawButton><RawButton type="button" onClick={()=>{setAdminDraft("");setKeyDraft("");setAdminToken("");setGatewayKey("");}}>Clear</RawButton></div>
        </form></section>}
        {activeTab==="breakers"&&<CircuitBreakerMatrix/>}
        {activeTab==="playground"&&<RoutingPlayground gatewayKey={gatewayKey}/>}
        {activeTab==="media"&&(gatewayKey?<MediaStudio key={gatewayKey} gatewayKey={gatewayKey} onProviders={()=>setActiveTab("providers")}/>:<RawCard title="Isolated BYOK key required"><p>Enter your BYOK gateway client key and connect supported provider accounts to start.</p><RawButton onClick={()=>setSettings(true)}>Enter credentials</RawButton> <RawButton onClick={()=>setActiveTab("providers")}>Providers</RawButton></RawCard>)}
        {activeTab==="usage"&&(adminToken?<UsageTelemetryPanel key={adminToken} adminToken={adminToken}/>:<RawCard title="Admin credentials required"><p>Enter your admin token to inspect usage and request logs.</p><RawButton onClick={()=>setSettings(true)}>Enter credentials</RawButton></RawCard>)}
        {activeTab==="keys"&&(adminToken?<ApiKeyManager key={adminToken} adminToken={adminToken} byokEnabled={health?.byok_enabled} onUseGatewayKey={raw=>{setGatewayKey(raw);setKeyDraft(raw);}}/>:<RawCard title="Admin credentials required"><p>Enter your admin token to create and revoke gateway keys.</p><RawButton onClick={()=>setSettings(true)}>Enter credentials</RawButton></RawCard>)}
        {activeTab==="providers"&&(gatewayKey?<ProviderConnections key={gatewayKey} gatewayKey={gatewayKey}/>:<RawCard title="Gateway client key required"><p>Create an isolated BYOK key in API keys, or enter your existing BYOK client key.</p><RawButton onClick={()=>setActiveTab("keys")}>Create key</RawButton> <RawButton onClick={()=>setSettings(true)}>Enter credentials</RawButton></RawCard>)}
        {activeTab==="connect"&&<Integrations/>}
      </main>
    </div>
  </div>;
}
