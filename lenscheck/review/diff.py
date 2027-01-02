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
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import shutil
import urllib.request

from lenscheck.engine import analyze_repo, to_dict    # noqa: E402
from lenscheck.engine.analyzer import allows_anyone, enqueued_task, SECRET_KEYS   # noqa: E402
from lenscheck.engine.analyzer import CONFIG_LOGIN, CONFIG_SKIPPED, RepoIndex, load_config   # noqa: E402
from lenscheck.engine.analyzer import SKIP_DIRS   # noqa: E402
from lenscheck.gitutil import (sh, export, worktree_snapshot, ensure_local, git_toplevel,   # noqa: E402
                     current_branch, default_branch, is_url)
from lenscheck.rules import enforce as enforce_mod                  # noqa: E402
from lenscheck.review import deps as deps_mod                        # noqa: E402
from lenscheck.repo import xrepo_graph                             # noqa: E402
from lenscheck.review import runtime as runtime_merge                           # noqa: E402
from lenscheck import ghauth                                                    # noqa: E402

CRIT, HIGH, MED, LOW = "🔴", "🟠", "🟡", "🟢"
# How unknown findings are ranked and how much the PR comment shows. A confirmed 🔴 is 🔴 in every mode.
#   strict:   unknown login + write/PII is 🔴, the comment lists everything
#   balanced: unknown login + write/PII is 🟠 "verify login" (default)
#   quiet:    as balanced, but the comment leaves out 🟡/🟢 and folds the "verify login" 🟠 (never drops them)
MODES = ("strict", "balanced", "quiet")


def severity_mode(mode):
    """The part of a mode that changes severities: quiet ranks like balanced (it only shortens the comment), so a
    trend may run across balanced and quiet but restarts at strict."""
    return "strict" if mode == "strict" else "balanced"


def resolve_mode(mode=None):
    """The mode to use: the one given, else LENSCHECK_MODE, else balanced."""
    mode = mode or os.environ.get("LENSCHECK_MODE") or "balanced"
    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}, not {mode!r}")
    return mode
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
    return parse_changed_lines(sh("git", "-C", repo, "-c", "core.quotePath=false", "diff", "--no-color", base, head))


