"""Regression cases for desktop evidence, including the transitions between scans."""
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from lenscheck import gitutil
from lenscheck.server import history, jobs, serve, tracking
from test_local import _ctx, _get, _git, _post, _settle, _shop, _write
from test_serve_dashboard import _start, stop  # noqa: F401


@pytest.fixture
def shop(tmp_path):
    repo = tmp_path / "shop"
    _shop(repo)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "initial")
    return repo


class Desktop:
    def __init__(self, tmp_path, stop, repo):
        self.jobs = jobs.Jobs(jobs.Store(str(tmp_path / "results")), dict(_ctx(tmp_path), desktop=True))
        directory = tmp_path / ("restart" if (tmp_path / "initial").exists() else "initial")
        self.server = _start(directory, jobs=self.jobs, local_owner=True, desktop=True)
        stop(self.server)
        self.repo = str(repo)
        self.post("workspace", "add")

    def get(self, api):
        status, body = _get(self.server, "/api/" + api)
        assert status == 200
        return json.loads(body)

    def post(self, api, action, **params):
        status, body = _post(self.server, "/api/" + api, dict(action=action, repo=self.repo, **params))
        assert status == 200, body
        return body

    def scan(self, kind="map", **fields):
        spec = dict(repo=self.repo, kind=kind, **fields)
        job, why = self.jobs.submit(spec)
        assert not why
        result = _settle(self.jobs, job)
        assert result["state"] == "done", result
        return self.jobs.store.get(*jobs.target(spec))

    def bookmark(self):
        rec = self.scan()
        ep = next(e for a in rec["data"]["apps"] for e in a["endpoints"] if e["route"] == "orders/")
        b = self.post("bookmarks", "save", route=ep["route"], handler=ep["handler"], methods=ep["methods"],
                      sha=rec["sha"], computed_at=rec["computed_at"])["items"][0]
        self.post("bookmarks", "watch", id=b["id"], on=True)
        return b


def test_incomplete_and_stale_audits_cannot_close_a_finding_and_fresh_scans_reopen_it(tmp_path, stop, shop):
    app = Desktop(tmp_path, stop, shop)
    # A neutral route isolates the write from the independent High rating for payment paths.
    urls = shop / "urls.py"
    urls.write_text(urls.read_text().replace("orders/", "items/"))
    rec = app.scan("audit")
    row = next(r for r in rec["data"]["rows"] if r["route"] == "items/")
    assert row["sev"] == "🔴"
    item = app.post("tracked", "track", row=row, sha=rec["sha"])["items"][0]
    source = shop / "orders/views.py"
    original = source.read_text()

    def recheck(after=None):
        app.jobs.forced.clear()
        check = app.post("tracked", "recheck", id=item["id"])["items"][0]["recheck"]
        assert _settle(app.jobs, {"id": check["job"]})["state"] == "done"
        if after:
            after()
        return app.get("tracked")["items"][0]

    source.write_text(original.replace("def create(request):", "def create(request:"))
    failed = recheck()
    assert failed["status"] == "open" and failed["recheck"]["verdict"] == "failed"
    repo = app.get("workspace")["repos"][0]
    assert repo["state"] == "incomplete" and "orders/views.py" in repo["error"]
    source.write_text(original)
    assert recheck()["recheck"]["verdict"] == "still"
    source.write_text("def create(request): return None\n")
    stale = recheck(lambda: _write(shop, "changed.py", "x = 1\n"))
    assert stale["status"] == "open" and stale["recheck"]["verdict"] == "failed"
    verified = recheck()
    assert verified["status"] == "verified" and verified["recheck"]["verdict"] == "fixed", verified
    source.write_text(original)
    app.scan("audit")
    assert app.get("tracked")["items"][0]["status"] == "open"


def test_untracked_content_and_exact_source_revision(shop, tmp_path):
    before = jobs.worktree_sha(shop)
    new = shop / "café.py"
    new.write_text("answer = 1\n")
    st = new.stat()
    first = jobs.worktree_sha(shop)
    assert before != first and serve.source_snippet(shop, first, new.name, 1)["found"]
    new.write_text("answer = 2\n")
    os.utime(new, ns=(st.st_atime_ns, st.st_mtime_ns))
    copied = gitutil.worktree_snapshot(shop, tmp_path / "copy")
    assert copied.sha == jobs.worktree_sha(shop) != first
    assert not serve.source_snippet(shop, first, new.name, 1)["found"]
    _git(shop, "add", ".")
    _git(shop, "commit", "-qm", "add file")
    assert not serve.source_snippet(shop, "HEAD^", new.name, 1)["found"]
    assert serve.source_snippet(shop, "HEAD", new.name, 1)["found"]


