import hashlib
import json
import os

import pytest

from lenscheck.server import history, jobs

R = "acme/orders"


def _ep(writes=("Order",), line=3, route="orders/"):
    nodes = [{"id": "route:" + route, "label": route, "type": "route"},
             {"id": "handler:create", "label": "create", "type": "handler", "loc": f"orders/views.py:{line}"}]
    edges = [{"from": "route:" + route, "to": "handler:create", "kind": "POST"}]
    for w in writes:
        nodes.append({"id": "table:" + w, "label": w, "type": "table", "loc": f"orders/views.py:{line + 1}", "kind": "write"})
        edges.append({"from": "handler:create", "to": "table:" + w, "kind": "write"})
    return {"route": route, "handler": "create", "methods": ["POST"], "kind": "http", "auth": "none", "sev": "🟠",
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
