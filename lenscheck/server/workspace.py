"""The desktop workspace. Reading it never queues work, fetches a remote or settles a tracked finding."""
import json
import os
import secrets
import sqlite3
import subprocess
import threading
from contextlib import closing
from urllib.parse import urlsplit

from lenscheck import gitutil
from lenscheck.repo import map as repo_map
from lenscheck.review.diff import MODES
from lenscheck.rules import policy
from lenscheck.server import dashboard, history, jobs, tracking

VIEWS = ("overview", "impact", "audit", "map", "flow", "crossrepo", "search", "library", "inv", "tracked")
KINDS = ("audit", "review", "map", "flow", "invariants", "blame", "crossrepo")
LOCK = threading.Lock()
RECOVERY = "Saved API history could not be loaded. Showing saved snapshots read-only; reload to retry."


def path(cfg):
    return cfg.get("workspace_path") or os.path.join(os.path.dirname(cfg["jobs"].store.root), "workspace.json")


def read(cfg):
    try:
        with open(path(cfg), encoding="utf-8") as src:
            value = json.load(src)
    except FileNotFoundError:
        return {"repos": [], "scope": ""}
    except (OSError, ValueError) as exc:
        raise ValueError("Cannot read the workspace. Check " + path(cfg)) from exc
    if not isinstance(value, dict) or not isinstance(value.get("repos"), list) or not all(
            isinstance(r, dict) and isinstance(r.get("repo"), str) and
            all(isinstance(r.get(k, ""), str) for k in ("branch", "base")) for r in value["repos"]):
        raise ValueError("Invalid workspace file. Check " + path(cfg))
    return value


def validate(value, allowed):
    if not isinstance(value, str) or not value.strip() or value.strip().startswith("-"):
        raise ValueError("Choose a Git checkout or enter a Git URL.")
    value = value.strip()
    if gitutil.is_url(value):
        url = urlsplit(value)
        if (any(c.isspace() or c in "?#" for c in value) or url.password is not None
                or (url.username is not None and (url.scheme != "ssh" or url.username != "git"))
                or not (value.startswith("git@") and ":" in value
                        or url.scheme in ("https", "ssh") and url.hostname and url.path.strip("/"))):
            raise ValueError("Use a Git URL without embedded credentials, query parameters or fragments.")
        repo = value
    else:
        repo = os.path.realpath(os.path.expanduser(value))
        if not allowed(repo) or jobs.local_repo(repo) != repo or gitutil.git_toplevel(repo) != repo:
            raise ValueError("Choose the root of an allowed Git repository.")
    if not allowed(repo):
        raise ValueError("This repository is outside the allowed paths.")
    return repo


