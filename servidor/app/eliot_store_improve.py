"""Mejora continua de tienda a medida: propone cambios y solo aplica con «sí».

Acciones allowlisted: settings_set, ftp_patch, tarea_mejora.
Se activa con ELIOT_STORE_IMPROVE=on (propuestas diarias) y ELIOT_COMPANY_DB_WRITES=on (ejecutar).
"""
from __future__ import annotations

import os
import re
from uuid import UUID, uuid4

SETTINGS_KEY = re.compile(r"^[a-z][a-z0-9_]{1,40}$")
SETTINGS_DENY = re.compile(
    r"(password|secret|token|api_key|apikey|private|credential|salt|cipher|ssh)",
    re.I,
)
# Claves típicamente seguras de feature flags / copy (no secretos).
SETTINGS_ALLOW = frozenset({
    "maintenance_mode", "chat_enabled", "chat_auto_reply", "show_announcements",
    "referral_enabled", "coupons_enabled", "store_notice", "store_notice_enabled",
    "support_hours", "auto_renew_hint", "checkout_message", "home_banner",
})


def improve_enabled() -> bool:
    return os.getenv("ELIOT_STORE_IMPROVE") != "off"


YES = frozenset({"si", "sí", "yes", "ok", "vale", "de acuerdo", "adelante", "confirma", "confirmo"})


def arm_proposal(notifier, org: str, company: str, feed: dict, proposal: dict) -> str:
    """Deja una propuesta pendiente de «sí» en el notifier (sin IA)."""
    from app import eliot_company_db as company_db
    payload = {
        "accion": proposal["accion"],
        **{k: v for k, v in (proposal.get("datos") or {}).items() if isinstance(k, str)},
        "modo": "previa",
    }
    preview = company_db.act(feed, payload)
    if not preview or not preview.get("ok"):
        return (preview or {}).get("resumen") or "No he podido preparar la mejora."
    datos = proposal.get("datos") if isinstance(proposal.get("datos"), dict) else {}
    before = None
    if proposal.get("accion") == "settings_set":
        before = read_setting_value(feed, str(datos.get("clave") or datos.get("key") or ""))
    notifier.improve_pending = {
        "feed": feed,
        "payload": {k: v for k, v in payload.items() if k != "modo"},
        "resumen": preview["resumen"],
        "why": (proposal.get("resumen") or "").strip(),
        "company": company,
        "org": org,
        "before": before,
        "until": __import__("time").time() + 120,
    }
    live = proposal.get("accion") in ("settings_set", "ftp_patch")
    why = (proposal.get("resumen") or "").strip()
    mark = "⚡ Cambio en la tienda" if live else "📋 Seguimiento"
    body = preview["resumen"]
    if why and why not in body:
        body = f"{why}\n\n{body}"
    tip = (
        "Esto SÍ modifica la tienda (settings o fichero). Responde sí para aplicar."
        if live else
        "Esto registra seguimiento; no cambia settings/FTP todavía."
    )
    return (
        f"🔧 {mark} · {company}\n\n{body}\n\n{tip}\n"
        f"¿Lo hago? Responde sí. (caduca en 2 minutos; otra cosa cancela)"
    )


