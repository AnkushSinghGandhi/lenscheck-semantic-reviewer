#!/usr/bin/env python3
"""lenscheck dashboard — the roll-up the dashboard page reads.

Analyzes 1..N local repos with the same engine as the reviewer and writes one `dashboard.json`, plus dated
trend snapshots. One repo groups by Django app; 2+ repos group by repo.

    lenscheck dashboard refresh [REPO ...] [--repos-file F] [--out DIR] [--name NAME] [--backfill N]
    lenscheck dashboard digest [--out DIR] [--slack URL] [--url URL]
    lenscheck dashboard poll [REPO ...] [--repos-file F] [--out DIR] [--fail-on M] [--dry-run]
"""
import argparse
import base64
import contextlib
import datetime
import functools
import glob
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.parse
from types import SimpleNamespace

try:
    import fcntl
except ImportError:          # Windows: no cross-process lock, one refresher at a time is on you
    fcntl = None
try:
    import msvcrt
except ImportError:
    msvcrt = None

from lenscheck.repo import crossrepo
from lenscheck.server import digest
from lenscheck.rules import enforce
from lenscheck.repo import flow
from lenscheck import gitutil
from lenscheck import ghauth
from lenscheck.rules import invariants
from lenscheck.repo import map as map_repo
from lenscheck.rules import policy as policy_mod
from lenscheck.repo import provenance
from lenscheck.review import post as post_review
from lenscheck.review.diff import CRIT, HIGH, MED, LOW, resolve_mode, severity_mode
from lenscheck.engine import analyze_repo
from lenscheck.engine.analyzer import CONFIG_PATH, check_config
from lenscheck.repo.map import SEV_ORDER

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


def _invariants(path, eps, accepted=None):
    """Current-status enforcement of a confirmed corpus — base == head == today."""
    p = os.path.join(path, ".lenscheck", "invariants.json")
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as f:
        corpus = json.load(f)
    findings = enforce.enforce(corpus, eps, eps, accepted=accepted)
    return {
        "path": ".lenscheck/invariants.json",
        "rules": len(corpus),
        "confirmed": sum(1 for r in corpus if r.get("confirmed")),
        # Keep every route in the snapshot. The dashboard API pages them after applying viewer permissions.
        "findings": [{"id": f.get("id"), "stmt": f["stmt"], "kind": f["kind"], "detail": f["detail"],
                      "count": len(f.get("rows") or f.get("locs") or []),
                      "routes": [{"route": route, "why": why, "loc": loc}
                                 for route, why, loc in (f.get("rows") or [])]}
                     for f in findings],
    }


def _repo_config(path):
    """The repo's `.lenscheck/config.json` for the Settings page: {"config": what the engine reads} or {"error": why
    the engine ignores it, "text": the file, to fix}; None when there is none."""
    p = os.path.join(path, CONFIG_PATH)
    if not os.path.isfile(p):
        return None
    text = ""
    try:
        with open(p, encoding="utf-8") as f:
            text = f.read()
        return {"config": check_config(json.loads(text))}
    except (OSError, ValueError) as e:
        return {"error": str(e), "text": text[:20000]}


def _accepted_rule(slim):
    """Which invariant's accepted entry can cover this endpoint, if any."""
    tags = slim["tags"]
    if "open" in tags and "write" in tags:
        return "auth-before-write"
    if "open" in tags and "pii" in tags:
        return "pii-egress-authed"
    return None


def _is_accepted_write(slim):
    return (slim.get("accepted") or {}).get("rule") == "auth-before-write"


