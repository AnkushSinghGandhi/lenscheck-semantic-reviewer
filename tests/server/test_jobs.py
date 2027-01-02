"""The hosted dashboard shows the last saved analysis at once and refreshes it in the background: the saved
results, the job table (one job per result, throttled refresh), the request rules, the engineer-only routes,
and one real run through a child process against local bare repos."""
import json
import shutil
import subprocess
import threading
import time
from http.client import HTTPConnection
from pathlib import Path

import pytest

from lenscheck.server import jobs as jobs_mod
from lenscheck.server.jobs import Jobs, Store, flatten_audit, job_specs, target
from test_access import ACCESS
from test_serve_dashboard import _get, _start, stop  # noqa: F401  (stop is a fixture)
from test_sync import _git, _remote, _base
from test_dashboard import _billing, _shop

CRIT, HIGH, MED = "🔴", "🟠", "🟡"
SLUGS = {"acme/shop", "acme/billing"}


def _rec(route, sev, **kw):
    return {"route": route, "handler": "View", "auth": "open", "sev": sev, "why": "writes without login",
            "loc": "orders/views.py:3", "kind": "http", "methods": ["POST"], "tags": ["write"], **kw}


def _map(*recs):
    return {"apps": [{"app": "orders", "endpoints": list(recs)}]}


class Fake:
    """A stand-in for the engine: the commit it sees, the result it computes, and how often it ran."""

    def __init__(self, data=None):
        self.sha, self.data, self.calls, self.fail = "a" * 40, data or _map(_rec("orders/", CRIT)), [], None
        self.gate = None                                 # an Event a test sets to let the run finish

    def runner(self, ctx, spec):
        self.calls.append(spec)
        if self.gate:
            self.gate.wait(5)
        if self.fail:
            raise RuntimeError(self.fail)
        return self.sha, self.data

    def resolver(self, ctx, spec):
        return self.sha


def _jobs(tmp_path, fake):
    ctx = {"clone_dir": str(tmp_path / "repos"), "allowed_orgs": ["acme"], "timeout": 30}
    return Jobs(Store(str(tmp_path / "results")), ctx, runner=fake.runner, resolver=fake.resolver)


def _settle(jobs, job, timeout=30):
    # a real job starts a Python process, which can take seconds on a busy Windows runner
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if jobs.get_job(job["id"])["state"] in ("done", "failed"):
            return jobs.get_job(job["id"])
        time.sleep(0.02)
    raise AssertionError("job did not finish")


AUDIT = {"kind": "audit", "repo": "acme/shop", "branch": "main"}


# ---- saved results and the job table ---------------------------------------------------------------------

def test_a_saved_result_shows_at_once_and_only_a_missing_one_starts_a_job(tmp_path):
    fake = Fake()
    jobs = _jobs(tmp_path, fake)
    first = jobs.view(AUDIT)
    assert first["data"] is None and first["state"] == "running" and first["job"]["kind"] == "audit"
    _settle(jobs, first["job"])
    now = jobs.view(AUDIT)
    assert now["state"] == "fresh" and now["data"] == fake.data and now["sha"] == fake.sha
    assert now["computed_at"] and len(fake.calls) == 1
    assert jobs.view(AUDIT)["job"]["id"] == first["job"]["id"] and len(fake.calls) == 1     # nothing new started


def test_a_moved_branch_shows_the_old_result_as_stale_until_someone_refreshes(tmp_path):
    fake = Fake()
    jobs = _jobs(tmp_path, fake)
    _settle(jobs, jobs.view(AUDIT)["job"])
    old = fake.data
    fake.sha, fake.data = "b" * 40, _map(_rec("orders/", CRIT), _rec("refunds/", HIGH))
    stale = jobs.view(AUDIT)
    assert stale["state"] == "stale" and stale["data"] == old and stale["latest_sha"] == "b" * 40
    assert len(fake.calls) == 1                                  # a page view never burns an analysis
    job, why = jobs.submit(AUDIT, "ana", force=True)
    assert why == ""
    _settle(jobs, job)
    fresh = jobs.view(AUDIT)
    assert fresh["state"] == "fresh" and fresh["sha"] == "b" * 40 and fresh["data"] == fake.data


