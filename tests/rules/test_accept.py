"""Accept / false positive: an accepted invariant finding stops blocking, stays visible with its reason,
keeps its identity (SARIF marks it suppressed, same fingerprint), and comes back when it expires."""
import copy

from lenscheck.rules import policy
from conftest import BLOG
from lenscheck.review.diff import build_review, build_sarif
from lenscheck.rules.enforce import enforce, render_section
from lenscheck.engine import analyze_repo
from test_enforce import CORPUS
from test_policy import POL

ROUTE = "api/open-write"
ENTRY = {"repo": "acme/blog", "rule": "auth-before-write", "route": ROUTE,
         "reason": "public signup form, rate-limited at the proxy", "by": "ana@acme.dev",
         "at": "2026-12-09", "until": "2099-01-01"}


def _pr():
    head = analyze_repo(BLOG)
    return [e for e in head if "open-write" not in e.route], head


def _with(entries):
    return dict(copy.deepcopy(POL), accepted=entries)


def test_accepted_entries_are_validated():
    assert policy.validate(_with([ENTRY, dict(ENTRY, route="api/other", until=None)])) == []
    assert policy.validate(_with([{k: v for k, v in ENTRY.items() if k not in ("by", "at", "until")}])) == []
    for entry, expect in [
        (dict(ENTRY, reason="  "), "accepted[0]: reason is required"),
        ({k: v for k, v in ENTRY.items() if k != "reason"}, "accepted[0]: reason is required"),
        (dict(ENTRY, until="next week"), "accepted[0]: until must be a date (YYYY-MM-DD)"),
        (dict(ENTRY, until="2026-02-30"), "accepted[0]: until must be a date (YYYY-MM-DD)"),
        (dict(ENTRY, repo="blog"), "accepted[0]: repo must be owner/name"),
        (dict(ENTRY, rule="Auth Before Write"), "accepted[0]: rule must be an invariant id"),
        (dict(ENTRY, route=""), "accepted[0]: route must be 1-500 characters"),
        (dict(ENTRY, note="x"), "accepted[0]: unknown key 'note'"),
    ]:
        errs = policy.validate(_with([entry]))
        assert any(expect in e for e in errs), (expect, errs)
    dup = policy.validate(_with([ENTRY, dict(ENTRY, repo="ACME/blog", reason="again")]))
    assert any("accepted[1]: duplicate (same repo, rule and route)" in e for e in dup)
    assert any("accepted: must be a list" in e for e in policy.validate(_with({"x": 1})))


def test_accepted_for_picks_this_repos_live_entries():
    pol = _with([ENTRY,
                 dict(ENTRY, route="api/old", until="2020-01-01"),          # expired → the finding is back
                 dict(ENTRY, route="api/forever", until=None),
                 dict(ENTRY, repo="acme/other")])
    got = policy.accepted_for(pol, "ACME/Blog", today="2026-12-09")
    assert set(got) == {("auth-before-write", ROUTE), ("auth-before-write", "api/forever")}
    assert got[("auth-before-write", ROUTE)]["reason"] == ENTRY["reason"]
    assert policy.accepted_for(pol, "acme/blog", today="2099-01-01")          # `until` is inclusive
    assert ("auth-before-write", ROUTE) not in policy.accepted_for(pol, "acme/blog", today="2099-01-02")
    assert policy.accepted_for(POL, "acme/blog") == {} and policy.accepted_for(pol, None) == {}


def test_an_accepted_violation_stops_blocking_but_stays_visible():
    base, head = _pr()
    acc = policy.accepted_for(_with([ENTRY]), "acme/blog", today="2026-12-09")
    findings = enforce(CORPUS, base, head, accepted=acc)
    kinds = [f["kind"] for f in findings]
    assert "NEW VIOLATION" not in kinds and "ACCEPTED" in kinds
    acc_f = next(f for f in findings if f["kind"] == "ACCEPTED")
    assert acc_f["id"] == "auth-before-write" and [r[0] for r in acc_f["rows"]] == [ROUTE]
    assert enforce(CORPUS, base, head, accepted={})[0]["kind"] == "NEW VIOLATION"   # unchanged without it

    md = render_section(findings)
    assert "ACCEPTED" in md and ENTRY["reason"] in md and "ana@acme.dev" in md and "2099-01-01" in md


def test_sarif_marks_an_accepted_finding_suppressed_with_the_same_identity():
    base, head = _pr()
    meta = dict(title="t", base="b", head="h", shortstat="", inv_section="")

    def result(findings):
        res = build_sarif(build_review([], findings, meta, changed={}))["runs"][0]["results"]
        return next(r for r in res if ROUTE in r["message"]["text"])
    open_ = result(enforce(CORPUS, base, head))
    acc = result(enforce(CORPUS, base, head,
                         accepted=policy.accepted_for(_with([ENTRY]), "acme/blog", today="2026-12-09")))
    assert acc["ruleId"] == open_["ruleId"] and acc["partialFingerprints"] == open_["partialFingerprints"]
    assert "suppressions" not in open_
    assert acc["suppressions"] == [{"kind": "external", "status": "accepted", "justification": ENTRY["reason"]}]
    assert acc["properties"]["status"] == "ACCEPTED"