def change(cfg, body, allowed):
    """Mutate one checkout at a time. Never replace state with a client's copy of the entire workspace."""
    if not isinstance(body, dict):
        raise ValueError("Expected a workspace action.")
    action, repo = body.get("action"), body.get("repo")
    with LOCK, dashboard.repo_lock(path(cfg)):
        data = read(cfg)
        repos = data["repos"]
        item = next((r for r in repos if r["repo"] == repo), None)
        if action == "review_mode":
            if body.get("mode") not in MODES:
                raise ValueError("Choose strict, balanced or quiet.")
            data["review_mode"] = body["mode"]
        elif action == "incremental_analysis":
            if not isinstance(body.get("enabled"), bool):
                raise ValueError("Choose whether to enable incremental analysis.")
            data["incremental_analysis"] = body["enabled"]
        elif action in ("collection", "remove_collection", "select_collection"):
            groups = data.setdefault("collections", [])
            key = body.get("id")
            group = next((g for g in groups if g["id"] == key), None)
            if not group and (key or action != "collection"):
                raise ValueError("This collection is no longer available.")
            if action == "remove_collection":
                groups.remove(group)
                if data.get("collection") == key:
                    data["collection"] = ""
            else:
                if action == "collection":
                    name, members = body.get("name"), body.get("members")
                    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 60 or any(
                            g is not group and g["name"].casefold() == name.strip().casefold() for g in groups):
                        raise ValueError("Choose a unique name up to 60 characters.")
                    valid = {r["repo"] for r in repos if allowed(r["repo"])}
                    if not isinstance(members, list) or not members or not all(
                            isinstance(m, str) and m in valid for m in members):
                        raise ValueError("Select at least one open repository.")
                    if not group:
                        group = {"id": secrets.token_hex(10)}
                        groups.append(group)
                    group.update(name=name.strip(), members=list(dict.fromkeys(members)))
                data.update(collection=group["id"], scope="")
        elif action == "add":
            repo = validate(repo, allowed)
            if not any(r["repo"] == repo for r in repos):
                repos.append({"repo": repo, "branch": "", "base": ""})
            data.pop("collection", None)
            data["scope"] = repo if len(repos) == 1 else ""
        elif action == "scope" and (item or repo == ""):
            data.pop("collection", None)
            data["scope"] = repo
        elif not item:
            raise ValueError("This repository is no longer open.")
        elif action == "remove":
            repos.remove(item)
            for group in data.get("collections", []):
                if repo in group["members"]:
                    group["members"].remove(repo)
            if data.get("scope") == repo:
                data["scope"] = ""
        elif action == "reconnect":
            from lenscheck.server import library
            if not allowed(repo):
                raise ValueError("This checkout is outside the allowed paths.")
            replacement = validate(body.get("path"), allowed)
            if any(r != item and r["repo"] == replacement for r in repos):
                raise ValueError("This repository is already open.")
            for group in data.get("collections", []):
                group["members"] = [replacement if m == repo else m for m in group["members"]]
            item.update(repo=replacement, branch="", base="")
            if data.get("scope") == repo:
                data["scope"] = replacement
            original = read(cfg)
            with tracking.reconnect(cfg, repo, replacement):
                try:
                    with library.reconnect(cfg, repo, replacement):
                        dashboard._write_json(path(cfg), data)
                except Exception:
                    if read(cfg) != original:
                        dashboard._write_json(path(cfg), original)
                    raise
            return data
        elif action == "ignore":
            if not allowed(repo):
                raise ValueError("This checkout is outside the allowed paths.")
            ignore(jobs.local_repo(repo) or repo, body.get("add") or [], body.get("remove") or [])
            return data
        elif action == "refs":
            for field in ("branch", "base"):
                if field in body:
                    item[field] = jobs._ref(body[field], field) or ""
        else:
            raise ValueError("Unknown workspace action.")
        dashboard._write_json(path(cfg), data)
    return data


def review_mode(cfg):
    """The mode chosen in Preferences for scans and reviews the team policy names none for, else None."""
    mode = read(cfg).get("review_mode")
    return mode if mode in MODES else None


def ignore(checkout, add, remove):
    """Add or remove `ignore_paths` entries in the checkout's own .lenscheck/config.json, keeping every other key.
    Only exact .py files of this checkout are added (the ones a scan could not read), never a pattern: a glob that
    hides a folder is a choice to write by hand. A config the engine would ignore is left for the person to fix."""
    from lenscheck.engine.analyzer import CONFIG_PATH, check_config
    if not (isinstance(add, list) and isinstance(remove, list) and all(isinstance(p, str) for p in add + remove)):
        raise ValueError("Choose files to skip.")
    root = os.path.realpath(checkout)
    for rel in add:
        full = os.path.realpath(os.path.join(root, rel))
        if (not rel.endswith(".py") or any(c in rel for c in "*?[") or os.path.isabs(rel)
                or not full.startswith(root + os.sep) or not os.path.isfile(full)):
            raise ValueError(f"Not a Python file in this checkout: {rel}")
    path = os.path.join(root, CONFIG_PATH)
    config = {}
    if os.path.isfile(path):
        try:
            with open(path, encoding="utf-8") as f:
                config = json.load(f)
            check_config(config)
        except (OSError, ValueError) as e:
            raise ValueError(f"Fix {CONFIG_PATH} first: {e}") from None
    paths = [p for p in config.get("ignore_paths", []) if p not in remove]
    paths += [p for p in dict.fromkeys(add) if p not in paths]
    if paths:
        config["ignore_paths"] = paths
    else:
        config.pop("ignore_paths", None)
    dashboard._write_json(path, config)


