"""Tracked findings shared by the HTTP API and desktop checkout lifecycle."""
import json
import os
import subprocess
import threading
from contextlib import contextmanager

from lenscheck.server import dashboard, jobs

LOCK = threading.Lock()


def path(cfg):
    """tracked.json beside the saved results, not inside them (prune() deletes old results): hosted <out>/, local
    ~/.cache/lenscheck/. On a team server it is the team's list; locally it is yours."""
    return os.path.join(os.path.dirname(cfg["jobs"].store.root), "tracked.json")


def read(path):
    """{"items": [...]}; none yet is an empty list. A damaged file raises ValueError, so nothing overwrites it."""
    if not os.path.exists(path):
        return {"items": []}
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise ValueError(f"{path} is unreadable ({e}): fix or move it") from None
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise ValueError(f"{path} is not a tracked-findings file: fix or move it")
    return data


def identity(item):
    return jobs._hash(*(item.get(k) or "" for k in ("repo", "branch", "kind", "route", "handler", "rule")))


@contextmanager
def reconnect(cfg, old, new):
    """Move tracked identities under the same lock as track/recheck, rolling back on failure."""
    if old == new:
        yield
        return
    with LOCK:
        filename = path(cfg)
        original = read(filename)
        if any(it["repo"] == new for it in original["items"]):
            raise ValueError("The destination already has tracked findings. Open it separately.")
        moved = []
        for it in original["items"]:
            if it["repo"] != old:
                moved.append(it)
                continue
            item = dict(it, repo=new)
            item["id"] = identity(item)
            if (it.get("recheck") or {}).get("state") == "pending":
                item["recheck"] = dict(it["recheck"], state="done", verdict="failed", at=jobs._now(),
                                       error="Repository moved. Press Recheck again.")
            moved.append(item)
        if moved == original["items"]:
            yield
            return
        dashboard._write_json(filename, dict(original, items=moved))
        try:
            yield
        except Exception:
            dashboard._write_json(filename, original)
            raise


def can_verify(runner, spec, rec, job_id, desktop=True):
    data = rec.get("data") or {}
    if (not isinstance(data.get("rows"), list) or data.get("incomplete") or data.get("unread")
            or data.get("error") or data.get("policy_error")):
        return False
    if not desktop:
        return True
    if not job_id or rec.get("job_id") != job_id:
        return False
    try:
        return bool(rec.get("sha")) and rec["sha"] == runner.resolver(runner.ctx, spec)
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def revisit_verified(cfg, spec, job):
    """A later complete audit can contradict a previous verification. Never auto-close here."""
    filename = path(cfg)
    if not os.path.exists(filename):
        return
    with LOCK:
        tracked = read(filename)
        repo, branch = spec["repo"], spec.get("branch") or ""
        candidates = [it for it in tracked["items"] if it["repo"] == repo and (it.get("branch") or "") == branch
                      and it["status"] == "verified" and (it.get("recheck") or {}).get("state") != "pending"]
        if not candidates:
            return
        runner = cfg["jobs"]
        rec = runner.store.get(*jobs.target(spec)) or {}
        if not can_verify(runner, spec, rec, job["id"]):
            return
        rows = jobs.audit_rows(repo, branch, rec["sha"], rec["data"])
        changed = False
        for it in candidates:
            result = jobs.recheck_verdict(it, rows)
            if result["verdict"] == "still":
                now = jobs._now()
                it.update(status="open", recheck=dict(result, state="done", at=now, sha=rec["sha"], job=job["id"]))
                it["history"].append(dict(event="reopened", by="audit", at=now, detail="Observed again at " + rec["sha"]))
                changed = True
        if changed:
            dashboard._write_json(filename, tracked)
