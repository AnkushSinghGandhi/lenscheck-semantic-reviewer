#!/usr/bin/env python3
"""
Lenscheck live web service — stdlib only, no dependencies.

Local:
    python3 serve.py [--repo <default-repo-or-url>] [--invariants <corpus.json>] [--port 8765]

Deployed (e.g. Render) it reads these env vars:
    PORT                 port to bind (Render sets this)                     [default 8765]
    HOST                 interface to bind; another host needs LENSCHECK_TOKEN or an SSO proxy  [default 127.0.0.1]
    LENSCHECK_TOKEN          if set, /api/* requires ?token=... (lock down public deploys)
    LENSCHECK_ALLOWED_REPOS  comma-separated substrings; only matching repos may be reviewed
    LENSCHECK_BASE_PATH      serve under a sub-path, e.g. /lenscheck (behind a reverse proxy)
    GITHUB_TOKEN         for private repos / GitHub API rate limits
    LENSCHECK_GITHUB_APP_ID              GitHub App ID
    LENSCHECK_GITHUB_APP_KEY_FILE        GitHub App private key file path (mounted read-only)
    LENSCHECK_GITHUB_APP_INSTALLATION_ID log in as one GitHub App installation instead of GITHUB_TOKEN (needs openssl)
    LENSCHECK_DEFAULT_REPO   default repo shown in the UI
    LENSCHECK_INVARIANTS     default invariant corpus path
    LENSCHECK_DASHBOARD_DIR  where `lenscheck dashboard refresh` wrote dashboard.json
    LENSCHECK_PII_GROUPS     comma-separated groups allowed to see per-endpoint PII on the dashboard
    LENSCHECK_TRUST_PROXY    1 = trust X-Forwarded-Groups (set by oauth2-proxy in front of this server)
    LENSCHECK_POLICY         branch rules source: file:PATH or github:OWNER/REPO/PATH@REF
    LENSCHECK_ADMIN_GROUPS   comma-separated groups treated as admins (break-glass, on top of any policy)
    LENSCHECK_ALLOWED_ORGS   comma-separated owners that monitored repos may come from
    LENSCHECK_CLONE_DIR      where repos are cloned (dashboard: same as the worker's --clone-dir)  [<dashboard dir>/repos]
    LENSCHECK_JOB_WORKERS    analyses that may run at once (dashboard)                         [2]
    LENSCHECK_JOB_TIMEOUT    seconds before one analysis is killed (dashboard)                 [900]
"""
import argparse
import hmac
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlencode, urlparse, parse_qs

from lenscheck.review import diff as diff_pr           # noqa: E402
from lenscheck.rules import invariants as inv_mod                          # noqa: E402
from lenscheck.engine.analyzer import CONFIG_LISTS, CONFIG_PATH, check_config   # noqa: E402
from lenscheck.repo import map as map_repo           # noqa: E402
from lenscheck.rules import policy as policy_mod                           # noqa: E402
from lenscheck.server import access as access_mod                           # noqa: E402
from lenscheck.server import jobs as jobs_mod                               # noqa: E402
from lenscheck.server import assistance, library, picker, tracking, workspace
from lenscheck.server.dashboard import _write_json as dash_write            # noqa: E402
from lenscheck.gitutil import is_url, git_toplevel, sh, current_branch   # noqa: E402

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # lenscheck/, where web/ lives
# the routes that run the engine (as saved jobs), all behind the engineer role
JOB_API = {"/api/audit", "/api/map", "/api/review", "/api/crossrepo", "/api/repos", "/api/refs", "/api/prs",
              "/api/source", "/api/invariants", "/api/blame", "/api/tracked"}
# the old tool pages are views of the dashboard now; their links keep working
# (page → view, and which query keys carry over, renamed where the view names them differently)
_REVIEW_KEYS = {"repo": "repo", "pr": "pr", "base": "base", "head": "head", "merge": "merge", "commit": "commit"}
OLD_PAGES = {"/": ("impact", _REVIEW_KEYS), "/app": ("impact", _REVIEW_KEYS),
             "/map": ("map", {"repo": "repo", "ref": "branch", "branch": "branch", "q": "q"}),
             "/crossrepo": ("crossrepo", {"repos": "repos"}),
             "/flow": ("flow", {"repo": "repo", "q": "q", "journey": "journey", "pick": "pick", "branch": "branch",
                                "crossrepo": "others", "explain": "explain"})}
# the dashboard's views that live in their own file (web/views/<name>.js), served by exact name only
VIEW_FILES = {f"/views/{name}.js" for name in ("impact", "map", "invariants", "crossrepo", "flow", "audit", "tracked")}


def _external_url(url):
    """Allow only absolute HTTPS links, never credentials, local files or desktop protocol handlers."""
    if (not isinstance(url, str) or not url.lower().startswith("https://") or "\\" in url
            or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url)):
        return False
    try:
        parsed = urlparse(url)
        return bool(parsed.hostname and parsed.username is None and parsed.port != 0)
    except ValueError:   # invalid IPv6 address or port
        return False


def _snippet_from(text, rel, line, ctx):
    lines = text.splitlines()
    start = max(1, line - ctx)
    end = min(len(lines), line + ctx)
    return {"found": True, "path": rel, "line": line, "start": start, "lines": lines[start - 1:end]}


def source_snippet(repo, ref, rel, line, ctx=6):
    """A few source lines around `line` of `rel`. `ref="WORKTREE"` reads the file straight off disk
    (what the whole-repo map analyzed — works regardless of where the git root sits); any other ref
    reads that exact git snapshot via `git show`. `{found: False}` if missing."""
    if ref and ref.startswith("wt-"):
        try:
            if jobs_mod.worktree_sha(repo) == ref:
                snippet = source_snippet(repo, "WORKTREE", rel, line, ctx)
                if jobs_mod.worktree_sha(repo) == ref:
                    return snippet
        except ValueError:
            pass
        return {"found": False, "path": rel, "line": line}
    if ref in (None, "", "WORKTREE"):
        # `rel` comes from the request: an absolute path makes os.path.join drop `repo` entirely, and
        # `../` (or a symlink) walks out of it — resolve first and refuse anything outside the repo
        root = os.path.realpath(repo)
        full = os.path.realpath(os.path.join(root, rel))
        if full != root and not full.startswith(root + os.sep):
            return {"found": False, "path": rel, "line": line}
        try:
            with open(full, encoding="utf-8", errors="replace") as f:
                return _snippet_from(f.read(), rel, line, ctx)
        except OSError:
            return {"found": False, "path": rel, "line": line}
    if not ref.startswith("-"):
        text = sh("git", "-C", repo, "show", f"{ref}:{rel}")
        if text:
            return _snippet_from(text, rel, line, ctx)
    return {"found": False, "path": rel, "line": line}


def _read_corpus(path):
    if path and os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return []


def _confirmed_in(path):
    """The ids of the confirmed rules in a rules file; none when it is unset, a URL, missing or unreadable."""
    try:
        rules = _read_corpus(path) if path and not is_url(path) else []
    except (OSError, ValueError):
        return []
    return [c["id"] for c in rules if isinstance(c, dict) and c.get("confirmed") and c.get("id")] \
        if isinstance(rules, list) else []


def _load_demos(demo_dir):
    """Read the demo manifest → {id: {title, repo, pr, file}}. Empty if no manifest."""
    if not demo_dir:
        return {}
    try:
        with open(os.path.join(demo_dir, "manifest.json"), encoding="utf-8") as f:
            entries = json.load(f)
    except (FileNotFoundError, ValueError):
        return {}
    return {e["id"]: e for e in entries if e.get("id") and e.get("file")}