def ignored_paths(checkout):
    """The checkout's own `ignore_paths`, for the repo menu; [] when there is no valid config."""
    from lenscheck.engine.analyzer import CONFIG_PATH, check_config
    try:
        with open(os.path.join(checkout, CONFIG_PATH), encoding="utf-8") as f:
            return check_config(json.load(f))["ignore_paths"]
    except (OSError, ValueError):
        return []


def _saved(runner, repo, branch, available):
    spec = {"kind": "audit", "repo": repo, "branch": branch or None}
    rec = runner.store.get(*jobs.target(spec)) or {}
    job = runner.current(spec) or {}
    data = rec.get("data") if isinstance(rec.get("data"), dict) else {}
    status = {"state": "unscanned", "sha": rec.get("sha"), "computed_at": rec.get("computed_at")}
    if job.get("state") in ("queued", "running"):
        status["state"] = job["state"]
    elif not available:
        status["state"] = "missing" if not gitutil.is_url(repo) else "unscanned"
    elif job.get("state") == "failed":
        status.update(state="failed", error=job.get("error"))
    elif rec:
        try:
            state = "fresh" if runner.resolver(runner.ctx, spec) == rec["sha"] else "stale"
            if not isinstance(data.get("rows"), list) or data.get("incomplete") or data.get("unread") or data.get("error"):
                state = "incomplete"
            error = data.get("error")
            if data.get("unread"):
                error = "Could not read " + ", ".join(data["unread"][:5]) + ". Fix these files and rescan."
            status.update(state=state, error=error, ignored=len(data.get("ignored") or []),
                          unread=list(data.get("unread") or [])[:20])
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            status.update(state="failed", error=str(exc))
    return status, data


