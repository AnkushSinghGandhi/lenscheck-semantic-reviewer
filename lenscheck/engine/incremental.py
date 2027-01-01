"""Reuse between repeat scans of one checkout: which endpoints can be rebuilt from the last scan (desktop, opt-in)."""
import hashlib
import json
import os
import tempfile

from lenscheck.engine import analyzer as A

SCHEMA = 2                     # 2: every path is relative to the absolute analysis root


def snapshot_dir(root):
    """The checkout's cache folder: the same place repo/factindex.py uses (the engine may not import repo/)."""
    base = os.environ.get("LENSCHECK_INDEX_DIR") or os.path.join(os.path.expanduser("~"), ".cache", "lenscheck", "index")
    return os.path.join(base, hashlib.blake2b(os.path.abspath(root).encode(), digest_size=8).hexdigest())


def _write(d, obj):
    """Atomic: a reader never sees half a snapshot. A failed write is skipped; the next scan is then a full one."""
    tmp = None
    try:
        os.makedirs(d, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=d, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f)
        os.replace(tmp, os.path.join(d, "reuse.json"))
    except (OSError, TypeError, ValueError):
        if tmp and os.path.exists(tmp):
            os.remove(tmp)


def hashes(index, files):
    seen = index.__dict__.setdefault("_digests", {})       # one digest per file per run
    out = {}
    for rel in files:
        if rel not in seen:
            try:
                text = index.source(os.path.join(index.root, rel))
            except (OSError, UnicodeDecodeError, ValueError):
                text = None
            seen[rel] = hashlib.blake2b(text.encode("utf-8"), digest_size=16).hexdigest() if text is not None else ""
        out[rel] = seen[rel]
    return out


def _sound(entries):
    """Every record is shaped as save() writes it: an endpoint dict and at least one file with its digest."""
    if not isinstance(entries, dict):
        return False
    for e in entries.values():
        if not isinstance(e, dict) or not isinstance(e.get("ep"), dict):
            return False
        deps = e.get("deps")
        if not isinstance(deps, dict) or not deps or not all(
                isinstance(f, str) and f and isinstance(h, str) and h for f, h in deps.items()):
            return False
        for field in ("e1_route_handler", "e2_auth", "e3_db_tables", "e4_external", "e5_async", "e6_pii", "e7_cache"):
            v = e["ep"].get(field)
            if not isinstance(v, dict) or v.get("status") not in (A.VERIFIED, A.POTENTIAL, A.UNKNOWN, A.NA):
                return False
            if not isinstance(v.get("items"), list) or not all(isinstance(item, str) for item in v["items"]):
                return False
            if not isinstance(v.get("note"), str):
                return False
    return True


def valid(index, entry):
    """Every file the endpoint read is still there with the same content (no files listed: not valid)."""
    deps = entry.get("deps") if isinstance(entry, dict) else None
    if not isinstance(deps, dict) or not deps:
        return False
    current = hashes(index, list(deps))
    return all(h and current[rel] == h for rel, h in deps.items())


def _fact_digests(facts):
    return {k: hashlib.sha256(json.dumps(v, sort_keys=True, default=str).encode("utf-8")).hexdigest()
            for k, v in facts.items()}


def load(index):
    """Sets index.reuse when the last snapshot fits this engine and these repo-wide facts; returns why not ("" if it does)."""
    try:
        with open(os.path.join(snapshot_dir(index.cache_id or index.root), "reuse.json"), encoding="utf-8") as f:
            snap = json.load(f)
    except (OSError, ValueError):
        return "no snapshot"
    if not isinstance(snap, dict):
        return "no snapshot"
    if snap.get("schema") != SCHEMA or snap.get("engine") != A._engine_sha1():
        return "engine changed"
    if snap.get("fingerprint") != index.fingerprint():
        old = snap.get("facts") if isinstance(snap.get("facts"), dict) else {}
        new = _fact_digests(index._fingerprint_facts())
        diff = next((k for k in sorted(set(old) | set(new)) if old.get(k) != new.get(k)), "")
        return "repo-wide facts changed: " + diff
    if not _sound(snap.get("entries")):
        return "snapshot unreadable"
    index.reuse = snap["entries"]
    return ""


def save(index):
    facts = index._fingerprint_facts()
    _write(snapshot_dir(index.cache_id or index.root), {
        "schema": SCHEMA, "engine": A._engine_sha1(),
        "fingerprint": index.fingerprint(), "facts": _fact_digests(facts), "entries": index.reuse_out})