def test_intermediate_map_and_branch_survive_without_opening_the_library(tmp_path, stop, shop):
    app = Desktop(tmp_path, stop, shop)
    saved = app.bookmark()
    source = shop / "orders/views.py"
    original = source.read_text()
    source.write_text("def create(request): return None\n")
    middle = app.scan()
    source.write_text(original)
    end = app.scan()
    assert saved["sha"] == end["sha"]
    _git(shop, "checkout", "-qb", "after")
    app = Desktop(tmp_path, stop, shop)
    item = app.post("bookmarks", "list")["items"][0]
    assert [v["sha"] for v in item["versions"]] == [end["sha"], middle["sha"], saved["sha"]]
    assert all(v["checked_out"] == "main" and v["commit"] == _git(shop, "rev-parse", "HEAD")
               for v in item["versions"])
    assert item["state"] == "map_needed"
    source.write_text("def create(request): return 1\n")
    app.scan()
    watched = app.get("workspace")["watched"]
    assert watched["count"] == 0 and watched["recheck"][0]["state"] == "branch_switched"


def test_incomplete_watch_does_not_advance_and_snapshot_notes_protect_history(tmp_path, stop, shop, monkeypatch):
    app = Desktop(tmp_path, stop, shop)
    saved = app.bookmark()
    key = saved["id"]
    _write(shop, "orders/views.py", "def create(request): return None\n")
    _write(shop, "broken.py", "def incomplete(:\n")
    app.scan()
    item = app.post("bookmarks", "list")["items"][0]
    assert item["state"] == "needs_recheck" and app.get("workspace")["watched"]["count"] == 0
    assert _post(app.server, "/api/bookmarks", dict(repo=str(shop), action="review",
                                                    id=key, obs=item["latest_id"]))[0] == 400
    (shop / "broken.py").unlink()
    rec = app.scan()
    item = app.post("bookmarks", "list")["items"][0]
    assert item["state"] == "changed"
    pinned = item["latest_id"]
    app.post("bookmarks", "baseline", id=key, obs=pinned)
    ref = dict(kind="snapshot", ref=key, sha=rec["sha"], evidence=str(pinned))
    note = app.post("library", "note", text="Keep this", title="orders", **ref)
    app.post("bookmarks", "baseline", id=key, obs=saved["baseline_id"])
    monkeypatch.setattr(history, "KEEP", 1)
    _write(shop, "orders/views.py", "\ndef create(request): return None\n")
    app.scan()
    assert app.post("bookmarks", "storage")["storage"]["prunable"] == 0
    assert app.post("bookmarks", "cleanup")["removed"] == 0
    assert app.post("library", "evidence", **ref)["row"]["route"] == "orders/"
    app.post("library", "remove_note", id=note["id"])
    assert app.post("bookmarks", "cleanup")["removed"] == 1


def test_review_incomplete_and_coverage_is_bound_to_full_commit(tmp_path, stop, shop):
    app = Desktop(tmp_path, stop, shop)
    _write(shop, "orders/views.py", "def create(request:\n")
    review = app.scan("review", worktree=True, base="HEAD")["data"]
    assert review["unread"] == ["orders/views.py"]
    assert "Incomplete review" in review["verdict"]["headline"] and review["verdict"]["sev"] != "🟢"
    _git(shop, "checkout", "-qb", "feature")
    _write(shop, "orders/views.py", "def create(request): return None\n")
    _git(shop, "commit", "-qam", "change")
    review = app.scan("review", base="main", head="feature")["data"]
    assert review["head_revision"] == _git(shop, "rev-parse", "HEAD")
    assert review["head_revision"].startswith(review["head"])


def test_reconnect_preserves_tracked_history_and_recheck_after_restart(tmp_path, stop, shop):
    app = Desktop(tmp_path, stop, shop)
    rec = app.scan("audit")
    row = next(r for r in rec["data"]["rows"] if r["route"] == "orders/")
    item = app.post("tracked", "track", row=row, sha=rec["sha"])["items"][0]
    moved = shop.rename(tmp_path / "other@v2")
    app.post("workspace", "reconnect", path=str(moved))
    app = Desktop(tmp_path, stop, moved)
    after, = app.get("workspace")["tracked"]
    assert after["history"] == item["history"] and after["status"] == "open"
    assert after["repo"] == str(moved) and after["id"] == tracking.identity(after)
    assert jobs._repo_branch(str(moved)) == (str(moved), None)
    rc = app.post("tracked", "recheck", id=after["id"])["items"][0]["recheck"]
    _settle(app.jobs, {"id": rc["job"]})
    assert app.get("tracked")["items"][0]["recheck"]["verdict"] == "still"


