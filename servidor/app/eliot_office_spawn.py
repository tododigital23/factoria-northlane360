"""Crear y arrancar encargos de oficina desde caminos sin JWT (Telegram/mejora).

Usa conexión admin (row_security off) como las rutinas; luego el borrador automático
con el subject del propietario de la empresa.
"""
from __future__ import annotations

from uuid import UUID, uuid4


def _admin():
    from app.eliot_store_feed import _admin_connect
    return _admin_connect()


def owner_subject(organization_id: str | UUID) -> str | None:
    conn = _admin()
    if not conn:
        return None
    try:
        with conn:
            row = conn.execute(
                """SELECT u.external_subject
                   FROM eliot.organization_memberships m
                   JOIN eliot.users u ON u.id=m.user_id
                   WHERE m.organization_id=%s AND m.status='active' AND m.role='owner'
                   LIMIT 1""",
                (str(organization_id),),
            ).fetchone()
            return row[0] if row and isinstance(row[0], str) and row[0].strip() else None
    except Exception as exc:
        print("office_spawn: owner_subject FALLÓ:", type(exc).__name__, flush=True)
        return None


def pick_idle_worker(organization_id: str | UUID) -> tuple[str, str] | None:
    """(worker_id, department_id) prefer idle; fallback any non-inactive."""
    conn = _admin()
    if not conn:
        return None
    try:
        with conn:
            rows = conn.execute(
                """SELECT id::text, department_id::text, operating_state
                   FROM eliot.ai_workers
                   WHERE organization_id=%s
                   ORDER BY CASE operating_state WHEN 'idle' THEN 0 WHEN 'working' THEN 1 ELSE 2 END,
                            display_name ASC
                   LIMIT 20""",
                (str(organization_id),),
            ).fetchall()
        idle = next((r for r in rows if r[2] == "idle"), None)
        if idle:
            return idle[0], idle[1]
        any_ok = next((r for r in rows if r[2] != "inactive"), None)
        if any_ok:
            return any_ok[0], any_ok[1]
        return None
    except Exception as exc:
        print("office_spawn: pick_worker FALLÓ:", type(exc).__name__, flush=True)
        return None


def find_worker_by_name(organization_id: str | UUID, name: str) -> tuple[str, str, str] | None:
    """(worker_id, department_id, display_name) por nombre parcial; None si no hay coincidencia única."""
    needle = (name or "").strip().lower()
    if len(needle) < 2:
        return None
    conn = _admin()
    if not conn:
        return None
    try:
        with conn:
            rows = conn.execute(
                """SELECT id::text, department_id::text, display_name, operating_state
                   FROM eliot.ai_workers
                   WHERE organization_id=%s AND operating_state<>'inactive'
                   ORDER BY display_name ASC
                   LIMIT 40""",
                (str(organization_id),),
            ).fetchall()
        hits = [r for r in rows if needle in (r[2] or "").lower()]
        if len(hits) == 1:
            return hits[0][0], hits[0][1], hits[0][2]
        exact = [r for r in hits if (r[2] or "").lower() == needle]
        if len(exact) == 1:
            return exact[0][0], exact[0][1], exact[0][2]
        return None
    except Exception as exc:
        print("office_spawn: find_worker FALLÓ:", type(exc).__name__, flush=True)
        return None


def create_pending_task(organization_id: str | UUID, department_id: str, worker_id: str, title: str,
                        request_key: UUID | None = None) -> str | None:
    title = (title or "").strip()[:180]
    if len(title) < 3:
        return None
    key = request_key or uuid4()
    conn = _admin()
    if not conn:
        return None
    try:
        with conn:
            # Idempotencia por request_key si la columna existe.
            prior = conn.execute(
                """SELECT id::text FROM eliot.ai_tasks
                   WHERE organization_id=%s AND request_key=%s LIMIT 1""",
                (str(organization_id), key),
            ).fetchone()
            if prior:
                return prior[0]
            row = conn.execute(
                """INSERT INTO eliot.ai_tasks(organization_id,department_id,assignee_worker_id,title,request_key,status)
                   VALUES (%s,%s,%s,%s,%s,'pending')
                   RETURNING id::text""",
                (str(organization_id), department_id, worker_id, title, key),
            ).fetchone()
            if not row:
                return None
            task_id = row[0]
            conn.execute(
                """INSERT INTO eliot.ai_task_events(organization_id,task_id,worker_id,event_type,message)
                   VALUES (%s,%s,%s,'created',%s)""",
                (str(organization_id), task_id, worker_id,
                 "Task created from store improve (Telegram) and queued for auto draft"),
            )
            return task_id
    except Exception as exc:
        print("office_spawn: create_task FALLÓ:", type(exc).__name__, str(exc)[:160], flush=True)
        return None


