"""Audit v2: every severity as flat rows, team-rule breaks, accepted at read time, NEW vs a base branch,
shared tables across the picked repos, and a trend line per branch."""
import json

import pytest

from lenscheck.server import jobs as jobs_mod
from lenscheck.server.jobs import Store
from test_dashboard import _write
from test_jobs import ENGINEER, POLICY, _hosted, _settle, remotes  # noqa: F401
from test_serve_dashboard import _get, stop  # noqa: F401
from test_sync import _git

CRIT, HIGH, MED, LOW = "🔴", "🟠", "🟡", "🟢"
OK = {"acme/shop", "acme/billing"}.__contains__
INV = [{"id": "auth-before-write", "statement": "Authenticated access before any DB write", "severity": "critical",
        "baseline_exceptions": [{"route": "orders/", "why": "open", "location": "orders/views.py:2"}], "confirmed": True}]


def _row(route, sev, **kw):
    return {"kind": "endpoint", "app": "orders", "route": route, "handler": "v", "auth": "open", "sev": sev,
            "why": "writes without login", "loc": "orders/views.py:2", "methods": ["POST"], "tags": ["open", "write"],
            "tables": ["Order"], **kw}


def test_a_target_may_name_a_base_branch_to_compare_with():
    pairs = jobs_mod.audit_targets("acme/shop@feat:main, acme/billing", OK)
    assert pairs[0] == ({"kind": "audit", "repo": "acme/shop", "branch": "feat"},
                        {"kind": "audit", "repo": "acme/shop", "branch": "main"})
    assert pairs[1] == ({"kind": "audit", "repo": "acme/billing", "branch": None}, None)
    for bad in ("acme/shop@feat:-x", "acme/shop:a..b", "evil/x:main"):
        with pytest.raises(ValueError):
            jobs_mod.audit_targets(bad, OK)


def test_each_saved_audit_adds_one_point_per_commit_to_its_trend(tmp_path):
    store = Store(str(tmp_path))
    spec = {"kind": "audit", "repo": "acme/shop", "branch": "main"}
    for sha, rows in (("a" * 40, [_row("x/", CRIT)]), ("a" * 40, [_row("x/", CRIT), _row("y/", HIGH)]),
                      ("b" * 40, [_row("x/", MED)])):
        jobs_mod._save(store, spec, sha, {"rows": rows}, 0)
    hist = store.get("audit", "acme/shop", jobs_mod.target(spec)[2])["history"]
    assert [(p["sha"][0], p["crit"], p["high"], p["med"]) for p in hist] == [("a", 1, 1, 0), ("b", 0, 0, 1)]


def test_a_real_audit_lists_every_endpoint_and_the_team_rule_breaks(remotes):
    shop, bare, ctx = remotes
    _write(shop, ".lenscheck/invariants.json", json.dumps(INV))
    _write(shop, "orders/views.py", "from django.contrib.auth.decorators import login_not_required\nfrom .models import Order\n@login_not_required\ndef create(request):\n"
           "    Order.objects.create(email=request.POST['email'])\n"
           "@login_not_required\ndef cancel(request):\n    Order.objects.filter(email=request.POST['email']).delete()\n")
    _write(shop, "urls.py", "from django.urls import path\nfrom orders import views\n"
           "urlpatterns = [path('orders/', views.create), path('orders/cancel/', views.cancel)]\n")
    _git(shop, "add", "-A")
    _git(shop, "commit", "-qm", "rules and cancel")
    _git(shop, "push", "-q", str(bare), "main")
    _, data = jobs_mod.run_job(ctx, {"kind": "audit", "repo": "acme/shop", "branch": None})
    rows = data["rows"]
    eps = {r["route"]: r for r in rows if r["kind"] == "endpoint"}
    assert eps["orders/"]["sev"] == CRIT and eps["orders/"]["tables"] == ["Order"] and "graph" not in eps["orders/"]
    assert any(r["route"].startswith("command:") for r in rows)                   # not only the risky ones
    rules = {r["route"]: r for r in rows if r["kind"] == "rule"}
    assert rules["orders/cancel/"]["rule"] == "auth-before-write" and rules["orders/cancel/"]["sev"] == CRIT
    assert rules["orders/"]["known"] and not rules["orders/cancel/"]["known"]   # grandfathered vs new debt
    assert data["rules_file"] is True