def summary(cfg, allowed, tracked):
    source = cfg.get("policy")
    pol, warning = None, ""
    remote = bool(source and source.startswith("github:"))
    if source and not remote and not (cfg.get("policy_default") and not os.path.exists(source[5:])):
        try:
            pol, _ = policy.load(source, http=cfg.get("policy_http"))
        except Exception:
            warning = "Could not read the local policy. No exceptions were applied."
    data = read(cfg)
    data["incremental_analysis"] = data.get("incremental_analysis") is True
    data["review_mode"] = review_mode(cfg) or ""
    data["policy_connected"] = remote or pol is not None       # a default path with no file is no policy
    runner = cfg["jobs"]
    for entry in data["repos"]:
        repo = entry["repo"]
        if not allowed(repo):
            entry.update(state="blocked", rows=[])
            continue
        branch, base = entry.get("branch"), entry.get("base")
        checkout = jobs.local_repo(repo)
        status, audit = _saved(runner, repo, branch, checkout)
        entry.update(status)
        entry["ignore_paths"] = ignored_paths(checkout) if checkout else []
        try:
            entry["current"] = gitutil.current_branch(checkout) if checkout else ""
        except (OSError, ValueError, subprocess.SubprocessError):
            entry.update(current="", state="failed", error="Could not read this checkout.")
        entry["remote"] = gitutil.is_url(repo)
        try:
            rows = jobs.audit_rows(repo, branch, status["sha"], audit)
            if any(row.get("sev") not in repo_map.SEV_ORDER or not isinstance(row.get("route"), str) for row in rows):
                raise ValueError
        except (TypeError, KeyError, ValueError):
            entry.update(state="incomplete", rows=[], error="Saved audit is incomplete. Scan again.")
            continue
        if base:
            comparison, baseline = _saved(runner, repo, base, checkout)
            entry["base_state"] = comparison["state"]
            if entry["state"] == comparison["state"] == "fresh":
                if jobs.severity_mode(audit.get("mode")) == jobs.severity_mode(baseline.get("mode")):
                    seen = {jobs.row_key(r) for r in baseline["rows"]}
                    for row in rows:
                        row["new"] = jobs.row_key(row) not in seen
                else:
                    entry["base_state"] = "different mode"
        accepted = policy.accepted_for(pol, repo)
        if remote and status.get("sha"):
            if audit.get("policy_source") == source and not audit.get("policy_error"):
                accepted = policy.accepted_for({"accepted": audit.get("exceptions", [])}, repo)
            else:
                warning = "Remote policy unavailable for a saved scan. Scan again to check exceptions."
        for row in rows:
            exception = accepted.get((row.get("rule") or dashboard._accepted_rule({"tags": row.get("tags", [])}), row["route"]))
            if exception:
                row["accepted"] = {k: exception.get(k) for k in ("reason", "by", "until")}
        entry["rows"] = sorted(rows, key=lambda r: repo_map.SEV_ORDER[r["sev"]])
        entry["mode"] = audit.get("mode")
        entry["rules_file"] = audit.get("rules_file")
    ids = {item["repo"] for item in data["repos"] if item["state"] != "blocked"}
    data["tracked"] = [item for item in tracked if item.get("repo") in ids]
    data["policy_note"] = warning or ("Remote policy applied at scan time" if remote else
                                      "Local policy applied" if pol else "")
    directory = os.path.dirname(path(cfg))
    legacy = os.path.join(directory, "saved-apis.json")
    try:
        with LOCK, dashboard.repo_lock(legacy), closing(history.connect(directory)) as conn:
            history.migrate(conn, legacy)
            all_views = []
            for entry in data["repos"]:
                if entry.get("state") == "blocked":
                    continue
                repo = entry["repo"]
                history.reconcile(conn, runner.store, repo, entry.get("current") or "")
                views = history.views(conn, runner.store, repo, _resolver(cfg, repo))
                entry["bookmarks"] = [{k: v.get(k) for k in ("id", "route", "handler", "methods", "branch",
                                      "sha", "watch", "state", "computed_at", "stale", "baseline_id")} for v in views]
                entry["watching"] = sum(v["watch"] for v in views)
                all_views.extend(views)
            data["watched"] = history.inbox(all_views)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
        data["watched"] = {"count": 0, "changes": [], "recheck": [], "map_needed": [], "error": RECOVERY}
    return data


def observe_maps(cfg, repo=None):
    """Record each completed map before another job can replace it. Replay the last
    durable result on startup if the previous process stopped after saving its cache."""
    directory = os.path.dirname(path(cfg))
    legacy = os.path.join(directory, "saved-apis.json")
    if not (os.path.exists(legacy) or os.path.exists(os.path.join(directory, "history.db"))):
        return
    with LOCK, dashboard.repo_lock(legacy), closing(history.connect(directory)) as conn:
        history.migrate(conn, legacy)
        repos = [repo] if repo else [r[0] for r in conn.execute("SELECT DISTINCT repo FROM bookmarks")]
        for rid in repos:
            history.reconcile(conn, cfg["jobs"].store, rid, "")


