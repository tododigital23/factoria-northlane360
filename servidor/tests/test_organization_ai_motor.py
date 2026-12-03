"""Motor IA por empresa (044): flag BD + API holding GET/POST /ai-motor."""
from contextlib import contextmanager
from unittest.mock import MagicMock, patch
from uuid import UUID

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app import eliot_analysis_executor as engine
from app import eliot_holding_api as api

ORG = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
OWNER = "https://t.example.com|auth0|jefe"


def platform_env(**extra):
    base = {
        "ELIOT_ANALYSIS_EXECUTOR_ENABLED": "true",
        "ELIOT_OPENAI_ENABLED": "true",
        "OPENAI_API_KEY": "ci-test-only",
        "ELIOT_OPENAI_MODEL": "gpt-6-luna",
        "ELIOT_OPENAI_ALLOWED_ORGANIZATIONS": "",
    }
    base.update(extra)
    return base


def test_executor_allowlist_compat_still_works():
    with patch.dict("os.environ", platform_env(ELIOT_OPENAI_ALLOWED_ORGANIZATIONS=str(ORG)), clear=True), \
         patch.object(engine, "_db_motor_enabled", return_value=False) as db:
        assert engine.is_enabled_for(str(ORG)) is True
        db.assert_not_called()  # allowlist gana sin tocar BD


def test_executor_enabled_via_db_flag_without_allowlist():
    with patch.dict("os.environ", platform_env(), clear=True), \
         patch.object(engine, "_db_motor_enabled", return_value=True):
        assert engine.is_enabled_for(str(ORG)) is True


def test_db_motor_uses_security_definer_not_rls_table_select():
    """Regression: SELECT directo a organization_ai_motor falla con RLS; hay que usar la función."""
    conn = MagicMock()
    def execute(sql, params=None):
        cur = MagicMock()
        if "to_regprocedure" in sql:
            cur.fetchone.return_value = ("eliot.organization_ai_motor_enabled(uuid)",)
        elif "organization_ai_motor_enabled" in sql:
            cur.fetchone.return_value = (True,)
        else:
            cur.fetchone.return_value = None
        return cur
    conn.execute.side_effect = execute
    with patch("app.eliot_db.identity_params", side_effect=RuntimeError("skip-identity")), \
         patch("app.eliot_store_feed._admin_connect", return_value=conn):
        assert engine._db_motor_enabled(str(ORG)) is True
    sqls = [c.args[0] for c in conn.execute.call_args_list]
    assert any("organization_ai_motor_enabled" in s for s in sqls)
    assert not any("FROM eliot.organization_ai_motor WHERE" in s for s in sqls)
    conn.close.assert_called_once()


def test_db_motor_prefers_identity_connection_like_ui_toggle():
    cur = MagicMock()
    cur.fetchone.side_effect = [
        ("eliot.organization_ai_motor_enabled(uuid)",),
        (True,),
    ]
    @contextmanager
    def fake_connect(**_kwargs):
        conn = MagicMock()
        @contextmanager
        def cursor():
            yield cur
        conn.cursor = cursor
        yield conn
    with patch("app.eliot_db.identity_params", return_value={"host": "x", "engine": "postgresql"}), \
         patch("app.eliot_db.connect", fake_connect), \
         patch("app.eliot_store_feed._admin_connect") as admin:
        assert engine._db_motor_enabled(str(ORG)) is True
    admin.assert_not_called()


def test_executor_db_off_and_empty_allowlist_blocks():
    with patch.dict("os.environ", platform_env(), clear=True), \
         patch.object(engine, "_db_motor_enabled", return_value=False), \
         patch("app.eliot_analysis_executor.urllib.request.urlopen") as call:
        assert engine.is_enabled_for(str(ORG)) is False
        assert engine.generate_draft(str(ORG), "Revisar documentación") == (None, "provider_error")
        call.assert_not_called()