def test_ten_people_pressing_refresh_run_it_once_and_one_person_cannot_spam_it(tmp_path):
    fake = Fake()
    fake.gate = threading.Event()
    jobs = _jobs(tmp_path, fake)
    a, why_a = jobs.submit(AUDIT, "ana", force=True)
    b, why_b = jobs.submit(AUDIT, "raj", force=True)
    assert why_a == "" and why_b == "running" and a["id"] == b["id"]
    fake.gate.set()
    _settle(jobs, a)
    assert len(fake.calls) == 1
    assert jobs.submit(AUDIT, "ana", force=True)[1] == "throttled"
    assert jobs.submit(AUDIT, "raj", force=True)[1] == ""        # someone else may still refresh
    assert jobs.submit(AUDIT)[1] in ("fresh", "running")         # nothing new, nothing queued


def test_a_failed_analysis_says_why_keeps_the_old_result_and_is_not_retried_in_a_loop(tmp_path):
    fake = Fake()
    jobs = _jobs(tmp_path, fake)
    _settle(jobs, jobs.view(AUDIT)["job"])
    fake.sha, fake.fail = "c" * 40, "git exploded"
    job, _ = jobs.submit(AUDIT, "ana", force=True)
    assert _settle(jobs, job)["state"] == "failed"
    v = jobs.view(AUDIT)
    assert v["state"] == "stale" and v["data"] == _map(_rec("orders/", CRIT)) and "git exploded" in v["error"]
    other = {**AUDIT, "branch": "dev"}
    _settle(jobs, jobs.view(other)["job"])
    again = jobs.view(other)                                     # failed just now: wait before retrying
    assert again["state"] == "failed" and len(fake.calls) == 3


def test_results_survive_a_restart_and_a_damaged_file_is_a_miss(tmp_path):
    fake = Fake()
    jobs = _jobs(tmp_path, fake)
    _settle(jobs, jobs.view(AUDIT)["job"])
    restarted = _jobs(tmp_path, fake)
    assert restarted.view(AUDIT)["state"] == "fresh" and len(fake.calls) == 1
    kind, repo, name = target(AUDIT)
    path = restarted.store._path(kind, repo, name)
    open(path, "w").write("{not json")
    assert restarted.store.get(kind, repo, name) is None
    open(path, "w").write(json.dumps({"data": {}}))              # valid JSON, but not a result
    assert restarted.store.get(kind, repo, name) is None


def test_two_branches_and_two_repos_are_saved_apart(tmp_path):
    names = {target({"kind": "audit", "repo": r, "branch": b})[1:] for r in SLUGS for b in ("feature/x", "feature_x")}
    assert len(names) == 4                                       # `feature/x` and `feature_x` do not collide
    assert target({"kind": "audit", "repo": "acme/shop", "branch": "main"}) != target(
        {"kind": "map", "repo": "acme/shop", "branch": "main"})


# ---- what a request may ask for ----------------------------------------------------------------------------

def test_a_request_may_only_name_allowed_repos_and_plain_refs():
    ok = lambda slug: slug in SLUGS  # noqa: E731
    assert job_specs("audit", {"targets": "acme/shop@main, acme/billing"}, ok) == [
        {"kind": "audit", "repo": "acme/shop", "branch": "main"},
        {"kind": "audit", "repo": "acme/billing", "branch": None}]
    for bad in ("evil/x@main", "/etc/passwd", "https://github.com/acme/shop", "acme/shop@-x", "acme/shop@a..b",
                "acme/shop@--output=/tmp/x", "acme/shop@a b"):
        with pytest.raises(ValueError):
            job_specs("audit", {"targets": bad}, ok)
    with pytest.raises(ValueError):
        job_specs("audit", {"targets": ",".join(f"acme/shop@b{i}" for i in range(21))}, ok)
    with pytest.raises(ValueError):
        job_specs("nope", {"repo": "acme/shop"}, ok)
    with pytest.raises(ValueError):                              # a review needs something to compare
        job_specs("review", {"repo": "acme/shop"}, ok)
    assert job_specs("review", {"repo": "acme/shop", "base": "main", "head": "dev"}, ok)[0]["head"] == "dev"
    with pytest.raises(ValueError):
        job_specs("crossrepo", {"repos": "acme/shop"}, ok)
    spec = job_specs("crossrepo", {"repos": "acme/shop@main,acme/billing"}, ok)[0]
    assert spec["repos"] == ["acme/shop@main", "acme/billing"]