def _current(repo):
    checkout = jobs.local_repo(repo)
    if not checkout:
        return ""
    try:
        return gitutil.current_branch(checkout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return ""


def _resolver(cfg, repo):
    """branch -> the checkout's current sha, or None when unknown (a Git URL, or Git could not answer)."""
    runner, cache = cfg["jobs"], {}

    def sha(branch):
        if branch not in cache:
            cache[branch] = None
            if jobs.local_repo(repo):
                try:
                    cache[branch] = runner.resolver(runner.ctx, {"kind": "map", "repo": repo, "branch": branch or None})
                except (OSError, ValueError, subprocess.SubprocessError):
                    pass
        return cache[branch]
    return sha


def _legacy_items(filename, repo, store):
    """The old saved-apis.json list, read-only, used when the history cannot be loaded."""
    try:
        with open(filename, encoding="utf-8") as src:
            data = json.load(src)
    except FileNotFoundError:
        data = {}
    if not isinstance(data, dict) or not isinstance(data.get(repo, []), list):
        raise ValueError("Invalid saved API file.")
    maps = {}

    def latest(branch):
        if branch not in maps:
            maps[branch] = history.endpoints(store, repo, branch)
        return maps[branch]

    result = []
    for item in data.get(repo, []):
        rec, endpoints = latest(item["branch"])
        matches = endpoints.get(history.key(item["endpoint"]), [])
        status = ("Snapshot only" if not rec else "Not in latest map" if not matches else
                  "Matches latest map" if item["endpoint"] in matches else "Changed in latest map")
        result.append(dict(item, status=status))
    return result


def bookmarks(cfg, body, allowed):
    """Pin the server's endpoint graph independently of the replaceable map job cache."""
    if not isinstance(body, dict):
        raise ValueError("Expected a bookmark action.")
    repo, action = body.get("repo"), body.get("action")
    if not isinstance(repo, str) or not allowed(repo):
        raise ValueError("Choose an open repository.")
    directory = os.path.dirname(path(cfg))
    legacy = os.path.join(directory, "saved-apis.json")
    with LOCK, dashboard.repo_lock(legacy):
        if not any(r["repo"] == repo for r in read(cfg)["repos"]):
            raise ValueError("Choose an open repository.")
        store = cfg["jobs"].store
        current = _current(repo)
        conn = None
        try:
            conn = history.connect(directory)
            history.migrate(conn, legacy)
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
            if conn:
                conn.close()
            if action != "list":
                raise ValueError(RECOVERY)
            return {"items": _legacy_items(legacy, repo, store), "recovery": RECOVERY}
        with closing(conn):
            try:
                if action == "save":
                    branch = jobs._ref(body.get("branch"), "branch") or ""
                    rec, endpoints = history.endpoints(store, repo, branch)
                    if not rec or rec["sha"] != body.get("sha") or rec["computed_at"] != body.get("computed_at"):
                        raise ValueError("The map changed. Reopen the endpoint before saving.")
                    methods = body.get("methods") or []
                    if not isinstance(methods, list) or not all(isinstance(x, str) for x in methods):
                        raise ValueError("Invalid HTTP methods.")
                    matches = [e for values in endpoints.values() for e in values
                               if e["route"] == body.get("route") and e["handler"] == body.get("handler")
                               and (e.get("methods") or []) == methods]
                    if len(matches) != 1:
                        raise ValueError("Choose one unambiguous HTTP endpoint.")
                    endpoint = matches[0]
                    history.save(conn, repo, branch, rec, endpoint, current)
                elif action == "remove":
                    history.remove(conn, repo, body.get("id"))
                elif action == "watch":
                    history.set_watch(conn, repo, body.get("id"), body.get("on"))
                elif action == "review":
                    history.set_cursor(conn, repo, body.get("id"), "reviewed_id", body.get("obs"))
                elif action == "baseline":
                    history.set_cursor(conn, repo, body.get("id"), "baseline_id", body.get("obs"))
                elif action == "relink":
                    history.relink(conn, store, repo, body.get("id"), body.get("route"), body.get("handler"),
                                   body.get("methods"))
                elif action == "compare":
                    return history.compare(conn, repo, body.get("id"), body.get("before"), body.get("after"))
                elif action == "storage":
                    return {"storage": history.storage(conn, repo)}
                elif action == "cleanup":
                    removed = history.cleanup(conn, repo)
                elif action != "list":
                    raise ValueError("Unknown bookmark action.")
            except sqlite3.Error:
                raise ValueError(RECOVERY)
            try:
                history.reconcile(conn, store, repo, current)
                items = history.views(conn, store, repo, _resolver(cfg, repo))
                if action == "cleanup":
                    return {"items": items, "storage": history.storage(conn, repo), "removed": removed}
                return {"items": items}
            except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
                raise ValueError(RECOVERY)