def confirm_pending(notifier, text: str) -> str | None:
    """Si hay improve_pending, resuelve «sí» / caducidad / cancelación."""
    p = getattr(notifier, "improve_pending", None)
    if not p:
        return None
    import time
    from app import eliot_company_db as company_db
    from app import eliot_notifier as nt
    said = re.sub(r"[^a-z ]", "", nt._plain(text)).strip()
    now = time.time()
    if now > p["until"]:
        notifier.improve_pending = None
        return "La propuesta de mejora ha caducado. No he hecho nada; escribe «mejora» otra vez." if said in YES else None
    if said not in YES:
        notifier.improve_pending = None
        return None  # cancel and fall through
    result = company_db.act(p["feed"], {**p["payload"], "modo": "ejecutar"})
    notifier.improve_pending = None
    if not result:
        return "No he recibido confirmación de la empresa. No doy la mejora por hecha."
    if result.get("ok") and result.get("hecho"):
        pl = p.get("payload") if isinstance(p.get("payload"), dict) else {}
        company = str(p.get("company") or "Tienda")
        note = format_applied_report(
            company=company,
            payload=pl,
            result=result,
            why=str(p.get("why") or ""),
            before=p.get("before"),
            feed=p.get("feed") if isinstance(p.get("feed"), dict) else None,
        )
        # Auditoría en eliot_mejora_log también para settings/FTP.
        try:
            log_applied_change(p.get("feed") if isinstance(p.get("feed"), dict) else {}, pl, result)
        except Exception as exc:
            print("store_improve: audit log FALLÓ:", type(exc).__name__, flush=True)
        # Oficina: settings/FTP ya están hechos → registro completed (sin «Te necesita»).
        # tarea_mejora → borrador automático para revisar.
        org = p.get("org")
        titulo, detalle = _office_title_from_payload(pl)
        if org:
            try:
                from app import eliot_office_spawn as spawn
                accion = pl.get("accion")
                if accion in ("settings_set", "ftp_patch"):
                    closed = spawn.close_applied_pending_reviews(org)
                    started = spawn.record_applied_complete(org, str(titulo)[:160], str(detalle)[:200])
                    if started.get("task_id"):
                        note += (
                            f"\n\nOficina: cambio anotado como hecho (tarea {started.get('task_id')}). "
                            "No hace falta revisar borrador."
                        )
                        if closed:
                            note += f" Además cerré {closed} revisión(es) antigua(s) de settings/FTP."
                    else:
                        note += f"\n\nOficina: no pude anotar el cambio ({started.get('reason')})."
                else:
                    started = spawn.spawn_and_start(org, str(titulo)[:160], str(detalle)[:200])
                    if started.get("execution_started"):
                        note += f"\n\nOficina: encargo arrancado (tarea {started.get('task_id')}, {started.get('run_status')})."
                    elif started.get("task_id"):
                        note += f"\n\nOficina: tarea {started.get('task_id')} creada; borrador no arrancó ({started.get('reason')}). Revisa Tareas."
                    else:
                        note += f"\n\nOficina: no pude crear el encargo ({started.get('reason')})."
            except Exception as exc:
                print("store_improve: spawn oficina FALLÓ:", type(exc).__name__, flush=True)
                note += "\n\nOficina: no pude sincronizar el encargo automático."
        return note
    return "⚠️ No se ha hecho. " + result.get("resumen", "")


def pick_and_arm(notifier) -> str:
    """Elige la primera empresa con feed custom/acciones y arma una propuesta."""
    from app import eliot_notifier as nt
    try:
        notifier.refresh(max_age=30)
    except Exception:
        pass
    with notifier.lock:
        last = dict(notifier.last)
    for org, company, feed in nt.companies():
        if feed.get("kind") != "database":
            continue
        if not (feed.get("actions") or {}):
            continue
        entry = last.get(org) or last.get(str(org))
        summary = (entry or {}).get("summary") if entry else None
        proposals = draft_proposals(summary, company, feed=feed)
        if not proposals:
            continue
        return arm_proposal(notifier, str(org), company, feed, proposals[0])
    return (
        "No hay mejoras aplicables ahora: falta ELIOT_COMPANY_DB_WRITES=on, "
        "perfil custom con acciones, o empresas conectadas. Revisa Hosting y bases."
    )


def writes_enabled() -> bool:
    return os.getenv("ELIOT_COMPANY_DB_WRITES") == "on"


def custom_improve_actions(db_url: str | None = None) -> dict:
    """Catálogo de acciones para feed custom (previa estática; la ejecución valida params)."""
    if not writes_enabled():
        return {}
    return {
        "settings_set": {
            "kind": "settings_set",
            "previa": "Cambiar una clave de settings de la tienda (solo flags permitidos, sin secretos).",
        },
        "ftp_patch": {
            "kind": "ftp_patch",
            "previa": "Sustituir un fichero de la tienda por FTP (.php/.js/.css/.html/.md) con copia .bak previa.",
        },
        "tarea_mejora": {
            "kind": "tarea_mejora",
            "previa": "Registrar una tarea de mejora en el log de la tienda para seguimiento.",
        },
    }


def settings_key_ok(key: str) -> bool:
    if not isinstance(key, str) or not SETTINGS_KEY.fullmatch(key):
        return False
    if SETTINGS_DENY.search(key):
        return False
    return key in SETTINGS_ALLOW or key.startswith("feature_") or key.startswith("ui_")


