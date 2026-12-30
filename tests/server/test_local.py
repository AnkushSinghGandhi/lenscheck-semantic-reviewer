"""`lenscheck serve` on the dashboard: repos are paths on this machine, analyzed as they are by the same job
runner as the hosted dashboard. A working copy is never fetched, reset or checked out."""
import json
import os
import subprocess

import pytest

from lenscheck.server import jobs as jobs_mod
from lenscheck.server import serve
from lenscheck.server.jobs import Jobs, Store
from test_dashboard import _shop, _write
from test_jobs import _post, _settle
from test_serve_dashboard import _get, _start, stop  # noqa: F401
from test_sync import _git, _remote



@pytest.fixture
def repo(tmp_path):
    """A working copy cloned from a remote, with one commit of its own and an uncommitted new endpoint."""
    _, bare = _remote(tmp_path / "remotes", "acme/shop", _shop)
    work = tmp_path / "code" / "shop"
    subprocess.run(["git", "clone", "-q", str(bare), str(work)], check=True)
    _write(work, "NOTE.md", "local only")
    _git(work, "add", "-A")
    _git(work, "commit", "-qm", "ahead of origin")
    _write(work, "orders/views.py", "from .models import Order\ndef create(request):\n"
           "    Order.objects.create(email=request.POST['email'])\ndef purge(request):\n    Order.objects.all().delete()\n")
    _write(work, "urls.py", "from django.urls import path\nfrom orders import views\n"
           "urlpatterns = [path('orders/', views.create), path('orders/purge/', views.purge)]\n")
    return str(work)


def _ctx(tmp_path):
    return {"local": True, "clone_dir": None, "allowed_orgs": [], "timeout": 300, "policy": None, "out": str(tmp_path)}


# ---- what a local repo is ---------------------------------------------------------------------------------------

def test_a_local_repo_is_a_git_work_tree_named_any_way_and_nothing_else(repo, tmp_path, monkeypatch):
    assert jobs_mod.local_repo(repo + "/") == repo and jobs_mod.local_repo(str(tmp_path)) is None
    assert jobs_mod.local_repo("-x") is None and jobs_mod.local_repo("https://example.com/none.git") is None
    monkeypatch.chdir(repo)
    assert jobs_mod.canon(".") == repo                          # "." and the full path share their results


def test_items_name_a_path_or_a_slug_with_a_branch_and_a_url_without_one():
    rb = jobs_mod._repo_branch
    assert rb("/srv/x@feature/a") == ("/srv/x", "feature/a") and rb("/srv/x") == ("/srv/x", None)
    assert rb("acme/shop@dev") == ("acme/shop", "dev")
    assert rb("git@github.com:acme/x.git") == ("git@github.com:acme/x.git", None)
    ok = lambda r: True  # noqa: E731
    (spec, base), = jobs_mod.audit_targets("/srv/x@feat:main", ok)
    assert spec == {"kind": "audit", "repo": "/srv/x", "branch": "feat"} and base["branch"] == "main"


def test_long_paths_under_one_parent_keep_their_results_apart(tmp_path):
    parent = "/home/someone/work/" + "a-very-long-folder-name-" * 4 + "/"
    a, b = jobs_mod._repo_dir(parent + "service-one"), jobs_mod._repo_dir(parent + "service-two")
    assert a != b and a.startswith("service-one-")
    assert jobs_mod._repo_dir("acme/shop") == "acme__shop" and jobs_mod._repo_dir("_cross") == "_cross"


def test_a_working_copy_reads_its_own_branch_and_its_working_tree(repo):
    local, remote = _git(repo, "rev-parse", "main"), _git(repo, "rev-parse", "origin/main")
    assert local != remote
    assert jobs_mod.rev(repo, "main", local=True) == local and jobs_mod.rev(repo, "main") == remote
    assert jobs_mod.default_branch(repo, local=True) == "main" and "main" in jobs_mod.branches(repo, local=True)
    before = jobs_mod.worktree_sha(repo)
    assert before.startswith("wt-") and jobs_mod.worktree_sha(repo) == before
    _write(repo, "orders/extra.py", "x = 1\n")                   # untracked
    assert jobs_mod.worktree_sha(repo) != before


