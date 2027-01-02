#!/usr/bin/env python3
"""
lenscheck digest — an org-wide leadership roll-up, built from the triage labels Lenscheck already applies
to each PR. No re-analysis, no GitHub Advanced Security, no per-PR data collection: it just counts
the open PRs across an org that still carry each `lenscheck:*` label.

    lenscheck digest --org acme
    lenscheck digest --org acme --repos repos.txt --slack "$SLACK_WEBHOOK"

For each severity tier Lenscheck labels a PR with — 🔴security / 🟠payment / 🟡new-write — count the
*open* PRs org-wide that still carry it. That's "risky changes sitting in review right now", in one
line, for someone who never opens a PR. With --repos it also reports adoption (how many repos have
a workflow that uses Lenscheck) and moat status (how many ship a confirmed invariants file).

Stay honest: a count we couldn't fetch is rendered `?`, never `0` — same rule as the analyzer, an
unknown is never shown as a zero.

Pure pieces (build_digest / slack_payload) take plain data so they unit-test offline; the GitHub
reads and the Slack POST are the only network calls and are injectable for tests.
"""
import argparse
import base64
import json
import re
import sys
import urllib.error
import urllib.request
from urllib.parse import quote

from lenscheck import ghauth

# Single source of truth for the label names is the poster that applies them.
try:
    from lenscheck.review.post import LABELS
except Exception:                                   # pragma: no cover - import fallback
    LABELS = {"🔴": "lenscheck:🔴security", "🟠": "lenscheck:🟠payment",
              "🟡": "lenscheck:🟡new-write", "🟢": "lenscheck:🟢safe-refactor"}

# Tiers a leader cares about (🟢 safe-refactor is noise for a digest — omitted).
DISPLAY = ["🔴", "🟠", "🟡"]
SEV_DESC = {"🔴": "security / PII / unauth write", "🟠": "money path",
            "🟡": "new DB write / external"}

WORKFLOWS_DIR = ".github/workflows"
# adoption marker: a step with the Action, or a job that calls a shared lenscheck.yml workflow
USES_LENSCHECK = re.compile(r"""^[ \t]*(?:-[ \t]+)?uses:[ \t]*["']?[^\s#"']*lenscheck""", re.I | re.M)
INVARIANTS_PATH = "lenscheck-invariants.json"           # moat marker


def github_get(url):
    """GET a GitHub REST URL as parsed JSON. Uses GITHUB_TOKEN (needed for org-wide search and
    private repos). Raises on any non-200 so callers can tell 'unknown' from 'zero'."""
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                               "User-Agent": "lenscheck"})
    tok = ghauth.github_token()
    if tok:
        req.add_header("Authorization", f"Bearer {tok}")
    return json.load(urllib.request.urlopen(req, timeout=30))


def severity_counts(org, fetch=github_get):
    """{sev: open-PR-count} across `org`, one search per tier. A tier we couldn't fetch is None
    (unknown) rather than 0, so the digest never claims 'all clear' when it just failed to look."""
    counts = {}
    for sev in DISPLAY:
        q = f'org:{org} is:pr is:open label:"{LABELS[sev]}"'
        try:
            data = fetch("https://api.github.com/search/issues?q=" + quote(q) + "&per_page=1")
            counts[sev] = int(data.get("total_count", 0))
        except Exception:
            counts[sev] = None
    return counts


def _get_or_none(url, fetch):
    """The JSON at `url`, or None when GitHub says it isn't there (404). Any other error is raised."""
    try:
        return fetch(url)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def repo_adoption(full_name, fetch=github_get):
    """(live, moat) for `full_name` (owner/repo) on its default branch: does a workflow use Lenscheck,
    and is there a confirmed invariants file. Raises when the repo can't be read."""
    repo = f"https://api.github.com/repos/{full_name}"
    found = _get_or_none(f"{repo}/contents/{WORKFLOWS_DIR}", fetch)
    if found is None:
        fetch(repo)     # GitHub also answers 404 for a private repo the token can't see: raise for that
    names = [f["name"] for f in found or [] if f["name"].endswith((".yml", ".yaml"))]

    def uses_lenscheck(name):
        text = fetch(f"{repo}/contents/{WORKFLOWS_DIR}/{quote(name)}").get("content") or ""
        return bool(USES_LENSCHECK.search(base64.b64decode(text).decode("utf-8", "replace")))

    live = "lenscheck.yml" in names or any(uses_lenscheck(n) for n in names)
    return live, _get_or_none(f"{repo}/contents/{INVARIANTS_PATH}", fetch) is not None


def adoption_counts(repos, fetch=github_get):
    """{total, live, moat, unknown} over an explicit repo list: how many have a workflow that uses
    Lenscheck, how many ship a confirmed invariants file, how many couldn't be read. Used only when
    --repos is given (org search can't see file paths)."""
    counts = {"total": len(repos), "live": 0, "moat": 0, "unknown": 0}
    for r in repos:
        try:
            live, moat = repo_adoption(r, fetch)
        except Exception:
            counts["unknown"] += 1
        else:
            counts["live"] += live
            counts["moat"] += moat
    return counts


def build_digest(org, counts, adoption=None):
    """Render the digest text (pure). `?` for an unknown (unfetched) tier — never a fake 0."""
    def fmt(v):
        return "?" if v is None else str(v)
    lines = [f"*Lenscheck digest — {org}*  (open PRs by risk)"]
    for sev in DISPLAY:
        lines.append(f"{sev} {fmt(counts.get(sev)):>3}  {SEV_DESC[sev]}")
    if adoption:
        lines.append(f"adoption: {adoption['live']}/{adoption['total']} repos live · "
                     f"invariants confirmed in {adoption['moat']}")
        unknown = adoption.get("unknown")
        if unknown:
            lines[-1] += f" · {unknown} {'repo' if unknown == 1 else 'repos'} couldn't be read"
    return "\n".join(lines)


def slack_payload(text):
    return {"text": text}


def post_slack(webhook, text):
    body = json.dumps(slack_payload(text)).encode("utf-8")
    req = urllib.request.Request(webhook, data=body,
                                 headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=30)


def _read_repo_list(path):
    with open(path, encoding="utf-8") as f:
        return [ln.strip() for ln in f if ln.strip() and not ln.startswith("#")]


def run(org, repos_file=None, slack=None):
    counts = severity_counts(org)
    adoption = adoption_counts(_read_repo_list(repos_file)) if repos_file else None
    text = build_digest(org, counts, adoption)
    print(text)
    if slack:
        post_slack(slack, text)
        print("\n[posted to Slack]")
    return text


def main():
    ap = argparse.ArgumentParser(
        prog="lenscheck digest",
        description="Org-wide leadership roll-up from the labels Lenscheck already applies to PRs.")
    ap.add_argument("--org", required=True, help="GitHub org/owner to summarize")
    ap.add_argument("--repos", help="optional file of owner/repo lines → adds an adoption line")
    ap.add_argument("--slack", help="Slack incoming-webhook URL to post the digest to")
    args = ap.parse_args()
    if not ghauth.github_token():
        print("warning: no GitHub token (GITHUB_TOKEN or a GitHub App) — org search will be rate-limited or empty",
              file=sys.stderr)
    run(args.org, repos_file=args.repos, slack=args.slack)


if __name__ == "__main__":
    main()
