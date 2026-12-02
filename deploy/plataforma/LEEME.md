# Railway — qué pulsar en railway.com/new

En esa pantalla **no elijas Docker Image**. Eso pide una imagen ya publicada (nginx, postgres…), no este proyecto.

## Orden

### 1. GitHub Repository
Elige el repo `tododigital23/factoria-northlane360` (no Docker Image).
Ese primer servicio es el **API**. Si el build dice «Railpack failed», Settings → Build → Builder = Dockerfile, o espera al `Dockerfile` de la raíz.

### 1b. Empty Project (alternativa)
Abre el proyecto vacío. Ahí montas las tres piezas.

### 2. Database
En el proyecto: **+ Create** → **Database** → **PostgreSQL**.
Railway crea `DATABASE_URL`. No toques la base de tus tiendas: esta es solo la de La Factoría.

### 3. API
**+ Create** → **GitHub Repository** (el código tiene que estar en GitHub).

- Root directory: `servidor`
- Dockerfile: se detecta solo
- Variables (Variables → el servicio api):

```
ELIOT_ENABLE_ORGANIZATIONS_API=true
ELIOT_DB_STRICT_ACCOUNTS=off
ELIOT_AUTO_PROVISION_USER=on
DATABASE_URL=${{Postgres.DATABASE_URL}}
ELIOT_FRONTEND_ORIGINS=https://TU-WEB.up.railway.app
ELIOT_FRONTEND_ORIGIN=https://TU-WEB.up.railway.app
ELIOT_OIDC_JWKS_URL=https://tu-tenant.eu.auth0.com/.well-known/jwks.json
ELIOT_OIDC_ISSUER=https://tu-tenant.eu.auth0.com/
ELIOT_OIDC_AUDIENCE=https://api.eliot.internal
```

Al arrancar corre `ops/start.sh`: instala el esquema y levanta el API. Generate Domain en el servicio api.

Si el log dice `KeyError: 'PGHOST'` o `falta DATABASE_URL`: el Postgres está en el proyecto pero **no está enganchado** al API. Servicio de la API → **Variables** → New Variable → **Add a variable reference** → Postgres → `DATABASE_URL` → Redeploy.

### 4. Web (Administrador 360)
**+ Create** → **GitHub Repository** otra vez, mismo repo.

- Root directory: `web`
- Variables de **build** (Railway las inyecta en el Dockerfile):

```
VITE_API_ROOT=https://TU-API.up.railway.app
VITE_AUTH0_DOMAIN=tu-tenant.eu.auth0.com
VITE_AUTH0_CLIENT_ID=…
VITE_AUTH0_AUDIENCE=https://api.eliot.internal
VITE_APP_ENV=production
VITE_APP_NAME=Administrador 360
```

Generate Domain. Copia esa URL a `ELIOT_FRONTEND_ORIGINS` / `ELIOT_FRONTEND_ORIGIN` del API y redespliega el API una vez.

### 5. Auth0 (SPA)
En Auth0 → Applications → tu app tipo **Single Page Application**:

| Campo | Valor |
| --- | --- |
| Allowed Callback URLs | `https://TU-WEB/` |
| Allowed Logout URLs | `https://TU-WEB/` |
| Allowed Web Origins | `https://TU-WEB` |
| Allowed Origins (CORS) | `https://TU-WEB` |

API Identifier (Audience) = `https://api.eliot.internal` (el mismo en web `VITE_AUTH0_AUDIENCE` y API `ELIOT_OIDC_AUDIENCE`).
Scopes usados: `openid profile email offline_access read:tasks create:tasks`.

Dominio propio (opcional): en Railway → web → Settings → Networking → Custom Domain; luego actualiza Auth0 y `ELIOT_FRONTEND_ORIGINS`.

Lista completa: `deploy/env.railway.example` y `web/.env.example`.

## Si aún no tienes el código en GitHub

Railway no puede construir desde tu disco con «Docker Image». Sube el repo a GitHub y en el paso 3 elige **GitHub Repository**.

## Tus tiendas

Siguen en su hosting. Cuando La Factoría esté en marcha, cada una se engancha con el conector o con su MySQL (`ELIOT_PORTAL_FEEDS`). No las des de alta como Database en Railway.
