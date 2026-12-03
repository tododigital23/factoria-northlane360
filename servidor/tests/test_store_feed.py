from uuid import uuid4
from unittest.mock import patch

from app import eliot_store_feed as store
from app import eliot_portal_agents_api as portal


def test_profiles_tienen_pedidos_y_ventas():
    for profile in ("generic", "woocommerce", "prestashop", "whmcs"):
        watchers = store._watchers(profile, "td")
        assert any(w["id"] == "pedidos" for w in watchers)
        assert any(w["capacidad"] == "orders" for w in watchers)
        assert "ventas" in store._queries(profile)


def test_whmcs_detecta_tablas_y_sql():
    names = {"tblorders", "tblclients", "tblinvoices", "tbltickets", "tblconfiguration"}
    assert store.is_whmcs(names) is True
    assert store._shape_from_names(names)["profile"] == "whmcs"
    watchers = store._watchers("whmcs", "dh")
    assert "tblorders" in watchers[0]["sql"]
    assert "tblinvoices" in watchers[1]["sql"]
    assert "tbltickets" in watchers[2]["sql"]
    assert "tblinvoices" in store._queries("whmcs")["ventas"]


def test_probe_detecta_whmcs(monkeypatch):
    monkeypatch.setattr(
        "app.eliot_company_db.list_mysql_tables",
        lambda _u: ["tblorders", "tblclients", "tblinvoices", "tbltickets"],
    )
    shape = store.probe_store_shape("mysql://u:p@h/db")
    assert shape == {"profile": "whmcs", "table_prefix": "", "hpos": False}


def test_woocommerce_hpos_usa_wc_orders():
    watchers = store._watchers("woocommerce", "td", table_prefix="wp_", hpos=True)
    assert "wc_orders" in watchers[0]["sql"]
    assert "wp_posts" not in watchers[0]["sql"]
    assert "wc_orders" in store._queries("woocommerce", table_prefix="wp_", hpos=True)["ventas"]


def test_prefijo_custom_en_sql():
    watchers = store._watchers("woocommerce", "ab", table_prefix="xyz_")
    assert "xyz_posts" in watchers[0]["sql"]
    assert store._table_prefix("xyz_posts", "_posts") == "xyz_"
    assert store._table_prefix("wp_wc_orders", "_wc_orders") == "wp_"


def test_probe_store_shape_detecta_hpos(monkeypatch):
    monkeypatch.setattr("app.eliot_company_db.list_mysql_tables", lambda _u: ["wp_wc_orders", "wp_posts"])
    shape = store.probe_store_shape("mysql://u:p@h/db")
    assert shape == {"profile": "woocommerce", "table_prefix": "wp_", "hpos": True}


def test_probe_mysql_sin_tablas_prefiere_woocommerce():
    def boom(*_a, **_k):
        raise RuntimeError("no schema")
    from unittest.mock import patch
    with patch("app.eliot_company_db.list_mysql_tables", boom), patch("app.eliot_company_db.run_select", boom):
        shape = store.probe_store_shape("mysql://u:p@h/db")
    assert shape["profile"] == "woocommerce" and shape["table_prefix"] == "wp_"


def test_resolve_mysql_elige_el_perfil_con_mas_consultas(monkeypatch):
    def fake_score(_url, shape, _prefix, **_k):
        return 3 if shape["profile"] == "woocommerce" and not shape.get("hpos") else 0
    monkeypatch.setattr(store, "probe_store_shape", lambda *_a, **_k: {"profile": "generic", "table_prefix": "wp_", "hpos": False})
    monkeypatch.setattr(store, "score_shape", fake_score)
    shape = store.resolve_mysql_shape("mysql://u:p@h/db", "generic", "td")
    assert shape["profile"] == "woocommerce" and shape["hpos"] is False