def test_the_audit_lists_only_critical_and_high_worst_first_without_the_graphs():
    data = _map(_rec("b/", HIGH, graph={"big": 1}), _rec("a/", CRIT), _rec("m/", MED))
    rows = flatten_audit("acme/shop", "main", "s" * 40, data)
    assert [(r["sev"], r["route"]) for r in rows] == [(CRIT, "a/"), (HIGH, "b/")]
    assert "graph" not in rows[0] and rows[0]["repo"] == "acme/shop" and rows[0]["branch"] == "main"


# ---- the hosted routes -------------------------------------------------------------------------------------

POLICY = {"version": 1, "default": {"runner": "actions", "rules": [{"base": "*", "fail_on": "none"}]},
          "access": ACCESS}
VIEWER = {"X-Forwarded-Groups": "acme", "X-Forwarded-User": "vi"}
ENGINEER = {"X-Forwarded-Groups": "acme, acme:backend", "X-Forwarded-User": "ana"}


def _hosted(tmp_path, stop, fake=None, **extra):
    fake = fake or Fake()
    jobs = _jobs(tmp_path, fake)
    tmp_path.mkdir(parents=True, exist_ok=True)
    f = tmp_path / "policy.json"
    f.write_text(json.dumps(POLICY))
    httpd = _start(tmp_path, app="dashboard", jobs=jobs, clone_dir=str(tmp_path / "repos"),
                   allowed_orgs=["acme"], policy=f"file:{f}", trust_proxy=True, **extra)
    stop(httpd)
    return httpd, jobs, fake


def _post(httpd, path, body, headers=None, ctype="application/json"):
    c = HTTPConnection("127.0.0.1", httpd.server_address[1])
    h = {"X-Lenscheck": "1", **(headers or {})}
    if ctype:
        h["Content-Type"] = ctype
    c.request("POST", path, body=json.dumps(body), headers=h)
    r = c.getresponse()
    return r.status, json.loads(r.read().decode() or "{}")


GATED = ["/api/audit?targets=acme/shop@main", "/api/map?repo=acme/shop&branch=main", "/api/repos",
         "/api/review?repo=acme/shop&base=main&head=dev", "/api/crossrepo?repos=acme/shop,acme/billing",
         "/api/refs?repo=acme/shop", "/api/prs?repo=acme/shop", "/api/source?repo=acme/shop&path=a.py",
         "/api/invariants?repo=acme/shop", "/api/blame?repo=acme/shop&id=x", "/api/jobs/abc123"]


def test_every_analysis_route_is_for_engineers_only(tmp_path, stop):
    httpd, _, _ = _hosted(tmp_path, stop)
    for path in GATED:
        assert _get(httpd, path, VIEWER)[0] == 403, path
        assert _get(httpd, path, {"X-Forwarded-Groups": "other-org"})[0] == 403, path
    assert _get(httpd, "/api/audit?targets=acme/shop@main", ENGINEER)[0] == 200
    assert _post(httpd, "/api/jobs", {"kind": "audit", "repo": "acme/shop"}, VIEWER)[0] == 403


