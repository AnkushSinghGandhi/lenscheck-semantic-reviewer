#!/usr/bin/env python3
"""lenscheck map — the whole-repo view.

The PR reviewer answers "what *changed*". This answers "what *is* here": every endpoint in the repo,
grouped by Django app, ranked worst-first, with the same 7-edge facts and flow graph. Same engine as
the diff — just with the comparison turned off. Reductive by default: lead with the risky ones.

    python3 map_repo.py <repo-or-url> [--risky] [--app NAME] [--json out.json] [--out map.md]
"""
import argparse
import ast
import json
import os
import tempfile

from lenscheck.rules import invariants as inv_mod
from lenscheck.engine import incremental
from lenscheck.engine.analyzer import RepoIndex, analyze_repo
from lenscheck.review.diff import (endpoint_risk, resolve_mode, auth_str, items, ops_of, is_open, unknowns, build_graph,
                     task_enqueues, inline_scripts, CRIT, HIGH, MED, LOW)
from lenscheck.gitutil import ensure_local, export

SEV_ORDER = {CRIT: 0, HIGH: 1, MED: 2, LOW: 3}


def _clean_why(w):
    """The shared risk `why` is phrased for a *new* endpoint (the diff). Re-phrase it for the map,
    where every endpoint already exists."""
    return (w.replace("new endpoint — ", "")
             .replace("new *unauthenticated* endpoint performs", "unauthenticated — performs")
             .replace("new endpoint ", "")
             .replace("new read-only endpoint", "read-only")
             .replace("new ", ""))


_APP_SKIP = {".git", "node_modules", "__pycache__", ".venv", "venv", "migrations", "static",
             "media", "tests", "test"}


def resolve_apps(root):
    """Map the repo's real Django apps to their directories: `{reldir: label}`.

    Primary signal is **INSTALLED_APPS** in any `settings*.py` (local entries only — django.* and
    third-party are dropped because their module path isn't a directory in the repo). Anything with
    an `apps.py` (an AppConfig package) is folded in as a fallback, so apps missing from a
    dynamically-built INSTALLED_APPS are still found. One pass over the tree."""
    installed, apps_py = {}, {}
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in _APP_SKIP]
        if "apps.py" in files:
            apps_py[os.path.relpath(dirpath, root).replace(os.sep, "/")] = os.path.basename(dirpath)
        for fn in files:
            if not (fn.endswith(".py") and "settings" in fn):
                continue
            try:
                tree = ast.parse(open(os.path.join(dirpath, fn), encoding="utf-8").read())
            except (OSError, SyntaxError):
                continue
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Assign)
                        and any(getattr(t, "id", None) == "INSTALLED_APPS" for t in node.targets)):
                    continue
                for elt in getattr(node.value, "elts", []):
                    v = getattr(elt, "value", None)
                    if not isinstance(v, str):
                        continue
                    mod = v[:v.rindex(".apps.")] if (".apps." in v and v.endswith("Config")) else v
                    reldir = mod.replace(".", "/")
                    if os.path.isdir(os.path.join(root, reldir)):     # a local app, not a library
                        installed[reldir] = reldir.split("/")[-1]
    apps = dict(apps_py)
    apps.update(installed)                                            # INSTALLED_APPS labels win
    return apps


def app_of(ep, apps):
    """Which app an endpoint belongs to — the longest app directory that prefixes its file path.
    Falls back to the top path segment (minus an `apps/`|`src/` wrapper) when nothing matches."""
    f = ep.file or ""
    best = None
    for reldir, label in apps.items():
        if reldir != "." and (f == reldir or f.startswith(reldir + "/")):
            if best is None or len(reldir) > len(best[0]):
                best = (reldir, label)
    if best:
        return best[1]
    parts = [p for p in f.split("/") if p]
    if parts and parts[0] in ("apps", "src") and len(parts) > 1:
        parts = parts[1:]
    return parts[0] if len(parts) > 1 else "(root)"


def tags(ep):
    """Short behavioural tags for the whole-repo list (what the endpoint touches)."""
    o = ops_of(ep)
    t = []
    if is_open(ep):
        t.append("open")
    for k in ("read", "write", "external", "async", "cache"):
        if o.get(k):
            t.append(k)
    if items(ep, "e6_pii"):
        t.append("pii")
    return t


