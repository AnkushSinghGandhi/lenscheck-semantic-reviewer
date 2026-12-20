"""The semantic diff: added/removed endpoints and severity. We build a 'base' by filtering the
analyzed 'head' endpoints — that exercises the real diff() code path without a second fixture."""
from types import SimpleNamespace

from conftest import BLOG
from lenscheck.engine import analyze_repo
from lenscheck.review.diff import (diff, parse_changed_lines, build_review, build_sarif, intent_summary,
                                   parse_intent, intent_contradictions, shared_external_destinations)
from lenscheck.review.report import mermaid_sequence, render_egress_section


def _ep(route, ext_items):
    E = lambda its: SimpleNamespace(items=its)
    return SimpleNamespace(route=route, e3_db_tables=E([]), e4_external=E(ext_items),
                           e5_async=E([]), e7_cache=E([]))


def test_new_unauth_write_endpoint_is_critical():
    head = analyze_repo(BLOG)
    base = [e for e in head if "open-write" not in e.route]   # pretend open-write is new
    changes = diff(base, head)
    new = [c for c in changes if "open-write" in c["route"]]
    assert new, "expected a NEW ENDPOINT for open-write"
    assert new[0]["kind"] == "NEW ENDPOINT"
    assert new[0]["sev"] == "🔴"     # unauthenticated + DB write → highest severity


def test_removed_endpoint_reported():
    base = analyze_repo(BLOG)
    head = [e for e in base if "open-write" not in e.route]   # removed in head
    changes = diff(base, head)
    assert any(c["kind"] == "REMOVED ENDPOINT" and "open-write" in c["route"] for c in changes)


def test_identical_snapshots_have_no_changes():
    eps = analyze_repo(BLOG)
    assert diff(eps, eps) == []      # no diff when nothing changed (refactor-stable baseline)


def test_changed_lines_maps_right_side_only():
    """The head-side line numbers a review comment can anchor to: added + context lines, in
    order; removed lines don't advance the counter."""
    diff_text = (
        "diff --git a/app/views.py b/app/views.py\n"
        "index 1111111..2222222 100644\n"
        "--- a/app/views.py\n"
        "+++ b/app/views.py\n"
        "@@ -10,3 +10,4 @@ def handler():\n"
        " ctx = {}\n"                       # context  -> right 10
        "-    old_call()\n"                 # removed  -> no right line
        "+    new_call()\n"                 # added    -> right 11
        "+    requests.post(url)\n"          # added    -> right 12
        " return ctx\n"                     # context  -> right 13
        "diff --git a/app/new.py b/app/new.py\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        "+++ b/app/new.py\n"
        "@@ -0,0 +1,2 @@\n"
        "+import os\n"                       # right 1
        "+x = 1\n"                           # right 2
    )
    cl = parse_changed_lines(diff_text)
    assert cl["app/views.py"] == [10, 11, 12, 13]
    assert cl["app/new.py"] == [1, 2]


def test_changed_lines_skips_deleted_files():
    diff_text = ("--- a/gone.py\n"
                 "+++ /dev/null\n"
                 "@@ -1,2 +0,0 @@\n"
                 "-a = 1\n"
                 "-b = 2\n")
    assert parse_changed_lines(diff_text) == {}   # a deleted file has no anchorable head lines


def _blog_review():
    head = analyze_repo(BLOG)
    base = [e for e in head if "open-write" not in e.route]      # open-write is "new"
    changes = diff(base, head)
    meta = dict(title="t", base="b", head="h", shortstat="", inv_section="")
    return build_review(changes, [], meta, changed={})


def test_intent_summary_counts_new_endpoint_and_write():
    head = analyze_repo(BLOG)
    base = [e for e in head if "open-write" not in e.route]      # open-write is "new"
    s = intent_summary(diff(base, head), [])
    assert s.startswith("This PR adds ") and "endpoint" in s
    assert "DB write" in s                                       # open-write writes a table


def test_intent_summary_no_change_is_honest():
    head = analyze_repo(BLOG)
    assert intent_summary(diff(head, head), []) == \
        "This PR makes no changes to routing, auth, data, or external calls (internal logic only)."


def test_intent_summary_reports_invariant_events():
    head = analyze_repo(BLOG)
    base = [e for e in head if "open-write" not in e.route]
    findings = [{"kind": "NEW VIOLATION", "sev": "🔴", "stmt": "x"},
                {"kind": "WEAKENING", "sev": "🔴", "stmt": "y"}]
    s = intent_summary(diff(base, head), findings)
    assert "introduces 1 invariant violation" in s and "weakens 1 invariant" in s


