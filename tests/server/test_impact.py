"""The Impact report and the Overview refresh of the hosted dashboard (dashboard v2, phases 1–2)."""
import json
import threading
import time

import pytest

from lenscheck.review import diff
from lenscheck.server import dashboard
from lenscheck.server import jobs as jobs_mod
from lenscheck.server.jobs import job_specs, target
from test_dashboard import _shop, _write
from test_jobs import ENGINEER, VIEWER, Fake, _hosted, _jobs, _post, _settle, remotes  # noqa: F401
from test_serve_dashboard import _get, stop  # noqa: F401
from test_sync import _git, _policy, _remote, _base, _billing

CRIT = "🔴"
ORDER = {"🔴": 0, "🟠": 1, "🟡": 2, "🟢": 3}
OK = {"acme/shop", "acme/billing"}.__contains__


# ---- what a request may ask for ----------------------------------------------------------------------------

def test_an_impact_request_takes_a_pr_number_and_other_repos_and_nothing_else():
    spec = job_specs("review", {"repo": "acme/shop", "pr": "12", "others": "acme/billing,acme/shop"}, OK)[0]
    assert spec["pr"] == 12 and spec["others"] == ["acme/billing"]          # the repo itself is not "other"
    for bad in ("0", "-1", "12; rm -rf /", "1e3", "abc"):
        with pytest.raises(ValueError):
            job_specs("review", {"repo": "acme/shop", "pr": bad}, OK)
    for bad in ("evil/x", "acme/billing@-x", "/etc"):
        with pytest.raises(ValueError):
            job_specs("review", {"repo": "acme/shop", "pr": "1", "others": bad}, OK)
    assert job_specs("dashboard", {"repo": "anything"}, OK) == [{"kind": "dashboard"}]


def test_a_review_saved_before_v2_keeps_its_key_and_a_pr_or_other_repos_get_their_own():
    old = {"kind": "review", "repo": "acme/shop", "base": "main", "head": "dev", "merge": None, "commit": None}
    assert target(old)[2] == jobs_mod._hash("main", "dev", "", "")
    keys = {target(s)[2] for s in (old, {**old, "pr": 3}, {**old, "others": ["acme/billing"]})}
    assert len(keys) == 3


def test_the_overview_refresh_runs_once_at_a_time_and_is_throttled_for_everyone(tmp_path):
    fake = Fake({"generated_at": "2026-12-17T10:00:00Z"})
    jobs = _jobs(tmp_path, fake)
    spec = {"kind": "dashboard"}
    assert jobs.current(spec) is None
    job, why = jobs.submit(spec, "ana", force=True)
    assert why == "" and _settle(jobs, job)["state"] == "done"
    assert jobs.submit(spec, "bo", force=True)[1] == "throttled"           # someone else, a moment later
    assert jobs.current(spec)["state"] == "done" and len(fake.calls) == 1


def test_one_refresh_at_a_time_per_dashboard_folder(tmp_path):
    order = []

    def hold(name, wait):
        with dashboard.refresh_lock(str(tmp_path)):
            order.append(name + " in")
            time.sleep(wait)
            order.append(name + " out")

    a = threading.Thread(target=hold, args=("worker", 0.3))
    a.start()
    time.sleep(0.05)
    hold("server", 0)
    a.join()
    assert order == ["worker in", "worker out", "server in", "server out"]


# ---- the routes ------------------------------------------------------------------------------------------------

def test_the_overview_refresh_is_for_engineers_and_its_state_comes_with_the_config(tmp_path, stop):
    httpd, jobs, fake = _hosted(tmp_path, stop, Fake({"generated_at": "2026-12-17T10:00:00Z"}))
    assert _post(httpd, "/api/jobs", {"kind": "dashboard"}, VIEWER)[0] == 403
    code, out = _post(httpd, "/api/jobs", {"kind": "dashboard"}, ENGINEER)
    assert code == 202 and out["jobs"][0]["job"]["kind"] == "dashboard"
    _settle(jobs, out["jobs"][0]["job"])
    assert json.loads(_get(httpd, "/api/config", ENGINEER)[1])["dashboard_job"]["state"] == "done"
    assert "dashboard_job" not in json.loads(_get(httpd, "/api/config", VIEWER)[1])