def _office_title_from_payload(pl: dict) -> tuple[str, str]:
    accion = pl.get("accion")
    if accion == "settings_set":
        clave = str(pl.get("clave") or pl.get("key") or "setting")[:60]
        valor = str(pl.get("valor") or pl.get("value") or "")[:80]
        return f"Aplicado settings {clave}", valor
    if accion == "ftp_patch":
        ruta = str(pl.get("ruta") or pl.get("path") or "fichero")[:100]
        return f"Parche FTP {ruta}", "Plantilla/aviso actualizado en hosting"
    titulo = pl.get("titulo") or "Mejora de tienda"
    detalle = pl.get("detalle") or ""
    return str(titulo)[:160], str(detalle)[:200]


def format_applied_report(
    *,
    company: str,
    payload: dict,
    result: dict,
    why: str = "",
    before=None,
    feed: dict | None = None,
) -> str:
    """Mensaje Telegram: qué se ha tocado y qué mejora aporta."""
    accion = payload.get("accion")
    lines = [f"✅ Mejora aplicada · {company}"]
    if why:
        lines.append("")
        lines.append("Motivo:")
        lines.append(why[:400])
    lines.append("")
    lines.append("Qué he tocado:")
    if accion == "settings_set":
        clave = str(payload.get("clave") or payload.get("key") or "?")
        valor = str(payload.get("valor") or payload.get("value") or "")
        after = read_setting_value(feed, clave) if feed else valor
        if after is None:
            after = valor
        prev = "∅" if before in (None, "") else str(before)[:120]
        lines.append(f"• Settings «{clave}»")
        lines.append(f"  Antes: {prev}")
        lines.append(f"  Ahora: {str(after)[:200]}")
        lines.append("")
        lines.append("Qué ha mejorado:")
        lines.append(_settings_benefit(clave, str(after)[:200]))
    elif accion == "ftp_patch":
        ruta = str(payload.get("ruta") or payload.get("path") or "?")
        backup = result.get("backup") or (result.get("resumen") or "")
        contenido = str(payload.get("contenido") or payload.get("content") or "")
        preview = " ".join(contenido.strip().split())[:160]
        lines.append(f"• Fichero FTP «{ruta}» (con copia .bak si existía)")
        if isinstance(backup, str) and "bak" in backup.lower():
            lines.append(f"  {backup[:160]}")
        if preview:
            lines.append(f"  Vista previa: {preview}…")
        lines.append("")
        lines.append("Qué ha mejorado:")
        lines.append("Plantilla/aviso en hosting listo para unificar respuestas o copy de atención.")
    else:
        titulo = str(payload.get("titulo") or "mejora")
        detalle = str(payload.get("detalle") or "")
        lines.append(f"• Log de seguimiento «{titulo}»")
        if detalle:
            lines.append(f"  Detalle: {detalle[:200]}")
        lines.append("")
        lines.append("Qué ha mejorado:")
        lines.append("Queda registrado para seguimiento; aún no cambia settings ni ficheros de la tienda.")
    api = (result.get("resumen") or "").strip()
    if api:
        lines.append("")
        lines.append(f"Confirmación sistema: {api[:200]}")
    return "\n".join(lines)


def _settings_benefit(clave: str, valor: str) -> str:
    tips = {
        "chat_auto_reply": "El chat puede responder al instante mientras atiendes la cola.",
        "chat_enabled": "El canal de chat queda activo para el cliente.",
        "support_hours": "El cliente ve un horario de soporte claro.",
        "checkout_message": "El checkout orienta mejor si hay fricción o fallo de pago.",
        "store_notice": "Hay un aviso visible en tienda sobre la incidencia en curso.",
        "store_notice_enabled": "El aviso de tienda queda visible para el cliente.",
        "home_banner": "La portada comunica mejor el mensaje operativo.",
        "auto_renew_hint": "Renovaciones con pista más clara para el cliente.",
    }
    if clave in tips:
        return tips[clave]
    return f"Ajuste de «{clave}» aplicado ({valor[:80]})."


