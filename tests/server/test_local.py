"""`lenscheck serve` on the dashboard: repos are paths on this machine, analyzed as they are by the same job
runner as the hosted dashboard. A working copy is never fetched, reset or checked out."""
import json
import os
import sqlite3
import subprocess
import sys
from urllib.parse import urlencode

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


def test_local_picker_selects_worktrees_and_remembers_only_valid_repos(repo, tmp_path, stop, monkeypatch):
    other = tmp_path / "code" / "other checkout"
    _git(repo, "worktree", "add", "--detach", str(other))
    assert jobs_mod.local_repo(str(other)) == str(other)
    choices = iter(["", str(tmp_path), str(other / "orders"), str(other), str(other)])
    monkeypatch.setattr(serve.picker, "command", lambda: ["dialog"])
    monkeypatch.setattr(serve.picker, "choose", lambda cmd: next(choices))
    httpd, _ = _local(tmp_path, stop, repo, local_owner=True, allowed=[str(tmp_path / "code")])
    assert json.loads(_get(httpd, "/api/repos")[1])["folder_picker"]
    assert _post(httpd, "/api/repos/pick", {}) == (200, {"repo": None})
    assert _post(httpd, "/api/repos/pick", {})[0] == 403
    assert _post(httpd, "/api/repos/pick", {})[0] == 400
    for _ in range(2):
        assert _post(httpd, "/api/repos/pick", {}) == (200, {"repo": str(other)})
    assert json.loads(_get(httpd, "/api/repos")[1])["cloned"] == [repo, str(other)]
    assert _get(httpd, "/api/refs?repo=" + str(other).replace(" ", "%20"))[0] == 200


@pytest.mark.parametrize("settings,expected", [
    ({"local_owner": False}, 404), ({"app": "dashboard", "local_owner": True}, 404),
    ({"demo_only": True}, 403), ({"local_owner": True, "token": "test"}, 401),
    ({"local_owner": True}, 403),
])
def test_picker_rejects_remote_or_unguarded_requests(tmp_path, stop, monkeypatch, settings, expected):
    monkeypatch.setattr(serve.picker, "command", lambda: ["dialog"])
    monkeypatch.setattr(serve.picker, "choose", lambda cmd: pytest.fail("must not open a folder picker"))
    httpd, _ = _local(tmp_path, stop, "", **settings)
    headers = {"X-Lenscheck": ""} if settings == {"local_owner": True} else {}
    assert _post(httpd, "/api/repos/pick", {}, headers=headers)[0] == expected


def test_local_picker_unavailable_on_headless_server(tmp_path, stop, monkeypatch):
    monkeypatch.setattr(serve.picker, "command", lambda: None)
    httpd, _ = _local(tmp_path, stop, "", local_owner=True)
    assert not json.loads(_get(httpd, "/api/repos")[1])["folder_picker"]
    assert _post(httpd, "/api/repos/pick", {})[0] == 404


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


def test_desktop_separates_workspace_from_team_data_and_disallows_unattended_explanations(tmp_path, stop, repo):
    server, runner = _local(tmp_path, stop, repo, desktop=True, local_owner=True, data={"name": "shared"})
    config = json.loads(_get(server, "/api/config")[1])
    assert config["profile"] == "desktop" and "overview" in config["views"] and "settings" not in config["views"]
    assert 'data-profile="desktop"' in _get(server, "/dashboard")[1]
    assert _get(server, "/api/policy")[0] == _get(server, "/api/dashboard")[0] == 404
    for path in ("policy", "repo-config", "invariants/confirm"):
        assert _post(server, "/api/" + path, {})[0] == 404
    for body in ({"kind": "dashboard"}, {"kind": "sync", "repo": repo},
                 {"kind": "flow", "repo": repo, "q": "purge", "explain": True}):
        assert _post(server, "/api/jobs", body)[0] == 403
    assert _post(server, "/api/workspace", {}, {"Origin": "https://example.com"})[0] == 403
    assert _post(server, "/api/workspace", {}, {"X-Lenscheck": ""})[0] == 403
    assert not runner.by_key
    requests = []
    runner.view = lambda spec, who: requests.append(spec) or {"state": "missing"}
    assert _get(server, "/api/flow?repo=" + repo + "&q=purge&explain=1")[0] == 200
    assert requests and not requests[0].get("explain")


