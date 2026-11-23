"""Pure runtime-capture logic: turn a request's SQL log into the observation dicts that
`runtime_merge.merge` understands. Stdlib only — no Django import here, so it is testable without a
host app. Everything is plain dicts + json; the middleware is a thin Django adapter over these."""
from __future__ import annotations

import json
import os
import re

_IDENT = re.compile(r"[A-Za-z_][\w$]*")
_FIRST_WORD = re.compile(r"[A-Za-z]+")


def _first_ident(text: str) -> str | None:
    """The first table identifier in `text`, stripping Postgres/sqlite `"` or MySQL `` ` `` quotes."""
    text = text.lstrip()
    if not text:
        return None
    if text[0] in ('"', "`"):
        end = text.find(text[0], 1)
        return text[1:end] if end != -1 else None
    m = _IDENT.match(text)
    return m.group(0) if m else None


def parse_sql(sql: str) -> tuple[str | None, str | None]:
    """`(op, table)` for a plain CRUD statement, else `(None, None)`.

    shortcut: primary table only — joins/subqueries are ignored. Upgrade when a request's DB edge
    needs to prove more than its main table (e.g. join-heavy read paths).
    """
    if not isinstance(sql, str):
        return (None, None)
    s = sql.strip()
    m = _FIRST_WORD.match(s)
    if not m:
        return (None, None)
    verb = m.group(0).upper()
    rest = s[m.end():]

    if verb == "SELECT":
        op, table = "read", _after(rest, "FROM")
    elif verb == "INSERT":
        op, table = "write", _after(rest, "INTO")
    elif verb == "UPDATE":
        op, table = "write", _first_ident(rest)
    elif verb == "DELETE":
        op, table = "write", _after(rest, "FROM")
    else:
        return (None, None)   # DDL, PRAGMA, SAVEPOINT, BEGIN, unparseable

    return (op, table.lower()) if table else (None, None)


def _after(text: str, keyword: str) -> str | None:
    m = re.search(r"\b" + keyword + r"\b", text, re.IGNORECASE)
    return _first_ident(text[m.end():]) if m else None


def handler_name(func) -> str | None:
    """`"<module>.<qualname>"` for a resolver_match `func`; CBVs go through `.as_view()`'s
    `view_class`. `None` when there is nothing resolvable (e.g. no resolver_match on a 404)."""
    if func is None:
        return None
    target = getattr(func, "view_class", None) or func
    module = getattr(target, "__module__", None)
    name = getattr(target, "__qualname__", None) or getattr(target, "__name__", None)
    if not module or not name:
        return None
    return f"{module}.{name}"


def records_to_obs(handler: str | None, records: list) -> list:
    """Group `(table, op, alias)` tuples captured in one request into db observation dicts."""
    if not handler:
        return []
    counts: dict = {}
    for rec in records or []:
        try:
            table, op, alias = rec
        except (TypeError, ValueError):
            continue
        counts[(table, op, alias)] = counts.get((table, op, alias), 0) + 1
    return [
        {"handler": handler, "kind": "db", "target": table, "op": op, "database": alias, "n": n}
        for (table, op, alias), n in sorted(counts.items(), key=_obs_sort_key)
    ]


def _key(o: dict) -> tuple:
    return (o.get("handler"), o.get("target"), o.get("op"), o.get("database"))


def _obs_sort_key(key: tuple) -> tuple:
    return tuple("" if p is None else str(p) for p in key)


def merge_observations(existing: list, new: list) -> list:
    """Concatenate two obs lists, dropping non-db/unattributed rows and summing `n` across matching
    `(handler, target, op, database)`. Returns a new list sorted by that key."""
    acc: dict = {}
    for o in list(existing or []) + list(new or []):
        if not isinstance(o, dict) or o.get("kind") != "db":
            continue
        if not o.get("handler") or not o.get("target"):
            continue
        key = _key(o)
        if key in acc:
            acc[key]["n"] = acc[key].get("n", 1) + o.get("n", 1)
        else:
            acc[key] = dict(o)
    return [acc[k] for k in sorted(acc, key=_obs_sort_key)]


def write_evidence(path: str, handler: str | None, records: list) -> None:
    """Atomically read-merge-write the evidence JSON list. No handler or no DB records → no write."""
    obs = records_to_obs(handler, records)
    if not obs:
        return
    existing = _read_existing(path)
    merged = merge_observations(existing, obs)
    # shortcut: whole-file rewrite is not concurrency-safe. Upgrade to per-process files or a lock
    # when multiple workers report to the same path.
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(merged, f, indent=2)
    os.replace(tmp, path)


def _read_existing(path: str) -> list:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (ValueError, OSError):
        return []
    return data if isinstance(data, list) else []