def log_applied_change(feed: dict, payload: dict, result: dict) -> None:
    """Guarda en eliot_mejora_log un resumen de lo aplicado (también settings/FTP)."""
    accion = payload.get("accion")
    if accion == "tarea_mejora":
        return  # apply_tarea_mejora ya escribe el log
    if accion == "settings_set":
        clave = str(payload.get("clave") or payload.get("key") or "setting")
        valor = str(payload.get("valor") or payload.get("value") or "")
        titulo = f"Aplicado settings:{clave}"[:120]
        detalle = f"{clave}={valor}"[:500]
    elif accion == "ftp_patch":
        ruta = str(payload.get("ruta") or payload.get("path") or "fichero")
        titulo = f"Aplicado ftp:{ruta}"[:120]
        detalle = (result.get("resumen") or ruta)[:500]
    else:
        return
    url = feed.get("db_url") or ""
    if not url:
        return
    from app.eliot_company_db import _sql_engine
    engine, info = _sql_engine(url)
    if not engine or info.get("engine") == "mongodb":
        return
    _insert_mejora_dedicated(engine, titulo, detalle)


def list_recent_mejoras(feed: dict, limit: int = 8) -> str:
    """Últimos cambios registrados en eliot_mejora_log para Telegram «mejoras»."""
    url = feed.get("db_url") or ""
    if not url:
        return "No hay base de tienda conectada para listar mejoras."
    try:
        from app.eliot_company_db import run_select
        rows = run_select(
            url,
            "SELECT title AS t, detail AS d, created_at AS c "
            "FROM eliot_mejora_log ORDER BY created_at DESC LIMIT 8",
        )
    except Exception:
        rows = []
    if not rows:
        return (
            "Aún no hay mejoras registradas en eliot_mejora_log. "
            "Cuando confirmes un «sí», aquí verás qué se tocó."
        )
    lines = ["🛠 Últimas mejoras aplicadas:"]
    for row in rows[: max(1, min(limit, 8))]:
        t = str(row.get("t") or "")[:80]
        d = str(row.get("d") or "")[:120]
        c = str(row.get("c") or "")[:19]
        lines.append(f"• {c} — {t}" + (f"\n  {d}" if d else ""))
    return "\n".join(lines)


def read_setting_value(feed: dict | None, key: str) -> str | None:
    """Lee un setting allowlisted; None si no hay tabla/clave o falla la consulta."""
    if not feed or not settings_key_ok(key):
        return None
    url = (feed.get("db_url") or "") if isinstance(feed, dict) else ""
    if not url:
        return None
    try:
        from app.eliot_company_db import _sql_engine, table_columns_safe, run_select
        cols = table_columns_safe(url, "settings")
        if not cols:
            return None
        key_col = next((c for c in ("key", "name", "setting_key", "clave") if c in cols), None)
        val_col = next((c for c in ("value", "setting_value", "valor", "val") if c in cols), None)
        if not key_col or not val_col:
            return None
        engine, info = _sql_engine(url)
        if not engine or info.get("engine") == "mongodb":
            return None
        rows = run_select(
            url,
            f"SELECT `{val_col}` AS v FROM `settings` WHERE `{key_col}` = :k LIMIT 1",
            {"k": key},
        )
        if not rows:
            return ""
        val = rows[0].get("v")
        return "" if val is None else str(val)
    except Exception:
        return None


def feed_has_ftp(feed: dict | None) -> bool:
    if not isinstance(feed, dict):
        return False
    org = feed.get("organization_id")
    if not org:
        return False
    try:
        return load_ftp_meta(org) is not None
    except Exception:
        return False


def _settings_proposal(company: str, clave: str, valor: str, resumen: str) -> dict:
    return {
        "accion": "settings_set",
        "titulo": f"Settings {clave}",
        "resumen": resumen,
        "datos": {"clave": clave, "valor": valor},
    }


def _tarea_proposal(titulo: str, detalle: str, resumen: str) -> dict:
    return {
        "accion": "tarea_mejora",
        "titulo": titulo[:80],
        "resumen": resumen,
        "datos": {"titulo": titulo[:120], "detalle": detalle[:400]},
    }


