"""Reuse between repeat scans of one checkout: which endpoints can be rebuilt from the last scan (desktop, opt-in)."""
import hashlib
import json
import os
import tempfile

from lenscheck.engine import analyzer as A

SCHEMA = 1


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
    out = {}
    for rel in files:
        try:
            text = index.source(os.path.join(index.root, rel))
        except (OSError, UnicodeDecodeError, ValueError):
            text = None
        out[rel] = hashlib.blake2b(text.encode("utf-8"), digest_size=16).hexdigest() if text is not None else ""
    return out


def valid(index, entry):
    """Every file the endpoint read is still there with the same content."""
    return all(h and hashes(index, [rel])[rel] == h for rel, h in entry["deps"].items())


def _fact_digests(facts):
    return {k: hashlib.sha256(json.dumps(v, sort_keys=True, default=str).encode("utf-8")).hexdigest()
            for k, v in facts.items()}


def load(index):
    """Sets index.reuse when the last snapshot fits this engine and these repo-wide facts; returns why not ("" if it does)."""
    try:
        with open(os.path.join(snapshot_dir(index.root), "reuse.json"), encoding="utf-8") as f:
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
    index.reuse = snap.get("entries") or {}
    return ""


def save(index):
    facts = index._fingerprint_facts()
    _write(snapshot_dir(index.root), {
        "schema": SCHEMA, "engine": A._engine_sha1(),
        "fingerprint": index.fingerprint(), "facts": _fact_digests(facts), "entries": index.reuse_out})
