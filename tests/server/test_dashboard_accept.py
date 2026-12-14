"""Accepted findings on the dashboard: they leave the open-write count, stay listed as accepted, and the PR
bot's reviews get them too."""
import json

from lenscheck.server import dashboard
from test_dashboard import _write
from test_dashboard_github import _fetch, _gh_shop

ENTRY = {"repo": "acme/shop", "rule": "auth-before-write", "route": "orders/", "reason": "public order form",
         "by": "ana@acme.dev", "at": "2026-12-09"}
INV = [{"id": "auth-before-write", "statement": "Authenticated access before any DB write",
        "severity": "critical", "baseline_exceptions": [], "confirmed": True}]


def _policy(path, entries):
    path.write_text(json.dumps({"version": 1, "accepted": entries,
                                "default": {"runner": "bot", "rules": [{"base": "*", "fail_on": "violation"}]}}))
    return f"file:{path}"


def test_refresh_honours_accepted_findings(tmp_path):
    shop = _gh_shop(tmp_path)                                 # acme/shop; orders/ is an open write
    _write(shop, ".lenscheck/invariants.json", json.dumps(INV))
    before = dashboard.refresh([str(shop)], str(tmp_path / "a"))
    assert before["totals"]["open_writes"] == 1
    still = {f["kind"]: f for f in before["repos"][0]["invariants"]["findings"]}["STILL-VIOLATING"]
    assert still["routes"][0]["route"] == "orders/"           # what the page offers "Accept" on
    assert still["id"] == "auth-before-write"                   # the rule an accepted entry names

    data = dashboard.refresh([str(shop)], str(tmp_path / "b"), policy=_policy(tmp_path / "p.json", [ENTRY]))
    repo = data["repos"][0]
    assert data["totals"]["open_writes"] == 0 and repo["accepted_count"] == 1
    assert next(a for a in repo["apps"] if a["app"] == "orders")["open_writes"] == 0
    assert repo["risky"][0]["route"] == "orders/" and repo["risky"][0]["accepted"]["reason"] == "public order form"
    kinds = {f["kind"]: f for f in repo["invariants"]["findings"]}
    assert "STILL-VIOLATING" not in kinds and kinds["ACCEPTED"]["routes"][0]["route"] == "orders/"
    assert data["settings"]["policy_error"] is None


def test_an_unreadable_policy_accepts_nothing_and_says_so(tmp_path):
    shop = _gh_shop(tmp_path)
    data = dashboard.refresh([str(shop)], str(tmp_path / "out"), policy=f"file:{tmp_path}/missing.json")
    assert data["totals"]["open_writes"] == 1 and data["settings"]["policy_error"]


def test_the_bot_review_gets_the_accepted_findings(tmp_path):
    shop, seen = _gh_shop(tmp_path), []

    def review(url, pr=None, invariants_path=None, accepted=None):
        seen.append(accepted)
        return {"report": "", "review": {"changes": []}, "findings": [], "changes": []}
    dashboard.poll([str(shop)], str(tmp_path / "out"), policy=_policy(tmp_path / "p.json", [ENTRY]),
                   review=review, post=lambda *a: None, fetch=_fetch())
    assert seen == [{("auth-before-write", "orders/"): ENTRY}]
