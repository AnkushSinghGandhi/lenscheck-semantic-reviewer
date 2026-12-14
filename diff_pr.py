#!/usr/bin/env python3
"""
Milestone 2 — semantic diff of a PR.

    python diff_pr.py <repo> --merge <mergecommit>       # base=^1 head=the merge itself
    python diff_pr.py <repo> --base <ref> --head <ref>

Snapshots both refs with `git archive` (working tree untouched), runs the Milestone 1
extractor on each, and diffs the *facts* — keyed on the route (a name the code doesn't own),
so a handler rename with unchanged behaviour produces no noise. Emits a ranked semantic
review: what changed, how it flows, where to look, and what stayed unknown.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import shutil
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from extractor import analyze_repo, to_dict    # noqa: E402
from extractor.analyzer import RepoIndex        # noqa: E402
from gitutil import (sh, export, ensure_local, git_toplevel,   # noqa: E402
                     current_branch, default_branch, is_url)
import enforce as enforce_mod                  # noqa: E402
from invariants import ext_dests               # noqa: E402
import deps as deps_mod                        # noqa: E402
import xrepo_graph                             # noqa: E402
import runtime_merge                           # noqa: E402

CRIT, HIGH, MED, LOW = "🔴", "🟠", "🟡", "🟢"
EDGES = [("e3_db_tables", "db"), ("e4_external", "external"),
         ("e5_async", "async"), ("e6_pii", "pii"), ("e7_cache", "cache")]

INFO_URI = "https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer"
# GitHub code-scanning alert level per Lenscheck severity tier.
SARIF_LEVEL = {CRIT: "error", HIGH: "error", MED: "warning", LOW: "note"}
# Optional numeric on each result for the Security-tab Critical/High/Medium/Low sort.
SARIF_SECURITY = {CRIT: "9.0", HIGH: "7.0", MED: "4.0", LOW: "2.0"}


def _lenscheck_version():
    try:
        from importlib.metadata import version, PackageNotFoundError
        try:
            return version("lenscheck-semantic-reviewer")
        except PackageNotFoundError:
            pass
    except Exception:
        pass
    return "0"


def norm(s):
    """Fact identity: strip inter-procedural marker and source location."""
    return s.split(" @ ")[0].replace(" (via call)", "").strip()


def items(ep, edge):
    e = getattr(ep, edge)
    return {norm(x) for x in (e.items or [])}


def locs_for(ep, edge, fact_norms):
    """Full item strings (with `@ file:line`) whose fact identity is in fact_norms."""
    e = getattr(ep, edge)
    return [x for x in (e.items or []) if norm(x) in fact_norms]


def _dedupe(seq):
    seen, out = set(), []
    for x in seq:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out


# ---- blast radius (hotspot tie-breaker) ------------------------------------------------------
# The shared state an endpoint touches — table names, external destinations, async targets. Two
# endpoints touching the same resource are in each other's blast radius. Used only to break ties
# *within* a severity tier, so the change more code depends on is read first — no new colors.

def _resources(ep):
    res = set()
    for t in items(ep, "e3_db_tables"):
        res.add("table:" + t.split(":")[0])
    for x in items(ep, "e4_external"):
        res.add("ext:" + x.split(" -> ", 1)[-1])
    for a in items(ep, "e5_async"):
        res.add("async:" + a)
    for c in items(ep, "e7_cache"):
        res.add("cache:" + c.split(" ", 2)[-1])   # shared cache key → related endpoints
    return res


def fanin_index(eps):
    """resource -> set of routes that touch it, across one snapshot."""
    idx = {}
    for ep in eps:
        for r in _resources(ep):
            idx.setdefault(r, set()).add(ep.route)
    return idx


def blast_radius(ep, idx):
    """How many *other* routes share a resource with `ep` — its fan-in / blast radius."""
    reached = set()
    for r in _resources(ep):
        reached |= idx.get(r, set())
    reached.discard(ep.route)
    return len(reached)


def shared_external_destinations(eps, min_routes=2):
    """External destinations reached by several endpoints — the egress fan-in, most-shared first.
    Collapses the 'N endpoints funnel through the same destination' case (usually one shared helper)
    into a single group, so a reviewer verifies a destination once instead of once per route. Each
    group is `(dest, [routes])`."""
    idx = fanin_index(eps)
    groups = [(res[len("ext:"):], sorted(routes))
              for res, routes in idx.items()
              if res.startswith("ext:") and len(routes) >= min_routes]
    groups.sort(key=lambda g: (-len(g[1]), g[0]))
    return groups


def _egress_status(dest):
    """How pinned-down a shared destination is: a {placeholder} host is 'partial', a bare '?' is
    'unresolved', anything else is 'ok' (a full literal). Same honesty as the E4 edge status."""
    if "{" in dest:
        return "partial"
    if dest.strip() == "?":
        return "unresolved"
    return "ok"


def egress_payload(groups, only_routes=None):
    """Structured shared-egress groups for the JSON/web outputs: one entry per destination reached
    by ≥2 endpoints, `{dest, routes, count, status}`. `only_routes` keeps just the groups the change
    participates in (PR view); None keeps all (full-repo view)."""
    return [{"dest": dest, "routes": routes, "count": len(routes), "status": _egress_status(dest)}
            for dest, routes in groups
            if only_routes is None or (set(routes) & only_routes)]


def render_egress_section(groups, only_routes=None, cap=8):
    """Markdown for the shared-egress groups. `only_routes` keeps just groups touching those routes
    (so a PR report shows only egress the change participates in); None shows all (full-repo view)."""
    rows = [g for g in egress_payload(groups, only_routes) if g["dest"] != "?"]   # unknown addresses aren't one place
    if not rows:
        return ""
    flag = {"partial": " (⚠ partial: part of the address is built at runtime)",
            "unresolved": " (address not worked out)", "ok": ""}
    L = ["### 🌐 Outside services these changes call\n",
         "_Each address below is called by several endpoints. Check the address once and it covers all of "
         "them." + (" **Bold** routes are part of this change._\n" if only_routes else "_\n")]
    for g in rows[:cap]:
        routes = g["routes"]
        shown = ", ".join(f"**{_route_label(r)}**" if only_routes and r in only_routes else _route_label(r)
                          for r in routes[:12])
        L.append(f"- `{g['dest']}`{flag[g['status']]}: {g['count']} endpoints")
        L.append("    " + shown + (f" +{len(routes) - 12} more" if len(routes) > 12 else ""))
    return "\n".join(L)


def parse_changed_lines(diff_text):
    """Right-side (head) line numbers present in a unified diff, keyed by file path.

    These are the *only* lines a GitHub review comment can anchor to — a finding whose location
    isn't in this set can't be pinned (GitHub 422s), so the caller rolls it into the summary
    instead. Pure string parsing (unit-tested); removed ('-') and no-newline ('\\') lines don't
    advance the right-side counter, and a deleted file (`+++ /dev/null`) contributes nothing."""
    out, path, right = {}, None, 0
    for line in diff_text.splitlines():
        if line.startswith("+++ "):
            p = line[4:].strip()
            if p.startswith("b/"):
                p = p[2:]
            path = None if p == "/dev/null" else p
        elif line.startswith("@@"):
            try:                                         # @@ -a,b +c,d @@
                seg = line.split("+", 1)[1].split(" ", 1)[0]
                right = int(seg.split(",", 1)[0])
            except (IndexError, ValueError):
                right = 0
        elif path is None:
            continue
        elif line.startswith("+") and not line.startswith("+++"):
            out.setdefault(path, set()).add(right); right += 1
        elif line.startswith(" "):
            out.setdefault(path, set()).add(right); right += 1
    return {p: sorted(v) for p, v in out.items()}


def changed_lines(repo, base, head):
    """{file: [head-side line numbers touched]} for `base..head` (see parse_changed_lines)."""
    return parse_changed_lines(sh("git", "-C", repo, "diff", "--no-color", base, head))


def dependency_findings(repo, base, head):
    """Capability-delta findings for any dependency manifest changed in `base..head` (feature #5).

    Manifest bump detection is always on (cheap, offline); the capability scan fetches each version
    from PyPI unless `LENSCHECK_SCAN_DEPS=0`, degrading to ⚠ unresolved when offline — never assuming
    safe. Returns [] when no manifest changed."""
    names = [p for p in sh("git", "-C", repo, "diff", "--name-only", base, head).splitlines()
             if deps_mod.is_manifest(p)]
    if not names:
        return []
    provider = None if os.environ.get("LENSCHECK_SCAN_DEPS") == "0" else deps_mod.pypi_source_provider
    findings = []
    for path in names:
        old_map = deps_mod.parse_manifest(path, sh("git", "-C", repo, "show", f"{base}:{path}"))
        new_map = deps_mod.parse_manifest(path, sh("git", "-C", repo, "show", f"{head}:{path}"))
        for f in deps_mod.analyze_dependency_changes(old_map, new_map, source_provider=provider):
            findings.append(dict(f, manifest=path))
    return findings


def _open_item(x):
    return "AllowAny" in x or x.startswith("permission_classes=[]")   # AllowAny or no permission classes


_NOUN = {"task": "celery task", "command": "management command", "signal": "signal receiver"}


def _kind(ep):
    return getattr(ep, "kind", "http") or "http"


def auth_str(ep):
    if _kind(ep) != "http":
        return f"n/a — {_NOUN.get(_kind(ep), _kind(ep))}, not reachable over HTTP"
    e = ep.e2_auth
    if e.status == "?":
        return "unspecified"
    if any("AllowAny" in x for x in e.items):
        return "open (AllowAny)"
    if any(x.startswith("permission_classes=[]") for x in e.items):
        return "open (no permission classes)"
    return " ".join(e.items) or "unspecified"


def is_open(ep):
    if _kind(ep) != "http":
        return False                    # a worker / CLI / signal entrypoint isn't reachable over HTTP at all
    return ep.e2_auth.status == "?" or any(_open_item(x) for x in ep.e2_auth.items)


def pair_endpoints(base_eps, head_eps):
    """Match each base endpoint to its head version → (pairs, added, removed).

    A route alone isn't an identity: two apps can both route `<int:pk>/publish/`. Match on
    route+file+handler first, then route+handler (file moved), then route alone when it's 1:1
    (handler renamed)."""
    pairs, left_b, left_h = [], list(base_eps), list(head_eps)
    keys = (lambda e: (e.route, e.file, e.handler), lambda e: (e.route, e.handler), lambda e: e.route)
    for i, key in enumerate(keys):
        bk, hk = {}, {}
        for e in left_b:
            bk.setdefault(key(e), []).append(e)
        for e in left_h:
            hk.setdefault(key(e), []).append(e)
        for k, bs in bk.items():
            hs = hk.get(k, [])
            if i == 0:
                pairs += list(zip(bs, hs))           # the same view registered twice is still itself
            elif len(bs) == 1 and len(hs) == 1:      # looser keys pair only when it's unambiguous
                pairs.append((bs[0], hs[0]))
        done_b, done_h = {id(b) for b, _ in pairs}, {id(h) for _, h in pairs}
        left_b = [e for e in left_b if id(e) not in done_b]
        left_h = [e for e in left_h if id(e) not in done_h]
    return pairs, left_h, left_b


def flow(ep):
    parts = [ep.route, ep.handler]
    tabs = sorted(items(ep, "e3_db_tables"))
    if tabs:
        parts.append("{" + ", ".join(tabs) + "}")
    ext = sorted(items(ep, "e4_external"))
    if ext:
        parts.append("ext: " + ", ".join(ext))
    ca = sorted(items(ep, "e7_cache"))
    if ca:
        parts.append("cache: " + ", ".join(ca))
    return " → ".join(parts)


def unknowns(ep):
    out = []
    for edge, label in EDGES + [("e2_auth", "auth")]:
        e = getattr(ep, edge)
        if e.status in {"⚠", "?"} and e.items:
            vals = ", ".join(sorted({norm(x) for x in e.items}))   # identities; locs are in investigate
            out.append(f"{label} {e.status}: {vals}" + (f" — {e.note}" if e.note else ""))
    # publish the blindspot: the adaptive follow stops when a branch stops learning ('dried_out' =
    # complete). If instead it hit the depth/budget cap while still finding facts, the facts below are
    # possibly-incomplete — say so, don't imply we saw everything.
    if getattr(ep, "follow_stop", "") in ("ceiling", "budget"):
        out.append(f"depth ⚠: call graph exceeded the {ep.follow_stop} cap "
                   f"(reached depth {ep.follow_depth}) — DB/external facts may be incomplete below it")
    return out


def ops_of(ep):
    """What an endpoint touches — booleans over the lens facts, for the web list filters."""
    kinds = {x.split(":", 1)[1] for x in items(ep, "e3_db_tables") if ":" in x}   # {"read","write"}
    return {"read": any(k.startswith("read") for k in kinds),
            "write": any(k.startswith("write") for k in kinds),
            "external": bool(items(ep, "e4_external")),
            "async": bool(items(ep, "e5_async")),
            "cache": bool(items(ep, "e7_cache"))}


def endpoint_risk(ep):
    """Inherent risk of one endpoint, from its facts — the single source of truth shared by the PR
    diff (rating a *new* endpoint) and the whole-repo map (rating *every* endpoint). Returns
    (severity, why), worst case first."""
    if _kind(ep) != "http":
        return _job_risk(ep)
    route = ep.route
    resolved = ep.e1_route_handler.status == "✓"
    pii = bool(ep.e6_pii.items) and ep.e6_pii.status in {"✓", "⚠", "?"}
    writes = any(":write" in t for t in items(ep, "e3_db_tables"))
    ext = bool(items(ep, "e4_external"))
    money = any(k in route for k in ("payment", "order", "recharge", "invoice", "coupon"))
    if not resolved:
        return MED, "new endpoint — handler not resolved in repo (library/external view)"
    if pii and is_open(ep):
        return CRIT, "new endpoint exposes a PII path with open/unspecified auth"
    if is_open(ep) and writes:
        return CRIT, "new *unauthenticated* endpoint performs DB writes"
    if pii:
        return CRIT, "new endpoint reads PII and has an egress path"
    if money:
        return HIGH, "new endpoint on a money/payment path"
    if is_open(ep) and ep.e2_auth.status != "?":     # confirmed open; "?" (unresolved) is not a claim it is public
        return HIGH, "new endpoint is open to the public: no login needed"
    if ext or writes:
        return MED, "new endpoint with a DB write / external call"
    return LOW, "new read-only endpoint"


def _job_risk(ep):
    """Risk of a celery task / management command / signal receiver. Nothing outside can call it, so
    auth never escalates it (no CRIT): what counts is what it writes and where its data goes."""
    noun = _NOUN.get(_kind(ep), _kind(ep))
    pii = bool(ep.e6_pii.items) and ep.e6_pii.status in {"✓", "⚠", "?"}
    writes = any(":write" in t for t in items(ep, "e3_db_tables"))
    ext = bool(items(ep, "e4_external"))
    money = any(k in (ep.route + ep.handler).lower() for k in ("payment", "order", "recharge", "invoice", "coupon"))
    if pii and ext:
        return HIGH, f"{noun} sends PII off-platform"
    if money and writes:
        return HIGH, f"{noun} writes on a money/payment path"
    if pii or writes or ext:
        return MED, f"{noun} with a DB write / external call / PII read"
    return LOW, f"read-only {noun}"


def task_triggers(eps):
    """celery task name -> routes that enqueue it (`task.delay()` / `.apply_async()` /
    `send_task('app.tasks.x')`), read off the async edge — so a change to a task reaches the
    endpoints that kick it off."""
    out = {}
    for ep in eps:
        for it in (ep.e5_async.items or []) if ep.e5_async else []:
            if not it.startswith("celery.") or " -> " not in it:
                continue
            t = it.split(" -> ", 1)[1].rsplit(" @ ", 1)[0].replace(" (via call)", "").strip().strip("'\"")
            routes = out.setdefault(t.split(".")[-1], [])
            if ep.route not in routes:
                routes.append(ep.route)
    return out


def task_enqueues(eps):
    """route -> [{"task": "task:x", "writes": [models]}]: the celery tasks each entrypoint enqueues and
    what they write — so a view's map row shows the writes it causes through a worker too."""
    tasks = {ep.handler: ep for ep in eps if _kind(ep) == "task"}
    out = {}
    for name, routes in task_triggers(eps).items():
        if name in tasks:
            w = sorted({t.split(":")[0] for t in items(tasks[name], "e3_db_tables") if ":write" in t})
            for r in routes:
                out.setdefault(r, []).append({"task": tasks[name].route, "writes": w})
    return out


def diff(base_eps, head_eps):
    pairs, added, removed = pair_endpoints(base_eps, head_eps)
    changes = []

    # added / removed endpoints
    for ep in added:
        sev, why = endpoint_risk(ep)
        risky = (locs_for(ep, "e4_external", items(ep, "e4_external"))
                 + locs_for(ep, "e6_pii", items(ep, "e6_pii"))
                 + [x for x in (ep.e3_db_tables.items or []) if ":write" in norm(x)])
        changes.append(dict(sev=sev, kind="NEW ENDPOINT", route=ep.route, ep=ep, why=why,
                            detail=f"auth: {auth_str(ep)}", locs=risky, entry=_kind(ep)))
    for ep in removed:
        gone = ("endpoint no longer routed" if _kind(ep) == "http"
                else f"{_NOUN.get(_kind(ep), _kind(ep))} no longer defined")
        changes.append(dict(sev=MED, kind="REMOVED ENDPOINT", route=ep.route, ep=ep,
                            why=gone, detail=f"was: {ep.handler}", entry=_kind(ep)))

    # changed endpoints
    for b, h in pairs:
        route = h.route
        sub, locs = [], []
        # auth change
        if auth_str(b) != auth_str(h):
            weakened = (not is_open(b)) and is_open(h)
            sub.append((CRIT if weakened else LOW,
                        f"auth {'WEAKENED' if weakened else 'changed'}: {auth_str(b)} → {auth_str(h)}"))
        # per-edge new facts
        for edge, label in EDGES:
            new = items(h, edge) - items(b, edge)
            if not new:
                continue
            locs += locs_for(h, edge, new)
            if label == "pii":
                sub.append((CRIT, f"new PII signal: {', '.join(sorted(new))}"))
            elif label == "external":
                money = any(k in route for k in ("payment", "order", "recharge"))
                sub.append((HIGH if money else MED, f"new external call: {', '.join(sorted(new))}"))
            elif label == "db":
                writes = [t for t in new if ":write" in t]
                sub.append((MED if not (writes and is_open(h)) else CRIT,
                            f"new DB {'write' if writes else 'access'}: {', '.join(sorted(new))}"))
            elif label == "cache":
                invalidates = any(t.startswith("write") for t in new)
                sub.append((LOW, f"new cache {'invalidation/write' if invalidates else 'read'}: "
                                 f"{', '.join(sorted(new))}"))
            else:
                sub.append((MED, f"new async dispatch: {', '.join(sorted(new))}"))
        if sub:
            sev = min((s for s, _ in sub), key=lambda x: [CRIT, HIGH, MED, LOW].index(x))
            changes.append(dict(sev=sev, kind="CHANGED", route=route, ep=h, base_ep=b,
                                why="; ".join(t for _, t in sub), detail="", locs=locs,
                                sub=[t for _, t in sub], entry=_kind(h)))
        elif b.handler != h.handler:
            changes.append(dict(sev=LOW, kind="REFACTOR", route=route, ep=h, base_ep=b,
                                why=f"handler renamed {b.handler} → {h.handler}, semantics unchanged",
                                detail="(refactor-stable: no semantic diff)", entry=_kind(h)))

    head_fan, base_fan = fanin_index(head_eps), fanin_index(base_eps)
    triggers = task_triggers(head_eps)
    for c in changes:
        idx = base_fan if c["kind"] == "REMOVED ENDPOINT" else head_fan
        c["blast"] = blast_radius(c["ep"], idx)
        by = triggers.get(c["ep"].handler) if _kind(c["ep"]) == "task" else None
        if by:                           # a task change reaches every endpoint that enqueues it
            c["triggered_by"] = by
            c["why"] += f"; triggered by {_names(by)}"
    order = {CRIT: 0, HIGH: 1, MED: 2, LOW: 3}
    # severity first (colors unchanged); within a tier, the change more code depends on floats up
    changes.sort(key=lambda c: (order[c["sev"]], -c["blast"]))
    return changes


def _plural(n, word):
    return f"{n} {word}" + ("" if n == 1 else "s")


def _english_join(parts):
    parts = list(parts)
    if len(parts) <= 1:
        return "".join(parts)
    return ", ".join(parts[:-1]) + " and " + parts[-1]


def _names(names, cap=3):
    xs = sorted(names)
    shown = ", ".join("`" + re.sub(r"<(?:[a-z]+:)?(\w+)>", r"{\1}", x or "/") + "`" for x in xs[:cap])
    return shown + (f" +{len(xs) - cap} more" if len(xs) > cap else "")


def intent_summary(changes, findings):
    """One deterministic sentence describing this PR's behavioral change, computed from the same
    verified facts — every number traces to a `file:line`, so (unlike an LLM summary) it can't
    invent a change that isn't there or miss one that is."""
    new_eps = sum(1 for c in changes if c["kind"] == "NEW ENDPOINT")
    removed = sum(1 for c in changes if c["kind"] == "REMOVED ENDPOINT")
    writes, externals, pii = set(), set(), set()
    for c in changes:
        if c["kind"] not in ("NEW ENDPOINT", "CHANGED"):
            continue
        ep, base = c["ep"], c.get("base_ep")
        def new(edge):                                    # facts on head not already on base
            cur = items(ep, edge)
            return cur if base is None else cur - items(base, edge)
        writes |= {t.split(":")[0] for t in new("e3_db_tables") if ":write" in t}
        externals |= new("e4_external")
        pii |= new("e6_pii")
    findings = findings or []
    violations = sum(1 for f in findings if f["kind"] == "NEW VIOLATION")
    weakenings = sum(1 for f in findings if f["kind"] == "WEAKENING")

    adds = []
    if new_eps:
        adds.append(_plural(new_eps, "endpoint"))
    if writes:
        adds.append(_plural(len(writes), "new DB write") + " to " + _names(writes))
    if externals:
        adds.append(_plural(len(externals), "new external call") + " to " + _names(externals))
    if pii:
        adds.append(_plural(len(pii), "new PII signal"))
    segments = []
    if adds:
        segments.append("adds " + _english_join(adds))
    if removed:
        segments.append("removes " + _plural(removed, "endpoint"))
    if violations:
        segments.append("introduces " + _plural(violations, "invariant violation"))
    if weakenings:
        segments.append("weakens " + _plural(weakenings, "invariant"))
    if not segments:
        return "This PR makes no changes to routing, auth, data, or external calls (internal logic only)."
    return "This PR " + _english_join(segments) + "."


# ---- Intent vs. behavior (feature #4) -------------------------------------------------------
# The PR title/description is a *declared* intent — a contract the author wrote. Lenscheck already
# knows what the code does. Cross-check the two and flag disagreements. Competitors fake this by
# asking an LLM to eyeball the diff; every contradiction below is derived from a verified fact
# that traces to a `file:line`, so it can't be hallucinated. (#3 is the neutral summary; #4 is
# the contradiction.)
# Phrases are matched as substrings anywhere in the title+body, so every entry here is a
# WHOLE-CHANGE ASSERTION ("this PR changes no behaviour") — never an ambiguous partial word like
# bare "cleanup"/"rename"/"typo", which also show up in real feature PRs ("…also does some cleanup")
# and would fire a false contradiction. Keeping these unambiguous is what makes a flagged
# contradiction trustworthy (see the honesty rules) rather than a keyword accident.
_INTENT_PHRASES = {
    "refactor": (
        # the word itself + its inflections
        "refactor", "refactoring", "refactored", "re-factor",
        # explicit "behaviour is preserved" assertions (en-GB + en-US spellings)
        "no behavior change", "no behaviour change", "no behavioral change", "no behavioural change",
        "no functional change", "no functional changes", "no logic change", "no logic changes",
        "no semantic change", "no semantic changes", "no change in behavior", "no change in behaviour",
        "without changing behavior", "without changing behaviour", "behavior unchanged",
        "behaviour unchanged", "behavior is unchanged", "behaviour is unchanged",
        "behavior preserving", "behaviour preserving", "behavior-preserving", "behaviour-preserving",
        "semantics preserved", "semantically equivalent", "functionally equivalent",
        "functionally identical", "no functional change intended", "(nfc)", "(nfci)",
        "no-op change", "noop change",
        # cosmetic / formatting-only assertions
        "purely cosmetic", "cosmetic only", "cosmetic-only", "cosmetic changes only",
        "formatting only", "formatting-only", "whitespace only", "whitespace-only",
        "style only", "style-only", "lint only", "lint-only", "linting only",
        # "this is just a refactor" assertions
        "pure refactor", "just a refactor", "mechanical refactor", "mechanical change only",
    ),
    "docs-only": (
        "docs only", "docs-only", "doc only", "doc-only", "documentation only",
        "documentation-only", "documentation change only", "docs change only",
        "readme only", "readme-only", "comment only", "comments only", "comment-only",
    ),
    "bugfix": (
        "bugfix", "bug fix", "bug-fix", "hotfix", "hot fix", "hot-fix",
        "fixes a bug", "fix a bug", "fixes bug", "fixing a bug", "bug fixes",
        "regression fix", "fixes a regression", "fix a regression", "patch a bug",
    ),
}
# Conventional-commit prefixes (e.g. "refactor(auth): …", "perf!: …") mapped to the same claim tags.
# These match only the *start of line 1* AND only ever fire when the facts show a real behavioural
# change, so even broad types (chore/perf) are safe — they flag a mislabeled PR, not a keyword hit.
_INTENT_PREFIXES = {
    "refactor": ("refactor", "style", "perf", "chore", "format", "fmt", "cleanup"),
    "docs-only": ("docs", "doc"),
    "bugfix": ("fix", "hotfix", "bugfix", "bug"),
}


def parse_intent(text):
    """Declared-intent claims parsed from a PR title/description → a set of tags
    (`refactor` / `docs-only` / `bugfix`). Conservative on purpose: only unambiguous phrases or
    conventional-commit prefixes count, so a flagged contradiction is real, not a keyword accident."""
    t = (text or "").lower()
    head = t.split("\n", 1)[0].strip()          # a conventional-commit prefix lives on line 1
    if head.startswith("pr #") and ":" in head:  # strip our "PR #123:" display decoration first
        head = head.split(":", 1)[1].strip()
    claims = set()
    for tag, phrases in _INTENT_PHRASES.items():
        if any(p in t for p in phrases):
            claims.add(tag)
    for tag, prefixes in _INTENT_PREFIXES.items():
        if any(head.startswith(p + sep) for p in prefixes for sep in (":", "(", "!")):
            claims.add(tag)
    return claims


def _behavior_evidence(changes, findings, include_refactor):
    """(label, route, loc) for every fact that constitutes a behavioral change — the evidence a
    'nothing really changed' claim contradicts. A pure handler rename (kind REFACTOR) is behavior-
    preserving, so it counts only for a `docs-only` claim (include_refactor=True), not `refactor`."""
    kind_label = {"NEW ENDPOINT": "adds an endpoint", "REMOVED ENDPOINT": "removes an endpoint",
                  "REFACTOR": "renames a handler"}
    ev = []
    for c in changes:
        if c["kind"] == "REFACTOR" and not include_refactor:
            continue
        label = kind_label.get(c["kind"]) or c["why"]      # CHANGED → its spelled-out sub-changes
        if c.get("entry", "http") != "http":                # "adds an endpoint" → "adds a celery task"
            label = label.replace("an endpoint", f"a {_NOUN.get(c['entry'], c['entry'])}")
        ev.append((label, c["route"], f"{c['ep'].file}:{c['ep'].line}"))
    for f in (findings or []):
        if f["kind"] == "NEW VIOLATION":
            ev.append((f"introduces an invariant violation ({f['stmt']})", "", ""))
        elif f["kind"] == "WEAKENING":
            ev.append((f"weakens an invariant ({f['stmt']})", "", ""))
    return ev


def _where(route, loc):
    if route and loc:
        return f" — `{route}` @ `{loc}`"
    return f" — `{route or loc}`" if (route or loc) else ""


def intent_contradictions(title, changes, findings=None, body=""):
    """Flag where the PR's declared intent (title/description) disagrees with Lenscheck's own facts.
    Returns finding dicts (`sev`/`claim`/`why`/`route`/`loc`) — a finding type competitors fake
    with an LLM, produced here from structured facts. Empty when no claim is declared, or the
    facts are consistent with it."""
    claims = parse_intent((title or "") + "\n" + (body or ""))
    if not claims:
        return []
    # docs-only is the strongest claim (no code at all): any change, even a rename, contradicts it.
    if "docs-only" in claims:
        ev = _behavior_evidence(changes, findings, include_refactor=True)
        return [dict(sev=CRIT, claim="docs-only", route=r, loc=l,
                     why=f"claims docs-only, but {lab}{_where(r, l)}") for lab, r, l in ev]
    if "refactor" in claims:
        ev = _behavior_evidence(changes, findings, include_refactor=False)
        return [dict(sev=CRIT, claim="refactor / no behavior change", route=r, loc=l,
                     why=f"claims refactor / no behavior change, but {lab}{_where(r, l)}")
                for lab, r, l in ev]
    if "bugfix" in claims:                      # softer: a bugfix that grows the API surface
        out = []
        for c in changes:
            if c["kind"] == "NEW ENDPOINT":
                loc = f"{c['ep'].file}:{c['ep'].line}"
                out.append(dict(sev=HIGH, claim="bugfix", route=c["route"], loc=loc,
                                why=f"claims bugfix, but adds an endpoint{_where(c['route'], loc)} "
                                    "(scope creep?)"))
        return out
    return []


def render_intent_section(contradictions):
    """Markdown block — declared intent vs. observed behavior. Sits beside the invariant panel."""
    if not contradictions:
        return ""
    claim = contradictions[0]["claim"]
    L = ["## 🎭 Intent vs. behavior",
         f"**The PR describes itself as _{claim}_, but the facts disagree** — "
         f"{_plural(len(contradictions), 'contradiction')}:\n"]
    for c in contradictions:
        L.append(f"- {c['sev']} {c['why']}")
    L.append("\n_Declared intent = the PR title/description; each line is derived from Lenscheck's own "
             "facts (traceable to `file:line`), not an LLM reading the diff._\n")
    return "\n".join(L)


def _mm_id(s):
    return ("N" + re.sub(r"[^A-Za-z0-9]", "", str(s))[:24]) or "N"


def _mm_label(s):
    """Sanitize text for a Mermaid message label (no `;` `#` newlines, no `->` arrow confusion)."""
    return re.sub(r"[;#`\n<>|]", " ", str(s).replace("->", "→")).strip() or "?"


def mermaid_sequence(changes, cap=12):
    """A Mermaid `sequenceDiagram` of the PR's before→after flow — built from our own facts, not an
    LLM drawing. Wrapped in a ```mermaid fence so GitHub renders it inline in the PR comment.
    Only changed endpoints (new / changed / removed) participate; capped so large PRs stay legible."""
    drawn = [c for c in changes if c["kind"] in ("NEW ENDPOINT", "CHANGED", "REMOVED ENDPOINT")]
    if not drawn:
        return ""
    tag = {"NEW ENDPOINT": "🆕", "REMOVED ENDPOINT": "➖"}
    L = ["```mermaid", "sequenceDiagram", "    participant Client"]
    seen = set()
    for c in drawn[:cap]:
        ep = c["ep"]
        hid = _mm_id(ep.handler or c["route"])
        if hid not in seen:
            L.append(f"    participant {hid} as {_mm_label(ep.handler or c['route'])}")
            seen.add(hid)
        meth = ",".join(ep.methods) or "?"
        L.append(f"    Client->>{hid}: {tag.get(c['kind'], c['sev'])} {_mm_label(meth)} "
                 f"{_mm_label(c['route'] or '/')}")
        for t in sorted(items(ep, "e3_db_tables")):
            name, _, kind = t.partition(":")
            L.append(f"    {hid}->>Database: {_mm_label((kind or 'access') + ' ' + name)}")
        for x in sorted(items(ep, "e4_external")):
            L.append(f"    {hid}->>External: {_mm_label(x.split(' -> ', 1)[-1])}")
    L.append("```")
    return "\n".join(L)


def _short(s, n=100):
    s = str(s or "")
    return s if len(s) <= n else s[:n - 1] + "…"


def _anchor(c):
    """The one file:line a reviewer should open for a change — its first fact, else the handler."""
    for loc in (c.get("locs") or []):
        _, _, where = loc.partition(" @ ")
        if where:
            return where
    ep = c.get("ep")
    return f"{ep.file}:{ep.line}" if ep is not None else ""


def _verdict(changes, findings, contradictions, guards=()):
    """(emoji, headline, reason line) — the one-glance answer at the top of the comment."""
    alerts = [f for f in findings if f.get("kind") in ("NEW VIOLATION", "WEAKENING")]
    crit = [c for c in changes if c["sev"] == CRIT]
    high = [c for c in changes if c["sev"] == HIGH]
    med = [c for c in changes if c["sev"] == MED]
    loose = [g for g in guards if g.get("kind") in ("removed", "widened")]   # advisory, 🟠-worthy
    gchanged = [g for g in guards if g.get("kind") == "changed"]
    bits = []
    if alerts:
        bits.append(f"{len(alerts)} invariant alert" + ("s" if len(alerts) != 1 else ""))
    if contradictions:
        bits.append(f"{len(contradictions)} intent mismatch" + ("es" if len(contradictions) != 1 else ""))
    if guards:
        bits.append(f"{len(guards)} guard change" + ("s" if len(guards) != 1 else ""))
    sev = [f"{len(crit)} 🔴" for _ in [0] if crit] + [f"{len(high)} 🟠" for _ in [0] if high]
    if sev:
        bits.append(" / ".join(sev) + " change" + ("s" if len(crit) + len(high) != 1 else ""))
    total = len(changes)
    if alerts or crit or contradictions:
        return CRIT, "Behavior change needs review", " · ".join(bits)
    if high or loose:
        return HIGH, "Check these behavior changes", " · ".join(bits)
    if med or gchanged:
        return MED, "New behavior — give it a look", " · ".join(bits) or f"{total} behavior change" + ("s" if total != 1 else "")
    tail = (f"{total} refactor / low-risk change" + ("s" if total != 1 else "")) if total else "no behavior changes"
    return LOW, "Looks safe — no risky behavior change", tail


def _top_findings(changes, findings, contradictions, guards=(), n=3):
    """What to look at first: intent mismatches, then invariant alerts, then weakened guards, then changes."""
    out = []
    for c in contradictions:                     # `why` already reads "claims X, but does Y `route` @ `loc`"
        out.append(f'🔴 intent — {_short(c.get("why", ""), 150)}')
    for f in findings:
        if f.get("kind") not in ("NEW VIOLATION", "WEAKENING"):
            continue
        rows = f.get("rows") or []
        route, _, where = (rows[0] if rows else ("", "", ""))
        txt = f'{f.get("sev", CRIT)} {f.get("stmt", "")}'
        txt += f" — `{route}`" if route else ""
        txt += f" — verify `{where}`" if where else ""
        out.append(txt)
    for g in guards:
        txt = f'{g.get("sev", MED)} {g.get("text", "")} on `{g.get("route", "")}`'
        txt += f" — verify `{g['loc']}`" if g.get("loc") else ""
        out.append(txt)
    order = {CRIT: 0, HIGH: 1, MED: 2, LOW: 3}
    for c in sorted(changes, key=lambda c: order.get(c["sev"], 9)):
        anchor = _anchor(c)
        txt = f'{c["sev"]} {_change_title(c)} — {_plain_why(c)}'
        txt += f" — look at `{anchor}`" if anchor else ""
        txt += f" · {c['blast']} other endpoints share its data" if c.get("blast") else ""
        out.append(txt)
    return out[:n]


def _md(text):
    """Plain text safe for GitHub markdown: no code marks, escaped markdown and angle brackets."""
    out = []
    for ch in str(text or ""):
        if ch == "`":
            continue
        if ch in "\\*_[]|~":
            out.append("\\" + ch)
        elif ch == "<":
            out.append("&lt;")
        elif ch == ">":
            out.append("&gt;")
        else:
            out.append(ch)
    return "".join(out)


def _route_label(route, methods=()):
    s = re.sub(r"<(?:\w+:)?(\w+)>", r"{\1}", str(route or ""))
    if not s.startswith("/") and not re.match(r"^[a-z]+:", s):
        s = "/" + s
    if methods:
        s = ",".join(methods) + " " + s
    return _md(s)


def _link(where, blob=None):
    where = str(where or "")
    if not where:
        return ""
    path, sep, line = where.rpartition(":")
    if sep and line.isdigit():
        text = "/".join(path.split("/")[-3:]) + ":" + line
        text_md = _md(text)
        if blob:
            return f"[{text_md}]({blob}{path}#L{line})"
        return text_md
    return _md("/".join(where.split("/")[-3:]))


def _human(s):
    return _upper_first(_md(re.sub(r":(read|write)\b", "", str(s or ""))))


def _upper_first(s):
    return s[:1].upper() + s[1:] if s else s


# how much the PR comment shows before pointing at the full report
SHOW_ITEMS = 10          # "Check these" and "Also changed" items each
SHOW_ROUTES = 8          # routes named per item
SHOW_DETAIL = 300        # chars of an item's one-line reason


def _routes_text(routes):
    if not routes:
        return ""
    shown = ", ".join(routes[:SHOW_ROUTES])
    if len(routes) > SHOW_ROUTES:
        shown += f" +{len(routes) - SHOW_ROUTES} more"
    return shown


def _plain_sub(sub):
    """One raw 'new external call: requests.post -> settings.X' fact as plain-language lines, one per
    thing (so nothing hides behind '+2 more'). Unknown shapes pass through unchanged."""
    head, _, rest = str(sub).partition(": ")
    items = [i.strip() for i in rest.split(", ") if i.strip()]
    if head == "new external call" and items:
        out = []
        for i in items:
            fn, _, dest = i.partition(" -> ")
            verb = fn.rsplit(".", 1)[-1].upper()
            out.append(f"New external call: {verb} request to {dest}" if dest and verb in
                       ("GET", "POST", "PUT", "PATCH", "DELETE") else f"New external call: {i}")
        return out
    if head == "new async dispatch" and items:
        return [f"New background task: {i.partition(' -> ')[2] or i}" for i in items]
    if head == "new PII signal" and items:
        fields = sorted({re.split(r"\s*(?:→|->)\s*", i)[0] for i in items})
        out = sorted({re.split(r"\s*(?:→|->)\s*", i)[1] for i in items if re.search(r"→|->", i)})
        return [f"New personal data: {', '.join(fields)}" + (f" (can leave the app via {', '.join(out)})" if out else "")]
    return [str(sub)]


def _auth_line(ep):
    """Who can call a new endpoint, in one plain line."""
    if _kind(ep) != "http":
        return "Not reachable over the web (runs in the background)"
    e = ep.e2_auth
    if e.status == "?":
        return "⚠️ Could not tell whether login is required — verify"
    if is_open(ep):
        return "🔓 Open to the public: no login needed"
    return "🔒 Login required" + (f" ({_md(', '.join(e.items))})" if e.items else "")


_KIND = {"CHANGED": "Changed", "NEW ENDPOINT": "New endpoint", "REMOVED ENDPOINT": "Removed endpoint",
         "REFACTOR": "Renamed, same behaviour"}
_EDGE_WORDS = [("e2_auth", "Login check"), ("e3_db_tables", "Database"), ("e4_external", "Outside calls"),
               ("e5_async", "Background jobs"), ("e6_pii", "Personal data"), ("e7_cache", "Cache")]
# the analyzer's short notes, said plainly (longest first: one key can sit inside another)
_PLAIN_NOTE = [
    ("pattern-detected; not in a Celery-only view", "found from the .delay() / .apply_async() call pattern"),
    ("write hidden in manager/service", "some of this happens inside a helper or service; lenscheck followed "
                                        "the calls to find it"),
    ("no permission_classes and no DRF default resolvable", "could not tell whether login is required"),
    ("dest partially resolved", "part of the address is built at runtime"),
    ("dest unresolved", "lenscheck could not work out the address"),
    ("host in settings", "the address comes from settings, not from the code"),
    ("via helper", "used inside a helper"),
    ("indirect", "it happens inside a helper, not in the handler itself"),
]


def _change_title(c):
    """'Changed: GET,POST /campaigns/' — what happened, to which endpoint."""
    ep = c.get("ep")
    return f"{_KIND.get(c['kind'], c['kind'].title())}: " \
           f"{_route_label(c.get('route', ''), getattr(ep, 'methods', None) or ())}"


# analyzer reasons → plain words (report text only; the JSON keeps the raw reason)
_PLAIN_REASON = [("exposes a PII path with open/unspecified auth",
                  "returns personal data, and it is open or its login check is unclear"),
                 ("*unauthenticated* endpoint performs DB writes", "endpoint writes to the database with no login check"),
                 ("reads PII and has an egress path", "reads personal data and also calls outside services"),
                 ("handler not resolved in repo (library/external view)",
                  "lenscheck could not find its code (a library or external view)"),
                 ("off-platform", "outside the app"), ("PII", "personal data"), ("a DB write", "a database write"),
                 ("money/payment path", "payment path")]


def _say_plainly(text):
    for key, plain in _PLAIN_REASON:
        text = text.replace(key, plain)
    return text


def _plain_reasons(c):
    return [_human(_say_plainly(p)) for s in (c.get("sub") or [c.get("why", "")]) for p in _plain_sub(s)]


def _plain_why(c):
    """The first reason, and how many more there are (cut whole, never mid-word)."""
    rs = _plain_reasons(c)
    return rs[0] + (f" (+{len(rs) - 1} more)" if len(rs) > 1 else "") if rs else ""


def _plain_fact(fact):
    """One fact ('requests.post -> X (via call)', 'Lead:write', 'email → requests.post') in plain words."""
    f = str(fact).replace(" (via call)", "").strip()
    m = re.match(r"^([\w<>]+):(read|write)$", f)
    if m:
        what = "an object of unknown type" if m.group(1) == "<instance>" else f"`{m.group(1)}`"
        return f"{'reads' if m.group(2) == 'read' else 'writes'} {what}"
    if " → " in f:
        field, _, sink = f.partition(" → ")
        return f"personal data `{field}` goes to " + ("the response" if sink == "response" else f"`{sink}`")
    if " -> " in f:
        fn, _, dest = f.partition(" -> ")
        verb = fn.rpartition(".")[2]
        if verb in ("delay", "apply_async", "send_task") or fn == "threading.Thread":
            return f"starts background job `{dest}`"
        if verb.upper() in ("GET", "POST", "PUT", "PATCH", "DELETE"):
            return f"{verb.upper()} request to `{dest}`"
        return f"calls `{fn}` → `{dest}`"
    m = re.fullmatch(r"reads (\w+)", f)
    if m:
        return f"reads `{m.group(1)}` (a table about people)"
    if re.fullmatch(r"\w+", f):
        return f"personal data field `{f}`"
    return f"`{f}`"


def _plain_note(note):
    for key, plain in _PLAIN_NOTE:
        note = note.replace(key, plain)
    return note


def _auth_short(ep):
    if _kind(ep) != "http":
        return "background only"
    if ep.e2_auth.status == "?":
        return "⚠️ unknown"
    return "🔓 anyone" if is_open(ep) else "🔒 logged-in users"


def _unsure(ep):
    """What lenscheck could not fully confirm for this endpoint, in plain words."""
    out = []
    for edge, label in _EDGE_WORDS:
        e = getattr(ep, edge, None)
        if e is None or e.status not in ("⚠", "?") or not (e.items or e.note):
            continue
        if edge == "e2_auth" and _kind(ep) != "http":
            continue
        out.append(f"{label}: " + (_plain_note(e.note) if e.note else "not fully confirmed, check by hand"))
    if getattr(ep, "follow_stop", "") in ("ceiling", "budget"):
        out.append(f"Lenscheck stopped following calls at its {ep.follow_stop} limit (depth {ep.follow_depth}), "
                   "so facts deeper down may be missing")
    return out


def _touches(ep):
    """Everything the endpoint does now, old and new, one line per kind."""
    tables = getattr(ep, "tables", {}) or {}

    def model(m):
        if m == "<instance>":
            return "an object of unknown type"
        t = tables.get(m, {}).get("table")
        return f"`{m}`" + (f" ({t})" if t else "")
    db = sorted(items(ep, "e3_db_tables"))
    rows = [("Reads", [model(x.rsplit(":", 1)[0]) for x in db if x.endswith(":read")]),
            ("Writes", [model(x.rsplit(":", 1)[0]) for x in db if x.endswith(":write")]),
            ("Calls out", [_plain_fact(x) for x in sorted(items(ep, "e4_external"))]),
            ("Background jobs", [_plain_fact(x) for x in sorted(items(ep, "e5_async"))]),
            ("Cache", [f"`{x}`" for x in sorted(items(ep, "e7_cache"))]),
            ("Personal data", [_plain_fact(x) for x in sorted(items(ep, "e6_pii"))])]
    return [f"- **{k}:** " + ", ".join(v) for k, v in rows if v]


def _change_section(c):
    ep = c["ep"]
    new = c["kind"] == "NEW ENDPOINT"
    L = [f"### {c['sev']} {_change_title(c)}", f"Handler `{ep.handler}` at `{ep.file}:{ep.line}`", ""]
    L.append("**What went away**" if c["kind"] == "REMOVED ENDPOINT" else "**What's new**")
    L += [f"- {r}" for r in _plain_reasons(c)]
    if c.get("detail") and not c["detail"].startswith("auth:"):     # auth has its own line below
        L.append(f"- {c['detail']}")
    L.append(f"\n**Who can call it:** {_auth_line(ep)}")
    if c.get("blast"):
        L.append(f"\n**Shared data:** {c['blast']} other endpoints use the same tables or services. If this "
                 "change breaks something, check them too.")
    where = {}
    for loc in _dedupe(c.get("locs") or []):
        fact, _, w = loc.partition(" @ ")
        where.setdefault(w, []).append(_plain_fact(fact))
    if where:
        L.append("\n**Where to look**")
        L += [f"- `{w}`: " + "; ".join(_dedupe(fs)) for w, fs in where.items() if w]
    unsure = _unsure(ep)
    if unsure:
        L.append("\n**Not 100% sure**")
        L += [f"- {u}" for u in unsure]
    touches = _touches(ep)
    if touches and new:
        L.append("\n**What it does**")
        L += touches
    elif touches:
        L += ["\n<details><summary>Everything this endpoint does now (old and new)</summary>\n"] + touches + \
             ["\n</details>"]
    L.append("")
    return L


def _dest_line(dest, changes, blob):
    """One approved-list miss: the destination, the line that calls it, and the endpoints that reach it."""
    reach, where = [], ""
    for c in changes:
        ep = c.get("ep")
        if ep is None or dest not in ext_dests(ep):
            continue
        reach.append(_route_label(c.get("route", ""), getattr(ep, "methods", None) or ()))
        for loc in ([] if where else c.get("locs") or []):
            what, _, w = loc.partition(" @ ")
            if dest in what and w:
                where = w
                break
    line = _md(dest) + (f" — called at {_link(where, blob)}" if where else "")
    return line + (f" · reached by {_routes_text(reach)}" if reach else "")


def render_comment(changes, meta, changed_lines=None, blob=None, report_url=None, full_report=""):
    """A short triage note for the PR: verdict, at most five things to check, what else changed,
    and a link to the full report (or the report folded below when there is no link)."""
    findings = meta.get("findings") or []
    contradictions = meta.get("contradictions") or []
    guards = meta.get("guards") or []
    title = meta.get("title") or ""
    shortstat = meta.get("shortstat") or ""
    order = {CRIT: 0, HIGH: 1, MED: 2, LOW: 3}
    alerts = [f for f in findings if f.get("kind") in ("NEW VIOLATION", "WEAKENING")]
    items = []

    for c in contradictions:
        items.append(dict(sev=CRIT, title="Intent mismatch",
                          detail=_md(_short(c.get("why", ""), SHOW_DETAIL)), where="",
                          routes=[], check=True))

    for f in alerts:
        rows = f.get("rows") or []
        where = rows[0][2] if rows and len(rows[0]) > 2 else ""
        item = dict(sev=f.get("sev", CRIT), title=_md(f.get("stmt", "")), detail="",
                    where=where, routes=[_route_label(r[0]) for r in rows if r], check=True)
        if f.get("dests"):      # allowlist rule: name every new destination, where it is called, who reaches it
            item["detail"] = ("This PR calls outside addresses that are not on the approved list. "
                              "Approve them in the team rules file, or remove the call:")
            item["lines"] = [_dest_line(d, changes, blob) for d in f["dests"]]
        items.append(item)

    if changed_lines is not None:
        grouped = {}
        for g in guards:
            loc = g.get("loc") or ""
            path, sep, line = loc.rpartition(":")
            if not sep or not line.isdigit():
                continue
            if int(line) not in changed_lines.get(path, ()):
                continue
            key = (g.get("text", ""), loc)
            entry = grouped.setdefault(key, dict(sev=g.get("sev", MED), title="", detail="",
                                                 where=loc, routes=[], check=True))
            entry["routes"].append(_route_label(g.get("route", "")))
        for (text, loc), entry in grouped.items():
            entry["title"] = _upper_first(_md(text))
            items.append(entry)

    changed_groups = {}
    for c in changes:
        if c.get("kind") != "CHANGED":
            continue
        sub = tuple(c.get("sub") or [c.get("why", "")])
        changed_groups.setdefault((sub, _anchor(c)), []).append(c)
    for (sub, anchor), group in changed_groups.items():
        first = group[0]
        why = first.get("why", "")
        lines = [_human(p) for s in sub for p in _plain_sub(s)]
        label = lines[0]
        if len(group) > 1:
            label += f" on {len(group)} endpoints"
        check = (first.get("sev") in (CRIT, HIGH)
                 or re.search(r"\b(write|external|pii|auth|async)\b", why.lower()) is not None)
        routes = []
        for c in group:
            ep = c.get("ep")
            methods = getattr(ep, "methods", None) or ()
            routes.append(_route_label(c.get("route", ""), methods))
        items.append(dict(sev=first.get("sev", MED), title=label, detail="", where=anchor,
                          routes=routes, check=check, lines=lines[1:]))

    for c in changes:
        if c.get("kind") != "NEW ENDPOINT":
            continue
        ep = c.get("ep")
        label = _route_label(c.get("route", ""), getattr(ep, "methods", None) or ())
        why = c.get("why", "")
        items.append(dict(sev=c.get("sev", MED), title="New endpoint " + label,
                          detail="" if "open to the public" in why else _md(_short(why, SHOW_DETAIL)), where=_anchor(c),
                          routes=[label], check=True, lines=[_auth_line(ep)] if ep is not None else []))

    removed = [c for c in changes if c.get("kind") == "REMOVED ENDPOINT"]
    if removed:
        routes = []
        for c in removed:
            ep = c.get("ep")
            routes.append(_route_label(c.get("route", ""), getattr(ep, "methods", None) or ()))
        items.append(dict(sev=MED, title=f"{len(removed)} endpoint(s) removed", detail="",
                          where="", routes=routes, check=False))

    refactors = [c for c in changes if c.get("kind") == "REFACTOR"]
    if refactors:
        items.append(dict(sev=LOW, title=f"{len(refactors)} handler(s) renamed, behaviour unchanged",
                          detail="", where="", routes=[], check=False))

    items.sort(key=lambda i: (0 if i["check"] else 1, order.get(i["sev"], 9), -len(i["routes"])))
    check_items = [i for i in items if i["check"]]
    other_items = [i for i in items if not i["check"]]

    if alerts:
        n = len(alerts)
        headline = f"🔴 Breaks {n} team rule" + ("s" if n != 1 else "")
        if n == 1:
            headline += f": {_md(alerts[0].get('stmt', ''))}"
    elif check_items:
        n = len(check_items)
        worst = min((i["sev"] for i in check_items), key=lambda s: order.get(s, 9))
        headline = f"{worst} {n} thing" + ("s" if n != 1 else "") + " to check"
        if worst != CRIT:
            headline += " · no security findings"
    elif other_items:
        n = len(other_items)
        headline = f"🟢 Nothing to check · {n} low-risk change" + ("s" if n != 1 else "")
    else:
        headline = "🟢 No behavior change"

    L = [f"### Lenscheck · {headline}"]
    subline = " · ".join(p for p in [_md(title), _md(shortstat.strip())] if p)
    if subline:
        L.append(subline)
    L.append("")

    if check_items:
        L.append("**Check these**")
        for i, it in enumerate(check_items[:SHOW_ITEMS], 1):
            L.append(f"{i}. {it['sev']} **{it['title']}**")
            if it["detail"]:
                L.append(f"   {it['detail']}")
            for extra in it.get("lines") or []:
                L.append(f"   - {extra}")
            parts = [p for p in [_link(it["where"], blob), _routes_text(it["routes"])] if p]
            if parts:
                L.append("   " + " · ".join(parts))
        if len(check_items) > SHOW_ITEMS:
            L.append(f"+{len(check_items) - SHOW_ITEMS} more to check in the full report")
        L.append("")

    if other_items:
        L.append("**Also changed**")
        for it in other_items[:SHOW_ITEMS]:
            line = f"- {it['sev']} {it['title']}"
            link = _link(it["where"], blob)
            if link:
                line += f" — {link}"
            L.append(line)
        if len(other_items) > SHOW_ITEMS:
            L.append(f"- +{len(other_items) - SHOW_ITEMS} more in the full report")
        L.append("")

    whys = " ".join(str(c.get("why", "")) for c in changes).lower()
    categories = []
    opened = any(c.get("kind") == "NEW ENDPOINT" and c.get("ep") is not None and is_open(c["ep"])
                 for c in changes)
    if not re.search(r"\bauth\b", whys) and not opened:     # a new public endpoint is a login-check change
        categories.append("login checks")
    if "pii" not in whys:
        categories.append("personal data leaving the app")
    if "external" not in whys:
        categories.append("external calls")
    if findings and not alerts:
        held = sum(1 for f in findings if f.get("kind") == "HELD")
        categories.append("team rules" + (f" ({held} held)" if held else ""))
    if categories:
        L.append("**Nothing new on:** " + " · ".join(categories))
        L.append("")

    rules = f"[What each finding means]({enforce_mod.RULES_DOC})"
    if report_url:
        L.append(f"[Full report]({report_url}) · {rules}")
        return "\n".join(L)

    L.append(rules)
    prefix = "\n".join(L) + "\n<details><summary>Full report</summary>\n\n"
    suffix = "\n</details>"
    note = "\n\n… cut here, run lenscheck review locally for the rest"
    budget = 60_000 - len(prefix) - len(suffix) - len(note)
    body = full_report
    if len(body) > budget:
        body = body[:max(0, budget)] + note
    return prefix + body + suffix


def render(changes, meta):
    findings = meta.get("findings") or []
    contradictions = meta.get("contradictions") or []
    guards = meta.get("guards") or []
    emoji, headline, reason = _verdict(changes, findings, contradictions, guards)
    L = [f"# Lenscheck review — {meta['title']}",
         f"\n`{meta['base']}` → `{meta['head']}` · {meta['shortstat']}\n",
         f"### {emoji} {headline}"]
    if reason:
        L.append(reason + "\n")
    tops = _top_findings(changes, findings, contradictions, guards)
    if tops:
        L.append("**Review these first**")
        L += [f"{i}. {t}" for i, t in enumerate(tops, 1)]
        L.append("")
    body = _body(changes, meta)
    if changes and body.strip():
        L.append("<details>")
        L.append(f"<summary>Details: {len(changes)} change(s), one section each</summary>\n")
        L.append(body)
        L.append("</details>")
    elif body.strip():                               # nothing to collapse — just the footer / any sections
        L.append(body)
    return "\n".join(L)


def _body(changes, meta):
    L = []
    if meta.get("summary"):
        L.append(f"> **{meta['summary']}**\n")
    guards = meta.get("guards") or []
    if guards:
        L.append("## ⚠ Guard changes")
        L.append("_A condition protecting a sensitive step changed. Advisory — check it; it does not block._\n")
        for g in guards:
            loc = f" — `{g['loc']}`" if g.get("loc") else ""
            L.append(f"- {g.get('sev', MED)} {g.get('text', '')} on {_route_label(g.get('route', ''))}{loc}")
        L.append("")
    for key in ("intent_section", "deps_section", "inv_section"):
        if meta.get(key):
            L.append(meta[key])
    if changes:
        buckets = {CRIT: 0, HIGH: 0, MED: 0, LOW: 0}
        for c in changes:
            buckets[c["sev"]] = buckets.get(c["sev"], 0) + 1
        tally = "  ".join(f"{s} {n}" for s, n in buckets.items() if n)
        L.append(f"### {len(changes)} endpoint change(s) — {tally}\n")
        L.append("| | What | Endpoint | Handler | Who can call it |")
        L.append("|--|------|----------|---------|-----------------|")
        for c in changes:
            ep = c["ep"]
            L.append(f"| {c['sev']} | {_KIND.get(c['kind'], c['kind'].title())} | "
                     f"{_route_label(c['route'], getattr(ep, 'methods', None) or ())} | `{ep.handler}` | "
                     f"{_auth_short(ep)} |")
        L.append("\n---\n")
    for c in changes:
        L += _change_section(c)
    for key in ("egress_section", "crossrepo_section", "runtime_section"):
        if meta.get(key):
            L.append(meta[key])
    mer = mermaid_sequence(changes)
    if mer:
        L.append("\n<details><summary>🔀 Diagram: what each changed endpoint touches</summary>\n")
        L.append(mer)
        L.append("\n</details>")
    L.append("\n---")
    L.append("_**What lenscheck can't see:** logic inside a function, the order things run in, concurrency and "
             "off-by-one bugs. It sees routes, login checks, database tables, outside calls, background jobs, "
             "cache and personal data._")
    L.append(f"_What each finding means and how to fix it: [Lenscheck rules]({enforce_mod.RULES_DOC})._")
    return "\n".join(L)


def build_graph(ep):
    """Node-link graph of one endpoint's behavior, from its facts (for the graph view)."""
    nodes, edges, ids = [], [], set()

    def add(nid, label, ntype, **kw):
        if nid not in ids:
            ids.add(nid)
            nodes.append({"id": nid, "label": label, "type": ntype, **kw})

    rid, hid = f"route:{ep.route}", f"handler:{ep.handler}"
    add(rid, ep.route, "route")
    add(hid, ep.handler, "handler", loc=f"{ep.file}:{ep.line}", auth=auth_str(ep),
        pii=bool(ep.e6_pii.items) and ep.e6_pii.status in {"✓", "⚠", "?"})
    edges.append({"from": rid, "to": hid, "kind": ",".join(ep.methods) or "route"})

    def leaf(items, ntype, kind_of):
        for it in (items or []):
            fact, _, loc = it.partition(" @ ")
            clean = fact.replace(" (via call)", "")
            via = "via call" in fact
            if ntype == "table":
                label, _, k = clean.partition(":")
                kind = k
            elif ntype == "cache":
                kind, _, label = clean.partition(" ")   # "write set user:{pk}" → kind=write, label="set user:{pk}"
            else:
                label = clean.split(" -> ", 1)[-1]
                kind = kind_of
            nid = f"{ntype}:{label}"
            add(nid, label, ntype, loc=loc, kind=kind)
            edges.append({"from": hid, "to": nid, "kind": kind + (" (via)" if via else "")})

    leaf(ep.e3_db_tables.items, "table", "")
    leaf(ep.e4_external.items, "external", "calls")
    leaf(ep.e5_async.items, "async", "dispatches")
    leaf(ep.e7_cache.items, "cache", "")
    # hang the real SQL table off each model node — Model → db table
    model_loc = {n["id"]: n.get("loc") for n in nodes}   # so a db table can point at its read site
    for model, info in (getattr(ep, "tables", {}) or {}).items():
        mnid = f"table:{model}"
        if mnid in ids:
            tnid = f"dbtable:{info['table']}"
            # give the table node the same loc as its model node, so clicking the green table jumps
            # to where the model is actually read (not a dead block) — and to the FK-kwarg line when
            # the read came from a `fk__col=…` traversal.
            add(tnid, info["table"], "dbtable", explicit=info.get("explicit", True),
                loc=model_loc.get(mnid))
            edges.append({"from": mnid, "to": tnid,
                          "kind": "table" if info.get("explicit", True) else "table (convention)"})
    return {"nodes": nodes, "edges": edges}


def _state_all(g, state):
    for n in g["nodes"]:
        n["state"] = state
    for e in g["edges"]:
        e["state"] = state
    return g


def build_diff_graph(base_ep, head_ep):
    """Before/after graph: each node/edge tagged added / removed / same."""
    base = build_graph(base_ep) if base_ep else {"nodes": [], "edges": []}
    head = build_graph(head_ep) if head_ep else {"nodes": [], "edges": []}
    bn = {n["id"] for n in base["nodes"]}
    hn = {n["id"] for n in head["nodes"]}

    def ek(e):
        return (e["from"], e["to"], e["kind"].replace(" (via)", "").strip())
    be = {ek(e) for e in base["edges"]}
    he = {ek(e) for e in head["edges"]}

    nodes = [dict(n, state="added" if n["id"] not in bn else "same") for n in head["nodes"]]
    nodes += [dict(n, state="removed") for n in base["nodes"] if n["id"] not in hn]
    edges = [dict(e, state="added" if ek(e) not in be else "same") for e in head["edges"]]
    edges += [dict(e, state="removed") for e in base["edges"] if ek(e) not in he]
    return {"nodes": nodes, "edges": edges}


def build_blast_graph(changes):
    """One combined graph for the whole PR: each changed endpoint and the tables / hosts / jobs it
    touches. A resource touched by **2+** changed endpoints is the *blast radius* — change it and
    every connected endpoint is affected. Bipartite: endpoints on the left, shared resources right."""
    drawn = [c for c in changes if c.get("ep")
             and c["kind"] in ("NEW ENDPOINT", "CHANGED", "REMOVED ENDPOINT")]
    nodes, edges, users = {}, [], {}

    def resource(rid, label, rtype):
        nodes.setdefault(rid, {"id": rid, "label": label, "type": rtype})
        return rid

    for c in drawn:
        ep, route = c["ep"], c["route"]
        eid = "ep:" + route
        nodes[eid] = {"id": eid, "label": route, "type": "endpoint", "sev": c["sev"], "kind": c["kind"]}
        for t in items(ep, "e3_db_tables"):
            name, _, k = t.partition(":")
            rid = resource("table:" + name, name, "table")
            edges.append({"from": eid, "to": rid, "kind": k or "read"})
            users.setdefault(rid, set()).add(route)
        for x in items(ep, "e4_external"):
            host = x.split(" -> ", 1)[-1]
            rid = resource("ext:" + host, host, "external")
            edges.append({"from": eid, "to": rid, "kind": "calls"})
            users.setdefault(rid, set()).add(route)
        for a in items(ep, "e5_async"):
            tgt = a.split(" -> ", 1)[-1]
            rid = resource("async:" + tgt, tgt, "async")
            edges.append({"from": eid, "to": rid, "kind": "dispatches"})
            users.setdefault(rid, set()).add(route)

    shared = 0
    for rid, us in users.items():
        if len(us) >= 2:
            nodes[rid]["shared"] = len(us)
            shared += 1
    return {"nodes": list(nodes.values()), "edges": edges, "endpoints": len(drawn), "shared": shared}


def build_review(changes, findings, meta, changed=None):
    """Structured review for the JSON / HTML / web outputs."""
    def cd(c):
        ep = c["ep"]
        investigate = [{"where": f"{ep.file}:{ep.line}",
                        "fact": f"handler {ep.handler} ({','.join(ep.methods) or '?'})"}]
        for loc in _dedupe(c.get("locs") or []):
            fact, _, where = loc.partition(" @ ")
            investigate.append({"where": where, "fact": fact})
        if c["kind"] == "REMOVED ENDPOINT":
            graph = _state_all(build_graph(ep), "removed")
        elif c.get("base_ep") is not None:
            graph = build_diff_graph(c["base_ep"], ep)     # CHANGED / REFACTOR → before vs after
        else:
            graph = _state_all(build_graph(ep), "added")   # NEW ENDPOINT → all new
        return {"sev": c["sev"], "kind": c["kind"], "route": c["route"], "why": c["why"],
                "detail": c.get("detail", ""), "auth": auth_str(ep), "flow": flow(ep),
                "blast": c.get("blast", 0), "ops": ops_of(ep),
                "entry": c.get("entry", "http"), "triggered_by": c.get("triggered_by", []),
                "investigate": investigate, "unknowns": unknowns(ep), "graph": graph}
    return {"title": meta["title"], "base": meta["base"], "head": meta["head"],
            "shortstat": meta["shortstat"], "summary": meta.get("summary", ""),
            "invariants": findings or [], "contradictions": meta.get("contradictions", []),
            "dependencies": meta.get("dependencies", []), "egress": meta.get("egress", []),
            "blast_graph": build_blast_graph(changes),
            "changed_lines": changed or {}, "changes": [cd(c) for c in changes]}


def _split_where(where):
    """'path/file.py:123' -> ('path/file.py', 123). ('path', None) if no numeric line;
    (None, None) if empty. Mirrors ci/post_review._split_loc but tolerates a bare path."""
    if not where:
        return None, None
    path, sep, line = where.rpartition(":")
    if sep and line.isdigit():
        return path, int(line)
    return where, None


def _best_location(change, changed):
    """(path, line, in_diff) for a change — the single line a SARIF result points at.

    Prefers a *fact* location that lands on a changed line (a write/external/PII line the PR
    actually touched), then the first fact location, then the handler definition. Every change
    carries the handler loc, so this always resolves. `in_diff` records whether that line is in
    the PR diff — SARIF only renders inline annotations for changed lines (honest guard); the
    rest still surface as Security-tab alerts."""
    locs = []
    for i, it in enumerate(change.get("investigate", [])):
        p, ln = _split_where(it.get("where", ""))
        if p and ln is not None:
            locs.append((i, p, ln))            # index 0 is the handler def; >=1 is a fact
    if not locs:
        return None, None, False
    facts = [l for l in locs if l[0] >= 1]
    for i, p, ln in facts:                      # a fact line inside the diff wins
        if ln in changed.get(p, ()):
            return p, ln, True
    _, p, ln = (facts or locs)[0]
    return p, ln, ln in changed.get(p, ())


def build_sarif(review):
    """Serialize a structured review into SARIF 2.1.0 for GitHub code scanning.

    Pure re-shaping of facts we already computed: each semantic change and each PR-introduced
    invariant finding becomes a `result` anchored at its `file:line`. `result.level` carries the
    severity (error/warning/note); a `security-severity` property drives the Security-tab sort.
    No new analysis — this is the Security-tab / Files-changed surface for the same findings."""
    changed = {p: set(v) for p, v in (review.get("changed_lines") or {}).items()}
    rules, seen, results = [], set(), []

    def rule(rid, desc, anchor, tags=()):
        if rid not in seen:
            seen.add(rid)
            uri = f"{enforce_mod.RULES_DOC}#{anchor}"
            rules.append({"id": rid, "name": rid.split("/")[-1],
                          "shortDescription": {"text": desc},
                          "helpUri": uri,
                          "help": {"text": f"{desc}. What it means and how to fix it: {uri}",
                                   "markdown": f"{desc}. [What it means and how to fix it]({uri})"},
                          "properties": {"tags": ["lenscheck", *tags]}})

    def emit(rid, sev, text, path, line, in_diff, fp, status=None, suppressions=None):
        loc = []
        if path:
            phys = {"artifactLocation": {"uri": path}}
            if line is not None:
                phys["region"] = {"startLine": line}
            loc = [{"physicalLocation": phys}]
        result = {
            "ruleId": rid, "level": SARIF_LEVEL.get(sev, "warning"),
            "message": {"text": text}, "locations": loc,
            "partialFingerprints": {"lenscheck/v1": fp},
            "properties": {"lenscheck-severity": sev, "in-diff": in_diff,
                           "security-severity": SARIF_SECURITY.get(sev, "4.0"),
                           **({"status": status} if status else {})},
        }
        if suppressions is not None:
            result["suppressions"] = suppressions
        results.append(result)

    for c in review.get("changes", []):
        slug = c["kind"].lower().replace(" ", "-")
        rid = "lenscheck/" + slug
        rule(rid, f"Lenscheck semantic change: {c['kind']}", slug)
        path, line, in_diff = _best_location(c, changed)
        text = f"{c['kind']} {c['route']} — {c.get('why', '')}".strip()
        emit(rid, c.get("sev", MED), text, path, line, in_diff, f"{c['kind']}::{c['route']}")

    for f in review.get("invariants", []):
        if f["kind"] not in ("NEW VIOLATION", "WEAKENING", "STILL-VIOLATING", "STILL-OUT", "ACCEPTED"):
            continue                            # only real alerts; HELD/RESOLVED aren't findings
        # the rule is the invariant, the kind only its status: an alert keeps its identity (and its
        # code-scanning history) when a NEW VIOLATION is merged and becomes STILL-VIOLATING
        inv_id = f.get("id") or f["kind"].lower().replace(" ", "-")
        rid = "lenscheck/invariant/" + inv_id
        cwe, owasp = enforce_mod.STANDARDS.get(inv_id, (None, None))
        tags = ("security", f"external/cwe/{cwe.lower()}", f"owasp-{owasp.lower()}") if cwe else ()
        sev, stmt, kind = f.get("sev", MED), f.get("stmt", ""), f["kind"]
        rule(rid, f"Lenscheck invariant: {stmt}", enforce_mod.rule_anchor(inv_id), tags)
        rows = f.get("rows") or []
        for route, why, where in rows:          # one result per endpoint, keyed by route, not line
            p, ln = _split_where(where)
            supp = None
            if kind == "ACCEPTED":              # accepted: keep the identity, mark it suppressed
                supp = [{"kind": "external", "status": "accepted",
                         "justification": f["reasons"][route]}]
            emit(rid, sev, f"{kind} · {stmt} — {route} — {why}", p, ln,
                 bool(p and ln is not None and ln in changed.get(p, ())),
                 f"inv::{inv_id}::{route}", status=kind, suppressions=supp)
        if not rows:                            # e.g. WEAKENING has no single line — attribute to root
            emit(rid, sev, f"{kind} · {stmt} — {f.get('detail', '')}", None, None, False,
                 f"inv::{inv_id}", status=kind)

    for c in review.get("contradictions", []):  # intent-vs-behavior (feature #4)
        rid = "lenscheck/intent-contradiction"
        rule(rid, "Lenscheck intent-vs-behavior contradiction", "intent-contradiction")
        p, ln = _split_where(c.get("loc", ""))
        in_diff = bool(p and ln is not None and ln in changed.get(p, ()))
        emit(rid, c.get("sev", HIGH), c.get("why", "intent contradiction"),
             p, ln, in_diff, f"intent::{c.get('claim', '')}::{c.get('loc', '')}")

    for d in review.get("dependencies", []):    # dependency capability-delta (feature #5)
        if not (d.get("gained") or d.get("unresolved")):
            continue                            # a bump with no new capabilities isn't an alert
        rid = "lenscheck/dependency-capability"
        rule(rid, "Lenscheck dependency capability change", "dependency-capability")
        path = d.get("manifest")
        text = f"{d['name']} {d.get('old') or '(new)'}→{d['new']} — {d.get('why', '')}"
        emit(rid, d.get("sev", MED), text, path, None, False,
             f"dep::{d['name']}::{d.get('new', '')}")

    for g in review.get("guards", []):           # guard-weakened (advisory)
        rid = "lenscheck/guard-weakened"
        rule(rid, "Lenscheck guard weakened on a sensitive step", "guard-weakened")
        p, ln = _split_where(g.get("loc", ""))
        in_diff = bool(p and ln is not None and ln in changed.get(p, ()))
        emit(rid, g.get("sev", MED), f"{g.get('route', '')}: {g.get('text', '')}", p, ln, in_diff,
             f"guard::{g.get('route', '')}::{g.get('op', '')}", status=g.get("kind"))

    return {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [{
            "tool": {"driver": {"name": "Lenscheck", "informationUri": INFO_URI,
                                "version": _lenscheck_version(), "rules": rules}},
            "results": results,
        }],
    }


def _gh_owner_repo(url):
    """owner/repo from https://github.com/owner/repo(.git) or git@github.com:owner/repo.git"""
    u = url.rstrip("/")
    if u.endswith(".git"):
        u = u[:-4]
    if u.startswith("git@"):
        u = u.split(":", 1)[1]
    elif "github.com/" in u:
        u = u.split("github.com/", 1)[1]
    parts = u.split("/")
    return parts[-2], parts[-1]


def _github_json(api):
    req = urllib.request.Request(api, headers={"Accept": "application/vnd.github+json",
                                               "User-Agent": "lenscheck"})
    tok = os.environ.get("GITHUB_TOKEN")
    if tok:
        req.add_header("Authorization", f"Bearer {tok}")
    return json.load(urllib.request.urlopen(req, timeout=30))


def _is_github_url(repo):
    return "github.com/" in repo or repo.startswith("git@github.com:")


def _review_repo_slug(repo):
    """owner/name for a review target: the URL itself, or its GitHub `origin` remote."""
    if is_url(repo):
        return "/".join(_gh_owner_repo(repo)) if _is_github_url(repo) else None
    try:
        r = subprocess.run(["git", "-C", repo, "remote", "get-url", "origin"],
                           capture_output=True, text=True, check=False)
    except Exception:
        return None
    url = (r.stdout or "").strip()
    return "/".join(_gh_owner_repo(url)) if r.returncode == 0 and _is_github_url(url) else None


def resolve_github_pr(url, local, n):
    """Look up a real GitHub PR: return (base_sha, head_sha, title). Fetches the PR head ref."""
    if not _is_github_url(url):
        raise RuntimeError("--pr requires a GitHub repo URL so Lenscheck can look up the PR metadata")
    owner, repo = _gh_owner_repo(url)
    api = f"https://api.github.com/repos/{owner}/{repo}/pulls/{n}"
    data = _github_json(api)
    base_sha, head_sha = data["base"]["sha"], data["head"]["sha"]

    def fetch_ref(label, local_ref, *refs):
        last = ""
        for ref in refs:
            try:
                sh("git", "-C", local, "fetch", "--quiet", "--no-tags",
                   "origin", f"{ref}:{local_ref}", check=True)
                return
            except RuntimeError as e:
                last = str(e)
        raise RuntimeError(f"could not fetch GitHub PR {n} {label}: {last}")

    # Fetch only the commits needed for this PR into local refs so git archive can find them.
    fetch_ref("base", "refs/lenscheck/base", base_sha, data["base"]["ref"])
    fetch_ref("head", "refs/lenscheck/head", f"pull/{n}/head", head_sha)
    return base_sha, head_sha, f"PR #{n}: {data.get('title', '')}", data.get("body") or ""


def resolve_refs(repo, merge=None, base=None, head=None):
    if merge:
        b = sh("git", "-C", repo, "rev-parse", "--short", f"{merge}^1", check=True)
        # the merge itself, not ^2: a stale branch tip lacks what the base gained since it forked,
        # so ^1..^2 shows those base changes reversed (phantom added/removed endpoints)
        h = sh("git", "-C", repo, "rev-parse", "--short", merge, check=True)
        title = sh("git", "-C", repo, "log", "-1", "--pretty=%s", merge, check=True)
    else:
        b = sh("git", "-C", repo, "rev-parse", "--short", base, check=True)
        h = sh("git", "-C", repo, "rev-parse", "--short", head, check=True)
        title = f"{b}..{h}"
    return b, h, title


def list_merges(repo, n=30):
    """Recent merge PRs for the picker: [{sha, title}]. Accepts a local path or URL.

    GitHub URLs use the API so squash/rebase/linear histories still show PRs. Local paths fall
    back to merge commits because local git history has no portable PR-number metadata.
    """
    if _is_github_url(repo):
        owner, name = _gh_owner_repo(repo)
        out = []
        per_page = min(max(n * 3, 30), 100)
        try:
            for page in range(1, 6):
                api = (f"https://api.github.com/repos/{owner}/{name}/pulls"
                       f"?state=closed&sort=updated&direction=desc&per_page={per_page}&page={page}")
                pulls = _github_json(api)
                if not pulls:
                    break
                for pr in pulls:
                    if not pr.get("merged_at"):
                        continue
                    sha = (pr.get("merge_commit_sha") or "")[:12]
                    out.append({"kind": "pr", "number": str(pr["number"]), "sha": sha,
                                "title": f"PR #{pr['number']}: {pr.get('title') or '(untitled)'}"})
                    if len(out) >= n:
                        return out
        except Exception as e:
            raise RuntimeError(f"GitHub PR lookup failed for {owner}/{name}: {e}")
        return out

    repo = ensure_local(repo)
    out = []
    for line in sh("git", "-C", repo, "log", "--merges", "--pretty=%h\t%s", f"-{n}").splitlines():
        sha, _, title = line.partition("\t")
        if "pull request" in title or "Merge" in title:
            out.append({"kind": "merge", "sha": sha, "title": title})
    return out


def list_branches(repo):
    """Branch names for the compare picker, newest-first. Local branches first, then any
    remote-tracking branch whose short name isn't already a local branch."""
    repo = ensure_local(repo)
    local = [b.strip() for b in sh("git", "-C", repo, "for-each-ref", "--sort=-committerdate",
                                   "--format=%(refname:short)", "refs/heads").splitlines() if b.strip()]
    remotes = []
    for b in sh("git", "-C", repo, "for-each-ref", "--sort=-committerdate",
                "--format=%(refname:short)", "refs/remotes").splitlines():
        b = b.strip()
        if not b or b.endswith("/HEAD"):
            continue
        short = b.split("/", 1)[1] if "/" in b else b
        if short not in local:
            remotes.append(b)
    return local + remotes


def list_commits(repo, n=50):
    """Recent commits for the compare picker: [{sha, title}], newest-first."""
    repo = ensure_local(repo)
    out = []
    for line in sh("git", "-C", repo, "log", "--pretty=%h\t%s", f"-{n}").splitlines():
        sha, _, title = line.partition("\t")
        out.append({"sha": sha, "title": title})
    return out


def _app(path):
    """The app a file belongs to, so a changed service reaches the controllers in its app.
    `…/apps/articles/services/x.py` → `…/apps/articles`; otherwise the first two path segments."""
    parts = path.split("/")
    if "apps" in parts:
        i = parts.index("apps")
        return "/".join(parts[:i + 2])
    return "/".join(parts[:2])


def _guard_findings(base_eps, head_eps, base_index, head_index, changed_files):
    """Advisory guard-weakened findings. A loosened guard is a logic-only change `diff` can't see — and
    it often lives in a service the handler calls — so this traces every endpoint in a changed app and
    compares its guards base vs head."""
    import guards
    changed_apps = {_app(f) for f in changed_files}
    out = []
    for base_ep, ep in pair_endpoints(base_eps, head_eps)[0]:
        if ep.file not in changed_files and _app(ep.file) not in changed_apps:
            continue
        gf = guards.compare(ep.route, guards.op_guards(base_ep, base_index),
                            guards.op_guards(ep, head_index))
        for f in gf:
            f["loc"] = f.get("loc") or f"{ep.file}:{ep.line}"      # the guarded op's line, else the handler
        out += gf
    return out


def gate_counts(res):
    """What `--fail-on` counts: confirmed-invariant violations and 🔴 changes. Guard findings are
    advisory and deliberately excluded, so a weakened guard never blocks a merge on its own."""
    findings = res.get("findings") or []
    changes = res.get("changes") or []
    return {"violations": sum(1 for f in findings if f["kind"] in ("NEW VIOLATION", "WEAKENING")),
            "crit_changes": sum(1 for c in changes if c["sev"] == CRIT)}


def run_review(repo, base=None, head=None, merge=None, pr=None, commit=None, invariants_path=None,
               crossrepo=None, runtime=None, accepted=None):
    """Full review pipeline as a function (used by the CLI and the web service).

    `repo` may be a local path or a git URL (cloned/cached automatically). `pr` reviews a real
    GitHub pull request by number; `commit` reviews a single commit (its diff vs its parent).
    `crossrepo` = local paths of other repos to check the change's reach into (see crossrepo_impact).
    `runtime` = a JSON file of runtime observations (lenscheck-contract record output, or route-keyed).
    """
    url = repo
    repo = ensure_local(repo, update=not pr)
    title, body, auto = None, "", None                # body: PR description (GitHub PRs only)
    if not (pr or commit or merge or base or head):   # no target → current branch vs. default
        head, base = current_branch(repo), default_branch(repo)
        if not head or not base:
            raise RuntimeError("no target given and could not auto-detect current vs. default "
                               "branch — pass --base/--head, --pr, --commit, or --merge")
        if base.split("/")[-1] == head:
            raise RuntimeError(f"you are on the default branch ({head}) — check out a feature "
                               "branch or pass --base/--head explicitly")
        auto = (base, head)
    if pr:
        base, head, title, body = resolve_github_pr(url, repo, pr)
        merge = None
    elif commit:
        base, head, merge = f"{commit}^", commit, None
        title = sh("git", "-C", repo, "log", "-1", "--pretty=%s", commit) or f"commit {commit}"
    b, h, ttl = resolve_refs(repo, merge, base, head)
    title = title or ttl
    shortstat = sh("git", "-C", repo, "diff", "--shortstat", b, h)
    changed = changed_lines(repo, b, h)              # head-side lines a PR comment can anchor to
    tb, th = tempfile.mkdtemp(), tempfile.mkdtemp()
    try:
        export(repo, b, tb)
        export(repo, h, th)
        base_index, head_index = RepoIndex(tb), RepoIndex(th)
        base_eps = analyze_repo(tb, index=base_index)
        head_eps = analyze_repo(th, index=head_index)
        guard_findings = _guard_findings(base_eps, head_eps, base_index, head_index, set(changed))
    finally:
        shutil.rmtree(tb, ignore_errors=True)
        shutil.rmtree(th, ignore_errors=True)
    findings, inv_section = [], ""
    if invariants_path:
        findings = enforce_mod.enforce(json.load(open(invariants_path)), base_eps, head_eps,
                                       accepted=accepted)
        inv_section = enforce_mod.render_section(findings)
    changes = diff(base_eps, head_eps)
    contradictions = intent_contradictions(title, changes, findings, body=body)
    deps_findings = dependency_findings(repo, b, h)
    egress_groups = shared_external_destinations(head_eps)
    changed_routes = {c["route"] for c in changes}
    xrepo = crossrepo_impact(repo, h, crossrepo, changed, changed_routes) if crossrepo else None
    rt = None
    if runtime:
        with open(runtime, encoding="utf-8") as f:
            obs = runtime_merge.load_observations(json.load(f))
        rt = {"observations": len(obs),
              "evidence": runtime_merge.evidence([to_dict(e) for e in head_eps], obs, routes=changed_routes)}
    meta = dict(crossrepo_section=xrepo_graph.render_markdown(xrepo),
                runtime_section=runtime_merge.render_section(rt["evidence"], rt["observations"]) if rt else "",title=title, base=b, head=h, shortstat=shortstat, inv_section=inv_section,
                intent_section=render_intent_section(contradictions), contradictions=contradictions,
                findings=findings, guards=guard_findings,
                deps_section=deps_mod.render_deps_section(deps_findings), dependencies=deps_findings,
                egress_section=render_egress_section(egress_groups, only_routes=changed_routes),
                egress=egress_payload(egress_groups, only_routes=changed_routes),
                summary=intent_summary(changes, findings))
    report = render(changes, meta)
    slug = _review_repo_slug(url)
    blob = (f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{slug}/blob/{h}/"
            if slug else None)
    comment = render_comment(changes, meta, changed_lines=changed, blob=blob,
                             report_url=os.environ.get("LENSCHECK_REPORT_URL") or None,
                             full_report=report)
    review = build_review(changes, findings, meta, changed)
    review["guards"] = guard_findings
    if xrepo is not None:
        review["crossrepo_impact"] = xrepo
    if rt is not None:
        review["runtime"] = rt
    # the plain diff this review was computed from, so the UI can show it next to the findings
    raw = sh("git", "-C", repo, "diff", "--no-color", b, h)
    if len(raw) > 500_000:                       # keep the review JSON small for a huge branch
        raw = raw[:500_000] + "\n… diff truncated (too large to show here)"
    review["raw_diff"] = raw
    review["diff_lines"] = sum(1 for ln in raw.splitlines()
                               if ln[:1] in "+-" and not ln.startswith(("+++", "---")))
    return dict(review=review, report=report, comment=comment,
                findings=findings, changes=changes, n_base=len(base_eps), n_head=len(head_eps),
                auto_target=auto)


def crossrepo_impact(repo, head, others, changed, changed_routes=()):
    """How far the change reaches into OTHER repos: analyze this repo at `head` alongside `others`, then
    walk the cross-repo graph (shared tables, HTTP calls, Celery tasks) from the endpoints declared in
    the changed files plus the routes the semantic diff flagged. `changed` is {file: lines}."""
    import crossrepo
    data = crossrepo.build([f"{repo}@{head}"] + list(others))
    name = os.path.basename(os.path.abspath(repo))
    graph = xrepo_graph.build(data)
    imp = xrepo_graph.impact(graph, xrepo_graph.seeds(graph, name, set(changed), changed_routes))
    imp["repos_analyzed"] = data["repos"]
    imp["repo_meta"] = data.get("repo_meta", {})
    return imp


def inline_glossary(html):
    """Swap the page's `<script src="glossary.js">` for the file itself, so an exported .html opened from
    file:// (no server) keeps its hover explanations."""
    src = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web", "glossary.js")
    js = open(src, encoding="utf-8").read().replace("</script", "<\\/script")
    return html.replace('<script src="glossary.js"></script>', "<script>" + js + "</script>", 1)


def write_html(review, path):
    tpl = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web", "viewer.template.html")
    html = open(tpl, encoding="utf-8").read().replace(
        "__REVIEW_DATA__", json.dumps(review, ensure_ascii=False))
    open(path, "w", encoding="utf-8").write(inline_glossary(html))


def main():
    ap = argparse.ArgumentParser(
        description="Semantic review of a PR. `repo` may be a local path or a git URL.")
    ap.add_argument("repo", nargs="?",
                    help="local path OR git URL (default: the git repo of the current directory; "
                         "with no target flags, reviews the current branch vs. the default branch)")
    ap.add_argument("--merge", help="review a merge commit (base=^1, head=the merge)")
    ap.add_argument("--base")
    ap.add_argument("--head")
    ap.add_argument("--pr", help="review a GitHub PR by number (needs a GitHub URL repo)")
    ap.add_argument("--commit", help="review a single commit (its diff vs its parent)")
    ap.add_argument("--out", default="pr_review.md")
    ap.add_argument("--comment", help="write the short PR comment markdown")
    ap.add_argument("--invariants", help="confirmed invariant corpus JSON to enforce")
    ap.add_argument("--policy", default=os.environ.get("LENSCHECK_POLICY"),
                    help="policy source whose accepted findings should be honored")
    ap.add_argument("--json", dest="json_out", help="write structured review JSON")
    ap.add_argument("--html", help="write a self-contained HTML viewer")
    ap.add_argument("--sarif", help="write SARIF 2.1.0 for GitHub code scanning")
    ap.add_argument("--crossrepo", nargs="+", metavar="PATH",
                    help="other local repos (sharing a database, or calling each other over HTTP/Celery) "
                         "to show how far this change reaches into them")
    ap.add_argument("--runtime", metavar="FILE",
                    help="runtime observations JSON: lenscheck-contract's record output "
                         "(guard.suggestions()) or route-keyed observations; confirms or adds edges")
    ap.add_argument("--fail-on", choices=["violation", "crit"], default=None,
                    help="exit non-zero on 🔴 invariant violations (violation) or any 🔴 (crit)")
    args = ap.parse_args()

    repo = args.repo or git_toplevel(os.getcwd())
    if not repo:
        ap.error("no repo given and the current directory is not a git repo — "
                 "pass a local path or a git URL")
    if args.runtime and not os.path.isfile(args.runtime):
        ap.error(f"--runtime: no such file: {args.runtime}")
    for p in args.crossrepo or []:
        if not os.path.isdir(p):
            ap.error(f"--crossrepo: not a directory: {p}")
    accepted = None
    if args.policy:
        try:
            import policy as policy_mod
            pol, _ = policy_mod.load(args.policy)
            accepted = policy_mod.accepted_for(pol, _review_repo_slug(repo))
        except Exception as e:
            print(f"warning: policy unreadable, nothing is accepted: {e}", file=sys.stderr)
    try:
        res = run_review(repo, base=args.base, head=args.head, merge=args.merge,
                         pr=args.pr, commit=args.commit, invariants_path=args.invariants,
                         crossrepo=args.crossrepo, runtime=args.runtime, accepted=accepted)
    except RuntimeError as e:
        sys.exit(f"lenscheck: {e}")
    review, report, findings, changes = res["review"], res["report"], res["findings"], res["changes"]
    if res.get("auto_target"):
        b, h = res["auto_target"]
        print(f"[auto-detected target: current branch vs. default — {h} vs. {b}]\n")
    open(args.out, "w").write(report)
    print(report)
    if args.comment:
        open(args.comment, "w", encoding="utf-8").write(res["comment"])

    if args.json_out:
        json.dump(review, open(args.json_out, "w"), ensure_ascii=False, indent=2)
    if args.html:
        write_html(review, args.html)
    if args.sarif:
        json.dump(build_sarif(review), open(args.sarif, "w"), ensure_ascii=False, indent=2)
    outs = ", ".join(x for x in [args.out, args.json_out, args.html, args.sarif] if x)
    print(f"\n[analyzed {res['n_base']}→{res['n_head']} endpoints; wrote {outs}]")

    # Task 2 — gate CI
    violations = [f for f in findings if f["kind"] in ("NEW VIOLATION", "WEAKENING")]
    crit_changes = [c for c in changes if c["sev"] == CRIT]
    if args.fail_on == "violation" and violations:
        sys.exit(f"FAIL: {len(violations)} invariant violation(s)")
    if args.fail_on == "crit" and (violations or crit_changes):
        sys.exit(f"FAIL: {len(violations)} invariant violation(s), {len(crit_changes)} 🔴 change(s)")


if __name__ == "__main__":
    main()
