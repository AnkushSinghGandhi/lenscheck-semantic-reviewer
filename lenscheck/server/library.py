"""Private desktop library. Reads use the result store directly and never start work."""
import hashlib
import json
import os
import secrets
import sqlite3
import time
import zlib
from contextlib import closing, contextmanager, nullcontext

from lenscheck.server import history, jobs, workspace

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
CREATE TABLE IF NOT EXISTS artifacts (
 repo TEXT, id TEXT, body BLOB, PRIMARY KEY(repo, id),
 FOREIGN KEY(repo, id) REFERENCES runs(repo, id) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS scopes (
 repo TEXT, id TEXT, label TEXT, PRIMARY KEY(repo, id),
 FOREIGN KEY(repo, id) REFERENCES runs(repo, id) ON DELETE CASCADE);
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
            db.execute("PRAGMA foreign_keys=ON")
            db.executescript(SCHEMA)
            with db:
                yield db
    except sqlite3.Error as error:
        raise ValueError("Could not access the local library.") from error


@contextmanager
def reconnect(cfg, old, new):
    """Move a missing checkout's saved records together, never merge two histories."""
    if old == new:
        yield
        return
    directory = os.path.dirname(workspace.path(cfg))
    try:
        with closing(history.connect(directory)) as conn:
            history.migrate(conn, os.path.join(directory, "saved-apis.json"))
        with database(cfg) as db:
            db.execute("ATTACH DATABASE ? AS saved", (os.path.join(directory, "history.db"),))
            db.execute("BEGIN IMMEDIATE")
            db.execute("PRAGMA defer_foreign_keys=ON")
            tables = ("saved.bookmarks", "traces", "notes", "runs", "artifacts", "scopes")
            for table in tables:
                if db.execute(f"SELECT 1 FROM {table} WHERE repo=? LIMIT 1", (new,)).fetchone():
                    raise ValueError("This checkout already has saved history. Open it separately.")
            for table in tables:
                db.execute(f"UPDATE {table} SET repo=? WHERE repo=?", (new, old))
            yield
    except sqlite3.Error as error:
        raise ValueError("Unable to reconnect saved history.") from error


def _unpack(blob):
    try:
        return json.loads(zlib.decompress(blob))
    except (zlib.error, ValueError) as exc:
        raise ValueError("This retained result could not be read.") from exc


def _trace(data):
    payload = {k: data[k] for k in ("flow", "step_phase", "timeline") if k in data}
    payload["story"] = [{k: v for k, v in phase.items() if k != "screens"} for phase in data.get("story", [])]
    return payload


def _artifact(kind, data):
    """Only retain analysis facts. Never copy source, raw diffs, errors or agent responses."""
    if not isinstance(data, dict) or not data:
        return None
    if kind == "flow":
        flow = data.get("flow") or {}
        if flow.get("steps") and not flow.get("hops") and not data.get("incomplete"):
            return {"trace": _trace(data)}
        return None
    if kind == "map":
        rows = (e for a in data.get("apps", []) for e in a["endpoints"])
    elif kind == "audit":
        rows = data.get("rows", [])
    elif kind == "review":
        rows = data.get("changes", [])
    elif kind == "crossrepo":
        return {"architecture": {k: data.get(k, []) for k in (
            "repos", "shared_tables", "api_links", "task_links", "unresolved")}}
    else:
        return None
    keys = ("kind", "route", "handler", "methods", "loc", "auth", "why", "sev", "rule", "tables", "graph")
    return {"rows": [{k: row[k] for k in keys if k in row} for row in rows],
            "incomplete": bool(data.get("incomplete") or data.get("unread"))}


def _scope(spec):
    if spec["kind"] == "crossrepo":
        return " · ".join(repo + ("@" + branch if branch else "")
                          for repo, branch in map(jobs._repo_branch, spec["repos"]))
    if spec["kind"] == "review":
        label = (spec.get("commit") or spec.get("merge") or
                 ("PR #" + str(spec["pr"]) if spec.get("pr") else
                  (spec.get("base") or "HEAD") + " → " + (spec.get("head") or "Working tree")))
    else:
        label = spec.get("branch") or "Working tree"
    return " · ".join([label, *(spec.get("others") or [])])


def record(cfg, spec, job, began, data=None):
    """Bound history separately from explicit saves. Older entries keep their metadata."""
    repos = [spec["repo"]] if spec.get("repo") else [jobs._repo_branch(r)[0] for r in spec.get("repos", [])]
    facts = _artifact(spec["kind"], data)
    blob = zlib.compress(json.dumps(facts, ensure_ascii=False).encode(), 1) if facts else None
    seconds = round(time.time() - began, 2)
    with database(cfg) as db:
        for repo in repos:
            db.execute("INSERT OR IGNORE INTO runs VALUES(?,?,?,?,?,?,?,?)",
                       (job["id"], repo, spec["kind"], spec.get("branch") or "", job["sha"],
                        job["finished_at"], seconds, job["state"]))
            db.execute("INSERT OR IGNORE INTO scopes VALUES(?,?,?)", (repo, job["id"], _scope(spec)))
            if blob and len(blob) <= 8 * 1024 * 1024:
                db.execute("INSERT OR IGNORE INTO artifacts VALUES(?,?,?)", (repo, job["id"], blob))
                db.execute("DELETE FROM artifacts WHERE repo=? AND id IN (SELECT id FROM "
                           "(SELECT id, sum(length(body)) OVER (ORDER BY rowid DESC) AS bytes, "
                           "row_number() OVER (ORDER BY rowid DESC) AS n FROM artifacts WHERE repo=?) "
                           "WHERE n>20 OR bytes>33554432)", (repo, repo))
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
    payload = _trace(data)
    key = secrets.token_hex(12)
    db.execute("INSERT INTO traces VALUES(?,?,?,?,?,?,?)", (key, repo, spec.get("q") or spec["journey"],
               spec.get("branch") or "", rec["sha"], rec["computed_at"], json.dumps(payload)))
    return {"id": key}


def _read(db, repo, branch, kind, runner, sha=""):
    rec = runner.store.get(*jobs.target({"kind": kind, "repo": repo, "branch": branch or None}))
    if rec and (not sha or rec["sha"] == sha):
        return rec["sha"], rec["computed_at"], _artifact(kind, rec["data"])
    row = db.execute("SELECT sha, at, body FROM runs JOIN artifacts USING(repo,id) "
                     "WHERE repo=? AND branch=? AND kind=? AND (?='' OR sha=?) "
                     "ORDER BY runs.rowid DESC LIMIT 1", (repo, branch, kind, sha, sha)).fetchone()
    if row:
        return row["sha"], row["at"], _unpack(row["body"])
    return None, None, None


def _identity(row):
    return hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()[:24]


def _index(db, cfg, entry):
    repo, branch = entry["repo"], entry.get("branch") or ""
    result = {"map": None}
    current = workspace._resolver(cfg, repo)
    for kind in ("map", "audit"):
        sha, at, payload = _read(db, repo, branch, kind, cfg["jobs"])
        if not payload:
            continue
        rows = []
        for row in payload["rows"]:
            key = _identity(row)
            nodes = row.pop("graph", {}).get("nodes", [])
            symbols = {n["label"] for n in nodes if n.get("label") and n["type"] in
                       ("table", "dbtable", "call", "function", "handler")}
            rows.append(dict(row, evidence=key, symbols=sorted(symbols.union(row.get("tables", [])))))
        result[kind] = {"rows": rows, "branch": branch, "sha": sha, "at": at,
                        "current": current(branch) == sha and not payload["incomplete"]}
    return result


def _evidence(db, cfg, repo, body):
    kind = _text(body, "kind", 16)
    sha = _text(body, "sha", 512, True)
    key = _text(body, "evidence", 64, True)
    if kind == "snapshot":
        with closing(history.connect(os.path.dirname(workspace.path(cfg)))) as conn:
            row = conn.execute("SELECT p.body FROM observations o JOIN bookmarks b ON b.id=o.bookmark_id "
                               "JOIN payloads p ON p.fingerprint=o.fingerprint "
                               "WHERE b.repo=? AND b.id=? AND o.sha=? AND o.id=?",
                               (repo, _text(body, "ref", 64), sha, key)).fetchone()
            if row:
                return {"row": json.loads(row[0])}
    elif kind in ("map", "audit"):
        branch = _text(body, "branch", 512)
        _, _, payload = _read(db, repo, branch, kind, cfg["jobs"], sha)
        for row in (payload or {}).get("rows", []):
            if _identity(row) == key:
                return {"row": row}
    raise ValueError("Evidence unavailable at this revision. It may have expired.")


def _target(body):
    target = {k: _text(body, k, 512) for k in ("kind", "route", "ref", "rule", "handler", "loc", "evidence")}
    if target["kind"] not in ("endpoint", "finding", "trace", "snapshot"):
        raise ValueError("Choose an endpoint, finding, saved API or trace.")
    return target


def _note_evidence(db, cfg, repo, branch, sha, target, cache, methods=None):
    """Resolve direct map/finding notes and older notes against their original artifact."""
    kind = {"endpoint": "map", "finding": "audit"}.get(target["kind"])
    if not kind:
        return
    key = (branch, kind, sha)
    if key not in cache:
        _, _, payload = _read(db, repo, branch, kind, cfg["jobs"], sha)
        cache[key] = {_identity(r): r for r in (payload or {}).get("rows", [])}
    rows = cache[key]
    if target.get("evidence"):
        return target["evidence"] in rows
    matches = [k for k, r in rows.items()
               if all(not target.get(field) or r.get(field) == target[field]
                      for field in ("route", "loc", "rule", "handler"))
               and (methods is None or r.get("methods") == methods)]
    if len(matches) == 1 and (target.get("route") or target.get("handler")):
        target["evidence"] = matches[0]
        return True
    return False


def _notes(db, cfg, repo):
    notes = [dict(r, target=json.loads(r["target"])) for r in db.execute(
        "SELECT * FROM notes WHERE repo=? ORDER BY at DESC", (repo,))]
    cache = {}
    for note in notes:
        available = _note_evidence(db, cfg, repo, note["branch"], note["sha"], note["target"], cache)
        if available is not None:
            note["detached"] = not available
    snapshots = [n for n in notes if n["target"]["kind"] == "snapshot" and n["target"].get("evidence")]
    if snapshots:
        with closing(history.connect(os.path.dirname(workspace.path(cfg)))) as conn:
            for note in snapshots:
                ref = note["target"]
                note["detached"] = not conn.execute(
                    "SELECT 1 FROM observations o JOIN bookmarks b ON b.id=o.bookmark_id "
                    "WHERE b.repo=? AND b.id=? AND o.sha=? AND o.id=?",
                    (repo, ref["ref"], note["sha"], ref["evidence"])).fetchone()
    return notes


def handle(cfg, body, allowed):
    if not isinstance(body, dict):
        raise ValueError("Expected a library action.")
    repo = _text(body, "repo", 4096, True)
    entry = next((r for r in workspace.read(cfg)["repos"] if r["repo"] == repo), None)
    if not entry or not allowed(repo):
        raise ValueError("Choose an open repository.")
    action = body.get("action")
    key = _text(body, "id", 64)
    lock = workspace.LOCK if action in ("note", "remove_note", "relink") else nullcontext()
    with lock, database(cfg) as db:
        if action == "index":
            return _index(db, cfg, entry)
        if action == "evidence":
            return _evidence(db, cfg, repo, body)
        if action == "open_run":
            row = db.execute("SELECT body FROM artifacts WHERE repo=? AND id=?", (repo, key)).fetchone()
            if row:
                return _unpack(row[0])
            raise ValueError("Scan artifact expired or unavailable.")
        if action == "relink":
            row = db.execute("SELECT * FROM notes WHERE repo=? AND id=?", (repo, key)).fetchone()
            if not row:
                raise ValueError("Note unavailable.")
            target = _target(body)
            prior = json.loads(row["target"])
            target["original"] = prior.get("original") or dict(prior, title=row["title"], branch=row["branch"], sha=row["sha"])
            sha = _text(body, "sha", 512, True)
            if target["kind"] == "trace":
                if not db.execute("SELECT 1 FROM traces WHERE repo=? AND id=? AND sha=?",
                                  (repo, target["ref"], sha)).fetchone():
                    raise ValueError("Trace unavailable.")
            else:
                kind = {"finding": "audit", "endpoint": "map", "snapshot": "snapshot"}[target["kind"]]
                _evidence(db, cfg, repo, dict(body, kind=kind))
            db.execute("UPDATE notes SET title=?,branch=?,sha=?,at=?,target=? WHERE repo=? AND id=?",
                       (_text(body, "title", 512, True), _text(body, "branch", 512), sha, jobs._now(),
                        json.dumps(target), repo, key))
            return {"id": key}
        if action == "list":
            return {"traces": [dict(r) for r in db.execute(
                        "SELECT id,title,branch,sha,at FROM traces WHERE repo=? ORDER BY at DESC", (repo,))],
                    "notes": _notes(db, cfg, repo),
                    "runs": [dict(r) for r in db.execute(
                        "SELECT runs.*, scopes.label AS scope, artifacts.id IS NOT NULL AS retained FROM runs "
                        "LEFT JOIN scopes USING(repo,id) LEFT JOIN artifacts USING(repo,id) "
                        "WHERE repo=? ORDER BY at DESC,runs.rowid DESC", (repo,))]}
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
                target = _target(body)
                _note_evidence(db, cfg, repo, _text(body, "branch", 512), _text(body, "sha", 128, True),
                               target, {}, body.get("methods"))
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