def test_workspace_reads_saved_checkouts_without_launching_jobs(tmp_path, stop, repo, monkeypatch):
    from lenscheck.server import workspace
    other = tmp_path / "other" / "shop"
    _git(repo, "worktree", "add", "-b", "other", str(other))
    server, runner = _local(tmp_path, stop, "", desktop=True, local_owner=True)
    def update(action, **fields):
        return _post(server, "/api/workspace", {"action": action, **fields})

    def read():
        code, data = _get(server, "/api/workspace")
        assert code == 200, data
        return json.loads(data)

    for bad in (str(tmp_path), "https://token@example.com/project", "https://example.com/x?token=secret"):
        assert update("add", repo=bad)[0] == 400
    for r in (repo, str(other), repo + "/."):
        assert update("add", repo=r)[0] == 200
    assert update("refs", repo=repo, base="main")[0] == 200
    assert update("refs", repo=repo, branch="--bad")[0] == 400
    assert [r["current"] for r in read()["repos"]] == ["main", "other"]
    assert not runner.by_key
    spec = {"kind": "audit", "repo": repo, "branch": None}
    for branch in (None, "main"):
        job, _ = runner.submit(dict(spec, branch=branch))
        assert _settle(runner, job)["state"] == "done"
    first, second = read()["repos"]
    assert first["state"] == first["base_state"] == "fresh" and second["state"] == "unscanned"
    assert any(f.get("new") and f["route"] == "orders/purge/" for f in first["rows"])
    assert len(runner.by_key) == 2
    _write(repo, "NOTE.md", "edited")
    assert read()["repos"][0]["state"] == "stale"
    runner.by_key[runner._key(spec)].update(state="failed", error="broken")
    first = read()["repos"][0]
    assert first["state"] == "failed" and first["rows"]
    other.rename(tmp_path / "moved")
    assert read()["repos"][1]["state"] == "missing"
    assert update("remove", repo=str(other))[0] == 200
    assert update("scope", repo=repo)[0] == 200
    assert workspace.read({"jobs": runner})["scope"] == repo
    assert (tmp_path / "moved" / ".git").exists()
    monkeypatch.setattr(workspace.gitutil, "ensure_local", lambda *a: pytest.fail("unexpected fetch"))
    assert update("add", repo="https://example.com/demo.git")[0] == 200
    assert read()["repos"][1]["state"] == "unscanned"
    assert len(runner.by_key) == 2


def test_regular_serve_cannot_enable_desktop_by_url(tmp_path, stop):
    httpd, _ = _local(tmp_path, stop, "", local_owner=True)
    assert 'data-profile="desktop"' not in _get(httpd, "/dashboard?app&desktop")[1].split("<head>")[0]
    assert _get(httpd, "/api/workspace")[0] == _post(httpd, "/api/workspace", {})[0] == 404


def test_assistant_needs_a_current_preview_and_never_changes_the_result(tmp_path, stop, repo, monkeypatch):
    from lenscheck.server import agents
    server, runner = _local(tmp_path, stop, "", local_owner=True, desktop=True)
    spec = {"kind": "audit", "repo": repo, "branch": None}
    job, _ = runner.submit(spec)
    assert _settle(runner, job)["state"] == "done"
    report = runner.store.get(*jobs_mod.target(spec))
    row = next(r for r in report["data"]["rows"] if r["sev"] in (jobs_mod.CRIT, jobs_mod.HIGH))
    body = dict(spec, action="preview", sha=report["sha"], task="tests", finding=row)
    def ask(**request):
        return _post(server, "/api/assist", request)
    calls = []
    def simulate(exe, prompt, cancel, agent, model):
        calls.append((agent, model, prompt))
        return {"notes": [{"text": "Verify access.", "refs": ["F1"]}]}
    monkeypatch.setattr(agents, "executable", lambda agent: "test-cli")
    monkeypatch.setattr(agents, "run", simulate)
    assert _post(server, "/api/assist", body, {"Origin": "https://example.com"})[0] == 403
    assert _get(server, "/api/assist?action=send")[0] == 404
    assert ask(action="send")[0] == 400
    code, preview = ask(**body)
    assert code == 200 and repo not in preview["prompt"] and row["loc"] not in preview["prompt"]
    assert ask(action="cancel", ticket=preview["ticket"])[0] == 200
    assert ask(action="send", ticket=preview["ticket"])[0] == 400
    assert not calls
    _, preview = ask(**body)
    send = {"action": "send", "ticket": preview["ticket"]}
    assert ask(**send)[1]["notes"][0]["refs"] == ["F1"]
    assert ask(**send)[0] == 400 and calls == [("claude", "", preview["prompt"])]
    assert {a["id"] for a in ask(action="agents")[1]["agents"]} == set(agents.NAMES)
    code, custom = ask(**body, agent="codex", model="example", snippets=True)
    assert code == 200 and '"source"' in custom["prompt"] and repo not in custom["prompt"]
    assert ask(action="send", ticket=custom["ticket"], agent="claude")[0] == 400
    assert len(calls) == 1
    _, custom = ask(**body, agent="codex", model="example", snippets=True)
    assert ask(action="send", ticket=custom["ticket"])[0] == 200
    assert calls[-1] == ("codex", "example", custom["prompt"])
    monkeypatch.setattr(agents, "run", lambda *args: {"notes": [{"text": "Invalid", "refs": ["F999"]}]})
    assert ask(action="send", ticket=ask(**body)[1]["ticket"])[0] == 400
    monkeypatch.setattr(agents, "executable", lambda agent: None)
    _, preview = ask(**body)
    assert preview["available"] is False
    assert ask(action="send", ticket=preview["ticket"])[0] == 400
    _, preview = ask(**body)
    _write(repo, "NOTE.md", "changed after preview")
    assert ask(action="send", ticket=preview["ticket"])[0] == 400
    assert runner.store.get(*jobs_mod.target(spec)) == report