def test_a_pr_number_is_reviewed_in_hosted_mode_and_the_view_file_is_served(tmp_path, stop):
    httpd, jobs, fake = _hosted(tmp_path, stop)
    code, body = _get(httpd, "/api/review?repo=acme/shop&pr=7&others=acme/billing", ENGINEER)
    assert code == 200
    _settle(jobs, json.loads(body)["job"])
    assert fake.calls[-1] == {"kind": "review", "repo": "acme/shop", "base": None, "head": None, "merge": None,
                              "commit": None, "pr": 7, "others": ["acme/billing"]}
    assert _get(httpd, "/api/review?repo=acme/shop&pr=7;x", ENGINEER)[0] == 400
    code, js = _get(httpd, "/views/impact.js")
    assert code == 200 and "LCViews.impact" in js
    assert _get(httpd, "/views/../serve.py")[0] == 404 and _get(httpd, "/views/nope.js")[0] == 404


# ---- one real run: a PR fetched by number, its reach into another repo -----------------------------------------

def _pr(shop, bare, n, drop_rules=False):
    """A PR that adds an open endpoint deleting orders, pushed where GitHub keeps PR heads."""
    _git(shop, "checkout", "-q", "-b", f"pr{n}")
    if drop_rules:
        _git(shop, "rm", "-q", ".lenscheck/invariants.json")
    _write(shop, "orders/views.py", "from .models import Order\ndef create(request):\n"
           "    Order.objects.create(email=request.POST['email'])\n"
           "def cancel(request):\n    Order.objects.filter(email=request.POST['email']).delete()\n")
    _write(shop, "urls.py", "from django.urls import path\nfrom orders import views\n"
           "urlpatterns = [path('orders/', views.create), path('orders/cancel/', views.cancel)]\n")
    _git(shop, "add", "-A")
    _git(shop, "commit", "-qm", "cancel orders")
    _git(shop, "push", "-q", str(bare), f"HEAD:refs/pull/{n}/head")
    _git(shop, "checkout", "-q", "main")


def test_a_real_pr_is_fetched_by_number_and_its_reach_is_rated_no_higher_than_the_change(remotes):
    shop, bare, ctx = remotes
    _pr(shop, bare, 1)
    spec = {"kind": "review", "repo": "acme/shop", "pr": 1, "others": ["acme/billing"]}
    sha, r = jobs_mod.run_job(ctx, spec)
    assert sha == jobs_mod.local_sha(ctx, spec) and sha.startswith(_git(shop, "rev-parse", "pr1")[:12])
    assert r["pr"]["number"] == 1 and r["pr"]["base_from"].startswith("merge-base with main")
    assert r["rules_file"] is False
    new = [c for c in r["changes"] if c["route"].endswith("cancel/")]
    assert new and new[0]["tables"] == ["Order"]                         # the model, as the engine names it
    check = r["verdict"]
    assert check["sev"] == min((c["sev"] for c in r["changes"]), key=ORDER.get) and check["counts"]
    affected = r["crossrepo_impact"]["affected"]
    assert affected, "billing reads the orders table the PR now deletes from"
    assert {a["sev"] for a in affected} == {CRIT}         # the 🔴 cancel claims it, not the unchanged create
    sev_of = {c["route"]: c["sev"] for c in r["changes"]}
    for a in affected:
        assert a["seed"] in sev_of or a["sev"] is None
        if a["sev"]:
            assert ORDER[a["sev"]] >= ORDER[sev_of[a["seed"]]]              # never above the change


INV = [{"id": "auth-before-write", "statement": "Authenticated access before any DB write",
        "severity": "critical", "baseline_exceptions": [], "confirmed": True}]


