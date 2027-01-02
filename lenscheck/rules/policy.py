#!/usr/bin/env python3
"""Lenscheck branch rules — one JSON policy decides who reviews a PR and how strict the gate is.

Schema v1:
    {"version": 1,
     "default": {"runner": "actions|bot|off", "mode": "strict|balanced|quiet" (optional),
                 "rules": [{"base": <glob>, "fail_on": "off|none|violation|crit"}]},
     "repos": {"owner/name": {"runner": ..., "rules": [...]}},
     "monitor": ["owner/name", ...]}   # optional: the repos the dashboard analyzes

Rules are first-match; every entry's last rule must be "*". Sources are either
`file:PATH` (or a bare path) or `github:OWNER/REPO/PATH@REF`.
"""
import argparse
import base64
import fnmatch
import hashlib
import json
import os
import re
import sys
import tempfile
import urllib.error
import urllib.request
from datetime import date, datetime, timezone

try:
    from lenscheck import ghauth
except ImportError:          # policy.py is copied and run alone by the Action, before lenscheck is installed
    ghauth = None

FAIL_ON = ("off", "none", "violation", "crit")
RUNNERS = ("actions", "bot", "off")
MODES = ("strict", "balanced", "quiet")       # mirrors lenscheck.review.diff.MODES
ROLES = ("viewer", "engineer", "security", "lead", "admin")
MAX_BYTES = 64 * 1024
BRANCH_PREFIX = "lenscheck-policy/"
API = "https://api.github.com/"
_PATTERN = re.compile(r"^[A-Za-z0-9._/*?-]{1,200}$")
_SLUG = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_REF = re.compile(r"^[A-Za-z0-9._/-]+$")
_RULE = re.compile(r"^[a-z0-9-]+(:[^,\s]{1,180})?$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class PolicyError(Exception):
    def __init__(self, errors):
        errors = [errors] if isinstance(errors, str) else list(errors)
        self.errors = errors
        super().__init__("; ".join(errors))


class Conflict(PolicyError):
    pass


def _check_entry(where, entry, errors):
    if not isinstance(entry, dict):
        errors.append(f"{where}: must be an object with runner and rules")
        return
    for k in entry:
        if k not in ("runner", "rules", "mode"):
            errors.append(f"{where}: unknown key '{k}'")
    if entry.get("runner") not in RUNNERS:
        errors.append(f"{where}: runner must be one of actions, bot, off")
    if "mode" in entry and entry["mode"] not in MODES:
        errors.append(f"{where}: mode must be one of strict, balanced, quiet")
    rules = entry.get("rules")
    if not isinstance(rules, list) or not rules:
        errors.append(f"{where}: rules must be a non-empty list")
        return
    seen = set()
    for i, rule in enumerate(rules):
        w = f"{where}.rules[{i}]"
        if not isinstance(rule, dict):
            errors.append(f"{w}: must be an object")
            continue
        for k in rule:
            if k not in ("base", "fail_on"):
                errors.append(f"{w}: unknown key '{k}'")
        base = rule.get("base")
        if not isinstance(base, str) or not _PATTERN.match(base):
            errors.append(f"{w}: base must be 1-200 characters of letters, digits, . _ / - * ?")
        if rule.get("fail_on") not in FAIL_ON:
            errors.append(f"{w}: fail_on must be one of off, none, violation, crit")
        if isinstance(base, str):
            if base in seen:
                errors.append(f"{w}: duplicate base pattern '{base}'")
            seen.add(base)
    last = rules[-1]
    if not isinstance(last, dict) or last.get("base") != "*":
        errors.append(f'{where}: the last rule must be "*" (all other branches)')


def _is_date(s):
    if not _DATE.match(s):
        return False
    try:
        date.fromisoformat(s)
    except ValueError:
        return False
    return True


def validate(pol):
    """Every problem with `pol`, each located (`where: message`). Empty list means valid."""
    errors = []
    if not isinstance(pol, dict):
        return ["policy: must be a JSON object"]
    if pol.get("version") != 1:
        errors.append("version: must be 1")
    for k in pol:
        if k not in ("version", "default", "repos", "access", "monitor", "accepted"):
            errors.append(f"policy: unknown key '{k}'")
    default = pol.get("default")
    if not isinstance(default, dict):
        errors.append("default: must be an object with runner and rules")
    else:
        _check_entry("default", default, errors)
    repos = pol.get("repos", {})
    if not isinstance(repos, dict):
        errors.append("repos: must be an object")
    else:
        seen = set()
        for key, entry in repos.items():
            if not _SLUG.match(str(key)):
                errors.append(f"repos.{key}: must be owner/name")
                continue
            low = key.lower()
            if low in seen:
                errors.append(f"repos.{key}: duplicate repo (names ignore case)")
                continue
            seen.add(low)
            _check_entry(f"repos.{key}", entry, errors)
    if "access" in pol:
        access = pol["access"]
        if not isinstance(access, dict):
            errors.append("access: must be an object")
        else:
            for k, val in access.items():
                if k not in ROLES:
                    errors.append(f"access: unknown role '{k}'")
                    continue
                if not isinstance(val, list):
                    errors.append(f"access.{k}: must be a list of group names")
                    continue
                for i, g in enumerate(val):
                    if (not isinstance(g, str) or not 0 < len(g) <= 200 or g != g.strip()
                            or "," in g or any(ord(c) < 32 for c in g)):
                        errors.append(f"access.{k}[{i}]: group must be 1-200 characters, "
                                      "no commas or surrounding spaces")
    if "monitor" in pol:
        monitor = pol["monitor"]
        if not isinstance(monitor, list):
            errors.append("monitor: must be a list of owner/name")
        elif len(monitor) > 200:
            errors.append("monitor: at most 200 repos")
        else:
            seen = set()
            for i, slug in enumerate(monitor):
                # `.`/`..` parts match the pattern but name a path, not a repo (the worker clones these)
                if not isinstance(slug, str) or not _SLUG.match(slug) or set(slug.split("/")) & {".", ".."}:
                    errors.append(f"monitor[{i}]: must be owner/name")
                    continue
                low = slug.lower()
                if low in seen:
                    errors.append(f"monitor[{i}]: duplicate repo (names ignore case)")
                    continue
                seen.add(low)
    if "accepted" in pol:
        accepted = pol["accepted"]
        if not isinstance(accepted, list):
            errors.append("accepted: must be a list")
        else:
            if len(accepted) > 2000:
                errors.append("accepted: at most 2000 entries")
            seen = set()
            for i, entry in enumerate(accepted):
                w = f"accepted[{i}]"
                if not isinstance(entry, dict):
                    errors.append(f"{w}: must be an object")
                    continue
                for k in entry:
                    if k not in ("repo", "rule", "route", "reason", "by", "at", "until"):
                        errors.append(f"{w}: unknown key '{k}'")
                repo_ok = isinstance(entry.get("repo"), str) and _SLUG.match(entry["repo"])
                if not repo_ok:
                    errors.append(f"{w}: repo must be owner/name")
                rule_ok = isinstance(entry.get("rule"), str) and _RULE.match(entry["rule"])
                if not rule_ok:
                    errors.append(f"{w}: rule must be an invariant id")
                route = entry.get("route")
                route_ok = (isinstance(route, str) and 1 <= len(route) <= 500
                            and not any(ord(c) < 32 for c in route))
                if not route_ok:
                    errors.append(f"{w}: route must be 1-500 characters")
                reason = entry.get("reason")
                if not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
                    errors.append(f"{w}: reason is required (at most 500 characters)")
                by = entry.get("by")
                if by is not None and (not isinstance(by, str) or len(by) > 200):
                    errors.append(f"{w}: by must be at most 200 characters")
                for key in ("at", "until"):
                    val = entry.get(key)
                    if val is not None and (not isinstance(val, str) or not _is_date(val)):
                        errors.append(f"{w}: {key} must be a date (YYYY-MM-DD)")
                if repo_ok and rule_ok and route_ok:
                    key = (entry["repo"].lower(), entry["rule"], route)
                    if key in seen:
                        errors.append(f"{w}: duplicate (same repo, rule and route)")
                    seen.add(key)
    return errors


def accepted_for(pol, slug, today=None):
    """This repo's live accepted findings, keyed by (rule, route); expired entries are omitted."""
    if not slug or not isinstance(pol, dict):
        return {}
    if today is None:
        today = date.today().isoformat()
    out = {}
    for entry in pol.get("accepted") or []:
        if not isinstance(entry, dict):
            continue
        if not isinstance(entry.get("repo"), str) or entry["repo"].lower() != slug.lower():
            continue
        until = entry.get("until")
        if until and until < today:
            continue
        out[(entry.get("rule"), entry.get("route"))] = entry
    return out


def parse(text):
    """Parse and validate policy text; returns `(policy | None, errors)`."""
    if len(text.encode("utf-8")) > MAX_BYTES:
        return None, ["policy: too large (max 64 KB)"]
    try:
        pol = json.loads(text)
    except ValueError as e:
        return None, [f"policy: not valid JSON ({e})"]
    errs = validate(pol)
    return (None, errs) if errs else (pol, [])


def resolve(pol, slug, base):
    """The first rule matching `base` for `slug` (repo entry wins over the default)."""
    entry, source = None, "default"
    for key, val in (pol.get("repos") or {}).items():
        if key.lower() == (slug or "").lower():
            entry, source = val, "repo"
            break
    if entry is None:
        entry = pol["default"]
    mode = entry.get("mode") or pol["default"].get("mode")     # a repo without its own mode takes the default's
    for i, rule in enumerate(entry["rules"]):
        if fnmatch.fnmatchcase(base or "", rule["base"]):
            return {"runner": entry["runner"], "fail_on": rule["fail_on"], "mode": mode,
                    "rule": i, "pattern": rule["base"], "source": source}
    return {"runner": entry["runner"], "fail_on": "off", "mode": mode, "rule": None,
            "pattern": None, "source": source}


def starter():
    """The settings a fresh install starts from: Actions reviews every PR and only comments."""
    return {"version": 1, "default": {"runner": "actions", "rules": [{"base": "*", "fail_on": "none"}]}}


def blob_sha(data):
    """Git's blob id for `data` (the sha GitHub reports for a file)."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def parse_source(src):
    """`file:PATH` / bare path / `github:OWNER/REPO/PATH@REF` → a source dict."""
    if not isinstance(src, str) or not src:
        raise ValueError("empty policy source")
    if src.startswith("github:"):
        rest = src[len("github:"):]
        if "@" not in rest:
            raise ValueError("github source needs @ref")
        head, ref = rest.rsplit("@", 1)
        parts = head.split("/", 2)
        if len(parts) != 3:
            raise ValueError("github source must be OWNER/REPO/PATH@REF")
        owner, repo, path = parts
        slug = f"{owner}/{repo}"
        if not _SLUG.match(slug):
            raise ValueError("owner/repo must be owner/name")
        if not path or path.startswith("/") or ".." in path.split("/") or not _REF.match(path):
            raise ValueError("invalid path")
        if not _REF.match(ref) or ".." in ref.split("/"):
            raise ValueError("invalid ref")
        for part in (owner, repo, path, ref):
            if part.startswith("-"):
                raise ValueError("parts may not start with '-'")
        return {"kind": "github", "repo": slug, "path": path, "ref": ref}
    if src.startswith("file:"):
        path = src[len("file:"):]
        if not path:
            raise ValueError("empty policy source")
        return {"kind": "file", "path": path}
    return {"kind": "file", "path": src}


def github_http(method, url, body=None, token=None):
    """Minimal GitHub REST call. HTTP statuses are returned; network errors raise. The token defaults to the
    settings one (LENSCHECK_POLICY_TOKEN, else the dashboard's GitHub token)."""
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "lenscheck"}
    tok = token or os.environ.get("LENSCHECK_POLICY_TOKEN") or (ghauth.github_token() if ghauth else None)
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            status, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, (json.loads(raw) if raw else {})
        except ValueError:
            return e.code, {}
    try:
        return status, (json.loads(raw) if raw else {})
    except ValueError:
        return status, {}


def _github_contents(http, repo, path, ref):
    return http("GET", f"{API}repos/{repo}/contents/{path}?ref={ref}")


def load(src, http=None):
    """Read and validate the policy at `src`; returns `(policy, sha)`."""
    http = http or github_http
    s = parse_source(src)
    if s["kind"] == "file":
        path = s["path"]
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError as e:
            raise PolicyError(f"policy: cannot read {path}: {e}")
        pol, errs = parse(data.decode("utf-8"))
        if errs:
            raise PolicyError(errs)
        return pol, blob_sha(data)
    repo, path, ref = s["repo"], s["path"], s["ref"]
    status, resp = _github_contents(http, repo, path, ref)
    if status != 200:
        raise PolicyError(f"policy: GitHub {status} reading {repo}/{path}@{ref}")
    text = base64.b64decode(resp.get("content") or "").decode("utf-8")
    pol, errs = parse(text)
    if errs:
        raise PolicyError(errs)
    return pol, resp.get("sha")


def _title_body(cur_pol, pol, editor):
    changed = []
    if not isinstance(cur_pol, dict):
        cur_pol = {}
    if cur_pol.get("default") != pol.get("default"):
        changed.append("default")
    old = cur_pol.get("repos") or {}
    new = pol.get("repos") or {}
    for key in sorted(set(old) | set(new)):
        if old.get(key) != new.get(key):
            changed.append(key)
    title = "Lenscheck rules: " + (", ".join(changed) if changed else "update")
    body = (f"Proposed from the Lenscheck dashboard by {editor}.\n\n"
            "Merge to apply. The bot picks it up on its next poll; Actions on the next PR push.")
    return title, body


def save(src, pol, sha, editor, http=None):
    """Write a valid policy back: file in place, GitHub as a branch + PR (never to `ref`)."""
    errs = validate(pol)
    if errs:
        raise PolicyError(errs)
    http = http or github_http
    s = parse_source(src)
    text = json.dumps(pol, indent=2, ensure_ascii=False) + "\n"

    if s["kind"] == "file":
        path = s["path"]
        try:
            with open(path, "rb") as f:
                current = blob_sha(f.read())
        except OSError:
            current = None
        if current != sha:
            raise Conflict("policy: changed since you loaded it — reload")
        d = os.path.dirname(path) or "."
        fd, tmp = tempfile.mkstemp(dir=d)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:   # the sha is of these exact bytes, on Windows too
                f.write(text)
            os.replace(tmp, path)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return {"saved": True, "sha": blob_sha(text.encode("utf-8"))}

    repo, path, ref = s["repo"], s["path"], s["ref"]
    status, resp = _github_contents(http, repo, path, ref)
    if not 200 <= status < 300:
        raise PolicyError(f"policy: GitHub {status} on read: {resp.get('message', '')}")
    cur_sha = resp.get("sha")
    try:
        cur_pol = json.loads(base64.b64decode(resp.get("content") or "").decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        cur_pol = {}
    if cur_sha != sha:
        raise Conflict("policy: changed since you loaded it — reload")
    if cur_pol == pol:
        raise PolicyError("policy: no changes to propose")

    title, body = _title_body(cur_pol, pol, editor)
    return open_file_pr(http, repo, path, ref, text, title, body, file_sha=sha)


def open_file_pr(http, repo, path, ref, text, title, body, file_sha=None, branch_prefix=BRANCH_PREFIX,
                 what="policy"):
    """Propose `text` as the new `path` of `repo` as a pull request into `ref`: a new branch from `ref`, one
    commit, one PR, never a push to `ref`. `file_sha` is the file's blob sha on `ref` (None for a new file).
    Returns {"pr", "url", "branch"}; a failed step raises PolicyError with GitHub's message."""
    status, resp = http("GET", f"{API}repos/{repo}/git/ref/heads/{ref}")
    if not 200 <= status < 300:
        raise PolicyError(f"{what}: GitHub {status} on branch ref: {resp.get('message', '')}")
    base_sha = (resp.get("object") or {}).get("sha")
    branch = branch_prefix + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")

    status, resp = http("POST", f"{API}repos/{repo}/git/refs",
                        {"ref": "refs/heads/" + branch, "sha": base_sha})
    if not 200 <= status < 300:
        raise PolicyError(f"{what}: GitHub {status} on create branch: {resp.get('message', '')}")

    put = {"message": title, "content": base64.b64encode(text.encode("utf-8")).decode("ascii"), "branch": branch}
    if file_sha:
        put["sha"] = file_sha
    status, resp = http("PUT", f"{API}repos/{repo}/contents/{path}", put)
    if not 200 <= status < 300:
        raise PolicyError(f"{what}: GitHub {status} on commit: {resp.get('message', '')}")

    status, resp = http("POST", f"{API}repos/{repo}/pulls",
                        {"title": title, "head": branch, "base": ref, "body": body})
    if not 200 <= status < 300:
        raise PolicyError(f"{what}: GitHub {status} on open PR: {resp.get('message', '')}")
    return {"pr": resp.get("number"), "url": resp.get("html_url"), "branch": branch}


def pending(src, http=None):
    """Open policy PRs proposed by save (`lenscheck-policy/*` heads); files have none."""
    http = http or github_http
    s = parse_source(src)
    if s["kind"] == "file":
        return []
    status, resp = http("GET", f"{API}repos/{s['repo']}/pulls?state=open&per_page=50")
    if status != 200:
        return []
    out = []
    for pr in resp or []:
        head = (pr.get("head") or {}).get("ref") or ""
        if head.startswith(BRANCH_PREFIX):
            out.append({"number": pr.get("number"), "url": pr.get("html_url"),
                        "title": pr.get("title"), "author": (pr.get("user") or {}).get("login"),
                        "created_at": pr.get("created_at")})
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog="lenscheck policy")
    sub = ap.add_subparsers(dest="command", required=True)
    v = sub.add_parser("validate", help="read and validate a policy source")
    v.add_argument("src", help="file:PATH or github:OWNER/REPO/PATH@REF")
    c = sub.add_parser("check", help="decide whether a runner should review a PR")
    c.add_argument("--policy", required=True, help="policy source")
    c.add_argument("--repo", required=True, help="PR repo, owner/name")
    c.add_argument("--base", required=True, help="PR base branch")
    c.add_argument("--runner", choices=["actions", "bot"], required=True)
    c.add_argument("--fallback-fail-on", choices=["none", "violation", "crit"], default="none")
    c.add_argument("--github-output", help="file to append run=/fail_on=/reason= to")
    args = ap.parse_args(argv)

    if args.command == "validate":
        try:
            load(args.src)
        except (PolicyError, ValueError) as e:
            for m in (e.errors if isinstance(e, PolicyError) else [str(e)]):
                print(m)
            return 1
        print("ok")
        return 0

    mode = None
    try:
        pol, _ = load(args.policy)
    except Exception as e:
        fb = args.fallback_fail_on
        print(f"::warning::Lenscheck policy unreadable, using fail_on={fb}: {e}")
        run, fail_on, reason = True, fb, "policy unreadable"
    else:
        d = resolve(pol, args.repo, args.base)
        run = d["runner"] == args.runner and d["fail_on"] != "off"
        fail_on, mode = d["fail_on"], d["mode"]
        reason = f"rule {d['rule'] + 1} ({d['pattern']}) for {args.repo}, {d['source']}"
        if d["runner"] != args.runner:
            reason += "; runner is " + d["runner"]

    lines = [f"run={'true' if run else 'false'}", f"fail_on={fail_on}", f"mode={mode or ''}", f"reason={reason}"]
    for line in lines:
        print(line)
    if args.github_output:
        with open(args.github_output, "a", encoding="utf-8") as f:
            for line in lines:
                f.write(line + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
