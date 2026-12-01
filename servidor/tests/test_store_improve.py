"""Mejora continua custom: allowlist FTP/settings y confirmación «sí»."""
from uuid import uuid4
from unittest.mock import MagicMock, patch

from app import eliot_connectors as conn
from app import eliot_store_improve as improve
from app import eliot_company_db as company


def test_safe_ftp_relpath_rechaza_dotdot_y_secretos():
    assert conn.safe_ftp_relpath("../x.php") is None
    assert conn.safe_ftp_relpath("/etc/passwd") is None
    assert conn.safe_ftp_relpath(".env") is None
    assert conn.safe_ftp_relpath("wp-config.php") is None
    assert conn.safe_ftp_relpath("lib/foo.exe") is None
    assert conn.safe_ftp_relpath("js/app.js", "public_html/tienda") == "public_html/tienda/js/app.js"
    assert conn.safe_ftp_relpath("readme.md") == "readme.md"


def test_settings_key_ok():
    assert improve.settings_key_ok("feature_banner") is True
    assert improve.settings_key_ok("ui_home_title") is True
    assert improve.settings_key_ok("chat_enabled") is True
    assert improve.settings_key_ok("api_key") is False
    assert improve.settings_key_ok("db_password") is False
    assert improve.settings_key_ok("x") is False


def test_draft_proposals_desde_avisos():
    summary = {
        "agents": [{
            "id": "chats", "name": "Vigilante de atencion", "state": "aviso",
            "notices": [{"code": "chats_pendientes", "title": "Hay chats abiertos"}],
        }],
    }
    feed = {"actions": {"settings_set": {}, "ftp_patch": {}, "tarea_mejora": {}}, "db_url": ""}
    with patch.object(improve, "read_setting_value", return_value=""), \
         patch.object(improve, "feed_has_ftp", return_value=False):
        props = improve.draft_proposals(summary, "Digital services llc", feed=feed)
    assert props and props[0]["accion"] == "settings_set"
    assert props[0]["datos"]["clave"] == "chat_auto_reply"
    assert props[0]["datos"]["valor"] == "on"


def test_draft_proposals_acepta_claves_es_de_company_db():
    summary = {
        "agentes": [{
            "id": "chats", "nombre": "Vigilante de atención", "estado": "alerta",
            "avisos": [{"clave": "chats_pendientes", "titulo": "1 chat pendiente"}],
        }],
    }
    feed = {"actions": {"settings_set": {}, "tarea_mejora": {}}, "db_url": ""}
    with patch.object(improve, "read_setting_value", return_value="on"), \
         patch.object(improve, "feed_has_ftp", return_value=False):
        # Ya están chat_auto_reply/chat_enabled/support_hours → cae a tarea.
        props = improve.draft_proposals(summary, "Digital services llc", feed=feed)
    assert props
    assert any(p["accion"] == "tarea_mejora" for p in props) or any(
        p["accion"] == "settings_set" for p in props
    )


def test_draft_proposals_pagos_propone_checkout_message():
    summary = {
        "agentes": [{
            "id": "pagos", "nombre": "Cobros", "estado": "aviso",
            "avisos": [{"clave": "pagos_fallidos", "titulo": "2 pagos fallidos"}],
        }],
    }
    feed = {"actions": improve.custom_improve_actions(), "db_url": "x"}
    with patch.dict("os.environ", {"ELIOT_COMPANY_DB_WRITES": "on"}), \
         patch.object(improve, "read_setting_value", return_value=""), \
         patch.object(improve, "feed_has_ftp", return_value=False):
        props = improve.draft_proposals(summary, "Tienda", feed=feed)
    assert props and props[0]["accion"] == "settings_set"
    assert props[0]["datos"]["clave"] == "checkout_message"


def test_draft_proposals_ftp_plantilla_si_hay_conector():
    summary = {
        "agents": [{
            "id": "chats", "name": "Atencion", "state": "aviso",
            "notices": [{"code": "chats_pendientes", "title": "chats"}],
        }],
    }
    feed = {"actions": {"settings_set": {}, "ftp_patch": {}, "tarea_mejora": {}}, "organization_id": "o"}
    with patch.object(improve, "read_setting_value", return_value="on"), \
         patch.object(improve, "feed_has_ftp", return_value=True):
        props = improve.draft_proposals(summary, "Tienda", feed=feed)
    assert any(p["accion"] == "ftp_patch" for p in props)
    ftp = next(p for p in props if p["accion"] == "ftp_patch")
    assert ftp["datos"]["ruta"] == "eliot-atencion-rapida.md"