def test_restore_observation_after_interrupted_map_callback(tmp_path, stop, shop):
    app = Desktop(tmp_path, stop, shop)
    initial = app.bookmark()
    app.jobs.on_finished = None  # simulate stopping between the cache write and bookmark reconciliation
    _git(shop, "checkout", "-qb", "feature")
    _write(shop, "orders/views.py", "def create(request): return None\n")
    latest = app.scan()
    _git(shop, "checkout", "-qb", "later")
    Desktop(tmp_path, stop, shop)
    with history.connect(str(tmp_path)) as conn:
        observations = conn.execute("SELECT sha, checked_out FROM observations ORDER BY id").fetchall()
        assert [tuple(r) for r in observations] == [(initial["sha"], "main"), (latest["sha"], "feature")]


def test_note_saved_from_map_resolves_the_same_historical_graph_as_search(tmp_path, stop, shop):
    app = Desktop(tmp_path, stop, shop)
    rec = app.scan()
    index = app.post("library", "index")["map"]
    row = next(e for e in index["rows"] if e["route"] == "orders/")
    fields = dict(sha=rec["sha"], title=row["route"], kind="endpoint", route=row["route"],
                  handler=row["handler"], loc=row["loc"], methods=row["methods"])
    app.post("library", "note", text="map", **fields)
    app.post("library", "note", text="search", evidence=row["evidence"], **fields)
    _write(shop, "note.md", "remap")
    app.scan()
    notes = app.post("library", "list")["notes"]
    assert len(notes) == 2 and all(not n["detached"] for n in notes)
    assert {n["target"]["evidence"] for n in notes} == {row["evidence"]}
    found = app.post("library", "evidence", kind="map", evidence=row["evidence"], sha=rec["sha"])
    assert found["row"]["route"] == "orders/"


def test_working_review_catches_non_ascii_unread_file_and_untracked_route(tmp_path, stop, shop):
    app = Desktop(tmp_path, stop, shop)
    spec = dict(kind="review", base="HEAD", worktree=True)
    app.scan(**spec)
    source = shop / "café.py"
    source.write_text("from flask import Flask\napp=Flask(__name__)\n@app.route('/new')\ndef new(): return 'ok'\n")
    assert app.jobs.view(dict(spec, repo=str(shop)))["state"] == "stale"
    assert any(c["route"] == "/new" for c in app.scan(**spec)["data"]["changes"])
    source.write_text("def new(:\n")
    assert app.scan(**spec)["data"]["unread"] == ["café.py"]


def test_immediate_rescan_after_a_visible_map_preserves_both_edits(tmp_path, stop, shop):
    app = Desktop(tmp_path, stop, shop)
    app.bookmark()
    publish = app.jobs.on_finished
    visible, release = threading.Event(), threading.Event()

    def delayed(*args):
        publish(*args)
        visible.set()
        release.wait(5)

    def scan():
        status, body = _post(app.server, "/api/jobs", dict(kind="map", repo=str(shop)))
        assert status == 202
        response = body["jobs"][0]
        assert not response["note"], response
        return response["job"]

    app.jobs.on_finished = delayed
    _write(shop, "orders/views.py", "def create(request): return 1\n")
    first = scan()
    assert visible.wait(5)
    assert len(app.post("bookmarks", "list")["items"][0]["versions"]) == 2
    _write(shop, "orders/views.py", "def create(request): return 2\n")
    with ThreadPoolExecutor(max_workers=1) as pool:
        second = pool.submit(scan)
        try:
            # No terminal state yet, so a second request must wait for publication.
            assert not second.done() and app.jobs.get_job(first["id"])["state"] == "running"
            assert not release.wait(0.1) and not second.done()
        finally:
            release.set()
        later = second.result(timeout=5)
    assert later["id"] != first["id"] and _settle(app.jobs, later)["state"] == "done"
    assert len(app.post("bookmarks", "list")["items"][0]["versions"]) == 3


