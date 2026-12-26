"""The short PR comment: a triage note, not the report. One item per root cause, at most five things to
check, only what this PR changed, no code formatting, and a link to the full report."""
import os
import re
import sys

from lenscheck.review.diff import endpoint_risk, CRIT, HIGH, MED, LOW
from lenscheck.review.report import render_comment, _md, _route_label
from lenscheck.engine.analyzer import Edge, Endpoint

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
META = dict(title="PR #7: touch campaigns", shortstat=" 3 files changed, 20 insertions(+)",
            findings=[], contradictions=[], guards=[])


def _changed(route, sub, loc, sev=MED, file="apps/shop/units/views.py"):
    ep = Endpoint(route=route, handler="View", file=file, line=10, methods=["POST"])
    return dict(sev=sev, kind="CHANGED", route=route, ep=ep, base_ep=ep, why="; ".join(sub), detail="",
                locs=[loc], sub=sub, entry="http", blast=200)


def _pr631_like():
    write = [_changed(f"<int:pk>/thing{i}/", ["new DB write: Campaign:write"],
                      "Campaign:write @ apps/shop/campaigns/helper.py:191") for i in range(18)]
    read = [_changed("<int:pk>/view/", ["new DB access: Overlay:read"],
                     "Overlay:read @ apps/shop/logs/helper.py:108")]
    return write + read


def test_one_cause_with_different_side_facts_is_still_one_item():
    # each endpoint also gained its own read (a form's queryset): the write is still one thing to check
    write = [dict(_changed(f"<int:pk>/thing{i}/", ["new DB write: Campaign:write", f"new DB access: Topic{i}:read"],
                           f"Topic{i}:read @ apps/shop/forms.py:{20 + i}"),
                  locs=[f"Topic{i}:read @ apps/shop/forms.py:{20 + i}", "Campaign:write @ apps/shop/campaigns/helper.py:191"])
             for i in range(6)]
    c = render_comment(write, META, report_url="https://x.test/run/1")
    assert c.startswith("### Lenscheck · 🟡 1 thing to check"), c[:120]
    assert "New DB write: Campaign on 6 endpoints" in c and "campaigns/helper.py:191" in c


def test_one_cause_on_many_endpoints_is_one_item():
    c = render_comment(_pr631_like(), META, report_url="https://x.test/run/1")
    assert c.startswith("### Lenscheck · 🟡 1 thing to check · no security findings"), c[:120]
    assert re.findall(r"^\d+\. ", c, re.M) == ["1. "], c
    assert "New DB write: Campaign on 18 endpoints" in c
    assert "+10 more" in c                                   # eight routes named, the rest counted
    assert "**Also changed**" in c and "New DB access: Overlay" in c
    assert "**Nothing new on:** login checks · personal data leaving the app · external calls" in c
    assert len(c.splitlines()) <= 40, len(c.splitlines())
    assert "`" not in c and "<int:pk>" not in c and "{pk}" in c
    assert "blast" not in c.lower() and "mermaid" not in c and "<details>" not in c


def test_locations_are_links_not_code():
    c = render_comment(_pr631_like(), META, blob="https://github.com/o/r/blob/abc123/", report_url="u")
    assert ("[shop/campaigns/helper.py:191](https://github.com/o/r/blob/abc123/"
            "apps/shop/campaigns/helper.py#L191)") in c
    plain = render_comment(_pr631_like(), META, report_url="u")
    assert "shop/campaigns/helper.py:191" in plain
    assert "](" not in plain.split("[Full report]")[0]       # no blob → plain text, no links


def test_at_most_ten_things_to_check():
    many = [_changed(f"r{i}/", [f"new DB write: T{i}:write"], f"T{i}:write @ apps/a/m{i}.py:{i + 1}")
            for i in range(14)]
    c = render_comment(many, META, report_url="u")
    assert len(re.findall(r"^\d+\. ", c, re.M)) == 10
    assert "+4 more to check in the full report" in c