def _dir_diff(root, *flags):
    """`git diff` of `<root>/a` (the base) against `<root>/b` (the working tree), paths shown as in the repo."""
    out = sh("git", "-C", root, "-c", "core.quotePath=false", "diff", "--no-index", "--no-color", "--no-renames", "--src-prefix=",
             "--dst-prefix=", *flags, "a", "b")
    lines = []
    for line in out.splitlines():
        if line.startswith("diff --git "):
            rest = line[len("diff --git "):]
            path = rest[2:(len(rest) - 1) // 2]      # "a/p b/p", "a/p a/p" or "b/p b/p": one path twice
            line = f"diff --git a/{path} b/{path}"
        lines.append(line)
    return "\n".join(lines)


def _read_text(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def _dep_findings(names, old, new):
    provider = None if os.environ.get("LENSCHECK_SCAN_DEPS") == "0" else deps_mod.pypi_source_provider
    findings = []
    for path in names:
        old_map = deps_mod.parse_manifest(path, old(path))
        new_map = deps_mod.parse_manifest(path, new(path))
        for f in deps_mod.analyze_dependency_changes(old_map, new_map, source_provider=provider):
            findings.append(dict(f, manifest=path))
    return findings


def dependency_findings(repo, base, head):
    """Capability-delta findings for any dependency manifest changed in `base..head` (feature #5).

    Manifest bump detection is always on (cheap, offline); the capability scan fetches each version
    from PyPI unless `LENSCHECK_SCAN_DEPS=0`, degrading to ⚠ unresolved when offline — never assuming
    safe. Returns [] when no manifest changed."""
    names = [p for p in sh("git", "-C", repo, "diff", "--name-only", base, head).splitlines()
             if deps_mod.is_manifest(p)]
    if not names:
        return []
    return _dep_findings(names,
                         lambda p: sh("git", "-C", repo, "show", f"{base}:{p}"),
                         lambda p: sh("git", "-C", repo, "show", f"{head}:{p}"))


def _open_item(x):
    return allows_anyone(x)


_NOUN = {"task": "celery task", "command": "management command", "signal": "signal receiver"}


def _kind(ep):
    return getattr(ep, "kind", "http") or "http"


def auth_str(ep):
    if _kind(ep) != "http":
        return f"n/a — {_NOUN.get(_kind(ep), _kind(ep))}, not reachable over HTTP"
    e = ep.e2_auth
    if e.status == "?":
        return "unspecified"
    if any("AllowAny" in x and allows_anyone(x) for x in e.items):
        return "open (AllowAny)"
    if any(x.startswith("permission_classes=[]") for x in e.items):
        return "open (no permission classes)"
    if "@login_not_required" in e.items:
        return "open (@login_not_required)"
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


_UNREAD_AUTH = ("login only ", "permission_classes set to an unresolved constant",
                "the REST_FRAMEWORK settings are built at runtime")


def _auth_unread(ep):
    """Auth is unknown because a default exists that could not be read (login middleware under an `if`, DRF settings
    built at runtime, an unresolved permission constant): a reason to verify, not a sign the endpoint is public."""
    return ep.e2_auth.status == "?" and (ep.e2_auth.note or "").startswith(_UNREAD_AUTH)


def _secret_out(facts):
    """The one-time code a set of PII facts returns to the caller (`otp → response`), else None."""
    return next((f.split(" → ")[0] for f in sorted(facts) if f.endswith(" → response") and f.split(" → ")[0] in SECRET_KEYS),
                None)


def _by_config(ep):
    """' (its login is from your config: X)' when only the repo config makes this endpoint a login, else ''. Said
    wherever that lowers a finding, so a config never lowers one silently."""
    note = ep.e2_auth.note or ""
    return f" (its login is from your config: {note.partition(': ')[2]})" if note.startswith(CONFIG_LOGIN) else ""


MONEY_WORDS = ("payment", "order", "recharge", "invoice", "coupon")
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_WORD_SPLIT = re.compile(r"[^A-Za-z0-9]+")
_NON_MONEY_WORDS = frozenset({"border", "borders", "recorder", "disorder"})


def _money(ep, text, words=MONEY_WORDS):
    """(on a money path?, the why's note): `text` is the route (a job's: route + handler). The note is '' for a
    built-in word and ' (wallet: a money word from your config)' when only the repo config's `money_words` match."""
    # shortcut: exclude only explicit non-money tokens; ambiguous words (e.g. reorder) stay money.
    for token in _WORD_SPLIT.split(text):
        # CamelCase exposes exact exclusions, but keep other parts adjacent so substring matches survive.
        parts = (part.lower() for part in _CAMEL_BOUNDARY.split(token))
        candidate = "".join(" " if part in _NON_MONEY_WORDS else part for part in parts)
        if any(k in candidate for k in words):
            return True, ""
    w = getattr(ep, "money_word", "")
    return bool(w), f" ({w}: a money word from your config)" if w else ""


def endpoint_risk(ep, mode="balanced"):
    """Inherent risk of one endpoint, from its facts — the single source of truth shared by the PR
    diff (rating a *new* endpoint) and the whole-repo map (rating *every* endpoint). Returns
    (severity, why), worst case first. `mode` (MODES) only changes how an unknown login is ranked."""
    if _kind(ep) != "http":
        return _job_risk(ep)
    route = ep.route
    resolved = ep.e1_route_handler.status == "✓"
    pii = bool(ep.e6_pii.items) and ep.e6_pii.status in {"✓", "⚠", "?"}
    writes = any(":write" in t for t in items(ep, "e3_db_tables"))
    via_task = (getattr(ep, "task_writes", None) or [""])[0].rpartition(" via ")[2]    # "task process_csv_chunk"
    ext = bool(items(ep, "e4_external"))
    money, money_note = _money(ep, route)
    # a login no one found may still sit where Lenscheck can't see (URL wrapper, middleware, custom decorator):
    # 🔴 only for an endpoint confirmed open, 🟠 "verify" when the login is unknown — never shown as safe
    unread = ep.e2_auth.status == "?"
    open_ = is_open(ep) and not unread
    if not resolved:
        note = ep.e1_route_handler.note or ""
        if note.startswith(CONFIG_SKIPPED):          # unknown because the team chose not to read it: say whose choice
            return MED, f"new endpoint — its code is in {note[len(CONFIG_SKIPPED):]}, which ignore_paths from your config skips"
        return MED, "new endpoint — handler not resolved in repo (library/external view)"
    secret = _secret_out(items(ep, "e6_pii"))
    if secret:                                       # whoever asks gets the code: a login does not help
        return CRIT, f"new endpoint returns the one-time code ({secret}) in its response: whoever asks for it can pass the check"
    if pii and open_:
        return CRIT, "new endpoint exposes a PII path with open/unspecified auth"
    if open_ and writes:
        return CRIT, "new *unauthenticated* endpoint performs DB writes"
    if open_ and via_task:
        return CRIT, f"new *unauthenticated* endpoint starts a background {via_task} that writes the DB"
    if pii and ep.e6_pii.status == "✓":              # ✓ = a field traced to an outside call / log / queue
        return CRIT, "new endpoint sends PII off-platform (outside call / log / queue)"
    if unread and (pii or writes or via_task):
        why = "its login default could not be read" if _auth_unread(ep) else \
            "its only check is an app key, which the client carries" if (ep.e2_auth.note or "").startswith(
                "only an app key") else \
            "no login check was found, but one may sit in a URL wrapper, middleware or custom decorator"
        return (CRIT if mode == "strict" else HIGH), \
            "new endpoint " + ("reads PII" if pii else "performs DB writes" if writes else f"starts a {via_task} that "
                               "writes the DB") + f" and {why}: verify it needs a login"
    if money:
        return HIGH, "new endpoint on a money/payment path" + money_note
    if is_open(ep) and ep.e2_auth.status != "?":     # confirmed open; "?" (unresolved) is not a claim it is public
        return HIGH, "new endpoint is open to the public: no login needed"
    if pii:
        return MED, "new endpoint reads PII, but no flow off-platform was traced" + _by_config(ep)
    if ext or writes or via_task:
        return MED, "new endpoint with a DB write / external call" + (_by_config(ep) if writes or via_task else "")
    return LOW, "new read-only endpoint"


def _job_risk(ep):
    """Risk of a celery task / management command / signal receiver. Nothing outside can call it, so
    auth never escalates it (no CRIT): what counts is what it writes and where its data goes."""
    noun = _NOUN.get(_kind(ep), _kind(ep))
    pii = bool(ep.e6_pii.items) and ep.e6_pii.status in {"✓", "⚠", "?"}
    writes = any(":write" in t for t in items(ep, "e3_db_tables"))
    ext = bool(items(ep, "e4_external"))
    money, money_note = _money(ep, f"{ep.route} {ep.handler}")
    if pii and ep.e6_pii.status == "✓":
        return HIGH, f"{noun} sends PII off-platform"
    if money and writes:
        return HIGH, f"{noun} writes on a money/payment path{money_note}"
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
            t = enqueued_task(it)
            if not t:
                continue
            routes = out.setdefault(t, [])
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


# "seen", not "does": a fact can vanish because the code moved where the engine can't follow (a new helper)
_GONE = {"external": "no longer seen calling", "pii": "no longer seen handling PII",
         "cache": "no longer seen using the cache", "async": "no longer seen enqueuing"}


def diff(base_eps, head_eps, mode="balanced"):
    pairs, added, removed = pair_endpoints(base_eps, head_eps)
    changes = []

    # added / removed endpoints
    for ep in added:
        sev, why = endpoint_risk(ep, mode)
        risky = (locs_for(ep, "e4_external", items(ep, "e4_external"))
                 + locs_for(ep, "e6_pii", items(ep, "e6_pii"))
                 + [x for x in (ep.e3_db_tables.items or []) if ":write" in norm(x)])
        changes.append(dict(sev=sev, kind="NEW ENDPOINT", route=ep.route, ep=ep, why=why,
                            detail=f"auth: {auth_str(ep)}", locs=risky, entry=_kind(ep),
                            verify="verify it needs a login" in why, config="from your config" in why))
    for ep in removed:
        gone = ("endpoint no longer routed" if _kind(ep) == "http"
                else f"{_NOUN.get(_kind(ep), _kind(ep))} no longer defined")
        changes.append(dict(sev=MED, kind="REMOVED ENDPOINT", route=ep.route, ep=ep,
                            why=gone, detail=f"was: {ep.handler}", entry=_kind(ep)))

    # changed endpoints
    for b, h in pairs:
        route = h.route
        sub, locs, verify = [], [], False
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
                # red only when a field is traced to an outside call / log / queue, not just read nearby
                leaks = any("→" in t and not t.endswith("→ response") for t in new) or _secret_out(new)
                sub.append((CRIT if leaks else MED, f"new PII signal: {', '.join(sorted(new))}"))
            elif label == "external":
                money, money_note = _money(h, route)
                sub.append((HIGH if money else MED, f"new external call: {', '.join(sorted(new))}{money_note}"))
            elif label == "db":
                writes = sorted(t for t in new if ":write" in t)
                reads = sorted(new - set(writes))
                if writes:                              # red on an open endpoint, 🟠 when its login is unknown
                    verify = verify or (is_open(h) and h.e2_auth.status == "?")
                    sev_w = (HIGH if h.e2_auth.status == "?" and mode != "strict" else CRIT) if is_open(h) else MED
                    sub.append((sev_w, f"new DB write: {', '.join(writes)}" + _by_config(h)))
                if reads:
                    sub.append((MED, f"new DB access: {', '.join(reads)}"))
            elif label == "cache":
                invalidates = any(t.startswith("write") for t in new)
                sub.append((LOW, f"new cache {'invalidation/write' if invalidates else 'read'}: "
                                 f"{', '.join(sorted(new))}"))
            else:                                       # a task that writes: ranked like the write itself
                writes_t = {enqueued_task(t) for t in new} & {w.rpartition(" ")[2] for w in getattr(h, "task_writes", None) or []}
                sev_a = MED
                if writes_t and is_open(h):
                    verify = verify or h.e2_auth.status == "?"
                    sev_a = HIGH if h.e2_auth.status == "?" and mode != "strict" else CRIT
                sub.append((sev_a, f"new async dispatch: {', '.join(sorted(new))}"))
        for edge, label in EDGES:                    # what is no longer seen: shown, never red, never a "check"
            gone = items(b, edge) - items(h, edge)
            if label == "db":
                w = sorted(t for t in gone if ":write" in t)
                sub += [(LOW, f"no longer seen {v}: {', '.join(x)}") for v, x in (("writing", w), ("reading", sorted(gone - set(w)))) if x]
            elif gone:
                sub.append((LOW, f"{_GONE[label]}: {', '.join(sorted(gone))}"))
        if sub:
            sev = min((s for s, _ in sub), key=lambda x: [CRIT, HIGH, MED, LOW].index(x))
            changes.append(dict(sev=sev, kind="CHANGED", route=route, ep=h, base_ep=b,
                                why="; ".join(t for _, t in sub), detail="", locs=locs,
                                sub=[t for _, t in sub], entry=_kind(h), verify=verify and sev == HIGH,
                                config=any("from your config" in t for _, t in sub)))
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
    writes, reads, externals, pii, jobs, cache = set(), set(), set(), set(), set(), set()
    dropped = {e: set() for e, _ in EDGES}                 # facts a changed endpoint no longer has
    auth_changed = auth_weakened = 0
    for c in changes:
        if c["kind"] not in ("NEW ENDPOINT", "CHANGED"):
            continue
        ep, base = c["ep"], c.get("base_ep")
        def new(edge):                                    # facts on head not already on base
            cur = items(ep, edge)
            return cur if base is None else cur - items(base, edge)
        tables = new("e3_db_tables")
        writes |= {t.split(":")[0] for t in tables if ":write" in t}
        reads |= {t.split(":")[0] for t in tables if ":write" not in t}
        externals |= new("e4_external")
        pii |= new("e6_pii")
        jobs |= {t.split("->")[-1].strip() for t in new("e5_async")}
        cache |= new("e7_cache")
        if base is not None:
            for e, _ in EDGES:
                dropped[e] |= items(base, e) - items(ep, e)
        if base is not None and auth_str(base) != auth_str(ep):        # the same test diff() flags
            if not is_open(base) and is_open(ep):
                auth_weakened += 1
            else:
                auth_changed += 1
    reads -= writes                                       # a table read and written is listed as written
    findings = findings or []
    violations = sum(1 for f in findings if f["kind"] == "NEW VIOLATION")
    weakenings = sum(1 for f in findings if f["kind"] == "WEAKENING")

    adds = []
    if new_eps:
        adds.append(_plural(new_eps, "endpoint"))
    if writes:
        adds.append(_plural(len(writes), "new DB write") + " to " + _names(writes))
    if reads:
        adds.append(_plural(len(reads), "new DB read") + " from " + _names(reads))
    if externals:
        adds.append(_plural(len(externals), "new external call") + " to " + _names(externals))
    if pii:
        adds.append(_plural(len(pii), "new PII signal"))
    if jobs:
        adds.append(_plural(len(jobs), "new background task") + f" ({_names(jobs)})")
    if cache:
        adds.append(_plural(len(cache), "new cache operation"))
    segments = []
    if adds:
        segments.append("adds " + _english_join(adds))
    if auth_weakened:
        segments.append("weakens auth on " + _plural(auth_weakened, "endpoint"))
    if auth_changed:
        segments.append("changes auth on " + _plural(auth_changed, "endpoint"))
    d_writes = {t.split(":")[0] for t in dropped["e3_db_tables"] if ":write" in t}
    d_reads = {t.split(":")[0] for t in dropped["e3_db_tables"] if ":write" not in t} - d_writes
    d_jobs = {t.split("->")[-1].strip() for t in dropped["e5_async"]}
    drops = [p for n, p in (
        (d_writes, _plural(len(d_writes), "DB write") + " to " + _names(d_writes)),
        (d_reads, _plural(len(d_reads), "DB read") + " from " + _names(d_reads)),
        (dropped["e4_external"], _plural(len(dropped["e4_external"]), "external call") + " to " + _names(dropped["e4_external"])),
        (dropped["e6_pii"], _plural(len(dropped["e6_pii"]), "PII signal")),
        (d_jobs, _plural(len(d_jobs), "background task") + f" ({_names(d_jobs)})"),
        (dropped["e7_cache"], _plural(len(dropped["e7_cache"]), "cache operation"))) if n]
    if removed:
        segments.append("removes " + _plural(removed, "endpoint"))
    if violations:
        segments.append("introduces " + _plural(violations, "invariant violation"))
    if weakenings:
        segments.append("weakens " + _plural(weakenings, "invariant"))
    seen = f" No longer seen: {_english_join(drops)} (removed, or moved where lenscheck can't follow)." if drops else ""
    if not segments:
        if drops:
            return "This PR adds no routing, auth, data or external-call change that lenscheck can see." + seen
        return "This PR makes no changes to routing, auth, data, or external calls (internal logic only)."
    return "This PR " + _english_join(segments) + "." + seen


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
    return diff_graphs(build_graph(base_ep) if base_ep else {"nodes": [], "edges": []},
                       build_graph(head_ep) if head_ep else {"nodes": [], "edges": []})


def diff_graphs(base, head):
    """Before/after graph: each node/edge tagged added / removed / same."""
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
        for t in sorted(items(ep, "e3_db_tables")):            # sorted: a set's order changes run to run
            name, _, k = t.partition(":")
            rid = resource("table:" + name, name, "table")
            edges.append({"from": eid, "to": rid, "kind": k or "read"})
            users.setdefault(rid, set()).add(route)
        for x in sorted(items(ep, "e4_external")):
            host = x.split(" -> ", 1)[-1]
            rid = resource("ext:" + host, host, "external")
            edges.append({"from": eid, "to": rid, "kind": "calls"})
            users.setdefault(rid, set()).add(route)
        for a in sorted(items(ep, "e5_async")):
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


def _canonical(value):
    """JSON-safe copy: map non-string dict keys (e.g. policy's (rule, route) tuples) to strings."""
    if isinstance(value, dict):
        return {k if isinstance(k, str) else json.dumps(k, sort_keys=True, default=str, ensure_ascii=False):
                _canonical(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_canonical(v) for v in value]
    return value


def _digest(value):
    """sha256 digest of a JSON value, or None when the value is falsy."""
    if not value:
        return None
    return "sha256:" + hashlib.sha256(
        json.dumps(_canonical(value), sort_keys=True, default=str, ensure_ascii=False).encode()).hexdigest()


def review_evidence(review, *, repo, base, head, pr=None, worktree=False, config=None, accepted=None):
    """Build the ReviewEvidenceV1 record: what this review analyzed, with which engine and settings."""
    from lenscheck.contracts import EVIDENCE_SCHEMA, EVIDENCE_VERSION
    from lenscheck.repo import crossrepo
    base_id = sh("git", "-C", repo, "rev-parse", "--verify", base + "^{commit}")
    head_id = head if worktree else sh("git", "-C", repo, "rev-parse", "--verify", head + "^{commit}")
    names = {CRIT: "critical", HIGH: "high", MED: "medium", LOW: "low"}
    verdict = review["verdict"]
    vcounts = verdict.get("counts") or {}
    return {
        "schema": EVIDENCE_SCHEMA,
        "version": EVIDENCE_VERSION,
        "producer": {
            "name": "lenscheck",
            "version": _lenscheck_version(),
            "engine": crossrepo._engine_fingerprint(),
        },
        "pr": int(pr) if pr is not None else None,
        "base": base_id,
        "head": head_id,
        "worktree": bool(worktree),
        "mode": review["mode"],
        "config_digest": _digest(config),
        "accepted_digest": _digest(accepted),
        "complete": not review["unread"],
        "unread": review["unread"],
        "ignored": review.get("ignored", []),
        "verdict": {
            "severity": names[verdict["sev"]],
            "counts": {name: int(vcounts.get(emoji, 0)) for emoji, name in names.items()},
        },
    }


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
                "tables": sorted({t.split(":")[0] for t in items(ep, "e3_db_tables")}),
                "entry": c.get("entry", "http"), "triggered_by": c.get("triggered_by", []),
                "investigate": investigate, "unknowns": unknowns(ep), "graph": graph}
    return {"title": meta["title"], "base": meta["base"], "head": meta["head"],
            "shortstat": meta["shortstat"], "summary": meta.get("summary", ""), "unread": meta.get("unread", []),
            "ignored": meta.get("ignored", []),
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
    tok = ghauth.github_token()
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
                           capture_output=True, text=True, encoding="utf-8", check=False)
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
    # review what the PR adds: a two-dot diff from the base tip shows the base's newer commits reversed
    try:
        cmp = _github_json(f"https://api.github.com/repos/{owner}/{repo}/compare/{base_sha}...{head_sha}")
        base_sha = (cmp.get("merge_base_commit") or {}).get("sha") or base_sha
    except Exception as exc:
        print(f"warning: could not read PR {n}'s merge-base ({exc}); reviewing from the base tip", file=sys.stderr)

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
    from lenscheck.review import guards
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
               crossrepo=None, runtime=None, accepted=None, report_url=None, mode=None, worktree=None,
               verify_worktree=False):
    """Full review pipeline as a function (used by the CLI and the web service).

    `repo` may be a local path or a git URL (cloned/cached automatically). `pr` reviews a real
    GitHub pull request by number; `commit` reviews a single commit (its diff vs its parent).
    `crossrepo` = local paths of other repos to check the change's reach into (see crossrepo_impact).
    `runtime` = a JSON file of runtime observations (lenscheck-contract record output, or route-keyed).
    `report_url` = where the comment's "Full report" link points (default: LENSCHECK_REPORT_URL).
    `mode` = strict | balanced | quiet (see MODES; default: LENSCHECK_MODE, else balanced).
    `worktree` = a label for the working tree: compare `base` (default HEAD) with the files on disk.
    """
    from lenscheck.review.report import (render, render_comment, render_egress_section,   # lazy: report
                                       render_intent_section, comment_items, verdict)   # imports this module
    if worktree and (pr or commit or merge):
        raise RuntimeError("a working-tree review compares one base with the files on disk")
    url = repo
    repo = ensure_local(repo, update=not pr)
    title, body, auto = None, "", None                # body: PR description (GitHub PRs only)
    if worktree:
        b = sh("git", "-C", repo, "rev-parse", "--short", base or "HEAD", check=True)
        h = worktree
        title = f"Working tree vs {b}"
    else:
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
    if worktree:
        root = tempfile.mkdtemp()
        tb, th = os.path.join(root, "a"), os.path.join(root, "b")
        os.makedirs(tb)
        os.makedirs(th)
        try:
            export(repo, b, tb)
            captured = worktree_snapshot(repo, th)
            untracked = captured.untracked
            if verify_worktree:
                h = captured.sha
            raw = _dir_diff(root)
            shortstat = _dir_diff(root, "--shortstat")
            changed = parse_changed_lines(raw)
            if raw:
                config = load_config(tb)
                config_changed = config != load_config(th)
                base_index, head_index = RepoIndex(tb, config=config), RepoIndex(th, config=config)
                unread = sorted(set(head_index.skipped) & set(changed))
                base_eps = analyze_repo(tb, index=base_index)
                head_eps = analyze_repo(th, index=head_index)
                ignored = sorted((base_index.ignored | head_index.ignored) & set(changed))
                guard_findings = _guard_findings(base_eps, head_eps, base_index, head_index, set(changed))
            else:
                base_eps = head_eps = []
                guard_findings = []
                unread = ignored = []
                config = None
                config_changed = False
            names = sorted({line[6:] for line in raw.splitlines()
                            if line.startswith(("--- a/", "+++ b/"))})
            names = [p for p in names if deps_mod.is_manifest(p)]
            deps_findings = _dep_findings(names,
                                          lambda p: _read_text(os.path.join(tb, p)),
                                          lambda p: _read_text(os.path.join(th, p))) if names else []
            skipped = sorted(p for p in untracked if not p.endswith(".py")
                             or any(part in SKIP_DIRS for part in p.split("/")[:-1])
                             or not os.path.exists(os.path.join(th, p)))
        finally:
            shutil.rmtree(root, ignore_errors=True)
    else:
        shortstat = sh("git", "-C", repo, "diff", "--shortstat", b, h)
        changed = changed_lines(repo, b, h)              # head-side lines a PR comment can anchor to
        tb, th = tempfile.mkdtemp(), tempfile.mkdtemp()
        try:
            export(repo, b, tb)
            export(repo, h, th)
            # the base's config reads both sides: a PR cannot change what counts as a login for its own review
            config = load_config(tb)
            config_changed = config != load_config(th)
            base_index, head_index = RepoIndex(tb, config=config), RepoIndex(th, config=config)
            unread = sorted(set(head_index.skipped) & set(changed))      # changed files this Python can't parse
            base_eps = analyze_repo(tb, index=base_index)
            head_eps = analyze_repo(th, index=head_index)
            # changed files the base config's ignore_paths kept out: their changes are not reviewed, and the review says so
            ignored = sorted((base_index.ignored | head_index.ignored) & set(changed))
            guard_findings = _guard_findings(base_eps, head_eps, base_index, head_index, set(changed))
        finally:
            shutil.rmtree(tb, ignore_errors=True)
            shutil.rmtree(th, ignore_errors=True)
    findings, inv_section = [], ""
    if invariants_path and not (worktree and not raw):      # a clean working tree was not analyzed
        findings = enforce_mod.enforce(json.load(open(invariants_path, encoding="utf-8")), base_eps, head_eps,
                                       accepted=accepted)
        inv_section = enforce_mod.render_section(findings)
    mode = resolve_mode(mode)
    changes = diff(base_eps, head_eps, mode)
    contradictions = intent_contradictions(title, changes, findings, body=body)
    if not worktree:
        deps_findings = dependency_findings(repo, b, h)
    egress_groups = shared_external_destinations(head_eps)
    changed_routes = {c["route"] for c in changes}
    order = {CRIT: 0, HIGH: 1, MED: 2, LOW: 3}
    ranked = [c["route"] for c in sorted(changes, key=lambda c: order.get(c["sev"], 9))]   # worst change first
    xrepo = crossrepo_impact(repo, None if worktree else h, crossrepo, changed, ranked) if crossrepo else None
    if xrepo:
        # one severity rule: another repo's endpoint is rated as the change that reaches it, never higher;
        # one reached from a changed file with no change row gets none (context, like the blast radius)
        sev_of = {}
        for c in changes:
            if order.get(c["sev"], 9) < order.get(sev_of.get(c["route"]), 9):
                sev_of[c["route"]] = c["sev"]
        for a in xrepo.get("affected") or []:
            a["sev"] = sev_of.get(a.get("seed"))
    rt = None
    if runtime:
        with open(runtime, encoding="utf-8") as f:
            obs = runtime_merge.load_observations(json.load(f))
        rt = {"observations": len(obs),
              "evidence": runtime_merge.evidence([to_dict(e) for e in head_eps], obs, routes=changed_routes)}
    meta = dict(crossrepo_section=xrepo_graph.render_markdown(xrepo),
                runtime_section=runtime_merge.render_section(rt["evidence"], rt["observations"]) if rt else "",title=title, base=b, head=h, shortstat=shortstat, inv_section=inv_section,
                intent_section=render_intent_section(contradictions), contradictions=contradictions,
                findings=findings, guards=guard_findings, unread=unread, ignored=ignored,
                deps_section=deps_mod.render_deps_section(deps_findings), dependencies=deps_findings,
                egress_section=render_egress_section(egress_groups, only_routes=changed_routes),
                egress=egress_payload(egress_groups, only_routes=changed_routes),
                summary=intent_summary(changes, findings), mode=mode, config_changed=config_changed)
    report = render(changes, meta)
    slug = _review_repo_slug(url)
    blob = (f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{slug}/blob/{h}/"
            if slug and not worktree else None)
    comment = render_comment(changes, meta, changed_lines=changed, blob=blob,
                             report_url=report_url or os.environ.get("LENSCHECK_REPORT_URL") or None,
                             full_report=report)
    review = build_review(changes, findings, meta, changed)
    if worktree:
        review["worktree"] = True
        if verify_worktree:
            review["outdated"] = captured.sha != worktree
            review.update(checked_out=captured.branch, commit_sha=captured.head)
        review["skipped"] = skipped
    review["guards"] = guard_findings
    review["mode"] = mode
    review["config_changed"] = config_changed
    review["verdict"] = verdict(*comment_items(changes, meta, changed, blob), unread=unread, ignored=ignored)   # the PR comment's headline
    if xrepo is not None:
        review["crossrepo_impact"] = xrepo
    if rt is not None:
        review["runtime"] = rt
    # the plain diff this review was computed from, so the UI can show it next to the findings
    if not worktree:
        raw = sh("git", "-C", repo, "diff", "--no-color", b, h)
    if len(raw) > 500_000:                       # keep the review JSON small for a huge branch
        raw = raw[:500_000] + "\n… diff truncated (too large to show here)"
    review["raw_diff"] = raw
    review["diff_lines"] = sum(1 for ln in raw.splitlines()
                               if ln[:1] in "+-" and not ln.startswith(("+++", "---")))
    return dict(review=review, report=report, comment=comment,
                findings=findings, changes=changes, n_base=len(base_eps), n_head=len(head_eps),
                auto_target=auto,
                evidence=review_evidence(review, repo=repo, base=b, head=h, pr=pr,
                                         worktree=bool(worktree), config=config, accepted=accepted))


def crossrepo_impact(repo, head, others, changed, changed_routes=()):
    """How far the change reaches into OTHER repos: analyze this repo at `head` alongside `others`, then
    walk the cross-repo graph (shared tables, HTTP calls, Celery tasks) from the endpoints declared in
    the changed files plus the routes the semantic diff flagged. `changed` is {file: lines}; `changed_routes`
    in priority order: when two changes reach the same endpoint at the same depth, the earlier one claims it."""
    from lenscheck.repo import crossrepo
    data = crossrepo.build([repo if head is None else f"{repo}@{head}"] + list(others))
    name = os.path.basename(os.path.abspath(repo))
    graph = xrepo_graph.build(data)
    rank = {}
    for i, r in enumerate(changed_routes):
        rank.setdefault(r, i)
    seed_ids = sorted(xrepo_graph.seeds(graph, name, set(changed), changed_routes),
                      key=lambda s: rank.get(graph["nodes"][s]["route"], len(rank)))
    imp = xrepo_graph.impact(graph, seed_ids)
    imp["repos_analyzed"] = data["repos"]
    imp["repo_meta"] = data.get("repo_meta", {})
    return imp


_LOCAL_SCRIPT = re.compile(r'<script src="([A-Za-z0-9_-]+\.js)"></script>')


def inline_scripts(html):
    """Swap each `<script src="x.js">` of a file in web/ (glossary, graph, …) for the file itself, so an
    exported .html opened from file:// (no server) still has them."""
    web = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")

    def one(m):
        try:
            js = open(os.path.join(web, m.group(1)), encoding="utf-8").read()
        except OSError:
            return m.group(0)
        return "<script>" + js.replace("</script", "<\\/script") + "</script>"
    return _LOCAL_SCRIPT.sub(one, html)


def write_html(review, path):
    tpl = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web", "viewer.template.html")
    html = open(tpl, encoding="utf-8").read().replace(
        "__REVIEW_DATA__", json.dumps(review, ensure_ascii=False))
    open(path, "w", encoding="utf-8").write(inline_scripts(html))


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
    ap.add_argument("--evidence", help="write ReviewEvidenceV1 JSON: what was reviewed, with which engine and settings")
    ap.add_argument("--crossrepo", nargs="+", metavar="PATH",
                    help="other local repos (sharing a database, or calling each other over HTTP/Celery) "
                         "to show how far this change reaches into them")
    ap.add_argument("--runtime", metavar="FILE",
                    help="runtime observations JSON: lenscheck-contract's record output "
                         "(guard.suggestions()) or route-keyed observations; confirms or adds edges")
    ap.add_argument("--fail-on", choices=["violation", "crit"], default=None,
                    help="exit non-zero on 🔴 invariant violations (violation) or any 🔴 (crit)")
    ap.add_argument("--mode", choices=MODES, default=None,
                    help="strict | balanced | quiet: how an unknown login is ranked and how much the PR comment "
                         "shows (default: the policy's mode, else LENSCHECK_MODE, else balanced)")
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
    accepted, mode = None, args.mode
    if args.policy:
        try:
            from lenscheck.rules import policy as policy_mod
            pol, _ = policy_mod.load(args.policy)
            accepted = policy_mod.accepted_for(pol, _review_repo_slug(repo))
            mode = mode or policy_mod.resolve(pol, _review_repo_slug(repo), None)["mode"]
        except Exception as e:
            print(f"warning: policy unreadable, nothing is accepted: {e}", file=sys.stderr)
    try:
        mode = resolve_mode(mode)
    except ValueError as e:                     # a bad LENSCHECK_MODE or policy mode
        ap.error(str(e))
    try:
        res = run_review(repo, base=args.base, head=args.head, merge=args.merge,
                         pr=args.pr, commit=args.commit, invariants_path=args.invariants,
                         crossrepo=args.crossrepo, runtime=args.runtime, accepted=accepted, mode=mode)
    except RuntimeError as e:
        sys.exit(f"lenscheck: {e}")
    review, report, findings, changes = res["review"], res["report"], res["findings"], res["changes"]
    if res.get("auto_target"):
        b, h = res["auto_target"]
        print(f"[auto-detected target: current branch vs. default — {h} vs. {b}]\n")
    open(args.out, "w", encoding="utf-8").write(report)
    print(report)
    if args.comment:
        open(args.comment, "w", encoding="utf-8").write(res["comment"])

    if args.json_out:
        json.dump(review, open(args.json_out, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    if args.html:
        write_html(review, args.html)
    if args.sarif:
        json.dump(build_sarif(review), open(args.sarif, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    if args.evidence:
        json.dump(res["evidence"], open(args.evidence, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    outs = ", ".join(x for x in [args.out, args.json_out, args.html, args.sarif, args.evidence] if x)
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