@pytest.mark.skipif(sys.platform == "win32", reason="runs shell-script stand-ins as executables")
def test_assistance_cli_is_isolated_and_receives_only_the_preview(tmp_path, monkeypatch):
    from lenscheck.server import agents
    import threading
    exe = tmp_path / "simulated-claude"
    exe.write_text('''#!/usr/bin/env python3
import json, os, sys
assert os.listdir(".") == []
assert "GITHUB_TOKEN" not in os.environ
for flag in ["--no-session-persistence", "--safe-mode", "--strict-mcp-config", "--restricted"]:
    assert flag in sys.argv
assert sys.argv[sys.argv.index("--tools")+1] == ""
assert sys.stdin.read() == "Approved text"
print(json.dumps({"structured_output": {"notes": [{"text": "Check.", "refs": ["F1"]}]}}))
''')
    exe.chmod(0o700)
    monkeypatch.setenv("GITHUB_TOKEN", "private")
    assert agents.run(str(exe), "Approved text", threading.Event(), "claude", "")["notes"][0]["text"] == "Check."


def test_trace_preview_uses_saved_step_ids_and_no_source(tmp_path, repo, stop):
    server, runner = _local(tmp_path, stop, "", local_owner=True)
    spec = {"kind": "flow", "repo": repo, "q": "purge"}
    job, _ = runner.submit(spec)
    assert _settle(runner, job)["state"] == "done"
    rec = runner.store.get(*jobs_mod.target(spec))
    code, preview = _post(server, "/api/assist", dict(spec, sha=rec["sha"], task="explain", action="preview"))
    assert code == 200 and preview["ids"]
    assert not any(s in preview["prompt"] for s in (repo, "purge", "Order.objects"))
    code, extra = _post(server, "/api/assist", dict(spec, sha=rec["sha"], task="tests",
                                                    action="preview", snippets=True))
    assert code == 200 and '"source"' in extra["prompt"] and "Order.objects" in extra["prompt"]
    assert _post(server, "/api/assist", dict(spec, action="preview", others="anything"))[0] == 400
    assert _post(server, "/api/jobs", dict(spec, explain=True))[0] == 403


def test_saved_api_survives_reanalysis_and_cache_loss(tmp_path, repo, stop, monkeypatch):
    server, runner = _local(tmp_path, stop, "", local_owner=True, desktop=True)
    def request(action, **fields):
        return _post(server, "/api/bookmarks", dict(repo=repo, action=action, **fields))
    assert request("list")[0] == 400
    assert _post(server, "/api/workspace", {"action": "add", "repo": repo})[0] == 200
    spec = {"kind": "map", "repo": repo, "branch": None}
    job, _ = runner.submit(spec)
    assert _settle(runner, job)["state"] == "done"
    target = jobs_mod.target(spec)
    rec = runner.store.get(*target)
    ep = rec["data"]["apps"][0]["endpoints"][0]
    fields = dict(route=ep["route"], handler=ep["handler"], methods=ep["methods"],
                  computed_at=rec["computed_at"], sha=rec["sha"], graph="untrusted")
    assert request("save", **dict(fields, sha="old"))[0] == 400
    item = request("save", **fields)[1]["items"][0]
    assert item["endpoint"] == ep and item["status"] == "Matches latest map"
    assert request("save", **fields)[1]["items"] == [item]
    monkeypatch.setattr(runner, "submit", lambda *a: pytest.fail("must not submit a job"))
    ep["graph"] = {"nodes": [], "edges": []}
    runner.store.put(*target, rec)
    updated = request("list")[1]["items"][0]
    assert updated["status"] == "Changed in latest map" and updated["endpoint"] == item["endpoint"]
    os.unlink(runner.store._path(*target))
    saved = request("list")[1]["items"][0]
    assert saved["status"] == "Snapshot only" and saved["endpoint"] == item["endpoint"]
    assert request("remove", id=item["id"])[1]["items"] == []