def test_parse_intent_reads_phrases_and_conventional_prefixes():
    assert "refactor" in parse_intent("Refactor payment handler")
    assert "refactor" in parse_intent("cleanup: no behavior change")
    assert "refactor" in parse_intent("style(api): reformat")           # conventional prefix
    assert "docs-only" in parse_intent("docs: update README")
    assert "docs-only" in parse_intent("Documentation only tweak")
    assert "bugfix" in parse_intent("fix(auth): off-by-one")
    assert parse_intent("Add Stripe checkout endpoint") == set()        # no claim → no contract


def test_intent_contradiction_refactor_but_new_endpoint():
    """A PR that says 'refactor' but adds a new (unauth write) endpoint is a 🔴 contradiction,
    derived from facts — pointing at the endpoint's file:line."""
    head = analyze_repo(BLOG)
    base = [e for e in head if "open-write" not in e.route]      # open-write is "new"
    changes = diff(base, head)
    cons = intent_contradictions("refactor: tidy up the blog views", changes, [])
    assert cons and all(c["claim"] == "refactor / no behavior change" for c in cons)
    assert any("open-write" in c["route"] and c["sev"] == "🔴" for c in cons)
    assert all(":" in c["loc"] for c in cons if c["route"])      # each points at a file:line


def test_intent_contradiction_docs_only_flags_any_change():
    head = analyze_repo(BLOG)
    base = [e for e in head if "open-write" not in e.route]
    cons = intent_contradictions("docs only: fix typos", diff(base, head), [])
    assert cons and cons[0]["claim"] == "docs-only" and cons[0]["sev"] == "🔴"


def test_intent_contradiction_refactor_is_clean_when_behavior_unchanged():
    """No declared-vs-observed conflict when a 'refactor' PR really changed nothing behavioral."""
    head = analyze_repo(BLOG)
    assert intent_contradictions("refactor: rename things", diff(head, head), []) == []


def test_intent_contradiction_absent_without_a_claim():
    head = analyze_repo(BLOG)
    base = [e for e in head if "open-write" not in e.route]
    assert intent_contradictions("Add open-write endpoint", diff(base, head), []) == []


def test_intent_contradiction_flows_into_review_and_sarif():
    head = analyze_repo(BLOG)
    base = [e for e in head if "open-write" not in e.route]
    changes = diff(base, head)
    cons = intent_contradictions("refactor: no behavior change", changes, [])
    meta = dict(title="refactor: no behavior change", base="b", head="h", shortstat="",
                inv_section="", contradictions=cons)
    review = build_review(changes, [], meta, changed={})
    assert review["contradictions"] == cons
    ids = {r["ruleId"] for r in build_sarif(review)["runs"][0]["results"]}
    assert "lenscheck/intent-contradiction" in ids


def test_mermaid_sequence_renders_changed_endpoints():
    head = analyze_repo(BLOG)
    base = [e for e in head if "open-write" not in e.route]      # open-write is "new"
    changes = diff(base, head)
    mer = mermaid_sequence(changes)
    assert mer.startswith("```mermaid\nsequenceDiagram") and mer.rstrip().endswith("```")
    assert "participant Client" in mer
    assert "Client->>" in mer and "open-write" in mer            # the new endpoint is drawn
    assert ";" not in mer                                        # sanitized — no stray separators


def test_mermaid_empty_when_no_changes():
    eps = analyze_repo(BLOG)
    assert mermaid_sequence(diff(eps, eps)) == ""


def test_sarif_is_valid_2_1_0_and_maps_severity():
    review = _blog_review()
    s = build_sarif(review)
    assert s["version"] == "2.1.0" and s["runs"][0]["tool"]["driver"]["name"] == "Lenscheck"
    results = s["runs"][0]["results"]
    assert results, "every semantic change should produce a SARIF result"
    # each result carries a valid code-scanning level and a location
    assert all(r["level"] in ("error", "warning", "note") for r in results)
    assert all(r["locations"] and "artifactLocation" in r["locations"][0]["physicalLocation"]
               for r in results)
    # the new unauthenticated write (🔴) maps to error
    crit = [r for r in results if "open-write" in r["message"]["text"]]
    assert crit and crit[0]["level"] == "error"


def test_sarif_in_diff_flag_tracks_changed_lines():
    """A finding whose line the PR changed is marked in-diff (annotates the Files-changed view);
    one outside the diff is not (Security-tab only) — the honest guard, computed, not guessed."""
    head = analyze_repo(BLOG)
    base = [e for e in head if "open-write" not in e.route]
    changes = diff(base, head)
    meta = dict(title="t", base="b", head="h", shortstat="", inv_section="")

    # with an empty diff, nothing anchors inline (all Security-tab only)
    off = build_sarif(build_review(changes, [], meta, changed={}))
    assert all(r["properties"]["in-diff"] is False for r in off["runs"][0]["results"])

    # mark every investigate line of the top change as changed → its result becomes in-diff
    top = build_review(changes, [], meta, changed={})["changes"][0]
    changed = {}
    for it in top["investigate"]:
        path, _, line = it["where"].rpartition(":")
        if line.isdigit():
            changed.setdefault(path, []).append(int(line))
    on = build_sarif(build_review(changes, [], meta, changed=changed))
    assert any(r["properties"]["in-diff"] for r in on["runs"][0]["results"])


