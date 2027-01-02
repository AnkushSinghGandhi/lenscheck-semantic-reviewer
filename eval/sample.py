#!/usr/bin/env python3
"""Sample Lenscheck's claims from real repos into a self-contained labeling page.

Each sampled claim keeps the code that backs it, so a person can mark it
True / False / Unsure in the browser without leaving the file.
"""
import argparse
import datetime
import hashlib
import json
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from lenscheck.engine import analyze_repo  # noqa: E402
from lenscheck.review.diff import auth_str, is_open  # noqa: E402

QUOTA = {"open_write": 15, "authed_write": 10, "write": 10, "pii": 8, "external": 7}
HERE = os.path.dirname(os.path.abspath(__file__))


def _raw(ep, edge):
    obj = getattr(ep, edge, None)
    return list(getattr(obj, "items", None) or [])


def _status(ep, edge):
    obj = getattr(ep, edge, None)
    return getattr(obj, "status", "") if obj is not None else ""


def _read_lines(repo_root, path):
    try:
        with open(os.path.join(repo_root, path), encoding="utf-8", errors="replace") as fh:
            return fh.read().splitlines()
    except OSError:
        return None


def _snippet(repo_root, path, lineno, before, after):
    lines = _read_lines(repo_root, path)
    if lines is None:
        return None
    start = max(1, lineno - before)
    end = lineno + after
    chunk = lines[start - 1:end]
    if not chunk:
        return None
    return {"path": path, "start": start, "lines": chunk, "mark": lineno}


def _snippets(repo_root, ep, evidence):
    out = []
    seen = set()

    def add(sn):
        if sn is None:
            return
        key = (sn["path"], sn["start"])
        if key in seen:
            return
        seen.add(key)
        out.append(sn)

    add(_snippet(repo_root, ep.file, ep.line, 3, 12))       # the handler itself
    for fact in evidence:
        if " @ " not in fact:
            continue
        loc = fact.rsplit(" @ ", 1)[1].strip()
        try:
            path, line_s = loc.rsplit(":", 1)
            lineno = int(line_s)
        except (ValueError, IndexError):
            continue
        add(_snippet(repo_root, path, lineno, 3, 3))       # the flagged evidence line
        if len(out) >= 4:
            break
    return out[:4]


def _candidates(repo, path, eps):
    by_type = {t: [] for t in QUOTA}

    def make(kind, ep, claim, evidence, status):
        rid = hashlib.sha1(f"{repo}|{kind}|{ep.route}|{claim}".encode("utf-8")).hexdigest()[:12]
        return {
            "id": rid,
            "repo": repo,
            "type": kind,
            "route": ep.route,
            "handler": ep.handler,
            "kind": ep.kind,
            "file": ep.file,
            "line": ep.line,
            "auth": auth_str(ep),
            "claim": claim,
            "status": status,
            "evidence": evidence,
            "snippets": _snippets(path, ep, evidence),
        }

    for ep in eps:
        writes = [x for x in _raw(ep, "e3_db_tables") if ":write" in x]
        tables = sorted({x.split(":")[0] for x in writes})
        if getattr(ep, "kind", "http") == "http" and writes:
            if is_open(ep):
                by_type["open_write"].append(make(
                    "open_write", ep,
                    f"anyone can write {', '.join(tables)} without logging in",
                    writes[:5], _status(ep, "e2_auth")))
            else:
                by_type["authed_write"].append(make(
                    "authed_write", ep,
                    f"only authenticated callers can write {', '.join(tables)} ({auth_str(ep)})",
                    writes[:5], _status(ep, "e2_auth")))

        for fact in writes:
            table = fact.split(":")[0]
            via = " (through a helper call)" if "(via call)" in fact else ""
            by_type["write"].append(make(
                "write", ep, f"writes table {table}{via}", [fact], _status(ep, "e3_db_tables")))

        for fact in _raw(ep, "e6_pii"):
            text = fact.split(" @ ")[0]
            by_type["pii"].append(make(
                "pii", ep, f"handles personal data: {text}", [fact], _status(ep, "e6_pii")))

        for fact in _raw(ep, "e4_external"):
            text = fact.split(" @ ")[0]
            by_type["external"].append(make(
                "external", ep, f"calls an external service: {text}", [fact], _status(ep, "e4_external")))

    return by_type


def main(argv=None):
    # Windows pipes default to the ANSI code page, which cannot print → or 🔴.
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure") and \
                (stream.encoding or "").lower().replace("-", "") != "utf8":
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Sample Lenscheck claims for human labeling.")
    ap.add_argument("repos", nargs="+", metavar="REPO")
    ap.add_argument("--out", default=None, help="output directory")
    ap.add_argument("--n", type=int, default=50, help="target sample size")
    ap.add_argument("--seed", type=int, default=1, help="sampling seed")
    args = ap.parse_args(argv)

    out = args.out or os.path.join(
        os.path.expanduser("~"), "lenscheck-eval", datetime.date.today().isoformat())
    os.makedirs(out, exist_ok=True)

    repos = [os.path.basename(os.path.abspath(p)) for p in args.repos]
    all_candidates = {t: [] for t in QUOTA}
    for path in args.repos:
        name = os.path.basename(os.path.abspath(path))
        eps = analyze_repo(path)
        cands = _candidates(name, path, eps)
        for t in QUOTA:
            all_candidates[t].extend(cands[t])

    items = []
    rng = random.Random(args.seed)                     # one stream, so types don't sample in lockstep
    for t in QUOTA:
        cands = sorted(all_candidates[t], key=lambda c: c["id"])
        k = round(QUOTA[t] * args.n / 50)
        chosen = cands if len(cands) <= k else rng.sample(cands, k)
        items.extend(chosen)

    seen = set()
    unique = []
    for item in items:
        if item["id"] in seen:
            continue
        seen.add(item["id"])
        unique.append(item)
    items = unique
    items.sort(key=lambda i: (list(QUOTA).index(i["type"]), i["repo"], i["route"], i["claim"]))

    with open(os.path.join(out, "sample.jsonl"), "w", encoding="utf-8") as fh:
        for item in items:
            fh.write(json.dumps(item, ensure_ascii=False) + "\n")

    with open(os.path.join(HERE, "label.template.html"), encoding="utf-8") as fh:
        template = fh.read()
    payload = json.dumps(items, ensure_ascii=False).replace("</", "<\\/")
    with open(os.path.join(out, "label.html"), "w", encoding="utf-8") as fh:
        fh.write(template.replace("__SAMPLE__", payload))

    print(f"{len(items)} claims from {len(repos)} repo(s) → {out}/label.html")
    print("note: the sample contains your code — keep it out of public repos and chats.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
