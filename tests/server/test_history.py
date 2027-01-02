import hashlib
import json
import os
import sys

import pytest

from lenscheck.server import history, jobs

R = "acme/orders"


def _ep(writes=("Order",), line=3, route="orders/", handler="create"):
    nodes = [{"id": "route:" + route, "label": route, "type": "route"},
             {"id": "handler:" + handler, "label": handler, "type": "handler", "loc": f"orders/views.py:{line}"}]
    edges = [{"from": "route:" + route, "to": "handler:" + handler, "kind": "POST"}]
    for w in writes:
        nodes.append({"id": "table:" + w, "label": w, "type": "table", "loc": f"orders/views.py:{line + 1}", "kind": "write"})
        edges.append({"from": "handler:" + handler, "to": "table:" + w, "kind": "write"})
    return {"route": route, "handler": handler, "methods": ["POST"], "kind": "http", "auth": "none", "sev": "🟠",
            "why": "", "tags": ["open", "write"], "loc": f"orders/views.py:{line}", "unknowns": [], "enqueues": [],
            "graph": {"nodes": nodes, "edges": edges}}


def _map(sha, at, *eps, unread=()):
    return {"sha": sha, "computed_at": at, "engine": "5.7.0",
            "data": {"apps": [{"app": "orders", "endpoints": list(eps)}], "unread": list(unread)}}


def _put(store, rec, repo=R, branch=None):
    store.put(*jobs.target({"kind": "map", "repo": repo, "branch": branch}), rec)


def _fp(ep):
    return hashlib.sha256(history._canonical(ep).encode("utf-8")).hexdigest()


def test_facts_ignore_moves_and_count_multiplicity():
    assert history.facts(_ep(line=3)) == history.facts(_ep(line=90))
    assert ("Data", "write Refund") in (history.facts(_ep(("Order", "Refund"))) - history.facts(_ep()))
    doubled = _ep()
    doubled["graph"]["edges"].append({"from": "handler:create", "to": "table:Order", "kind": "write"})
    assert history.facts(doubled) != history.facts(_ep())


def test_versions_restart_compare_dedup_and_retention(tmp_path):
    store = jobs.Store(str(tmp_path / "results"))
    directory = str(tmp_path)
    conn = history.connect(directory)
    a, b = _ep(), _ep(("Order", "Refund"))
    rec_a = _map("s0", "2026-01-01T00:00:00Z", a)
    _put(store, rec_a)
    bookmark_id = history.save(conn, R, "", rec_a, a, "")
    _put(store, _map("s1", "2026-01-02T00:00:00Z", b))
    history.reconcile(conn, store, R, "")
    _put(store, _map("s2", "2026-01-03T00:00:00Z", a))
    history.reconcile(conn, store, R, "")
    history.reconcile(conn, store, R, "")
    rows = conn.execute("SELECT id, fingerprint FROM observations WHERE bookmark_id=? ORDER BY id",
                        (bookmark_id,)).fetchall()
    assert [r["fingerprint"] for r in rows] == [_fp(a), _fp(b), _fp(a)]
    assert len(rows) == 3
    conn.close()
    conn = history.connect(directory)
    assert conn.execute("SELECT COUNT(*) FROM observations WHERE bookmark_id=?", (bookmark_id,)).fetchone()[0] == 3
    diff = history.compare(conn, R, bookmark_id, before=rows[0]["id"], after=rows[1]["id"])
    assert any(c["category"] == "Data" and c["label"] == "write Refund" and c["change"] == "added"
               for c in diff["changes"])
    for i in range(40):
        _put(store, _map("more%d" % i, "2026-01-04T00:00:00Z", a))
        history.reconcile(conn, store, R, "")
    auto = conn.execute("SELECT COUNT(*) FROM observations WHERE bookmark_id=? AND source='auto'",
                        (bookmark_id,)).fetchone()[0]
    assert auto == history.KEEP
    row = conn.execute("SELECT baseline_id, reviewed_id FROM bookmarks WHERE id=?", (bookmark_id,)).fetchone()
    assert row["baseline_id"] == row["reviewed_id"] == rows[0]["id"]
    assert conn.execute("SELECT COUNT(*) FROM observations WHERE id=?", (rows[0]["id"],)).fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM payloads").fetchone()[0] == 1
    conn.close()