def _ftp_plantilla_atencion(company: str, aviso: str) -> dict:
    contenido = (
        "# Plantilla de atención rápida\n\n"
        f"Empresa: {company}\n"
        f"Contexto: {aviso[:200]}\n\n"
        "## Respuesta inicial\n"
        "Hola, gracias por escribirnos. Hemos recibido tu mensaje y te atendemos "
        "en breve. Si es un cobro o pedido, indícanos el email o nº de pedido.\n\n"
        "## Si el chat se alarga\n"
        "- Confirma el problema en una frase.\n"
        "- Ofrece paso siguiente concreto (enlace, revisión manual, reintento de pago).\n"
        "- Cierra con horario de soporte si aplica.\n"
    )
    return {
        "accion": "ftp_patch",
        "titulo": "Plantilla atención FTP",
        "resumen": (
            f"{company}: hay atención pendiente. Propongo subir/actualizar "
            "eliot-atencion-rapida.md en el hosting (con .bak) para unificar respuestas."
        ),
        "datos": {
            # Ruta plana: evita mkdir en FTP si no existe eliot/plantillas/.
            "ruta": "eliot-atencion-rapida.md",
            "contenido": contenido[:190000],
        },
    }


def _need_setting(feed: dict | None, clave: str, wanted: str) -> bool:
    """True si conviene proponer el cambio (ausente o distinto)."""
    cur = read_setting_value(feed, clave)
    if cur is None:
        # Sin lectura fiable: igual proponemos; apply_settings_set validará la tabla.
        return True
    return cur.strip().casefold() != wanted.strip().casefold()