def test_watched_api_keeps_versions_and_reports_a_new_write_until_reviewed(tmp_path, repo, stop, monkeypatch):
    server, runner = _local(tmp_path, stop, "", local_owner=True, desktop=True)
    assert _post(server, "/api/workspace", {"action": "add", "repo": repo})[0] == 200
    spec = {"kind": "map", "repo": repo, "branch": None}

    def scan():
        job, _ = runner.submit(spec)
        assert _settle(runner, job)["state"] == "done"
        return runner.store.get(*jobs_mod.target(spec))

    def request(target, action, **fields):
        code, data = _post(target, "/api/bookmarks", dict(repo=repo, action=action, **fields))
        assert code == 200, data
        return data

    rec = scan()
    saved = {}
    for route in ("orders/", "orders/purge/"):
        ep = next(e for a in rec["data"]["apps"] for e in a["endpoints"] if e["route"] == route)
        items = request(server, "save", route=route, handler=ep["handler"], methods=ep["methods"],
                        sha=rec["sha"], computed_at=rec["computed_at"])["items"]
        saved[route] = next(i for i in items if i["route"] == route)
    first = saved["orders/"]
    assert first["baseline_id"] == first["reviewed_id"] == first["latest_id"] and not first["watch"]
    assert first["state"] == "no_change" and len(first["versions"]) == 1
    request(server, "watch", id=first["id"], on=True)
    _write(repo, "orders/models.py", "from django.db import models\nclass Order(models.Model):\n"
           "    email = models.EmailField()\n    class Meta:\n        db_table = 'orders'\n"
           "class Refund(models.Model):\n    class Meta:\n        db_table = 'refunds'\n")
    _write(repo, "orders/views.py", "from .models import Order, Refund\ndef create(request):\n"
           "    Order.objects.create(email=request.POST['email'])\n    Refund.objects.create()\n"
           "def purge(request):\n    Order.objects.all().delete()\n    Refund.objects.all().delete()\n")
    scan()
    monkeypatch.setattr(runner, "submit", lambda *a, **k: pytest.fail("must not submit a job"))
    monkeypatch.setattr(runner, "view", lambda *a, **k: pytest.fail("must not read through the job view"))
    watched = json.loads(_get(server, "/api/workspace")[1])["watched"]
    assert watched["count"] == 1 and [c["route"] for c in watched["changes"]] == ["orders/"]
    assert watched["changes"][0]["categories"] == ["Call path", "Data"]
    items = {i["route"]: i for i in request(server, "list")["items"]}
    item, purge = items["orders/"], items["orders/purge/"]
    assert item["state"] == "changed" and len(item["versions"]) == 2
    assert purge["state"] == "changed" and not purge["watch"] and len(purge["versions"]) == 2
    assert item["endpoint"] == first["endpoint"] and item["status"] == "Changed in latest map"
    assert {i["route"]: i["versions"] for i in request(server, "list")["items"]}["orders/"] == item["versions"]
    request_ai = dict(action="preview", kind="comparison", id=item["id"], before=item["reviewed_id"],
                      after=item["latest_id"], repo=repo, task="verify", question="What changed?")
    code, result = _post(server, "/api/assist", request_ai)
    assert code == 200 and "write Refund" in result["prompt"] and "What changed?" in result["prompt"]
    assert repo not in result["prompt"] and "D1" in result["ids"]
    assert len(result["ids"]) > 1
    for invalid in [[], ["D1", "D1"], ["D0"], ["D1", None], "D1"]:
        assert _post(server, "/api/assist", dict(request_ai, evidence=invalid))[0] == 400
    code, selected = _post(server, "/api/assist", dict(request_ai, evidence=["D2"]))
    assert code == 200 and selected["ids"] == ["D2"] and "D1" not in selected["prompt"]
    assert "comparison_flags" in selected["prompt"] and result["ticket"] != selected["ticket"]
    assert _post(server, "/api/assist", dict(action="send", ticket=result["ticket"], evidence=["D2"]))[0] == 400
    assert _post(server, "/api/assist", dict(request_ai, before=purge["latest_id"]))[0] == 400
    assert _post(server, "/api/assist", dict(request_ai, snippets=True))[0] == 400
    diff = request(server, "compare", id=item["id"])
    assert diff["before"]["id"] == item["reviewed_id"] and diff["after"]["id"] == item["latest_id"]
    assert any((c["category"], c["change"], c["label"]) == ("Data", "added", "write Refund")
               for c in diff["changes"])
    assert not any(c["change"] == "removed" for c in diff["changes"]) and not diff["same"]
    assert any(n["label"] == "refunds" and n["state"] == "added" for n in diff["graph"]["nodes"])
    assert {n["state"] for n in diff["graph"]["nodes"] if n["label"] == "Order"} == {"same"}
    request(server, "review", id=item["id"], obs=item["latest_id"])
    after = next(i for i in request(server, "list")["items"] if i["route"] == "orders/")
    assert after["state"] == "no_change" and after["baseline_id"] == first["baseline_id"]
    assert json.loads(_get(server, "/api/workspace")[1])["watched"]["count"] == 0
    assert _post(server, "/api/bookmarks", dict(repo=repo, action="review", id=item["id"],
                                                obs=purge["latest_id"]))[0] == 400
    # a restart: a new server over the same results and workspace files
    restarted = _start(tmp_path / "restart", jobs=Jobs(Store(str(tmp_path / "results")), _ctx(tmp_path)), repo="",
                       local_owner=True, desktop=True)
    stop(restarted)
    again = request(restarted, "compare", id=item["id"], before=first["latest_id"], after=item["latest_id"])
    assert again["changes"] == diff["changes"]
    if os.name != "nt":                                   # POSIX file modes
        assert oct(os.stat(tmp_path / "history.db").st_mode & 0o777) == "0o600"


def test_saved_apis_stay_readable_when_history_cannot_load(tmp_path, repo, stop, monkeypatch):
    from lenscheck.server import history
    server, runner = _local(tmp_path, stop, "", local_owner=True, desktop=True)
    assert _post(server, "/api/workspace", {"action": "add", "repo": repo})[0] == 200
    spec = {"kind": "map", "repo": repo, "branch": None}
    job, _ = runner.submit(spec)
    assert _settle(runner, job)["state"] == "done"
    rec = runner.store.get(*jobs_mod.target(spec))
    ep = rec["data"]["apps"][0]["endpoints"][0]
    legacy = tmp_path / "saved-apis.json"
    legacy.write_text(json.dumps({repo: [{"id": "a" * 24, "branch": "", "sha": rec["sha"],
                                          "computed_at": rec["computed_at"], "endpoint": ep}]}))
    original = legacy.read_bytes()

    def broken(*a):
        raise sqlite3.OperationalError("disk I/O error")
    monkeypatch.setattr(history, "migrate", broken)
    code, data = _post(server, "/api/bookmarks", {"repo": repo, "action": "list"})
    assert code == 200 and data["recovery"] and data["items"][0]["endpoint"] == ep
    assert data["items"][0]["status"] == "Matches latest map"
    assert _post(server, "/api/bookmarks", {"repo": repo, "action": "watch", "id": "a" * 24, "on": True})[0] == 400
    code, overview = _get(server, "/api/workspace")
    assert code == 200 and json.loads(overview)["watched"]["error"]
    monkeypatch.undo()
    code, data = _post(server, "/api/bookmarks", {"repo": repo, "action": "list"})
    assert code == 200 and "recovery" not in data
    assert [i["id"] for i in data["items"]] == ["a" * 24] and data["items"][0]["endpoint"] == ep
    assert legacy.read_bytes() == original