class Branches:
    """A fake engine: main has one finding, feat adds a second; a cross-repo result says billing reads orders."""

    def __init__(self):
        self.calls = []

    def runner(self, ctx, spec):
        self.calls.append(spec)
        if spec["kind"] == "crossrepo":
            return "c" * 12, {"shared_tables": [{"table": "orders", "by_repo": {
                "shop@abc": {"written_by": [{"route": "orders/"}], "read_by": []},
                "billing@def": {"written_by": [], "read_by": [{"route": "command:bill"}]}}}]}
        rows = [_row("orders/", CRIT), _row("health/", LOW, tags=[])]
        if spec.get("branch") == "feat":
            rows.append(_row("orders/cancel/", CRIT))
        return ("f" if spec.get("branch") == "feat" else "a") * 40, {"rows": rows}

    def resolver(self, ctx, spec):
        return ("f" if spec.get("branch") == "feat" else "a") * 40


def _audited(tmp_path, stop, q):
    fake = Branches()
    httpd, jobs, _ = _hosted(tmp_path, stop)
    jobs.runner, jobs.resolver = fake.runner, fake.resolver
    body = json.loads(_get(httpd, q, ENGINEER)[1])
    for job in [t["job"] for t in body["targets"]] + [(t.get("base") or {}).get("job") for t in body["targets"]] + \
            [(body.get("cross") or {}).get("job")]:
        if job:
            _settle(jobs, job)
    for _ in range(3):
        body = json.loads(_get(httpd, q, ENGINEER)[1])
        if all(t["state"] == "fresh" for t in body["targets"]):
            break
    return httpd, body


def test_new_findings_against_the_base_and_low_ones_are_counted_not_listed(tmp_path, stop):
    httpd, body = _audited(tmp_path, stop, "/api/audit?targets=acme/shop@feat:main")
    for _ in range(50):
        if all("new" in r for r in body["findings"]):
            break
        body = json.loads(_get(httpd, "/api/audit?targets=acme/shop@feat:main", ENGINEER)[1])
    new = {r["route"]: r.get("new") for r in body["findings"]}
    assert new == {"orders/": False, "orders/cancel/": True}
    assert body["targets"][0]["base"]["job"]["id"]
    assert body["totals"] == {CRIT: 2, LOW: 1} and body["targets"][0]["base"]["branch"] == "main"


def test_an_accepted_finding_is_listed_but_not_counted_without_a_recompute(tmp_path, stop):
    httpd, body = _audited(tmp_path, stop, "/api/audit?targets=acme/shop@main")
    assert body["totals"][CRIT] == 1
    (tmp_path / "policy.json").write_text(json.dumps(dict(POLICY, accepted=[
        {"repo": "acme/shop", "rule": "auth-before-write", "route": "orders/", "reason": "public form", "by": "ana",
         "at": "2026-12-17", "until": "2099-01-01"}])))
    body = json.loads(_get(httpd, "/api/audit?targets=acme/shop@main", ENGINEER)[1])
    row = next(r for r in body["findings"] if r["route"] == "orders/")
    assert row["accepted"]["reason"] == "public form" and CRIT not in body["totals"]


def test_cross_repo_marks_an_endpoint_whose_table_another_repo_reads(tmp_path, stop):
    httpd, body = _audited(tmp_path, stop, "/api/audit?targets=acme/shop@main,acme/billing@main&cross=1")
    for _ in range(50):
        if body["cross"] and body["cross"]["state"] == "fresh":
            break
        body = json.loads(_get(httpd, "/api/audit?targets=acme/shop@main,acme/billing@main&cross=1", ENGINEER)[1])
    shop = next(r for r in body["findings"] if r["repo"] == "acme/shop" and r["route"] == "orders/")
    assert shop["shared_with"] == [{"repo": "billing", "how": "reads", "table": "orders"}]
