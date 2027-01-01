"""The dashboard's Explore drill-downs (dashboard v2, phases 3–5): repo map, invariants, cross-repo, flow."""
import base64
import json

import pytest

from lenscheck.server import jobs as jobs_mod
from lenscheck.server.jobs import job_specs
from test_jobs import ENGINEER, Fake, _hosted, _post, remotes  # noqa: F401
from test_serve_dashboard import _get, stop  # noqa: F401
from test_sync import _git

OK = {"acme/shop", "acme/billing"}.__contains__
LEAD = {"X-Forwarded-Groups": "acme, acme:leads", "X-Forwarded-User": "lea", "X-Forwarded-Email": "lea@acme.dev"}
CAND = {"id": "auth-before-write", "statement": "Authenticated access before any DB write", "kind": "ratio",
        "severity": "critical", "observed": {"ok": 3, "total": 4, "ratio": 0.75},
        "baseline_exceptions": [{"route": "orders/", "why": "open", "location": "orders/views.py:2"}],
        "confirmed": False, "owner": None}


# ---- the pages and their files ------------------------------------------------------------------------------

def test_the_views_and_the_shared_graph_are_served_and_the_map_page_uses_it(tmp_path, stop):
    httpd, _, _ = _hosted(tmp_path, stop)
    for f in ("/views/map.js", "/views/invariants.js", "/graph.js"):
        assert _get(httpd, f)[0] == 200, f
    import os
    from lenscheck.server import serve
    page = open(os.path.join(serve.HERE, "web", "map.html"), encoding="utf-8").read()
    assert '<script src="graph.js"></script>' in page and "function drawGraph" not in page and "embed" not in page


# ---- discovering, blaming and confirming rules ---------------------------------------------------------------

def test_a_blame_names_a_plain_rule_id_and_an_optional_route():
    spec = job_specs("blame", {"repo": "acme/shop", "id": "auth-group:staff", "route": "orders/<int:pk>/"}, OK)[0]
    assert spec == {"kind": "blame", "repo": "acme/shop", "id": "auth-group:staff", "route": "orders/<int:pk>/"}
    for bad in ({"id": "Auth Before"}, {"id": "x;rm"}, {"id": "auth-before-write", "route": "-x"},
                {"id": "auth-before-write", "route": "a\nb"}, {}):
        with pytest.raises(ValueError):
            job_specs("blame", {"repo": "acme/shop", **bad}, OK)
    assert job_specs("invariants", {"repo": "acme/shop"}, OK) == [{"kind": "invariants", "repo": "acme/shop"}]


def test_a_real_discovery_and_blame_run_as_saved_jobs(remotes):
    shop, _, ctx = remotes
    sha, d = jobs_mod.run_job(ctx, {"kind": "invariants", "repo": "acme/shop"})
    assert sha == jobs_mod.local_sha(ctx, {"kind": "invariants", "repo": "acme/shop"})
    assert d["rules_file"] is False and d["confirmed_ids"] == [] and isinstance(d["candidates"], list)
    _, b = jobs_mod.run_job(ctx, {"kind": "blame", "repo": "acme/shop", "id": "auth-before-write", "route": None})
    assert b["id"] == "auth-before-write" and isinstance(b["text"], str) and b["text"]


class FakeGitHub:
    """Just enough of GitHub's REST API for one pull request; remembers what it was sent."""

    def __init__(self, existing=None):
        self.calls, self.existing = [], existing

    def __call__(self, method, url, body=None):
        self.calls.append((method, url, body))
        if method == "GET" and "/contents/" in url:
            if self.existing is None:
                return 404, {"message": "Not Found"}
            return 200, {"sha": "f" * 40, "content": base64.b64encode(json.dumps(self.existing).encode()).decode()}
        if method == "GET" and "/git/ref/heads/" in url:
            return 200, {"object": {"sha": "b" * 40}}
        if method == "POST" and url.endswith("/pulls"):
            return 201, {"number": 7, "html_url": "https://github.com/acme/shop/pull/7"}
        return 201, {}


def _discovered(tmp_path, stop, github):
    httpd, jobs, _ = _hosted(tmp_path, stop, repo_http=github)
    (tmp_path / "repos" / "acme" / "shop" / ".git").mkdir(parents=True)
    jobs.store.put("invariants", "acme/shop", "default", {"sha": "a" * 40, "data": {"candidates": [CAND]}})
    return httpd


