/// <reference types="vite/client" />
interface ImportMetaEnv {
  readonly VITE_AUTH0_DOMAIN?: string
  readonly VITE_AUTH0_CLIENT_ID?: string
  readonly VITE_AUTH0_AUDIENCE?: string
  readonly VITE_API_ROOT?: string
  readonly VITE_APP_NAME?: string
  readonly VITE_APP_MARK?: string
  readonly VITE_APP_MARK_ACCENT?: string
  readonly VITE_APP_TAGLINE?: string
  readonly VITE_APP_EYEBROW?: string
  readonly VITE_APP_WELCOME?: string
  readonly VITE_APP_FOOTER?: string
  readonly VITE_APP_ENV?: string
}
interface ImportMeta {
  readonly env: ImportMetaEnv
}