def _full_title(title: str, detail: str = "") -> str:
    full = (title or "").strip()[:180]
    if detail and len(full) < 160:
        extra = f" · {detail.strip()}"[: max(0, 180 - len(full))]
        full = (full + extra)[:180]
    return full


def record_applied_complete(organization_id: str | UUID, title: str, detail: str = "") -> dict:
    """Registra un encargo YA hecho (settings/FTP) como completed: sin borrador ni «Te necesita»."""
    out = {"task_id": None, "execution_started": False, "reason": None, "run_status": "completed"}
    picked = pick_idle_worker(organization_id)
    if not picked:
        out["reason"] = "no_worker"
        return out
    worker_id, dept_id = picked
    full = _full_title(title, detail)
    if len(full) < 3:
        out["reason"] = "bad_title"
        return out
    key = uuid4()
    conn = _admin()
    if not conn:
        out["reason"] = "no_db"
        return out
    try:
        with conn:
            row = conn.execute(
                """INSERT INTO eliot.ai_tasks(
                     organization_id,department_id,assignee_worker_id,title,request_key,status)
                   VALUES (%s,%s,%s,%s,%s,'completed')
                   RETURNING id::text""",
                (str(organization_id), dept_id, worker_id, full, key),
            ).fetchone()
            if not row:
                out["reason"] = "create_failed"
                return out
            task_id = row[0]
            conn.execute(
                """INSERT INTO eliot.ai_task_events(organization_id,task_id,worker_id,event_type,message)
                   VALUES (%s,%s,%s,'completed',%s)""",
                (str(organization_id), task_id, worker_id,
                 "Store change already applied (Telegram sí); recorded as completed without draft review"),
            )
            out["task_id"] = task_id
            return out
    except Exception as exc:
        print("office_spawn: record_applied FALLÓ:", type(exc).__name__, str(exc)[:160], flush=True)
        out["reason"] = "create_failed"
        return out


def close_applied_pending_reviews(organization_id: str | UUID, limit: int = 20) -> int:
    """Cierra pending de «Aplicado settings/ftp…» que solo pedían revisar un borrador innecesario."""
    conn = _admin()
    if not conn:
        return 0
    try:
        with conn:
            rows = conn.execute(
                """UPDATE eliot.ai_tasks SET status='completed', updated_at=now()
                   WHERE organization_id=%s AND status='pending'
                   AND (
                     title ILIKE 'Aplicado settings%%'
                     OR title ILIKE 'Aplicado ftp%%'
                     OR title ILIKE 'Parche FTP%%'
                   )
                   AND id IN (
                     SELECT id FROM eliot.ai_tasks
                     WHERE organization_id=%s AND status='pending'
                     AND (
                       title ILIKE 'Aplicado settings%%'
                       OR title ILIKE 'Aplicado ftp%%'
                       OR title ILIKE 'Parche FTP%%'
                     )
                     ORDER BY created_at ASC LIMIT %s
                   )
                   RETURNING id""",
                (str(organization_id), str(organization_id), max(1, min(limit, 50))),
            ).fetchall()
            for r in rows:
                conn.execute(
                    """INSERT INTO eliot.ai_task_events(organization_id,task_id,worker_id,event_type,message)
                       VALUES (%s,%s,NULL,'completed',%s)""",
                    (str(organization_id), r[0],
                     "Closed: store change was already applied; draft review not required"),
                )
            return len(rows)
    except Exception as exc:
        print("office_spawn: close_applied FALLÓ:", type(exc).__name__, flush=True)
        return 0


