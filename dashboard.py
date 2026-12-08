#!/usr/bin/env python3
"""lenscheck dashboard — the roll-up the dashboard page reads.

Analyzes 1..N local repos with the same engine as the reviewer and writes one `dashboard.json`, plus dated
trend snapshots. One repo groups by Django app; 2+ repos group by repo.

    lenscheck dashboard refresh [REPO ...] [--repos-file F] [--out DIR] [--name NAME] [--backfill N]
"""
import argparse
import datetime
import glob
import json
import os
import sys
from types import SimpleNamespace

import crossrepo
import digest
import enforce
import flow
import gitutil
import invariants
import map_repo
import provenance
from diff_pr import CRIT, HIGH, MED, LOW
from extractor import analyze_repo
from map_repo import SEV_ORDER

SCHEMA = 1
RISKY_LIMIT = 50
TREND_LIMIT = 90
SEV_KEY = {CRIT: "crit", HIGH: "high", MED: "med", LOW: "low"}


def default_out():
    """Where the dashboard's file lives: `$LENSCHECK_DASHBOARD_DIR`, else `~/.cache/lenscheck/dashboard`."""
    return os.environ.get("LENSCHECK_DASHBOARD_DIR") or os.path.expanduser("~/.cache/lenscheck/dashboard")


def _write_json(path, data):
    """Write atomically (tmp + replace) — the dashboard may read while we write."""
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _counts(recs):
    """Severity counts over endpoint records (slim `crit`/emoji `🔴` both accepted)."""
    c = {"crit": 0, "high": 0, "med": 0, "low": 0}
    for r in recs:
        sev = SEV_KEY.get(r.get("sev"), r.get("sev"))
        if sev in c:
            c[sev] += 1
    c["total"] = len(recs)
    return c


def _invariants(path, eps):
    """Current-status enforcement of a confirmed corpus — base == head == today."""
    p = os.path.join(path, ".lenscheck", "invariants.json")
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as f:
        corpus = json.load(f)
    findings = enforce.enforce(corpus, eps, eps)
    return {
        "path": ".lenscheck/invariants.json",
        "rules": len(corpus),
        "confirmed": sum(1 for r in corpus if r.get("confirmed")),
        "findings": [{"stmt": f["stmt"], "kind": f["kind"], "detail": f["detail"],
                      "count": len(f.get("rows") or f.get("locs") or [])} for f in findings],
    }


def repo_summary(name, path):
    """One repo → its dashboard entry, the analysis endpoints (egress) and slim records (pii)."""
    eps = analyze_repo(path)
    m = map_repo.build_map(path, eps=eps)

    recs, risky_pairs, apps = [], [], []
    for a in m["apps"]:
        app_recs = []
        for r in a["endpoints"]:
            slim = {"app": a["app"], "route": r["route"], "handler": r["handler"],
                    "auth": r["auth"], "sev": SEV_KEY[r["sev"]], "why": r["why"],
                    "tags": r["tags"], "loc": r["loc"], "kind": r["kind"], "methods": r["methods"]}
            recs.append(slim)
            app_recs.append(slim)
            if r["sev"] in (CRIT, HIGH):
                risky_pairs.append((r["sev"], slim))
        apps.append({"app": a["app"], "total": len(app_recs), "counts": _counts(app_recs),
                     "open_writes": sum(1 for r in app_recs if "open" in r["tags"] and "write" in r["tags"]),
                     "pii_count": sum(1 for r in app_recs if "pii" in r["tags"])})
    risky_pairs.sort(key=lambda p: (SEV_ORDER[p[0]], p[1]["route"]))
    risky = [slim for _, slim in risky_pairs]

    meta = crossrepo._repo_meta(path)
    rec = {
        "name": name,
        "path": os.path.abspath(path),
        "commit": meta["commit"],
        "dirty": meta["dirty"],
        "total": m["total"],
        "kinds": m["kinds"],
        "counts": _counts(recs),
        "open_writes": sum(1 for r in recs if "open" in r["tags"] and "write" in r["tags"]),
        "pii_count": sum(1 for r in recs if "pii" in r["tags"]),
        "apps": apps,
        "risky": risky[:RISKY_LIMIT],
        "risky_total": len(risky),
        "egress_count": len({d for e in eps for d in invariants.ext_dests(e)}),
        "invariants": _invariants(path, eps),
        "error": None,
    }
    return rec, eps, recs


