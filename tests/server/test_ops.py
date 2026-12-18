"""Running the hosted dashboard: one git writer per clone, pruning the disk, old page links."""
import json
import os
import threading
import time
from http.client import HTTPConnection

from lenscheck.server import dashboard
from lenscheck.server import jobs as jobs_mod
from test_jobs import _hosted
from test_serve_dashboard import stop  # noqa: F401


def test_two_syncs_of_one_clone_never_run_git_at_the_same_time(tmp_path):
    busy, overlaps = [], []

    def run(cmd, **kw):
        if busy:
            overlaps.append(cmd)
        busy.append(1)
        time.sleep(0.05)
        busy.pop()
        if cmd[1] == "clone":
            os.makedirs(os.path.join(cmd[-1], ".git"), exist_ok=True)
        return type("R", (), {"returncode": 0, "stdout": "a" * 40, "stderr": ""})()

    def sync():
        dashboard.sync(["acme/shop"], str(tmp_path / "clones"), None, base_url="file:///x/", run=run, record=False)

    threads = [threading.Thread(target=sync) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert overlaps == []


def _clone(root, slug, days_ago):
    git = root / slug / ".git"
    git.mkdir(parents=True)
    for f in ("HEAD", "FETCH_HEAD"):
        (git / f).write_text("x")
        t = time.time() - days_ago * 86400
        os.utime(git / f, (t, t))


def _result(root, slug, kind, name, rec, days_ago=0):
    d = root / slug.replace("/", "__") / kind
    d.mkdir(parents=True, exist_ok=True)
    (d / (name + ".json")).write_text(json.dumps(rec))
    t = time.time() - days_ago * 86400
    os.utime(d / (name + ".json"), (t, t))
    return d / (name + ".json")


def test_pruning_drops_old_results_and_unused_clones_but_keeps_monitored_ones(tmp_path, monkeypatch):
    clones, results = tmp_path / "clones", tmp_path / "results"
    _clone(clones, "acme/shop", 90)            # monitored: kept however old
    _clone(clones, "acme/old", 90)             # picked once in Audit, never again
    _clone(clones, "acme/fresh", 1)
    monkeypatch.setattr(jobs_mod, "branches", lambda path: ["main"])
    old = _result(results, "acme/shop", "audit", "main-1", {"sha": "a", "branch": "main"}, days_ago=40)
    gone_branch = _result(results, "acme/shop", "audit", "feat-1", {"sha": "a", "branch": "feat"})
    at_sha = _result(results, "acme/shop", "map", "abc-1", {"sha": "a", "branch": "abc1234"})
    live = _result(results, "acme/shop", "audit", "main-2", {"sha": "b", "branch": "main"})
    out = jobs_mod.prune(str(results), str(clones), ["acme/shop"], results_days=30, clone_days=30)
    assert out["clones_pruned"] == ["acme/old"] and out["results_pruned"] == 2
    assert not old.exists() and not gone_branch.exists() and at_sha.exists() and live.exists()
    assert (clones / "acme" / "shop").exists() and (clones / "acme" / "fresh").exists()
    assert out["clone_bytes"] > 0 and out["results_bytes"] > 0


def _location(httpd, path):
    c = HTTPConnection("127.0.0.1", httpd.server_address[1])
    c.request("GET", path)
    r = c.getresponse()
    return r.status, r.getheader("Location")


def test_old_tool_links_open_the_same_thing_in_the_dashboard(tmp_path, stop):
    httpd, _, _ = _hosted(tmp_path, stop)
    assert _location(httpd, "/app?repo=acme/shop&pr=3&token=t0k") == \
        (302, "/dashboard?token=t0k#impact?repo=acme%2Fshop&pr=3")
    assert _location(httpd, "/map.html?repo=acme/shop&ref=dev&q=orders/") == \
        (302, "/dashboard#map?repo=acme%2Fshop&branch=dev&q=orders%2F")
    assert _location(httpd, "/crossrepo?repos=acme/shop,acme/billing") == \
        (302, "/dashboard#crossrepo?repos=acme%2Fshop%2Cacme%2Fbilling")
    assert _location(httpd, "/flow?repo=acme/shop&journey=/srv/repos/acme/shop/.lenscheck/journeys/signup.yaml") == \
        (302, "/dashboard#flow?repo=acme%2Fshop&journey=signup.yaml")