def test_migration_rolls_back_and_verifies(tmp_path, monkeypatch):
    legacy = tmp_path / "saved-apis.json"
    r2 = "acme/other"
    data = {
        R: [{"id": "1" * 24, "branch": "", "sha": "a1", "computed_at": "2026-01-01T00:00:00Z", "endpoint": _ep()},
            {"id": "2" * 24, "branch": "main", "sha": "a2", "computed_at": "2026-01-02T00:00:00Z",
             "endpoint": _ep(route="orders/main/")}],
        r2: [{"id": "3" * 24, "branch": "", "sha": "a3", "computed_at": "2026-01-03T00:00:00Z",
              "endpoint": _ep(route="other/")}],
    }
    legacy.write_text(json.dumps(data))
    original = legacy.read_bytes()
    store = jobs.Store(str(tmp_path / "results"))
    conn = history.connect(str(tmp_path))
    real_observe = history._observe
    calls = []

    def flaky(*args):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("boom")
        return real_observe(*args)

    monkeypatch.setattr(history, "_observe", flaky)
    with pytest.raises(RuntimeError):
        history.migrate(conn, str(legacy))
    assert conn.execute("SELECT COUNT(*) FROM bookmarks").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM meta").fetchone()[0] == 0
    assert legacy.read_bytes() == original
    monkeypatch.setattr(history, "_observe", real_observe)
    assert history.migrate(conn, str(legacy)) == 3
    for repo in (R, r2):
        views = history.views(conn, store, repo)
        expected = {item["id"]: item for item in data[repo]}
        assert {v["id"] for v in views} == set(expected)
        for view in views:
            item = expected[view["id"]]
            assert view["endpoint"] == item["endpoint"]
            assert view["baseline_id"] == view["reviewed_id"]
            assert view["watch"] is False
    counts = tuple(conn.execute("SELECT COUNT(*) FROM " + table).fetchone()[0]
                   for table in ("bookmarks", "observations", "payloads"))
    assert history.migrate(conn, str(legacy)) == 0
    assert tuple(conn.execute("SELECT COUNT(*) FROM " + table).fetchone()[0]
                 for table in ("bookmarks", "observations", "payloads")) == counts
    assert legacy.read_bytes() == original
    conn.close()


def test_states_and_watched_inbox(tmp_path):
    store = jobs.Store(str(tmp_path / "results"))
    conn = history.connect(str(tmp_path))
    ep = _ep()
    rec = _map("m0", "2026-01-01T00:00:00Z", ep)
    _put(store, rec, branch="main")
    bookmark_id = history.save(conn, R, "main", rec, ep, "main")
    history.set_watch(conn, R, bookmark_id, True)
    os.unlink(store._path(*jobs.target({"kind": "map", "repo": R, "branch": "main"})))
    view = history.views(conn, store, R)[0]
    assert view["state"] == "map_needed"
    _put(store, _map("m1", "2026-01-02T00:00:00Z", _ep(route="other/")), branch="main")
    assert history.views(conn, store, R)[0]["state"] == "not_observed"
    _put(store, _map("m2", "2026-01-03T00:00:00Z", _ep(route="other/"), unread=["x.py"]), branch="main")
    view = history.views(conn, store, R)[0]
    assert view["state"] == "needs_recheck" and view["state"] not in ("not_observed", "no_change")
    _put(store, _map("m3", "2026-01-04T00:00:00Z", _ep(("Order", "Refund"))), branch="main")
    history.reconcile(conn, store, R, "main")
    view = history.views(conn, store, R)[0]
    assert view["state"] == "changed" and view["categories"] == ["Call path", "Data"]
    assert history.inbox([view])["count"] == 1
    history.set_watch(conn, R, bookmark_id, False)
    unwatched = history.views(conn, store, R)[0]
    inbox = history.inbox([unwatched])
    assert inbox["count"] == 0 and not any(unwatched["id"] == r["id"]
                                          for group in (inbox["changes"], inbox["recheck"], inbox["map_needed"])
                                          for r in group)
    history.set_watch(conn, R, bookmark_id, True)
    history.set_cursor(conn, R, bookmark_id, "reviewed_id", view["latest_id"])
    assert history.views(conn, store, R)[0]["state"] == "no_change"
    conn.close()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_history_database_is_private(tmp_path):
    conn = history.connect(str(tmp_path))
    conn.close()
    assert oct(os.stat(tmp_path / "history.db").st_mode & 0o777) == "0o600"


