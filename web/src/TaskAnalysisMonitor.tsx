import {useEffect,useState} from "react";
import {useAuth0} from "./auth";
import {API_ROOT} from "./holdingApi";
import {ReportMarkdown} from "./ReportMarkdown";

type Run={id:string;state:string;report:string|null;error_code:string|null;started_at:string;finished_at:string|null;draft_from_title_only:boolean};
type Approval={id:string;worker_id:string;state:string;expires_at:string};
type Capability={organization_id:string;enabled:boolean;capability?:string;source_scope?:string};

type Props={
 organizationId:string;taskId:string;
 workerId?:string|null;workerState?:string|null;taskStatus?:string;
};

/** Monitoreo + botón siempre visible para generar el borrador. */
export function TaskAnalysisMonitor({organizationId,taskId,workerId=null,workerState=null,taskStatus="pending"}:Props){
 const {getAccessTokenSilently}=useAuth0();
 const [runs,setRuns]=useState<Run[]|null>(null);
 const [cap,setCap]=useState<Capability|null>(null);
 const [approval,setApproval]=useState<Approval|null>(null);
 const [error,setError]=useState("");
 const [status,setStatus]=useState("");
 const [busy,setBusy]=useState(false);
 const root=API_ROOT+"/v1/me/organizations/"+encodeURIComponent(organizationId);
 const taskBase=root+"/tasks/"+encodeURIComponent(taskId)+"/execution";
 const pending=taskStatus==="pending";
 const assigned=!!workerId;

 async function token(write:boolean){
  return getAccessTokenSilently({authorizationParams:{
   audience:"https://api.eliot.internal",scope:write?"read:tasks create:tasks":"read:tasks"
  }});
 }

 async function refresh(){
  setBusy(true);setError("");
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
  }catch{setError("No se pudo leer el estado del análisis.");setRuns(null);}
  finally{setBusy(false);}
 }

 useEffect(()=>{void refresh();},[organizationId,taskId,workerId]);

 async function generateNow(){
  if(busy||!workerId){
   setError(!workerId?"Asigna un responsable antes de generar el borrador.":"Espera a que termine la petición en curso.");
   return;
  }
  if(!pending){
   setError("La tarea no está pending; no se puede generar un borrador nuevo.");
   return;
  }
  setBusy(true);setError("");setStatus("");
  try{
   const access=await token(true);
   let approvalId=approval?.id;
   if(!approvalId){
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
   if(res.status===503){
    throw Error("Motor IA apagado o no configurado para esta empresa (Railway: ELIOT_ANALYSIS_EXECUTOR_ENABLED=true, OPENAI_API_KEY, ELIOT_OPENAI_ALLOWED_ORGANIZATIONS con el UUID de la empresa).");
   }
   if(!res.ok){
    let detail="";
    try{const b:unknown=await res.json();if(b&&typeof b==="object"&&typeof (b as {detail?:unknown}).detail==="string")detail=(b as {detail:string}).detail;}catch{/* */}
    throw Error(detail||("No se generó el borrador (HTTP "+res.status+")."));
   }
   const answer:unknown=await res.json();
   if(!answer||typeof answer!=="object")throw Error("Respuesta inválida");
   const a=answer as {status:string};
   setStatus(a.status==="completed"
    ?"Borrador generado. La tarea sigue pending para que lo revises."
    :a.status==="failed"
     ?"El intento falló y quedó registrado. Mira el motivo abajo."
     :"Ejecución registrada. Actualiza para ver el resultado.");
   setApproval(null);
   await refresh();
  }catch(err){
   setError(err instanceof Error?err.message:"No se pudo generar el borrador.");
  }finally{setBusy(false);}
 }

 const hasDraft=!!runs?.some(r=>r.state==="completed"&&!!r.report);
 const motorOff=cap!==null&&cap.enabled===false;
 // Siempre mostrar el botón si hay responsable y no hay borrador: el API dirá el motivo si falla.
 const showGenerate=assigned&&pending&&!hasDraft;

 return <section className="task-analysis-monitor">
  <div className="analysis-run-heading"><strong>Progreso del encargo</strong><span>Monitoreo</span></div>
  {busy&&runs===null&&<p>Cargando…</p>}
  {error&&<p role="alert">{error}</p>}
  {status&&<p role="status">{status}</p>}
  {motorOff&&<p role="status">Aviso: el motor IA figura deshabilitado para esta empresa. Puedes pulsar el botón; si falla, revisa Railway (ejecutor + OpenAI + allowlist).</p>}
  {workerState&&workerState!=="idle"&&showGenerate&&<p role="status">El responsable está en estado «{workerState}». Si falla la autorización, déjalo en idle (disponible) en Trabajadores IA.</p>}
  {runs&&runs.length===0&&<p role="status">Aún no hay borrador.</p>}
  {showGenerate&&<p>
   <button type="button" className="office-primary" disabled={busy} onClick={()=>void generateNow()}
    style={{display:"inline-block",marginTop:8,padding:"10px 16px",fontWeight:600}}>
    {busy?"Generando…":(approval?"Generar borrador ahora →":"Autorizar y generar borrador →")}
   </button>
  </p>}
  {!assigned&&pending&&<p role="status">Asigna un responsable (Programador IA) para poder generar el borrador.</p>}
  {runs&&runs.map(r=><article key={r.id} className="task-analysis-run">
   <div className="analysis-run-meta"><strong>{r.state}</strong><span>{new Date(r.started_at).toLocaleString("es-ES")}</span></div>
   {r.report&&<ReportMarkdown content={r.report}/>}
   {r.error_code&&<p>Motivo: {r.error_code}</p>}
   {r.state==="completed"&&r.report&&r.report.includes("datos reales de la base")&&
    <p role="status">Siguiente paso: esto es diagnóstico. Para <strong>aplicar</strong> cambios en la tienda ve a Operación tienda o escribe «mejora» en Telegram y confirma con «sí» (hace falta ELIOT_COMPANY_DB_WRITES=on).</p>}
  </article>)}
  <button type="button" className="button-outline" disabled={busy} onClick={()=>void refresh()}>{busy?"Actualizando…":"Actualizar"}</button>
 </section>;
}