def seed_corpus(eps):
    """A starter invariant corpus from the *current* code — the map's tie into the moat. Runs the
    same evaluators as `lenscheck invariants`, but on this one snapshot, and freezes today's
    violations as `baseline_exceptions` (the ratchet: enforcement then only fires on a *new* break).
    `confirmed:false` — a human confirms the real rules. Same shape as the reviewer's `--invariants`."""
    cands = []
    for ev in inv_mod.RATIO_EVALS:
        for cid, (total, ok, exc) in ev(eps).items():
            if total == 0:
                continue
            if cid in inv_mod.STATEMENTS:
                stmt, sev, scope = inv_mod.STATEMENTS[cid]
            elif cid.startswith("auth-group:"):
                grp = cid.split(":", 1)[1]
                stmt, sev, scope = f"All endpoints under {grp} require authentication", "high", grp
            else:
                stmt, sev, scope = cid, "medium", "—"
            cands.append(inv_mod.Candidate(cid, stmt, "near-miss" if exc else "universal",
                                           sev, scope, total, ok, exc, [], {}))
    dests = sorted({d for e in eps for d in inv_mod.ext_dests(e)})
    if dests:
        cands.append(inv_mod.Candidate(
            "external-egress-allowlist",
            f"External/PII egress limited to {len(dests)} known destinations",
            "boundary", "critical", "all outbound calls", len(dests), len(dests), [], [],
            {"destinations": dests}))
    return inv_mod.corpus(cands)


def build_map(repo, risky=False, app=None, ref=None, eps=None, mode="balanced", reuse=False, cache=None):
    """Analyze the whole repo → apps, each with its endpoints ranked worst-first + a risk rollup.
    `ref` (a branch / sha) maps a read-only `git archive` snapshot — the working tree is untouched.
    `eps` reuses an existing analysis instead of re-extracting."""
    local = ensure_local(repo)
    if ref:
        with tempfile.TemporaryDirectory(prefix="lc_map_") as snap:
            export(local, ref, snap)
            out = build_map(snap, risky=risky, app=app, mode=mode)
        out.update(repo=repo, ref=ref)
        return out
    apps_index = resolve_apps(local)
    load_why = None
    if eps is None:
        if reuse:
            # one absolute root: every recorded file and every later hash is relative to it, whatever the caller passed
            index = RepoIndex(os.path.abspath(local), record=True)
            index.cache_id = os.path.abspath(cache) if cache else None   # a copy of the checkout keeps its snapshot
            load_why = incremental.load(index)
            eps = analyze_repo(local, index=index)
            incremental.save(index)
        else:
            index = RepoIndex(local)
            eps = analyze_repo(local, index=index)
    else:
        index = None
    enqueues = task_enqueues(eps)       # the blast radius doesn't stop at the async boundary
    buckets = {}
    for ep in eps:
        sev, why = endpoint_risk(ep, mode)
        if risky and sev not in (CRIT, HIGH):
            continue
        rec = {"route": ep.route, "handler": ep.handler, "auth": auth_str(ep), "sev": sev,
               "why": _clean_why(why), "tags": tags(ep), "loc": f"{ep.file}:{ep.line}",
               "unknowns": unknowns(ep), "graph": build_graph(ep),
               "kind": ep.kind, "methods": ep.methods, "enqueues": enqueues.get(ep.route, [])}
        buckets.setdefault(app_of(ep, apps_index), []).append(rec)

    apps = []
    for name, recs in buckets.items():
        if app and name != app:
            continue
        recs.sort(key=lambda r: (SEV_ORDER[r["sev"]], r["route"]))
        counts = {s: sum(1 for r in recs if r["sev"] == s) for s in (CRIT, HIGH, MED, LOW)}
        apps.append({"app": name, "endpoints": recs, "counts": counts, "worst": recs[0]["sev"]})
    apps.sort(key=lambda a: (SEV_ORDER[a["worst"]], -len(a["endpoints"]), a["app"]))
    kinds = {}
    for ep in eps:
        kinds[ep.kind] = kinds.get(ep.kind, 0) + 1
    out = {"repo": repo, "total": len(eps), "shown": sum(len(a["endpoints"]) for a in apps),
           "apps": apps, "seed": seed_corpus(eps), "kinds": kinds,
           "unread": index.skipped if index is not None else [],    # files this Python could not parse
           "ignored": sorted(index.ignored) if index is not None else []}    # files the config keeps out
    if load_why is not None:
        reused = sum(1 for ep in eps if getattr(ep, "lc_reused", False))
        out["run"] = {"type": "incremental" if reused else "full", "reused": reused,
                      "total": len(eps), "why": load_why or ("" if reused else "no reusable entries")}
    return out