def test_only_rules_this_pr_breaks_are_shown():
    meta = dict(META, findings=[
        {"kind": "STILL-VIOLATING", "sev": MED, "stmt": "Auth before write",
         "rows": [("a/", "x", "apps/a/v.py:3")]},
        {"kind": "HELD", "sev": LOW, "stmt": "r1"}, {"kind": "HELD", "sev": LOW, "stmt": "r2"}])
    c = render_comment([], meta, report_url="u")
    assert "pre-existing" not in c and "Auth before write" not in c
    assert "team rules (2 held)" in c

    meta["findings"].append({"kind": "NEW VIOLATION", "sev": CRIT, "stmt": "PII only from logged-in endpoints",
                             "rows": [("<int:pk>/export/", "why", "apps/a/v.py:9")]})
    c = render_comment([], meta, report_url="u")
    assert c.startswith("### Lenscheck · 🔴 Breaks 1 team rule"), c[:80]
    assert "PII only from logged-in endpoints" in c
    nothing = [ln for ln in c.splitlines() if ln.startswith("**Nothing new on:**")]
    assert not nothing or "team rules" not in nothing[0]


def test_a_broken_rule_says_what_it_asks_for_and_what_this_endpoint_does():
    # "PII read + egress only on authenticated endpoints" means nothing to most readers: say the rule plainly,
    # name the endpoint that breaks it and the data involved, and keep it above ordinary changes
    ep = Endpoint(route="public/<int:cid>/leads/", handler="PublicLeads", file="apps/a/views.py", line=5,
                  methods=["GET"])
    ep.e2_auth = Edge("✓", ["AllowAny"])
    ep.e6_pii = Edge("⚠", ["user_email → response @ apps/a/report.py:9"])
    new = dict(sev=CRIT, kind="NEW ENDPOINT", route=ep.route, ep=ep, why="new endpoint", detail="",
               locs=[], entry="http")
    meta = dict(META, findings=[{"kind": "NEW VIOLATION", "sev": CRIT, "id": "pii-egress-authed",
                                 "stmt": "PII read + egress only on authenticated endpoints",
                                 "rows": [(ep.route, "AllowAny", "apps/a/views.py:5")]}])
    c = render_comment(_pr631_like() + [new], meta, report_url="u")
    assert "Breaks 1 team rule: Personal data reachable without login" in c, c[:120]
    assert c.splitlines()[1].startswith("PR #7: touch campaigns"), c.splitlines()[1]   # the PR title stays
    assert re.findall(r"^\d+\. .*", c, re.M)[0] == "1. 🔴 **Personal data reachable without login**"
    assert "Team rule: an endpoint that reads personal data and sends it out" in c
    assert "GET /public/{cid}/leads/: open to anyone, no login; sends user\\_email to the response" in c, c


def test_every_new_fact_is_a_plain_line_and_the_egress_rule_names_destinations():
    sub = ["new external call: requests.post -> settings.ASSIGN_URL",
           "new async dispatch: celery.delay -> send_leads",
           "new PII signal: email, email → requests.post"]
    ch = _changed("<int:pk>/", sub, "requests.post -> settings.ASSIGN_URL @ apps/shop/mock.py:25", sev=HIGH)
    ch["ep"].e4_external = Edge("⚠", ["requests.post -> settings.ASSIGN_URL"])
    meta = dict(META, findings=[{"kind": "WEAKENING", "sev": CRIT, "dests": ["settings.ASSIGN_URL"],
                                 "stmt": "External/PII egress limited to known destinations", "locs": []}])
    c = render_comment([ch], meta, report_url="u")
    assert c.startswith("### Lenscheck · 🔴 Breaks 1 team rule: External/PII egress limited to known destinations")
    assert "+1 more" not in c and "more)" not in c                      # nothing hides behind a count
    assert "New external call: POST request to settings.ASSIGN\\_URL" in c
    assert "- New background task: send\\_leads" in c
    assert "- New personal data: email (can leave the app via requests.post)" in c
    assert "settings.ASSIGN\\_URL — called at apps/shop/mock.py:25" in c and "reached by POST /{pk}/" in c