def test_the_audit_answers_at_once_then_fills_in_and_merges_repos(tmp_path, stop):
    httpd, jobs, fake = _hosted(tmp_path, stop)
    q = "/api/audit?targets=acme/shop@main,acme/billing@main"
    code, body = _get(httpd, q, ENGINEER)
    first = json.loads(body)
    assert code == 200 and first["findings"] == [] and {t["state"] for t in first["targets"]} == {"running"}
    for t in first["targets"]:
        _settle(jobs, t["job"])
    got = json.loads(_get(httpd, q, ENGINEER)[1])
    assert {t["state"] for t in got["targets"]} == {"fresh"} and got["totals"] == {CRIT: 2}
    assert {r["repo"] for r in got["findings"]} == SLUGS and "graph" not in got["findings"][0]
    assert got["targets"][0]["sha"] == fake.sha


def test_the_map_page_data_comes_from_the_saved_result_and_filters_by_app(tmp_path, stop):
    httpd, jobs, _ = _hosted(tmp_path, stop)
    _settle(jobs, json.loads(_get(httpd, "/api/map?repo=acme/shop&branch=main&risky=1", ENGINEER)[1])["job"])
    v = json.loads(_get(httpd, "/api/map?repo=acme/shop&branch=main&risky=1&app=orders", ENGINEER)[1])
    assert v["state"] == "fresh" and v["data"]["apps"][0]["endpoints"][0]["route"] == "orders/"
    assert json.loads(_get(httpd, "/api/map?repo=acme/shop&branch=main&risky=1&app=nope", ENGINEER)[1]
                      )["data"]["apps"] == []


def test_a_repo_outside_the_allowed_orgs_or_a_path_or_url_is_refused(tmp_path, stop):
    httpd, _, fake = _hosted(tmp_path, stop)
    for repo in ("evil/x", "/etc", "https://github.com/acme/shop", "acme/.."):
        assert _get(httpd, f"/api/audit?targets={repo}@main", ENGINEER)[0] == 400, repo
        assert _get(httpd, f"/api/map?repo={repo}", ENGINEER)[0] == 400, repo
        assert _get(httpd, f"/api/refs?repo={repo}", ENGINEER)[0] == 403, repo
    assert fake.calls == []


def test_refresh_is_a_post_with_the_guards_and_is_throttled(tmp_path, stop):
    httpd, jobs, fake = _hosted(tmp_path, stop)
    body = {"kind": "audit", "repo": "acme/shop", "branch": "main"}
    assert _post(httpd, "/api/jobs", body, ENGINEER, ctype="text/plain")[0] == 415
    c = HTTPConnection("127.0.0.1", httpd.server_address[1])
    c.request("POST", "/api/jobs", body=json.dumps(body), headers={"Content-Type": "application/json", **ENGINEER})
    assert c.getresponse().status == 403                         # no X-Lenscheck header
    assert _post(httpd, "/api/jobs", {"kind": "audit", "repo": "evil/x"}, ENGINEER)[0] == 400
    code, out = _post(httpd, "/api/jobs", body, ENGINEER)
    assert code == 202 and out["jobs"][0]["job"]["kind"] == "audit" and out["jobs"][0]["note"] == ""
    _settle(jobs, out["jobs"][0]["job"])
    assert _post(httpd, "/api/jobs", body, ENGINEER)[1]["jobs"][0]["note"] == "throttled"
    job_id = out["jobs"][0]["job"]["id"]
    assert json.loads(_get(httpd, f"/api/jobs/{job_id}", ENGINEER)[1])["state"] == "done"
    assert _get(httpd, "/api/jobs/nope", ENGINEER)[0] == 404


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_poll_status_until_all_jobs_finish():
    """Drive the real page helper without sleeping through the backoff."""
    js = """
    global.window = {};
    global.location = {search: "?token=demo"};
    require("./lenscheck/web/jobs.js");
    const running = id => ({state: "running", job: {id}});
    const calls = [], delays = [], renders = [];
    const replies = [
      {targets: [{...running("a"), base: running("b")}], cross: running("c")},
      {state: "done"}, {state: "queued"}, {state: "running"},
      {state: "failed"}, {state: "running"},
      {state: "running"}, {state: "done"},
      {targets: [{state: "fresh", base: {state: "failed", error: "bad ref"}}], cross: {state: "fresh"}}
    ];
    global.fetch = async path => {
      calls.push(path);
      return {ok: true, json: async () => replies.shift()};
    };
    global.setTimeout = (fn, ms) => { delays.push(ms); return setImmediate(fn); };
    window.LCJobs.show("api/audit", view => renders.push(view), err => { throw err; });
    process.on("beforeExit", () => console.log(JSON.stringify({calls, delays, renders})));
    """
    result = subprocess.run(["node", "-e", js], cwd=Path(__file__).resolve().parents[2],
                            capture_output=True, text=True, check=True, timeout=10)
    got = json.loads(result.stdout)
    # Once a job finishes, even with an error, only its unfinished siblings are polled.
    polls = ["a", "b", "c", "b", "c", "c", "c"]
    paths = ["api/audit"] + ["api/jobs/" + job for job in polls] + ["api/audit"]
    assert got["calls"] == [path + "?token=demo" for path in paths]
    assert got["delays"] == [2500, 5000, 10000, 10000]
    first, last = got["renders"]
    assert first["targets"][0]["state"] == "running"
    assert last["targets"][0]["base"]["error"] == "bad ref"
    assert last["cross"]["state"] == "fresh"