def test_ops_of_flags_read_write_external_async():
    from lenscheck.review.diff import ops_of
    by = {e.route: ops_of(e) for e in analyze_repo(BLOG)}
    orders = next(v for k, v in by.items() if "api/orders" in k)
    assert orders["read"] and orders["write"] and orders["external"] and orders["async"]
    stats = next(v for k, v in by.items() if "api/stats" in k)
    assert stats["read"] and not stats["write"] and not stats["external"]
    ow = next(v for k, v in by.items() if "open-write" in k)
    assert ow["write"] and not ow["read"]


def test_review_payload_carries_ops():
    head = analyze_repo(BLOG)
    base = [e for e in head if "open-write" not in e.route]
    meta = dict(title="t", base="b", head="h", shortstat="")
    rv = build_review(diff(base, head), [], meta, changed={})
    assert all("ops" in c and set(c["ops"]) == {"read", "write", "external", "async", "cache"}
               for c in rv["changes"])


def test_shared_external_destinations_groups_by_dest():
    # two endpoints hit the same destination from different call sites → one group; a unique one drops
    eps = [
        _ep("a", ["requests.post -> mailer{X}/send @ f.py:1"]),
        _ep("b", ["requests.post -> mailer{X}/send @ g.py:9"]),
        _ep("c", ["requests.post -> https://only.me @ h.py:2"]),
    ]
    assert shared_external_destinations(eps) == [("mailer{X}/send", ["a", "b"])]


def test_render_egress_flags_partial_and_filters_routes():
    eps = [_ep("a", ["requests.post -> mailer{X}/send @ f.py:1"]),
           _ep("b", ["requests.post -> mailer{X}/send @ g.py:9"])]
    groups = shared_external_destinations(eps)
    out = render_egress_section(groups, only_routes={"a"})
    assert "2 endpoints" in out and "⚠ partial" in out
    assert render_egress_section(groups, only_routes={"zzz"}) == ""   # touches no changed route → hidden


def _view(**edges):
    from lenscheck.engine.analyzer import Edge, Endpoint
    ep = Endpoint(route="reports/", handler="V", file="apps/a/v.py", line=3, methods=["GET"])
    ep.e1_route_handler, ep.e2_auth = Edge("✓", []), Edge("✓", ["IsAuthenticated"])
    for e in ("e3_db_tables", "e4_external", "e5_async", "e6_pii", "e7_cache"):
        setattr(ep, e, Edge("✓", []))
    for name, edge in edges.items():
        setattr(ep, name, edge)
    return ep


def test_new_reads_are_not_listed_as_writes():
    from lenscheck.engine.analyzer import Edge
    head = _view(e3_db_tables=Edge("✓", ["ReportLog:write", "Campaign:read", "Group:read"]))
    sub = diff([_view()], [head])[0]["sub"]
    assert "new DB write: ReportLog:write" in sub, sub
    assert "new DB access: Campaign:read, Group:read" in sub, sub


def test_blast_graph_order_is_the_same_every_run():
    # the facts are sets, whose order changes from one process to the next: the graph must not follow it
    import os
    import subprocess
    import sys
    code = ("import json, sys; sys.path.insert(0, sys.argv[1])\n"
            "from lenscheck.engine.analyzer import Edge, Endpoint\n"
            "from lenscheck.review.diff import build_blast_graph, diff\n"
            "def view(**edges):\n"
            "    ep = Endpoint(route='reports/', handler='V', file='a/v.py', line=3, methods=['GET'])\n"
            "    ep.e1_route_handler, ep.e2_auth = Edge('✓', []), Edge('✓', ['IsAuthenticated'])\n"
            "    for e in ('e3_db_tables', 'e4_external', 'e5_async', 'e6_pii', 'e7_cache'):\n"
            "        setattr(ep, e, edges.get(e, Edge('✓', [])))\n"
            "    return ep\n"
            "head = view(e3_db_tables=Edge('✓', [f'T{i}:read' for i in range(12)]),\n"
            "            e4_external=Edge('✓', [f'requests.get -> h{i}' for i in range(6)]))\n"
            "print(json.dumps(build_blast_graph(diff([view()], [head]))))")
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    runs = {subprocess.run([sys.executable, "-c", code, root], env=dict(os.environ, PYTHONHASHSEED=str(seed)),
                           capture_output=True, text=True, check=True).stdout for seed in (1, 2, 3)}
    assert len(runs) == 1