def test_resolve_mysql_nunca_elige_generic_aunque_marque_puntos(monkeypatch):
    def fake_score(_url, shape, _prefix, **_k):
        return 2 if shape["profile"] == "generic" else 0
    monkeypatch.setattr(store, "probe_store_shape", lambda *_a, **_k: {"profile": "generic", "table_prefix": "wp_", "hpos": False})
    monkeypatch.setattr(store, "score_shape", fake_score)
    shape = store.resolve_mysql_shape("mysql://u:p@h/db", "generic", "td")
    assert shape["profile"] != "generic"


def test_resolve_mysql_prefiere_custom_si_tablas_lo_dicen(monkeypatch):
    monkeypatch.setattr(store, "probe_store_shape", lambda *_a, **_k: {"profile": "custom", "table_prefix": "wp_", "hpos": False})
    monkeypatch.setattr(store, "score_shape", lambda _u, shape, _p, **_k: 2 if shape["profile"] == "custom" else 0)
    shape = store.resolve_mysql_shape("mysql://u:p@h/db", "generic", "td")
    assert shape["profile"] == "custom"


def test_resolve_whmcs_preferred_sin_tablas_marca_missing(monkeypatch):
    monkeypatch.setattr("app.eliot_company_db.list_mysql_tables", lambda _u: ["wp_posts", "wp_options"])
    shape = store.resolve_mysql_shape("mysql://u:p@h/db", "whmcs", "np")
    assert shape["profile"] == "whmcs" and shape.get("tables_missing") is True


def test_resolve_whmcs_probed_ok(monkeypatch):
    monkeypatch.setattr(store, "probe_store_shape", lambda *_a, **_k: {"profile": "whmcs", "table_prefix": "", "hpos": False})
    monkeypatch.setattr("app.eliot_company_db.list_mysql_tables",
                        lambda _u: ["tblorders", "tblclients", "tblinvoices", "tbltickets"])
    monkeypatch.setattr("app.eliot_company_db.run_select", lambda *_a, **_k: [{"id": 1}])
    shape = store.resolve_mysql_shape("mysql://u:p@h/db", "generic", "np")
    assert shape == {"profile": "whmcs", "table_prefix": "", "hpos": False}


def test_detecta_tienda_custom_sin_wordpress():
    names = {"orders", "order_items", "chat_conversations", "products", "store_activity_log", "users"}
    assert store.is_custom_shop(names) is True
    assert store.is_custom_shop({"wp_posts", "orders"}) is False
    assert store._shape_from_names(names)["profile"] == "custom"
    # Netplayer: orders + end_clients sin chat/products.
    assert store.is_custom_shop({"orders", "end_clients", "users"}) is True
    assert store._shape_from_names({"orders", "end_clients"})["profile"] == "custom"


def test_profile_for_netplayer_es_custom_no_whmcs():
    assert store.profile_for(str(uuid4()), "Netplayer producción") == "custom"
    assert store.profile_for(str(uuid4()), "WHMCS billing") == "whmcs"


def test_watchers_custom_usa_chat_y_activity(monkeypatch):
    def cols(_url, table):
        return {
            "orders": {"id", "status", "created_at", "total"},
            "chat_conversations": {"id", "status", "updated_at"},
            "store_activity_log": {"id", "created_at", "resolved_at"},
        }.get(table, set())
    monkeypatch.setattr(store, "table_columns", cols)
    monkeypatch.setattr(store, "_table_alive", lambda _u, t: t in ("chat_conversations", "store_activity_log", "orders"))
    watchers = store._watchers_custom("mysql://u:p@h/db", "td")
    assert [w["id"] for w in watchers] == ["pedidos", "pagos", "fallos", "chats"]
    assert "chat_conversations" in watchers[-1]["sql"]
    assert "store_activity_log" in watchers[2]["sql"]