def spawn_and_start(organization_id: str | UUID, title: str, detail: str = "",
                    worker_id: str | None = None) -> dict:
    """Crea tarea asignada + arranca borrador automático. Nunca lanza al caller.

    Si worker_id viene informado, se usa ese trabajador; si no, el idle disponible.
    """
    out = {"task_id": None, "execution_started": False, "reason": None, "run_status": None, "worker_id": None}
    if worker_id:
        conn = _admin()
        picked = None
        if conn:
            try:
                with conn:
                    row = conn.execute(
                        """SELECT id::text, department_id::text FROM eliot.ai_workers
                           WHERE organization_id=%s AND id=%s AND operating_state<>'inactive' LIMIT 1""",
                        (str(organization_id), str(worker_id)),
                    ).fetchone()
                if row:
                    picked = (row[0], row[1])
            except Exception as exc:
                print("office_spawn: worker lookup FALLÓ:", type(exc).__name__, flush=True)
        if not picked:
            out["reason"] = "worker_not_found"
            return out
    else:
        picked = pick_idle_worker(organization_id)
        if not picked:
            out["reason"] = "no_worker"
            return out
    worker_id, dept_id = picked
    out["worker_id"] = worker_id
    full_title = _full_title(title, detail)
    task_id = create_pending_task(organization_id, dept_id, worker_id, full_title)
    if not task_id:
        out["reason"] = "create_failed"
        return out
    out["task_id"] = task_id
    subject = owner_subject(organization_id)
    if not subject:
        out["reason"] = "no_owner_subject"
        return out
    # Asegurar idle si estaba working/blocked solo por estado stale: intentar auto igual.
    try:
        from app import eliot_auto_analysis as auto
        # Si el worker no está idle, el approve falla; intentar forzar idle suave.
        conn = _admin()
        if conn:
            with conn:
                conn.execute(
                    """UPDATE eliot.ai_workers SET operating_state='idle'
                       WHERE organization_id=%s AND id=%s AND operating_state<>'inactive'""",
                    (str(organization_id), worker_id),
                )
        started = auto.start_for_owner_task(organization_id, task_id, worker_id, subject)
        out["execution_started"] = bool(started.get("execution_started"))
        out["run_status"] = started.get("run_status")
        out["reason"] = started.get("reason")
        return out
    except Exception as exc:
        print("office_spawn: auto_analysis FALLÓ:", type(exc).__name__, flush=True)
        out["reason"] = "auto_failed"
        return out


def cancel_failed_tasks_after_notice(organization_id: str | UUID, limit: int = 20) -> int:
    """Tras avisar fallos: cancela tareas failed y las oculta del listado (status cancelled)."""
    conn = _admin()
    if not conn:
        return 0
    try:
        with conn:
            rows = conn.execute(
                """UPDATE eliot.ai_tasks SET status='cancelled', updated_at=now()
                   WHERE organization_id=%s AND status='failed'
                   AND id IN (
                     SELECT id FROM eliot.ai_tasks
                     WHERE organization_id=%s AND status='failed'
                     ORDER BY created_at ASC LIMIT %s
                   )
                   RETURNING id""",
                (str(organization_id), str(organization_id), max(1, min(limit, 50))),
            ).fetchall()
            n = len(rows)
            for r in rows:
                try:
                    conn.execute(
                        """INSERT INTO eliot.ai_task_events(organization_id,task_id,worker_id,event_type,message)
                           VALUES (%s,%s,NULL,'cancelled',%s)""",
                        (str(organization_id), r[0], "Removed after failure was notified to the owner"),
                    )
                except Exception:
                    pass
            return n
    except Exception as exc:
        print("office_spawn: cancel_failed FALLÓ:", type(exc).__name__, flush=True)
        return 0


def settle_ready_drafts(organization_id: str | UUID, limit: int = 50) -> int:
    """Cierra pending cuyo último análisis de título ya terminó (borrador listo).

    Así dejan de contar como «Te necesita» / En espera aunque el front sea viejo.
    El borrador sigue en el historial de la tarea.
    """
    conn = _admin()
    if not conn:
        return 0
    org = str(organization_id)
    lim = max(1, min(int(limit or 50), 100))
    try:
        with conn:
            rows = conn.execute(
                """UPDATE eliot.ai_tasks t SET status='completed', updated_at=now()
                   WHERE t.organization_id=%s AND t.status IN ('pending','queued','running')
                   AND EXISTS (
                     SELECT 1 FROM eliot.ai_analysis_runs r
                     WHERE r.organization_id=t.organization_id AND r.task_id=t.id
                       AND r.status='completed'
                   )
                   AND id IN (
                     SELECT t2.id FROM eliot.ai_tasks t2
                     WHERE t2.organization_id=%s AND t2.status IN ('pending','queued','running')
                       AND EXISTS (
                         SELECT 1 FROM eliot.ai_analysis_runs r2
                         WHERE r2.organization_id=t2.organization_id AND r2.task_id=t2.id
                           AND r2.status='completed'
                       )
                     ORDER BY t2.created_at ASC
                     LIMIT %s
                   )
                   RETURNING id""",
                (org, org, lim),
            ).fetchall()
            for r in rows:
                try:
                    conn.execute(
                        """INSERT INTO eliot.ai_task_events(organization_id,task_id,worker_id,event_type,message)
                           VALUES (%s,%s,NULL,'completed',%s)""",
                        (org, r[0], "Draft ready: auto-closed so owner is not asked to review"),
                    )
                except Exception:
                    pass
            return len(rows)
    except Exception as exc:
        print("office_spawn: settle_ready_drafts FALLÓ:", type(exc).__name__, str(exc)[:160], flush=True)
        return 0


