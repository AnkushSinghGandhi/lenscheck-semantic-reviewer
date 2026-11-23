"""The runtime SQL evidence producer: pure SQL/handler/aggregation logic plus the one contract that
matters — the evidence it writes must join to a static endpoint by handler and confirm its DB edge."""
import json
from types import SimpleNamespace

import runtime_merge
from runtime_capture import sqlobs


def test_parse_sql_primary_table_and_verb():
    assert sqlobs.parse_sql('SELECT * FROM "orders_order" WHERE id=1') == ("read", "orders_order")
    assert sqlobs.parse_sql("INSERT INTO orders_order (id) VALUES (1)") == ("write", "orders_order")
    assert sqlobs.parse_sql("UPDATE orders_order SET status='x'") == ("write", "orders_order")
    assert sqlobs.parse_sql("DELETE FROM `orders_order` WHERE id=1") == ("write", "orders_order")
    assert sqlobs.parse_sql("CREATE TABLE orders_order (id int)") == (None, None)


def test_parse_sql_skips_non_crud():
    for sql in ("PRAGMA foreign_keys=ON", "BEGIN", "SAVEPOINT s1", "  ", "not sql at all"):
        assert sqlobs.parse_sql(sql) == (None, None)


def test_handler_name_plain_and_cbv():
    assert sqlobs.handler_name(None) is None

    def create_order():
        pass

    create_order.__module__ = "orders.views"
    create_order.__qualname__ = "create_order"
    assert sqlobs.handler_name(create_order) == "orders.views.create_order"

    class CreateOrder:
        pass

    CreateOrder.__module__ = "orders.views"
    CreateOrder.__qualname__ = "CreateOrder"
    assert sqlobs.handler_name(SimpleNamespace(view_class=CreateOrder)) == "orders.views.CreateOrder"


def test_records_grouped_into_db_observations():
    records = [("orders_order", "write", "default"), ("orders_order", "write", "default"),
               ("orders_order", "read", "default")]
    obs = sqlobs.records_to_obs("orders.views.CreateOrder", records)
    assert {(o["target"], o["op"], o["n"]) for o in obs} == {("orders_order", "write", 2),
                                                             ("orders_order", "read", 1)}
    assert all(o["handler"] == "orders.views.CreateOrder" for o in obs)
    assert sqlobs.records_to_obs(None, records) == []


def test_merge_observations_sums_and_drops_non_db():
    a = [{"handler": "m.v.f", "kind": "db", "target": "t", "op": "read", "database": "default", "n": 2}]
    b = [{"handler": "m.v.f", "kind": "db", "target": "t", "op": "read", "database": "default", "n": 3},
         {"handler": "m.v.f", "kind": "external", "target": "x", "n": 9},
         {"handler": "m.v.f", "target": "no-kind", "n": 1}]
    merged = sqlobs.merge_observations(a, b)
    assert len(merged) == 1 and merged[0]["n"] == 5


def test_write_evidence_round_trip_accumulates(tmp_path):
    path = str(tmp_path / "ev.json")
    sqlobs.write_evidence(path, "orders.views.CreateOrder", [("orders_order", "write", "default")])
    sqlobs.write_evidence(path, "orders.views.CreateOrder", [("orders_order", "write", "default")])
    with open(path) as f:
        loaded = json.load(f)
    assert len(loaded) == 1 and loaded[0]["n"] == 2


def test_write_evidence_none_handler_writes_nothing(tmp_path):
    path = str(tmp_path / "ev.json")
    sqlobs.write_evidence(path, None, [("orders_order", "write", "default")])
    assert not tmp_path.joinpath("ev.json").exists()


def test_corrupt_evidence_file_is_treated_as_empty(tmp_path):
    path = tmp_path / "ev.json"
    path.write_text("{not json")
    sqlobs.write_evidence(str(path), "m.v.f", [("t", "read", "default")])
    assert json.loads(path.read_text())[0]["target"] == "t"


def test_written_observations_carry_no_route_and_are_db(tmp_path):
    path = str(tmp_path / "ev.json")
    sqlobs.write_evidence(path, "orders.views.CreateOrder", [("orders_order", "write", "default")])
    with open(path) as f:
        loaded = json.load(f)
    assert loaded and all("route" not in o and o["kind"] == "db" for o in loaded)


def test_producer_consumer_contract_confirms_static_edge(tmp_path):
    ep = {"route": "options/x/", "handler": "CreateOrder", "file": "orders/views.py",
          "methods": ["POST"], "tables": {"Order": {"table": "orders_order"}},
          "e3_db_tables": {"status": "⚠", "items": ["Order:write @ orders/views.py:10"], "note": ""}}
    path = str(tmp_path / "ev.json")
    sqlobs.write_evidence(path, "orders.views.CreateOrder", [("orders_order", "write", "default")])
    with open(path) as f:
        loaded = json.load(f)
    merged = runtime_merge.merge([ep], loaded)
    assert merged[0]["e3_db_tables"]["status"] == "✓"