def test_apply_tarea_mejora_crea_eliot_mejora_log(tmp_path):
    db = tmp_path / "shop.sqlite"
    url = "sqlite:///" + str(db)
    feed = {"db_url": url}
    with patch.object(improve, "writes_enabled", return_value=True):
        out = improve.apply_tarea_mejora(feed, {"titulo": "Revisar chats abiertos y plantillas", "detalle": "aviso"})
    assert out["ok"] is True and out["hecho"] is True
    assert "eliot_mejora_log" in out["resumen"]
    from sqlalchemy import create_engine, text
    eng = create_engine(url)
    with eng.connect() as c:
        n = c.execute(text("SELECT COUNT(*) FROM eliot_mejora_log")).scalar()
    assert n == 1


def test_custom_actions_requieren_writes(monkeypatch):
    monkeypatch.delenv("ELIOT_COMPANY_DB_WRITES", raising=False)
    assert improve.custom_improve_actions() == {}
    monkeypatch.setenv("ELIOT_COMPANY_DB_WRITES", "on")
    keys = set(improve.custom_improve_actions())
    assert keys == {"settings_set", "ftp_patch", "tarea_mejora"}


def test_act_settings_set_previa_y_bloquea_clave_mala(monkeypatch):
    monkeypatch.setenv("ELIOT_COMPANY_DB_WRITES", "on")
    feed = {
        "db_url": "sqlite:///:memory:",
        "actions": improve.custom_improve_actions(),
        "organization_id": str(uuid4()),
    }
    previa = company.act(feed, {"accion": "settings_set", "modo": "previa", "clave": "feature_banner", "valor": "on"})
    assert previa and previa["ok"] is True and previa["hecho"] is False and "feature_banner" in previa["resumen"]
    bad = company.act(feed, {"accion": "settings_set", "modo": "ejecutar", "clave": "api_secret", "valor": "x"})
    assert bad and bad["ok"] is False and bad["hecho"] is False


def test_confirm_pending_si_ejecuta():
    notifier = MagicMock()
    feed = {"db_url": "x", "actions": {}, "organization_id": str(uuid4())}
    notifier.improve_pending = {
        "feed": feed,
        "payload": {"accion": "tarea_mejora", "titulo": "Revisar chat", "detalle": "ok"},
        "resumen": "previa",
        "why": "Hay chats pendientes",
        "company": "Tienda",
        "org": "o",
        "until": 9e12,
    }
    with patch.object(company, "act", return_value={"ok": True, "hecho": True, "resumen": "Hecho mejora."}), \
         patch.object(improve, "log_applied_change"), \
         patch("app.eliot_office_spawn.spawn_and_start", return_value={
             "task_id": "t1", "execution_started": True, "run_status": "completed", "reason": None,
         }):
        text = improve.confirm_pending(notifier, "sí")
    assert text and text.startswith("✅") and notifier.improve_pending is None
    assert "Qué he tocado" in text and "Qué ha mejorado" in text
    assert "encargo arrancado" in text


def test_confirm_settings_anota_completed_sin_borrador():
    notifier = MagicMock()
    org = str(uuid4())
    notifier.improve_pending = {
        "feed": {"db_url": "x"},
        "payload": {"accion": "settings_set", "clave": "chat_auto_reply", "valor": "on"},
        "resumen": "previa",
        "why": "Chats pendientes",
        "company": "Tienda",
        "org": org,
        "before": "off",
        "until": 9e12,
    }
    with patch.object(company, "act", return_value={"ok": True, "hecho": True, "resumen": "Settings actualizado: chat_auto_reply."}), \
         patch.object(improve, "log_applied_change"), \
         patch.object(improve, "read_setting_value", return_value="on"), \
         patch("app.eliot_office_spawn.close_applied_pending_reviews", return_value=1) as close, \
         patch("app.eliot_office_spawn.record_applied_complete", return_value={
             "task_id": "done1", "execution_started": False, "run_status": "completed", "reason": None,
         }) as rec, \
         patch("app.eliot_office_spawn.spawn_and_start") as sp:
        text = improve.confirm_pending(notifier, "sí")
    assert "anotado como hecho" in text
    assert "No hace falta revisar borrador" in text
    close.assert_called_once()
    rec.assert_called_once()
    sp.assert_not_called()


def test_format_applied_report_settings():
    feed = {"db_url": "x"}
    with patch.object(improve, "read_setting_value", return_value="on"):
        text = improve.format_applied_report(
            company="Digital",
            payload={"accion": "settings_set", "clave": "chat_auto_reply", "valor": "on"},
            result={"ok": True, "hecho": True, "resumen": "Settings actualizado: chat_auto_reply."},
            why="Chats pendientes",
            before="off",
            feed=feed,
        )
    assert "Qué he tocado" in text
    assert "chat_auto_reply" in text
    assert "Antes: off" in text
    assert "Ahora: on" in text
    assert "Qué ha mejorado" in text


def test_confirm_pending_cancela_con_otro_texto():
    notifier = MagicMock()
    notifier.improve_pending = {
        "feed": {}, "payload": {}, "resumen": "x", "company": "T", "org": "o", "until": 9e12,
    }
    assert improve.confirm_pending(notifier, "estado") is None
    assert notifier.improve_pending is None