def draft_proposals(summary: dict | None, company: str, feed: dict | None = None) -> list[dict]:
    """Hasta 3 propuestas: prioriza settings/FTP que cambian la tienda; log como respaldo."""
    if not isinstance(summary, dict):
        return []
    agents = summary.get("agents") if isinstance(summary.get("agents"), list) else None
    if agents is None:
        agents = summary.get("agentes") if isinstance(summary.get("agentes"), list) else []
    actions = set((feed or {}).get("actions") or {}) if isinstance(feed, dict) else set()
    can_settings = not actions or "settings_set" in actions
    can_ftp = (not actions or "ftp_patch" in actions) and feed_has_ftp(feed)
    can_tarea = not actions or "tarea_mejora" in actions
    out: list[dict] = []
    seen_keys: set[str] = set()

    def add(prop: dict) -> None:
        if len(out) >= 3:
            return
        acc = prop.get("accion")
        if acc == "settings_set" and not can_settings:
            return
        if acc == "ftp_patch" and not can_ftp:
            return
        if acc == "tarea_mejora" and not can_tarea:
            return
        if acc == "settings_set":
            k = str((prop.get("datos") or {}).get("clave") or "")
            if k in seen_keys:
                return
            seen_keys.add(k)
        out.append(prop)

    codes: list[tuple[str, str, str]] = []
    for agent in agents:
        if not isinstance(agent, dict):
            continue
        state = agent.get("state") or agent.get("estado")
        name = agent.get("name") or agent.get("nombre") or agent.get("id") or "agente"
        notices = agent.get("notices") if isinstance(agent.get("notices"), list) else None
        if notices is None:
            notices = agent.get("avisos") if isinstance(agent.get("avisos"), list) else []
        if state not in ("aviso", "alerta") or not notices:
            continue
        first = notices[0] if isinstance(notices[0], dict) else {}
        code = str(first.get("code") or first.get("clave") or "")
        title = str(first.get("title") or first.get("titulo") or "Aviso abierto")
        if not code and ("atencion" in str(name).lower() or "atención" in str(name).lower()):
            code = "chats_pendientes"
        if code:
            codes.append((code, title, str(name)))

    for code, title, _name in codes:
        if code == "chats_pendientes":
            if _need_setting(feed, "chat_auto_reply", "on"):
                add(_settings_proposal(
                    company, "chat_auto_reply", "on",
                    f"{company}: hay chats pendientes ({title}). "
                    "Propongo activar chat_auto_reply=on para responder al instante mientras atiendes.",
                ))
            if can_ftp:
                add(_ftp_plantilla_atencion(company, title))
            hours = "L-V 10:00-18:00 (respuesta en el día laborable)"
            if _need_setting(feed, "support_hours", hours):
                add(_settings_proposal(
                    company, "support_hours", hours,
                    f"{company}: propongo publicar horario de soporte claro en settings.",
                ))
            if _need_setting(feed, "chat_enabled", "on"):
                add(_settings_proposal(
                    company, "chat_enabled", "on",
                    f"{company}: atención con avisos. Propongo asegurar chat_enabled=on.",
                ))
            if can_tarea and not any(p.get("accion") in ("settings_set", "ftp_patch") for p in out):
                add(_tarea_proposal(
                    "Revisar chats abiertos y plantillas de atención", title,
                    f"{company}: chats/atención con avisos ({title}). Sin cambio settings/FTP viable; dejo tarea de seguimiento.",
                ))
        elif code in ("pagos_fallidos", "pedidos_atascados"):
            msg = (
                "Si el pago o el pedido falla, reintenta o escribe al chat con tu email. "
                "Te ayudamos a completar la compra."
            )
            if _need_setting(feed, "checkout_message", msg):
                add(_settings_proposal(
                    company, "checkout_message", msg,
                    f"{company}: {title}. Propongo mejorar el mensaje de checkout para orientar al cliente.",
                ))
            notice = "Estamos revisando cobros/pedidos con incidencia. El chat está disponible."
            if _need_setting(feed, "store_notice", notice):
                add(_settings_proposal(
                    company, "store_notice", notice,
                    f"{company}: propongo un aviso breve en tienda sobre incidencias de cobro/pedido.",
                ))
            if _need_setting(feed, "store_notice_enabled", "on"):
                add(_settings_proposal(
                    company, "store_notice_enabled", "on",
                    f"{company}: activar store_notice_enabled para mostrar el aviso.",
                ))
            if can_tarea and not any(p.get("accion") == "settings_set" for p in out):
                add(_tarea_proposal(
                    f"Mejorar flujo: {code}", title,
                    f"{company}: {title}. Sin settings aplicables ahora; tarea de seguimiento del flujo.",
                ))
        elif code == "fallos_abiertos":
            notice = "Hemos detectado errores técnicos y los estamos revisando. Si algo falla al pagar, usa el chat."
            if _need_setting(feed, "store_notice", notice):
                add(_settings_proposal(
                    company, "store_notice", notice,
                    f"{company}: hay fallos abiertos. Propongo un aviso temporal en tienda mientras se priorizan.",
                ))
            if _need_setting(feed, "store_notice_enabled", "on"):
                add(_settings_proposal(
                    company, "store_notice_enabled", "on",
                    f"{company}: activar el aviso de tienda (store_notice_enabled=on).",
                ))
            if can_tarea:
                add(_tarea_proposal(
                    "Priorizar fallos del activity log", title,
                    f"{company}: fallos abiertos ({title}). Dejo tarea para priorizar los que afecten al checkout.",
                ))
        if len(out) >= 3:
            break

    if not out:
        tip = (
            "Revisa el carrito antes de pagar. Si ves un error, reintenta o abre el chat: "
            "te ayudamos en minutos."
        )
        if can_settings and _need_setting(feed, "checkout_message", tip):
            add(_settings_proposal(
                company, "checkout_message", tip,
                f"{company}: sin urgencias. Propongo pulir el mensaje de checkout (mejora continua de copy).",
            ))
        elif can_tarea:
            add(_tarea_proposal(
                "Mejora continua diaria del panel",
                "Revisar fricción en checkout, mensajes de error y tiempo de respuesta del chat.",
                f"{company}: sin urgencias. Registro tarea de mejora continua diaria.",
            ))
    # Preferir cambios vivos primero.
    out.sort(key=lambda p: 0 if p.get("accion") in ("settings_set", "ftp_patch") else 1)
    return out[:3]


def load_ftp_meta(organization_id: str | UUID) -> dict | None:
    """Credenciales FTP en memoria para aplicar ftp_patch."""
    from app.eliot_store_feed import _admin_connect, _open_password
    from app.eliot_connectors import FTP_KINDS
    conn = _admin_connect()
    if not conn:
        return None
    try:
        with conn:
            found = conn.execute("SELECT to_regclass('eliot.company_connectors')").fetchone()
            if not found or not found[0]:
                return None
            row = conn.execute(
                """SELECT kind, host, port, username, secret_cipher, remote_path
                   FROM eliot.company_connectors
                   WHERE organization_id=%s AND kind = ANY(%s) AND status='configured'
                   ORDER BY updated_at DESC LIMIT 1""",
                (organization_id if isinstance(organization_id, UUID) else UUID(str(organization_id)),
                 list(FTP_KINDS)),
            ).fetchone()
            if not row:
                return None
            password = _open_password(str(organization_id), row[4])
            if not password:
                return None
            return {
                "kind": row[0], "host": row[1], "port": int(row[2]), "username": row[3],
                "password": password, "remote_path": row[5] if isinstance(row[5], str) else None,
            }
    except Exception as exc:
        print("store_improve: FTP meta FALLÓ:", type(exc).__name__, flush=True)
        return None