def test_confirm_opens_a_pull_request_adding_the_rule_and_never_pushes(tmp_path, stop):
    gh = FakeGitHub()
    httpd = _discovered(tmp_path, stop, gh)
    body = {"repo": "acme/shop", "id": "auth-before-write"}
    assert _post(httpd, "/api/invariants/confirm", body, ENGINEER)[0] == 403         # leads and admins only
    assert _post(httpd, "/api/invariants/confirm", {**body, "id": "nope"}, LEAD)[0] == 404
    assert _post(httpd, "/api/invariants/confirm", {**body, "repo": "evil/x"}, LEAD)[0] == 403
    code, out = _post(httpd, "/api/invariants/confirm", body, LEAD)
    assert code == 200 and out["pr"] == 7 and out["branch"].startswith("lenscheck-rules/")
    put = next(b for m, u, b in gh.calls if m == "PUT")
    rules = json.loads(base64.b64decode(put["content"]))
    assert rules[0]["id"] == "auth-before-write" and rules[0]["confirmed"] and rules[0]["owner"] == "lea@acme.dev"
    assert rules[0]["baseline_exceptions"], "today's breaks stay known exceptions"
    assert "sha" not in put and put["branch"] == out["branch"]                     # a new file, on its own branch
    assert not any(m == "PUT" and "heads/main" in u for m, u, _ in gh.calls)


def test_confirm_says_when_the_rule_is_there_already_or_the_token_is_missing(tmp_path, stop, monkeypatch):
    httpd = _discovered(tmp_path, stop, FakeGitHub(existing=[dict(CAND, confirmed=True)]))
    assert _post(httpd, "/api/invariants/confirm", {"repo": "acme/shop", "id": "auth-before-write"}, LEAD)[0] == 409
    v = json.loads(_get(httpd, "/api/invariants?repo=acme/shop", LEAD)[1])
    assert v["can_confirm"] is True and v["state"] in ("fresh", "stale", "running")

    monkeypatch.delenv("LENSCHECK_REPO_WRITE_TOKEN", raising=False)
    plain, _, _ = _hosted(tmp_path / "b", stop)
    code, out = _post(plain, "/api/invariants/confirm", {"repo": "acme/shop", "id": "auth-before-write"}, LEAD)
    assert code == 400 and "LENSCHECK_REPO_WRITE_TOKEN" in out["error"]
    v = json.loads(_get(plain, "/api/invariants?repo=acme/shop", LEAD)[1])
    assert v["can_confirm"] is False and "LENSCHECK_REPO_WRITE_TOKEN" in v["confirm_note"]


# ---- flow: owner/name only, traced at a commit -----------------------------------------------------------------

def test_a_flow_request_names_an_entrypoint_or_a_journey_file_and_nothing_else():
    spec = job_specs("flow", {"repo": "acme/shop", "q": "orders/", "pick": "2"}, OK)[0]
    assert spec == {"kind": "flow", "repo": "acme/shop", "branch": None, "q": "orders/", "journey": None, "pick": 2}
    assert job_specs("flow", {"repo": "acme/shop", "journey": "signup.yaml"}, OK)[0]["journey"] == "signup.yaml"
    for bad in ({}, {"q": "a", "journey": "b.yaml"}, {"q": "-x"}, {"q": "a\nb"}, {"journey": "../x.yaml"},
                {"journey": "a/b.yaml"}, {"journey": "x.py"}, {"q": "a", "pick": "0"}, {"q": "a", "pick": "x"}):
        with pytest.raises(ValueError):
            job_specs("flow", {"repo": "acme/shop", **bad}, OK)


def test_hosted_flow_never_takes_a_server_path(tmp_path, stop):
    httpd, jobs, fake = _hosted(tmp_path, stop)
    for repo in ("/etc", str(tmp_path), "https://github.com/acme/shop", "evil/x", "acme/.."):
        assert _get(httpd, f"/api/flow?repo={repo}&q=orders/", ENGINEER)[0] == 400, repo
        assert _get(httpd, f"/api/flow/candidates?repo={repo}", ENGINEER)[0] == 400, repo
    assert fake.calls == []
    code, body = _get(httpd, "/api/flow?repo=acme/shop&q=orders/", ENGINEER)
    assert code == 200 and json.loads(body)["state"] == "running"
    assert _get(httpd, "/views/flow.js")[0] == 200 and _get(httpd, "/flow.js")[0] == 200


def test_a_real_flow_is_traced_at_the_commit_and_shows_no_server_path(remotes):
    shop, _, ctx = remotes
    spec = {"kind": "flow", "repo": "acme/shop", "branch": None, "q": "orders/", "journey": None, "pick": None}
    sha, d = jobs_mod.run_job(ctx, spec)
    assert sha == _git(shop, "rev-parse", "HEAD")
    assert d["flow"]["entry"]["route"] == "orders/" and d["flow"]["origin"] == "shop"
    assert not d["flow"].get("repo_paths") and ctx["clone_dir"] not in json.dumps(d)