def test_a_local_job_analyzes_the_working_tree_and_never_fetches_or_resets_it(repo, tmp_path, monkeypatch):
    def forbidden(*a, **k):
        raise AssertionError("a working copy must never be synced")
    monkeypatch.setattr(jobs_mod.dash, "ensure_repo", forbidden)
    monkeypatch.setattr(jobs_mod.dash, "sync", forbidden)
    status, heads = _git(repo, "status", "--porcelain"), _git(repo, "show-ref")
    sha, data = jobs_mod.run_job(_ctx(tmp_path), {"kind": "map", "repo": repo, "branch": None})
    assert sha.startswith("wt-")
    routes = {e["route"] for a in data["apps"] for e in a["endpoints"]}
    assert "orders/purge/" in routes                              # the uncommitted endpoint
    assert _git(repo, "status", "--porcelain") == status and _git(repo, "show-ref") == heads
    with pytest.raises(RuntimeError, match="GitHub URL"):          # a PR is never fetched into a working copy
        jobs_mod.run_job(_ctx(tmp_path), {"kind": "review", "repo": repo, "pr": 3})


# ---- the server ----------------------------------------------------------------------------------------------------

def _local(tmp_path, stop, repo, **extra):
    jobs = Jobs(Store(str(tmp_path / "results")), _ctx(tmp_path))
    httpd = _start(tmp_path, jobs=jobs, repo=repo, **extra)
    stop(httpd)
    return httpd, jobs


def test_desktop_browser_handoff_only_accepts_https_and_local_app_requests(tmp_path, stop, monkeypatch):
    opened = []
    monkeypatch.setattr(serve.webbrowser, "open", lambda url, new: opened.append(url) or True)
    httpd, _ = _local(tmp_path, stop, "", local_owner=True, token="local-secret", base_path="/ui")
    api = "/ui/api/open?token=local-secret"
    link = {"url": "https://github.com/example/shop/pull/7?tab=files#top"}
    assert _post(httpd, "/ui/api/open", link)[0] == 401
    assert _post(httpd, api, link, {"X-Lenscheck": ""})[0] == 403
    assert _post(httpd, api, link, {"Origin": "https://example.com"})[0] == 403
    assert _post(httpd, api, link, {"Host": "example.com"})[0] == 403
    assert _post(httpd, api, link, ctype="text/plain")[0] == 415
    assert _post(httpd, api, {"url": "https://example.com/" + "a" * 16384})[0] == 413
    for bad in [None, [], 42, "http://example.com", "file:///tmp/file", "javascript:void(0)", "https://",
                "https:///bad", "https://[bad", "https://example.com:bogus", "https://name@example.com",
                "https://a\\b", "https://example.com/\nnext"]:
        assert _post(httpd, api, {"url": bad})[0] == 400, bad
    assert not opened
    assert _post(httpd, api, link) == (200, {"opened": True})
    assert opened == [link["url"]]
    monkeypatch.setattr(serve.webbrowser, "open", lambda *a, **k: False)
    assert _post(httpd, api, link)[0] == 503


@pytest.mark.parametrize("options", [{"local_owner": False}, {"app": "dashboard", "local_owner": True},
                                     {"demo_only": True, "local_owner": True}])
def test_non_desktop_servers_cannot_launch_a_browser(tmp_path, stop, monkeypatch, options):
    monkeypatch.setattr(serve.webbrowser, "open", lambda *a, **k: pytest.fail("unexpected browser launch"))
    httpd, _ = _local(tmp_path, stop, "", **options)
    assert _post(httpd, "/api/open", {"url": "https://example.com"})[0] in (403, 404)


