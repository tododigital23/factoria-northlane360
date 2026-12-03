"""Company-db ops documents: hosting DB is the source of truth, not GitHub."""
from unittest.mock import patch
from uuid import UUID

from app.eliot_store_planning_sources import document_sha, REF
from app.eliot_store_ops_reader import (
    StoreOpsError,
    read_authorized_document,
    read_store_ops_document,
    verify_store_document,
)

ORG = UUID("11111111-2222-4333-8444-555555555555")
REPO = "company-db/tienda"
PATH = "docs/ops/pedidos.md"


def _source():
    return {
        "kind": "database",
        "repository": REPO,
        "ref": REF,
        "prefix": "docs/ops/",
        "label": "tienda",
        "connector_kind": "mysql",
    }


def _feed():
    return {"kind": "database", "store_profile": "custom", "db_url": "mysql://x", "empresa": "tienda"}


def test_read_store_ops_uses_company_db_not_github():
    sha = document_sha(ORG, PATH)
    with patch("app.eliot_store_ops_reader.company_db_source", return_value=_source()), \
         patch("app.eliot_store_feed.feed_from_connector", return_value=_feed()), \
         patch("app.eliot_company_db.summary", return_value=({
             "agentes": [{"nombre": "Pedidos", "estado": "ok", "avisos": []}]
         }, None)), \
         patch("app.eliot_company_db.query", return_value={"cobros": 3, "importe_eur": "12.00"}):
        doc = read_store_ops_document(ORG, REPO, PATH)
    assert doc["repository"] == REPO
    assert doc["path"] == PATH
    assert doc["ref"] == REF
    assert doc["sha"] == sha
    assert doc["read_only"] is True
    assert "Pedidos" in doc["content"]
    assert "base de datos" in doc["content"].lower() or "hosting" in doc["content"].lower()


def test_snapshot_incluye_detalle_consulta_fallida_y_tablas():
    feed = {**_feed(), "store_profile": "whmcs", "db_url": "mysql://u:p@h/db"}
    summary = {"agentes": [{
        "nombre": "Vigilante de pedidos", "estado": "error",
        "avisos": [{"nivel": "info", "clave": "consulta_fallida", "n": 1, "refs": [],
                    "titulo": "No pude consultar la tienda",
                    "propuesta": "No existe la tabla consultada"}],
    }]}
    with patch("app.eliot_store_ops_reader.company_db_source", return_value=_source()), \
         patch("app.eliot_store_feed.feed_from_connector", return_value=feed), \
         patch("app.eliot_company_db.summary", return_value=(summary, None)), \
         patch("app.eliot_company_db.query", return_value=None), \
         patch("app.eliot_company_db.list_mysql_tables", return_value=["tblorders", "tblinvoices", "tbltickets"]):
        doc = read_store_ops_document(ORG, REPO, PATH)
    assert "consulta_fallida" in doc["content"]
    assert "No existe la tabla" in doc["content"]
    assert "tblorders" in doc["content"]
    assert "Detalle de avisos" in doc["content"]


def test_verify_store_document_accepts_planning_fingerprint():
    sha = document_sha(ORG, PATH)
    doc = {
        "repository": REPO, "path": PATH, "ref": REF, "sha": sha,
        "content": "# Pedidos\n", "read_only": True, "sent_to_model": False,
    }
    assert verify_store_document(doc, REPO, PATH, sha) == len("# Pedidos\n".encode())


def test_verify_rejects_wrong_sha():
    sha = document_sha(ORG, PATH)
    doc = {
        "repository": REPO, "path": PATH, "ref": REF, "sha": "a" * 40,
        "content": "x", "read_only": True,
    }
    try:
        verify_store_document(doc, REPO, PATH, sha)
        assert False, "expected StoreOpsError"
    except StoreOpsError as exc:
        assert str(exc) == "revision_mismatch"


def test_read_authorized_routes_company_db():
    with patch("app.eliot_store_ops_reader.read_store_ops_document", return_value={"repository": REPO}) as rd, \
         patch("app.eliot_github_reader.read_document") as gh:
        out = read_authorized_document(ORG, REPO, PATH)
    assert out["repository"] == REPO
    rd.assert_called_once()
    gh.assert_not_called()


def test_read_authorized_routes_github():
    with patch("app.eliot_github_reader.read_document", return_value={"repository": "o/r"}) as gh:
        out = read_authorized_document(ORG, "owner/repo", "docs/a.md")
    assert out["repository"] == "o/r"
    gh.assert_called_once_with(str(ORG), "owner/repo", "docs/a.md")
