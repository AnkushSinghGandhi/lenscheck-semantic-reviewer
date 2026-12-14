"""The 30-second PR comment: a verdict + the top findings to look at first, with the full report collapsed
underneath. Reshaping only — the same deterministic facts, made glanceable."""
import re

from conftest import BLOG
from lenscheck.review.diff import diff, intent_contradictions
from lenscheck.review.report import render
from lenscheck.rules.enforce import enforce, render_section
from lenscheck.engine import analyze_repo
from test_enforce import CORPUS


def _report(title="refactor: no behaviour change"):
    head = analyze_repo(BLOG)
    base = [e for e in head if "open-write" not in e.route]        # open-write is this PR's new endpoint
    changes = diff(base, head)
    findings = enforce(CORPUS, base, head)                         # a NEW VIOLATION (unauth write)
    contras = intent_contradictions(title, changes, findings)
    meta = dict(title=title, base="main", head="pr", shortstat="1 file changed",
                inv_section=render_section(findings), intent_section="", contradictions=contras,
                findings=findings)
    return render(changes, meta), (render(changes, meta).split("<details>", 1)[0])


def test_the_verdict_and_top_findings_lead_the_comment():
    full, head = _report()
    assert head.index("###") < head.index("Review these first")    # verdict first, then what to look at
    assert "### 🔴" in head and ("needs review" in head or "Behavior change" in head)
    assert "api/open-write" in head                                # the risky change is surfaced, not buried
    assert re.search(r"views\.py:\d+", head)                       # with a verify location
    assert "invariant alert" in head                               # the reason line counts what matters


def test_the_intent_mismatch_ranks_first():
    _, head = _report("refactor: no behavior change")
    top = head.split("Review these first", 1)[1]
    assert top.index("intent") < (top.index("NEW ENDPOINT") if "NEW ENDPOINT" in top else len(top))


def test_the_full_report_is_preserved_but_collapsed():
    full, head = _report()
    assert "<details>" in full and "</details>" in full
    body = full.split("<details>", 1)[1]
    for s in ("| | What | Endpoint |", "**What's new**", "**Who can call it:**", "What lenscheck can't see",
              "Lenscheck rules"):
        assert s in body, s                                        # nothing lost, just folded away
    assert "Review these first" not in body                        # the top-3 isn't duplicated inside


def test_a_safe_pr_gets_a_green_verdict():
    head = analyze_repo(BLOG)
    changes = diff(head, head)                                     # identical trees → no behavior change
    report = render(changes, dict(title="noop", base="a", head="b", shortstat="0 files",
                                  inv_section="", contradictions=[], findings=[]))
    assert "### 🟢" in report and "safe" in report.lower()
    assert "Review these first" not in report and "<details>" not in report


def test_only_a_refactor_is_not_flagged_for_review():
    head = analyze_repo(BLOG)
    base = [e for e in head if "open-write" not in e.route]
    changes = diff(base, head)
    low = [c for c in changes if c["sev"] == "🟢"] or [dict(changes[0], sev="🟢", kind="REFACTOR",
                                                            why="handler renamed", blast=0, locs=[])]
    report = render(low, dict(title="rename", base="a", head="b", shortstat="1 file",
                              inv_section="", contradictions=[], findings=[]))
    assert "### 🟢" in report or "### 🟡" in report                 # a rename isn't a red verdict
    assert "### 🔴" not in report.split("<details>")[0]