def test_the_dashboard_asks_the_job_api_about_this_machines_repo(repo, tmp_path, stop):
    httpd, jobs = _local(tmp_path, stop, repo)
    cfg = json.loads(_get(httpd, "/api/config")[1])
    assert cfg["mode"] == "local" and cfg["repo"] == repo
    code, body = _get(httpd, f"/api/map?repo={repo}")
    v = json.loads(body)
    assert code == 200 and v["state"] == "running" and v["job"]["kind"] == "map"
    _settle(jobs, v["job"])
    v = json.loads(_get(httpd, f"/api/map?repo={repo}")[1])
    assert v["state"] == "fresh" and v["sha"].startswith("wt-")
    assert json.loads(_get(httpd, f"/api/map?repo={repo}")[1])["state"] == "fresh"   # no header needed
    refs = json.loads(_get(httpd, f"/api/refs?repo={repo}")[1])
    assert refs["current"] == "main" and refs["default"] == "main"
    assert repo in json.loads(_get(httpd, "/api/repos")[1])["cloned"]
    assert _get(httpd, f"/api/map?repo={tmp_path}")[0] == 400                # not a git repo


def test_a_public_demo_server_shows_demos_and_reads_nothing_else(repo, tmp_path, stop):
    d = tmp_path / "demos"
    d.mkdir()
    (d / "manifest.json").write_text(json.dumps([{"id": "purge", "title": "An open purge", "file": "purge.json"}]))
    (d / "purge.json").write_text(json.dumps({"title": "An open purge", "changes": []}))
    httpd, _ = _local(tmp_path, stop, repo, demo_only=True, demos=serve._load_demos(str(d)), demo_dir=str(d),
                      data={"schema": 1, "repos": []})
    assert json.loads(_get(httpd, "/api/demos")[1])["demos"][0]["id"] == "purge"
    assert json.loads(_get(httpd, "/api/review?demo=purge")[1])["title"] == "An open purge"
    cfg = json.loads(_get(httpd, "/api/config")[1])
    assert cfg["demo_only"] and repo not in json.dumps(cfg)                    # no path of this machine
    assert _get(httpd, "/api/dashboard")[0] == 404                             # the page opens on the examples
    assert _get(httpd, "/diffview.js")[0] == 200
    assert _get(httpd, f"/api/map?repo={repo}")[0] == 403 and _get(httpd, f"/api/refs?repo={repo}")[0] == 403
    for path in ("/api/invariants/confirm", "/api/jobs"):                       # and takes no writes
        assert _post(httpd, path, {"repo": repo, "id": "x", "kind": "map"})[0] == 403


def test_only_this_machine_by_default_and_a_network_bind_needs_a_login(monkeypatch):
    rule = serve.bind_rule
    assert rule("127.0.0.1", {"app": "full"}) is None and rule("0.0.0.0", {"app": "full", "token": "t"}) is None
    assert rule("0.0.0.0", {"app": "full"}) == "refuse" and rule("0.0.0.0", {"app": "full"}, insecure=True) is None
    assert rule("0.0.0.0", {"app": "full", "demos": {"a": {}}}) == "demo_only"
    assert rule("0.0.0.0", {"app": "dashboard", "demos": {"a": {}}}) == "refuse"
    for var in ("HOST", "LENSCHECK_TOKEN", "LENSCHECK_TRUST_PROXY", "LENSCHECK_DEMO_DIR"):
        monkeypatch.delenv(var, raising=False)
    assert serve.main(["--host", "0.0.0.0", "--no-open", "--repo", os.getcwd()]) == 2


# ---- what only a local server offers ---------------------------------------------------------------------------

