"""Al asignar un encargo, el dueño ya autorizó: aprueba y genera el borrador sin otra pantalla.

No abre GitHub ni el motor documental. Si el ejecutor está apagado o hay descanso,
la tarea queda pending y el monitoreo lo refleja; nunca rompe el assign.
"""
from __future__ import annotations

from uuid import UUID, uuid4

from app import organizations_api as orgs
from app.eliot_analysis_executor import generate_draft, is_enabled_for


def _company_db_context(organization_id: str) -> str | None:
    """Hechos acotados de la BD hosting cuando el conector existe; None si no hay."""
    try:
        from uuid import UUID as _UUID
        from app.eliot_store_planning_sources import company_db_source
        from app.eliot_store_feed import feed_from_connector
        from app import eliot_company_db as cdb
        org = _UUID(str(organization_id))
        if company_db_source(org) is None:
            return None
        feed = feed_from_connector(org)
        if not feed or feed.get("kind") != "database":
            return None
        lines = [
            "Contexto de la base de datos de la empresa (hosting, solo lectura):",
            f"- Perfil tienda: {feed.get('store_profile') or 'desconocido'}",
        ]
        summary, _err = cdb.summary(feed)
        if summary and isinstance(summary.get("agentes"), list):
            for a in summary["agentes"][:8]:
                if not isinstance(a, dict):
                    continue
                name = str(a.get("nombre") or a.get("id") or "agente")[:60]
                state = str(a.get("estado") or "?")[:30]
                lines.append(f"- Vigilante {name}: {state}")
        try:
            ventas = cdb.query(feed, "ventas", {"periodo": "hoy"})
        except Exception:
            ventas = None
        if isinstance(ventas, dict):
            lines.append(f"- Cobros hoy: {ventas.get('cobros')} · importe {ventas.get('importe_eur')}")
        text = "\n".join(lines)
        return text[:1500] if len(lines) > 2 else None
    except Exception:
        return None


def start_for_owner_task(organization_id, task_id, worker_id, subject: str) -> dict:
    """Devuelve {execution_started, run_status, run_id?, reason?} sin lanzar al caller del assign."""
    org, task, worker = str(organization_id), str(task_id), str(worker_id)
    out = {"execution_started": False, "run_status": None, "run_id": None, "reason": None}
    try:
        from app import eliot_break
        eliot_break.require_working(subject, UUID(org))
    except Exception as exc:
        code = getattr(exc, "status_code", None)
        out["reason"] = "on_break" if code == 409 else "break_check_failed"
        return out

    if not is_enabled_for(org):
        out["reason"] = "executor_disabled"
        return out

    try:
        orgs._expire_stale_approvals_admin(UUID(org), UUID(task))
    except Exception:
        pass

    approval_key = uuid4()
    run_key = uuid4()
    try:
        with orgs.psycopg.connect(**orgs.db_params()) as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute("SELECT set_config('app.verified_subject',%s,true)", (subject,))
                    cur.execute(
                        "SELECT eliot.owner_approve_analysis_draft(%s,%s,%s,%s)",
                        (org, task, worker, approval_key),
                    )
                    row = cur.fetchone()
                    if not row or not row[0]:
                        out["reason"] = "approval_failed"
                        return out
                    approval_id = row[0]
    except Exception:
        out["reason"] = "approval_failed"
        return out

    try:
        with orgs.psycopg.connect(**orgs.db_params()) as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute("SELECT set_config('app.verified_subject',%s,true)", (subject,))
                    cur.execute(
                        "SELECT run_id,should_execute,run_status,task_title "
                        "FROM eliot.owner_claim_analysis_run(%s,%s,%s,%s)",
                        (org, task, approval_id, run_key),
                    )
                    claim = cur.fetchone()
        if claim is None:
            out["reason"] = "claim_failed"
            return out
        run_id, should_execute, run_state, title = claim
        out["run_id"] = str(run_id)
        if not should_execute:
            out["execution_started"] = True
            out["run_status"] = run_state
            out["reason"] = "already_claimed"
            return out
    except Exception:
        out["reason"] = "claim_failed"
        return out

    from app.eliot_durable_budget import enabled as durable_enabled
    draft, reason = generate_draft(
        org,
        title,
        **({"verified_subject": subject, "request_key": run_key} if durable_enabled() else {}),
    )
    if draft is not None:
        # Si hay MySQL/hosting conectado, anteponer hechos de la tienda (sin inventar).
        ctx = _company_db_context(org)
        if ctx:
            draft = ctx + "\n\n" + draft
    outcome = "completed" if draft is not None else "failed"
    failure = None if draft is not None else (reason or "internal_error")
    try:
        with orgs.psycopg.connect(**orgs.db_params()) as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute("SELECT set_config('app.verified_subject',%s,true)", (subject,))
                    cur.execute(
                        "SELECT eliot.owner_finish_analysis_run(%s,%s,%s,%s,%s)",
                        (org, run_id, outcome, draft, failure),
                    )
                    saved = cur.fetchone()
        if not saved or saved[0] != outcome:
            out["reason"] = "persist_failed"
            out["execution_started"] = True
            out["run_status"] = "running"
            return out
        out["execution_started"] = True
        out["run_status"] = outcome
        return out
    except Exception:
        out["reason"] = "persist_failed"
        out["execution_started"] = True
        out["run_status"] = "running"
        return out