def test_what_a_pr_removes_is_shown_low_and_in_the_summary():
    # before, a PR that only removed a write or an outside call read as "no changes"
    from lenscheck.engine.analyzer import Edge
    from lenscheck.review.diff import LOW
    base = _view(e3_db_tables=Edge("✓", ["ReportLog:write", "Campaign:read"]),
                 e4_external=Edge("✓", ["requests.post -> hooks.example"]))
    ch = diff([base], [_view(e3_db_tables=Edge("✓", ["Campaign:read"]))])
    assert [c["sev"] for c in ch] == [LOW] and ch[0]["sub"] == [
        "no longer seen writing: ReportLog:write", "no longer seen calling: requests.post -> hooks.example"], ch[0]["sub"]
    assert intent_summary(ch, []) == (
        "This PR adds no routing, auth, data or external-call change that lenscheck can see. No longer seen: 1 DB "
        "write to `ReportLog` and 1 external call to `requests.post -> hooks.example` (removed, or moved where "
        "lenscheck can't follow).")


def test_a_new_write_is_red_only_where_the_endpoint_is_confirmed_open():
    # unknown auth → 🟠 verify, never red: the login default could not be read (weblate's `if REQUIRE_LOGIN:`), or no
    # login was found but may sit in a URL wrapper, middleware or custom decorator (half such 🔴 were wrong, 12-20)
    from lenscheck.engine.analyzer import Edge
    from lenscheck.review.diff import CRIT, HIGH, MED, endpoint_risk
    unread = Edge("?", [], note="login only if REQUIRE_LOGIN: settings add LoginRequiredMiddleware under that condition")
    unmarked = Edge("?", [], note="no permission_classes and no DRF default resolvable")
    write = dict(e3_db_tables=Edge("✓", ["Order:write"]))
    sev = lambda auth: diff([_view(e2_auth=auth)], [_view(e2_auth=auth, **write)])[0]["sev"]   # noqa: E731
    assert (sev(unread), sev(unmarked), sev(Edge("✓", ["AllowAny"])), sev(Edge("✓", ["IsAuthenticated"]))) == \
        (HIGH, HIGH, CRIT, MED)
    assert endpoint_risk(_view(e2_auth=unread, **write))[0] == HIGH
    assert endpoint_risk(_view(e2_auth=unmarked, **write)) == (
        HIGH, "new endpoint performs DB writes and no login check was found, but one may sit in a URL wrapper, "
              "middleware or custom decorator: verify it needs a login")
    assert endpoint_risk(_view(e2_auth=Edge("✓", ["AllowAny"]), **write))[0] == CRIT
    leak = dict(e6_pii=Edge("✓", ["email → requests.post"]))     # PII leaving the app is red whatever the auth
    assert endpoint_risk(_view(e2_auth=unread, **leak))[0] == CRIT


def test_intent_summary_names_every_kind_of_change_the_review_lists():
    # it must never say "no changes" next to listed changes: auth, new reads, tasks and cache count too
    from lenscheck.engine.analyzer import Edge
    head = _view(e2_auth=Edge("✓", ["@login_required"]), e3_db_tables=Edge("✓", ["UserGroups:read"]),
                 e5_async=Edge("✓", ["threading.Thread -> _safe_send"]), e7_cache=Edge("✓", ["read report"]))
    s = intent_summary(diff([_view()], [head]), [])
    assert s == ("This PR adds 1 new DB read from `UserGroups`, 1 new background task (`_safe_send`) and "
                 "1 new cache operation and changes auth on 1 endpoint."), s


def test_intent_summary_says_when_auth_is_weakened_and_lists_a_written_table_once():
    from lenscheck.engine.analyzer import Edge
    assert intent_summary(diff([_view()], [_view(e2_auth=Edge("✓", ["AllowAny"]))]), []) == \
        "This PR weakens auth on 1 endpoint."
    head = _view(e3_db_tables=Edge("✓", ["Order:read", "Order:write"]))
    assert intent_summary(diff([_view()], [head]), []) == "This PR adds 1 new DB write to `Order`."


def test_pii_is_red_only_when_it_flows_out():
    from lenscheck.engine.analyzer import Edge
    from lenscheck.review.diff import endpoint_risk, CRIT, MED
    near = dict(e6_pii=Edge("⚠", ["reads User"]), e4_external=Edge("✓", ["requests.post -> X"]))
    assert endpoint_risk(_view(**near))[0] == MED                       # PII + outside call, no flow between
    out = dict(near, e6_pii=Edge("✓", ["email → requests.post", "reads User"]))
    assert endpoint_risk(_view(**out))[0] == CRIT
    # same rule on a changed endpoint's new PII facts
    assert diff([_view()], [_view(e6_pii=Edge("⚠", ["email → response"]))])[0]["sev"] == MED
    assert diff([_view()], [_view(e6_pii=Edge("✓", ["email → logger.info"]))])[0]["sev"] == CRIT
