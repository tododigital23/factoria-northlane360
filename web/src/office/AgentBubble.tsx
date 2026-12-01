import {NEED_LABEL} from "./officeModel";
import type {Agent} from "./officeModel";
import {AgentAvatar} from "./TeamSidebar";

type Props={agent:Agent;/** Activar («contratar») a un agente inactivo. */ onActivate?:()=>void;activating?:boolean;canRequest:boolean;requestsAvailable:boolean;onRequest:()=>void;onChat:()=>void;onOpenModule:()=>void;onSeeNeed:()=>void;onCreate:()=>void;onClose:()=>void};
/** Lo que «dice» el agente al acercarte a su mesa: una frase sobre su trabajo real, sin inventar nada. */
export function bubbleLine(a:Agent):string{
 if(a.ghost)return "Este puesto está libre. "+a.step+".";
 if(a.needs.length){
  const n=a.needs[0];
  if(a.needs.length===1&&n.kind==="review")
   return "Borrador listo de «"+n.title+"». El análisis ya está hecho; ábrelo en Tareas cuando quieras (pending = por revisar, no es un fallo).";
  if(a.needs.length===1)return "Te necesito para seguir con «"+n.title+"».";
  return "Tengo "+a.needs.length+" cosas: alguna revisión de borrador o atención tuya.";
 }
 if(a.status==="working")return "Estoy con «"+a.headline+"». "+a.step+".";
 if(a.status==="inactive")return "Estoy en la Oficina de Empleo, esperando a que me actives. En cuanto lo hagas, voy a mi mesa y puedo recibir trabajo.";
 if(a.status==="waiting"&&(a.phase==="awaiting_review"||a.phase==="attention"))return "Tengo «"+a.headline+"» listo: "+a.step+".";
 if(a.status==="waiting")return "Tengo «"+a.headline+"» asignado. Ábrelo en Tareas: ahí se ve el borrador o el análisis.";
 return "Hola. Estoy libre: ¿qué necesitas?";
}
/** Bocadillo que sale del agente al pulsar su mesa: como si hablaras con él, con las acciones a mano. */
export function AgentBubble({agent:a,onActivate,activating,canRequest,requestsAvailable,onRequest,onChat,onOpenModule,onSeeNeed,onCreate,onClose}:Props){
 const hasAssignedWork=a.status==="waiting"||a.status==="working"||a.needs.length>0;
 return <div className={"agent-bubble"+(a.ghost?" ghost":"")} role="dialog" aria-label={(a.ghost?"Puesto libre: ":"Hablando con ")+a.name}>
  <button type="button" className="bubble-close" aria-label="Cerrar y volver a toda la oficina" onClick={onClose}>×</button>
  <header><AgentAvatar agent={{...a,needs:[]}} size={40}/><div><strong>{a.person??a.name}</strong><small>{a.ghost?a.departmentName:a.person?a.name:(a.specialty||a.departmentName)}</small></div></header>
  <p className="bubble-say">{bubbleLine(a)}</p>
  {a.needs.length>0&&<ul className="bubble-needs" aria-label={"Lo que "+a.name+" necesita de ti"}>{a.needs.slice(0,2).map(n=><li key={n.id}><span><strong>{n.title}</strong><small>{NEED_LABEL[n.kind]}</small></span><button type="button" className="office-secondary" onClick={onSeeNeed}>Ver</button></li>)}
   {a.needs.length>2&&<li className="more">y {a.needs.length-2} más en «Te toca»</li>}</ul>}
  {a.ghost?<div className="bubble-actions"><button type="button" className="office-primary" disabled={!canRequest} onClick={onCreate}>Añadirlo en el Campus →</button></div>:
  <div className="bubble-actions">
   {a.status==="inactive"&&onActivate&&<button type="button" className="office-primary bubble-hire" disabled={!canRequest||activating} onClick={onActivate}>{activating?"Activando…":"✅ Activar agente"}</button>}
   {hasAssignedWork
    ?<button type="button" className="office-primary" onClick={onOpenModule}>Seguir en Tareas ↗</button>
    :<button type="button" className="office-primary" disabled={!requestsAvailable||!canRequest} onClick={onRequest}>Pedir una tarea →</button>}
   {hasAssignedWork&&<button type="button" className="office-secondary" disabled={!requestsAvailable||!canRequest} onClick={onRequest}>Otra tarea</button>}
   <button type="button" className="office-secondary" onClick={onChat}>💬 Hablar</button>
   {!hasAssignedWork&&<button type="button" className="office-secondary" onClick={onOpenModule}>Ir a Tareas ↗</button>}
  </div>}
 </div>;
}