def repo_summary(name, path, accepted=None, mode="balanced"):
    """One repo → its dashboard entry, the analysis endpoints (egress) and slim records (pii)."""
    acc = accepted or {}
    eps = analyze_repo(path)
    m = map_repo.build_map(path, eps=eps, mode=mode)

    recs, risky_pairs, apps = [], [], []
    for a in m["apps"]:
        app_recs = []
        for r in a["endpoints"]:
            slim = {"app": a["app"], "route": r["route"], "handler": r["handler"],
                    "auth": r["auth"], "sev": SEV_KEY[r["sev"]], "why": r["why"],
                    "tags": r["tags"], "loc": r["loc"], "kind": r["kind"], "methods": r["methods"]}
            rule = _accepted_rule(slim)
            entry = acc.get((rule, slim["route"])) if rule else None
            if entry is not None:
                slim["accepted"] = {"rule": rule, "reason": entry.get("reason"),
                                    "by": entry.get("by"), "until": entry.get("until")}
            recs.append(slim)
            app_recs.append(slim)
            if r["sev"] in (CRIT, HIGH):
                risky_pairs.append((r["sev"], slim))
        apps.append({"app": a["app"], "total": len(app_recs), "counts": _counts(app_recs),
                     "open_writes": sum(1 for r in app_recs if "open" in r["tags"] and "write" in r["tags"]
                                        and not _is_accepted_write(r)),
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
        "open_writes": sum(1 for r in recs if "open" in r["tags"] and "write" in r["tags"]
                           and not _is_accepted_write(r)),
        "accepted_count": sum(1 for r in recs if "accepted" in r),
        "pii_count": sum(1 for r in recs if "pii" in r["tags"]),
        "apps": apps,
        "risky": risky[:RISKY_LIMIT],
        "risky_total": len(risky),
        "egress_count": len({d for e in eps for d in invariants.ext_dests(e)}),
        "invariants": _invariants(path, eps, acc),
        "config": _repo_config(path),
        "mode": mode,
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


def snapshot_counts(path, ref, mode="balanced"):
    """Severity counts at a git ref — the trend's one data point."""
    m = map_repo.build_map(path, ref=ref, mode=mode)
    return _counts([e for a in m["apps"] for e in a["endpoints"]])


def backfill(repos, out, weeks, today, modes=None):
    """Fill past weekly trend points from git history; disk cache means a point is never recomputed, unless it was
    counted in another severity mode than the repo's (`modes`: name → mode) now."""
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
            mode = (modes or {}).get(name) or "balanced"
            if name in snap["repos"] and severity_mode(snap["repos"][name].get("mode")) == severity_mode(mode):
                continue
            sha = gitutil.sh("git", "-C", repo_path, "rev-list", "-1", "--first-parent",
                             f"--before={d.isoformat()}T23:59:59", "HEAD")
            if not sha:
                continue
            if (sha, mode) not in memo:
                memo[(sha, mode)] = snapshot_counts(repo_path, sha, mode)
            snap["repos"][name] = {**memo[(sha, mode)], "commit": sha, "mode": severity_mode(mode)}
            changed = True
        if changed:
            _write_json(path, snap)
            written += 1
    return written


def load_trend(out):
    """The last TREND_LIMIT dated snapshots, each with its per-key totals. A repo's points counted in another severity
    mode than its latest are left out, so switching to strict restarts its line instead of showing a fake jump."""
    files = sorted(glob.glob(os.path.join(out, "snapshots", "*.json")))[-TREND_LIMIT:]
    snaps = []
    for fp in files:
        with open(fp, encoding="utf-8") as f:
            snaps.append(json.load(f))
    latest = {}
    for snap in snaps:
        for name, p in snap.get("repos", {}).items():
            latest[name] = severity_mode(p.get("mode"))
    trend = []
    for snap in snaps:
        same = [p for name, p in snap.get("repos", {}).items() if severity_mode(p.get("mode")) == latest[name]]
        snap["totals"] = {k: sum(p.get(k, 0) for p in same) for k in ("crit", "high", "med", "low", "total")}
        trend.append(snap)
    return trend


def github_slug(path):
    """`owner/repo` from a repo's `origin` remote, or None when it isn't a GitHub remote."""
    url = gitutil.sh("git", "-C", path, "remote", "get-url", "origin")
    m = re.search(r"github\.com[:/]+([^/]+/[^/]+?)(?:\.git)?/?$", url or "")
    return m.group(1) if m else None


def _err_tail(res):
    """The last non-empty stderr line — enough to tell why git refused."""
    lines = (res.stderr or "").strip().splitlines()
    return lines[-1] if lines else ""


def git_env(token=None):
    """The environment for a git call that may reach GitHub: no prompts, and the token in env config only."""
    if token is None:
        token = ghauth.github_token()
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    if token:
        # auth through env config: never in argv, a URL, or .git/config. Basic with x-access-token is what
        # GitHub's git endpoint accepts for PATs, GITHUB_TOKEN and App tokens alike (same as actions/checkout).
        basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        env["GIT_CONFIG_COUNT"] = "1"
        env["GIT_CONFIG_KEY_0"] = "http.extraHeader"
        env["GIT_CONFIG_VALUE_0"] = f"AUTHORIZATION: basic {basic}"
    return env


def sync(monitor, clone_dir, out, base_url=None, allowed_orgs=None, token=None, run=subprocess.run,
         record=True):
    """Clone or update every repo in the settings' `monitor` list; one failure never stops the others.

    Returns `{slug: {"path", "commit", "synced_at", "error"}}` in monitor order (deduped ignoring case).
    `record=False` skips writing `sync.json` (an on-demand clone must not overwrite the worker's record)."""
    base_url = base_url or os.environ.get("LENSCHECK_GIT_BASE") or "https://github.com/"
    if not base_url.endswith("/"):
        base_url += "/"
    if allowed_orgs is None:
        allowed_orgs = [o.strip() for o in os.environ.get("LENSCHECK_ALLOWED_ORGS", "").split(",") if o.strip()]
    allowed = [o.lower() for o in allowed_orgs]
    env = git_env(token)

    result, seen = {}, set()
    for slug in monitor:
        key = slug.lower()
        if key in seen:
            continue
        seen.add(key)
        entry = {"path": None, "commit": None, "synced_at": None, "error": None}
        if not policy_mod._SLUG.match(slug):
            entry["error"] = "must be owner/name"
            result[slug] = entry
            continue
        owner, name = slug.split("/", 1)
        dest = os.path.join(clone_dir, owner, name)
        # `acme/..` passes the slug pattern but would clone outside clone_dir — over the dashboard data, say
        if {owner, name} & {".", ".."} or not os.path.realpath(dest).startswith(
                os.path.realpath(clone_dir) + os.sep):
            entry["error"] = "must be owner/name"
            result[slug] = entry
            continue
        if allowed and owner.lower() not in allowed:
            entry["error"] = f"owner {owner} is not in the allowed orgs ({', '.join(allowed)})"
            result[slug] = entry
            continue
        url = f"{base_url}{slug}.git"
        entry["path"] = dest
        entry["synced_at"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with repo_lock(dest):
            _sync_one(dest, url, entry, env, run)
        result[slug] = entry

    if record:
        _write_json(os.path.join(out, "sync.json"), result)
    return result


def _sync_one(dest, url, entry, env, run):
    """Clone `url` to `dest`, or fetch it and move the working tree to the remote's default branch."""
    if not os.path.isdir(os.path.join(dest, ".git")):
        r = run(["git", "clone", "-q", "--filter=blob:none", url, dest], env=env, capture_output=True, text=True, encoding="utf-8")
        if r.returncode != 0:
            entry["error"] = "clone failed: " + _err_tail(r)
    else:
        f = run(["git", "-C", dest, "fetch", "-q", "origin"], env=env, capture_output=True, text=True, encoding="utf-8")
        if f.returncode != 0:
            entry["error"] = "update failed: " + _err_tail(f)
        else:
            rs = run(["git", "-C", dest, "reset", "-q", "--hard", "origin/HEAD"],
                     env=env, capture_output=True, text=True, encoding="utf-8")
            if rs.returncode != 0:
                rs = run(["git", "-C", dest, "reset", "-q", "--hard", "@{u}"],
                         env=env, capture_output=True, text=True, encoding="utf-8")
            if rs.returncode != 0:
                entry["error"] = "update failed: " + _err_tail(rs)
    if os.path.isdir(os.path.join(dest, ".git")):
        h = run(["git", "-C", dest, "rev-parse", "HEAD"], env=env, capture_output=True, text=True, encoding="utf-8")
        entry["commit"] = (h.stdout or "").strip() or None


def clone_path(clone_dir, slug):
    """Where `slug` is (or would be) cloned, or None if the slug is not a plain owner/name."""
    if not policy_mod._SLUG.match(slug or ""):
        return None
    owner, name = slug.split("/", 1)
    if {owner, name} & {".", ".."}:
        return None
    return os.path.join(clone_dir, owner, name)


def is_cloned(clone_dir, slug):
    path = clone_path(clone_dir, slug)
    return bool(path) and os.path.isdir(os.path.join(path, ".git"))


def ensure_repo(clone_dir, slug, allowed_orgs=None, **sync_kw):
    """Clone `slug` on demand, or fetch it when it is already there; returns its local path.

    Same guards as `sync` (owner/name only, allowed orgs, token in env). Raises RuntimeError with git's
    own message when it fails. A clone or fetch that hangs is killed after LENSCHECK_GIT_TIMEOUT seconds."""
    sync_kw.setdefault("run", functools.partial(
        subprocess.run, timeout=int(os.environ.get("LENSCHECK_GIT_TIMEOUT", "900"))))
    res = sync([slug], clone_dir, None, allowed_orgs=allowed_orgs, record=False, **sync_kw)
    entry = res.get(slug) or next(iter(res.values()))
    if entry["error"] or not entry["path"]:
        raise RuntimeError(entry["error"] or "could not clone")
    return entry["path"]


def monitored_specs(policy_src, clone_dir, out, **sync_kw):
    """The local clones to analyze and the sync result; empty when the settings name no repos."""
    pol, _ = policy_mod.load(policy_src)
    monitor = (pol or {}).get("monitor") or []
    if not monitor:
        return [], {}
    res = sync(monitor, clone_dir, out, **sync_kw)
    specs = [e["path"] for e in res.values()
             if e.get("path") and os.path.isdir(os.path.join(e["path"], ".git"))]
    return specs, res


def worker(policy, clone_dir, out, once=False, poll_every=300, refresh_every=900, backfill=12,
           fail_on="violation", prs=30, alert_webhook=None, url=None, name=None, sleep=time.sleep):
    """Sync + poll + refresh on a schedule; a failing step is warned about, never fatal."""
    tick = 0
    while True:
        failed = False                                   # a --once run exits 1 if any step failed
        try:
            specs, sync_res = monitored_specs(policy, clone_dir, out)
        except Exception as e:
            print(f"warning: sync failed: {type(e).__name__}: {e}", file=sys.stderr)
            specs, sync_res = [], {}
            failed = True
        if not specs:
            print("no repos in the settings' monitor list — add some in Settings")
        else:
            try:
                poll(specs, out, fail_on=fail_on, policy=policy)
            except Exception as e:
                print(f"warning: poll failed: {type(e).__name__}: {e}", file=sys.stderr)
                failed = True
            if once or tick % max(1, refresh_every // poll_every) == 0:
                first = not os.path.exists(os.path.join(out, "dashboard.json"))
                try:
                    refresh(specs, out, name=name, backfill_weeks=backfill if first else 0, prs=prs,
                            alert_webhook=alert_webhook, url=url, policy=policy, sync=sync_res)
                except Exception as e:
                    print(f"warning: refresh failed: {type(e).__name__}: {e}", file=sys.stderr)
                    failed = True
                try:
                    from lenscheck.server import jobs
                    ctx = {"clone_dir": clone_dir, "timeout": int(os.environ.get("LENSCHECK_JOB_TIMEOUT", "900")),
                           "allowed_orgs": [o.strip() for o in os.environ.get("LENSCHECK_ALLOWED_ORGS", "").split(",")
                                            if o.strip()]}
                    jobs.prewarm(jobs.Store(os.path.join(out, "results")), ctx, list(sync_res))
                except Exception as e:
                    print(f"warning: audit pre-warm failed: {type(e).__name__}: {e}", file=sys.stderr)
                try:
                    health = jobs.prune(os.path.join(out, "results"), clone_dir, list(sync_res),
                                        results_days=int(os.environ.get("LENSCHECK_RESULTS_DAYS", "30")),
                                        clone_days=int(os.environ.get("LENSCHECK_CLONE_DAYS", "30")))
                    _write_json(os.path.join(out, "health.json"), health)
                except Exception as e:
                    print(f"warning: pruning failed: {type(e).__name__}: {e}", file=sys.stderr)
            if not once:
                now = datetime.datetime.now(datetime.timezone.utc)
                tod = now.hour * 3600 + now.minute * 60 + now.second
                start = 4 * 3600 + 30 * 60
                if now.weekday() == 0 and start <= tod < start + poll_every:
                    main(["digest", "--out", out] + (["--slack", alert_webhook] if alert_webhook else [])
                         + (["--url", url] if url else []))
        if once:
            return 1 if failed else 0
        tick += 1
        sleep(poll_every)


def _gate(slug, sha, fetch):
    """Lenscheck's gate state for one commit: status API first, else the Actions check-run.

    Returns `(check, runner)`: the state plus who ran it (`bot` for a commit status, `actions` for a
    check-run), or `(None, None)` when neither is found."""
    data = fetch(f"https://api.github.com/repos/{slug}/commits/{sha}/status")
    for st in data.get("statuses") or []:
        if st.get("context") == "lenscheck":
            state = st.get("state")
            if state == "pending":
                return "running", "bot"
            return ("pass" if state == "success" else "blocked"), "bot"
    runs = fetch(f"https://api.github.com/repos/{slug}/commits/{sha}/check-runs?per_page=100")
    for run in runs.get("check_runs") or []:
        if "lenscheck" in (run.get("name") or "").lower():
            if run.get("status") != "completed":
                return "running", "actions"
            if run.get("conclusion") == "success":
                return "pass", "actions"
            if run.get("conclusion") in ("neutral", "skipped"):
                return "skipped", "actions"
            return "blocked", "actions"
    return None, None


def pr_feed(slug, limit, fetch):
    """Recent PRs with Lenscheck's label severity and gate state (status calls for open PRs only)."""
    prs = fetch(f"https://api.github.com/repos/{slug}/pulls?state=all&sort=updated&direction=desc&per_page={limit}")
    out = []
    for p in prs:
        labels = {lbl.get("name") for lbl in p.get("labels") or []}
        sev = None
        for emoji, name in post_review.LABELS.items():
            if name in labels:
                sev = SEV_KEY[emoji]
                break
        head = p.get("head") or {}
        state = "merged" if p.get("merged_at") else p.get("state")
        check, runner = _gate(slug, head.get("sha"), fetch) if state == "open" else (None, None)
        out.append({"number": p.get("number"), "title": p.get("title"),
                    "url": p.get("html_url"), "author": (p.get("user") or {}).get("login"),
                    "state": state, "sev": sev, "check": check, "runner": runner,
                    "head": head.get("ref"), "base": (p.get("base") or {}).get("ref"),
                    "sha": head.get("sha"),
                    "created_at": p.get("created_at"), "updated_at": p.get("updated_at"),
                    "merged_at": p.get("merged_at")})
    return out


def _ci(path, slug, bot):
    """How one repo's PRs get reviewed: its lenscheck workflow and/or the poll bot."""
    workflow = fail_on = None
    for fp in sorted(glob.glob(os.path.join(path, ".github", "workflows", "*.y*ml"))):
        try:
            with open(fp, encoding="utf-8") as f:
                text = f.read()
        except OSError:
            continue
        if re.search(r"uses:\s*\S*lenscheck", text, re.I):
            workflow = os.path.relpath(fp, path).replace(os.sep, "/")
            m = re.search(r"^\s*fail_on:\s*['\"]?([\w-]+)", text, re.M)
            fail_on = m.group(1) if m else None      # a reusable workflow sets it remotely
            break
    b = (bot.get("repos") or {}).get(slug) if slug else None
    runner = "both" if workflow and b else "actions" if workflow else "bot" if b else None
    return {"runner": runner, "workflow": workflow,
            "fail_on": fail_on if workflow else (b.get("fail_on") if b else None),
            "polled_at": b.get("polled_at") if b else None,
            "poll_error": b.get("error") if b else None}


def _violations(repo):
    """Current invariant violations: STILL-VIOLATING / STILL-OUT rows, summed by count."""
    inv = repo.get("invariants") or {}
    return sum(f.get("count", 0) for f in inv.get("findings") or []
               if f.get("kind") in ("STILL-VIOLATING", "STILL-OUT"))


def _trend_delta(data, key):
    """`▲N` / `▼N` / `no change` for one total vs the latest point a week before the trend's end."""
    trend = data.get("trend") or []
    if not trend:
        return "no history yet"
    try:
        last_date = datetime.date.fromisoformat(trend[-1]["date"])
    except (KeyError, ValueError):
        return "no history yet"
    cutoff = last_date - datetime.timedelta(days=7)
    prev = None
    for point in trend:
        try:
            if datetime.date.fromisoformat(point["date"]) <= cutoff:
                prev = point
        except (KeyError, ValueError):
            continue
    if prev is None:
        return "no history yet"
    diff = (trend[-1].get("totals") or {}).get(key, 0) - (prev.get("totals") or {}).get(key, 0)
    if diff > 0:
        return f"▲{diff} vs last week"
    if diff < 0:
        return f"▼{-diff} vs last week"
    return "no change"


def _pr_window(data):
    """(reviewed, blocked) among PRs updated in the 7 days before `generated_at`."""
    try:
        now = datetime.datetime.fromisoformat(data["generated_at"].replace("Z", "+00:00"))
    except (KeyError, ValueError, AttributeError):
        now = datetime.datetime.now(datetime.timezone.utc)
    cutoff = now - datetime.timedelta(days=7)
    reviewed = blocked = 0
    for p in data.get("prs") or []:
        try:
            upd = datetime.datetime.fromisoformat((p.get("updated_at") or "").replace("Z", "+00:00"))
        except ValueError:
            continue
        if cutoff <= upd <= now:
            reviewed += 1
            if p.get("check") == "blocked":
                blocked += 1
    return reviewed, blocked


def _worst(data, ok):
    """Top 3 entities by critical count — repo or app depending on the dashboard's unit."""
    if data.get("unit") == "repo":
        ents = [(r["name"], (r.get("counts") or {}).get("crit", 0)) for r in ok]
    else:
        ents = [(a["app"], (a.get("counts") or {}).get("crit", 0))
                for r in ok for a in r.get("apps") or []]
    ents = [e for e in ents if e[1] > 0]
    ents.sort(key=lambda e: e[1], reverse=True)
    return ents[:3]


def digest_text(data, url=None):
    """Render the weekly digest from a dashboard data dict (pure)."""
    t = data.get("totals") or {}
    repos = t.get("repos", 0)
    lines = [
        f"*Lenscheck weekly — {data.get('name')}* · {repos} repo{'s' if repos != 1 else ''} · "
        f"{t.get('endpoints', 0)} endpoints",
        f"🔴 {t.get('crit', 0)} critical ({_trend_delta(data, 'crit')}) · "
        f"🟠 {t.get('high', 0)} high ({_trend_delta(data, 'high')})",
        f"🔓 {t.get('open_writes', 0)} unauthenticated DB writes · 🛡 {t.get('pii', 0)} PII endpoints",
    ]

    ok = [r for r in data.get("repos") or [] if not r.get("error")]
    with_inv = [r for r in ok if r.get("invariants")]
    if with_inv:
        parts = [f"{r['name']}: {_violations(r)}" for r in with_inv if _violations(r) > 0]
        lines.append("📏 Invariant violations: " + ", ".join(parts) if parts
                     else "📏 Invariants: all held")

    if data.get("prs") is not None:
        reviewed, blocked = _pr_window(data)
        lines.append(f"☑ PRs in the last 7 days: {reviewed} reviewed · ⛔ {blocked} blocked")

    worst = _worst(data, ok)
    if worst:
        lines.append("Worst: " + ", ".join(f"{name} 🔴{crit}" for name, crit in worst))
    if url:
        lines.append(f"<{url}|Open the dashboard>")
    return "\n".join(lines)


def alerts(prev, cur):
    """What got worse since `prev`: new critical endpoints and more invariant violations."""
    # shortcut: compares the top RISKY_LIMIT crit endpoints only; diff full endpoint lists if that misses real ones
    if not prev:
        return []
    prev_ok = {r["name"]: r for r in prev.get("repos") or [] if not r.get("error")}
    out = []
    for repo in cur.get("repos") or []:
        if repo.get("error"):
            continue
        old = prev_ok.get(repo.get("name"))
        if old is None:
            continue
        old_routes = {r.get("route") for r in old.get("risky") or [] if r.get("sev") == "crit"}
        new = [r.get("route") for r in repo.get("risky") or []
               if r.get("sev") == "crit" and r.get("route") not in old_routes]
        if new:
            n = len(new)
            msg = (f"🔴 {repo['name']}: {n} new critical endpoint{'s' if n != 1 else ''}: "
                   f"{', '.join(new[:5])}")
            if n > 5:
                msg += " …"
            out.append(msg)
        p, c = _violations(old), _violations(repo)
        if c > p:
            out.append(f"📏 {repo['name']}: invariant violations {p} → {c}")
    return out


def gate(res, fail_on):
    """Whether the PR should be blocked at `fail_on`: violation | crit | none."""
    if fail_on == "none":
        return False
    violations = any(f.get("kind") in ("NEW VIOLATION", "WEAKENING")
                     for f in res.get("findings") or [])
    if fail_on == "crit":
        return violations or any(c.get("sev") == CRIT for c in res.get("changes") or [])
    return violations


def _set_status(slug, sha, state, desc, dry):
    """Set the `lenscheck` commit status (print only in a dry run)."""
    if dry:
        print(f"[dry-run] status repos/{slug}/statuses/{sha}: {state} (Lenscheck: {desc})")
        return
    r = post_review.gh_api([f"repos/{slug}/statuses/{sha}", "-f", f"state={state}",
                            "-f", "context=lenscheck", "-f", f"description=Lenscheck: {desc}"])
    if r.returncode != 0:            # surface it, so poll retries this head instead of marking it done
        raise RuntimeError(f"setting the lenscheck status failed: {r.stderr.strip()[-200:]}")


def _post_github(slug, number, sha, res, blocked, dry):
    """Post the sticky review + label and set the `lenscheck` commit status."""
    fd, path = tempfile.mkstemp(prefix="lenscheck-review-", suffix=".md")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(res.get("comment") or res.get("report") or "")
        post_review.post_sticky(slug, number, path, dry)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    post_review.post_label(slug, number, res.get("review") or {}, dry)
    state = "failure" if blocked else "success"
    desc = "blocked" if blocked else "passed"
    _set_status(slug, sha, state, desc, dry)


def _open_prs(slug, fetch, max_pages=10):
    """Every open PR of `slug`, 100 per page. Stops at a short page, or warns after `max_pages` if more remain."""
    prs = []
    for page in range(1, max_pages + 1):
        batch = fetch(f"https://api.github.com/repos/{slug}/pulls?state=open&per_page=100&page={page}")
        prs.extend(batch)
        if len(batch) < 100:
            return prs
    if fetch(f"https://api.github.com/repos/{slug}/pulls?state=open&per_page=100&page={max_pages + 1}"):
        print(f"warning: {slug} has more than {max_pages * 100} open PRs; the rest are not reviewed", file=sys.stderr)
    return prs


def poll(specs, out, fail_on="violation", dry=False, review=None, post=None, fetch=None,
         policy=None, status=None):
    """Review each new open-PR head once; post the review and record the sha in `bot-state.json`."""
    if review is None:
        from lenscheck.review import diff as diff_pr
        review = diff_pr.run_review
    post = post or _post_github
    status = status or _set_status
    fetch = fetch or digest.github_get
    state_path = os.path.join(out, "bot-state.json")
    try:
        with open(state_path, encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError):
        state = {}
    bot_path = os.path.join(out, "bot-reviews.json")
    try:
        with open(bot_path, encoding="utf-8") as f:
            bot = json.load(f)
    except (OSError, ValueError):
        bot = {"repos": {}, "reviews": {}}
    if not isinstance(bot, dict):
        bot = {"repos": {}, "reviews": {}}
    bot.setdefault("repos", {})
    bot.setdefault("reviews", {})
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    pol = None
    if policy:
        lg = os.path.join(out, "policy.last-good.json")
        try:
            pol, _ = policy_mod.load(policy)
            bot["policy_error"] = None
            if not dry:
                _write_json(lg, pol)
        except Exception as e:
            bot["policy_error"] = f"{type(e).__name__}: {e}"
            print(f"warning: policy {policy} unreadable: {type(e).__name__}: {e}", file=sys.stderr)
            try:
                with open(lg, encoding="utf-8") as f:
                    candidate = json.load(f)
                if policy_mod.validate(candidate) == []:
                    pol = candidate
            except (OSError, ValueError):
                pol = None

    results = []
    for path in specs:
        name = os.path.basename(os.path.abspath(path))
        slug = github_slug(path)
        if not slug:
            print(f"skip {name}: no GitHub origin", file=sys.stderr)
            continue
        if pol and policy_mod.resolve(pol, slug, None)["runner"] != "bot":
            bot["repos"].pop(slug, None)          # Actions (or nobody) owns it now: not a bot repo
            continue
        try:
            prs = _open_prs(slug, fetch)
        except Exception as e:
            bot["repos"][slug] = {"polled_at": now, "fail_on": fail_on,
                                  "error": f"{type(e).__name__}: {e}"}
            print(f"skip {name}: {type(e).__name__}: {e}", file=sys.stderr)
            continue
        bot["repos"][slug] = {"polled_at": now, "fail_on": fail_on, "error": None}
        inv = os.path.join(path, ".lenscheck", "invariants.json")
        inv = inv if os.path.exists(inv) else None
        for pr in prs:
            if pr.get("state") != "open":
                continue
            number = pr.get("number")
            sha = (pr.get("head") or {}).get("sha")
            base = (pr.get("base") or {}).get("ref")
            key = f"{slug}#{number}"
            rule = policy_mod.resolve(pol, slug, base) if pol else {}
            eff = rule.get("fail_on", fail_on)
            mode = rule.get("mode")
            mark = f"{sha}|{base}|{eff}" + (f"|{mode}" if mode else "")     # a new mode re-reviews the PR
            if state.get(key) == mark:
                continue
            if eff == "off":
                try:
                    status(slug, sha, "success", f"off for {base}", dry)
                except Exception as e:
                    print(f"warning: status for {key} failed: {type(e).__name__}: {e}", file=sys.stderr)
                    continue
                if not dry:
                    state[key] = mark
                results.append({"repo": name, "number": number, "sha": sha,
                                "blocked": False, "off": True})
                continue
            acc = policy_mod.accepted_for(pol, slug) if pol else {}
            extra = {"accepted": acc} if acc else {}
            if mode:
                extra["mode"] = mode
            if os.environ.get("LENSCHECK_DASHBOARD_URL"):   # the comment links to this PR's Impact report
                extra["report_url"] = (os.environ["LENSCHECK_DASHBOARD_URL"].split("#")[0]
                                       + "#impact?" + urllib.parse.urlencode({"repo": slug, "pr": number}))
            try:
                res = review(f"https://github.com/{slug}", pr=number, invariants_path=inv, **extra)
            except Exception as e:
                print(f"warning: review of {key} failed: {type(e).__name__}: {e}", file=sys.stderr)
                continue
            blocked = gate(res, eff)
            try:
                post(slug, number, sha, res, blocked, dry)
            except Exception as e:           # not recorded → retried next poll; other PRs still go out
                print(f"warning: posting {key} failed: {type(e).__name__}: {e}", file=sys.stderr)
                continue
            if not dry:
                state[key] = mark
                rc = (res.get("review") or {}).get("changes") or []
                counts = {k: 0 for k in ("crit", "high", "med", "low")}
                for c in rc:
                    sev = SEV_KEY.get(c.get("sev"))
                    if sev in counts:
                        counts[sev] += 1
                rg = (res.get("review") or {}).get("guards") or []
                bot["reviews"][key] = {
                    "sha": sha, "reviewed_at": now, "blocked": blocked, "counts": counts,
                    "changes": [{"sev": SEV_KEY.get(c.get("sev")), "kind": c.get("kind"),
                                 "route": c.get("route"), "why": c.get("why")} for c in rc[:5]],
                    "flow": rc[0].get("flow") if rc else None,
                    "guards": [{"sev": g.get("sev"), "kind": g.get("kind"), "route": g.get("route"),
                                "text": g.get("text"), "loc": g.get("loc")} for g in rg[:10]],
                }
            results.append({"repo": name, "number": number, "sha": sha, "blocked": blocked})
    if not dry:
        # shortcut: keeps the newest 500 reviews, move to a real store if the feed needs more history
        if len(bot["reviews"]) > 500:
            bot["reviews"] = dict(sorted(bot["reviews"].items(),
                                         key=lambda kv: kv[1].get("reviewed_at") or "",
                                         reverse=True)[:500])
        _write_json(state_path, state)
        _write_json(bot_path, bot)
    return results


def _lock(f):
    """An exclusive lock on an open file, released when it closes."""
    if fcntl:
        fcntl.flock(f, fcntl.LOCK_EX)
    elif msvcrt:
        while True:
            try:
                msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)   # gives up after ~10 s, so keep waiting
                return
            except OSError:
                time.sleep(0.1)


@contextlib.contextmanager
def repo_lock(dest):
    """One process at a time changes a managed clone (clone, fetch, reset) or analyzes its working tree: the
    worker and the server's jobs share clones. `git archive` of a commit only reads objects, which git keeps
    safe under a concurrent fetch, so exports need no lock. The lock file sits next to the clone."""
    parent, name = os.path.split(os.path.abspath(dest))
    os.makedirs(parent, exist_ok=True)
    with open(os.path.join(parent, f".{name}.lock"), "w") as f:
        _lock(f)
        yield


@contextlib.contextmanager
def refresh_lock(out):
    """One refresh at a time per dashboard folder, across processes (worker, the server's Refresh, the CLI)."""
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "refresh.lock"), "w") as f:
        _lock(f)
        yield


def refresh_monitored(policy, clone_dir, out):
    """Refresh pressed on the Overview: fetch the monitored repos, then rebuild `dashboard.json` with the
    settings the last refresh used (PR feed size, name), so a refresh from the page never drops what the
    worker shows. Alerts post to the same webhook the worker uses (env), so none is lost in between."""
    try:
        with open(os.path.join(out, "dashboard.json"), encoding="utf-8") as f:
            prev = json.load(f)
    except (OSError, ValueError):
        prev = {}
    specs, sync_res = monitored_specs(policy, clone_dir, out, record=False)
    if not specs:
        raise RuntimeError("no repos in the settings' monitor list — add some in Settings")
    data = refresh(specs, out, name=prev.get("name"), prs=(prev.get("settings") or {}).get("prs") or 0,
                   alert_webhook=os.environ.get("LENSCHECK_ALERT_WEBHOOK"),
                   url=os.environ.get("LENSCHECK_DASHBOARD_URL"), policy=policy, sync=sync_res)
    return {"repos": len(specs), "generated_at": data["generated_at"]}


def refresh(specs, out, **kw):
    """Analyze the specs and write `dashboard.json` (plus today's snapshot / backfill) atomically."""
    with refresh_lock(out):
        return _refresh(specs, out, **kw)


def _refresh(specs, out, name=None, backfill_weeks=0, today=None, prs=0, fetch=None,
             alert_webhook=None, url=None, policy=None, sync=None):
    today = today or datetime.date.today()
    names = [os.path.basename(os.path.abspath(p)) for p in specs]
    seen = set()
    for n in names:
        if n in seen:
            raise ValueError(f"duplicate repo name: {n!r} — analyze it once or rename the folder")
        seen.add(n)

    pol, policy_error = None, None
    if policy:
        try:
            pol, _ = policy_mod.load(policy)
        except Exception as e:
            policy_error = f"{type(e).__name__}: {e}"

    repos, ok_eps = [], []
    for spec, rname in zip(specs, names):
        path = os.path.abspath(spec)
        if not os.path.isdir(path):
            repos.append({"name": rname, "path": path, "error": "not a directory"})
            continue
        slug = github_slug(path)
        try:
            # a managed clone (synced for this run): no job may move its working tree while it is analyzed
            with repo_lock(path) if sync else contextlib.nullcontext():
                rec, eps, recs = repo_summary(
                    rname, spec, accepted=policy_mod.accepted_for(pol, slug) if pol else {},
                    mode=resolve_mode(policy_mod.resolve(pol, slug, None)["mode"] if pol else None))
        except Exception as e:                       # one bad repo never kills the run
            repos.append({"name": rname, "path": path, "error": f"{type(e).__name__}: {e}"})
            continue
        rec["slug"] = slug
        repos.append(rec)
        ok_eps.append((rec, eps, recs))

    if sync:
        by_path = {}
        for slug, entry in sync.items():
            if entry.get("path"):
                by_path[os.path.abspath(entry["path"])] = (slug, entry)
        for rec in repos:
            slug, entry = by_path.get(rec["path"], (None, None))
            if entry is not None:
                rec["sync"] = {"commit": entry.get("commit"), "synced_at": entry.get("synced_at"),
                               "error": entry.get("error")}
                rec["slug"] = rec.get("slug") or slug     # cloned as this owner/name, whatever its remote looks like
        # every entry with no clone on disk is an error row (e.g. a clone failure) — not an ok repo
        for slug, entry in sync.items():
            p = entry.get("path")
            if p and os.path.isdir(os.path.join(p, ".git")):
                continue
            parts = slug.split("/", 1)
            well_formed = policy_mod._SLUG.match(slug) and not set(parts) & {".", ".."}
            repos.append({"name": parts[1] if well_formed else slug, "slug": slug, "path": p,
                          "error": entry.get("error") or "not cloned"})

    ok = [r for r in repos if not r.get("error")]
    unit = "repo" if len(ok) >= 2 else "app"

    try:
        with open(os.path.join(out, "bot-reviews.json"), encoding="utf-8") as f:
            bot = json.load(f)
    except (OSError, ValueError):
        bot = {}
    if not isinstance(bot, dict):
        bot = {}
    for rec in ok:
        rec["ci"] = _ci(rec["path"], rec["slug"], bot)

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
        for rec, eps, _ in ok_eps:                   # so the page can drill into one repo's apps
            try:
                rec["app_tables"] = tables_by_app(rec["path"], eps)
            except Exception as e:                   # extra detail; never lose the repo's numbers over it
                rec["app_tables"] = []
                rec["app_tables_error"] = f"{type(e).__name__}: {e}"

    # merge, don't overwrite: a repo that failed this run keeps today's earlier point (no fake dip)
    snap_path = os.path.join(out, "snapshots", today.isoformat() + ".json")
    try:
        with open(snap_path, encoding="utf-8") as f:
            snap = json.load(f)
    except (OSError, ValueError):
        snap = {"date": today.isoformat(), "repos": {}}
    snap["repos"].update({r["name"]: {**r["counts"], "commit": r["commit"], "mode": severity_mode(r.get("mode"))}
                          for r in ok})
    if ok:
        _write_json(snap_path, snap)
    if backfill_weeks:
        backfill([(r["name"], r["path"]) for r in ok], out, backfill_weeks, today,
                 modes={r["name"]: r.get("mode") for r in ok})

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

    fetch = fetch or digest.github_get
    prs_data = None
    if prs:
        prs_data = []
        for rec in ok:
            slug = rec["slug"]
            if not slug:
                rec["prs_error"] = "no GitHub origin"
                continue
            try:
                feed = pr_feed(slug, prs, fetch)
            except Exception as e:
                rec["prs_error"] = f"{type(e).__name__}: {e}"
                continue
            for p in feed:
                rv = (bot.get("reviews") or {}).get(f"{slug}#{p.get('number')}")
                if rv and rv.get("sha") == p.get("sha"):
                    p["review"] = {k: rv.get(k) for k in
                                   ("reviewed_at", "blocked", "counts", "changes", "flow", "guards")}
                    if p.get("runner") is None:
                        p["runner"] = "bot"
                else:
                    p["review"] = None
            prs_data.extend({"repo": rec["name"], **p} for p in feed)
        prs_data.sort(key=lambda p: p.get("updated_at") or "", reverse=True)
    data["prs"] = prs_data
    data["settings"] = {"prs": prs, "github_token": bool(ghauth.github_token()),
                        "github_auth": ghauth.status()["mode"], "alert_webhook": bool(alert_webhook)}
    if policy:
        data["settings"]["policy_error"] = policy_error

    data["digest"] = digest_text(data, url)

    try:
        with open(os.path.join(out, "dashboard.json"), encoding="utf-8") as f:
            prev = json.load(f)
        if not isinstance(prev, dict):
            prev = None
    except (OSError, ValueError):
        prev = None
    new = alerts(prev, data)
    data["alerts"] = ([{"at": data["generated_at"], "text": t} for t in new]
                      + (prev or {}).get("alerts", []))[:50]
    if new and alert_webhook:
        try:
            digest.post_slack(alert_webhook, "\n".join(new))
        except Exception as e:
            print(f"warning: could not post alerts: {e}", file=sys.stderr)

    _write_json(os.path.join(out, "dashboard.json"), data)
    return data


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "serve":
        from lenscheck.server import serve as serve_mod
        return serve_mod.main(argv[1:], app="dashboard") or 0
    ap = argparse.ArgumentParser(prog="lenscheck dashboard",
                                 description="Org-wide roll-up for the dashboard. "
                                             "Subcommands: refresh | digest | poll | sync | worker | serve "
                                             "(dashboard-only web app).")
    sub = ap.add_subparsers(dest="command", required=True)
    r = sub.add_parser("refresh", help="analyze repos and write dashboard.json")
    r.add_argument("repos", nargs="*", help="local repo paths (default: .)")
    r.add_argument("--repos-file", help="file of repo paths, one per line")
    r.add_argument("--clone-dir", help="clone/update the settings' monitored repos under this directory")
    r.add_argument("--out", default=default_out(), help="output directory")
    r.add_argument("--name", help="org name (default: a single repo's name, else 'org')")
    r.add_argument("--backfill", type=int, default=0,
                   help="weeks of git history to backfill the trend with")
    r.add_argument("--prs", type=int, default=0,
                   help="recent PRs per repo for the PR feed (needs GITHUB_TOKEN for private repos)")
    r.add_argument("--alert-webhook", default=os.environ.get("LENSCHECK_ALERT_WEBHOOK"),
                   help="Slack webhook to post alerts to")
    r.add_argument("--url", default=os.environ.get("LENSCHECK_DASHBOARD_URL"),
                   help="dashboard URL to link in the digest")
    r.add_argument("--policy", default=os.environ.get("LENSCHECK_POLICY"),
                   help="branch rules source: file:PATH or github:OWNER/REPO/PATH@REF")

    dg = sub.add_parser("digest", help="print the weekly digest from dashboard.json")
    dg.add_argument("--out", default=default_out(), help="output directory")
    dg.add_argument("--slack", default=os.environ.get("SLACK_WEBHOOK_URL"),
                    help="Slack webhook to post the digest to")
    dg.add_argument("--url", default=os.environ.get("LENSCHECK_DASHBOARD_URL"),
                    help="dashboard URL to link in the digest")

    pb = sub.add_parser("poll", help="review new open PR heads and post each review")
    pb.add_argument("repos", nargs="*", default=[], help="local repo paths (default: .)")
    pb.add_argument("--repos-file", help="file of repo paths, one per line")
    pb.add_argument("--clone-dir", help="clone/update the settings' monitored repos under this directory")
    pb.add_argument("--out", default=default_out(), help="output directory")
    pb.add_argument("--fail-on", choices=["violation", "crit", "none"], default="violation",
                    help="what blocks the PR (default: violation)")
    pb.add_argument("--policy", default=os.environ.get("LENSCHECK_POLICY"),
                    help="branch rules source: file:PATH or github:OWNER/REPO/PATH@REF")
    pb.add_argument("--dry-run", action="store_true", help="print instead of posting")

    sy = sub.add_parser("sync", help="clone or update every monitored repo")
    sy.add_argument("--policy", default=os.environ.get("LENSCHECK_POLICY"),
                    help="rules + monitor source: file:PATH or github:OWNER/REPO/PATH@REF")
    sy.add_argument("--clone-dir", required=True, help="clone/update the monitored repos under this directory")
    sy.add_argument("--out", default=default_out(), help="output directory")

    wk = sub.add_parser("worker", help="sync, poll and refresh on a schedule")
    wk.add_argument("--policy", default=os.environ.get("LENSCHECK_POLICY"),
                    help="rules + monitor source: file:PATH or github:OWNER/REPO/PATH@REF")
    wk.add_argument("--clone-dir", required=True, help="clone/update the monitored repos under this directory")
    wk.add_argument("--out", default=default_out(), help="output directory")
    wk.add_argument("--once", action="store_true", help="run one cycle and exit (cron / k8s CronJob)")
    wk.add_argument("--poll-every", type=int, default=300, help="seconds between poll cycles")
    wk.add_argument("--refresh-every", type=int, default=900, help="seconds between full refreshes")
    wk.add_argument("--backfill", type=int, default=12, help="weeks to backfill on the first run")
    wk.add_argument("--fail-on", choices=["violation", "crit", "none"], default="violation",
                    help="what blocks the PR (default: violation)")
    wk.add_argument("--prs", type=int, default=30, help="recent PRs per repo for the PR feed")
    wk.add_argument("--alert-webhook", default=os.environ.get("LENSCHECK_ALERT_WEBHOOK"),
                    help="Slack webhook to post alerts to")
    wk.add_argument("--url", default=os.environ.get("LENSCHECK_DASHBOARD_URL"),
                    help="dashboard URL to link in the digest")
    wk.add_argument("--name", help="org name shown on the dashboard (default: 'org' for many repos)")

    args = ap.parse_args(argv)

    if args.command == "digest":
        try:
            with open(os.path.join(args.out, "dashboard.json"), encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            print("no dashboard.json — run: lenscheck dashboard refresh", file=sys.stderr)
            return 1
        text = digest_text(data, args.url)
        print(text)
        if args.slack:
            digest.post_slack(args.slack, text)
            print("[posted to Slack]")
        return 0

    if args.command == "sync":
        local = os.path.join(args.out, "policy.json")
        pol_src = args.policy or (f"file:{local}" if os.path.exists(local) else None)
        pol = {}
        if pol_src:
            try:
                pol, _ = policy_mod.load(pol_src)
            except Exception as e:
                print(f"warning: policy {pol_src} unreadable: {type(e).__name__}: {e}", file=sys.stderr)
        res = sync((pol or {}).get("monitor") or [], args.clone_dir, args.out)
        bad = 0
        for slug, entry in res.items():
            if entry.get("error"):
                bad += 1
                print(f"✗ {slug}: {entry['error']}")
            else:
                print(f"✓ {slug} {(entry.get('commit') or '')[:7]}")
        return 1 if bad else 0

    if args.command == "worker":
        local = os.path.join(args.out, "policy.json")
        args.policy_resolved = args.policy or (f"file:{local}" if os.path.exists(local) else None)
        return worker(args.policy_resolved, args.clone_dir, args.out, once=args.once,
                      poll_every=args.poll_every, refresh_every=args.refresh_every,
                      backfill=args.backfill, fail_on=args.fail_on, prs=args.prs,
                      alert_webhook=args.alert_webhook, url=args.url, name=args.name)

    if args.command == "poll":
        specs = list(args.repos)
        if args.repos_file:
            specs += digest._read_repo_list(args.repos_file)
        if args.clone_dir and not args.repos and not args.repos_file:
            if not args.policy:
                print("--clone-dir needs settings with a monitor list: --policy SRC or Settings in the dashboard",
                      file=sys.stderr)
                return 2
            try:
                specs, _ = monitored_specs(args.policy, args.clone_dir, args.out)
            except Exception as e:
                print(f"settings unreadable: {type(e).__name__}: {e}", file=sys.stderr)
                return 2
            if not specs:
                print("no repos in the settings' monitor list — add some in Settings", file=sys.stderr)
                return 1
        if not specs:
            specs = ["."]
        results = poll(specs, args.out, fail_on=args.fail_on, dry=args.dry_run, policy=args.policy)
        slugs = {os.path.basename(os.path.abspath(s)): github_slug(s) for s in specs}
        for res in results:
            slug = slugs.get(res["repo"]) or res["repo"]
            extra = " (dry run)" if args.dry_run else ""
            icon, word = ("⛔", "blocked") if res["blocked"] else ("✅", "passed")
            print(f"{icon} {slug}#{res['number']} {word}{extra}")
        return 0

    specs = list(args.repos)
    if args.repos_file:
        specs += digest._read_repo_list(args.repos_file)

    # no --policy / LENSCHECK_POLICY: use the settings saved from the dashboard, next to its data
    local = os.path.join(args.out, "policy.json")
    pol_src = args.policy or (f"file:{local}" if os.path.exists(local) else None)

    sync_res = None
    if args.clone_dir and not args.repos and not args.repos_file:
        if not pol_src:
            print("--clone-dir needs settings with a monitor list: --policy SRC or Settings in the dashboard",
                  file=sys.stderr)
            return 2
        try:
            specs, sync_res = monitored_specs(pol_src, args.clone_dir, args.out)
        except Exception as e:
            print(f"settings unreadable: {type(e).__name__}: {e}", file=sys.stderr)
            return 2
        if not specs and not sync_res:          # nothing to analyze: keep the last good dashboard.json
            print("no repos in the settings' monitor list — add some in Settings", file=sys.stderr)
            return 1
    elif not specs:
        specs = ["."]

    try:
        data = refresh(specs, args.out, name=args.name, backfill_weeks=args.backfill,
                       prs=args.prs, alert_webhook=args.alert_webhook, url=args.url,
                       policy=pol_src, sync=sync_res)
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