def test_a_trace_can_follow_other_repos_and_claude_explains_it_only_when_asked_and_only_here(monkeypatch):
    def specs(**p):
        return jobs_mod.job_specs("flow", {"repo": "acme/shop", "q": "orders/", **p}, lambda r: True)
    plain, = specs()
    assert jobs_mod.target(plain) == ("flow", "acme/shop", jobs_mod._hash("", "orders/", "", ""))   # keys kept
    explained, = specs(explain="1", refresh="1", others="acme/billing,acme/shop")
    assert explained["others"] == ["acme/billing"] and explained["refresh"]           # not itself
    assert jobs_mod.target(explained) == jobs_mod.target(specs(explain="1", others="acme/billing")[0]) \
        != jobs_mod.target(plain)                                                        # fresh replaces cached
    assert "explain" not in specs(refresh="1")[0]
    seen = []
    monkeypatch.setattr(jobs_mod, "_prepare", lambda ctx, repo: "/x/" + repo)
    monkeypatch.setattr(jobs_mod, "_clone", lambda ctx, repo: "/x/" + repo)
    monkeypatch.setattr(jobs_mod, "local_sha", lambda ctx, spec: "abc" + ("+o" if spec.get("others") else ""))
    monkeypatch.setattr(jobs_mod, "_analyze", lambda ctx, work: seen.append(work) or {})
    jobs_mod.run_job({"local": True}, explained)
    jobs_mod.run_job({}, explained)                                  # a shared server never runs Claude
    assert seen[0]["explain"] and seen[0]["refresh"] and not seen[1]["explain"]
    assert seen[0]["sha"] == "abc" and seen[0]["others"] == ["/x/acme/billing@abc"]     # its own commit to export


def test_a_local_trace_reads_journeys_from_flows_and_the_picker_suggests_entrypoints(repo, tmp_path, stop, monkeypatch):
    from lenscheck.repo import flow as flow_mod
    from lenscheck.server import jobrun
    _write(repo, ".flows/order.json", json.dumps({"title": "Place, then purge", "steps": [
        {"name": "Place", "entries": ["create"]}, {"name": "Purge", "entries": ["purge"]}]}))
    asked, real = {}, flow_mod.page_data
    monkeypatch.setattr(flow_mod, "page_data", lambda f, **k: asked.update(k) or real(f))
    out = jobrun._flow({"kind": "flow", "path": repo, "sha": jobs_mod.worktree_sha(repo), "journey": "order.json",
                        "others": [], "explain": True, "refresh": True})
    assert asked == {"explain": True, "refresh": True} and out["timeline"] is not None
    httpd, _ = _local(tmp_path, stop, repo)
    c = json.loads(_get(httpd, f"/api/flow/candidates?repo={repo}")[1])
    assert [j["file"] for j in c["journeys"]] == ["order.json"]
    assert {"kind": "http", "route": "orders/purge/", "handler": "purge"} in c["entries"]


def test_local_confirm_puts_a_discovered_rule_in_the_rules_file_and_never_breaks_it(repo, tmp_path, stop):
    rules = tmp_path / "rules" / "invariants.json"
    httpd, jobs = _local(tmp_path, stop, repo, invariants=str(rules), local_owner=True)     # as main() sets it on 127.0.0.1
    cand = {"id": "auth-before-write", "statement": "Authenticated access before any DB write",
            "baseline_exceptions": ["orders/purge/"]}
    jobs.store.put(*jobs_mod.target({"kind": "invariants", "repo": jobs_mod.canon(repo)}),
                   {"sha": "x", "data": {"candidates": [cand], "confirmed_ids": []}})
    confirm = {"repo": repo, "id": "auth-before-write"}
    code, r = _post(httpd, "/api/invariants/confirm", confirm)
    assert code == 200 and r["confirmed_ids"] == ["auth-before-write"] and r["file"] == str(rules)
    saved, = json.loads(rules.read_text())
    assert saved["confirmed"] and saved["owner"] == "local" and saved["baseline_exceptions"] == ["orders/purge/"]
    assert _post(httpd, "/api/invariants/confirm", confirm)[0] == 409             # already confirmed
    assert _post(httpd, "/api/invariants/confirm", {**confirm, "id": "nope"})[0] == 404
    v = json.loads(_get(httpd, f"/api/invariants?repo={repo}")[1])
    assert v["can_confirm"] and v["data"]["confirmed_ids"] == ["auth-before-write"]   # the file counts
    rules.write_text("{broken")
    assert _post(httpd, "/api/invariants/confirm", confirm)[0] == 409 and rules.read_text() == "{broken"
    other, _ = _local(tmp_path / "b", stop, repo, local_owner=True)                     # no --invariants
    v = json.loads(_get(other, f"/api/invariants?repo={repo}")[1])
    assert not v["can_confirm"] and "--invariants" in v["confirm_note"]