def tables_by_app(path, eps):
    """1-repo mode: shared tables by Django app (the app is the unit). Shared first, then by name."""
    prov = provenance.build(path, eps=eps)
    apps = map_repo.resolve_apps(path)
    tables = []
    for tbl, rec in prov["tables"].items():
        if tbl == "<unresolved>":
            continue
        writers = sorted({map_repo.app_of(SimpleNamespace(file=e["loc"].rpartition(":")[0]), apps)
                          for e in rec.get("written_by", [])})
        readers = sorted({map_repo.app_of(SimpleNamespace(file=e["loc"].rpartition(":")[0]), apps)
                          for e in rec.get("read_by", [])})
        units = sorted(set(writers) | set(readers))
        kind = ("multi_writer" if len(writers) >= 2
                else "producer_consumer" if len(writers) == 1 else "read_only")
        tables.append({"table": tbl, "units": units, "writers": writers, "readers": readers,
                       "kind": kind, "shared": len(units) >= 2})
    tables.sort(key=lambda t: (not t["shared"], t["table"]))
    return tables


def tables_by_repo(paths):
    """2+ repos: shared tables across repos (the repo is the unit), plus cross-service links."""
    x = crossrepo.build(paths)
    tables = [{"table": s["table"], "units": s["repos"], "writers": s["writers"],
               "readers": s["readers"], "kind": s["kind"], "shared": True}
              for s in x["shared_tables"]]
    return tables, x["api_links"], x["task_links"]


def snapshot_counts(path, ref):
    """Severity counts at a git ref — the trend's one data point."""
    m = map_repo.build_map(path, ref=ref)
    return _counts([e for a in m["apps"] for e in a["endpoints"]])


def backfill(repos, out, weeks, today):
    """Fill past weekly trend points from git history; disk cache means a point is never recomputed."""
    written, memo = 0, {}
    for k in range(1, weeks + 1):
        d = today - datetime.timedelta(days=7 * k)
        path = os.path.join(out, "snapshots", d.isoformat() + ".json")
        try:
            with open(path, encoding="utf-8") as f:
                snap = json.load(f)
        except (OSError, ValueError):
            snap = {"date": d.isoformat(), "repos": {}}
        changed = False
        for name, repo_path in repos:
            if name in snap["repos"]:
                continue
            sha = gitutil.sh("git", "-C", repo_path, "rev-list", "-1", "--first-parent",
                             f"--before={d.isoformat()}T23:59:59", "HEAD")
            if not sha:
                continue
            if sha not in memo:
                memo[sha] = snapshot_counts(repo_path, sha)
            snap["repos"][name] = {**memo[sha], "commit": sha}
            changed = True
        if changed:
            _write_json(path, snap)
            written += 1
    return written


def load_trend(out):
    """The last TREND_LIMIT dated snapshots, each with its per-key totals."""
    files = sorted(glob.glob(os.path.join(out, "snapshots", "*.json")))[-TREND_LIMIT:]
    trend = []
    for fp in files:
        with open(fp, encoding="utf-8") as f:
            snap = json.load(f)
        snap["totals"] = {k: sum(p.get(k, 0) for p in snap.get("repos", {}).values())
                          for k in ("crit", "high", "med", "low", "total")}
        trend.append(snap)
    return trend


