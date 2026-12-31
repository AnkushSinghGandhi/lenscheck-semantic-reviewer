"""Private desktop library. Reads use the result store directly and never start work."""
import json
import os
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager

from lenscheck.server import jobs, workspace

SCHEMA = """
CREATE TABLE IF NOT EXISTS traces (
 id TEXT PRIMARY KEY, repo TEXT, title TEXT, branch TEXT, sha TEXT, at TEXT, payload TEXT);
CREATE INDEX IF NOT EXISTS trace_repo ON traces(repo, at);
CREATE TABLE IF NOT EXISTS notes (
 id TEXT PRIMARY KEY, repo TEXT, title TEXT, branch TEXT, sha TEXT, at TEXT, body TEXT, target TEXT);
CREATE INDEX IF NOT EXISTS note_repo ON notes(repo, at);
CREATE TABLE IF NOT EXISTS runs (
 id TEXT, repo TEXT, kind TEXT, branch TEXT, sha TEXT, at TEXT, seconds REAL, outcome TEXT,
 PRIMARY KEY(repo, id));
CREATE INDEX IF NOT EXISTS run_repo ON runs(repo, at);
"""


@contextmanager
def database(cfg):
    directory = os.path.dirname(workspace.path(cfg))
    os.makedirs(directory, mode=0o700, exist_ok=True)
    filename = os.path.join(directory, "library.db")
    os.close(os.open(filename, os.O_CREAT | os.O_RDWR, 0o600))
    try:
        with closing(sqlite3.connect(filename)) as db:
            db.row_factory = sqlite3.Row
            db.executescript(SCHEMA)
            with db:
                yield db
    except sqlite3.Error as error:
        raise ValueError("Could not access the local library.") from error


def record(cfg, spec, job, began):
    """Keep bounded completion metadata, never a copy of errors, source or job parameters."""
    repos = [spec["repo"]] if spec.get("repo") else [jobs._repo_branch(r)[0] for r in spec.get("repos", [])]
    with database(cfg) as db:
        for repo in repos:
            db.execute("INSERT OR IGNORE INTO runs VALUES(?,?,?,?,?,?,?,?)",
                       (job["id"], repo, spec["kind"], spec.get("branch") or "", job["sha"],
                        job["finished_at"], round(time.time() - began, 2), job["state"]))
            db.execute("DELETE FROM runs WHERE repo=? AND rowid IN (SELECT rowid FROM runs WHERE repo=? "
                       "ORDER BY at DESC, rowid DESC LIMIT -1 OFFSET 200)", (repo, repo))


def _text(body, key, limit, required=False):
    value = body.get(key, "")
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        raise ValueError("Invalid " + key + ".")
    return value.strip()


def _save_trace(db, runner, repo, body):
    spec = jobs.job_specs("flow", body, lambda rid: rid == repo)[0]
    if spec.get("others") or spec.get("explain"):
        raise ValueError("Choose a single-repository trace.")
    rec = runner.store.get(*jobs.target(spec))
    if not rec or rec["sha"] != body.get("sha") or rec["computed_at"] != body.get("computed_at"):
        raise ValueError("The trace changed. Reopen it before saving.")
    data = rec["data"]
    flow = data.get("flow") or {}
    if not flow.get("steps") or flow.get("hops") or data.get("ambiguous") or data.get("incomplete"):
        raise ValueError("Choose a complete, unambiguous trace.")
    payload = {k: data[k] for k in ("flow", "story", "step_phase", "timeline", "narrative") if k in data}
    for phase in payload.get("story", []):
        phase.pop("screens", None)
    key = secrets.token_hex(12)
    db.execute("INSERT INTO traces VALUES(?,?,?,?,?,?,?)", (key, repo, spec.get("q") or spec["journey"],
               spec.get("branch") or "", rec["sha"], rec["computed_at"], json.dumps(payload)))
    return {"id": key}


def _index(cfg, entry):
    repo, branch = entry["repo"], entry.get("branch") or ""
    spec = {"kind": "map", "repo": repo, "branch": branch or None}
    rec = cfg["jobs"].store.get(*jobs.target(spec))
    if not rec:
        return None
    rows = []
    for app in rec["data"].get("apps", []):
        for ep in app["endpoints"]:
            nodes = ep.get("graph", {}).get("nodes", [])
            symbols = sorted({n["label"] for n in nodes if n.get("label") and n.get("type") in
                              ("table", "dbtable", "call", "function", "handler")})
            rows.append({**{k: ep.get(k) for k in ("route", "handler", "methods", "sev", "loc", "kind")},
                         "symbols": symbols})
    return {"rows": rows, "branch": branch, "sha": rec["sha"],
            "current": workspace._resolver(cfg, repo)(branch) == rec["sha"], "at": rec["computed_at"]}


def handle(cfg, body, allowed):
    if not isinstance(body, dict):
        raise ValueError("Expected a library action.")
    repo = _text(body, "repo", 4096, True)
    entry = next((r for r in workspace.read(cfg)["repos"] if r["repo"] == repo), None)
    if not entry or not allowed(repo):
        raise ValueError("Choose an open repository.")
    action = body.get("action")
    key = _text(body, "id", 64)
    if action == "index":
        return {"map": _index(cfg, entry)}
    with database(cfg) as db:
        if action == "list":
            return {"traces": [dict(r) for r in db.execute(
                        "SELECT id,title,branch,sha,at FROM traces WHERE repo=? ORDER BY at DESC", (repo,))],
                    "notes": [dict(r, target=json.loads(r["target"])) for r in db.execute(
                        "SELECT * FROM notes WHERE repo=? ORDER BY at DESC", (repo,))],
                    "runs": [dict(r) for r in db.execute(
                        "SELECT * FROM runs WHERE repo=? ORDER BY at DESC,rowid DESC", (repo,))]}
        if action == "save_trace":
            return _save_trace(db, cfg["jobs"], repo, body)
        if action == "open_trace":
            row = db.execute("SELECT payload FROM traces WHERE repo=? AND id=?", (repo, key)).fetchone()
            if row:
                return {"data": json.loads(row[0])}
        elif action == "note":
            text = _text(body, "text", 4000, True)
            if key:
                if db.execute("UPDATE notes SET body=?, at=? WHERE repo=? AND id=?",
                              (text, jobs._now(), repo, key)).rowcount:
                    return {"id": key}
            else:
                target = {k: _text(body, k, 512) for k in ("kind", "route", "ref")}
                if target["kind"] not in ("endpoint", "finding", "trace", "snapshot"):
                    raise ValueError("Choose an endpoint, finding, saved API or trace.")
                key = secrets.token_hex(12)
                db.execute("INSERT INTO notes VALUES(?,?,?,?,?,?,?,?)",
                           (key, repo, _text(body, "title", 512, True), _text(body, "branch", 512),
                            _text(body, "sha", 128, True), jobs._now(), text, json.dumps(target)))
                return {"id": key}
        elif action in ("remove_note", "remove_trace"):
            sql = "DELETE FROM notes" if action == "remove_note" else "DELETE FROM traces"
            if db.execute(sql + " WHERE repo=? AND id=?", (repo, key)).rowcount:
                return {"removed": True}
    raise ValueError("Library item unavailable. Reload the library.")