def test_executor_platform_off_ignores_db_flag():
    with patch.dict("os.environ", platform_env(ELIOT_ANALYSIS_EXECUTOR_ENABLED="false"), clear=True), \
         patch.object(engine, "_db_motor_enabled", return_value=True) as db:
        assert engine.is_enabled_for(str(ORG)) is False
        db.assert_not_called()


def _ai_motor_cursor(state, installed=True, set_result=None):
    cur, last = MagicMock(), {}

    def execute(sql, params=None):
        last["sql"], last["params"] = sql, params
        if "owner_set_organization_ai_motor" in sql and set_result is None:
            state["on"] = params[1]

    cur.execute.side_effect = execute

    def fetchone():
        sql = last["sql"]
        if "to_regprocedure" in sql:
            return ("eliot.fn",) if installed else (None,)
        if "has_function_privilege" in sql:
            return (True,) if installed else (False,)
        if "owner_set_organization_ai_motor" in sql:
            return (set_result if set_result is not None else {
                "organization_id": str(ORG), "enabled": state["on"], "changed": True,
            },)
        return ({"organization_id": str(ORG), "enabled": state["on"], "updated_at": "2026-12-03T12:00:00+00:00"},)

    cur.fetchone.side_effect = fetchone

    @contextmanager
    def cursor(_subject):
        yield cur
    return cursor


def test_ai_motor_http_get_post():
    state = {"on": False}
    cursor = _ai_motor_cursor(state)
    app = FastAPI()
    app.include_router(api.router)
    with patch.object(api, "_cursor", cursor), patch.object(api, "_owner", return_value=OWNER):
        c = TestClient(app)
        g = c.get(f"/v1/me/organizations/{ORG}/ai-motor")
        assert g.status_code == 200 and g.json() == {
            "organization_id": str(ORG), "available": True, "enabled": False,
            "updated_at": "2026-12-03T12:00:00+00:00",
        }
        r = c.post(f"/v1/me/organizations/{ORG}/ai-motor", json={"enabled": True})
        assert r.status_code == 200
        body = r.json()
        assert body["enabled"] is True and body["changed"] is True and body["available"] is True
        assert "updated_at" in body  # la UI de Gestionar empresa lo exige para confirmar
        assert c.post(f"/v1/me/organizations/{ORG}/ai-motor", json={"enabled": False}).json()["enabled"] is False
        for bad in ({}, {"enabled": "si"}, {"enabled": 1}, {"enabled": True, "x": 1}):
            assert c.post(f"/v1/me/organizations/{ORG}/ai-motor", json=bad).status_code == 422


def test_ai_motor_unavailable_without_migration():
    cursor = _ai_motor_cursor({"on": True}, installed=False)
    app = FastAPI()
    app.include_router(api.router)
    with patch.object(api, "_cursor", cursor), patch.object(api, "_owner", return_value=OWNER):
        c = TestClient(app)
        assert c.get(f"/v1/me/organizations/{ORG}/ai-motor").json()["available"] is False
        assert c.post(f"/v1/me/organizations/{ORG}/ai-motor", json={"enabled": True}).status_code == 503


def test_ai_motor_post_unconfirmed_is_503():
    cursor = _ai_motor_cursor({"on": False}, set_result={"organization_id": str(ORG), "enabled": False})
    app = FastAPI()
    app.include_router(api.router)
    with patch.object(api, "_cursor", cursor), patch.object(api, "_owner", return_value=OWNER):
        assert TestClient(app).post(f"/v1/me/organizations/{ORG}/ai-motor", json={"enabled": True}).status_code == 503


def test_ai_motor_requires_owner_before_storage():
    app = FastAPI()
    app.include_router(api.router)
    with patch.object(api, "_owner", side_effect=HTTPException(403)), patch.object(api, "_cursor") as db:
        assert TestClient(app).post(f"/v1/me/organizations/{ORG}/ai-motor", json={"enabled": True}).status_code == 403
    db.assert_not_called()