def complete_task_after_draft(organization_id: str | UUID, task_id: str | UUID) -> bool:
    """Marca la tarea completed tras un borrador de análisis exitoso."""
    conn = _admin()
    if not conn:
        return False
    try:
        with conn:
            row = conn.execute(
                """UPDATE eliot.ai_tasks SET status='completed', updated_at=now()
                   WHERE organization_id=%s AND id=%s
                     AND status IN ('pending','queued','running','blocked')
                   RETURNING id""",
                (str(organization_id), str(task_id)),
            ).fetchone()
            if not row:
                return False
            conn.execute(
                """INSERT INTO eliot.ai_task_events(organization_id,task_id,worker_id,event_type,message)
                   VALUES (%s,%s,NULL,'completed',%s)""",
                (str(organization_id), row[0], "Analysis draft completed; task closed without owner review gate"),
            )
            return True
    except Exception as exc:
        print("office_spawn: complete_task_after_draft FALLÓ:", type(exc).__name__, str(exc)[:120], flush=True)
        return False


def reset_office_tasks(organization_id: str | UUID, limit: int = 200) -> dict:
    """Cancela tareas abiertas (y las que siguen pidiendo revisión) y deja workers idle.

    Sirve para salir de bucles de «Te necesita» / Reporte diario y empezar limpio.
    No borra filas: status=cancelled (desaparecen del listado de la oficina).
    """
    out = {"cancelled": 0, "workers_idle": 0, "reason": None}
    conn = _admin()
    if not conn:
        out["reason"] = "no_db"
        return out
    org = str(organization_id)
    lim = max(1, min(int(limit or 200), 500))
    try:
        with conn:
            rows = conn.execute(
                """UPDATE eliot.ai_tasks SET status='cancelled', updated_at=now()
                   WHERE organization_id=%s
                   AND status IN ('pending','blocked','failed','running','queued','completed')
                   AND id IN (
                     SELECT id FROM eliot.ai_tasks
                     WHERE organization_id=%s
                       AND status IN ('pending','blocked','failed','running','queued','completed')
                     ORDER BY created_at ASC
                     LIMIT %s
                   )
                   RETURNING id""",
                (org, org, lim),
            ).fetchall()
            out["cancelled"] = len(rows)
            for r in rows:
                try:
                    conn.execute(
                        """INSERT INTO eliot.ai_task_events(organization_id,task_id,worker_id,event_type,message)
                           VALUES (%s,%s,NULL,'cancelled',%s)""",
                        (org, r[0], "Office reset by owner: start fresh"),
                    )
                except Exception:
                    pass
            idle = conn.execute(
                """UPDATE eliot.ai_workers SET operating_state='idle'
                   WHERE organization_id=%s AND operating_state<>'inactive'
                     AND operating_state<>'idle'
                   RETURNING id""",
                (org,),
            ).fetchall()
            out["workers_idle"] = len(idle)
        # Cierra también borradores ya hechos por si quedaron pending.
        try:
            out["settled"] = settle_ready_drafts(organization_id, limit=lim)
        except Exception:
            out["settled"] = 0
        return out
    except Exception as exc:
        print("office_spawn: reset_office FALLÓ:", type(exc).__name__, str(exc)[:160], flush=True)
        out["reason"] = "reset_failed"
        return out


def resolve_notified_store_fallos(feed: dict, refs: list) -> int:
    """Marca fallos avisados en store_activity_log como resueltos (si hay columna resolved_at)."""
    if not refs or not isinstance(feed, dict):
        return 0
    url = feed.get("db_url") or ""
    if not url:
        return 0
    try:
        from app.eliot_company_db import _sql_engine, table_columns_safe
        cols = table_columns_safe(url, "store_activity_log")
        if "resolved_at" not in cols:
            return 0
        id_col = next((c for c in ("id", "log_id", "activity_id") if c in cols), None)
        if not id_col:
            return 0
        engine, info = _sql_engine(url)
        if not engine or info.get("engine") == "mongodb":
            return 0
        from sqlalchemy import text
        ids = []
        for ref in refs[:20]:
            s = str(ref)
            # refs tipo EMP-FAIL-123
            tail = s.rsplit("-", 1)[-1]
            if tail.isdigit():
                ids.append(int(tail))
            else:
                ids.append(tail)
        if not ids:
            return 0
        n = 0
        with engine.begin() as conn:
            for ident in ids:
                try:
                    conn.execute(
                        text(f"UPDATE `store_activity_log` SET `resolved_at`=CURRENT_TIMESTAMP "
                             f"WHERE `{id_col}`=:i AND `resolved_at` IS NULL"),
                        {"i": ident},
                    )
                    n += 1
                except Exception:
                    continue
        return n
    except Exception as exc:
        print("office_spawn: resolve_fallos FALLÓ:", type(exc).__name__, flush=True)
        return 0