def test_saved_api_follows_a_rename_offers_a_relink_and_asks_on_a_branch_switch(tmp_path, repo, stop):
    server, runner = _local(tmp_path, stop, "", local_owner=True, desktop=True)
    assert _post(server, "/api/workspace", {"action": "add", "repo": repo})[0] == 200
    spec = {"kind": "map", "repo": repo, "branch": None}

    def scan():
        job, _ = runner.submit(spec)
        assert _settle(runner, job)["state"] == "done"
        return runner.store.get(*jobs_mod.target(spec))

    def request(action, **fields):
        code, data = _post(server, "/api/bookmarks", dict(repo=repo, action=action, **fields))
        assert code == 200, data
        return data

    def edit(route, handler):
        _write(repo, "orders/views.py", "from .models import Order\ndef %s(request):\n"
               "    Order.objects.create(email=request.POST['email'])\ndef purge(request):\n"
               "    Order.objects.all().delete()\n" % handler)
        _write(repo, "urls.py", "from django.urls import path\nfrom orders import views\n"
               "urlpatterns = [path(%r, views.%s), path('orders/purge/', views.purge)]\n" % (route, handler))

    rec = scan()
    ep = next(e for a in rec["data"]["apps"] for e in a["endpoints"] if e["route"] == "orders/")
    item = request("save", route="orders/", handler=ep["handler"], methods=ep["methods"], sha=rec["sha"],
                   computed_at=rec["computed_at"])["items"][0]
    request("watch", id=item["id"], on=True)
    edit("orders/", "create_order")
    item = request("list")["items"][0]
    assert item["state"] == "map_needed" and item["stale"]
    scan()
    item = request("list")["items"][0]
    assert item["handler"] == "create_order" and len(item["versions"]) == 2 and item["state"] == "changed"
    request("review", id=item["id"], obs=item["latest_id"])
    edit("orders/new/", "create_order")
    scan()
    item = request("list")["items"][0]
    assert item["state"] == "not_observed"
    assert item["suggestions"] == [{"route": "orders/new/", "handler": "create_order", "methods": ep["methods"]}]
    assert _post(server, "/api/bookmarks", dict(repo=repo, action="relink", id=item["id"], route="nowhere/",
                                                handler="create_order", methods=ep["methods"]))[0] == 400
    item = request("relink", id=item["id"], route="orders/new/", handler="create_order",
                   methods=ep["methods"])["items"][0]
    assert item["route"] == "orders/new/" and len(item["versions"]) == 3 and item["state"] == "changed"
    request("review", id=item["id"], obs=item["latest_id"])
    _git(repo, "checkout", "-q", "-b", "feature")
    _write(repo, "NOTE.md", "on feature")
    scan()
    item = request("list")["items"][0]
    assert item["state"] == "branch_switched" and item["branch_switched"] and len(item["versions"]) == 4
    watched = json.loads(_get(server, "/api/workspace")[1])["watched"]
    assert watched["count"] == 0 and [r["state"] for r in watched["recheck"]] == ["branch_switched"]
    request("baseline", id=item["id"], obs=item["latest_id"])
    item = request("review", id=item["id"], obs=item["latest_id"])["items"][0]
    assert item["state"] == "no_change" and not item["branch_switched"]


def test_saved_api_storage_previews_and_cleans_old_versions(tmp_path, repo, stop, monkeypatch):
    server, runner = _local(tmp_path, stop, "", local_owner=True, desktop=True)
    assert _post(server, "/api/workspace", {"action": "add", "repo": repo})[0] == 200
    spec = {"kind": "map", "repo": repo, "branch": None}
    views = os.path.join(repo, "orders", "views.py")
    original = open(views).read()

    def scan(lines):
        with open(views, "w") as f:
            f.write("\n" * lines + original)            # only the line numbers move: a new version, same facts
        job, _ = runner.submit(spec)
        assert _settle(runner, job)["state"] == "done"
        return runner.store.get(*jobs_mod.target(spec))

    def request(action, **fields):
        code, data = _post(server, "/api/bookmarks", dict(repo=repo, action=action, **fields))
        assert code == 200, data
        return data

    rec = scan(0)
    ep = next(e for a in rec["data"]["apps"] for e in a["endpoints"] if e["route"] == "orders/")
    request("save", route="orders/", handler=ep["handler"], methods=ep["methods"], sha=rec["sha"],
            computed_at=rec["computed_at"])
    for lines in (1, 2, 3):
        scan(lines)
        request("list")
    monkeypatch.setattr(runner, "submit", lambda *a, **k: pytest.fail("must not submit a job"))
    monkeypatch.setattr(runner, "view", lambda *a, **k: pytest.fail("must not read through the job view"))
    preview = request("storage")["storage"]
    assert preview["bookmarks"] == 1 and preview["versions"] == 4 and preview["prunable"] == 2
    out = request("cleanup")
    assert out["removed"] == 2 and out["storage"]["prunable"] == 0 and out["storage"]["versions"] == 2
    item = out["items"][0]
    assert [v["id"] for v in item["versions"]] == [item["latest_id"], item["baseline_id"]]   # newest first
    assert request("compare", id=item["id"])["before"]["id"] == item["reviewed_id"]
    assert _post(server, "/api/bookmarks", dict(repo="acme/elsewhere", action="storage"))[0] == 400


