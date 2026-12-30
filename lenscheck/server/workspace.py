"""The desktop workspace. Reading it never queues work, fetches a remote or settles a tracked finding."""
import json
import os
import secrets
import subprocess
import threading
from urllib.parse import urlsplit

from lenscheck import gitutil
from lenscheck.repo import map as repo_map
from lenscheck.rules import policy
from lenscheck.server import dashboard, jobs

VIEWS = ("overview", "impact", "audit", "map", "flow", "inv", "crossrepo", "tracked")
KINDS = ("audit", "review", "map", "flow", "invariants", "blame", "crossrepo")
LOCK = threading.Lock()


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
        if action == "add":
            repo = validate(repo, allowed)
            if not any(r["repo"] == repo for r in repos):
                repos.append({"repo": repo, "branch": "", "base": ""})
            data["scope"] = repo if len(repos) == 1 else ""
        elif action == "scope" and (item or repo == ""):
            data["scope"] = repo
        elif not item:
            raise ValueError("This repository is no longer open.")
        elif action == "remove":
            repos.remove(item)
            if data.get("scope") == repo:
                data["scope"] = ""
        elif action == "reconnect":
            replacement = validate(body.get("path"), allowed)
            if any(r != item and r["repo"] == replacement for r in repos):
                raise ValueError("This repository is already open.")
            item.update(repo=replacement, branch="", base="")
            if data.get("scope") == repo:
                data["scope"] = replacement
        elif action == "refs":
            for field in ("branch", "base"):
                if field in body:
                    item[field] = jobs._ref(body[field], field) or ""
        else:
            raise ValueError("Unknown workspace action.")
        dashboard._write_json(path(cfg), data)
    return data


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
            if not isinstance(data.get("rows"), list) or data.get("incomplete") or data.get("error"):
                state = "incomplete"
            status.update(state=state, error=data.get("error"))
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
    return data


def _api_key(endpoint):
    return (endpoint.get("route"), endpoint.get("handler"), tuple(endpoint.get("methods") or []))


def bookmarks(cfg, body, allowed):
    """Pin the server's endpoint graph independently of the replaceable map job cache."""
    if not isinstance(body, dict):
        raise ValueError("Expected a bookmark action.")
    repo, action = body.get("repo"), body.get("action")
    if not isinstance(repo, str) or not allowed(repo):
        raise ValueError("Choose an open repository.")
    filename = os.path.join(os.path.dirname(path(cfg)), "saved-apis.json")
    with LOCK, dashboard.repo_lock(filename):
        if not any(r["repo"] == repo for r in read(cfg)["repos"]):
            raise ValueError("Choose an open repository.")
        try:
            with open(filename, encoding="utf-8") as src:
                data = json.load(src)
        except FileNotFoundError:
            data = {}
        if not isinstance(data, dict) or not isinstance(data.get(repo, []), list):
            raise ValueError("Invalid saved API file.")
        items = data.setdefault(repo, [])
        maps = {}

        def latest(branch):
            if branch not in maps:
                spec = {"kind": "map", "repo": repo, "branch": branch or None}
                rec = cfg["jobs"].store.get(*jobs.target(spec)) or {}
                endpoints = {}
                for app in rec.get("data", {}).get("apps", []):
                    for ep in app["endpoints"]:
                        if ep.get("kind", "http") == "http":
                            endpoints.setdefault(_api_key(ep), []).append(ep)
                maps[branch] = rec, endpoints
            return maps[branch]

        if action == "save":
            branch = jobs._ref(body.get("branch"), "branch") or ""
            rec, endpoints = latest(branch)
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
            old = next((i for i in items if i["branch"] == branch and _api_key(i["endpoint"]) == _api_key(endpoint)), None)
            if old:
                items.remove(old)
            items.insert(0, {"id": old["id"] if old else secrets.token_hex(12), "branch": branch,
                             "sha": rec["sha"], "computed_at": rec["computed_at"], "endpoint": endpoint})
        elif action == "remove":
            items[:] = [i for i in items if i["id"] != body.get("id")]
        elif action != "list":
            raise ValueError("Unknown bookmark action.")
        if action != "list":
            dashboard._write_json(filename, data)
        result = []
        for item in items:
            rec, endpoints = latest(item["branch"])
            matches = endpoints.get(_api_key(item["endpoint"]), [])
            status = ("Snapshot only" if not rec else "Not in latest map" if not matches else
                      "Matches latest map" if item["endpoint"] in matches else "Changed in latest map")
            result.append(dict(item, status=status))
        return {"items": result}
