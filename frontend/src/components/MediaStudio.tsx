import { useEffect, useRef, useState } from "react";
import { API_BASE } from "../api/client";
import { RawButton, RawCard, StatusChip } from "./rawblock/Primitives";
import type { PricingPolicy } from "../types/gateway";

type Kind = "image" | "video" | "tts" | "stt";
type Price = "catalog_free" | "unknown" | "paid";
interface Model {
  id: string; model: string; name: string; provider: string; kind: Kind; pricing: Price; note: string;
  voices: string[]; formats: string[]; durations: number[]; resolutions: string[];
  aspect_ratios: string[]; pricing_skus: Record<string,string>; local_nim: boolean;
}
interface Catalog { data: Model[]; errors: Record<string,string>; pricing_policy: PricingPolicy }
interface Asset { b64_json: string; media_type: string }
interface Result { id?: string; status?: string; urls?: string[]; data?: Asset[]; text?: string }
interface Preview { url: string; type: string; extension: string; remote?: boolean }

const modes: {id:Kind; label:string; description:string; icon:string; action:string}[] = [
  {id:"image", label:"Image", description:"Generate images from a text prompt.", icon:"▧", action:"Generate image"},
  {id:"video", label:"Video", description:"Generate short clips from text or a reference image.", icon:"▷", action:"Generate video"},
  {id:"tts", label:"Text to speech", description:"Turn written text into spoken audio.", icon:"♪", action:"Generate speech"},
  {id:"stt", label:"Speech to text", description:"Transcribe a recording into text.", icon:"≋", action:"Transcribe audio"},
];
const priceLabel:Record<Price,string> = {catalog_free:"Catalog free", unknown:"Account pricing unverified", paid:"Paid or potentially billed"};
const policyAllows = (m:Model,p:PricingPolicy) => m.pricing==="catalog_free" || p==="any" || (m.pricing==="unknown" && p==="allow_unverified");
const ext:Record<string,string> = {"image/png":"png","image/jpeg":"jpg","image/webp":"webp","image/gif":"gif","video/mp4":"mp4","audio/wav":"wav","audio/x-wav":"wav","audio/mpeg":"mp3","audio/mp3":"mp3","audio/ogg":"ogg","audio/flac":"flac","audio/x-flac":"flac","audio/webm":"webm"};
const terminal = new Set(["completed","failed","cancelled","expired"]);
function blobAsset(asset:Asset): Preview {
  if(!ext[asset.media_type]) throw new Error("Unsupported preview format.");
  const decoded=atob(asset.b64_json);
  const data=new Uint8Array(decoded.length);
  for(let i=0;i<decoded.length;i++) data[i]=decoded.charCodeAt(i);
  return {url:URL.createObjectURL(new Blob([data],{type:asset.media_type})),type:asset.media_type,extension:ext[asset.media_type]};
}
function asDataUrl(file:File):Promise<string>{
  return new Promise((resolve,reject)=>{
    const reader=new FileReader();
    reader.onerror=()=>reject(new Error("Couldn't read reference image."));
    reader.onload=()=>resolve(String(reader.result));
    reader.readAsDataURL(file);
  });
}
async function checked(key:string,path:string,init:RequestInit={}):Promise<Response>{
  const headers=new Headers(init.headers);
  headers.set("Authorization",`Bearer ${key}`);
  const response=await fetch(`${API_BASE}${path}`,{...init,headers,cache:"no-store"});
  if(!response.ok){
    let message=`HTTP ${response.status}`;
    try{const json=await response.json();message=json.error?.message??(json.detail?JSON.stringify(json.detail):message);}catch{/* non-JSON */}
    throw new Error(message);
  }
  return response;
}