def test_several_matching_entrypoints_come_back_as_choices(remotes, monkeypatch):
    from lenscheck.repo import flow
    from lenscheck.server import dashboard as dash
    from lenscheck.server import jobrun
    shop, _, ctx = remotes
    jobs_mod.run_job(ctx, {"kind": "sync", "repo": "acme/shop"})
    ranked = [{"kind": "http", "route": "orders/", "handler": "create"}]

    def ambiguous(*a, **k):
        raise flow.Ambiguous(ranked)
    monkeypatch.setattr(flow, "build_flow", ambiguous)
    out = jobrun.run({"kind": "flow", "path": dash.clone_path(ctx["clone_dir"], "acme/shop"), "repo": "acme/shop",
                      "sha": _git(shop, "rev-parse", "HEAD"), "q": "o", "journey": None, "pick": None})
    assert out == {"ambiguous": True, "ranked": ranked}


# ---- Settings → Repo config ------------------------------------------------------------------------------------

def test_a_repo_config_is_proposed_as_a_pull_request_only_when_the_engine_would_read_it(tmp_path, stop, monkeypatch):
    # leads propose a repo's .lenscheck/config.json from the Settings page: a PR, never a push, and only a config the
    # engine accepts (D28: a review reads it from the base, so it applies once merged)
    gh = FakeGitHub(existing={"auth": {"ApiKeyPermission": "login"}})
    httpd = _discovered(tmp_path, stop, gh)
    new = {"auth": {"ApiKeyPermission": "app-key"}, "pii_fields": ["roll_number"], "money_words": ["wallet"]}
    assert _post(httpd, "/api/repo-config", {"repo": "acme/shop", "config": new}, ENGINEER)[0] == 403
    assert _post(httpd, "/api/repo-config", {"repo": "evil/x", "config": new}, LEAD)[0] == 403
    for bad in ({"auth": {"X": "logged-in"}}, {"pii_fields": "roll_number"}, {"ignore_paths": ["tests/"]}, []):
        code, out = _post(httpd, "/api/repo-config", {"repo": "acme/shop", "config": bad}, LEAD)
        assert code == 400 and ".lenscheck/config.json" in out["error"], (bad, out)
    assert not any(m == "PUT" for m, _, _ in gh.calls)
    assert json.loads(_get(httpd, "/api/config", LEAD)[1])["repo_config"] == {"ok": True, "note": ""}
    assert json.loads(_get(httpd, "/api/config", ENGINEER)[1])["repo_config"]["ok"] is False

    code, out = _post(httpd, "/api/repo-config", {"repo": "acme/shop", "config": new}, LEAD)
    assert code == 200 and out["pr"] == 7 and out["branch"].startswith("lenscheck-config/"), out
    put = next((u, b) for m, u, b in gh.calls if m == "PUT")
    assert put[0].endswith("/contents/.lenscheck/config.json") and put[1]["sha"] == "f" * 40     # replaces the file
    assert json.loads(base64.b64decode(put[1]["content"])) == new and put[1]["branch"] == out["branch"]
    assert not any(m == "PUT" and "heads/main" in u for m, u, _ in gh.calls)

    monkeypatch.delenv("LENSCHECK_REPO_WRITE_TOKEN", raising=False)
    plain, _, _ = _hosted(tmp_path / "b", stop)
    (tmp_path / "b" / "repos" / "acme" / "shop" / ".git").mkdir(parents=True)
    code, out = _post(plain, "/api/repo-config", {"repo": "acme/shop", "config": new}, LEAD)
    assert code == 400 and "LENSCHECK_REPO_WRITE_TOKEN" in out["error"]


def test_the_dashboard_shows_what_a_repo_config_says_or_why_it_is_ignored(tmp_path):
    from lenscheck.server.dashboard import _repo_config
    assert _repo_config(str(tmp_path)) is None
    (tmp_path / ".lenscheck").mkdir()
    (tmp_path / ".lenscheck" / "config.json").write_text('{"money_words": ["Wallet"]}')
    assert _repo_config(str(tmp_path)) == {"config": {"auth": {}, "pii_fields": [], "money_words": ["wallet"],
                                                     "ignore_paths": []}}
    (tmp_path / ".lenscheck" / "config.json").write_text('{"auth": {"X": "logged-in"}}')
    bad = _repo_config(str(tmp_path))
    assert "login" in bad["error"] and bad["text"] == '{"auth": {"X": "logged-in"}}'      # the file, to fix it
