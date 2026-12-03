"""Al asignar un encargo, el dueño ya autorizó: aprueba y genera el borrador sin otra pantalla.

No abre GitHub ni el motor documental. Si el ejecutor OpenAI está apagado pero Freddy
tiene Anthropic (acciones on), genera el borrador igual para que el «sí» trabaje de verdad.

El arranque HTTP debe responder enseguida: el LLM va en segundo plano
(start_for_owner_task_async) para que el modal no se quede colgado.
"""
from __future__ import annotations

import threading
from uuid import UUID, uuid4

from app import organizations_api as orgs
from app.eliot_analysis_executor import (
    freddy_draft_available,
    generate_draft,
    generate_draft_anthropic,
    is_enabled_for,
)


REASON_ES = {
    "on_break": "la empresa está en descanso",
    "break_check_failed": "no pude comprobar el descanso",
    "executor_disabled": "falta activar el ejecutor (OpenAI allowlist) o Anthropic de Freddy",
    "approval_failed": "no pude aprobar el borrador en la base",
    "claim_failed": "no pude reclamar la ejecución",
    "persist_failed": "el borrador se generó pero no se guardó bien",
    "auto_failed": "falló el arranque automático",
    "no_worker": "no hay trabajador IA disponible",
    "no_owner_subject": "no hay propietario para autorizar el borrador",
    "create_failed": "no pude crear la tarea",
    "worker_not_found": "no encontré ese trabajador",
}


def explain_reason(code: str | None) -> str:
    if not code:
        return ""
    return REASON_ES.get(str(code), str(code))


def start_for_owner_task_async(organization_id, task_id, worker_id, subject: str) -> dict:
    """Encola el borrador en un hilo: la respuesta HTTP no espera al LLM.

    Devuelve un acuse inmediato (execution_started=True, run_status='queued').
    """
    org, task, worker = str(organization_id), str(task_id), str(worker_id)

    def _run():
        try:
            start_for_owner_task(org, task, worker, subject)
        except Exception as exc:
            print("auto_analysis async FALLÓ:", type(exc).__name__, str(exc)[:120], flush=True)

    threading.Thread(target=_run, daemon=True, name="eliot-auto-analysis").start()
    return {"execution_started": True, "run_status": "queued", "run_id": None, "reason": None}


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

    # Mismo interruptor que Gestionar empresa (subject → my_organization_ai_motor).
    openai_ok = is_enabled_for(org, subject=subject)
    freddy_ok = freddy_draft_available()
    if not openai_ok and not freddy_ok:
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
                    # Si el agente sigue inactive, 045/approve lo pasa a idle; sin 045 intentamos aquí.
                    try:
                        cur.execute(
                            "SELECT eliot.owner_set_worker_availability(%s,%s,%s,%s)",
                            (org, worker, "idle", uuid4()),
                        )
                    except Exception:
                        pass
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
    if openai_ok:
        draft, reason = generate_draft(
            org,
            title,
            **({"verified_subject": subject, "request_key": run_key} if durable_enabled() else {}),
        )
    else:
        draft, reason = generate_draft_anthropic(org, title)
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
        if outcome == "failed":
            out["reason"] = reason or "draft_failed"
        elif outcome == "completed":
            # Cierra la tarea: el borrador ya está hecho; no pedir revisión al jefe.
            try:
                from app import eliot_office_spawn as spawn
                spawn.complete_task_after_draft(org, task)
            except Exception:
                print("auto_analysis: complete_task_after_draft falló", flush=True)
        return out
    except Exception:
        out["reason"] = "persist_failed"
        out["execution_started"] = True
        out["run_status"] = "running"
        return out