def apply_settings_set(feed: dict, payload: dict) -> dict:
    from app.eliot_company_db import _sql_engine, table_columns_safe
    clave = payload.get("clave") or payload.get("key")
    valor = payload.get("valor") or payload.get("value")
    if not settings_key_ok(str(clave or "")):
        return {"ok": False, "hecho": False, "resumen": "Clave de settings no permitida."}
    if not isinstance(valor, str) or not (1 <= len(valor) <= 500):
        return {"ok": False, "hecho": False, "resumen": "Valor de settings no valido (1-500 caracteres)."}
    if SETTINGS_DENY.search(valor):
        return {"ok": False, "hecho": False, "resumen": "El valor parece un secreto; no lo guardo."}
    url = feed.get("db_url") or ""
    cols = table_columns_safe(url, "settings")
    if not cols:
        return {"ok": False, "hecho": False, "resumen": "No hay tabla settings en esta base."}
    key_col = next((c for c in ("key", "name", "setting_key", "clave") if c in cols), None)
    val_col = next((c for c in ("value", "setting_value", "valor", "val") if c in cols), None)
    if not key_col or not val_col:
        return {"ok": False, "hecho": False, "resumen": "La tabla settings no tiene columnas clave/valor reconocibles."}
    engine, info = _sql_engine(url)
    if info["engine"] == "mongodb":
        return {"ok": False, "hecho": False, "resumen": "Settings no disponible en MongoDB."}
    from sqlalchemy import text
    sql = f"UPDATE settings SET {val_col} = :valor WHERE {key_col} = :clave"
    try:
        with engine.begin() as conn:
            result = conn.execute(text(sql), {"clave": clave, "valor": valor})
            if result.rowcount == 0:
                # insert if possible
                conn.execute(
                    text(f"INSERT INTO settings ({key_col}, {val_col}) VALUES (:clave, :valor)"),
                    {"clave": clave, "valor": valor},
                )
    except Exception as exc:
        print("store_improve: settings_set FALLÓ:", type(exc).__name__, flush=True)
        return {"ok": False, "hecho": False, "resumen": "No se pudo actualizar settings."}
    return {"ok": True, "hecho": True, "resumen": f"Settings actualizado: {clave}."}


def apply_ftp_patch(feed: dict, payload: dict) -> dict:
    org = feed.get("organization_id")
    if not org:
        return {"ok": False, "hecho": False, "resumen": "Falta organization_id en el feed."}
    ruta = payload.get("ruta") or payload.get("path")
    contenido = payload.get("contenido") or payload.get("content")
    if not isinstance(ruta, str) or not isinstance(contenido, str):
        return {"ok": False, "hecho": False, "resumen": "Faltan ruta o contenido para ftp_patch."}
    if len(contenido.encode("utf-8")) > 200_000:
        return {"ok": False, "hecho": False, "resumen": "Contenido demasiado grande."}
    meta = load_ftp_meta(org)
    if not meta:
        return {"ok": False, "hecho": False, "resumen": "No hay conector FTP configurado."}
    from app.eliot_connectors import ftp_backup_and_write
    result = ftp_backup_and_write(
        meta["kind"], meta["host"], meta["port"], meta["username"], meta["password"],
        ruta, contenido.encode("utf-8"), remote_root=meta.get("remote_path"),
    )
    if not result.get("ok"):
        return {"ok": False, "hecho": False, "resumen": result.get("resumen") or "FTP fallo."}
    return {
        "ok": True,
        "hecho": True,
        "resumen": result["resumen"],
        "backup": result.get("backup"),
        "path": result.get("path"),
    }


_MEJORA_DDL = (
    "CREATE TABLE IF NOT EXISTS eliot_mejora_log ("
    "id VARCHAR(36) NOT NULL PRIMARY KEY,"
    "title VARCHAR(120) NOT NULL,"
    "detail VARCHAR(500) NULL,"
    "created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"
    ")"
)