# ---- reviewing the working tree ---------------------------------------------------------------------------------

def test_a_working_tree_review_is_fresh_until_the_next_edit(tmp_path, repo, stop, monkeypatch):
    server, runner = _local(tmp_path, stop, "", local_owner=True, desktop=True)
    assert _post(server, "/api/workspace", {"action": "add", "repo": repo})[0] == 200
    body = {"kind": "review", "repo": repo, "base": "HEAD", "worktree": True}
    query = "/api/review?" + urlencode({"repo": repo, "base": "HEAD", "worktree": "1"})

    def run():
        code, response = _post(server, "/api/jobs", body)
        assert code == 202, response
        assert _settle(runner, response["jobs"][0]["job"])["state"] == "done"
        return json.loads(_get(server, query)[1])

    view = run()
    assert view["state"] == "fresh" and "..wt-" in view["sha"], view
    data = view["data"]
    assert data["worktree"] is True and data["head"].startswith("wt-")
    assert {c["route"]: c["kind"] for c in data["changes"]}["orders/purge/"] == "NEW ENDPOINT"   # uncommitted
    _write(repo, "NOTE.md", "edited after the review")
    assert json.loads(_get(server, query)[1])["state"] == "stale"
    real = jobs_mod._analyze

    def edit_during(ctx, work):
        _write(repo, "NOTE.md", "edited while the review runs")
        return real(ctx, work)

    monkeypatch.setattr(jobs_mod, "_analyze", edit_during)
    assert run()["state"] == "stale"            # saved under the state from before the run: never shown as fresh


def test_a_working_tree_review_needs_a_local_checkout_and_takes_no_head(tmp_path, repo, stop):
    server, runner = _local(tmp_path, stop, "", local_owner=True, desktop=True)
    assert _post(server, "/api/workspace", {"action": "add", "repo": repo})[0] == 200
    for extra in ({"head": "main"}, {"commit": "HEAD"}, {"merge": "HEAD"}):
        query = urlencode({"repo": repo, "base": "HEAD", "worktree": "1", **extra})
        assert _get(server, "/api/review?" + query)[0] == 400, extra
    with pytest.raises(RuntimeError, match="The working tree needs a local checkout."):
        jobs_mod._run_review(_ctx(tmp_path), {"kind": "review", "repo": "https://github.com/acme/shop",
                                              "base": "HEAD", "worktree": True}, repo)


def test_desktop_library_uses_retained_evidence_and_checkout_boundaries(tmp_path, repo, stop, monkeypatch):
    server, runner = _local(tmp_path, stop, "", local_owner=True, desktop=True)

    def library(action, **params):
        return _post(server, "/api/library", {"repo": repo, "action": action, **params})

    assert library("list")[0] == 400
    assert _post(server, "/api/workspace", {"action": "add", "repo": repo})[0] == 200
    assert _post(server, "/api/library", {"action": "list", "repo": repo}, {"Origin": "https://example.org"})[0] == 403
    assert library("index")[1] == {"map": None}
    for spec in (dict(kind="map", repo=repo), dict(kind="flow", repo=repo, q="purge")):
        job, _ = runner.submit(spec)
        assert _settle(runner, job)["state"] == "done"
    rec = runner.store.get(*jobs_mod.target(spec))
    fields = dict(spec, sha=rec["sha"], computed_at=rec["computed_at"])
    assert library("save_trace", **dict(fields, sha="old"))[0] == 400
    assert library("save_trace", **dict(fields, explain=True))[0] == 400
    key = library("save_trace", **fields)[1]["id"]
    assert library("note", kind="trace", title="purge", text=" ", ref=key, sha=rec["sha"])[0] == 400
    note = library("note", kind="trace", title="purge", text="check access", ref=key, sha=rec["sha"])[1]["id"]
    assert library("note", id=note, text="verify permissions")[0] == 200
    path = tmp_path / "library.db"
    if os.name != "nt":                                   # POSIX file modes
        assert path.stat().st_mode & 0o777 == 0o600
    index = library("index")[1]["map"]
    row = next(row for row in index["rows"] if "Order" in row["symbols"])
    evidence = dict(kind="map", sha=index["sha"], evidence=row["evidence"])
    assert library("evidence", **dict(evidence, sha="wrong"))[0] == 400
    assert library("evidence", **dict(evidence, branch="other"))[0] == 400
    os.unlink(runner.store._path(*jobs_mod.target(spec)))
    server, runner = _local(tmp_path / "restart", stop, "", local_owner=True, desktop=True,
                            workspace_path=str(tmp_path / "workspace.json"))
    monkeypatch.setattr(runner, "view", lambda *args: pytest.fail("unexpected job view"))
    monkeypatch.setattr(runner, "submit", lambda *args: pytest.fail("unexpected job"))
    data = library("open_trace", id=key)[1]["data"]
    assert data["flow"]["steps"] and "sources" not in data
    assert not any("screens" in p for p in data["story"])
    saved = library("list")[1]
    assert saved["notes"][0]["body"] == "verify permissions"
    assert {r["kind"] for r in saved["runs"]} == {"flow", "map"}
    assert library("index")[1]["map"]["rows"] == index["rows"]
    assert library("evidence", **evidence)[1]["row"]["graph"]["nodes"]
    for run in saved["runs"]:
        assert run["retained"]
        artifact = library("open_run", id=run["id"])[1]
        assert ("rows" if run["kind"] == "map" else "trace") in artifact
        assert "sources" not in json.dumps(artifact)
    assert library("remove_trace", id=key)[0] == 200
    assert library("relink", id=note, kind="trace", ref=key, sha=rec["sha"], title="purge")[0] == 400
    assert library("relink", **dict(evidence, kind="endpoint", id=note, title=row["route"], route=row["route"]))[0] == 200
    linked = library("list")[1]["notes"][0]
    assert linked["target"]["original"]["ref"] == key and linked["body"] == "verify permissions"
    assert library("open_trace", id=key)[0] == 400
    assert library("remove_note", id=note)[0] == 200
    assert not library("list")[1]["notes"]