export function MediaStudio({gatewayKey,onProviders}:{gatewayKey:string;onProviders:()=>void}){
  const [kind,setKind]=useState<Kind>("image");
  const [catalog,setCatalog]=useState<Catalog|null>(null);
  const [modelId,setModelId]=useState("");
  const [query,setQuery]=useState("");
  const [freeOnly,setFreeOnly]=useState(false);
  const [prompt,setPrompt]=useState("");
  const [voice,setVoice]=useState("");
  const [format,setFormat]=useState("wav");
  const [ratio,setRatio]=useState("");
  const [duration,setDuration]=useState("");
  const [resolution,setResolution]=useState("");
  const [file,setFile]=useState<File|null>(null);
  const [language,setLanguage]=useState("");
  const [consent,setConsent]=useState(false);
  const [loading,setLoading]=useState(false);
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState("");
  const [previews,setPreviews]=useState<Preview[]>([]);
  const [transcript,setTranscript]=useState("");
  const [job,setJob]=useState<Result|null>(null);
  const [resume,setResume]=useState("");
  const [polling,setPolling]=useState(false);
  const [pollCount,setPollCount]=useState(0);
  const [reload,setReload]=useState(0);
  const ctrl=useRef<AbortController|null>(null);
  const urls=useRef<string[]>([]);
  const mounted=useRef(true);
  const model=catalog?.data.find(m=>m.id===modelId);
  const mode=modes.find(m=>m.id===kind)!;
  const permitted=Boolean(model&&catalog&&policyAllows(model,catalog.pricing_policy));
  const pendingJob=Boolean(kind==="video"&&job?.id&&!terminal.has(job.status??""));
  const needsConsent=model?.pricing!=="catalog_free";
  const shown=(catalog?.data??[]).filter(m=>(!freeOnly||m.pricing==="catalog_free")&&
    (m.id+" "+m.name).toLowerCase().includes(query.toLowerCase()));

  function clearPreview(){
    urls.current.forEach(URL.revokeObjectURL);urls.current=[];
    setPreviews([]);setTranscript("");
  }
  function show(result:Result){
    clearPreview();
    const assets=(result.data??[]).map(blobAsset);
    urls.current=assets.map(a=>a.url);
    const remote=(result.urls??[]).filter(url=>url.startsWith("https://")).map(url=>({url,type:"video/mp4",extension:"mp4",remote:true}));
    setPreviews([...assets,...remote]);
    if(result.text!==undefined)setTranscript(result.text);
  }
  async function showVideo(result:Result){
    if(result.data?.length||result.urls?.length){show(result);return;}
    if(result.status==="completed"&&result.id){
      const response=await checked(gatewayKey,`/v1/videos/${encodeURIComponent(result.id)}/content`);
      const blob=await response.blob();
      if(!mounted.current)return;
      clearPreview();
      const url=URL.createObjectURL(blob);urls.current.push(url);
      setPreviews([{url,type:"video/mp4",extension:"mp4"}]);
    }
  }
  useEffect(()=>{mounted.current=true;return()=>{mounted.current=false;ctrl.current?.abort();urls.current.forEach(URL.revokeObjectURL);};},[]);
  useEffect(()=>{
    const controller=new AbortController();
    setLoading(true);setError("");setCatalog(null);setModelId("");setConsent(false);
    void checked(gatewayKey,`/v1/media/models?kind=${kind}`,{signal:controller.signal})
      .then(r=>r.json()).then((data:Catalog)=>{
        if(controller.signal.aborted)return;
        setCatalog(data);
        const first=data.data.find(m=>policyAllows(m,data.pricing_policy));
        if(first)setModelId(first.id);
      }).catch(e=>{if(!controller.signal.aborted)setError(String(e.message??e));})
      .finally(()=>{if(!controller.signal.aborted)setLoading(false);});
    return()=>controller.abort();
  },[gatewayKey,kind,reload]);
  useEffect(()=>{
    setVoice(model?.voices?.[0]??"");
    const available=model?.formats?.filter(f=>["wav","mp3","pcm","flac","opus"].includes(f))??[];
    setFormat(available.includes("wav")?"wav":available[0]??"wav");
    if(model?.model.startsWith("heygen/"))setFormat("pcm");
    setRatio("");setResolution("");setDuration("");setConsent(false);setFile(null);
  },[modelId]); // selections are per-model

  function changeKind(next:Kind){
    if(next===kind)return;
    clearPreview();setJob(null);setResume("");setFile(null);setQuery("");setFreeOnly(false);
    setKind(next);setError("");setPollCount(0);
  }
  async function checkJob(token:string){
    if(!token.trim()||polling)return;
    setPolling(true);setError("");
    try{
      const response=await checked(gatewayKey,`/v1/videos/${encodeURIComponent(token.trim())}`);
      const result:Result=await response.json();
      if(!mounted.current)return;
      setJob(result);setPollCount(c=>c+1);
      if(result.status==="completed")await showVideo(result);
    }catch(e){if(mounted.current)setError(e instanceof Error?e.message:String(e));}
    finally{if(mounted.current)setPolling(false);}
  }
  useEffect(()=>{
    if(kind!=="video"||!job?.id||terminal.has(job.status??"")||pollCount>=40||polling||error)return;
    const timeout=window.setTimeout(()=>void checkJob(job.id!),15000);
    return()=>window.clearTimeout(timeout);
  },[kind,job,pollCount,polling,error]);
  async function execute(e:React.FormEvent){
    e.preventDefault();
    if(!model||!permitted||(freeOnly&&needsConsent)||(needsConsent&&!consent)||busy||pendingJob)return;
    setBusy(true);setError("");setJob(null);setPollCount(0);clearPreview();
    const controller=new AbortController();ctrl.current=controller;
    try{
      const headers=new Headers();
      if(consent)headers.set("X-Media-Allow-Charges","true");
      let path="",body:BodyInit;
      if(kind==="stt"){
        if(!file)throw new Error("Choose an audio recording.");
        if(file.size>10*1024*1024)throw new Error("Audio upload must be at most 10 MiB.");
        const form=new FormData();form.set("file",file);form.set("model",model.id);
        if(language.trim())form.set("language",language.trim());
        path="/v1/audio/transcriptions";body=form;
      }else{
        headers.set("Content-Type","application/json");
        const payload:Record<string,unknown>={model:model.id};
        if(kind==="tts"){
          path="/v1/audio/speech";payload.input=prompt;payload.voice=voice;payload.response_format=format;
        }else{
          path=kind==="image"?"/v1/images/generations":"/v1/videos";payload.prompt=prompt;
          if(ratio)payload.aspect_ratio=ratio;
          if(kind==="video"){
            if(duration)payload.duration=Number(duration);
            if(resolution)payload.resolution=resolution;
            if(file){
              if(file.size>5*1024*1024)throw new Error("Reference image must be at most 5 MiB.");
              payload.image=await asDataUrl(file);
            }
          }
        }
        body=JSON.stringify(payload);
      }
      const response=await checked(gatewayKey,path,{method:"POST",headers,body,signal:controller.signal});
      if(!mounted.current)return;
      if(kind==="tts"){
        const blob=await response.blob(), type=blob.type.split(";")[0];
        if(!ext[type])throw new Error("Unsupported audio preview format.");
        const url=URL.createObjectURL(blob);urls.current.push(url);
        setPreviews([{url,type,extension:ext[type]}]);
      }else{
        const result:Result=await response.json();
        if(kind==="video"&&result.id)setJob(result);
        if(kind==="video")await showVideo(result);
        else if(result.data||result.urls?.length||result.text!==undefined)show(result);
      }
    }catch(e){
      if(mounted.current)setError(controller.signal.aborted?"Request stopped locally. The provider may still charge or finish processing; check its dashboard before retrying.":e instanceof Error?e.message:String(e));
    }finally{if(mounted.current){setBusy(false);setConsent(false);}ctrl.current=null;}
  }

  return <div className="media-studio">
    <div className="media-modes" aria-label="Media type">{modes.map(m=><button type="button" key={m.id} className={`media-mode ${kind===m.id?"active":""}`} disabled={busy||polling} aria-pressed={kind===m.id} onClick={()=>changeKind(m.id)}><span className="media-mode-icon" aria-hidden="true">{m.icon}</span><strong>{m.label}</strong><small>{m.description}</small></button>)}</div>
    <div className="media-layout">
    <RawCard title={mode.label+" studio"} subtitle="Model discovery uses your isolated BYOK credentials.">
      <form className="media-form" onSubmit={e=>void execute(e)}>
        <div className="copy-row"><RawButton type="button" disabled={busy||loading||polling} onClick={()=>setReload(n=>n+1)}>Refresh models</RawButton><RawButton type="button" disabled={busy||polling} onClick={onProviders}>Provider settings</RawButton></div>
        {catalog&&<p>Policy: <strong>{catalog.pricing_policy.replaceAll("_"," ")}</strong>. {catalog.data.length} discovered model{catalog.data.length===1?"":"s"}.</p>}
        {catalog&&Object.entries(catalog.errors).map(([p,msg])=><p role="status" className="media-warning" key={p}>{p}: {msg}</p>)}
        <label className="rb-label" htmlFor="media-search">Search models</label>
        <input className="rb-input" id="media-search" value={query} onChange={e=>setQuery(e.target.value)} placeholder="Search provider or model" disabled={busy}/>
        <label className="media-checkbox"><input type="checkbox" checked={freeOnly} onChange={e=>{setFreeOnly(e.target.checked);if(e.target.checked&&model?.pricing!=="catalog_free")setModelId(shown.find(m=>m.pricing==="catalog_free")?.id??"");}} disabled={busy}/> Catalog-free only</label>
        <div className="rb-field"><label className="rb-label" htmlFor="media-model">Model</label><select id="media-model" className="rb-select" value={modelId} onChange={e=>setModelId(e.target.value)} disabled={loading||busy}><option value="">{loading?"Discovering…":shown.length?"Select a model":"No models match"}</option>{model&&!shown.some(m=>m.id===modelId)&&<option value={modelId}>{model.name} (outside filter)</option>}{shown.map(m=><option key={m.id} value={m.id}>{m.id} · {priceLabel[m.pricing]}{catalog&&!policyAllows(m,catalog.pricing_policy)?" · blocked by policy":""}</option>)}</select></div>
        {model&&<div className="media-pricing"><StatusChip label={priceLabel[model.pricing]} tone={model.pricing==="catalog_free"?"ok":model.pricing==="paid"?"warn":"muted"}/><p>{model.note||"Provider model; actual access and quota depend on your account."}</p>{Object.keys(model.pricing_skus||{}).length>0&&<details><summary>Published pricing fields</summary><dl>{Object.entries(model.pricing_skus).map(([k,v])=><div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl><p>Provider billing units vary; verify total cost before submitting.</p></details>}{!permitted&&<p className="media-warning">Blocked by your current BYOK policy. Change it in Providers to enable this model.</p>}</div>}
        {kind!=="stt"&&<div className="rb-field"><label className="rb-label" htmlFor="media-prompt">{kind==="tts"?"Text to speak":"Prompt"}</label><textarea id="media-prompt" className="rb-textarea" required maxLength={8000} rows={5} value={prompt} onChange={e=>setPrompt(e.target.value)} placeholder={kind==="tts"?"Enter the narration":kind==="video"?"A slow camera move through a coastal village…":"A detailed product photograph…"} disabled={busy}/></div>}
        {kind==="image"||kind==="video"?<div className="media-options">
          {!model?.local_nim&&<div className="rb-field"><label className="rb-label" htmlFor="media-ratio">Aspect ratio</label><select className="rb-select" id="media-ratio" value={ratio} onChange={e=>setRatio(e.target.value)} disabled={busy}><option value="">Model default</option>{(model?.aspect_ratios?.length?model.aspect_ratios:["16:9","9:16","1:1"]).filter(r=>["16:9","9:16","1:1"].includes(r)).map(r=><option key={r}>{r}</option>)}</select></div>}
          {kind==="video"&&<><div className="rb-field"><label className="rb-label" htmlFor="media-duration">Duration</label><select className="rb-select" id="media-duration" value={duration} onChange={e=>setDuration(e.target.value)} disabled={busy}><option value="">Model default</option>{(model?.durations?.length?model.durations:[4,6,8]).filter(d=>d<=15).map(d=><option key={d} value={d}>{d}s</option>)}</select></div>{model?.provider==="openrouter"&&<div className="rb-field"><label className="rb-label" htmlFor="media-resolution">Resolution</label><select className="rb-select" id="media-resolution" value={resolution} onChange={e=>setResolution(e.target.value)} disabled={busy}><option value="">Model default</option>{(model.resolutions?.length?model.resolutions:["480p","720p","1080p"]).filter(r=>["480p","720p","1080p"].includes(r)).map(r=><option key={r}>{r}</option>)}</select></div>}</>}
        </div>:null}
        {kind==="video"&&<div className="rb-field"><label className="rb-label" htmlFor="media-reference">Reference image (optional; compatible models only)</label><input key={modelId} type="file" className="rb-input" id="media-reference" accept="image/png,image/jpeg,image/webp" disabled={busy} onChange={e=>setFile(e.target.files?.[0]??null)}/><p>Up to 5 MiB. Use a text-to-video model without an image, or an image-to-video model with a reference.</p></div>}
        {kind==="tts"&&<div className="media-options"><div className="rb-field"><label className="rb-label" htmlFor="media-voice">Voice ID</label><input className="rb-input" id="media-voice" required list="media-voices" value={voice} onChange={e=>setVoice(e.target.value)} disabled={busy} placeholder="Provider voice ID"/><datalist id="media-voices">{model?.voices.map(v=><option key={v} value={v}/>)}</datalist></div><div className="rb-field"><label className="rb-label" htmlFor="media-format">Format</label><select id="media-format" className="rb-select" value={format} onChange={e=>setFormat(e.target.value)} disabled={busy}>{(model?.formats?.length?model.formats:model?.model.startsWith("heygen/")?["pcm"]:["wav","mp3","flac","opus"]).filter(f=>["wav","mp3","pcm","flac","opus"].includes(f)).map(f=><option key={f}>{f}</option>)}</select></div></div>}
        {kind==="stt"&&<><div className="rb-field"><label className="rb-label" htmlFor="media-file">Audio recording (up to 10 MiB)</label><input type="file" key={modelId} id="media-file" className="rb-input" required accept=".wav,.mp3,.m4a,.flac,.ogg,.webm,.mp4,.aac,.mpeg" disabled={busy} onChange={e=>setFile(e.target.files?.[0]??null)}/></div><div className="rb-field"><label className="rb-label" htmlFor="media-language">Language code (optional)</label><input id="media-language" className="rb-input" maxLength={20} value={language} onChange={e=>setLanguage(e.target.value)} placeholder="Automatic, or en / hi" disabled={busy}/></div></>}
        {model&&needsConsent&&<label className="media-checkbox media-consent"><input type="checkbox" checked={consent} onChange={e=>setConsent(e.target.checked)} disabled={busy||!permitted}/> I understand this request may spend provider credits or incur charges.</label>}
        <div className="copy-row"><RawButton type="submit" variant="primary" disabled={busy||loading||pendingJob||!permitted||(freeOnly&&needsConsent)||(needsConsent&&!consent)||(kind==="stt"?!file:!prompt.trim())||(kind==="tts"&&!voice.trim())}>{busy?"Requesting…":mode.action}</RawButton>{busy&&<RawButton type="button" onClick={()=>ctrl.current?.abort()}>Stop request</RawButton>}</div>
        <p>One request, no automatic paid retries. Provider controls and quota still apply.</p>
      </form>
    </RawCard>
    <RawCard title="Result" subtitle="Preview and download generated media or transcribed text.">
      {error&&<div className="media-error" role="alert">{error}</div>}
      {busy&&<p role="status">Waiting for the provider. Video generation may take several minutes.</p>}
      {job&&<div className="media-job"><StatusChip label={job.status??"queued"} tone={job.status==="completed"?"ok":terminal.has(job.status??"")?"error":"blue"}/><label className="rb-label" htmlFor="media-job-id">Private job ID (save to resume polling)</label><input className="rb-input" id="media-job-id" readOnly value={job.id??""}/><RawButton disabled={polling||busy} onClick={()=>void checkJob(job.id??"")}>{polling?"Checking…":"Refresh job status"}</RawButton>{!terminal.has(job.status??"")&&<p>Automatic status checks every 15 seconds while this page stays open, up to 40 checks. Closing does not cancel the job.</p>}</div>}
      {previews.map((p,i)=><div className="media-result" key={p.url}>{p.type.startsWith("image/")?<img src={p.url} alt="Generated image"/>:p.type.startsWith("audio/")?<audio src={p.url} controls/>:<video src={p.url} controls preload="metadata"/>}<a className="rb-btn" href={p.url} download={p.remote?undefined:`muxvane-${i+1}.${p.extension}`} target={p.remote?"_blank":undefined} rel="noreferrer">Download / open {p.extension.toUpperCase()}</a></div>)}
      {transcript&&<div className="media-result"><pre className="media-transcript">{transcript}</pre><RawButton onClick={()=>void navigator.clipboard.writeText(transcript).catch(()=>setError("Clipboard unavailable. Copy the text manually."))}>Copy transcript</RawButton></div>}
      {!previews.length&&!transcript&&!job&&!busy&&<div className="media-empty"><span aria-hidden="true">{mode.icon}</span><p>Your result will appear here.</p></div>}
      {kind==="video"&&<details className="media-resume"><summary>Resume a previous OpenRouter video job</summary><label className="rb-label" htmlFor="media-resume">Private job ID</label><input className="rb-input" id="media-resume" value={resume} onChange={e=>setResume(e.target.value)}/><RawButton disabled={!resume.trim()||polling||busy} onClick={()=>{setPollCount(0);void checkJob(resume);}}>Check job</RawButton></details>}
    </RawCard>
    </div>
    {kind==="video"&&<RawCard title="Free and self-hosted video options"><p>Free hosted video generation is not guaranteed. Discover explicit free models when available, try public <a className="media-link" href="https://huggingface.co/spaces?q=wan" target="_blank" rel="noreferrer">Wan demos on Hugging Face</a> (quota and availability vary), or connect a private <a className="media-link" href="https://docs.nvidia.com/nim/visual-genai/latest/getting-started.html" target="_blank" rel="noreferrer">NVIDIA Visual GenAI NIM</a> in Community Lite. A suitable GPU host is required for self-hosting.</p></RawCard>}
  </div>;
}
