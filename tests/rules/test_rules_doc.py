"""Every finding links to a real RULES.md section, the security invariants carry their CWE/OWASP, and an
invariant alert keeps one identity when a NEW VIOLATION is merged and becomes STILL-VIOLATING."""
import os
import re

from conftest import BLOG
from lenscheck.review.diff import build_review, build_sarif, diff
from lenscheck.rules.enforce import RULES_DOC, STANDARDS, enforce, render_section
from lenscheck.engine import analyze_repo
from test_enforce import CORPUS

HERE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _anchors():
    with open(os.path.join(HERE, "RULES.md"), encoding="utf-8") as f:
        return {m.group(1).lower() for m in re.finditer(r"^#{2,3} (\S+)\s*$", f.read(), re.M)}


def _sarif(findings, changes=()):
    meta = dict(title="t", base="b", head="h", shortstat="", inv_section="")
    return build_sarif(build_review(list(changes), findings, meta, changed={}))


def _pr():
    head = analyze_repo(BLOG)
    return [e for e in head if "open-write" not in e.route], head      # open-write is added by "this PR"


def test_every_rule_links_to_a_real_section():
    base, head = _pr()
    rules = _sarif(enforce(CORPUS, base, head), diff(base, head))["runs"][0]["tool"]["driver"]["rules"]
    anchors = _anchors()
    assert rules
    for r in rules:
        uri, _, anchor = r["helpUri"].partition("#")
        assert uri == RULES_DOC and anchor in anchors, r["id"]
        assert r["helpUri"] in r["help"]["markdown"]
    for a in ("new-endpoint", "changed", "removed-endpoint", "refactor", "intent-contradiction",
              "dependency-capability", "auth-group", *STANDARDS):
        assert a in anchors, a                                          # even kinds this fixture lacks


def test_an_invariant_alert_keeps_its_identity_from_new_to_still():
    base, head = _pr()

    def keys(findings):
        res = _sarif(findings)["runs"][0]["results"]
        return {(r["ruleId"], r["partialFingerprints"]["lenscheck/v1"], r["properties"]["status"])
                for r in res if "open-write" in r["message"]["text"]}
    new = keys(enforce(CORPUS, base, head))                             # this PR adds the open write
    still = keys(enforce(CORPUS, head, head))                           # after the merge it's pre-existing
    assert {k[:2] for k in new} == {k[:2] for k in still} and new
    assert {k[0] for k in new} == {"lenscheck/invariant/auth-before-write"}
    assert {k[2] for k in new} == {"NEW VIOLATION"} and {k[2] for k in still} == {"STILL-VIOLATING"}


def test_security_invariants_carry_cwe_and_owasp():
    base, head = _pr()
    findings = enforce(CORPUS, base, head)
    assert findings and all(f["id"] == "auth-before-write" for f in findings)
    rule = next(r for r in _sarif(findings)["runs"][0]["tool"]["driver"]["rules"]
                if r["id"] == "lenscheck/invariant/auth-before-write")
    assert {"security", "external/cwe/cwe-306", "owasp-a07:2021"} <= set(rule["properties"]["tags"])
    md = render_section(findings)
    assert "CWE-306" in md and f"[why?]({RULES_DOC}#auth-before-write)" in md