def test_ownership_and_validation(tmp_path):
    other = "acme/other"
    conn = history.connect(str(tmp_path))
    bookmark = history.save(conn, R, "", _map("s1", "2026-01-01T00:00:00Z", _ep()), _ep(), "")
    other_bookmark = history.save(conn, other, "", _map("s2", "2026-01-01T00:00:00Z", _ep()), _ep(), "")
    obs = conn.execute("SELECT id FROM observations WHERE bookmark_id=?", (bookmark,)).fetchone()["id"]
    other_obs = conn.execute("SELECT id FROM observations WHERE bookmark_id=?", (other_bookmark,)).fetchone()["id"]
    with pytest.raises(ValueError):
        history.set_watch(conn, R, other_bookmark, True)
    with pytest.raises(ValueError):
        history.set_cursor(conn, R, other_bookmark, "reviewed_id", other_obs)
    with pytest.raises(ValueError):
        history.compare(conn, R, other_bookmark)
    with pytest.raises(ValueError):
        history.set_cursor(conn, R, bookmark, "reviewed_id", other_obs)
    with pytest.raises(ValueError):
        history.compare(conn, R, bookmark, before=obs, after=other_obs)
    with pytest.raises(ValueError):
        history.set_watch(conn, R, bookmark, on="yes")
    conn.close()


def _variant(ep, graph_add=None, **changes):
    out = json.loads(json.dumps(ep))
    out.update(changes)
    if graph_add:
        out["graph"]["nodes"] += graph_add["nodes"]
        out["graph"]["edges"] += graph_add["edges"]
    return out


def test_five_watched_examples_report_once_each_with_new_critical_first(tmp_path):
    store = jobs.Store(str(tmp_path / "results"))
    conn = history.connect(str(tmp_path))
    routes = ["payments/checkout/", "orders/delete/", "customers/profile/", "notifications/send/", "products/"]
    before = {r: _ep(route=r) for r in routes}
    before["orders/delete/"].update(auth="login_required", sev="🟡", tags=["write"])
    rec = _map("b0", "2026-02-01T00:00:00Z", *before.values())
    _put(store, rec)
    for r in routes:
        history.set_watch(conn, R, history.save(conn, R, "", rec, before[r], "main"), True)
    after = dict(before)
    after["payments/checkout/"] = _variant(before["payments/checkout/"], graph_add={
        "nodes": [{"id": "external:api.pay.example", "label": "api.pay.example", "type": "external",
                   "loc": "orders/views.py:9", "kind": "calls"}],
        "edges": [{"from": "handler:create", "to": "external:api.pay.example", "kind": "calls"}]})
    after["orders/delete/"] = _variant(before["orders/delete/"], auth="none", sev="🔴", tags=["open", "write"])
    after["customers/profile/"] = _variant(before["customers/profile/"], tags=["open", "write", "pii"],
                                           unknowns=["pii ?: reads Customer.email"])
    after["notifications/send/"] = _variant(
        before["notifications/send/"], enqueues=[{"task": "send_email", "writes": ["outbox"]}], graph_add={
            "nodes": [{"id": "async:send_email", "label": "send_email", "type": "async",
                       "loc": "orders/views.py:7", "kind": "dispatches"}],
            "edges": [{"from": "handler:create", "to": "async:send_email", "kind": "dispatches"}]})
    after["products/"] = _ep(route="products/", line=40)
    _put(store, _map("b1", "2026-02-02T00:00:00Z", *after.values()))
    history.reconcile(conn, store, R, "main")
    views = {v["route"]: v for v in history.views(conn, store, R)}
    box = history.inbox(list(views.values()))
    assert box["count"] == 4 and box["changes"][0]["route"] == "orders/delete/"
    assert {c["route"] for c in box["changes"]} == set(routes) - {"products/"}
    assert "Outgoing call" in views["payments/checkout/"]["categories"]
    assert {"Authentication", "Severity", "Tag"} <= set(views["orders/delete/"]["categories"])
    assert {"Tag", "Unresolved"} <= set(views["customers/profile/"]["categories"])
    assert "Background task" in views["notifications/send/"]["categories"]
    assert views["products/"]["state"] == "no_change"
    assert not any(r["route"] == "products/" for group in (box["changes"], box["recheck"], box["map_needed"])
                   for r in group)
    conn.close()