def test_a_new_endpoint_says_who_can_call_it():
    def new(route, auth, **kw):
        ep = Endpoint(route=route, handler="V", file="apps/a/v.py", line=3, methods=["GET"], **kw)
        ep.e2_auth = auth
        return dict(sev=LOW, kind="NEW ENDPOINT", route=route, ep=ep, why="new read-only endpoint",
                    detail="", locs=[], entry="http")
    c = render_comment([new("open/", Edge("✓", ["AllowAny"])),
                        new("authed/", Edge("✓", ["IsAuthenticated"])),
                        new("unknown/", Edge("?", []))], META, report_url="u")
    assert "- 🔓 Open to the public: no login needed" in c
    assert "- 🔒 Login required (IsAuthenticated)" in c
    assert "- ⚠️ Could not tell whether login is required" in c


def test_a_new_read_only_endpoint_is_low_only_when_it_needs_a_login():
    def ep(auth):
        e = Endpoint(route="leads/", handler="V", file="apps/a/v.py", line=3, methods=["GET"])
        e.e1_route_handler, e.e3_db_tables = Edge("✓", []), Edge("✓", ["Lead:read"])
        e.e4_external, e.e6_pii, e.e2_auth = Edge("✓", []), Edge("✓", []), auth
        return e
    assert endpoint_risk(ep(Edge("✓", ["AllowAny"])))[0] == HIGH          # anyone can call it
    assert endpoint_risk(ep(Edge("✓", ["IsAuthenticated"])))[0] == LOW
    assert endpoint_risk(ep(Edge("?", [])))[0] == LOW                      # unresolved is not "public"


def test_a_guard_shows_only_when_its_line_changed():
    g = {"route": "<int:pk>/publish/", "kind": "removed", "op": "write campaigns", "sev": HIGH,
         "text": "the check before writing `campaigns` was removed — it now always runs (was `c.ok`)",
         "before": "c.ok", "after": None, "loc": "apps/a/status.py:215"}
    meta = dict(META, guards=[g])
    off = render_comment([], meta, changed_lines={"apps/a/status.py": [10]}, report_url="u")
    assert "check before writing" not in off.lower()
    on = render_comment([], meta, changed_lines={"apps/a/status.py": [215]}, report_url="u")
    assert "The check before writing campaigns was removed" in on and "`" not in on


def test_one_removed_guard_is_one_finding_even_with_several_old_conditions():
    # a guard like `if a and b` yields one finding per term; the comment shows it once, listing the old conditions
    def g(was):
        return {"route": "manage/activate/", "kind": "removed", "op": "write support", "sev": HIGH,
                "text": f"the check before writing `support` was removed — it now always runs (was `{was}`)",
                "before": was, "after": None, "loc": "apps/a/views.py:568"}
    meta = dict(META, guards=[g("unlink"), g("support.pk"), g("not support.pk")])
    c = render_comment([], meta, changed_lines={"apps/a/views.py": [568]}, report_url="u")
    assert c.count("The check before writing support was removed") == 1, c
    assert "was: unlink; support.pk; not support.pk" in c, c


def test_without_a_report_link_the_full_report_is_collapsed_below():
    c = render_comment(_pr631_like(), META, full_report="FULL REPORT BODY")
    assert "<details>" in c and "FULL REPORT BODY" in c and "[Full report]" not in c
    big = render_comment(_pr631_like(), META, full_report="x" * 200_000)
    assert len(big) <= 60_000 and big.rstrip().endswith("</details>")
    linked = render_comment(_pr631_like(), META, report_url="https://x.test/run/1", full_report="FULLBODY")
    assert "[Full report](https://x.test/run/1)" in linked and "FULLBODY" not in linked


def test_no_changes_says_so_briefly():
    c = render_comment([], META, report_url="u")
    assert c.startswith("### Lenscheck · 🟢 No behavior change") and len(c.splitlines()) <= 8


def test_md_drops_code_marks_and_escapes_markdown_and_html():
    assert _md("a_b*c|<x>`[y]") == "a\\_b\\*c\\|&lt;x&gt;\\[y\\]"