def _counts_str(c):
    return "  ".join(f"{s}{c[s]}" for s in (CRIT, HIGH, MED, LOW) if c[s])


def render_md(m):
    L = [f"# Backend map — {m['repo']}", ""]
    total_risky = sum(a["counts"][CRIT] + a["counts"][HIGH] for a in m["apps"])
    L.append(f"**{m['shown']} endpoints** across **{len(m['apps'])} apps** · "
             f"**{total_risky}** worth a look ({CRIT}+{HIGH}). Ranked worst-first.\n")
    for a in m["apps"]:
        L.append(f"## {a['worst']} `{a['app']}` — {len(a['endpoints'])} endpoints  ({_counts_str(a['counts'])})")
        L.append("")
        L.append("| | route | auth | touches | why |")
        L.append("|--|-------|------|---------|-----|")
        for r in a["endpoints"]:
            L.append(f"| {r['sev']} | `{r['route']}` | {r['auth']} | {' · '.join(r['tags']) or '—'} | "
                     f"{r['why'] if r['sev'] in (CRIT, HIGH) else ''} |")
        L.append("")
    return "\n".join(L)


def write_html(m, path):
    """A self-contained, shareable map — the interactive `web/map.html`, with the data baked in so it
    opens from a file:// with no server (same trick as `review --html`)."""
    tpl_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web", "map.html")
    tpl = open(tpl_path, encoding="utf-8").read()
    inject = "<script>window.__MAP_EMBEDDED__=" + json.dumps(m, ensure_ascii=False) + ";</script>\n"
    html = tpl.replace("<script>", inject + "<script>", 1)   # runs before the page's own script
    with open(path, "w", encoding="utf-8") as f:
        f.write(inline_scripts(html))


def main():
    ap = argparse.ArgumentParser(prog="lenscheck map",
                                 description="Whole-repo endpoint map, grouped by app, worst-first.")
    ap.add_argument("repo", nargs="?", default=".", help="local path or git URL")
    ap.add_argument("--risky", action="store_true", help="only 🔴/🟠 endpoints (the security view)")
    ap.add_argument("--app", help="only this app")
    ap.add_argument("--json", dest="json_out", help="write the full map (with graphs) as JSON")
    ap.add_argument("--html", dest="html_out", help="write a self-contained interactive HTML report")
    ap.add_argument("--seed", dest="seed_out", help="write a starter invariant corpus for --invariants")
    ap.add_argument("--out", help="write the Markdown map to a file (else prints)")
    ap.add_argument("--mode", choices=["strict", "balanced", "quiet"], default=None,
                    help="how an unknown login is ranked: strict = 🔴 (default: LENSCHECK_MODE, else balanced)")
    args = ap.parse_args()

    try:
        mode = resolve_mode(args.mode)
    except ValueError as e:
        ap.error(str(e))
    m = build_map(args.repo, risky=args.risky, app=args.app, mode=mode)
    wrote_any = False
    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as f:
            json.dump(m, f, ensure_ascii=False, indent=2)
        print(f"wrote {args.json_out}: {m['shown']} endpoints, {len(m['apps'])} apps")
        wrote_any = True
    if args.html_out:
        write_html(m, args.html_out)
        print(f"wrote {args.html_out}: open it in a browser — no server needed")
        wrote_any = True
    if args.seed_out:
        with open(args.seed_out, "w", encoding="utf-8") as f:
            json.dump(m["seed"], f, ensure_ascii=False, indent=2)
        print(f"wrote {args.seed_out}: {len(m['seed'])} candidate invariants — confirm the real ones, "
              f"then enforce with `lenscheck review --invariants {args.seed_out}`")
        wrote_any = True
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(render_md(m))
        print(f"wrote {args.out}")
        wrote_any = True
    if not wrote_any:
        print(render_md(m))


if __name__ == "__main__":
    main()