def test_desktop_collections_share_checkouts(tmp_path, repo, stop):
    server, runner = _local(tmp_path, stop, "", local_owner=True, desktop=True)

    def change(action, **fields):
        return _post(server, "/api/workspace", dict(action=action, **fields))

    assert change("add", repo=repo)[0] == 200
    assert change("collection", name="Unknown", members=["missing"])[0] == 400
    first = change("collection", name="Checkout", members=[repo, repo])[1]
    key = first["collection"]
    assert first["collections"][0]["members"] == [repo]
    assert change("collection", name="checkout", members=[repo])[0] == 400
    second = change("collection", name="Payments", members=[repo])[1]
    assert len(second["collections"]) == 2
    assert change("collection", id=key, name="Store", members=[repo])[0] == 200
    assert change("scope", repo=repo)[1]["scope"] == repo
    assert change("select_collection", id=key)[1]["scope"] == ""
    assert json.loads(_get(server, "/api/workspace")[1])["collection"] == key
    restarted, _ = _local(tmp_path / "restart", stop, "", local_owner=True, desktop=True,
                          workspace_path=str(tmp_path / "workspace.json"))
    restored = json.loads(_get(restarted, "/api/workspace")[1])
    assert restored["collection"] == key and len(restored["repos"]) == 1
    assert [group["members"] for group in restored["collections"]] == [[repo], [repo]]
    final = change("remove_collection", id=key)[1]
    assert not final["collection"] and len(final["repos"]) == len(final["collections"]) == 1
    assert not runner.by_key


def test_desktop_retention_is_bounded_and_isolates_same_named_checkouts(tmp_path, stop):
    import time

    from lenscheck.server import library

    server, runner = _local(tmp_path, stop, "", local_owner=True, desktop=True)
    repos = [tmp_path / parent / "shop" for parent in ("A", "B")]
    for repo in repos:
        repo.mkdir(parents=True)
        _git(repo, "init", "-q", "-b", "main")
        assert _post(server, "/api/workspace", dict(action="add", repo=str(repo)))[0] == 200
    for i in range(22):
        job = dict(id=str(i), state="done", sha=f"rev-{i}", finished_at="2026-12-30T12:00:00Z")
        library.record({"jobs": runner}, dict(kind="review", repo=str(repos[0]), worktree=True), job,
                       time.time(), dict(raw_diff="private", changes=[dict(route="a/", source="private")]))
    def read(repo, action, **fields):
        return _post(server, "/api/library", dict(repo=str(repo), action=action, **fields))
    runs = read(repos[0], "list")[1]["runs"]
    assert len(runs) == 22 and sum(r["retained"] for r in runs) == 20
    assert read(repos[0], "open_run", id="0")[0] == 400
    assert read(repos[1], "open_run", id="21")[0] == 400
    assert read(repos[0], "open_run", id="21")[1]["rows"] == [{"route": "a/"}]


