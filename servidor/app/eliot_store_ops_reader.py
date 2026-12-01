"""Lee documentos operativos desde la base de la empresa (hosting), no desde GitHub.

Cuando hay conector MySQL/MariaDB configurado, las tareas company-db/* deben
usar estas lecturas. El SHA es la huella de planificación (org+path), no un blob Git.
"""
from __future__ import annotations

from uuid import UUID

from app.eliot_store_planning_sources import (
    REF,
    STORE_DOCUMENTS,
    canonical_store_path,
    company_db_source,
    document_sha,
)


class StoreOpsError(Exception):
    """Fuente de tienda no disponible o ruta no autorizada."""


def _title_for(path: str) -> str:
    for p, title in STORE_DOCUMENTS:
        if p == path:
            return title
    return path


def _render_section(title: str, lines: list[str]) -> str:
    body = "\n".join(f"- {ln}" for ln in lines[:40]) if lines else "- (sin datos en esta consulta)"
    return f"## {title}\n{body}\n"


def _snapshot_from_feed(feed: dict, path: str) -> str:
    """Markdown acotado a partir del feed de la tienda (consultas allowlisted)."""
    from app import eliot_company_db as cdb

    title = _title_for(path)
    chunks = [
        f"# {_title_for(path)}",
        "",
        "Fuente: base de datos de la empresa (conector hosting). Solo lectura.",
        f"Perfil: {feed.get('store_profile') or 'desconocido'}.",
        "",
    ]
    # Resumen de agentes/vigilantes (mismo contrato que Operación tienda).
    try:
        summary, err = cdb.summary(feed)
    except Exception:
        summary, err = None, "summary_failed"
    if summary and isinstance(summary.get("agentes"), list):
        lines = []
        for a in summary["agentes"][:12]:
            if not isinstance(a, dict):
                continue
            name = str(a.get("nombre") or a.get("id") or "agente")[:80]
            state = str(a.get("estado") or "?")[:40]
            n = 0
            for av in a.get("avisos") or []:
                if isinstance(av, dict):
                    n += int(av.get("n") or 0)
            lines.append(f"{name}: {state}" + (f" ({n} avisos)" if n else ""))
        chunks.append(_render_section("Vigilancia", lines))
    elif err:
        chunks.append(_render_section("Vigilancia", [f"No disponible ({err})"]))

    # Cifras del día cuando el path es reporte o pedidos.
    if path in ("docs/ops/reporte-diario.md", "docs/ops/pedidos.md", "docs/ops/mejora-continua.md"):
        try:
            ventas = cdb.query(feed, "ventas", {"periodo": "hoy"})
        except Exception:
            ventas = None
        if isinstance(ventas, dict):
            lines = [
                f"Cobros hoy: {ventas.get('cobros')}",
                f"Importe: {ventas.get('importe_eur')}",
            ]
            altas = ventas.get("altas") if isinstance(ventas.get("altas"), dict) else {}
            ren = ventas.get("renovaciones") if isinstance(ventas.get("renovaciones"), dict) else {}
            if altas:
                lines.append(f"Altas/clientes nuevos: {altas.get('cobros')} ({altas.get('importe_eur')})")
            if ren:
                lines.append(f"Renovaciones: {ren.get('cobros')} ({ren.get('importe_eur')})")
            chunks.append(_render_section("Ventas", [str(x) for x in lines]))

    if path == "docs/ops/mejora-continua.md":
        chunks.append(_render_section(
            "Mejora",
            ["Usa estos datos para proponer mejoras de sistema (settings/FTP) con confirmación «sí» en Telegram."],
        ))

    text = "\n".join(chunks).strip() + "\n"
    # Límite alineado con el análisis documental.
    return text[:12000]


def read_store_ops_document(organization_id: str | UUID, repository: str, path: str) -> dict:
    """Devuelve {repository, path, ref, sha, content, read_only, sent_to_model} desde MySQL."""
    org = UUID(str(organization_id))
    path = canonical_store_path(path)
    source = company_db_source(org)
    if not source or source["repository"] != repository:
        raise StoreOpsError("company_db_unavailable")
    allowed = {p for p, _ in STORE_DOCUMENTS}
    if path not in allowed:
        raise StoreOpsError("path_not_allowed")

    from app.eliot_store_feed import feed_from_connector
    feed = feed_from_connector(org)
    if not feed or feed.get("kind") != "database":
        raise StoreOpsError("feed_unavailable")

    content = _snapshot_from_feed(feed, path)
    return {
        "repository": repository,
        "path": path,
        "ref": REF,
        "sha": document_sha(org, path),
        "content": content,
        "read_only": True,
        "sent_to_model": False,
    }


def verify_store_document(document: dict, repository: str, path: str, sha: str) -> int:
    """Comprueba identidad company-db (sin exigir hash blob de Git)."""
    path = canonical_store_path(path)
    if not isinstance(document, dict):
        raise StoreOpsError("invalid_document")
    if document.get("repository") != repository or canonical_store_path(str(document.get("path") or "")) != path:
        raise StoreOpsError("invalid_document")
    if document.get("ref") != REF or str(document.get("sha") or "").casefold() != sha.casefold():
        raise StoreOpsError("revision_mismatch")
    if not isinstance(document.get("content"), str) or document.get("read_only") is not True:
        raise StoreOpsError("invalid_document")
    return len(document["content"].encode("utf-8"))


def read_authorized_document(organization_id: str | UUID, repository: str, path: str) -> dict:
    """GitHub o company-db según el repositorio."""
    if isinstance(repository, str) and repository.startswith("company-db/"):
        return read_store_ops_document(organization_id, repository, path)
    from app.eliot_github_reader import read_document
    return read_document(str(organization_id), repository, path)