def make_handler(cfg):
    # hosted: the dashboard app; local: `lenscheck serve` with its job runner (main sets it, tests may not)
    # (no job runner: neither, the pages only show data)
    cfg.setdefault("mode", ("hosted" if cfg.get("app") == "dashboard" else "local") if cfg.get("jobs") else None)
    local_session = (cfg["mode"] == "local" and cfg.get("local_owner") and not cfg.get("demo_only"))
    developer = bool(cfg.get("desktop"))
    if developer and (not local_session or not cfg.get("jobs") or cfg.get("app") == "dashboard"):
        raise ValueError("The desktop profile requires a local, loopback-only server.")
    if developer:
        cfg["jobs"].ctx["default_mode"] = lambda: workspace.review_mode(cfg)     # Preferences → every scan's mode

        def record_scan(spec, job, began, data):
            try:
                if spec["kind"] == "map" and job["state"] == "done":
                    workspace.observe_maps(cfg, spec["repo"])
                if spec["kind"] == "audit" and job["state"] == "done":
                    tracking.revisit_verified(cfg, spec, job)
            finally:
                library.record(cfg, spec, job, began, data)

        cfg["jobs"].on_finished = record_scan
        try:
            workspace.observe_maps(cfg)
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
            print(workspace.RECOVERY, file=sys.stderr)
    chooser = picker.command() if local_session else None
    def compare_saved(body, allowed):
        return workspace.bookmarks(cfg, {**body, "action": "compare"}, allowed)

    assistant = assistance.Assistance(compare_saved if developer else None) if local_session else None
    picker_lock = threading.Lock()
    recent = []   # repos picked or analyzed during this local session

    def remember(repo):
        recent[:] = [repo] + [r for r in recent if r != repo][:19]

    class Handler(BaseHTTPRequestHandler):
        _NO_SECTION = object()
        _access_cache = {"at": 0.0, "section": _NO_SECTION}
        _access_lock = threading.Lock()

        def log_message(self, *a):
            pass

        def _access_section(self):
            """The policy's access section, cached for policy_ttl; unreadable fails closed."""
            src = cfg.get("policy")
            if not src or _default_missing(cfg):        # nothing saved yet is "no policy", not a broken one
                return None
            with self._access_lock:
                now = time.time()
                ttl = cfg.get("policy_ttl", 60)
                if self._access_cache["at"] and now - self._access_cache["at"] < ttl:
                    return self._access_cache["section"]
                try:
                    pol, _ = policy_mod.load(src, http=cfg.get("policy_http"))
                    section = pol.get("access")
                except Exception as e:
                    print(f"lenscheck: cannot read policy {src}: {e}", file=sys.stderr)
                    cached = self._access_cache["section"]
                    section = access_mod.FAIL_CLOSED if cached is self._NO_SECTION else cached
                # a failure is cached too, so a GitHub outage costs one slow read per ttl, not one per request
                self._access_cache["at"] = now
                self._access_cache["section"] = section
                return section

        def _who(self):
            if cfg.get("local_owner"):                  # your own machine, no proxy in front: you own it
                return {"user": "local", "email": None, "groups": [], "roles": ["admin"],
                        "caps": access_mod.caps(["admin"])}
            ident = access_mod.identity(self.headers, cfg.get("trust_proxy"))
            section = self._access_section()
            m = access_mod.mapping(section, cfg.get("pii_groups") or [],
                                   cfg.get("admin_groups") or [])
            roles = access_mod.roles(ident["groups"], m)
            return {**ident, "roles": roles,
                    "caps": access_mod.caps(roles, legacy=section is None)}

        def _redirect(self, location):
            try:
                self.send_response(302)
                self.send_header("Location", location)
                self.send_header("Content-Length", "0")
                self.end_headers()
            except (BrokenPipeError, ConnectionError):
                pass

        def _send(self, code, body, ctype):
            data = body if isinstance(body, bytes) else body.encode("utf-8")
            try:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionError):
                pass   # client disconnected before we finished (refresh / navigated away) — ignore

        def _json(self, code, obj):
            self._send(code, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8")

        def _authorized(self, g):
            if not cfg["token"]:
                return True
            got = g("token") or self.headers.get("X-Lenscheck-Token") or ""
            return hmac.compare_digest(got.encode(), cfg["token"].encode())    # constant-time

        def _repo_ok(self, repo):
            if not cfg["allowed"]:
                return True
            # match the RESOLVED path, so `<allowed>/../../home/x` can't ride an allowed substring; a URL is
            # matched without its ?query/#fragment (else `https://evil/x?<allowed>` would pass)
            target = repo.split("?")[0].split("#")[0] if is_url(repo) else os.path.realpath(repo)
            return any(a and a in target for a in cfg["allowed"])

        def _slug_ok(self, slug):
            """Hosted dashboard: may this server analyze `owner/name`? A repo of an allowed org, or (with no orgs
            configured) only one it already has cloned. Never a path or a URL."""
            from lenscheck.server import dashboard as dash
            if not isinstance(slug, str) or not dash.clone_path(cfg["clone_dir"], slug):
                return False
            orgs = [o.lower() for o in cfg.get("allowed_orgs") or []]
            if orgs:
                return slug.split("/", 1)[0].lower() in orgs
            return dash.is_cloned(cfg["clone_dir"], slug)

        def _clone_of(self, slug):
            """The local clone of an allowed `owner/name`, or None."""
            from lenscheck.server import dashboard as dash
            if not self._slug_ok(slug) or not dash.is_cloned(cfg["clone_dir"], slug):
                return None
            return dash.clone_path(cfg["clone_dir"], slug)

        def _local(self):
            return cfg.get("mode") == "local"

        def _repo_id_ok(self, rid):
            """May this server analyze `rid`? Hosted: an allowed owner/name. Local: a git repo on this machine, or a
            git URL, inside the allowlist when one is set."""
            if not self._local():
                return self._slug_ok(rid)
            if not isinstance(rid, str) or not rid or rid.startswith("-") or not self._repo_ok(rid):
                return False
            return is_url(rid) or jobs_mod.local_repo(rid) is not None

        def _repo_path(self, rid):
            """Where the repo an allowed id names is on disk (None until a job has cloned it)."""
            if not self._local():
                return self._clone_of(rid)
            return jobs_mod.local_repo(rid) if self._repo_id_ok(rid) else None

        def _canon(self):
            return jobs_mod.canon if self._local() else None

        def _same_origin(self):
            host, origin = self.headers.get("Host", ""), self.headers.get("Origin")
            return host in {f"{h}:{self.server.server_port}" for h in ("127.0.0.1", "localhost", "[::1]")} and (
                origin is None or origin == "http://" + host)

        def _workspace(self):
            try:
                with tracking.LOCK:
                    items = tracking.read(tracking.path(cfg))["items"]
                snapshot = workspace.summary(cfg, self._repo_ok, items)
            except ValueError as exc:
                return self._json(409, {"error": str(exc)})
            return self._json(200, snapshot)

        def _open_link(self, raw):
            if not local_session or not cfg.get("jobs"):
                return self._json(404, {"error": "Browser handoff requires the local app."})
            if self.headers.get("X-Lenscheck") != "1":
                return self._json(403, {"error": "missing X-Lenscheck header"})
            if not self._same_origin():
                return self._json(403, {"error": "Open links from the local app."})
            if self.headers.get_content_type() != "application/json":
                return self._json(415, {"error": "send application/json"})
            try:
                data = json.loads(raw)
            except (ValueError, RecursionError):
                data = None
            url = data.get("url") if isinstance(data, dict) else None
            if not _external_url(url):
                return self._json(400, {"error": "Only HTTPS links can open in the browser."})
            try:
                if webbrowser.open(url, new=2):
                    return self._json(200, {"opened": True})
            except (OSError, webbrowser.Error):
                pass
            return self._json(503, {"error": "Could not open your default browser."})

        def _pick_repo(self):
            if not chooser:
                return self._json(404, {"error": "Folder selection is unavailable. Enter a repository path."})
            if self.headers.get("X-Lenscheck") != "1":
                return self._json(403, {"error": "missing X-Lenscheck header"})
            if not self._same_origin():
                return self._json(403, {"error": "Open the picker from the local app."})
            if not picker_lock.acquire(blocking=False):
                return self._json(409, {"error": "A folder picker is already open."})
            try:
                folder = picker.choose(chooser)
            except subprocess.TimeoutExpired:
                return self._json(408, {"error": "Folder selection timed out. Try again."})
            except (OSError, subprocess.CalledProcessError, UnicodeError):
                return self._json(503, {"error": "Could not open the folder picker. Enter a repository path."})
            finally:
                picker_lock.release()
            if not folder:
                return self._json(200, {"repo": None})
            if not self._repo_ok(folder):
                return self._json(403, {"error": "This repository is outside the allowed paths."})
            repo = None if is_url(folder) else jobs_mod.local_repo(folder)
            if not repo or git_toplevel(repo) != repo:
                return self._json(400, {"error": "Choose the root folder of a Git repository."})
            remember(repo)
            return self._json(200, {"repo": repo})

        def _job_specs(self, kind, params):
            specs = jobs_mod.job_specs(kind, params, self._repo_id_ok, self._canon())
            # Both first visits and explicit refreshes use the saved desktop preference.
            # Never accept an incremental flag from a job request.
            if developer and kind == "map":
                spec = specs[0]
                if not spec["branch"] and not is_url(spec["repo"]):
                    spec["reuse"] = workspace.read(cfg).get("incremental_analysis") is True
            return specs

        def _job_get(self, path, g):
            """The analysis routes (both modes). A page gets the last saved result at once; a background job
            refreshes it (see jobs.py). True when the path was one of these."""
            jobs = cfg["jobs"]
            who = self._who()
            name = who["email"] or who["user"] or ""

            def specs_for(kind, params):
                try:
                    return self._job_specs(kind, params)
                except ValueError as e:
                    self._json(400, {"error": str(e)})

            def view(spec):
                if self._local() and spec.get("repo"):
                    remember(spec["repo"])
                try:
                    if developer and spec["kind"] == "map" and g("cached") == "1":
                        return jobs.view(spec, name, start=False)
                    return jobs.view(spec, name)
                except ValueError as e:                       # a branch or ref this clone does not have
                    return {"state": "failed", "error": str(e), "data": None, "sha": None, "latest_sha": None,
                            "computed_at": None, "took_s": None, "job": None}

            if path == "/api/audit":
                self._audit(g, view)
            elif path == "/api/map":
                specs = specs_for("map", {"repo": g("repo"), "branch": g("branch") or g("ref")})
                if specs is None:
                    return True
                v = view(specs[0])
                if g("app") and v.get("data"):
                    v["data"] = {**v["data"], "apps": [a for a in v["data"]["apps"] if a["app"] == g("app")]}
                self._json(200, v)
            elif path == "/api/review":
                specs = specs_for("review", {k: g(k) for k in ("repo", "base", "head", "merge", "commit", "pr",
                                                               "others", "worktree")})
                if specs is None:
                    return True
                self._json(200, view(specs[0]))
            elif path == "/api/crossrepo":
                specs = specs_for("crossrepo", {"repos": g("repos"), "writes_only": g("writes_only") == "1"})
                if specs is None:
                    return True
                self._json(200, view(specs[0]))
            elif path == "/api/invariants":            # the rules a repo already follows, saved + Refresh
                specs = specs_for("invariants", {"repo": g("repo")})
                if specs is None:
                    return True
                v = view(specs[0])
                v["can_confirm"], v["confirm_note"] = self._confirm_state(who)
                if self._local() and v.get("data"):       # local: the rules file Confirm writes counts as confirmed
                    v["data"] = dict(v["data"], confirmed_ids=sorted(
                        set(v["data"].get("confirmed_ids") or []) | set(_confirmed_in(cfg["invariants"]))))
                self._json(200, v)
            elif path == "/api/blame":
                specs = specs_for("blame", {"repo": g("repo"), "id": g("id"), "route": g("route")})
                if specs is None:
                    return True
                self._json(200, view(specs[0]))
            elif path == "/api/tracked":
                self._tracked_get()
            elif path.startswith("/api/jobs/"):
                job = jobs.get_job(path[len("/api/jobs/"):])
                self._json(200 if job else 404, job or {"error": "unknown job"})
            elif path == "/api/repos" and self._local():   # this server's repo and the ones analyzed lately
                known = [r for r in [jobs_mod.canon(cfg["repo"]) if cfg.get("repo") else None] + recent if r]
                if developer:
                    known = [r["repo"] for r in workspace.read(cfg)["repos"]] + known
                self._json(200, {"cloned": [r for r in dict.fromkeys(known) if self._repo_ok(r)],
                                 "mode": "local", "folder_picker": bool(chooser)})
            elif path == "/api/repos":
                from lenscheck.server import dashboard as dash
                cloned = sorted(f"{o}/{r}" for o in (os.listdir(cfg["clone_dir"]) if os.path.isdir(cfg["clone_dir"]) else [])
                                for r in os.listdir(os.path.join(cfg["clone_dir"], o))
                                if dash.is_cloned(cfg["clone_dir"], f"{o}/{r}") and self._slug_ok(f"{o}/{r}"))
                self._json(200, {"cloned": cloned, "allowed_orgs": cfg.get("allowed_orgs") or []})
            elif path in ("/api/refs", "/api/prs", "/api/source"):
                repo = g("repo")
                if not self._repo_id_ok(repo):
                    return self._json(403, {"error": "repo not available here"}) or True
                clone, local = self._repo_path(repo), self._local()
                if path == "/api/refs":
                    if not clone:
                        return self._json(200, {"repo": repo, "cloned": False, "branches": [], "commits": []}) or True
                    self._json(200, {"repo": repo, "cloned": True, "branches": jobs_mod.branches(clone, local),
                                     "commits": diff_pr.list_commits(clone, int(g("n", "50"))),
                                     "default": jobs_mod.default_branch(clone, local),
                                     "current": current_branch(clone) if local else None})
                elif not clone:
                    self._json(404, {"error": "repo not cloned yet — add it first"})
                elif path == "/api/prs":
                    self._json(200, {"repo": repo, "prs": diff_pr.list_merges(clone, int(g("n", "30")))})
                else:
                    if not g("path"):
                        return self._json(400, {"error": "no path given"}) or True
                    ref = g("ref") or "HEAD"
                    self._json(200, source_snippet(clone, ref, g("path"),
                                                   int(g("line", "1")), int(g("ctx", "6"))))
            else:
                return False
            return True

        def _audit(self, g, view):
            """What is risky on these branches now: every saved audit's rows, with accepted findings applied from
            the settings at read time (accepting needs no recompute), NEW against an optional base branch, and
            "shared with" from a cross-repo result of the same repos. Low rows are counted, not listed."""
            from lenscheck.server import dashboard as dash
            one = g("repo") and g("repo") + ("@" + g("branch") if g("branch") else "")
            try:
                pairs = jobs_mod.audit_targets(g("targets") or one, self._repo_id_ok, self._canon())
            except ValueError as e:
                return self._json(400, {"error": str(e)})
            pol, pol_error = None, None
            if cfg.get("policy") and not _default_missing(cfg):
                try:
                    pol, _ = policy_mod.load(cfg["policy"], http=cfg.get("policy_http"))
                except Exception as e:                # unreadable settings accept nothing, and say so
                    pol_error = str(e)
            targets, rows = [], []
            for spec, base in pairs:
                v = view(spec)
                mine = jobs_mod.audit_rows(spec["repo"], spec["branch"], v.get("sha"), v.get("data"))
                t = {"repo": spec["repo"], "branch": spec["branch"], "history": v.get("history"),
                     **{k: v.get(k) for k in ("state", "sha", "latest_sha", "computed_at", "took_s", "job", "error")}}
                if base:
                    bv = view(base)
                    t["base"] = {"branch": base["branch"], "state": bv["state"], "sha": bv.get("sha"),
                                 "error": bv.get("error"), "job": bv.get("job")}
                    if bv.get("data") is not None:
                        seen = {jobs_mod.row_key(r) for r in jobs_mod.audit_rows(base["repo"], base["branch"],
                                                                                 bv.get("sha"), bv["data"])}
                        for r in mine:
                            r["new"] = jobs_mod.row_key(r) not in seen
                acc = policy_mod.accepted_for(pol, spec["repo"]) if pol else {}
                for r in mine:
                    e = acc.get((r.get("rule") or dash._accepted_rule(r), r["route"]))
                    if e:
                        r["accepted"] = {k: e.get(k) for k in ("reason", "by", "at", "until")}
                targets.append(t)
                rows += mine
            cross = None
            if g("cross") == "1" and len(pairs) >= 2:
                spec = jobs_mod.job_specs("crossrepo", {"repos": [s["repo"] + ("@" + s["branch"] if s["branch"] else "")
                                                                  for s, _ in pairs]}, self._repo_id_ok,
                                                 self._canon())[0]
                cv = view(spec)
                jobs_mod.mark_shared(rows, cv.get("data"))
                cross = {k: cv.get(k) for k in ("state", "sha", "computed_at", "error", "job")}
            totals = {}
            for r in rows:
                if not r.get("accepted"):
                    totals[r["sev"]] = totals.get(r["sev"], 0) + 1
            rows = [r for r in rows if r["sev"] != map_repo.LOW]
            rows.sort(key=lambda r: (map_repo.SEV_ORDER[r["sev"]], bool(r.get("accepted")), r["repo"], r["route"]))
            self._json(200, {"targets": targets, "findings": rows, "totals": totals, "cross": cross,
                             "policy_error": pol_error})

        def _confirm_state(self, who):
            """(may this person confirm a rule here, and if not, why). Hosted, Confirm opens a PR in the repo; local,
            it writes the rules file this server was started with."""
            if developer:
                return False, "Repository rules are read-only in the desktop app."
            if "propose_rules" not in who["caps"]:
                return False, "Confirming a rule needs the lead or admin role."
            if self._local():
                if not cfg["invariants"] or is_url(cfg["invariants"]):
                    return False, "Confirm writes a rules file: start lenscheck serve with --invariants <path.json>."
                return True, ""
            if not (cfg.get("repo_http") or os.environ.get("LENSCHECK_REPO_WRITE_TOKEN")):
                return False, ("Confirm opens a pull request in the repo: set LENSCHECK_REPO_WRITE_TOKEN "
                               "(contents + pull requests) where the dashboard runs.")
            return True, ""

        def _confirm(self, raw):
            """Confirm a discovered rule; the candidate comes from the saved discovery, never from the request body.
            Hosted: a pull request in that repo adding it to .lenscheck/invariants.json. Local: it goes into the
            rules file this server was started with (--invariants); a request never names a path."""
            import base64
            import functools
            if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                return self._json(415, {"error": "send application/json"})
            if self.headers.get("X-Lenscheck") != "1":
                return self._json(403, {"error": "missing X-Lenscheck header"})
            who = self._who()
            ok, why = self._confirm_state(who)
            if not ok:
                return self._json(403 if "propose_rules" not in who["caps"] else 400, {"error": why})
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                return self._json(400, {"error": "send a JSON object"})
            repo, rule = (body or {}).get("repo"), (body or {}).get("id")
            clone = self._repo_path(repo) if isinstance(repo, str) else None
            if not clone:
                return self._json(403, {"error": "repo not available here"})
            canon = self._canon()
            rec = cfg["jobs"].store.get(*jobs_mod.target({"kind": "invariants", "repo": canon(repo) if canon else repo}))
            cand = next((c for c in ((rec or {}).get("data") or {}).get("candidates") or [] if c.get("id") == rule), None)
            if cand is None:
                return self._json(404, {"error": f"no discovered rule {rule!r} — discover the repo's rules first"})
            editor = who["email"] or who["user"] or "someone"
            if self._local():
                return self._confirm_to_file(rule, cand, editor)
            http = cfg.get("repo_http") or functools.partial(policy_mod.github_http,
                                                              token=os.environ["LENSCHECK_REPO_WRITE_TOKEN"])
            ref = jobs_mod.default_branch(clone) or "main"
            path = ".lenscheck/invariants.json"
            try:
                status, resp = http("GET", f"{policy_mod.API}repos/{repo}/contents/{path}?ref={ref}")
                if status == 404:
                    existing, file_sha = [], None
                elif 200 <= status < 300:
                    existing = json.loads(base64.b64decode(resp.get("content") or "").decode("utf-8") or "[]")
                    file_sha = resp.get("sha")
                else:
                    return self._json(502, {"error": f"GitHub {status} reading {path}: {resp.get('message', '')}"})
                if not isinstance(existing, list):
                    return self._json(409, {"error": f"{path} is not a list of rules — fix it by hand first"})
                if any(isinstance(c, dict) and c.get("id") == rule and c.get("confirmed") for c in existing):
                    return self._json(409, {"error": "that rule is already confirmed"})
                merged = inv_mod.merge_corpus(existing, [inv_mod.confirm_candidate(cand, owner=editor)])
                res = policy_mod.open_file_pr(
                    http, repo, path, ref, json.dumps(merged, indent=2, ensure_ascii=False) + "\n",
                    f"Lenscheck: confirm the rule {rule}",
                    f"Confirmed from the Lenscheck dashboard by {editor}: {cand.get('statement', '')}\n\n"
                    "Merge to enforce it on every review. Endpoints that break it today are kept as known "
                    "exceptions, so only new breaks fire.", file_sha=file_sha, branch_prefix="lenscheck-rules/",
                    what="rules")
            except (ValueError, UnicodeDecodeError) as e:
                return self._json(409, {"error": f"{path} is not valid JSON: {e}"})
            except policy_mod.PolicyError as e:
                return self._json(502, {"error": str(e)})
            print(json.dumps({"audit": "confirm_rule", "repo": repo, "rule": rule, "by": editor, "pr": res.get("pr"),
                              "at": datetime.now(timezone.utc).isoformat()}), flush=True)
            return self._json(200, res)

        def _confirm_to_file(self, rule, cand, editor):
            """Local Confirm: the rule goes into the --invariants file, written whole (tmp + replace) so a crash
            never leaves half a file. A file that is not a list of rules is left for a person to fix."""
            path = cfg["invariants"]
            try:
                existing = _read_corpus(path)
            except (OSError, ValueError) as e:
                return self._json(409, {"error": f"{path} is not valid JSON: {e}"})
            if not isinstance(existing, list):
                return self._json(409, {"error": f"{path} is not a list of rules — fix it by hand first"})
            if any(isinstance(c, dict) and c.get("id") == rule and c.get("confirmed") for c in existing):
                return self._json(409, {"error": "that rule is already confirmed"})
            merged = inv_mod.merge_corpus(existing, [inv_mod.confirm_candidate(cand, owner=editor)])
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
            with open(path + ".tmp", "w", encoding="utf-8") as f:
                f.write(json.dumps(merged, indent=2, ensure_ascii=False) + "\n")
            os.replace(path + ".tmp", path)
            return self._json(200, {"ok": True, "id": rule, "file": path,
                                    "confirmed_ids": _confirmed_in(path)})

        def _config_state(self, who):
            """(may this person propose a repo's `.lenscheck/config.json` here, and if not, why). Hosted only: it opens
            a PR, which a review reads only once merged (the base's config, D28)."""
            if self._local():
                return False, f"Edit {CONFIG_PATH} in the repo, commit it, then refresh."
            if "propose_rules" not in who["caps"]:
                return False, "Changing a repo's Lenscheck config needs the lead or admin role."
            if not (cfg.get("repo_http") or os.environ.get("LENSCHECK_REPO_WRITE_TOKEN")):
                return False, ("Saving opens a pull request in the repo: set LENSCHECK_REPO_WRITE_TOKEN "
                               "(contents + pull requests) where the dashboard runs.")
            return True, ""

        def _save_repo_config(self, raw):
            """Propose a repo's `.lenscheck/config.json` from the Settings page as a pull request, never a push. It is
            checked like the engine reads it, so a PR never carries a config the engine would ignore."""
            import functools
            if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                return self._json(415, {"error": "send application/json"})
            if self.headers.get("X-Lenscheck") != "1":
                return self._json(403, {"error": "missing X-Lenscheck header"})
            who = self._who()
            ok, why = self._config_state(who)
            if not ok:
                return self._json(403 if "propose_rules" not in who["caps"] else 400, {"error": why})
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                return self._json(400, {"error": "send a JSON object"})
            repo, new = (body or {}).get("repo"), (body or {}).get("config")
            clone = self._repo_path(repo) if isinstance(repo, str) else None
            if not clone:
                return self._json(403, {"error": "repo not available here"})
            try:
                check_config(new)
                unknown = sorted(set(new) - {"auth", *CONFIG_LISTS})
                if unknown:
                    raise ValueError(f"unknown keys {unknown}")
            except ValueError as e:
                return self._json(400, {"error": f"{CONFIG_PATH}: {e}"})
            editor = who["email"] or who["user"] or "someone"
            http = cfg.get("repo_http") or functools.partial(policy_mod.github_http,
                                                              token=os.environ["LENSCHECK_REPO_WRITE_TOKEN"])
            ref = jobs_mod.default_branch(clone) or "main"
            path = CONFIG_PATH.replace(os.sep, "/")
            try:
                status, resp = http("GET", f"{policy_mod.API}repos/{repo}/contents/{path}?ref={ref}")
                if status != 404 and not 200 <= status < 300:
                    return self._json(502, {"error": f"GitHub {status} reading {path}: {resp.get('message', '')}"})
                res = policy_mod.open_file_pr(
                    http, repo, path, ref, json.dumps(new, indent=2, ensure_ascii=False) + "\n",
                    "Lenscheck: update the repo config",
                    f"Proposed from the Lenscheck dashboard by {editor}.\n\n"
                    f"`{path}` tells Lenscheck what this repo's auth checks, personal-data fields and money words are. "
                    "A `login` entry can lower a finding (the PR comment always says so), so review it like code. "
                    "Reviews read it once it is merged.",
                    file_sha=resp.get("sha") if status != 404 else None, branch_prefix="lenscheck-config/",
                    what="config")
            except policy_mod.PolicyError as e:
                return self._json(502, {"error": str(e)})
            print(json.dumps({"audit": "repo_config_proposed", "repo": repo, "by": editor, "pr": res.get("pr"),
                              "at": datetime.now(timezone.utc).isoformat()}), flush=True)
            return self._json(200, res)

        # ---- tracked findings: mark one, mark it resolved, recheck that it is gone ----------------------------

        def _tracked_get(self):
            """Every tracked finding. A recheck whose audit has finished is settled here (its verdict written)."""
            path = tracking.path(cfg)
            with tracking.LOCK:
                try:
                    data = tracking.read(path)
                except ValueError as e:
                    return self._json(500, {"error": str(e)})
                if any([self._settle_recheck(it) for it in data["items"]]):
                    dash_write(path, data)
            return self._json(200, {"items": data["items"]})

        def _settle_recheck(self, item):
            """Only complete audits can verify a fix. Desktop results must also match the requested
            job and current checkout, including after a restart."""
            rc = item.get("recheck") or {}
            if rc.get("state") != "pending":
                return False
            jobs = cfg["jobs"]
            job = jobs.get_job(rc["job"]) if rc.get("job") else None
            if job and job["state"] in ("queued", "running"):
                return False
            spec = {"kind": "audit", "repo": item["repo"], "branch": item.get("branch") or None}
            rec = jobs.store.get(*jobs_mod.target(spec))
            if job and job["state"] == "failed":
                rc.update(state="done", verdict="failed", error=job["error"], at=jobs_mod._now())
            elif rec and not tracking.can_verify(jobs, spec, rec, rc.get("job"), desktop=developer):
                rc.update(state="done", verdict="failed", at=jobs_mod._now(),
                          error="Audit incomplete, stale or superseded. Check unread files and press Recheck again.")
                item["status"] = "open"
            elif rec and (job or rec.get("computed_at", "") >= rc["asked_at"]):
                rows = jobs_mod.audit_rows(item["repo"], item.get("branch"), rec["sha"], rec["data"])
                rc.update(state="done", sha=rec["sha"], at=jobs_mod._now(), **jobs_mod.recheck_verdict(item, rows))
                if rc["verdict"] == "still":
                    if item["status"] != "open":
                        item["status"] = "open"           # a resolved finding the code still has is open again
                elif item["status"] != "verified":
                    item["status"] = "verified"
            else:
                rc.update(state="done", verdict="failed", at=jobs_mod._now(),
                          error="the server restarted during the recheck: press Recheck again")
            item["history"].append({"at": rc["at"], "by": "recheck", "event": rc["verdict"],
                                    "detail": rc.get("error") or f"{rc.get('sev') or ''} {rc.get('why') or ''} @ "
                                                                  f"{(rc.get('sha') or '')[:7]}".strip()})
            return True

        def _tracked_post(self, raw):
            """track · resolve · reopen · remove · recheck one finding (engineer role, like the Audit it comes from)."""
            if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                return self._json(415, {"error": "send application/json"})
            if self.headers.get("X-Lenscheck") != "1":
                return self._json(403, {"error": "missing X-Lenscheck header"})
            who = self._who()
            if "risky" not in who["caps"]:
                return self._json(403, {"error": "this needs the engineer role — ask an admin"})
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                return self._json(400, {"error": "send a JSON object"})
            if not isinstance(body, dict):
                return self._json(400, {"error": "send a JSON object"})
            action, by, now = body.get("action"), who["email"] or who["user"] or "someone", jobs_mod._now()
            path = tracking.path(cfg)
            with tracking.LOCK:
                try:
                    data = tracking.read(path)
                except ValueError as e:                   # never overwrite a file we could not read
                    return self._json(409, {"error": str(e)})
                items = data["items"]
                if action == "track":
                    repo, row = body.get("repo"), body.get("row")
                    if not isinstance(repo, str) or not self._repo_id_ok(repo):
                        return self._json(403, {"error": "repo not available here"})
                    if not isinstance(row, dict) or row.get("kind") not in ("endpoint", "rule") \
                            or row.get("sev") not in map_repo.SEV_ORDER or not isinstance(row.get("route"), str):
                        return self._json(400, {"error": "row needs kind, route and sev"})
                    repo = self._canon()(repo) if self._canon() else repo
                    branch = body.get("branch") if isinstance(body.get("branch"), str) else ""
                    item = {k: str(row.get(k) or "")[:500] for k in ("kind", "route", "handler", "rule", "why", "loc")}
                    item.update(repo=repo, branch=branch, sev=row["sev"], sha=str(body.get("sha") or "")[:40],
                                status="open", by=by, at=now, note="", recheck=None,
                                history=[{"at": now, "by": by, "event": "tracked", "detail": f"{row['sev']} {item['why']}"}])
                    item["id"] = tracking.identity(item)
                    if any(it["id"] == item["id"] for it in items):
                        return self._json(409, {"error": "already tracked"})
                    items.append(item)
                else:
                    item = next((it for it in items if it["id"] == body.get("id")), None)
                    if item is None:
                        return self._json(404, {"error": "no tracked finding with that id"})
                    if action == "resolve":
                        item.update(status="resolved", note=str(body.get("note") or "")[:500])
                        item["history"].append({"at": now, "by": by, "event": "resolved", "detail": item["note"]})
                    elif action == "reopen":
                        item["status"] = "open"
                        item["history"].append({"at": now, "by": by, "event": "reopened", "detail": ""})
                    elif action == "remove":
                        items.remove(item)
                    elif action == "recheck":
                        try:
                            spec = jobs_mod.job_specs("audit", {"repo": item["repo"], "branch": item["branch"] or None},
                                                      self._repo_id_ok, self._canon())[0]
                        except ValueError as e:
                            return self._json(400, {"error": str(e)})
                        job, why = cfg["jobs"].submit(spec, by, force=True)
                        if why == "throttled":
                            return self._json(429, {"error": "rechecked a moment ago — try again in a minute"})
                        item["recheck"] = {"state": "pending", "job": (job or {}).get("id"), "asked_at": now, "by": by}
                        item["history"].append({"at": now, "by": by, "event": "recheck asked", "detail": ""})
                    else:
                        return self._json(400, {"error": "action: track, resolve, reopen, remove or recheck"})
                dash_write(path, data)
            print(json.dumps({"audit": f"tracked_{action}", "id": item["id"], "repo": item["repo"],
                              "route": item["route"], "by": by, "at": now}), flush=True)
            return self._json(200, {"items": items})

        def _post_jobs(self, raw):
            """Refresh: queue the job(s) that recompute a saved result (fetching the newest commits first)."""
            if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                return self._json(415, {"error": "send application/json"})
            if self.headers.get("X-Lenscheck") != "1":
                return self._json(403, {"error": "missing X-Lenscheck header"})
            who = self._who()
            if "risky" not in who["caps"]:
                return self._json(403, {"error": "this needs the engineer role — ask an admin"})
            try:
                body = json.loads(raw or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("send a JSON object")
                if body.get("explain"):
                    return self._json(403, {"error": "Preview an explanation and send it separately."})
                if developer and body.get("kind") not in workspace.KINDS:
                    return self._json(403, {"error": "This action is unavailable in the desktop app."})
                specs = self._job_specs(body.get("kind"), body)
            except ValueError as e:
                return self._json(400, {"error": str(e)})
            name = who["email"] or who["user"] or ""
            out = []
            for spec in specs:
                try:
                    runner = cfg["jobs"]
                    if developer and spec["kind"] in ("audit", "map", "review"):
                        # A new local revision is independent of a recent scan of the previous revision.
                        job, why = runner.submit(spec, name)
                        if why == "fresh":
                            job, why = runner.submit(spec, name, force=True)
                    else:
                        job, why = runner.submit(spec, name, force=True)
                except ValueError as e:                       # a branch or ref this clone does not have
                    job, why = None, str(e)
                out.append({"repo": spec.get("repo"), "branch": spec.get("branch"), "job": job, "note": why})
            return self._json(202, {"jobs": out})

        def _flow(self, path, g):
            """Flow: a repo this server may analyze (hosted: owner/name only, never a server path), traced at a commit
            (local: or the working tree) by a background job, saved and refreshed on demand like every analysis."""
            from lenscheck.repo import flow as flow_mod
            repo = g("repo")
            if not isinstance(repo, str) or not self._repo_id_ok(repo):
                return self._json(400, {"error": "flow needs a repo this server may analyze"
                                                 + ("" if self._local() else " (owner/name)")})
            if path == "/api/flow/candidates":          # the saved journeys, and entrypoints to suggest
                clone = self._repo_path(repo)
                if not clone:
                    return self._json(404, {"error": "repo not cloned yet — add it first"})
                js = {}                                  # by file name: .lenscheck/journeys wins, as the job reads it
                for folder in (os.path.join(".lenscheck", "journeys"), ".flows"):
                    for j in flow_mod.list_journeys(os.path.join(clone, folder)):
                        js.setdefault(os.path.basename(j["file"]), {**j, "file": os.path.basename(j["file"])})
                entries = [{k: c.get(k, "") for k in ("kind", "route", "handler")} for c in flow_mod.candidates(clone)] \
                    if self._local() else []             # hosted: the Flow catalog lists them
                return self._json(200, {"repo": repo, "entries": entries, "journeys": list(js.values())})
            params = {k: g(k) for k in ("repo", "branch", "q", "journey", "pick", "others")}
            try:
                spec = jobs_mod.job_specs("flow", params, self._repo_id_ok, self._canon())[0]
            except ValueError as e:
                return self._json(400, {"error": str(e)})
            who = self._who()
            try:
                return self._json(200, cfg["jobs"].view(spec, who["email"] or who["user"] or ""))
            except ValueError as e:                       # a branch this clone does not have
                return self._json(200, {"state": "failed", "error": str(e), "data": None, "sha": None,
                                        "latest_sha": None, "computed_at": None, "took_s": None, "job": None})

        def do_GET(self):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            g = lambda k, d=None: (q.get(k) or [d])[0]  # noqa: E731
            path = u.path
            bp = cfg["base_path"]
            if bp and path.startswith(bp):
                path = path[len(bp):] or "/"
            if developer and path in ("/api/dashboard", "/api/policy", "/api/audit"):
                return self._json(404, {"error": "This view is unavailable in the desktop app."})
            if developer and path.startswith("/api/") and not self._same_origin():
                return self._json(403, {"error": "Open this view in the desktop app."})
            if cfg.get("app") == "dashboard":
                allowed = {"/", "", "/index.html", "/dashboard", "/dashboard.html", "/flow", "/flow.html", "/glossary.js",
                           "/graph.js", "/flow.js", "/diffview.js", "/healthz", "/api/dashboard", "/api/config",
                           "/api/policy"}
                if cfg.get("jobs"):                      # the analysis tools, behind the engineer role below
                    allowed |= {"/app", "/app.html", "/map", "/map.html", "/crossrepo", "/crossrepo.html",
                                "/jobs.js", "/api/flow", "/api/flow/candidates", *JOB_API, *VIEW_FILES}
                if path not in allowed and not (cfg.get("jobs") and path.startswith("/api/jobs/")):
                    return self._json(404, {"error": "not found"})
            try:
                page = "/" if path in ("", "/index.html") else path[:-5] if path.endswith(".html") else path
                if page in OLD_PAGES:                    # an old page or link: the matching view of the dashboard
                    view, keys = OLD_PAGES[page]
                    params = {new: os.path.basename(g(old)) if old == "journey" else g(old)
                              for old, new in keys.items() if g(old)}
                    if page == "/" and not params:       # `lenscheck serve --pr 12` opens that report
                        params = dict(cfg.get("preload") or {})
                    token = ("?" + urlencode({"token": g("token")})) if g("token") else ""
                    to = f"#{view}?{urlencode(params)}" if params else "" if page == "/" else f"#{view}"
                    return self._redirect(f"{bp or ''}/dashboard{token}{to}")
                if path in ("/dashboard", "/dashboard.html"):
                    with open(os.path.join(HERE, "web", "dashboard.html"), encoding="utf-8") as f:
                        html = f.read()
                    if local_session:
                        html = html.replace('<!-- local assistance -->', '<script src="assistance.js"></script>')
                    if developer:
                        html = html.replace('<html lang="en">', '<html lang="en" data-shell="app" data-profile="desktop">')
                        html = html.replace('<!-- desktop assets -->', '<script src="library.js"></script><script src="desktop.js"></script>')
                    return self._send(200, html, "text/html; charset=utf-8")
                if developer and path in ("/desktop.js", "/library.js"):
                    with open(os.path.join(HERE, "web", path[1:]), "rb") as f:
                        return self._send(200, f.read(), "application/javascript; charset=utf-8")
                if local_session and path == "/assistance.js":
                    with open(os.path.join(HERE, "web", "assistance.js"), "rb") as f:
                        return self._send(200, f.read(), "application/javascript; charset=utf-8")
                if path == "/jobs.js":          # the shared "show the saved result, refresh in the background" helper
                    return self._send(200, open(os.path.join(HERE, "web", "jobs.js"), "rb").read(),
                                      "application/javascript; charset=utf-8")
                if path in VIEW_FILES:
                    return self._send(200, open(os.path.join(HERE, "web", path.lstrip("/")), "rb").read(),
                                      "application/javascript; charset=utf-8")
                if path in ("/glossary.js", "/graph.js", "/flow.js", "/diffview.js"):   # shared page scripts
                    return self._send(200, open(os.path.join(HERE, "web", path[1:]), "rb").read(),
                                      "application/javascript; charset=utf-8")
                if path == "/healthz":
                    return self._json(200, {"ok": True, "profile": "desktop"} if developer else {"ok": True})

                # pre-baked demos are public (no token, no engine) — served before the auth gate
                if path == "/api/demos":
                    return self._json(200, {"demos": [
                        {"id": e["id"], "title": e.get("title", e["id"]),
                         "repo": e.get("repo"), "pr": e.get("pr")} for e in cfg["demos"].values()]})
                if path == "/api/review" and g("demo"):
                    e = cfg["demos"].get(g("demo"))
                    if not e:
                        return self._json(404, {"error": f"unknown demo {g('demo')!r}"})
                    try:
                        with open(os.path.join(cfg["demo_dir"], e["file"]), encoding="utf-8") as f:
                            return self._send(200, f.read(), "application/json; charset=utf-8")
                    except OSError:
                        return self._json(500, {"error": "demo file missing"})

                if path.startswith("/api/") and not self._authorized(g):
                    return self._json(401, {"error": "unauthorized — append ?token=…"})
                # these values end up in a git argv, where a leading "-" is parsed as an OPTION
                # (`base=--output=/x` → `git diff --output=/x` writes a file). No real ref, sha, path or
                # URL starts with "-", so refuse them here, at the trust boundary.
                for k in ("repo", "repos", "others", "base", "head", "merge", "commit", "ref", "pr", "schema",
                          "changed", "since", "crossrepo", "journey", "journeys", "follow"):
                    if any(v.strip().startswith("-") for v in (g(k) or "").split(",")):
                        return self._json(400, {"error": f"invalid {k}"})

                # a public demo server (no login, not on this machine) only shows its demos
                if cfg.get("demo_only") and path.startswith("/api/") and path != "/api/config":
                    if path == "/api/dashboard":        # no data here: the dashboard opens on the examples
                        return self._json(404, {"error": "not found"})
                    return self._json(403, {"error": "this server only shows demos"})
                # every analysis runs as a saved job (hosted and local alike)
                if cfg.get("jobs") and (path in JOB_API or path.startswith("/api/jobs/")):
                    if "risky" not in self._who()["caps"]:
                        return self._json(403, {"error": "this needs the engineer role — ask an admin"})
                    if self._job_get(path, g):
                        return

                if path == "/api/dashboard":
                    from lenscheck.server import dashboard as dashboard_mod
                    p = os.path.join(cfg.get("dashboard_dir") or dashboard_mod.default_out(), "dashboard.json")
                    try:
                        with open(p, encoding="utf-8") as f:
                            data = json.load(f)
                    except OSError:
                        return self._json(404, {"error": "no dashboard data yet — run: lenscheck dashboard refresh [REPO ...]"})
                    who = self._who()
                    caps = who["caps"]
                    if not caps:
                        return self._json(403, {"error": "no Lenscheck role for you here — ask an admin"})
                    if "pii" not in caps:
                        _restrict_pii(data)
                    if "risky" not in caps:
                        _restrict_risky(data)
                    if "trace" not in caps:
                        data["flows"] = []
                        data["journeys"] = []
                    try:                                    # disk use, from the worker's last prune
                        with open(os.path.join(os.path.dirname(p), "health.json"), encoding="utf-8") as f:
                            data["disk"] = json.load(f)
                    except (OSError, ValueError):
                        pass
                    data["viewer"] = {"pii": "pii" in caps, "pii_groups": cfg.get("pii_groups") or [],
                                      "token": bool(cfg.get("token")),
                                      "sso": bool(cfg.get("trust_proxy")),
                                      "user": who["user"], "email": who["email"],
                                      "roles": who["roles"], "caps": caps}
                    if "pii" in caps and cfg.get("trust_proxy"):
                        audit = {"audit": "pii_view", "user": who["user"], "email": who["email"],
                                 "at": datetime.now(timezone.utc).isoformat()}
                        print(json.dumps(audit), flush=True)
                    if "finding" in q:
                        if "risky" not in caps:
                            return self._json(403, {"error": "no endpoint detail for this role"})
                        return self._json(*_finding_page(data, g("repo"), g("finding"), g("offset"), g("generated_at")))
                    for repo in data.get("repos") or []:
                        for finding in (repo.get("invariants") or {}).get("findings") or []:
                            if "routes" in finding:
                                finding["routes"] = finding["routes"][:ROUTE_PAGE_SIZE]
                    return self._json(200, data)
                if path == "/api/policy":
                    who = self._who()
                    caps = who["caps"]
                    if not caps:
                        return self._json(403, {"error": "no Lenscheck role for you here — ask an admin"})
                    src = cfg.get("policy")
                    http = cfg.get("policy_http")
                    out = {"source": src or None, "kind": None, "policy": None, "sha": None,
                           "error": None, "can_edit": False, "can_edit_access": False,
                           "can_accept": False, "roles": who["roles"], "path": None,
                           "default": bool(cfg.get("policy_default")), "exists": True,
                           "editor": who["email"] or who["user"], "pending": [],
                           "history_url": None, "allowed_orgs": cfg.get("allowed_orgs") or []}
                    if not src:
                        out["error"] = "no branch rules configured — set LENSCHECK_POLICY"
                        return self._json(200, out)
                    out["can_edit"] = "propose_rules" in caps
                    out["can_edit_access"] = "edit_access" in caps
                    out["can_accept"] = "accept_findings" in caps
                    try:
                        s = policy_mod.parse_source(src)
                    except Exception as e:
                        out["error"] = str(e)
                        return self._json(200, out)
                    out["kind"] = s["kind"]
                    if s["kind"] == "file":
                        out["path"] = s["path"]
                    try:
                        if _default_missing(cfg):         # first visit: show the starter, the first Save writes it
                            out["exists"] = False
                            pol, sha = policy_mod.starter(), None
                        else:
                            pol, sha = policy_mod.load(src, http=http)
                    except Exception as e:
                        out["error"] = str(e)
                    else:
                        out["policy"], out["sha"] = pol, sha
                        if s["kind"] == "github":
                            out["history_url"] = (f"https://github.com/{s['repo']}/commits/"
                                                  f"{s['ref']}/{s['path']}")
                    try:
                        out["pending"] = policy_mod.pending(src, http=http)
                    except Exception:
                        out["pending"] = []
                    if g("repo") and out["policy"] is not None:
                        out["resolved"] = policy_mod.resolve(out["policy"], g("repo"), g("base"))
                    return self._json(200, out)
                if developer and path == "/api/workspace":
                    return self._workspace()
                if developer and path == "/api/config":
                    return self._json(200, {"mode": "local", "profile": "desktop", "views": workspace.VIEWS,
                                            "jobs": workspace.KINDS, "folder_picker": bool(chooser)})
                if path == "/api/config":
                    out = {"repo": "" if cfg.get("demo_only") else cfg["repo"],    # a public server: no paths of this machine
                           "hosted": bool(cfg.get("jobs")), "mode": cfg.get("mode"), "demo_only": bool(cfg.get("demo_only"))}
                    if cfg.get("mode") == "hosted" and "risky" in self._who()["caps"]:   # the Overview's Refresh state
                        out["dashboard_job"] = cfg["jobs"].current({"kind": "dashboard"})
                    if cfg.get("jobs") and not cfg.get("demo_only"):     # Settings → Repo config: can it open a PR?
                        out["repo_config"] = dict(zip(("ok", "note"), self._config_state(self._who())))
                    return self._json(200, out)
                if path in ("/api/flow", "/api/flow/candidates") and cfg.get("jobs"):
                    if "trace" not in self._who()["caps"]:
                        return self._json(403, {"error": "tracing code needs the engineer role"})
                    return self._flow(path, g)
                return self._json(404, {"error": "not found"})
            except (BrokenPipeError, ConnectionError):
                return   # client went away mid-request — don't try to write a 500 to a dead socket
            except Exception as e:
                traceback.print_exc()
                return self._json(500, {"error": str(e)})

        def do_POST(self):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            g = lambda k, d=None: (q.get(k) or [d])[0]  # noqa: E731
            path = u.path
            bp = cfg["base_path"]
            if bp and path.startswith(bp):
                path = path[len(bp):] or "/"
            if developer:
                if path not in ("/api/jobs", "/api/repos/pick", "/api/open", "/api/workspace", "/api/bookmarks", "/api/library", "/api/tracked", "/api/assist"):
                    return self._json(404, {"error": "Action unavailable in desktop mode."})
                if not self._same_origin() or self.headers.get("X-Lenscheck") != "1":
                    return self._json(403, {"error": "Request must come from the local app."})
            # the dashboard app never reaches the local corpus writer; hosted Confirm opens a PR instead
            hosted_post = cfg.get("jobs") and path in ("/api/invariants/confirm", "/api/repo-config", "/api/tracked")
            if cfg.get("app") == "dashboard" and path not in ("/api/policy", "/api/jobs") and not hosted_post:
                return self._json(404, {"error": "not found"})
            try:
                if not self._authorized(g):
                    return self._json(401, {"error": "unauthorized — append ?token=…"})
                length = int(self.headers.get("Content-Length") or 0)
                if (developer or path == "/api/assist") and not 0 <= length <= 65536:
                    return self._json(413, {"error": "Invalid request size."})
                if path == "/api/open" and not 0 <= length <= 16384:
                    return self._json(413, {"error": "Invalid link size."})
                raw = self.rfile.read(length) if length else b""

                if cfg.get("demo_only"):                # a public demo server: nothing here takes a write
                    return self._json(403, {"error": "this server only shows demos"})
                if path == "/api/assist":
                    if not assistant or not cfg.get("jobs"):
                        return self._json(404, {"error": "Assistance requires a local session."})
                    if not self._same_origin() or self.headers.get("X-Lenscheck") != "1":
                        return self._json(403, {"error": "Preview from the local app."})
                    if self.headers.get_content_type() != "application/json":
                        return self._json(415, {"error": "send application/json"})
                    try:
                        return self._json(200, assistant.handle(cfg["jobs"], json.loads(raw), self._repo_id_ok))
                    except (OSError, ValueError, RecursionError, subprocess.SubprocessError) as exc:
                        return self._json(400, {"error": str(exc)})
                if developer and path in ("/api/workspace", "/api/bookmarks", "/api/library"):
                    if self.headers.get_content_type() != "application/json":
                        return self._json(415, {"error": "send application/json"})
                    try:
                        handle = {"/api/workspace": workspace.change, "/api/bookmarks": workspace.bookmarks,
                                  "/api/library": library.handle}[path]
                        return self._json(200, handle(cfg, json.loads(raw), self._repo_ok))
                    except (ValueError, OSError) as exc:
                        return self._json(400, {"error": str(exc)})
                if path == "/api/open":
                    return self._open_link(raw)
                if path == "/api/repos/pick" and cfg.get("jobs"):
                    return self._pick_repo()
                if path == "/api/invariants/confirm" and cfg.get("jobs"):
                    return self._confirm(raw)
                if path == "/api/repo-config" and cfg.get("jobs"):
                    return self._save_repo_config(raw)
                if path == "/api/tracked" and cfg.get("jobs"):
                    return self._tracked_post(raw)
                if path == "/api/jobs" and cfg.get("jobs") and not cfg.get("demo_only"):
                    return self._post_jobs(raw)
                if path == "/api/policy":
                    ctype = self.headers.get("Content-Type") or ""
                    if not ctype.startswith("application/json"):
                        return self._json(415, {"error": "send application/json"})
                    if self.headers.get("X-Lenscheck") != "1":
                        return self._json(403, {"error": "missing X-Lenscheck header"})
                    who = self._who()
                    caps = who["caps"]
                    if not caps:
                        return self._json(403, {"error": "no Lenscheck role for you here — ask an admin"})
                    src = cfg.get("policy")
                    if not src:
                        return self._json(404, {"error": "no branch rules configured — set LENSCHECK_POLICY"})
                    try:
                        body = json.loads(raw.decode("utf-8") or "{}")
                    except (ValueError, UnicodeDecodeError):
                        return self._json(400, {"errors": ["body: not valid JSON"]})
                    if not isinstance(body, dict):
                        return self._json(400, {"errors": ["body: not valid JSON"]})
                    new = body.get("policy")
                    sha = body.get("sha")
                    errs = policy_mod.validate(new)
                    if errs:
                        return self._json(400, {"errors": errs})
                    allowed = cfg.get("allowed_orgs") or []
                    if allowed:
                        low_orgs = {o.lower() for o in allowed}
                        org_errs = []
                        for slug in new.get("monitor") or []:
                            if str(slug).split("/", 1)[0].lower() not in low_orgs:
                                org_errs.append(f"monitor: {slug} is not in the allowed orgs "
                                                f"({', '.join(allowed)})")
                        if org_errs:
                            return self._json(400, {"errors": org_errs})
                    http = cfg.get("policy_http")
                    try:
                        # nothing saved yet: an empty current file (a roles section in `new` still needs admin)
                        cur = {} if _default_missing(cfg) else policy_mod.load(src, http=http)[0]
                    except (policy_mod.PolicyError, ValueError):
                        # with no readable current file there's no roles section to compare against, so a
                        # lead could drop it and reopen everything: only an admin may replace it
                        if "edit_access" not in caps:
                            return self._json(403, {"error": "the current rules can't be read — "
                                                             "only an admin can replace them"})
                        cur = {}
                    except OSError as e:
                        return self._json(502, {"error": f"could not read the current rules: {e}"})
                    rules = any(new.get(k) != cur.get(k) for k in ("version", "default", "repos"))
                    admin_part = (new.get("access") != cur.get("access")
                                  or new.get("monitor") != cur.get("monitor"))
                    acc_part = new.get("accepted") != cur.get("accepted")
                    if not (rules or admin_part or acc_part):
                        rules = True            # an empty edit still needs the rule-proposing role
                    if rules and "propose_rules" not in caps:
                        return self._json(403, {"error": "proposing rule changes needs the lead or admin role"})
                    if admin_part and "edit_access" not in caps:
                        return self._json(403, {"error": "changing roles or monitored repos needs the admin role"})
                    if acc_part and "accept_findings" not in caps:
                        return self._json(403, {"error": "accepting findings needs the lead, security or admin role"})

                    editor = who["email"] or who["user"] or "dashboard"
                    today = datetime.now(timezone.utc).date().isoformat()
                    cur_acc = {}
                    for e in cur.get("accepted") or []:
                        if isinstance(e, dict):
                            cur_acc[(str(e.get("repo", "")).lower(), e.get("rule"), e.get("route"))] = e
                    for entry in new.get("accepted") or []:
                        if not isinstance(entry, dict):
                            continue
                        key = (str(entry.get("repo", "")).lower(), entry.get("rule"), entry.get("route"))
                        old = cur_acc.get(key)
                        if old is None or (old.get("reason"), old.get("until")) != (entry.get("reason"),
                                                                                    entry.get("until")):
                            entry["by"], entry["at"] = editor, today
                        else:
                            if "by" in old:
                                entry["by"] = old["by"]
                            else:
                                entry.pop("by", None)
                            if "at" in old:
                                entry["at"] = old["at"]
                            else:
                                entry.pop("at", None)
                    try:
                        res = policy_mod.save(src, new, sha, editor, http=http)
                    except policy_mod.Conflict as e:
                        return self._json(409, {"error": str(e)})
                    except policy_mod.PolicyError as e:
                        return self._json(400, {"errors": e.errors})
                    audit = {"audit": "policy_proposed", "user": who["user"], "email": who["email"],
                             "result": res.get("url") or res.get("sha"),
                             "at": datetime.now(timezone.utc).isoformat()}
                    print(json.dumps(audit), flush=True)
                    return self._json(200, res)
                return self._json(404, {"error": "not found"})
            except (BrokenPipeError, ConnectionError):
                return   # client went away mid-request — don't try to write a 500 to a dead socket
            except Exception as e:
                traceback.print_exc()
                return self._json(500, {"error": str(e)})
    return Handler


ROUTE_PAGE_SIZE = 200


def _finding_page(data, repo, finding, offset, generated_at):
    """Finding indexes are local to one repo in one saved dashboard snapshot."""
    try:
        index, start = int(finding), int(offset)
    except (TypeError, ValueError):
        return 400, {"error": "expected a finding index and route offset"}
    if min(index, start) < 0 or not repo or not generated_at:
        return 400, {"error": "invalid finding page"}
    if generated_at != data.get("generated_at"):
        return 409, {"error": "dashboard refreshed, reload to see the latest routes"}
    rec = next((r for r in data.get("repos") or [] if r.get("name") == repo), {})
    findings = (rec.get("invariants") or {}).get("findings") or []
    if index >= len(findings):
        return 404, {"error": "finding not found"}
    routes = findings[index].get("routes") or []
    return 200, {"routes": routes[start:start + ROUTE_PAGE_SIZE]}


def _restrict_pii(data):
    """Drop which-endpoint-handles-personal-data detail; the counts stay."""
    data["pii"] = []
    for r in data.get("repos") or []:
        for e in r.get("risky") or []:
            e["tags"] = [t for t in e.get("tags") or [] if t != "pii"]


def _restrict_risky(data):
    """Drop per-endpoint review detail; counts and risky_total stay."""
    for r in data.get("repos") or []:
        r["risky"] = []
        for f in (r.get("invariants") or {}).get("findings") or []:
            if "routes" in f:
                f["routes"] = []
    for p in data.get("prs") or []:
        review = p.get("review")
        if isinstance(review, dict):
            review["changes"] = []
            review["flow"] = None
            review["guards"] = []


LOOPBACK = ("127.0.0.1", "localhost", "::1")


def bind_rule(host, cfg, insecure=False):
    """None when this bind is fine; "demo_only" for a public demo server (no login, not this machine): it shows its
    demos and reads nothing else; "refuse" for any other server reachable from the network with no login."""
    if host in LOOPBACK or cfg.get("token") or cfg.get("trust_proxy") or insecure:
        return None
    return "demo_only" if cfg.get("app") != "dashboard" and cfg.get("demos") else "refuse"


def local_owner(host, trust_proxy):
    """Only this machine can reach the server and no SSO proxy speaks for users, so its user owns it."""
    return host in LOOPBACK and not trust_proxy


def policy_source(env_value, dashboard_dir):
    """(source, is_default): LENSCHECK_POLICY when set, else `<dashboard dir>/policy.json`."""
    if env_value:
        return env_value, False
    from lenscheck.server import dashboard as dashboard_mod
    return f"file:{os.path.join(dashboard_dir or dashboard_mod.default_out(), 'policy.json')}", True


def _default_missing(cfg):
    """The settings are the built-in default file and nothing has been saved there yet."""
    if not cfg.get("policy_default"):
        return False
    try:
        s = policy_mod.parse_source(cfg.get("policy") or "")
    except ValueError:
        return False
    return s["kind"] == "file" and not os.path.exists(s["path"])


def _norm_repo(r):
    return r if (not r or is_url(r)) else os.path.abspath(r)


def main(argv=None, app="full"):
    ap = argparse.ArgumentParser(description="Lenscheck web UI. Run inside a git repo to auto-select it.")
    ap.add_argument("--repo", default=os.environ.get("LENSCHECK_DEFAULT_REPO", ""),
                    help="repo path or URL (default: the git repo of the current directory)")
    ap.add_argument("--invariants", default=os.environ.get("LENSCHECK_INVARIANTS", ""))
    host_default = os.environ.get("HOST") or "127.0.0.1"         # this machine only, unless asked
    ap.add_argument("--host", default=host_default)
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8765")))
    # preload a review straight into the UI:
    ap.add_argument("--pr", help="open this GitHub PR number on load")
    ap.add_argument("--commit", help="open this commit's diff on load")
    ap.add_argument("--merge", help="open this merge commit on load")
    ap.add_argument("--base", help="open this base..head on load (with --head)")
    ap.add_argument("--head")
    ap.add_argument("--no-open", action="store_true", help="don't open a browser window")
    ap.add_argument("--insecure", action="store_true",
                    help="dashboard-only: allow an open bind with no proxy/token")
    ap.add_argument("--demo-dir", default=os.environ.get("LENSCHECK_DEMO_DIR", ""),
                    help="folder of pre-baked reviews (with manifest.json) to serve as demos")
    ap.add_argument("--desktop", action="store_true", help="open a local developer workspace")
    args = ap.parse_args(argv)
    if args.desktop:                  # the menu launcher's app.env and gh login, on every OS
        from lenscheck.server import desktop
        desktop.prepare_env()

    # auto-select the current git repo when no repo was given
    repo = args.repo or git_toplevel(os.getcwd())

    preload = {k: v for k, v in {"pr": args.pr, "commit": args.commit, "merge": args.merge,
                                 "base": args.base, "head": args.head}.items() if v}

    cfg = {
        "repo": _norm_repo(repo),
        "invariants": _norm_repo(args.invariants),
        "token": os.environ.get("LENSCHECK_TOKEN", ""),
        "allowed": [s.strip() for s in os.environ.get("LENSCHECK_ALLOWED_REPOS", "").split(",") if s.strip()],
        "base_path": os.environ.get("LENSCHECK_BASE_PATH", "").rstrip("/"),
        "dashboard_dir": os.environ.get("LENSCHECK_DASHBOARD_DIR", ""),
        "pii_groups": [s.strip() for s in os.environ.get("LENSCHECK_PII_GROUPS", "").split(",") if s.strip()],
        "trust_proxy": os.environ.get("LENSCHECK_TRUST_PROXY") == "1",
        "admin_groups": [s.strip() for s in os.environ.get("LENSCHECK_ADMIN_GROUPS", "").split(",") if s.strip()],
        "allowed_orgs": [s.strip() for s in os.environ.get("LENSCHECK_ALLOWED_ORGS", "").split(",") if s.strip()],
        "app": app,
        "policy_http": None,
        "policy_ttl": 60,
        "preload": preload,
        "demo_dir": args.demo_dir,
        "demos": _load_demos(args.demo_dir),
    }
    cfg["policy"], cfg["policy_default"] = policy_source(os.environ.get("LENSCHECK_POLICY", ""),
                                                         cfg["dashboard_dir"])
    cfg["local_owner"] = local_owner(args.host, cfg["trust_proxy"])
    if args.desktop:
        if app != "full" or not cfg["local_owner"] or args.host != "127.0.0.1":
            ap.error("--desktop requires 127.0.0.1 without a proxy")
        cfg.update(desktop=True, base_path="", invariants="", repo="", demos={}, demo_dir="")
        cfg["workspace_path"] = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
                                             "lenscheck", "workspace.json")
    from lenscheck.server import dashboard as dashboard_mod
    out = cfg["dashboard_dir"] or dashboard_mod.default_out()
    timeout, workers = int(os.environ.get("LENSCHECK_JOB_TIMEOUT", "900")), int(os.environ.get("LENSCHECK_JOB_WORKERS", "2"))
    # the same dashboard either way: hosted analyzes managed clones of owner/name repos, local the repos on this
    # machine as they are (results under ~/.cache/lenscheck/results)
    cfg["mode"] = "hosted" if app == "dashboard" else "local"
    if app == "dashboard":
        cfg["clone_dir"] = os.environ.get("LENSCHECK_CLONE_DIR") or os.path.join(out, "repos")
        ctx = {"clone_dir": cfg["clone_dir"], "allowed_orgs": cfg["allowed_orgs"], "timeout": timeout,
               "policy": cfg["policy"], "out": out}
        cfg["jobs"] = jobs_mod.Jobs(jobs_mod.Store(os.path.join(out, "results")), ctx, workers=workers)
    else:
        ctx = {"local": True, "desktop": args.desktop, "clone_dir": None, "allowed_orgs": [], "timeout": timeout, "policy": cfg["policy"],
               "out": out}
        cfg["jobs"] = jobs_mod.Jobs(jobs_mod.Store(os.path.expanduser("~/.cache/lenscheck/results")), ctx,
                                    workers=workers)
    rule = bind_rule(args.host, cfg, args.insecure)
    if rule == "refuse":
        print(f"refusing to serve on {args.host} with no login: put it behind an SSO proxy "
              "(LENSCHECK_TRUST_PROXY=1) or set LENSCHECK_TOKEN, or pass --insecure", file=sys.stderr)
        return 2
    cfg["demo_only"] = rule == "demo_only"
    if args.desktop and not args.no_open:
        from lenscheck.server import desktop
        return desktop.launch(cfg, args.port, make_handler(cfg))
    from lenscheck.server.desktop import Server      # a taken port fails on Windows too
    srv = Server((args.host, args.port), make_handler(cfg))
    shown = "127.0.0.1" if args.host in ("0.0.0.0", "") else args.host
    url = f"http://{shown}:{args.port}{cfg['base_path'] or ''}/"
    if app == "dashboard":
        print(f"Lenscheck dashboard → {url}dashboard")
        print(f"settings: {cfg['policy']}" + (" (created on first Save)" if _default_missing(cfg) else ""))
        if cfg["local_owner"]:
            print("access: you own this server (127.0.0.1, no proxy) — everything is editable")
        else:
            print("access: roles from the settings' access section (or the open default without one)")
    else:
        print(f"Lenscheck  →  {url}")
    print(f"  dashboard: {url}dashboard")
    print(f"  repo: {cfg['repo'] or '(enter one in the UI)'}" + ("  [auto-detected]" if not args.repo and cfg['repo'] else ""))
    if preload:
        print(f"  preloading: {preload}")
    if cfg["token"]:
        print("  access:       token required (?token=…)")
    elif args.host not in LOOPBACK:            # reachable from the network with no token: say who lets people in
        if cfg["demo_only"]:
            print("  access:       public demo: the examples only, no repo is read")
        elif cfg["trust_proxy"]:
            print("  access:       login by your SSO proxy (LENSCHECK_TRUST_PROXY)")
        else:
            print("  WARNING: --insecure: anyone who can reach this port can use it and read your repos")
    if cfg["allowed"]:
        print(f"  allowlist:    {cfg['allowed']}")
    if cfg["pii_groups"]:
        print(f"  PII detail:   only for groups {cfg['pii_groups']}")
        if not cfg["trust_proxy"]:
            print("  note: LENSCHECK_TRUST_PROXY is off, so no one gets PII detail (no trusted group header).")
        elif args.host != "127.0.0.1":
            print("  note: trusting X-Forwarded-Groups — bind HOST=127.0.0.1 behind the proxy, or anyone can forge it.")
    if app != "dashboard" and not args.no_open and not os.environ.get("PORT"):   # local run, not a hosted deploy
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")


if __name__ == "__main__":
    main()