def test_a_change_is_checked_by_the_base_rules_even_when_it_deletes_them_and_accepted_ones_dont_count(remotes, tmp_path):
    shop, bare, ctx = remotes
    _write(shop, ".lenscheck/invariants.json", json.dumps(INV))
    _git(shop, "add", "-A")
    _git(shop, "commit", "-qm", "team rules")
    _git(shop, "push", "-q", str(bare), "main")
    _pr(shop, bare, 4, drop_rules=True)
    _, r = jobs_mod.run_job(ctx, {"kind": "review", "repo": "acme/shop", "pr": 4})
    assert r["rules_file"] is True and r["rules_changed"] is True
    new = [f for f in r["invariants"] if f["kind"] == "NEW VIOLATION"]
    assert new and new[0]["id"] == "auth-before-write" and r["verdict"]["headline"].startswith("🔴 Breaks 1 team rule")

    pol = tmp_path / "policy.json"
    pol.write_text(json.dumps({"version": 1, "default": {"runner": "actions", "rules": [{"base": "*", "fail_on": "none"}]},
                               "accepted": [{"repo": "acme/shop", "rule": "auth-before-write",
                                                            "route": "orders/cancel/", "reason": "admin only",
                                                            "by": "ana", "at": "2026-12-17"}]}))
    _, r = jobs_mod.run_job({**ctx, "policy": f"file:{pol}"}, {"kind": "review", "repo": "acme/shop", "pr": 4})
    kinds = {f["kind"] for f in r["invariants"]}
    assert "NEW VIOLATION" not in kinds and "ACCEPTED" in kinds
    assert not r["verdict"]["headline"].startswith("🔴 Breaks")


def test_the_pr_base_comes_from_github_when_it_can_be_read(remotes):
    shop, bare, ctx = remotes
    _pr(shop, bare, 2)
    main = _git(shop, "rev-parse", "main")
    ctx = {**ctx, "github_json": lambda url: {"base": {"sha": main}} if url.endswith("/acme/shop/pulls/2") else {}}
    _, r = jobs_mod.run_job(ctx, {"kind": "review", "repo": "acme/shop", "pr": 2})
    assert r["pr"]["base_from"] == "the PR's base on GitHub" and r["base"] == main[:len(r["base"])]


def test_the_dashboard_and_the_pr_comment_give_the_same_verdict(tmp_path):
    shop = tmp_path / "shop"
    _shop(shop)
    _git(shop, "init", "-q", "-b", "main")
    _git(shop, "add", "-A")
    _git(shop, "commit", "-qm", "init")
    _pr(shop, shop, 3)
    res = diff.run_review(str(shop), base="main", head="pr3")
    first = res["comment"].splitlines()[0]
    assert first == "### Lenscheck · " + res["review"]["verdict"]["headline"]
    assert res["review"]["verdict"]["sev"] == CRIT


def test_the_overview_refresh_fetches_the_monitored_repos_and_keeps_the_pr_feed_setting(tmp_path, monkeypatch):
    remotes_dir, clones, out = tmp_path / "remotes", tmp_path / "clones", tmp_path / "out"
    _remote(remotes_dir, "acme/shop", _shop)
    _remote(remotes_dir, "acme/billing", _billing)
    monkeypatch.setenv("LENSCHECK_GIT_BASE", _base(remotes_dir))
    out.mkdir()
    (out / "dashboard.json").write_text(json.dumps({"name": "acme", "settings": {"prs": 0}}))
    got = dashboard.refresh_monitored(_policy(tmp_path / "p.json", ["acme/shop", "acme/billing"]), str(clones), str(out))
    data = json.loads((out / "dashboard.json").read_text())
    assert got["repos"] == 2 and data["name"] == "acme" and data["generated_at"] == got["generated_at"]
    assert not (out / "sync.json").exists()                     # the worker's sync record is its own
    assert {r["name"]: r["slug"] for r in data["repos"]} == {"shop": "acme/shop", "billing": "acme/billing"}