# shortcut: local paths only (clone first); git URLs need name mapping for crossrepo, add when a user asks
def refresh(specs, out, name=None, backfill_weeks=0, today=None):
    """Analyze the specs and write `dashboard.json` (plus today's snapshot / backfill) atomically."""
    today = today or datetime.date.today()
    names = [os.path.basename(os.path.abspath(p)) for p in specs]
    seen = set()
    for n in names:
        if n in seen:
            raise ValueError(f"duplicate repo name: {n!r} — analyze it once or rename the folder")
        seen.add(n)

    repos, ok_eps = [], []
    for spec, rname in zip(specs, names):
        path = os.path.abspath(spec)
        if not os.path.isdir(path):
            repos.append({"name": rname, "path": path, "error": "not a directory"})
            continue
        try:
            rec, eps, recs = repo_summary(rname, spec)
        except Exception as e:                       # one bad repo never kills the run
            repos.append({"name": rname, "path": path, "error": f"{type(e).__name__}: {e}"})
            continue
        repos.append(rec)
        ok_eps.append((rec, eps, recs))

    ok = [r for r in repos if not r.get("error")]
    unit = "repo" if len(ok) >= 2 else "app"

    flows, journeys = [], []
    for rec in ok:
        jdir = os.path.join(rec["path"], ".lenscheck", "journeys")
        try:
            cat = flow.catalog(rec["path"], journeys_dir=jdir if os.path.isdir(jdir) else None)
        except Exception as e:                    # the catalog is extra; never lose the repo's numbers over it
            rec["flows_error"] = f"{type(e).__name__}: {e}"
            continue
        for a in cat["apps"]:
            for e in a["entries"]:
                flows.append({"repo": rec["name"], "app": a["app"],
                              **{k: e[k] for k in ("kind", "route", "full_route", "handler",
                                                   "methods", "summary", "writes", "reads", "loc")}})
        journeys.extend({"repo": rec["name"], **j} for j in cat["journeys"])

    if not ok:
        tables, api_links, task_links = [], [], []
    elif len(ok) == 1:
        tables = tables_by_app(ok[0]["path"], ok_eps[0][1])
        api_links, task_links = [], []
    else:
        tables, api_links, task_links = tables_by_repo([r["path"] for r in ok])

    # merge, don't overwrite: a repo that failed this run keeps today's earlier point (no fake dip)
    snap_path = os.path.join(out, "snapshots", today.isoformat() + ".json")
    try:
        with open(snap_path, encoding="utf-8") as f:
            snap = json.load(f)
    except (OSError, ValueError):
        snap = {"date": today.isoformat(), "repos": {}}
    snap["repos"].update({r["name"]: {**r["counts"], "commit": r["commit"]} for r in ok})
    if ok:
        _write_json(snap_path, snap)
    if backfill_weeks:
        backfill([(r["name"], r["path"]) for r in ok], out, backfill_weeks, today)

    dests = {}
    for rec, eps, _ in ok_eps:
        for e in eps:
            for d in invariants.ext_dests(e):
                dests.setdefault(d, set()).add(rec["name"])
    egress = [{"dest": d, "repos": sorted(v)} for d, v in sorted(dests.items())]
    pii = [{"repo": rec["name"], **r} for rec, _, recs in ok_eps for r in recs if "pii" in r["tags"]]

    def total(key):
        return sum(r["counts"][key] for r in ok)

    data = {
        "schema": SCHEMA,
        "generated_by": "lenscheck dashboard",
        "generated_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tool_version": crossrepo._tool_version(),
        "name": name or (ok[0]["name"] if len(ok) == 1 else None) or "org",
        "unit": unit,
        "totals": {"repos": len(ok), "endpoints": sum(r["total"] for r in ok),
                   "crit": total("crit"), "high": total("high"), "med": total("med"),
                   "low": total("low"), "open_writes": sum(r["open_writes"] for r in ok),
                   "pii": sum(r["pii_count"] for r in ok)},
        "repos": repos,
        "tables": tables,
        "api_links": api_links,
        "task_links": task_links,
        "egress": egress,
        "pii": pii,
        "flows": flows,
        "journeys": journeys,
        "trend": load_trend(out),
    }
    _write_json(os.path.join(out, "dashboard.json"), data)
    return data


def main(argv=None):
    ap = argparse.ArgumentParser(prog="lenscheck dashboard",
                                 description="Org-wide roll-up for the dashboard.")
    sub = ap.add_subparsers(dest="command", required=True)
    r = sub.add_parser("refresh", help="analyze repos and write dashboard.json")
    r.add_argument("repos", nargs="*", help="local repo paths (default: .)")
    r.add_argument("--repos-file", help="file of repo paths, one per line")
    r.add_argument("--out", default=default_out(), help="output directory")
    r.add_argument("--name", help="org name (default: a single repo's name, else 'org')")
    r.add_argument("--backfill", type=int, default=0,
                   help="weeks of git history to backfill the trend with")
    args = ap.parse_args(argv)

    specs = list(args.repos)
    if args.repos_file:
        specs += digest._read_repo_list(args.repos_file)
    if not specs:
        specs = ["."]

    try:
        data = refresh(specs, args.out, name=args.name, backfill_weeks=args.backfill)
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 2

    ok = [r for r in data["repos"] if not r.get("error")]
    failed = [r for r in data["repos"] if r.get("error")]
    t = data["totals"]
    print(f"✓ dashboard.json: {len(ok)} repos ({len(failed)} failed) · {t['endpoints']} endpoints · "
          f"🔴{t['crit']} 🟠{t['high']} → {os.path.join(args.out, 'dashboard.json')}")
    for repo in failed:
        print(f"  ✗ {repo['name']}: {repo['error']}", file=sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
