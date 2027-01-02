#!/usr/bin/env python3
"""
Post the semantic review to a PR: a sticky summary comment, and (optionally) an inline comment
pinned to the exact changed line for every finding we can anchor.

    python lenscheck/review/post.py <pr_number> <body_file> [--json review.json] [--inline] [--label] [--dry-run]

Sticky comment (always): find the prior comment carrying the hidden marker and PATCH it, else
POST a new one — repeated pushes update in place instead of piling up.

Inline (opt-in; needs --json + --inline): read the structured review and, for every finding whose
location lands on a line this PR actually changed, post a review comment anchored there. A finding
we can't anchor (its line isn't in the diff — GitHub would 422) is left to the sticky comment,
which always carries the full review. Prior Lenscheck inline comments (marker-tagged) are deleted
first so pushes don't stack duplicates. We only pin a comment where we can prove the line changed.

Label (opt-in; needs --json + --label): apply one `lenscheck:*` triage label for the PR's top
severity so the queue is scannable at a glance; a prior Lenscheck label is replaced, not stacked.

Uses `gh api` (present on GitHub runners) with GITHUB_TOKEN.
"""
import json
import os
import re
import subprocess
import sys
from urllib.parse import quote

from lenscheck import ghauth

MARKER = "<!-- semantic-review -->"
MAX_INLINE = 10          # inline review comments per PR, worst first
# One triage label per severity tier — the PR's worst signal picks exactly one.
LABELS = {"🔴": "lenscheck:🔴security", "🟠": "lenscheck:🟠payment",
          "🟡": "lenscheck:🟡new-write", "🟢": "lenscheck:🟢safe-refactor"}
_SEV_ORDER = ["🔴", "🟠", "🟡", "🟢"]


def gh_api(args, input_text=None):
    kw = {}
    if ghauth.app_configured():
        tok = ghauth.github_token()
        if tok:
            kw["env"] = dict(os.environ, GH_TOKEN=tok)
    return subprocess.run(["gh", "api", *args], input=input_text, text=True, encoding="utf-8",
                          capture_output=True, **kw)


def post_sticky(repo, pr, body_file, dry):
    """Upsert the one summary comment (unchanged behavior)."""
    body = MARKER + "\n" + open(body_file, encoding="utf-8").read()
    existing_id = None
    if not dry:
        r = gh_api([f"repos/{repo}/issues/{pr}/comments", "--paginate"])
        if r.returncode == 0 and r.stdout.strip():
            for c in json.loads(r.stdout):
                if MARKER in (c.get("body") or ""):
                    existing_id = c["id"]
                    break

    payload = json.dumps({"body": body})
    if existing_id:
        method, url = "PATCH", f"repos/{repo}/issues/comments/{existing_id}"
    else:
        method, url = "POST", f"repos/{repo}/issues/{pr}/comments"

    if dry:
        print(f"[dry-run] {method} {url}\n[dry-run] body bytes: {len(body)}")
        print("-" * 60)
        print(body[:800] + ("…" if len(body) > 800 else ""))
        return

    r = gh_api(["-X", method, url, "--input", "-"], input_text=payload)
    if r.returncode != 0:
        sys.exit(f"gh api failed: {r.stderr}")
    print(f"{'updated' if existing_id else 'created'} sticky comment on PR #{pr}")


def _split_loc(where):
    """'path/to/file.py:123' -> ('path/to/file.py', 123); None if there's no usable line."""
    path, sep, line = (where or "").rpartition(":")
    if not sep or not line.isdigit():
        return None
    return path, int(line)


def _human_why(why):
    """Readable why text: drop :read/:write suffixes and code marks, capitalise the first letter."""
    s = re.sub(r":(read|write)\b", "", why or "").replace("`", "")
    return s[:1].upper() + s[1:] if s else s


def _route_label(route):
    s = re.sub(r"<(?:\w+:)?(\w+)>", r"{\1}", route or "")
    if not s.startswith("/") and not re.match(r"^[a-z]+:", s):
        s = "/" + s
    return s


def _worst_sev(sevs):
    known = [s for s in sevs if s in _SEV_ORDER]
    return min(known, key=_SEV_ORDER.index) if known else ""


def build_inline_comments(review):
    """(comments, n_unanchored): one anchored comment per changed line, at most five.

    A change is anchored to the first of its `investigate` locations that falls on a changed
    line — preferring a specific fact line (a write/external/PII) over the handler definition.
    Changes anchored to the same line are merged; each distinct why becomes one plain text line.
    Changes with no in-diff location are counted as unanchored and left to the sticky comment."""
    changed = {p: set(v) for p, v in (review.get("changed_lines") or {}).items()}
    groups, unanchored = {}, 0
    for c in review.get("changes", []):
        hits = []
        for i, inv in enumerate(c.get("investigate", [])):
            loc = _split_loc(inv.get("where", ""))
            if loc and loc[1] in changed.get(loc[0], ()):
                hits.append((i, loc, inv.get("fact", "")))
        if not hits:
            unanchored += 1
            continue
        facts = [h for h in hits if h[0] >= 1]          # index 0 is the handler def; >=1 is a fact
        _, (path, line), fact = (facts or hits)[0]
        by_why = groups.setdefault((path, line), {})
        entry = by_why.setdefault(c.get("why", ""),
                                  {"sev": c.get("sev", ""), "routes": []})
        entry["routes"].append(_route_label(c.get("route", "")))
        entry["sev"] = _worst_sev([entry["sev"], c.get("sev", "")]) or entry["sev"]

    comments = []
    for (path, line), by_why in groups.items():
        lines, sevs = [], []
        for why, entry in by_why.items():
            n = len(entry["routes"])
            human = _human_why(why)
            if n > 1:
                text = (f"{entry['sev']} {human} — reached from {n} endpoints: "
                        f"{', '.join(entry['routes'][:3])}")
                if n > 3:
                    text += f" +{n - 3} more"
            else:
                text = f"{entry['sev']} {human} — on {entry['routes'][0]}"
            lines.append(text)
            sevs.append(entry["sev"])
        comments.append({"path": path, "line": line, "side": "RIGHT",
                         "body": MARKER + "\n" + "\n".join(lines),
                         "_sev": _worst_sev(sevs)})

    comments.sort(key=lambda c: _SEV_ORDER.index(c["_sev"]) if c["_sev"] in _SEV_ORDER
                  else len(_SEV_ORDER))
    n_dropped = max(0, len(comments) - MAX_INLINE)
    comments = comments[:MAX_INLINE]
    for c in comments:
        c.pop("_sev", None)
    return comments, unanchored + n_dropped