def test_the_hosted_app_serves_the_tool_pages_and_nothing_that_writes_files(tmp_path, stop):
    httpd, _, _ = _hosted(tmp_path, stop)
    for page in ("/jobs.js", "/dashboard"):
        assert _get(httpd, page)[0] == 200, page
    for page in ("/map", "/app", "/crossrepo", "/flow"):             # views of the dashboard now
        assert _get(httpd, page)[0] == 302, page
    assert _post(httpd, "/api/invariants/confirm", {"repo": "acme/shop"}, ENGINEER)[0] == 403   # opens a PR, leads only
    assert json.loads(_get(httpd, "/api/config")[1])["hosted"] is True


# ---- one real run: clone, child process, result ------------------------------------------------------------

@pytest.fixture
def remotes(tmp_path, monkeypatch):
    base = tmp_path / "remotes"
    shop, bare = _remote(base, "acme/shop", _shop)
    _remote(base, "acme/billing", _billing)
    monkeypatch.setenv("LENSCHECK_GIT_BASE", _base(base))
    ctx = {"clone_dir": str(tmp_path / "clones"), "allowed_orgs": ["acme"], "timeout": 300}
    return shop, bare, ctx


def test_a_real_audit_clones_analyzes_in_a_child_process_and_flags_the_open_write(remotes):
    shop, _, ctx = remotes
    spec = {"kind": "audit", "repo": "acme/shop", "branch": "main"}
    assert jobs_mod.local_sha(ctx, spec) is None                  # not cloned yet
    sha, data = jobs_mod.run_job(ctx, spec)
    assert sha == _git(shop, "rev-parse", "HEAD") == jobs_mod.local_sha(ctx, spec)
    rows = jobs_mod.audit_rows("acme/shop", "main", sha, data)
    assert any(r["sev"] == CRIT and r["route"].startswith("orders") for r in rows), rows
    assert "graph" not in rows[0] and {r["sev"] for r in rows} >= {CRIT}           # flat rows, every severity
    with pytest.raises(ValueError):
        jobs_mod.local_sha(ctx, {**spec, "branch": "nope"})
    _, sync = jobs_mod.run_job(ctx, {"kind": "sync", "repo": "acme/shop"})
    assert sync == {"branches": ["main"], "default": "main"}


def test_a_real_review_and_cross_repo_run_the_same_way(remotes):
    shop, bare, ctx = remotes
    (shop / "NOTE.md").write_text("hello")
    _git(shop, "add", "-A")
    _git(shop, "commit", "-qm", "two")
    _git(shop, "push", "-q", str(bare), "main")
    sha, review = jobs_mod.run_job(ctx, {"kind": "review", "repo": "acme/shop", "commit": "main"})
    assert sha == _git(shop, "rev-parse", "HEAD")[:12] and "changes" in review
    _, cross = jobs_mod.run_job(ctx, {"kind": "crossrepo", "repos": ["acme/shop@main", "acme/billing"]})
    assert any(t["table"] == "orders" for t in cross["shared_tables"]) and cross["graph"]["nodes"]


