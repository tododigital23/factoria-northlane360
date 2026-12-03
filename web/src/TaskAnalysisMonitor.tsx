import {useEffect,useRef,useState} from "react";
import {useAuth0} from "./auth";
import {API_ROOT} from "./holdingApi";
import {ReportMarkdown} from "./ReportMarkdown";

type Run={id:string;state:string;report:string|null;error_code:string|null;started_at:string;finished_at:string|null;draft_from_title_only:boolean};
type Approval={id:string;worker_id:string;state:string;expires_at:string};
type Capability={organization_id:string;enabled:boolean;motor_enabled?:boolean;platform_ready?:boolean;freddy_draft?:boolean;reason?:string;detail?:string;capability?:string;source_scope?:string};

type Props={
 organizationId:string;taskId:string;
 workerId?:string|null;workerState?:string|null;taskStatus?:string;
 onTaskChanged?:()=>void;
};

 /** Monitoreo; el borrador arranca solo al asignar (sin pulsar Autorizar). */
export function TaskAnalysisMonitor({organizationId,taskId,workerId=null,workerState=null,taskStatus="pending",onTaskChanged}:Props){
 const {getAccessTokenSilently}=useAuth0();
 const [runs,setRuns]=useState<Run[]|null>(null);
 const [cap,setCap]=useState<Capability|null>(null);
 const [approval,setApproval]=useState<Approval|null>(null);
 const [error,setError]=useState("");
 const [status,setStatus]=useState("");
 const [busy,setBusy]=useState(false);
 const [autoNote,setAutoNote]=useState("");
 const rateRetry=useRef(false);
 const autoTried=useRef(false);
 const motorWasOff=useRef(false);
 const root=API_ROOT+"/v1/me/organizations/"+encodeURIComponent(organizationId);
 const taskBase=root+"/tasks/"+encodeURIComponent(taskId)+"/execution";
 const pending=taskStatus==="pending";
 const reopenable=taskStatus==="completed"||taskStatus==="failed";
 const assigned=!!workerId;
 const reasonLabel=(code:string|null)=>{
  if(code==="rate_limited")return "Límite de ritmo del modelo (espera unos segundos y reintenta).";
  if(code==="provider_error")return "El proveedor IA no respondió bien.";
  if(code==="invalid_response")return "Respuesta del modelo no válida.";
  if(code==="executor_disabled"||code==="internal_error")return "Motor o error interno.";
  return code?("Motivo: "+code):"";
 };

 async function token(write:boolean){
  return getAccessTokenSilently({authorizationParams:{
   audience:"https://api.eliot.internal",scope:write?"read:tasks create:tasks":"read:tasks"
  }});
 }

 async function refresh(opts?:{clearError?:boolean}){
  setBusy(true);
  if(opts?.clearError)setError("");
  try{
   const access=await token(false);
   const headers={Authorization:"Bearer "+access};
   const [rRuns,rCap,rAppr]=await Promise.all([
    fetch(taskBase+"/analysis-runs",{headers}),
    fetch(root+"/execution/analysis-capability",{headers}),
    fetch(taskBase+"/analysis-approvals",{headers}),
   ]);
   if(!rRuns.ok)throw Error("runs");
   const data:unknown=await rRuns.json();
   if(!Array.isArray(data))throw Error("bad");
   setRuns(data as Run[]);

   if(rCap.ok){
    const c:unknown=await rCap.json();
    if(c&&typeof c==="object"&&(c as Capability).organization_id===organizationId&&typeof (c as Capability).enabled==="boolean")
     setCap(c as Capability);
    else setCap(null);
   }else setCap(null);

   if(rAppr.ok){
    const list:unknown=await rAppr.json();
    const live=Array.isArray(list)?(list as Approval[]).find(a=>
     a&&a.state==="approved"&&(!workerId||a.worker_id===workerId)&&Date.parse(a.expires_at)>Date.now()):undefined;
    setApproval(live||null);
   }else setApproval(null);
  }catch{
   setError(prev=>prev||"No se pudo leer el estado del análisis.");
   setRuns(null);
  }
  finally{setBusy(false);}
 }

 useEffect(()=>{autoTried.current=false;rateRetry.current=false;motorWasOff.current=false;setError("");void refresh({clearError:true});},[organizationId,taskId,workerId]);

 // Si el motor estaba apagado y ahora está ON, vuelve a intentar el borrador solo.
 useEffect(()=>{
  if(cap?.enabled===false){motorWasOff.current=true;return;}
  if(cap?.enabled===true&&motorWasOff.current){
   motorWasOff.current=false;
   autoTried.current=false;
   rateRetry.current=false;
  }
 },[cap]);

 async function ensurePending(access:string){
  if(pending)return;
  if(!reopenable)throw Error("La tarea no está pending; no se puede generar un borrador nuevo.");
  const url=root+"/tasks/"+encodeURIComponent(taskId)+"/status";
  const resp=await fetch(url,{
   method:"POST",
   headers:{Authorization:"Bearer "+access,"Content-Type":"application/json"},
   body:JSON.stringify({action:"resume",reason:"Relanzar borrador tras schema/motor",request_key:crypto.randomUUID()})
  });
  if(!resp.ok)throw Error("No se pudo devolver la tarea a pendiente (HTTP "+resp.status+").");
  onTaskChanged?.();
 }

 async function generateNow(opts?:{force?:boolean}){
  if(busy||!workerId){
   setError(!workerId?"Asigna un responsable antes de generar el borrador.":"Espera a que termine la petición en curso.");
   return;
  }
  if(!pending&&!reopenable){
   setError("La tarea no está pending; no se puede generar un borrador nuevo.");
   return;
  }
  // inactive→idle lo hace authorize/assign en servidor; solo bloquea estados operativos.
  if(workerState&&workerState!=="idle"&&workerState!=="inactive"){
   setError("El responsable está en «"+workerState+"». Espera a que termine o déjalo idle en Trabajadores IA.");
   return;
  }
  if(cap!==null&&cap.enabled===false){
   setError(cap.detail||"Motor IA apagado o sin OpenAI. Actívalo en Gestionar empresa → Perfil (esta empresa).");
   return;
  }
  setBusy(true);setError("");setStatus("");
  try{
   const access=await token(true);
   if(!access)throw Error("No hay sesión para generar el borrador.");
   await ensurePending(access);
   // Siempre pedir autorización fresca (o reutilizar solo la vigente del servidor).
   // No confiar en approval en memoria tras un fallo de claim.
   let approvalId:string|undefined;
   {
    const key=crypto.randomUUID();
    const resp=await fetch(taskBase+"/analysis-approvals",{
     method:"POST",
     headers:{Authorization:"Bearer "+access,"Content-Type":"application/json"},
     body:JSON.stringify({worker_id:workerId,request_key:key})
    });
    if(!resp.ok){
     const again=await fetch(taskBase+"/analysis-approvals",{headers:{Authorization:"Bearer "+access}});
     const list:unknown=again.ok?await again.json():[];
     const live=Array.isArray(list)?(list as Approval[]).find(a=>
      a.state==="approved"&&a.worker_id===workerId&&Date.parse(a.expires_at)>Date.now()):undefined;
     if(!live){
      let detail="";
      try{const b:unknown=await resp.json();if(b&&typeof b==="object"&&typeof (b as {detail?:unknown}).detail==="string")detail=(b as {detail:string}).detail;}catch{/* */}
      throw Error(detail||("No se pudo autorizar (HTTP "+resp.status+"). Si el agente no está idle, actívalo en Trabajadores IA."));
     }
     approvalId=live.id;
    }else{
     const saved:unknown=await resp.json();
     if(!saved||typeof saved!=="object"||typeof (saved as {approval_id?:unknown}).approval_id!=="string")
      throw Error("Autorización sin confirmar");
     approvalId=(saved as {approval_id:string}).approval_id;
    }
   }

   const runKey=crypto.randomUUID();
   const res=await fetch(taskBase+"/analysis-runs",{
    method:"POST",
    headers:{Authorization:"Bearer "+access,"Content-Type":"application/json"},
    body:JSON.stringify({approval_id:approvalId,request_key:runKey})
   });
   if(!res.ok){
    setApproval(null);
    let detail="";
    try{const b:unknown=await res.json();if(b&&typeof b==="object"&&typeof (b as {detail?:unknown}).detail==="string")detail=(b as {detail:string}).detail;}catch{/* */}
    if(detail==="Analysis claim unavailable"){
     detail="No se pudo reservar el borrador. Comprueba que el agente esté idle y reintenta.";
    }
    if(res.status===503){
     throw Error(detail||"Motor IA apagado o sin OpenAI en la plataforma. Actívalo en Gestionar empresa → Perfil → Motor IA (esta empresa).");
    }
    throw Error(detail||("No se generó el borrador (HTTP "+res.status+")."));
   }
   const answer:unknown=await res.json();
   if(!answer||typeof answer!=="object")throw Error("Respuesta inválida");
   const a=answer as {status:string;report?:string|null};
   setStatus(a.status==="completed"
    ?"Borrador YA hecho. «pending» solo significa que puedes revisarlo; no es que falte trabajo del agente."
    :a.status==="failed"
     ?"El intento falló y quedó registrado. Mira el motivo abajo o pulsa Reintentar."
     :"Ejecución registrada. Si no ves el informe, pulsa Actualizar.");
   if(a.status==="completed")setAutoNote("");
   setApproval(null);
   // No borrar el mensaje de estado al refrescar.
   await refresh({clearError:false});
  }catch(err){
   setApproval(null);
   setError(err instanceof Error?err.message:"No se pudo generar el borrador.");
  }finally{setBusy(false);}
 }

 useEffect(()=>{
  if(autoTried.current||busy||!assigned||!pending||!workerId)return;
  if(runs===null)return;
  if(runs.some(r=>r.state==="completed"||r.state==="running"||r.state==="failed"))return;
  if(cap!==null&&cap.enabled===false)return;
  autoTried.current=true;
  setAutoNote("Arrancando borrador automáticamente…");
  void generateNow().then(()=>setAutoNote(""));
  // eslint-disable-next-line react-hooks/exhaustive-deps
 },[runs,cap,assigned,pending,workerId,busy]);

 useEffect(()=>{
  if(!runs)return;
  if(runs.some(r=>r.state==="completed")){
   setAutoNote("");
   return;
  }
  if(rateRetry.current||busy||!assigned||!pending||!workerId)return;
  const hit=runs.find(r=>r.state==="failed"&&r.error_code==="rate_limited");
  if(!hit||runs.some(r=>r.state==="running"))return;
  rateRetry.current=true;
  setAutoNote("Tope de ritmo: reintento automático en 20 s…");
  const t=window.setTimeout(()=>{
   setAutoNote("Reintentando borrador…");
   void generateNow().then(()=>setAutoNote(""));
  },20000);
  return ()=>window.clearTimeout(t);
  // eslint-disable-next-line react-hooks/exhaustive-deps
 },[runs,assigned,pending,workerId,busy]);

 const hasDraft=!!runs?.some(r=>r.state==="completed"&&!!r.report);
 const motorOff=cap!==null&&cap.enabled===false;
 const motorHint=cap&&cap.enabled===false
  ?(cap.detail
   ||(cap.reason==="platform_openai_missing"
    ?"Aviso: el Motor IA de la empresa está bien, pero falta OpenAI en la plataforma (Railway)."
    :cap.reason==="motor_off"
     ?"Aviso: Motor IA apagado en esta empresa. Actívalo en Gestionar empresa → Perfil (esta empresa, no otra)."
     :"Aviso: el motor IA no está listo. Revisa el perfil de esta empresa y OpenAI en Railway."))
  :"";
 const canRun=assigned&&(pending||reopenable);
 const showFirst=canRun&&!hasDraft;
 const showRelaunch=canRun&&!!hasDraft;
 const visibleRuns=(!runs)?null:hasDraft
  ?runs.filter(r=>r.state==="completed"&&!!r.report)
  :runs;
 const hiddenFails=hasDraft? (runs?.filter(r=>r.state==="failed").length||0):0;

 return <section className="task-analysis-monitor">
  <div className="analysis-run-heading"><strong>Progreso del encargo</strong><span>Automático</span></div>
  {busy&&runs===null&&<p>Cargando…</p>}
  {!hasDraft&&autoNote&&<p role="status">{autoNote}</p>}
  {error&&<p role="alert">{error}</p>}
  {status&&<p role="status">{status}</p>}
  {motorOff&&motorHint&&<p role="status">{motorHint}</p>}
  {workerState&&workerState!=="idle"&&canRun&&<p role="status">El responsable está en estado «{workerState}». Si el arranque automático falla, déjalo en idle en Trabajadores IA.</p>}
  {runs&&runs.length===0&&!busy&&!autoNote&&!error&&<p role="status">Sin borrador aún. Pulsa «Reintentar borrador» para generarlo ahora.</p>}
  {showFirst&&<p>
   <button type="button" className="office-primary" disabled={busy||motorOff} onClick={()=>{autoTried.current=true;void generateNow();}}
    style={{display:"inline-block",marginTop:8,padding:"10px 16px",fontWeight:600}}>
    {busy?"Generando…":"Reintentar borrador →"}
   </button>
  </p>}
  {showRelaunch&&<p>
   <button type="button" className="office-primary" disabled={busy||motorOff} onClick={()=>{autoTried.current=true;void generateNow({force:true});}}
    style={{display:"inline-block",marginTop:8,padding:"10px 16px",fontWeight:600}}>
    {busy?"Generando…":(reopenable?"Volver a lanzar borrador →":"Generar borrador nuevo →")}
   </button>
  </p>}
  {!assigned&&(pending||reopenable)&&<p role="status">Asigna un responsable (Programador IA); el borrador arrancará solo.</p>}
  {visibleRuns&&visibleRuns.map(r=><article key={r.id} className="task-analysis-run">
   <div className="analysis-run-meta"><strong>{r.state}</strong><span>{new Date(r.started_at).toLocaleString("es-ES")}</span></div>
   {r.report&&<ReportMarkdown content={r.report}/>}
   {r.error_code&&<p>{reasonLabel(r.error_code)}</p>}
   {r.state==="completed"&&
    <p role="status">Borrador listo. Puedes <strong>Volver a lanzar</strong>, <strong>Volver a pendiente</strong> o <strong>Cancelar</strong> la tarea abajo.</p>}
  {r.state==="completed"&&r.report&&r.report.includes("datos reales de la base")&&
    <p role="status">Si aún no se aplicó nada: Operación tienda o Telegram «mejora» → «sí» (hace falta ELIOT_COMPANY_DB_WRITES=on).</p>}
  </article>)}
  {hiddenFails>0&&<p role="status">Hubo {hiddenFails} intento{hiddenFails===1?"":"s"} fallido{hiddenFails===1?"":"s"} antes (p. ej. tope de ritmo); el borrador actual es el válido.</p>}
  <button type="button" className="button-outline" disabled={busy} onClick={()=>void refresh({clearError:false})}>{busy?"Actualizando…":"Actualizar"}</button>
 </section>;
}