def post_inline(repo, pr, review, dry):
    """Post one PR review whose comments are pinned to changed lines; roll the rest into its body."""
    comments, unanchored = build_inline_comments(review)
    if not comments:
        print(f"[inline] nothing anchorable — {unanchored} finding(s) left to the sticky comment")
        return

    header = f"{MARKER}\n### ✦ Lenscheck — {len(comments)} finding(s) pinned to changed lines"
    if unanchored:
        header += (f"\n\n{unanchored} more finding(s) touch code outside this diff — "
                   "see the summary comment for the full review.")
    payload = json.dumps({"event": "COMMENT", "body": header, "comments": comments})

    if dry:
        print(f"[dry-run] POST repos/{repo}/pulls/{pr}/reviews  "
              f"({len(comments)} inline, {unanchored} rolled up)")
        for c in comments:
            print(f"[dry-run]   {c['path']}:{c['line']}  {c['body'].splitlines()[1]}")
        return

    # delete our prior inline comments so repeated pushes don't stack duplicates
    r = gh_api([f"repos/{repo}/pulls/{pr}/comments", "--paginate"])
    if r.returncode == 0 and r.stdout.strip():
        for c in json.loads(r.stdout):
            if MARKER in (c.get("body") or ""):
                gh_api(["-X", "DELETE", f"repos/{repo}/pulls/comments/{c['id']}"])

    r = gh_api(["-X", "POST", f"repos/{repo}/pulls/{pr}/reviews", "--input", "-"], input_text=payload)
    if r.returncode != 0:
        print(f"::warning::could not post inline review: {r.stderr.strip()}")
        return
    print(f"posted {len(comments)} inline comment(s) on PR #{pr} ({unanchored} left to sticky)")


def pick_label(review):
    """The single triage label for this PR — the worst severity across semantic changes, invariant
    alerts, and intent contradictions. No signal at all → the 🟢 safe-refactor label."""
    sevs = [c.get("sev") for c in review.get("changes", [])]
    sevs += [f.get("sev") for f in review.get("invariants", [])
             if f.get("kind") in ("NEW VIOLATION", "WEAKENING")]
    sevs += [c.get("sev") for c in review.get("contradictions", [])]
    sevs = [s for s in sevs if s in LABELS]
    top = min(sevs, key=_SEV_ORDER.index) if sevs else "🟢"
    return LABELS[top]


def post_label(repo, pr, review, dry):
    """Apply one `lenscheck:*` triage label (top severity), replacing any prior Lenscheck label so pushes
    don't stack. Adding a label that doesn't exist yet creates it (GitHub default color)."""
    target = pick_label(review)
    if dry:
        print(f"[dry-run] label PR #{pr} → {target} (drop any other lenscheck:* label)")
        return

    r = gh_api(["-X", "POST", f"repos/{repo}/issues/{pr}/labels", "--input", "-"],
               input_text=json.dumps({"labels": [target]}))
    if r.returncode != 0:
        print(f"::warning::could not add label {target} "
              f"(needs 'permissions: issues: write'): {r.stderr.strip()}")
        return
    # the POST returns the issue's full label set — drop any earlier lenscheck:* label that isn't ours
    for lbl in json.loads(r.stdout or "[]"):
        name = lbl.get("name", "") if isinstance(lbl, dict) else ""
        if name.startswith("lenscheck:") and name != target:
            gh_api(["-X", "DELETE", f"repos/{repo}/issues/{pr}/labels/{quote(name, safe='')}"])
    print(f"labeled PR #{pr}: {target}")


def main():
    args = sys.argv[1:]
    dry = "--dry-run" in args
    inline = "--inline" in args
    label = "--label" in args
    json_path = args[args.index("--json") + 1] if "--json" in args else None
    positional = [a for a in args if not a.startswith("--") and a != json_path]
    if len(positional) < 2:
        sys.exit("usage: post.py <pr_number> <body_file> "
                 "[--json review.json] [--inline] [--label] [--dry-run]")
    pr, body_file = positional[0], positional[1]
    repo = os.environ.get("GITHUB_REPOSITORY", "OWNER/REPO")

    post_sticky(repo, pr, body_file, dry)

    review = None
    if inline or label:
        if not json_path or not os.path.exists(json_path):
            print("::warning::--inline/--label need --json <review.json>; skipping")
        else:
            review = json.load(open(json_path, encoding="utf-8"))
    if inline and review is not None:
        post_inline(repo, pr, review, dry)
    if label and review is not None:
        post_label(repo, pr, review, dry)


if __name__ == "__main__":
    main()