def test_a_map_older_than_the_checkout_never_claims_no_change(tmp_path):
    store = jobs.Store(str(tmp_path / "results"))
    conn = history.connect(str(tmp_path))
    rec = _map("s1", "2026-03-01T00:00:00Z", _ep())
    _put(store, rec)
    bookmark = history.save(conn, R, "", rec, _ep(), "main")
    history.set_watch(conn, R, bookmark, True)
    assert history.views(conn, store, R, lambda branch: "s1")[0]["state"] == "no_change"
    old = history.views(conn, store, R, lambda branch: "s2")[0]
    assert old["state"] == "map_needed" and old["stale"] and "changed since the last map" in old["reason"]
    assert history.inbox([old])["map_needed"][0]["id"] == bookmark
    assert history.views(conn, store, R, lambda branch: None)[0]["state"] == "map_needed"
    _put(store, _map("s3", "2026-03-02T00:00:00Z", _ep(("Order", "Refund"))))
    history.reconcile(conn, store, R, "main")
    changed = history.views(conn, store, R, lambda branch: "s4")[0]
    assert changed["state"] == "map_needed" and changed["stale"]
    assert history.inbox([changed])["count"] == 0
    conn.close()


def test_a_branch_switch_asks_before_comparing_across_branches(tmp_path):
    store = jobs.Store(str(tmp_path / "results"))
    conn = history.connect(str(tmp_path))
    rec = _map("w1", "2026-04-01T00:00:00Z", _ep())
    _put(store, rec)
    bookmark = history.save(conn, R, "", rec, _ep(), "main")
    history.set_watch(conn, R, bookmark, True)
    _put(store, _map("w2", "2026-04-02T00:00:00Z", _ep(line=7)))
    history.reconcile(conn, store, R, "feature")
    view = history.views(conn, store, R)[0]
    assert view["state"] == "branch_switched" and view["branch_switched"]
    assert "feature" in view["reason"] and "main" in view["reason"]
    box = history.inbox([view])
    assert box["count"] == 0 and [r["state"] for r in box["recheck"]] == ["branch_switched"]
    _put(store, _map("w3", "2026-04-03T00:00:00Z", _ep(("Order", "Refund"))))
    history.reconcile(conn, store, R, "feature")
    view = history.views(conn, store, R)[0]
    assert view["state"] == "branch_switched" and view["branch_switched"]
    assert history.inbox([view])["count"] == 0
    history.set_cursor(conn, R, bookmark, "baseline_id", view["latest_id"])
    history.set_cursor(conn, R, bookmark, "reviewed_id", view["latest_id"])
    view = history.views(conn, store, R)[0]
    assert view["state"] == "no_change" and not view["branch_switched"]
    conn.close()


def test_a_renamed_handler_keeps_its_history_and_a_moved_route_waits_for_a_relink(tmp_path):
    store = jobs.Store(str(tmp_path / "results"))
    conn = history.connect(str(tmp_path))
    rec = _map("r1", "2026-05-01T00:00:00Z", _ep(), _ep(route="other/", handler="other"))
    _put(store, rec)
    bookmark = history.save(conn, R, "", rec, _ep(), "")
    history.save(conn, R, "", rec, _ep(route="other/", handler="other"), "")
    _put(store, _map("r2", "2026-05-02T00:00:00Z", _ep(handler="create_order"), _ep(route="other/", handler="other")))
    history.reconcile(conn, store, R, "")
    view = next(v for v in history.views(conn, store, R) if v["id"] == bookmark)
    assert view["handler"] == "create_order" and len(view["versions"]) == 2 and view["state"] == "changed"
    _put(store, _map("r3", "2026-05-03T00:00:00Z", _ep(route="orders/new/", handler="create_order"),
                     _ep(route="other/", handler="other")))
    history.reconcile(conn, store, R, "")
    view = next(v for v in history.views(conn, store, R) if v["id"] == bookmark)
    assert view["state"] == "not_observed" and len(view["versions"]) == 2
    assert view["suggestions"] == [{"route": "orders/new/", "handler": "create_order", "methods": ["POST"]}]
    with pytest.raises(ValueError):
        history.relink(conn, store, R, bookmark, "nowhere/", "create_order", ["POST"])
    with pytest.raises(ValueError, match="already follows"):
        history.relink(conn, store, R, bookmark, "other/", "other", ["POST"])
    history.relink(conn, store, R, bookmark, "orders/new/", "create_order", ["POST"])
    history.reconcile(conn, store, R, "")
    view = next(v for v in history.views(conn, store, R) if v["id"] == bookmark)
    assert view["route"] == "orders/new/" and len(view["versions"]) == 3 and view["state"] == "changed"
    conn.close()