def _insert_mejora_dedicated(engine, titulo: str, detalle: str) -> None:
    """Tabla propia: evita depender de columnas NOT NULL ajenas en store_activity_log."""
    from sqlalchemy import text
    rid = str(uuid4())
    with engine.begin() as conn:
        conn.execute(text(_MEJORA_DDL))
        conn.execute(
            text("INSERT INTO eliot_mejora_log (id, title, detail) VALUES (:id, :t, :d)"),
            {"id": rid, "t": titulo[:120], "d": (detalle or "")[:500] or None},
        )


def _insert_store_activity_log(engine, url: str, titulo: str, detalle: str) -> None:
    from sqlalchemy import text
    from app.eliot_company_db import table_columns_safe
    cols = table_columns_safe(url, "store_activity_log")
    if not cols:
        raise RuntimeError("store_activity_log_sin_columnas")
    msg_col = next((c for c in ("message", "detail", "body", "description", "text") if c in cols), None)
    title_col = next((c for c in ("title", "action", "event", "type") if c in cols), None)
    if not (msg_col or title_col):
        raise RuntimeError("store_activity_log_sin_campos_texto")
    fields: list[str] = []
    params: dict = {"t": titulo[:120], "d": (detalle or "")[:500]}
    if title_col:
        fields.append(f"`{title_col}`")
    if msg_col:
        fields.append(f"`{msg_col}`")
    # Rellenar columnas frecuentes NOT NULL si existen.
    if "created_at" in cols:
        fields.append("`created_at`")
    if "updated_at" in cols:
        fields.append("`updated_at`")
    vals: list[str] = []
    if title_col:
        vals.append(":t")
    if msg_col:
        vals.append(":d")
    if "created_at" in cols:
        vals.append("CURRENT_TIMESTAMP")
    if "updated_at" in cols:
        vals.append("CURRENT_TIMESTAMP")
    sql = f"INSERT INTO `store_activity_log` ({', '.join(fields)}) VALUES ({', '.join(vals)})"
    with engine.begin() as conn:
        conn.execute(text(sql), params)


def apply_tarea_mejora(feed: dict, payload: dict) -> dict:
    titulo = payload.get("titulo") or "Tarea de mejora"
    detalle = payload.get("detalle") or payload.get("detail") or ""
    if not isinstance(titulo, str) or not (3 <= len(titulo.strip()) <= 120):
        return {"ok": False, "hecho": False, "resumen": "Titulo de tarea no valido."}
    detalle = str(detalle)[:500]
    url = feed.get("db_url") or ""
    from app.eliot_company_db import _sql_engine
    engine, info = _sql_engine(url)
    if not engine or info.get("engine") == "mongodb":
        return {"ok": False, "hecho": False, "resumen": "Esta base no admite escritura SQL de mejoras."}
    title = titulo.strip()
    errors: list[str] = []
    # 1) Tabla dedicada (fiable en hosting custom).
    try:
        _insert_mejora_dedicated(engine, title, detalle)
        return {"ok": True, "hecho": True, "resumen": f"Tarea de mejora registrada en eliot_mejora_log: {title}."}
    except Exception as exc:
        hint = str(exc).split("\n", 1)[0].strip()[:120]
        print("store_improve: eliot_mejora_log FALLÓ:", type(exc).__name__, hint, flush=True)
        errors.append(f"eliot_mejora_log:{type(exc).__name__}")
    # 2) Fallback al log de la tienda si existe.
    try:
        _insert_store_activity_log(engine, url, title, detalle)
        return {"ok": True, "hecho": True, "resumen": f"Tarea de mejora registrada en store_activity_log: {title}."}
    except Exception as exc:
        hint = str(exc).split("\n", 1)[0].strip()[:120]
        print("store_improve: store_activity_log FALLÓ:", type(exc).__name__, hint, flush=True)
        errors.append(f"store_activity_log:{type(exc).__name__}")
    return {
        "ok": False,
        "hecho": False,
        "resumen": (
            f"No pude registrar «{title}» en la base hosting ({', '.join(errors) or 'sin detalle'}). "
            "Revisa que el usuario MySQL tenga CREATE/INSERT o prueba settings_set/ftp_patch."
        ),
    }
