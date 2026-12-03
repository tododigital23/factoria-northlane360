/** Selector multiempresa reutilizable (Oficina / Tareas / Agentes / …). */
type Company={id:string;name:string;role:string};
type Props={
 companies:Company[];
 selectedCompany:string;
 onSelect:(id:string)=>void;
 onRefresh?:()=>void;
 refreshing?:boolean;
};
export function CompanyPicker({companies,selectedCompany,onSelect,onRefresh,refreshing}:Props){
 return <label className="assignment-picker company-picker">Empresa
  <select value={selectedCompany} disabled={!!refreshing} onChange={e=>onSelect(e.target.value)}>
   <option value="">Selecciona una empresa</option>
   {companies.map(c=><option key={c.id} value={c.id}>{c.name}{c.role==="owner"?"":" · solo consulta"}</option>)}
  </select>
  {onRefresh&&<button type="button" className="button-outline" disabled={!!refreshing} onClick={onRefresh}>
   {refreshing?"Actualizando…":"Actualizar empresas"}
  </button>}
 </label>;
}