def test_compare_points_each_change_at_both_ends_of_its_path(tmp_path):
    store = jobs.Store(str(tmp_path / "results"))
    conn = history.connect(str(tmp_path))
    a, b = _ep(), _ep(("Order", "Refund"))
    b["auth"] = "login"
    rec_a = _map("s0", "2026-01-01T00:00:00Z", a)
    _put(store, rec_a)
    bookmark_id = history.save(conn, R, "", rec_a, a, "")
    _put(store, _map("s1", "2026-01-02T00:00:00Z", b))
    history.reconcile(conn, store, R, "")
    first, second = [r["id"] for r in conn.execute(
        "SELECT id FROM observations WHERE bookmark_id=? ORDER BY id", (bookmark_id,))]
    for before, after, change, state in ((first, second, "added", "added"), (second, first, "removed", "removed")):
        out = history.compare(conn, R, bookmark_id, before, after)
        by = {(c["category"], c["label"]): c for c in out["changes"]}
        nodes = {n["id"]: n.get("state") for n in out["graph"]["nodes"]}
        write = by[("Data", "write Refund")]
        assert write["change"] == change and set(write["ids"]) == {"table:Refund", "handler:create"}
        assert nodes["table:Refund"] == state
        path = by[("Call path", "handler:create → table:Refund (write)")]
        assert path["change"] == change and set(path["ids"]) == {"handler:create", "table:Refund"}
        assert all(set(c["ids"]) <= set(nodes) for c in out["changes"])
        assert by[("Authentication", "login")]["ids"] == [] and by[("Authentication", "none")]["ids"] == []
    conn.close()


def test_storage_previews_exactly_what_cleanup_removes(tmp_path):
    store = jobs.Store(str(tmp_path / "results"))
    conn = history.connect(str(tmp_path))
    other = "acme/other"
    routes = ("a/", "b/", "c/")
    rec = _map("s0", "2026-01-01T00:00:00Z", *[_ep(route=r) for r in routes])
    _put(store, rec)
    ids = {r: history.save(conn, R, "", rec, _ep(route=r), "") for r in routes}
    rec_o = _map("s0", "2026-01-01T00:00:00Z", _ep())
    _put(store, rec_o, repo=other)
    other_id = history.save(conn, other, "", rec_o, _ep(), "")
    for i in range(1, 6):
        _put(store, _map(f"s{i}", f"2026-01-0{i + 1}T00:00:00Z", *[_ep(route=r, line=3 + i) for r in routes]))
        history.reconcile(conn, store, R, "")
        if i <= 3:
            _put(store, _map(f"s{i}", f"2026-01-0{i + 1}T00:00:00Z", _ep(line=3 + i)), repo=other)
            history.reconcile(conn, store, other, "")

    def versions(bookmark_id):
        return [(r["id"], r["source"]) for r in conn.execute(
            "SELECT id, source FROM observations WHERE bookmark_id=? ORDER BY id", (bookmark_id,))]

    autos = [i for i, source in versions(ids["a/"]) if source == "auto"]
    assert len(autos) == 5
    history.set_cursor(conn, R, ids["a/"], "baseline_id", autos[1])
    history.set_cursor(conn, R, ids["a/"], "reviewed_id", autos[2])
    other_before = versions(other_id)
    payloads = conn.execute("SELECT COUNT(*) FROM payloads").fetchone()[0]
    before = history.storage(conn, R)
    assert before["bookmarks"] == 3 and before["versions"] == 18
    assert before["prunable"] == 10                      # a/: autos 1 and 4; b/ and c/: all but the latest
    assert before["bytes"] > 0 and before["prunable_bytes"] > 0
    assert history.cleanup(conn, R) == before["prunable"]
    kept = versions(ids["a/"])
    assert [i for i, source in kept if source == "saved"] and autos[1] in dict(kept) and autos[2] in dict(kept)
    assert kept[-1][0] == autos[-1] and len(kept) == 4
    assert all(len(versions(ids[r])) == 2 for r in ("b/", "c/"))
    assert history.compare(conn, R, ids["a/"], autos[1], autos[-1])["before"]["id"] == autos[1]
    after = history.storage(conn, R)
    assert after["prunable"] == 0 and after["prunable_bytes"] == 0 and after["versions"] == 8
    assert after["bytes"] <= before["bytes"]
    assert conn.execute("SELECT COUNT(*) FROM payloads").fetchone()[0] == payloads - 10
    assert versions(other_id) == other_before
    assert history.cleanup(conn, R) == 0
    assert history.storage(conn, "acme/none") == {"bytes": after["bytes"], "bookmarks": 0, "versions": 0,
                                                  "prunable": 0, "prunable_bytes": 0}
    conn.close()