def test_route_label_is_plain_and_readable():
    assert _route_label("<int:pk>/publish/", ["POST"]) == "POST /{pk}/publish/"
    assert _route_label("api/<str:slug>/", []) == "/api/{slug}/"
    assert _route_label("task:process_upload", []) == "task:process\\_upload"


# ---- inline comments -------------------------------------------------------------------------

def test_inline_comments_merge_per_line_and_cap_at_ten():
    from lenscheck.review.post import build_inline_comments
    review = {"changed_lines": {"apps/a/helper.py": [191], **{f"apps/a/m{i}.py": [1] for i in range(12)}},
              "changes": [{"sev": MED, "kind": "CHANGED", "route": f"<int:pk>/t{i}/",
                           "why": "new DB write: Campaign:write",
                           "investigate": [{"where": "apps/a/views.py:5", "fact": "handler"},
                                           {"where": "apps/a/helper.py:191", "fact": "Campaign:write (via call)"}]}
                          for i in range(18)]}
    comments, _ = build_inline_comments(review)
    assert len(comments) == 1, comments
    assert "18 endpoints" in comments[0]["body"] and "`" not in comments[0]["body"]
    assert "<int:pk>" not in comments[0]["body"]

    review["changes"] += [{"sev": HIGH, "kind": "CHANGED", "route": f"r{i}/", "why": f"new external call: h{i}",
                           "investigate": [{"where": f"apps/a/m{i}.py:1", "fact": "x"}]} for i in range(12)]
    comments, unanchored = build_inline_comments(review)
    assert len(comments) == 10 and unanchored >= 3
    assert all("🟠" in c["body"] for c in comments)          # worst first: ten 🟠 lines beat the 🟡 one


# ---- wiring ----------------------------------------------------------------------------------

def test_run_review_returns_the_comment_and_the_cli_writes_it(tmp_path, monkeypatch):
    from test_guards import _shop, _git
    from lenscheck.review import diff as diff_pr
    r = tmp_path / "svc"
    _shop(r, "order.status == 'paid'")
    _git(r, "init", "-q"); _git(r, "add", "-A"); _git(r, "commit", "-qm", "base")
    base = _git(r, "rev-parse", "HEAD")
    _shop(r, None)
    _git(r, "add", "-A"); _git(r, "commit", "-qm", "head")
    head = _git(r, "rev-parse", "HEAD")
    monkeypatch.setenv("LENSCHECK_REPORT_URL", "https://x.test/run/1")
    res = diff_pr.run_review(str(r), base=base, head=head)
    assert res["comment"].startswith("### Lenscheck · ")
    assert "[Full report](https://x.test/run/1)" in res["comment"]
    assert "Lenscheck review" in res["report"]                # the full report itself is unchanged

    out = tmp_path / "comment.md"
    monkeypatch.setattr(sys, "argv", ["lenscheck", str(r), "--base", base, "--head", head,
                                      "--out", str(tmp_path / "report.md"), "--comment", str(out)])
    diff_pr.main()
    assert out.read_text(encoding="utf-8") == res["comment"]


def test_the_bot_posts_the_short_comment(monkeypatch):
    from lenscheck.server import dashboard
    seen = {}
    monkeypatch.setattr(dashboard.post_review, "post_sticky",
                        lambda slug, n, path, dry: seen.setdefault("body", open(path, encoding="utf-8").read()))
    monkeypatch.setattr(dashboard.post_review, "post_label", lambda *a: None)
    monkeypatch.setattr(dashboard, "_set_status", lambda *a: None)
    dashboard._post_github("o/r", 1, "sha", {"comment": "SHORT", "report": "LONG", "review": {}}, False, True)
    assert seen["body"] == "SHORT"


def test_the_action_posts_the_comment_and_publishes_the_full_report():
    a = open(os.path.join(ROOT, "action.yml"), encoding="utf-8").read()
    assert "--comment pr_comment.md" in a and "LENSCHECK_REPORT_URL" in a
    assert "actions/upload-artifact@" in a                # pinned to a SHA, so no version here
    assert "GITHUB_STEP_SUMMARY" in a.split("Run Lenscheck review", 1)[1]
    assert 'POST_ARGS="${{ github.event.pull_request.number }} pr_comment.md"' in a