def test_the_worker_saves_each_default_branch_audit_once_per_commit_and_skips_a_failing_repo(tmp_path):
    fake = Fake()
    store = Store(str(tmp_path / "results"))
    ctx = {"clone_dir": str(tmp_path), "allowed_orgs": [], "timeout": 5}

    def runner(c, spec):
        if spec["repo"] == "acme/bad":
            raise RuntimeError("boom")
        return fake.runner(c, spec)

    warm = lambda: jobs_mod.prewarm(store, ctx, ["acme/bad", "acme/shop"], runner=runner, resolver=fake.resolver)  # noqa: E731
    assert warm() == ["acme/shop"] and len(fake.calls) == 1       # the bad repo did not stop the good one
    assert store.get(*target({"kind": "audit", "repo": "acme/shop", "branch": None}))["data"] == fake.data
    assert warm() == [] and len(fake.calls) == 1                  # same commit: nothing recomputed
    fake.sha = "d" * 40
    assert warm() == ["acme/shop"] and len(fake.calls) == 2


def test_late_prewarm_cannot_overwrite_newer_dashboard_result(tmp_path):
    spec = dict(AUDIT, branch=None)
    root = str(tmp_path / "results")
    store = Store(root)
    entered, release = threading.Event(), threading.Event()
    old_sha, new_sha = "a" * 40, "b" * 40
    new_data = {"rows": [_rec("new/", HIGH)]}

    def old_runner(ctx, spec):
        entered.set()
        assert release.wait(5)
        return old_sha, {"rows": [_rec("old/", CRIT)]}

    worker = threading.Thread(target=jobs_mod.prewarm,
                              args=(Store(root), {}, [spec["repo"]]),
                              kwargs={"runner": old_runner, "resolver": lambda c, s: old_sha})
    worker.start()
    try:
        assert entered.wait(5)
        jobs = Jobs(store, {}, runner=lambda c, s: (new_sha, new_data), resolver=lambda c, s: new_sha)
        job, why = jobs.submit(spec, "ana", force=True)
        assert not why and _settle(jobs, job)["state"] == "done"
        assert store.get(*target(spec))["sha"] == new_sha
    finally:
        release.set()
        worker.join(5)
    assert not worker.is_alive()
    result = jobs.view(spec)
    assert result["state"] == "fresh" and result["sha"] == new_sha and result["data"] == new_data
    assert [p["sha"] for p in result["history"]] == [new_sha]


def test_late_dashboard_job_finishes_without_replacing_newer_prewarm(tmp_path):
    spec = dict(AUDIT, branch=None)
    root = str(tmp_path / "results")
    store = Store(root)
    entered, release = threading.Event(), threading.Event()
    old_sha, new_sha, next_sha = "a" * 40, "b" * 40, "c" * 40

    def old_runner(ctx, spec):
        entered.set()
        assert release.wait(5)
        return old_sha, {"rows": [_rec("old/", CRIT)]}

    jobs = Jobs(store, {}, runner=old_runner, resolver=lambda c, s: new_sha)
    job, why = jobs.submit(spec, "ana", force=True)
    assert not why
    try:
        assert entered.wait(5)
        assert jobs_mod.prewarm(Store(root), {}, [spec["repo"]],
                               runner=lambda c, s: (new_sha, {"rows": [_rec("new/", HIGH)]}),
                               resolver=lambda c, s: new_sha) == [spec["repo"]]
    finally:
        release.set()
    assert _settle(jobs, job)["state"] == "done"
    assert jobs.view(spec)["sha"] == new_sha
    assert jobs_mod.prewarm(Store(root), {}, [spec["repo"]],
                           runner=lambda c, s: (next_sha, {"rows": []}),
                           resolver=lambda c, s: next_sha) == [spec["repo"]]
    result = store.get(*target(spec))
    assert result["sha"] == next_sha
    assert [p["sha"] for p in result["history"]] == [new_sha, next_sha]
