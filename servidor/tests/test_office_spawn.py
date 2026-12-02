"""Spawn de encargos desde mejora Telegram + limpieza de fallidas."""
from unittest.mock import MagicMock, patch
from uuid import uuid4

from app import eliot_office_spawn as spawn


def test_spawn_and_start_crea_y_arranca():
    org = uuid4()
    task = str(uuid4())
    worker = str(uuid4())
    dept = str(uuid4())
    with patch.object(spawn, "pick_idle_worker", return_value=(worker, dept)), \
         patch.object(spawn, "create_pending_task", return_value=task), \
         patch.object(spawn, "owner_subject", return_value="issuer|owner"), \
         patch.object(spawn, "_admin") as admin, \
         patch("app.eliot_auto_analysis.start_for_owner_task", return_value={
             "execution_started": True, "run_status": "completed", "reason": None,
         }) as auto:
        admin.return_value = MagicMock()
        out = spawn.spawn_and_start(org, "Revisar chats abiertos y plantillas", "aviso")
    assert out["task_id"] == task
    assert out["execution_started"] is True
    assert out["run_status"] == "completed"
    auto.assert_called_once()


def test_spawn_sin_trabajador():
    with patch.object(spawn, "pick_idle_worker", return_value=None):
        out = spawn.spawn_and_start(uuid4(), "Mejora")
    assert out["task_id"] is None and out["reason"] == "no_worker"


def test_confirm_mejora_dispara_spawn():
    from app import eliot_store_improve as improve
    notifier = MagicMock()
    org = str(uuid4())
    notifier.improve_pending = {
        "feed": {"db_url": "x"},
        "payload": {"accion": "tarea_mejora", "titulo": "Revisar chats", "detalle": "ok"},
        "resumen": "previa",
        "company": "Tienda",
        "org": org,
        "until": 9e12,
    }
    with patch("app.eliot_company_db.act", return_value={"ok": True, "hecho": True, "resumen": "Log ok."}), \
         patch("app.eliot_office_spawn.spawn_and_start", return_value={
             "task_id": "t1", "execution_started": True, "run_status": "completed", "reason": None,
         }) as sp:
        text = improve.confirm_pending(notifier, "sí")
    assert text and text.startswith("✅")
    assert "encargo arrancado" in text
    sp.assert_called_once()


def test_cancel_failed_tras_aviso():
    conn = MagicMock()
    conn.__enter__ = MagicMock(return_value=conn)
    conn.__exit__ = MagicMock(return_value=False)
    conn.execute.return_value.fetchall.return_value = [("id-1",), ("id-2",)]
    with patch.object(spawn, "_admin", return_value=conn):
        n = spawn.cancel_failed_tasks_after_notice(uuid4(), limit=10)
    assert n == 2


def test_reset_office_tasks_cancela_y_idle():
    conn = MagicMock()
    conn.__enter__ = MagicMock(return_value=conn)
    conn.__exit__ = MagicMock(return_value=False)
    cancelled = [("t1",), ("t2",), ("t3",)]
    idle = [("w1",)]
    conn.execute.return_value.fetchall.side_effect = [cancelled, idle]
    with patch.object(spawn, "_admin", return_value=conn):
        out = spawn.reset_office_tasks(uuid4())
    assert out["cancelled"] == 3 and out["workers_idle"] == 1 and out["reason"] is None
    assert conn.execute.call_count >= 2


def test_reset_office_sin_db():
    with patch.object(spawn, "_admin", return_value=None):
        out = spawn.reset_office_tasks(uuid4())
    assert out["reason"] == "no_db" and out["cancelled"] == 0


def test_settle_ready_drafts_cierra_pending():
    conn = MagicMock()
    conn.__enter__ = MagicMock(return_value=conn)
    conn.__exit__ = MagicMock(return_value=False)
    conn.execute.return_value.fetchall.return_value = [("t1",), ("t2",)]
    with patch.object(spawn, "_admin", return_value=conn):
        n = spawn.settle_ready_drafts(uuid4())
    assert n == 2


def test_complete_task_after_draft():
    conn = MagicMock()
    conn.__enter__ = MagicMock(return_value=conn)
    conn.__exit__ = MagicMock(return_value=False)
    conn.execute.return_value.fetchone.return_value = ("t1",)
    with patch.object(spawn, "_admin", return_value=conn):
        assert spawn.complete_task_after_draft(uuid4(), uuid4()) is True


def test_record_applied_complete_sin_analisis():
    org = uuid4()
    worker = str(uuid4())
    dept = str(uuid4())
    task = str(uuid4())
    conn = MagicMock()
    conn.__enter__ = MagicMock(return_value=conn)
    conn.__exit__ = MagicMock(return_value=False)
    conn.execute.return_value.fetchone.return_value = (task,)
    with patch.object(spawn, "pick_idle_worker", return_value=(worker, dept)), \
         patch.object(spawn, "_admin", return_value=conn), \
         patch("app.eliot_auto_analysis.start_for_owner_task") as auto:
        out = spawn.record_applied_complete(org, "Aplicado settings chat_auto_reply", "on")
    assert out["task_id"] == task and out["run_status"] == "completed"
    auto.assert_not_called()
