/** Marca visible de Administrador 360. Sobrescribible en build con VITE_APP_*. */
const env=(k:keyof ImportMetaEnv)=>String(import.meta.env[k]??"").trim();

export const APP_NAME=env("VITE_APP_NAME")||"Administrador 360";
/** Primera palabra del logo (sidebar / intro). */
export const APP_MARK=env("VITE_APP_MARK")||"Administrador";
/** Acento del logo (p. ej. 360). */
export const APP_MARK_ACCENT=env("VITE_APP_MARK_ACCENT")||"360";
export const APP_TAGLINE=env("VITE_APP_TAGLINE")||"Tu centro de mando";
export const APP_EYEBROW=env("VITE_APP_EYEBROW")||"PLATAFORMA MULTIEMPRESA";
export const APP_WELCOME=env("VITE_APP_WELCOME")||"Bienvenido al Centro de Mando";
export const APP_FOOTER=env("VITE_APP_FOOTER")||APP_NAME;
/** development | production — en production se oculta el banner de demo. */
export const APP_ENV=(env("VITE_APP_ENV")||"development").toLowerCase();
export const isProd=APP_ENV==="production";
export const APP_STAGE=APP_NAME.toUpperCase();