def test_skipping_unread_files_writes_the_checkout_config_and_completes_the_scan(tmp_path, stop, shop):
    # a committed file Python cannot parse leaves every scan incomplete; "Skip these files" writes exactly those
    # files to the checkout's own config, keeps its other keys, and works even when git ignores that config
    (shop / "orders/old copy.py").write_text("def broken(:\n")
    _git(shop, "add", "."); _git(shop, "commit", "-qm", "stray copy")
    (shop / ".lenscheck").mkdir()
    (shop / ".lenscheck/config.json").write_text(json.dumps({"money_words": ["wallet"]}))
    with open(shop / ".git/info/exclude", "a") as f:
        f.write(".lenscheck/\n")
    app = Desktop(tmp_path, stop, shop)
    app.scan(kind="audit", branch="")
    entry = app.get("workspace")["repos"][0]
    assert entry["state"] == "incomplete" and entry["unread"] == ["orders/old copy.py"], entry
    for bad in (["orders/*.py"], ["../x.py"], ["orders/missing.py"], ["settings"]):
        assert _post(app.server, "/api/workspace", dict(action="ignore", repo=app.repo, add=bad))[0] == 400, bad
    app.post("workspace", "ignore", add=entry["unread"])
    assert json.loads((shop / ".lenscheck/config.json").read_text()) == {"money_words": ["wallet"],
                                                                         "ignore_paths": ["orders/old copy.py"]}
    app.scan(kind="audit", branch="")
    entry = app.get("workspace")["repos"][0]
    assert entry["state"] == "fresh" and entry["ignored"] == 1 and entry["ignore_paths"] == ["orders/old copy.py"], entry
    app.post("workspace", "ignore", remove=["orders/old copy.py"])
    assert json.loads((shop / ".lenscheck/config.json").read_text()) == {"money_words": ["wallet"]}
    (shop / ".lenscheck/config.json").write_text("{broken")         # never overwrite a file the person must fix
    status, body = _post(app.server, "/api/workspace", dict(action="ignore", repo=app.repo, add=["orders/old copy.py"]))
    assert status == 400 and "Fix .lenscheck/config.json first" in str(body), body
    assert (shop / ".lenscheck/config.json").read_text() == "{broken"


def test_a_scan_saves_its_own_analysis_as_the_repo_map(tmp_path, stop, shop):
    # Overview and Repo map describe one snapshot: the audit's analysis is saved as the map, exactly what a map job
    # builds, so after a scan the map is current and its source lines open (a working tree's files are not kept)
    app = Desktop(tmp_path, stop, shop)
    (shop / "orders/extra.py").write_text("x = 1\n")                    # uncommitted: a working-tree snapshot
    app.scan(kind="audit", branch="")
    spec = dict(kind="map", repo=app.repo, branch="")
    saved = app.jobs.store.get(*jobs.target(spec))
    sha, built = jobs.run_job(app.jobs.ctx, spec)
    assert saved and saved["sha"] == sha and json.loads(json.dumps(saved["data"])) == json.loads(json.dumps(built))
    assert app.jobs.view(spec, start=False)["state"] == "fresh"
    assert serve.source_snippet(str(shop), saved["sha"], "orders/views.py", 1)["found"]
    hosted = jobs.Jobs(jobs.Store(str(tmp_path / "hosted")), _ctx(tmp_path))   # a server keeps only the audit rows
    job, why = hosted.submit(dict(kind="audit", repo=app.repo, branch=""))
    assert not why and _settle(hosted, job)["state"] == "done"
    assert hosted.store.get(*jobs.target(spec)) is None


def test_an_audit_keeps_the_map_record_of_the_same_snapshot(tmp_path, stop, shop):
    # a saved API is pinned to the map record's time: an audit of the same snapshot must not rewrite that record
    app = Desktop(tmp_path, stop, shop)
    first = app.scan(branch="")
    app.scan(kind="audit", branch="")
    assert app.jobs.store.get(*jobs.target(dict(kind="map", repo=app.repo, branch="")))["computed_at"] == first["computed_at"]


def test_the_preferences_mode_reaches_every_scan_and_review(tmp_path, stop, shop):
    # one choice in Preferences: the audit (Overview, Findings), the map saved with it and a review all use it
    app = Desktop(tmp_path, stop, shop)
    assert _post(app.server, "/api/workspace", dict(action="review_mode", repo=app.repo, mode="loud"))[0] == 400
    app.post("workspace", "review_mode", mode="strict")
    view = app.get("workspace")
    assert view["review_mode"] == "strict" and view["policy_connected"] is False
    assert app.scan(kind="audit", branch="")["data"]["mode"] == "strict"
    assert app.jobs.store.get(*jobs.target(dict(kind="map", repo=app.repo, branch="")))["data"]["mode"] == "strict"
    (shop / "orders/views.py").write_text((shop / "orders/views.py").read_text() + "\n\ndef extra(request):\n    pass\n")
    assert app.scan(kind="review", base="HEAD", worktree=True)["data"]["mode"] == "strict"