def test_desktop_reconnect_preserves_library_and_refuses_to_merge(tmp_path, repo, stop):
    server, runner = _local(tmp_path, stop, "", local_owner=True, desktop=True)

    def action(endpoint, operation, **params):
        return _post(server, "/api/" + endpoint, {"repo": repo, "action": operation, **params})

    assert action("workspace", "add")[0] == 200
    assert action("workspace", "collection", name="Backend", members=[repo])[0] == 200
    job, _ = runner.submit({"kind": "map", "repo": repo})
    assert _settle(runner, job)["state"] == "done"
    index = action("library", "index")[1]["map"]
    row = next(r for r in index["rows"] if r["route"] == "orders/")
    item = action("bookmarks", "save", sha=index["sha"], computed_at=index["at"], route=row["route"],
                  handler=row["handler"], methods=row["methods"])[1]["items"][0]
    ref = dict(kind="snapshot", ref=item["id"], sha=item["sha"], evidence=str(item["baseline_id"]))
    assert action("library", "note", text="keep this", title=row["route"], **ref)[0] == 200
    moved = str(tmp_path / "moved")
    os.rename(repo, moved)
    assert action("library", "evidence", **ref)[1]["row"]["handler"] == row["handler"]
    assert action("workspace", "reconnect", path=moved)[0] == 200
    repo = moved
    assert action("library", "list")[1]["notes"][0]["body"] == "keep this"
    assert action("library", "open_run", id=job["id"])[1]["rows"]
    assert action("library", "evidence", **ref)[1]["row"]["handler"] == row["handler"]
    assert json.loads(_get(server, "/api/workspace")[1])["collections"][0]["members"] == [moved]
    assert action("workspace", "remove")[0] == 200
    repo = str(tmp_path / "other")
    os.mkdir(repo)
    _git(repo, "init", "-q", "-b", "main")
    assert action("workspace", "add")[0] == 200
    assert action("workspace", "reconnect", path=moved)[0] == 400
    assert action("library", "list")[1]["notes"] == []


def test_a_repeat_scan_reuses_the_last_one_only_when_the_switch_is_on(repo, tmp_path, monkeypatch):
    spec = {"kind": "map", "repo": repo, "branch": None}
    _sha, plain = jobs_mod.run_job(_ctx(tmp_path), spec)
    assert "run" not in plain                                        # off by default: today's full scan
    monkeypatch.setenv("LENSCHECK_REUSE", "1")
    _sha, first = jobs_mod.run_job(_ctx(tmp_path), spec)
    assert first["run"]["type"] == "full" and first["run"]["why"] == "no snapshot"
    _write(repo, "NOTE.md", "a new working-tree state with no code change")
    _sha, second = jobs_mod.run_job(_ctx(tmp_path), spec)           # analyzed in a fresh temporary copy again
    assert second["run"]["type"] == "incremental" and second["run"]["reused"] == second["total"] > 0
    strip = lambda d: {k: v for k, v in d.items() if k not in ("run", "sha")}   # noqa: E731
    assert strip(second) == strip(first) == strip(plain)


def test_desktop_incremental_preference_controls_only_local_working_tree_maps(tmp_path, stop, repo, monkeypatch):
    server, runner = _local(tmp_path, stop, "", desktop=True, local_owner=True)
    workspace = "/api/workspace"
    url = "/api/map?" + urlencode({"repo": repo})

    def change(enabled):
        return _post(server, workspace, {"action": "incremental_analysis", "enabled": enabled})

    def refresh(kind="map", branch=None):
        # The user's saved preference wins over any flag in an individual job request.
        status, response = _post(server, "/api/jobs", {"kind": kind, "repo": repo, "branch": branch, "reuse": True})
        assert status == 202, response
        queued = response["jobs"][0]
        assert not queued["note"], queued
        assert _settle(runner, queued["job"])["state"] == "done"
        spec = {"kind": kind, "repo": repo, "branch": branch}
        return runner.store.get(*jobs_mod.target(spec))["data"]

    assert _post(server, workspace, {"action": "add", "repo": repo})[0] == 200
    assert json.loads(_get(server, workspace)[1])["incremental_analysis"] is False
    for invalid in (None, "false", 1, []):
        assert change(invalid)[0] == 400
    monkeypatch.setenv("LENSCHECK_REUSE", "1")
    assert "run" not in refresh()
    monkeypatch.delenv("LENSCHECK_REUSE")
    assert change(True)[1]["incremental_analysis"] is True
    assert refresh()["run"]["why"] == "no snapshot"
    assert "run" not in refresh(branch="main")
    assert "run" not in refresh(kind="audit")

    # Start another desktop session at the same workspace with a fresh result store.
    server, runner = _local(tmp_path / "restart", stop, "", desktop=True, local_owner=True,
                            workspace_path=str(tmp_path / "workspace.json"))
    state = json.loads(_get(server, workspace)[1])
    assert state["incremental_analysis"] is True and state["repos"][0]["repo"] == repo
    assert not runner.by_id
    first = json.loads(_get(server, url)[1])
    assert _settle(runner, first["job"])["state"] == "done"
    warm = json.loads(_get(server, url)[1])["data"]
    assert warm["run"]["reused"] == warm["total"] > 0
    assert refresh()["run"]["type"] == "incremental"
    assert change(False)[1]["incremental_analysis"] is False
    # Same revision, within the force-refresh cooldown. Turning off must still allow a full scan.
    full = refresh()
    assert "run" not in full and full["apps"] == warm["apps"]


def test_desktop_returning_to_map_does_not_start_a_job_on_cache_miss(tmp_path, stop, repo):
    server, runner = _local(tmp_path, stop, "", desktop=True, local_owner=True)
    assert _post(server, "/api/workspace", {"action": "add", "repo": repo})[0] == 200
    url = "/api/map?" + urlencode({"repo": repo})
    missing = json.loads(_get(server, url + "&cached=1")[1])
    assert missing["state"] == "missing" and missing["data"] is None and not runner.by_id

    first = json.loads(_get(server, url)[1])
    assert _settle(runner, first["job"])["state"] == "done"
    saved = json.loads(_get(server, url + "&cached=1")[1])
    assert saved["state"] == "fresh" and saved["data"]["total"] > 0
    assert len(runner.by_id) == 1
