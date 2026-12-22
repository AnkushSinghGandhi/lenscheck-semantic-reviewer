"""Tracked findings on the dashboard: track one from the Audit, mark it resolved, and recheck that a fresh audit no
longer has it. Only a recheck verifies; a fix that leaves the finding at 🟠 or worse is not one (D25)."""
import json
import time

from lenscheck.server import jobs as jobs_mod
from lenscheck.server.jobs import recheck_verdict
from test_jobs import ENGINEER, VIEWER, Fake, _hosted, _post
from test_serve_dashboard import _get, stop  # noqa: F401

ROW = {"kind": "endpoint", "route": "orders/", "handler": "OrderView", "sev": "🔴", "why": "open + DB write: Order",
       "loc": "orders/views.py:3"}
TRACK = {"action": "track", "repo": "acme/shop", "branch": "", "sha": "a" * 40, "row": ROW}


def _rows(**change):
    return [dict(ROW, **change)]


def test_a_finding_is_fixed_only_below_high_and_gone_when_its_endpoint_is():
    assert recheck_verdict(ROW, _rows())["verdict"] == "still"
    assert recheck_verdict(ROW, _rows(sev="🟠", why="verify login")) == {"verdict": "still", "sev": "🟠",
                                                                        "why": "verify login"}   # better, not fixed
    assert recheck_verdict(ROW, _rows(sev="🟡"))["verdict"] == "fixed"
    assert recheck_verdict(ROW, _rows(handler="Renamed"))["verdict"] == "still"    # same route, handler renamed
    assert recheck_verdict(ROW, _rows(route="other/"))["verdict"] == "gone"
    assert recheck_verdict(dict(ROW, sev="🟡"), _rows(sev="🟡"))["verdict"] == "still"   # a tracked 🟡 needs 🟢
    assert recheck_verdict(dict(ROW, sev="🟡"), _rows(sev="🟢"))["verdict"] == "fixed"
    rule = {"kind": "rule", "rule": "auth-before-write", "route": "orders/", "sev": "🔴"}
    assert recheck_verdict(rule, [dict(rule, why="x")])["verdict"] == "still"
    assert recheck_verdict(rule, _rows())["verdict"] == "fixed"                    # the endpoint stays, the break is gone


def _items(httpd):
    code, body = _get(httpd, "/api/tracked", ENGINEER)
    assert code == 200, body
    return json.loads(body)["items"]


def _settled(httpd):
    for _ in range(250):
        items = _items(httpd)
        if all((it.get("recheck") or {}).get("state") != "pending" for it in items):
            return items
        time.sleep(0.02)
    raise AssertionError("the recheck never settled")


def test_track_resolve_and_a_recheck_that_reopens_then_verifies(tmp_path, stop):
    fake = Fake({"rows": _rows()})
    httpd, jobs, _ = _hosted(tmp_path, stop, fake=fake)
    assert _post(httpd, "/api/tracked", TRACK, VIEWER)[0] == 403                    # the engineer role, like Audit
    assert _get(httpd, "/api/tracked", VIEWER)[0] == 403
    assert _post(httpd, "/api/tracked", TRACK, ENGINEER, ctype=None)[0] == 415
    assert _post(httpd, "/api/tracked", dict(TRACK, repo="evil/x"), ENGINEER)[0] == 403
    code, out = _post(httpd, "/api/tracked", TRACK, ENGINEER)
    assert code == 200 and out["items"][0]["status"] == "open" and out["items"][0]["by"] == "ana", out
    assert _post(httpd, "/api/tracked", TRACK, ENGINEER)[0] == 409                  # tracked once
    tid = out["items"][0]["id"]
    code, out = _post(httpd, "/api/tracked", {"action": "resolve", "id": tid, "note": "added login"}, ENGINEER)
    assert out["items"][0]["status"] == "resolved" and out["items"][0]["note"] == "added login"

    # the code still has it: a person said resolved, the recheck says open
    assert _post(httpd, "/api/tracked", {"action": "recheck", "id": tid}, ENGINEER)[0] == 200
    it = _settled(httpd)[0]
    assert it["status"] == "open" and it["recheck"]["verdict"] == "still" and it["recheck"]["sha"] == "a" * 40, it

    # fixed on a newer commit: verified, at that commit
    fake.sha, fake.data = "b" * 40, {"rows": _rows(sev="🟡", why="login required")}
    jobs.forced.clear()                                                             # the one-a-minute throttle
    assert _post(httpd, "/api/tracked", {"action": "recheck", "id": tid}, ENGINEER)[0] == 200
    it = _settled(httpd)[0]
    assert it["status"] == "verified" and it["recheck"]["verdict"] == "fixed" and it["recheck"]["sha"] == "b" * 40
    assert [h["event"] for h in it["history"]] == ["tracked", "resolved", "recheck asked", "still",
                                                   "recheck asked", "fixed"]
    assert _post(httpd, "/api/tracked", {"action": "recheck", "id": tid}, ENGINEER)[0] == 429   # a moment ago
    assert _post(httpd, "/api/tracked", {"action": "reopen", "id": tid}, ENGINEER)[1]["items"][0]["status"] == "open"
    assert _post(httpd, "/api/tracked", {"action": "remove", "id": tid}, ENGINEER)[1]["items"] == []
    assert _post(httpd, "/api/tracked", {"action": "remove", "id": tid}, ENGINEER)[0] == 404


def test_a_recheck_survives_a_restart_and_a_damaged_file_is_never_overwritten(tmp_path, stop):
    httpd, jobs, _ = _hosted(tmp_path, stop, fake=Fake())
    spec = {"kind": "audit", "repo": "acme/shop", "branch": None}
    jobs.store.put(*jobs_mod.target(spec), {"sha": "c" * 40, "computed_at": "2026-12-22T10:00:00Z",
                                            "data": {"rows": _rows(sev="🟢")}})
    pending = {"state": "pending", "job": "forgotten-by-a-restart"}
    items = [dict(ROW, id=i, repo="acme/shop", branch="", rule="", status="resolved", history=[],
                  recheck=dict(pending, asked_at=asked)) for i, asked in (("old", "2026-12-22T09:00:00Z"),
                                                                           ("new", "2026-12-22T11:00:00Z"))]
    tracked = tmp_path / "tracked.json"
    tracked.write_text(json.dumps({"items": items}))
    got = {it["id"]: it for it in _items(httpd)}
    assert got["old"]["status"] == "verified" and got["old"]["recheck"]["sha"] == "c" * 40    # saved after it was asked
    assert got["new"]["status"] == "resolved" and "press Recheck again" in got["new"]["recheck"]["error"]

    tracked.write_text("{broken")
    assert _get(httpd, "/api/tracked", ENGINEER)[0] == 500
    assert _post(httpd, "/api/tracked", TRACK, ENGINEER)[0] == 409 and tracked.read_text() == "{broken"
