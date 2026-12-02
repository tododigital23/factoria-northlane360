import {Camera,Vector3} from 'three';

/** Medidas del recorte frontal (freddy-views/*.png = 384×440). */
export const FREDDY_ATLAS={width:384,height:440,cellWidth:384,cropHeight:440,rowTop:0};
export const FREDDY_PLANE={width:3.05,height:3.5};
const FREDDY_VIEWS=['/freddy-views/front.png','/freddy-views/left.png','/freddy-views/back.png','/freddy-views/right.png'] as const;

/** Cuatro vistas reales (90°). El PNG de referencia ya no es un atlas de 8 celdas. */
export function freddyViewSrc(angle:number){
 const q=((Math.round(angle/(Math.PI/2))%4)+4)%4;
 return FREDDY_VIEWS[q];
}

/** Compat: un solo encuadre (la imagen completa). */
export function freddyFrame(_angle:number){
 return {x:0,y:0};
}

/** Project the same upright world-space plane used by WebGL into SVG pixels. */
export function freddySoftwareSize(camera:Camera,center:Vector3,viewport:{width:number;height:number}){
 camera.updateMatrixWorld();
 const depth=-center.clone().applyMatrix4(camera.matrixWorldInverse).z;
 if(depth<=0)return {width:0,height:0};
 const position=camera.getWorldPosition(new Vector3());
 const angle=Math.atan2(position.x-center.x,position.z-center.z);
 const right=new Vector3(Math.cos(angle),0,-Math.sin(angle)).multiplyScalar(FREDDY_PLANE.width/2);
 const left=center.clone().sub(right).project(camera),r=center.clone().add(right).project(camera);
 const top=center.clone().add(new Vector3(0,FREDDY_PLANE.height/2,0)).project(camera);
 const bottom=center.clone().sub(new Vector3(0,FREDDY_PLANE.height/2,0)).project(camera);
 return {width:Math.abs(r.x-left.x)*viewport.width/2,height:Math.abs(top.y-bottom.y)*viewport.height/2};
}
