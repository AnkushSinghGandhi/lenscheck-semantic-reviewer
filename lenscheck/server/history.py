"""Saved API history for the desktop app: every version of a bookmarked endpoint, in a private
SQLite file. Reading it never queues a job: new versions come from map results the job runner already saved."""
import collections
import hashlib
import json
import os
import secrets
import sqlite3
from contextlib import closing

from lenscheck.repo.map import SEV_ORDER
from lenscheck.review.diff import diff_graphs
from lenscheck.server import jobs

KEEP = 30
# storage() and cleanup() report and trim the history.
CATEGORY = {"table": "Data", "dbtable": "Data", "external": "Outgoing call", "async": "Background task",
            "cache": "Cache"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS bookmarks (id TEXT PRIMARY KEY, repo TEXT NOT NULL, branch TEXT NOT NULL,
  route TEXT NOT NULL, handler TEXT NOT NULL, methods TEXT NOT NULL, watch INTEGER NOT NULL DEFAULT 0,
  baseline_id INTEGER, reviewed_id INTEGER, created_at TEXT NOT NULL,
  UNIQUE (repo, branch, route, handler, methods));
CREATE TABLE IF NOT EXISTS revisions (obs_id INTEGER PRIMARY KEY, commit_sha TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS payloads (fingerprint TEXT PRIMARY KEY, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS observations (id INTEGER PRIMARY KEY AUTOINCREMENT, bookmark_id TEXT NOT NULL,
  sha TEXT NOT NULL, computed_at TEXT NOT NULL, engine TEXT NOT NULL, fingerprint TEXT NOT NULL,
  source TEXT NOT NULL, complete INTEGER NOT NULL, checked_out TEXT NOT NULL, observed_at TEXT NOT NULL,
  UNIQUE (bookmark_id, sha, computed_at, fingerprint));
CREATE TRIGGER IF NOT EXISTS forget_revision AFTER DELETE ON observations
BEGIN DELETE FROM revisions WHERE obs_id=OLD.id; END;
"""
GONE = "This saved API is no longer available."


def connect(directory):
    os.makedirs(directory, mode=0o700, exist_ok=True)
    name = os.path.join(directory, "history.db")
    os.close(os.open(name, os.O_CREAT | os.O_RDWR, 0o600))
    conn = sqlite3.connect(name, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(SCHEMA)
        # Protected IDs are local to this preview/cleanup transaction. The workspace lock
        # also covers note creation, removal and relinking.
        conn.execute("CREATE TEMP TABLE note_pins (id INTEGER PRIMARY KEY)")
        library = os.path.join(directory, "library.db")
        if os.path.exists(library):
            try:
                with closing(sqlite3.connect(library)) as db:
                    for row in db.execute("SELECT target FROM notes"):
                        target = json.loads(row[0])
                        if target.get("kind") == "snapshot" and str(target.get("evidence", "")).isdigit():
                            conn.execute("INSERT OR IGNORE INTO note_pins VALUES (?)", (target["evidence"],))
            except (sqlite3.Error, ValueError, AttributeError):
                # Damaged notes must neither take the graph library offline nor allow pruning its evidence.
                conn.execute("INSERT OR IGNORE INTO note_pins SELECT id FROM observations")
            conn.commit()
    except Exception:
        conn.close()
        raise
    return conn


def key(ep):
    return (ep.get("route"), ep.get("handler"), tuple(ep.get("methods") or []))


def _canonical(ep):
    return json.dumps(ep, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def endpoints(store, repo, branch):
    spec = {"kind": "map", "repo": repo, "branch": branch or None}
    rec = store.get(*jobs.target(spec)) or {}
    index = {}
    for app in (rec.get("data") or {}).get("apps") or []:
        for ep in app.get("endpoints") or []:
            if ep.get("kind", "http") == "http":
                index.setdefault(key(ep), []).append(ep)
    return rec, index


def _observe(conn, bookmark_id, rec, ep, source, checked_out):
    body = _canonical(ep)
    fp = hashlib.sha256(body.encode("utf-8")).hexdigest()
    conn.execute("INSERT OR IGNORE INTO payloads (fingerprint, body) VALUES (?, ?)", (fp, body))
    engine = rec.get("engine") or ""
    data = rec.get("data") or {}
    complete = int(not (data.get("unread") or data.get("incomplete")))
    checked_out = data.get("checked_out", checked_out)
    conn.execute(
        "INSERT OR IGNORE INTO observations (bookmark_id, sha, computed_at, engine, fingerprint, source, complete,"
        " checked_out, observed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (bookmark_id, rec["sha"], rec["computed_at"], engine, fp, source, complete, checked_out or "", jobs._now()))
    row = conn.execute(
        "SELECT id, source FROM observations WHERE bookmark_id=? AND sha=? AND computed_at=? AND fingerprint=?",
        (bookmark_id, rec["sha"], rec["computed_at"], fp)).fetchone()
    if source == "saved" and row["source"] == "auto":
        conn.execute("UPDATE observations SET source=? WHERE id=?", ("saved", row["id"]))
    if data.get("commit"):
        conn.execute("INSERT OR IGNORE INTO revisions VALUES (?, ?)", (row["id"], data["commit"]))
    return row["id"]


def migrate(conn, legacy):
    if conn.execute("SELECT value FROM meta WHERE key='migrated'").fetchone():
        return 0
    try:
        with open(legacy, encoding="utf-8") as src:
            data = json.load(src)
    except FileNotFoundError:
        data = {}
    except ValueError as exc:
        raise ValueError("Invalid saved API file.") from exc
    if not isinstance(data, dict) or not all(isinstance(items, list) for items in data.values()):
        raise ValueError("Invalid saved API file.")
    total = sum(len(items) for items in data.values())
    with conn:
        for repo, items in data.items():
            for item in items:
                ep = item["endpoint"]
                methods = ep.get("methods") or []
                conn.execute(
                    "INSERT INTO bookmarks (id, repo, branch, route, handler, methods, watch, baseline_id,"
                    " reviewed_id, created_at) VALUES (?, ?, ?, ?, ?, ?, 0, NULL, NULL, ?)",
                    (item["id"], repo, item["branch"], ep.get("route"), ep.get("handler"), json.dumps(methods),
                     item["computed_at"]))
                # a legacy snapshot's completeness is unknown; counted complete so it can still be compared
                obs = _observe(conn, item["id"], {"sha": item["sha"], "computed_at": item["computed_at"]},
                               ep, "migrated", item["branch"])
                conn.execute("UPDATE bookmarks SET baseline_id=?, reviewed_id=? WHERE id=?",
                             (obs, obs, item["id"]))
        count = conn.execute("SELECT COUNT(*) FROM bookmarks").fetchone()[0]
        if count != total:
            raise ValueError("Saved API import did not verify.")
        for repo, items in data.items():
            for item in items:
                row = conn.execute(
                    "SELECT p.body FROM bookmarks b JOIN observations o ON o.id=b.baseline_id"
                    " JOIN payloads p ON p.fingerprint=o.fingerprint WHERE b.id=?", (item["id"],)).fetchone()
                if not row or json.loads(row[0]) != item["endpoint"]:
                    raise ValueError("Saved API import did not verify.")
        conn.execute("INSERT INTO meta (key, value) VALUES ('migrated', ?)", (jobs._now(),))
    return total


def save(conn, repo, branch, rec, ep, current):
    methods = json.dumps(ep.get("methods") or [])
    with conn:
        row = conn.execute(
            "SELECT id FROM bookmarks WHERE repo=? AND branch=? AND route=? AND handler=? AND methods=?",
            (repo, branch, ep.get("route"), ep.get("handler"), methods)).fetchone()
        if row:
            bookmark_id = row["id"]
        else:
            bookmark_id = secrets.token_hex(12)
            conn.execute(
                "INSERT INTO bookmarks (id, repo, branch, route, handler, methods, watch, baseline_id,"
                " reviewed_id, created_at) VALUES (?, ?, ?, ?, ?, ?, 0, NULL, NULL, ?)",
                (bookmark_id, repo, branch, ep.get("route"), ep.get("handler"), methods, jobs._now()))
        obs = _observe(conn, bookmark_id, rec, ep, "saved", branch or current)
        conn.execute("UPDATE bookmarks SET baseline_id=?, reviewed_id=COALESCE(reviewed_id, ?) WHERE id=?",
                     (obs, obs, bookmark_id))
    return bookmark_id


def reconcile(conn, store, repo, current):
    with conn:
        rows = conn.execute("SELECT * FROM bookmarks WHERE repo=?", (repo,)).fetchall()
        maps = {}
        for row in rows:
            branch = row["branch"]
            if branch not in maps:
                maps[branch] = endpoints(store, repo, branch)
            rec, index = maps[branch]
            key_ = (row["route"], row["handler"], tuple(json.loads(row["methods"]) or []))
            matches = index.get(key_, [])
            if rec and not matches and not rec["data"].get("unread") and not rec["data"].get("incomplete"):
                # a handler renamed on the same unambiguous route keeps its history; a moved route waits for a relink
                same = [e for values in index.values() for e in values
                        if e.get("route") == row["route"] and tuple(e.get("methods") or []) == key_[2]]
                if len(same) == 1:
                    target = key(same[0])
                    other = conn.execute("SELECT route, handler, methods FROM bookmarks"
                                         " WHERE repo=? AND branch=? AND id!=?", (repo, branch, row["id"])).fetchall()
                    if not any((r["route"], r["handler"], tuple(json.loads(r["methods"]) or [])) == target
                               for r in other):
                        conn.execute("UPDATE bookmarks SET handler=? WHERE id=?", (same[0].get("handler"), row["id"]))
                        matches = [same[0]]
            if rec and len(matches) == 1:
                _observe(conn, row["id"], rec, matches[0], "auto", branch or current)
            baseline = row["baseline_id"] if row["baseline_id"] is not None else -1
            reviewed = row["reviewed_id"] if row["reviewed_id"] is not None else -1
            conn.execute(
                "DELETE FROM observations WHERE bookmark_id=? AND source='auto' AND id NOT IN ("
                "SELECT id FROM observations WHERE bookmark_id=? AND source='auto' ORDER BY id DESC LIMIT ?)"
                " AND id NOT IN (?, ?) AND id NOT IN (SELECT id FROM note_pins)",
                (row["id"], row["id"], KEEP, baseline, reviewed))
        conn.execute("DELETE FROM payloads WHERE fingerprint NOT IN (SELECT fingerprint FROM observations)")


def _node_fact(node):
    ntype = node.get("type")
    if ntype not in CATEGORY:
        return None
    name = node.get("label") or ""
    if ntype in ("table", "cache"):
        label = "{} {}".format(node.get("kind") or "", name).strip()
    elif ntype == "dbtable":
        label = "table " + name
    elif ntype == "external":
        label = "calls " + name
    else:
        label = "dispatches " + name
    return CATEGORY[ntype], label


def facts(ep):
    out = collections.Counter()
    out[("Authentication", ep.get("auth") or "")] += 1
    out[("Severity", ep.get("sev") or "")] += 1
    for t in ep.get("tags") or []:
        out[("Tag", t)] += 1
    for u in ep.get("unknowns") or []:
        out[("Unresolved", u)] += 1
    for x in ep.get("enqueues") or []:
        label = "enqueues " + x["task"]
        if x.get("writes"):
            label += " → writes " + ", ".join(x["writes"])
        out[("Background task", label)] += 1
    graph = ep.get("graph") or {}
    for node in graph.get("nodes") or []:
        fact = _node_fact(node)
        if fact:
            out[fact] += 1
    for edge in graph.get("edges") or []:
        out[("Call path", "{} → {} ({})".format(edge.get("from"), edge.get("to"), edge.get("kind")))] += 1
    return out


def _locs(ep):
    out = {}
    for node in (ep.get("graph") or {}).get("nodes") or []:
        fact = _node_fact(node)
        if fact:
            out[fact] = node.get("loc") or ""
    return out


def _ids(ep):
    """The graph nodes each fact is about: a node with the nodes that point at it, or both ends of a call."""
    graph = ep.get("graph") or {}
    edges = graph.get("edges") or []
    out = {}
    for node in graph.get("nodes") or []:
        fact = _node_fact(node)
        if fact and fact not in out:
            out[fact] = [node["id"]] + [e.get("from") for e in edges if e.get("to") == node["id"]]
    for e in edges:
        out.setdefault(("Call path", "{} → {} ({})".format(e.get("from"), e.get("to"), e.get("kind"))),
                       [e.get("from"), e.get("to")])
    return out


# automatic versions of a repo's APIs that are not a baseline, not reviewed and not the newest: one query with a
# single parameter, so a big history never runs into SQLite's limit on bound values
PRUNABLE = ("SELECT o.id FROM observations o JOIN bookmarks b ON b.id = o.bookmark_id"
            " WHERE b.repo = ? AND o.source = 'auto'"
            " AND o.id NOT IN (SELECT id FROM note_pins)"
            " AND o.id IS NOT b.baseline_id AND o.id IS NOT b.reviewed_id"
            " AND o.id != (SELECT MAX(id) FROM observations WHERE bookmark_id = o.bookmark_id)")


def storage(conn, repo):
    page_count = conn.execute("PRAGMA page_count").fetchone()[0]
    page_size = conn.execute("PRAGMA page_size").fetchone()[0]
    bookmarks = conn.execute("SELECT COUNT(*) FROM bookmarks WHERE repo=?", (repo,)).fetchone()[0]
    versions = conn.execute(
        "SELECT COUNT(*) FROM observations o JOIN bookmarks b ON b.id = o.bookmark_id WHERE b.repo=?",
        (repo,)).fetchone()[0]
    prunable = conn.execute("SELECT COUNT(*) FROM (" + PRUNABLE + ")", (repo,)).fetchone()[0]
    # payloads only prunable versions use: what cleanup would free
    prunable_bytes = conn.execute(
        "SELECT COALESCE(SUM(LENGTH(body)), 0) FROM payloads WHERE fingerprint IN"
        " (SELECT fingerprint FROM observations WHERE id IN (" + PRUNABLE + "))"
        " AND fingerprint NOT IN (SELECT fingerprint FROM observations WHERE id NOT IN (" + PRUNABLE + "))",
        (repo, repo)).fetchone()[0]
    return {"bytes": page_count * page_size, "bookmarks": bookmarks, "versions": versions,
            "prunable": prunable, "prunable_bytes": prunable_bytes}


def cleanup(conn, repo):
    with conn:
        removed = conn.execute("DELETE FROM observations WHERE id IN (" + PRUNABLE + ")", (repo,)).rowcount
        conn.execute("DELETE FROM payloads WHERE fingerprint NOT IN (SELECT fingerprint FROM observations)")
    if removed:
        conn.execute("VACUUM")
    return removed


def _version(row):
    return {"commit": row["commit_sha"] if "commit_sha" in row.keys() else None,
            "id": row["id"], "sha": row["sha"], "computed_at": row["computed_at"], "source": row["source"],
            "engine": row["engine"], "complete": bool(row["complete"]), "checked_out": row["checked_out"],
            "observed_at": row["observed_at"]}


def _payload(conn, obs_id):
    row = conn.execute(
        "SELECT p.body FROM observations o JOIN payloads p ON p.fingerprint=o.fingerprint WHERE o.id=?",
        (obs_id,)).fetchone()
    return json.loads(row[0]) if row else {}


def _bookmark(conn, repo, bookmark_id):
    row = conn.execute("SELECT * FROM bookmarks WHERE id=? AND repo=?", (bookmark_id, repo)).fetchone()
    if not row:
        raise ValueError(GONE)
    return row


def compare(conn, repo, bookmark_id, before=None, after=None):
    row = _bookmark(conn, repo, bookmark_id)
    if before is None:
        before = row["reviewed_id"]
    if after is None:
        newest = conn.execute("SELECT id FROM observations WHERE bookmark_id=? ORDER BY id DESC LIMIT 1",
                              (bookmark_id,)).fetchone()
        after = newest["id"] if newest else None

    def check(obs):
        if isinstance(obs, bool) or not isinstance(obs, int):
            raise ValueError("Choose two versions of this saved API.")
        if not conn.execute("SELECT id FROM observations WHERE id=? AND bookmark_id=?",
                            (obs, bookmark_id)).fetchone():
            raise ValueError("Choose two versions of this saved API.")
        return obs

    before, after = check(before), check(after)
    b, a = _payload(conn, before), _payload(conn, after)
    fb, fa = facts(b), facts(a)
    changes = []
    locs_a, locs_b = _locs(a), _locs(b)
    ids_a, ids_b = _ids(a), _ids(b)
    for fact, count in (fa - fb).items():
        for _ in range(count):
            changes.append({"category": fact[0], "change": "added", "label": fact[1], "loc": locs_a.get(fact, ""),
                            "ids": ids_a.get(fact, [])})
    for fact, count in (fb - fa).items():
        for _ in range(count):
            changes.append({"category": fact[0], "change": "removed", "label": fact[1], "loc": locs_b.get(fact, ""),
                            "ids": ids_b.get(fact, [])})
    changes.sort(key=lambda c: (c["category"], c["change"], c["label"]))
    bv = _version(conn.execute("SELECT * FROM observations WHERE id=?", (before,)).fetchone())
    av = _version(conn.execute("SELECT * FROM observations WHERE id=?", (after,)).fetchone())
    return {
        "before": bv, "after": av, "changes": changes, "same": not changes,
        "graph": diff_graphs(b.get("graph") or {"nodes": [], "edges": []},
                             a.get("graph") or {"nodes": [], "edges": []}),
        "flags": {
            "analyzer_changed": bool(bv["engine"]) and bool(av["engine"]) and bv["engine"] != av["engine"],
            "analyzer_unknown": not bv["engine"] or not av["engine"],
            "branch_changed": bool(bv["checked_out"]) and bool(av["checked_out"])
            and bv["checked_out"] != av["checked_out"],
            "incomplete": not bv["complete"] or not av["complete"],
        },
    }


def set_watch(conn, repo, bookmark_id, on):
    if not isinstance(on, bool):
        raise ValueError("Invalid watch state.")
    _bookmark(conn, repo, bookmark_id)
    with conn:
        conn.execute("UPDATE bookmarks SET watch=? WHERE id=? AND repo=?", (1 if on else 0, bookmark_id, repo))


def set_cursor(conn, repo, bookmark_id, field, obs):
    statements = {"baseline_id": "UPDATE bookmarks SET baseline_id=? WHERE id=? AND repo=?",
                  "reviewed_id": "UPDATE bookmarks SET reviewed_id=? WHERE id=? AND repo=?"}
    if field not in statements:
        raise ValueError("Invalid bookmark field.")
    _bookmark(conn, repo, bookmark_id)
    row = conn.execute("SELECT complete FROM observations WHERE id=? AND bookmark_id=?",
                       (obs, bookmark_id)).fetchone() if type(obs) is int else None
    if not row:
        raise ValueError("Choose a version of this saved API.")
    if not row["complete"]:
        raise ValueError("This analysis was incomplete. Choose a complete version.")
    with conn:
        conn.execute(statements[field], (obs, bookmark_id, repo))


def remove(conn, repo, bookmark_id):
    row = conn.execute("SELECT id FROM bookmarks WHERE id=? AND repo=?", (bookmark_id, repo)).fetchone()
    if not row:
        return
    with conn:
        conn.execute("DELETE FROM observations WHERE bookmark_id=?", (bookmark_id,))
        conn.execute("DELETE FROM bookmarks WHERE id=? AND repo=?", (bookmark_id, repo))
        conn.execute("DELETE FROM payloads WHERE fingerprint NOT IN (SELECT fingerprint FROM observations)")


def relink(conn, store, repo, bookmark_id, route, handler, methods):
    row = _bookmark(conn, repo, bookmark_id)
    if not isinstance(methods, list) or not all(isinstance(x, str) for x in methods):
        raise ValueError("Invalid HTTP methods.")
    if not isinstance(route, str) or not isinstance(handler, str):
        raise ValueError("Choose one endpoint from the latest map.")
    rec, index = endpoints(store, repo, row["branch"])
    if len(index.get((route, handler, tuple(methods)), [])) != 1:
        raise ValueError("Choose one endpoint from the latest map.")
    if conn.execute("SELECT id FROM bookmarks WHERE repo=? AND branch=? AND id!=? AND route=? AND handler=?"
                    " AND methods=?", (repo, row["branch"], bookmark_id, route, handler,
                                       json.dumps(methods))).fetchone():
        raise ValueError("Another saved API already follows this endpoint.")
    with conn:
        conn.execute("UPDATE bookmarks SET route=?, handler=?, methods=? WHERE id=? AND repo=?",
                     (route, handler, json.dumps(methods), bookmark_id, repo))


def views(conn, store, repo, latest_sha=None):
    rows = conn.execute("SELECT * FROM bookmarks WHERE repo=? ORDER BY baseline_id DESC", (repo,)).fetchall()
    maps = {}
    shas = {}
    out = []
    for b in rows:
        branch = b["branch"]
        if branch not in maps:
            maps[branch] = endpoints(store, repo, branch)
            shas[branch] = latest_sha(branch) if latest_sha is not None else None
        rec, index = maps[branch]
        methods = json.loads(b["methods"] or "[]")
        obs_rows = conn.execute("SELECT * FROM observations LEFT JOIN revisions ON obs_id=id "
                                "WHERE bookmark_id=? ORDER BY id DESC",
                                (b["id"],)).fetchall()
        by_id = {o["id"]: o for o in obs_rows}
        versions = [_version(o) for o in obs_rows]
        latest_id = obs_rows[0]["id"] if obs_rows else None
        baseline_id, reviewed_id = b["baseline_id"], b["reviewed_id"]
        endpoint = _payload(conn, baseline_id) if baseline_id is not None else {}
        matches = index.get((b["route"], b["handler"], tuple(methods)), [])
        status = ("Snapshot only" if not rec else "Not in latest map" if not matches else
                  "Matches latest map" if endpoint in matches else "Changed in latest map")
        reviewed_ep = _payload(conn, reviewed_id) if reviewed_id is not None else {}
        latest_ep = _payload(conn, latest_id) if latest_id is not None else {}
        stale = bool(rec) and latest_sha is not None and shas[branch] != rec.get("sha")
        rev_row, lat_row = by_id.get(reviewed_id), by_id.get(latest_id)
        data = rec.get("data") or {}
        rev_co = (rev_row["checked_out"] if rev_row else "") or ""
        lat_co = data.get("checked_out", lat_row["checked_out"] if lat_row else "") or ""
        switched = bool(rev_co and lat_co and rev_co != lat_co)
        incompatible = rev_row and rev_row["engine"] and rec.get("engine") and rev_row["engine"] != rec["engine"]
        state, reason, categories = "no_change", "", []
        if not rec:
            state, reason = "map_needed", "No map for this branch yet. Scan to check it."
        elif stale:
            state, reason = "map_needed", "The code changed since the last map. Scan to check it."
        elif data.get("unread") or data.get("incomplete") or (matches and lat_row and not lat_row["complete"]):
            state, reason = "needs_recheck", "The last check was incomplete. Check unread files and scan again."
        elif incompatible or (rev_row and not rev_row["complete"]):
            state, reason = "needs_recheck", "Choose a complete comparison from the same analyzer version."
        elif switched:
            state, reason = ("branch_switched", "Checked out " + lat_co + " since your last review (was " + rev_co +
                             "). Compare across branches or start a separate baseline.")
        elif len(matches) > 1:
            state, reason = "needs_recheck", "More than one endpoint matches this route and handler."
        elif not matches:
            state, reason = "not_observed", "Not in the latest complete map."
        elif latest_id != reviewed_id and facts(reviewed_ep) != facts(latest_ep):
            state = "changed"
            fr, fl = facts(reviewed_ep), facts(latest_ep)
            categories = sorted({fact[0] for fact in set(fl - fr) | set(fr - fl)})
        suggestions = []
        if state == "not_observed":
            used = {(r["route"], r["handler"], tuple(json.loads(r["methods"]) or [])) for r in rows
                    if r["branch"] == branch and r["id"] != b["id"]}
            seen = [e for values in index.values() for e in values
                    if e.get("handler") == b["handler"] and tuple(e.get("methods") or []) == tuple(methods)
                    and key(e) not in used]
            suggestions = [{"route": e["route"], "handler": e["handler"], "methods": e.get("methods") or []}
                           for e in sorted(seen, key=lambda e: e["route"])[:5]]
        out.append({
            "id": b["id"], "repo": b["repo"], "branch": branch, "route": b["route"], "handler": b["handler"],
            "methods": methods, "sha": by_id[baseline_id]["sha"] if baseline_id in by_id else None,
            "computed_at": by_id[baseline_id]["computed_at"] if baseline_id in by_id else None,
            "endpoint": endpoint, "status": status, "watch": bool(b["watch"]), "baseline_id": baseline_id,
            "reviewed_id": reviewed_id, "latest_id": latest_id, "state": state, "reason": reason,
            "categories": categories, "sev_before": reviewed_ep.get("sev"),
            "sev_after": None if state == "not_observed" else latest_ep.get("sev"), "versions": versions,
            "stale": stale, "branch_switched": switched, "suggestions": suggestions,
        })
    return out


def inbox(items):
    watched = [item for item in items if item["watch"]]

    def row_of(item):
        latest = (item.get("versions") or [{}])[0]
        return {"id": item["id"], "repo": item["repo"], "branch": item["branch"], "route": item["route"],
                "methods": item["methods"], "state": item["state"], "reason": item["reason"],
                "categories": item["categories"], "sev_before": item["sev_before"],
                "sev_after": item["sev_after"], "sha": latest.get("sha"),
                "observed_at": latest.get("observed_at")}

    changes = [row_of(i) for i in watched if i["state"] in ("changed", "not_observed")]
    recheck = [row_of(i) for i in watched if i["state"] in ("needs_recheck", "branch_switched")]
    map_needed = [row_of(i) for i in watched if i["state"] == "map_needed"]

    def is_new(row):
        after, before = row.get("sev_after"), row.get("sev_before")
        if after not in ("🔴", "🟠") or after not in SEV_ORDER:
            return False
        return before not in SEV_ORDER or SEV_ORDER[after] < SEV_ORDER[before]

    changes.sort(key=lambda r: r["observed_at"] or "", reverse=True)
    changes.sort(key=lambda r: not is_new(r))
    return {"count": len(changes), "changes": changes, "recheck": recheck, "map_needed": map_needed}
