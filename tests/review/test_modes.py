"""Review modes (strict / balanced / quiet): only how an unknown login is ranked and how much the PR comment shows.
A confirmed 🔴 is 🔴 in every mode, and quiet never drops a 🔴/🟠 from the comment."""
import pytest

from lenscheck.engine.analyzer import Edge, Endpoint
from lenscheck.review.diff import CRIT, HIGH, MED, LOW, MODES, diff, endpoint_risk, resolve_mode
from lenscheck.review.report import render_comment
from lenscheck.rules import policy

META = dict(title="PR #7", shortstat="", findings=[], contradictions=[], guards=[])
UNKNOWN = Edge("?", [], note="no permission_classes and no DRF default resolvable")
WRITE = dict(e3_db_tables=Edge("✓", ["Order:write"]))


def _view(route="orders/", **edges):
    ep = Endpoint(route=route, handler="V", file="apps/a/v.py", line=3, methods=["POST"])
    ep.e1_route_handler, ep.e2_auth = Edge("✓", []), Edge("✓", ["IsAuthenticated"])
    for e in ("e3_db_tables", "e4_external", "e5_async", "e6_pii", "e7_cache"):
        setattr(ep, e, Edge("✓", []))
    for name, edge in edges.items():
        setattr(ep, name, edge)
    return ep


def test_a_confirmed_critical_is_critical_in_every_mode():
    open_write = _view(e2_auth=Edge("✓", ["AllowAny"]), **WRITE)
    leak = _view(e2_auth=UNKNOWN, e6_pii=Edge("✓", ["email → requests.post"]))
    for mode in MODES:
        assert endpoint_risk(open_write, mode)[0] == CRIT, mode
        assert endpoint_risk(leak, mode)[0] == CRIT, mode
        assert diff([_view()], [_view(e2_auth=Edge("✓", ["AllowAny"]), **WRITE)], mode)[0]["sev"] == CRIT, mode


def test_strict_ranks_an_unknown_login_with_a_write_as_critical():
    ep = _view(e2_auth=UNKNOWN, **WRITE)
    assert [endpoint_risk(ep, m)[0] for m in MODES] == [CRIT, HIGH, HIGH]
    changed = [diff([_view(e2_auth=UNKNOWN)], [_view(e2_auth=UNKNOWN, **WRITE)], m)[0]["sev"] for m in MODES]
    assert changed == [CRIT, HIGH, HIGH]


def test_quiet_folds_verify_findings_and_leaves_out_lower_ones():
    new_unknown = diff([], [_view("verify/", e2_auth=UNKNOWN, **WRITE)])
    new_open = diff([], [_view("open/", e2_auth=Edge("✓", ["AllowAny"]), **WRITE)])
    low = diff([_view("read/")], [_view("read/", e3_db_tables=Edge("✓", ["Item:read"]))])
    changes = new_open + new_unknown + low
    assert [c["sev"] for c in changes] == [CRIT, HIGH, MED] and new_unknown[0]["verify"]

    balanced = render_comment(changes, META, report_url="https://x.test")
    quiet = render_comment(changes, dict(META, mode="quiet"), report_url="https://x.test")
    assert "New DB access: Item" in balanced and "Mode:" not in balanced
    assert "New DB access: Item" not in quiet and "1 lower-risk change (🟡/🟢) not listed here" in quiet
    # never dropped: the open one is listed, the unknown one sits in a folded block, and the headline counts both
    assert "POST /open/" in quiet.split("<details>")[0] and "<details><summary>🟠 Verify the login on 1 change" in quiet
    assert "POST /verify/" in quiet.split("<details>")[1]
    assert quiet.startswith("### Lenscheck · 🔴 2 things to check"), quiet[:80]
    assert "Mode: **quiet**" in quiet


def test_strict_lists_every_item():
    many = [c for i in range(14) for c in diff([], [_view(f"r{i}/", e2_auth=Edge("✓", ["AllowAny"]), **WRITE)])]
    assert "+4 more to check" in render_comment(many, META, report_url="https://x.test")
    strict = render_comment(many, dict(META, mode="strict"), report_url="https://x.test")
    assert "more to check" not in strict and "14. 🔴 **New endpoint POST /r13/**" in strict


def test_the_mode_comes_from_the_flag_then_the_policy_then_the_environment(monkeypatch):
    monkeypatch.delenv("LENSCHECK_MODE", raising=False)
    assert resolve_mode() == "balanced" and resolve_mode("quiet") == "quiet"
    monkeypatch.setenv("LENSCHECK_MODE", "strict")
    assert resolve_mode() == "strict" and resolve_mode("quiet") == "quiet"
    monkeypatch.setenv("LENSCHECK_MODE", "loud")
    with pytest.raises(ValueError):
        resolve_mode()
    pol = {"version": 1, "default": {"runner": "actions", "mode": "quiet", "rules": [{"base": "*", "fail_on": "none"}]},
           "repos": {"o/strict": {"runner": "actions", "mode": "strict", "rules": [{"base": "*", "fail_on": "crit"}]},
                     "o/plain": {"runner": "actions", "rules": [{"base": "*", "fail_on": "none"}]}}}
    assert policy.validate(pol) == []
    assert [policy.resolve(pol, s, "main")["mode"] for s in ("o/strict", "o/plain", "o/other")] == \
        ["strict", "quiet", "quiet"]
    bad = dict(pol, default=dict(pol["default"], mode="loud"))
    assert any("mode must be one of" in e for e in policy.validate(bad))


def test_a_trend_restarts_when_the_mode_switches_to_or_from_strict(tmp_path):
    # strict counts are not comparable with balanced ones; quiet ranks like balanced, so it keeps the line
    import json
    import time
    from lenscheck.server import dashboard, jobs
    store = jobs.Store(str(tmp_path / "store"))
    spec = {"kind": "audit", "repo": "o/r", "branch": None}
    rows = lambda n: {"rows": [{"sev": CRIT}] * n}                     # noqa: E731
    for sha, n, mode in (("a", 1, "balanced"), ("b", 2, "quiet"), ("c", 5, "strict"), ("d", 6, "strict")):
        jobs._save(store, spec, sha, dict(rows(n), mode=mode), time.time())
    hist = store.get(*jobs.target(spec))["history"]
    assert [(p["sha"], p["crit"], p["mode"]) for p in hist] == [("c", 5, "strict"), ("d", 6, "strict")]

    snaps = tmp_path / "out" / "snapshots"
    snaps.mkdir(parents=True)
    for day, crit, mode in (("2026-12-01", 3, None), ("2026-12-08", 3, "balanced"), ("2026-12-15", 9, "strict")):
        (snaps / f"{day}.json").write_text(json.dumps({"date": day, "repos": {"r": {"crit": crit, "mode": mode}}}))
    assert [t["totals"]["crit"] for t in dashboard.load_trend(str(tmp_path / "out"))] == [0, 0, 9]