def test_watchers_custom_con_orders_sin_status_sigue_vigilando(monkeypatch):
    """Netplayer u otros: tabla orders sin columnas status/created_at estándar."""
    monkeypatch.setattr(store, "table_columns", lambda _u, t: {"id", "user_id", "amount"} if t == "orders" else set())
    monkeypatch.setattr(store, "_table_alive", lambda _u, t: t == "orders")
    watchers = store._watchers_custom("mysql://u:p@h/db", "np")
    assert any(w["id"] == "pedidos" for w in watchers)
    assert "FROM orders" in watchers[0]["sql"]
    assert store._queries_custom("mysql://u:p@h/db")["ventas"].lower().startswith("select count")


def test_fetch_ventas_custom_parte_altas_y_renovaciones_por_cliente(monkeypatch):
    monkeypatch.setattr(store, "table_columns", lambda _u, t: {
        "id", "user_id", "status", "created_at", "total",
    } if t == "orders" else set())
    calls = []

    def fake_select(_url, sql, params=None):
        calls.append(sql)
        if "NOT EXISTS" in sql:
            return [{"cobros": 2, "importe_eur": 100}]
        if "EXISTS" in sql and "NOT EXISTS" not in sql:
            return [{"cobros": 1, "importe_eur": 50}]
        return [{"cobros": 3, "importe_eur": 150}]

    monkeypatch.setattr("app.eliot_company_db.run_select", fake_select)
    out = store.fetch_ventas_custom("mysql://u:p@h/db")
    assert out["cobros"] == 3 and out["importe_eur"] == 150
    assert out["altas"] == {"cobros": 2, "importe_eur": 100.0}
    assert out["renovaciones"] == {"cobros": 1, "importe_eur": 50.0}
    assert any("NOT EXISTS" in s for s in calls)


def test_fetch_ventas_custom_usa_flag_is_renewal(monkeypatch):
    monkeypatch.setattr(store, "table_columns", lambda _u, t: {
        "id", "is_renewal", "created_at", "amount",
    } if t == "orders" else set())

    def fake_select(_url, sql, params=None):
        if "is_renewal" in sql:
            return [{"cobros": 1, "importe_eur": 80}]
        return [{"cobros": 3, "importe_eur": 200}]

    monkeypatch.setattr("app.eliot_company_db.run_select", fake_select)
    out = store.fetch_ventas_custom("mysql://u:p@h/db")
    assert out["altas"]["cobros"] == 2 and out["renovaciones"]["cobros"] == 1
    assert out["altas"]["importe_eur"] == 120.0


def test_company_db_ventas_custom_usa_fetch_shaped(monkeypatch):
    from app import eliot_company_db as cdb
    shaped = {"periodo": "hoy", "cobros": 2, "importe_eur": 300, "altas": {"cobros": 2, "importe_eur": 300}, "renovaciones": {"cobros": 0, "importe_eur": 0}}
    monkeypatch.setattr(store, "fetch_ventas_custom", lambda _u: shaped)
    feed = {"db_url": "mysql://u:p@h/db", "store_profile": "custom", "queries": {}}
    assert cdb.query(feed, "ventas", {"periodo": "hoy"}) == shaped


def test_profile_for_detecta_woo_en_etiqueta():
    assert store.profile_for(str(uuid4()), "WooCommerce producción") == "woocommerce"
    assert store.profile_for(str(uuid4()), "PrestaShop demo") == "prestashop"


def test_feed_for_cae_al_conector_si_no_hay_portal_env(monkeypatch):
    monkeypatch.delenv("ELIOT_PORTAL_FEEDS", raising=False)
    org = uuid4()
    fake = {"kind": "database", "db_url": "mysql://u:p@h/db", "secret": "x" * 32, "watchers": [], "queries": {}}
    with patch.object(store, "feed_from_connector", return_value=fake):
        # feed_for importa feed_from_connector dentro; hay que parcharlo en el módulo store
        with patch("app.eliot_store_feed.feed_from_connector", return_value=fake):
            assert portal.feed_for(org) == fake


def test_mysql_interval_conversion():
    sql = "SELECT id FROM orders WHERE paid_at < CURRENT_TIMESTAMP - INTERVAL '2 hours'"
    out = store._mysql_intervals(sql)
    assert "INTERVAL 2 HOUR" in out
