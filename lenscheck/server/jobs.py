"""Background analysis for the dashboard, hosted (`dashboard serve`) or local (`lenscheck serve`).

A slow analysis (map, audit, review, cross-repo) never runs inside a request. A page asks for the last saved
result and gets it at once; a job refreshes it in the background and the page swaps the new one in. Results live
on disk, keyed by repo, branch and commit, so a restart still has something to show.

Each analysis runs in its own subprocess: the engine keeps module-level switches (`analyzer._EXT`), so two
analyses in one process would race, and a subprocess can be killed when it hangs.

Hosted, a repo is `owner/name`: a managed clone that a job fetches first. Local, a repo is a path on this machine
(or a git URL, cloned into lenscheck's own cache): a working copy is analyzed as it is and never fetched, reset or
checked out, and an empty branch means its working tree.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone

from lenscheck import gitutil
from lenscheck.repo.map import SEV_ORDER
from lenscheck.review import diff
from lenscheck.review.diff import CRIT, HIGH, MED, severity_mode
from lenscheck.rules import policy as policy_mod
from lenscheck.server import dashboard as dash

KINDS = ("sync", "map", "audit", "review", "crossrepo", "dashboard", "invariants", "blame", "flow")
RETRY_AFTER = 60        # seconds before a failed analysis is tried again without being asked
FORCE_EVERY = 60        # seconds between two forced refreshes of one result by one person
DASHBOARD_EVERY = 300   # seconds between two Overview refreshes, whoever presses it (minutes of CPU each)
PR_REF = "refs/lenscheck/pr/{}"
TREND_KEEP = 90         # per-commit points kept in an audit's history, for its trend line
KEEP_JOBS = 300         # finished jobs remembered for status polling
ERR_LIMIT = 300
_SAVE_LOCK = threading.Lock()  # also serialize threads on platforms without fcntl
_BEGAN = {"last": 0.0, "lock": threading.Lock()}


def _began():
    """time.time(), strictly increasing in this process. Windows' clock can repeat a value for ~15 ms, and a tie
    would let an older run replace a newer one. shortcut: two processes can still tie there; the later save wins."""
    with _BEGAN["lock"]:
        _BEGAN["last"] = max(time.time(), _BEGAN["last"] + 1e-6)
        return _BEGAN["last"]


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _hash(*parts):
    return hashlib.sha1("|".join(parts).encode()).hexdigest()[:10]


def _safe(text):
    return re.sub(r"[^\w.-]+", "_", text)[:60]


# ---- the saved results -----------------------------------------------------------------------------------

class Store:
    """The last good result per (kind, repo, name), one JSON file each. Atomic writes; a damaged file is a miss."""

    def __init__(self, root):
        self.root = root

    def _path(self, kind, repo, name):
        return os.path.join(self.root, _repo_dir(repo), kind, name + ".json")

    def get(self, kind, repo, name):
        try:
            with open(self._path(kind, repo, name), encoding="utf-8") as f:
                rec = json.load(f)
        except (OSError, ValueError):
            return None
        return rec if isinstance(rec, dict) and rec.get("sha") else None

    def put(self, kind, repo, name, rec):
        dash._write_json(self._path(kind, repo, name), rec)


def _repo_dir(repo):
    """The folder of one repo's results: owner__name, or a local path's name plus a hash (long paths that share a
    parent would collide once cut to length)."""
    if repo.startswith("_") or dash.clone_path("", repo):
        return _safe(repo.replace("/", "__"))
    return _safe(os.path.basename(repo.rstrip("/")) or "repo") + "-" + _hash(repo)


def target(spec):
    """(kind, repo, name): where this analysis's last result is saved."""
    kind = spec["kind"]
    if kind == "dashboard":
        return kind, "_dashboard", "overview"
    if kind == "crossrepo":
        keys = [json.dumps(r, sort_keys=True) if isinstance(r, dict) else r for r in spec["repos"]]
        return kind, "_cross", _hash(*sorted(keys), str(bool(spec.get("writes_only"))))
    if kind == "review":
        parts = [str(spec.get(k) or "") for k in ("base", "head", "merge", "commit")]
        if spec.get("pr"):
            parts.append(f"pr{spec['pr']}")
        if spec.get("worktree"):
            parts.append("worktree")
        return kind, spec["repo"], _hash(*parts, *sorted(spec.get("others") or []))
    if kind == "sync":
        return kind, spec["repo"], "clone"
    if kind == "invariants":                    # discovery walks the default branch's history
        return kind, spec["repo"], "default"
    if kind == "blame":
        return kind, spec["repo"], _hash(spec["id"], spec.get("route") or "")
    if kind == "flow":
        parts = [str(spec.get(k) or "") for k in ("branch", "q", "journey", "pick")]
        if spec.get("explain"):                 # an explained trace is its own result; a fresh one is not
            parts.append("explain")
        return kind, spec["repo"], _hash(*parts, *sorted(spec.get("others") or []))
    branch = spec.get("branch") or ""
    return kind, spec["repo"], f"{_safe(branch)}-{_hash(branch)}"


# ---- what is on disk right now (no network) --------------------------------------------------------------

def _git(path, *args):
    r = subprocess.run(["git", "-C", path, *args], capture_output=True, text=True, encoding="utf-8", timeout=60)
    return r.stdout.strip() if r.returncode == 0 else ""


def rev(path, ref, local=False):
    """The commit `ref` names here, or None: a clone's remote branch first, a working copy's own branch first."""
    if not ref or ref.startswith("-"):          # it lands in git's argv
        return None
    for cand in ((ref, f"origin/{ref}") if local else (f"origin/{ref}", ref)):
        out = _git(path, "rev-parse", "--verify", "--quiet", cand + "^{commit}")
        if out:
            return out
    return None


def default_branch(path, local=False):
    out = _git(path, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    if "/" in out:
        return out.split("/", 1)[1]
    if local:                                   # a working copy with no remote: main, master, else where it is
        for name in ("main", "master"):
            if _git(path, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}"):
                return name
        return _git(path, "rev-parse", "--abbrev-ref", "HEAD") or None
    return None


def branches(path, local=False):
    """Branch names, most recently changed first: a clone's remote branches; a working copy's own, then the
    remote ones it does not have."""
    out = _git(path, "for-each-ref", "--sort=-committerdate", "--format=%(refname:short)", "refs/remotes/origin")
    remote = [b[len("origin/"):] for b in out.splitlines() if b.startswith("origin/") and b != "origin/HEAD"]
    if not local:
        return remote
    own = _git(path, "for-each-ref", "--sort=-committerdate", "--format=%(refname:short)", "refs/heads").splitlines()
    return own + [b for b in remote if b not in own]


def local_repo(rid):
    """Local mode: the repo `rid` names. A git URL is its cache clone (None until a job has cloned it); a path is
    a git work tree's root, resolved. None for anything else."""
    if not isinstance(rid, str) or not rid or rid.startswith("-"):
        return None
    if gitutil.is_url(rid):
        return gitutil.cached_clone(rid)
    path = os.path.realpath(os.path.expanduser(rid))
    marker = os.path.join(path, ".git")
    if os.path.isdir(marker):
        return path
    # Linked worktrees and submodules have a .git file pointing to the real Git directory.
    return path if os.path.isfile(marker) and gitutil.git_toplevel(path) == path else None


def canon(rid):
    """Local mode: one id per repo, so `.` and its full path share their saved results."""
    return rid if gitutil.is_url(rid) else local_repo(rid)


def worktree_sha(path):
    try:
        return gitutil.worktree_snapshot(path).sha
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        raise ValueError("Could not read the working tree. Check the checkout and retry.") from exc


def _clone(ctx, slug):
    if ctx.get("local"):
        return local_repo(slug)
    path = dash.clone_path(ctx["clone_dir"], slug)
    return path if path and os.path.isdir(os.path.join(path, ".git")) else None


def _prepare(ctx, rid):
    """The repo on disk, ready to analyze. Hosted: the managed clone, fetched. Local: the working copy as it is,
    never fetched or reset; a git URL is cloned or fetched into lenscheck's cache."""
    if not ctx.get("local"):
        return dash.ensure_repo(ctx["clone_dir"], rid, ctx["allowed_orgs"])
    if gitutil.is_url(rid):
        return gitutil.ensure_local(rid)
    path = local_repo(rid)
    if not path:
        raise RuntimeError(f"{rid} is not a git repository on this machine")
    return path


def _review_shas(path, spec, local=False):
    """The commits a review compares, from the clone. A PR's head is known once a job fetched it (else None)."""
    if spec.get("pr"):
        head = rev(path, PR_REF.format(spec["pr"]))
        return {"pr": head} if head else None
    shas = {}
    for k in ("base", "head", "merge", "commit"):
        if spec.get(k):
            shas[k] = rev(path, spec[k], local)
            if not shas[k]:
                raise ValueError(f"unknown {k} {spec[k]!r}")
    return shas


def _repo_branch(item):
    """`owner/name@branch` or `/path/to/repo@branch` → (repo, branch or None); a git URL takes no branch."""
    if isinstance(item, dict):
        return item.get("repo"), item.get("branch")
    if gitutil.is_url(item):
        return item, None
    if item.startswith(("/", "~", ".")) or os.path.isabs(item):   # a path may hold an "@" of its own: the last one, if a ref follows
        if "@" in item and os.path.isdir(os.path.expanduser(item)):
            return item, None   # older links can name a literal folder containing @
        head, sep, tail = item.rpartition("@")
        return (head, tail or None) if sep and head and ":" not in tail else (item, None)
    slug, _, branch = item.partition("@")
    return slug, branch or None


def local_sha(ctx, spec):
    """The commit this result would be about, from the clone on disk; None when the repo is not cloned yet.

    Raises ValueError for a branch or ref the clone does not have."""
    kind = spec["kind"]
    if kind == "dashboard":
        return None
    if kind == "flow" and spec.get("others"):  # a trace into other repos is stale when any of them moves
        own = local_sha(ctx, dict(spec, others=None))
        return own and _plus_others(ctx, spec, own)
    if kind == "crossrepo":
        shas = []
        for item in spec["repos"]:
            slug, branch = _repo_branch(item)
            sha = local_sha(ctx, {"kind": "audit", "repo": slug, "branch": branch})
            if sha is None:
                return None
            shas.append(sha[:12])
        return "+".join(shas)
    path = _clone(ctx, spec["repo"])
    if not path:
        return None
    local = bool(ctx.get("local"))
    if kind == "sync":
        return _git(path, "rev-parse", "HEAD") or None
    if local and kind in ("invariants", "blame"):      # both walk the history behind HEAD
        return rev(path, "HEAD", local)
    if local and kind in ("map", "audit", "flow") and not spec.get("branch"):
        return worktree_sha(path)
    if kind == "review":
        shas = _review_shas(path, spec, local)
        if shas is None:
            return None
        sha = "..".join(s[:12] for s in shas.values())
        if spec.get("worktree"):
            sha += ".." + worktree_sha(path)
        return _plus_others(ctx, spec, sha)
    branch = spec.get("branch") or default_branch(path, local)
    sha = rev(path, branch, local)
    if not sha:
        raise ValueError(f"unknown branch {branch!r}")
    return sha


def _plus_others(ctx, spec, sha):
    """`sha` plus the commits of the other repos the result is also about, or None while one is unknown."""
    for item in spec.get("others") or []:
        slug, branch = _repo_branch(item)
        other = local_sha(ctx, {"kind": "audit", "repo": slug, "branch": branch})
        if other is None:
            return None
        sha += "+" + other[:12]
    return sha


# ---- doing the work (fetch, then analyze in a subprocess) ------------------------------------------------

def _analyze(ctx, work):
    """Run `lenscheck.server.jobrun` on `work` in a child process and return its JSON result."""
    pkg_parent = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    env = dash.git_env(ctx.get("token"))            # a partial clone fetches blobs lazily, so git needs the token
    env["PYTHONPATH"] = pkg_parent + os.pathsep + env.get("PYTHONPATH", "")
    with tempfile.TemporaryDirectory(prefix="lc_job_") as tmp:
        spec_file, out_file = os.path.join(tmp, "spec.json"), os.path.join(tmp, "out.json")
        with open(spec_file, "w", encoding="utf-8") as f:
            json.dump(work, f)
        try:
            r = subprocess.run([sys.executable, "-m", "lenscheck.server.jobrun", spec_file, out_file],
                               capture_output=True, text=True, encoding="utf-8", env=env, cwd=pkg_parent, timeout=ctx["timeout"])
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"analysis timed out after {ctx['timeout']}s")
        if r.returncode != 0:
            raise RuntimeError((r.stderr or "analysis failed").strip()[-ERR_LIMIT:])
        with open(out_file, encoding="utf-8") as f:
            return json.load(f)


def fetch_pr(ctx, path, slug, n):
    """Fetch PR #n's head into the clone. Returns (refs, base_from): the base comes from the GitHub API when
    this server can read the PR, else it is the merge-base with the default branch, and base_from says which."""
    with dash.repo_lock(path):
        r = subprocess.run(["git", "-C", path, "fetch", "-q", "--no-tags", "origin",
                            f"+pull/{n}/head:{PR_REF.format(n)}"], env=dash.git_env(ctx.get("token")),
                           capture_output=True, text=True, encoding="utf-8", timeout=int(os.environ.get("LENSCHECK_GIT_TIMEOUT", "900")))
    if r.returncode != 0:
        raise RuntimeError(f"could not fetch PR #{n}: " + dash._err_tail(r))
    head = rev(path, PR_REF.format(n))
    api = ctx.get("github_json") or (None if os.environ.get("LENSCHECK_GIT_BASE") else diff._github_json)
    if api:
        try:
            base = rev(path, api(f"https://api.github.com/repos/{slug}/pulls/{n}")["base"]["sha"])
            if base:
                return {"base": base, "head": head}, "the PR's base on GitHub"
        except Exception:                       # no token, rate limit, private repo: fall back below
            pass
    default = default_branch(path)
    base = _git(path, "merge-base", f"origin/{default}", head) if default else ""
    if not base:
        raise RuntimeError(f"PR #{n}: cannot find its base (no GitHub API access and no merge-base)")
    return {"base": base, "head": head}, f"merge-base with {default} (GitHub API not reachable)"


def _mode(ctx, slug):
    """This repo's review mode from the settings (strict | balanced | quiet), else the desktop's own choice
    (Preferences), or None: the review's default. The team's settings win wherever they name a mode.
    shortcut: a saved result does not go stale when the mode changes (as with accepted findings): it applies from the
    next Refresh or commit, since reading the settings on every page view would fetch them each time."""
    if not ctx.get("policy"):
        return _preferred(ctx)
    try:
        pol, _ = policy_mod.load(ctx["policy"])
    except Exception:
        return _preferred(ctx)
    return policy_mod.resolve(pol, slug, None)["mode"] or _preferred(ctx)


def _preferred(ctx):
    choose = ctx.get("default_mode")
    return choose() if choose else None


def _accepted(ctx, slug):
    """This repo's accepted findings from the settings, as entries (the child keys them). Unreadable settings
    accept nothing, so findings show rather than hide."""
    if not ctx.get("policy"):
        return []
    try:
        pol, _ = policy_mod.load(ctx["policy"])
    except Exception as e:
        print(f"warning: settings unreadable, no finding is accepted: {type(e).__name__}: {e}", file=sys.stderr)
        return []
    return [e for e in (pol or {}).get("accepted") or []
            if isinstance(e, dict) and str(e.get("repo") or "").lower() == slug.lower()]


def run_job(ctx, spec):
    """Fetch what the job needs, then analyze it. Returns (sha, data)."""
    kind = spec["kind"]
    if kind == "dashboard":
        if not ctx.get("policy") or not ctx.get("out"):
            raise RuntimeError("no settings file — set LENSCHECK_POLICY")
        data = _analyze(ctx, {"kind": kind, "policy": ctx["policy"], "clone_dir": ctx["clone_dir"],
                              "out": ctx["out"]})
        return data["generated_at"], data
    if kind == "crossrepo":
        for item in spec["repos"]:
            _prepare(ctx, _repo_branch(item)[0])
    else:
        path = _prepare(ctx, spec["repo"])
    if kind == "review":
        return _run_review(ctx, spec, path)
    for item in spec.get("others") or []:          # a trace into other repos needs them too
        _prepare(ctx, _repo_branch(item)[0])
    sha = local_sha(ctx, spec)
    if kind == "sync":
        return sha, {"branches": branches(path), "default": default_branch(path)}
    if kind == "crossrepo":
        repos = []
        for item in spec["repos"]:
            slug, branch = _repo_branch(item)
            repos.append(_at(_clone(ctx, slug), local_sha(ctx, {"kind": "audit", "repo": slug, "branch": branch})))
        return sha, _analyze(ctx, {"kind": kind, "repos": repos, "writes_only": bool(spec.get("writes_only")),
                                   "desktop": bool(ctx.get("desktop"))})
    work = {"kind": kind, "path": path, "repo": spec["repo"], "branch": spec.get("branch"), "sha": sha,
            **{k: spec.get(k) for k in ("id", "route", "q", "journey", "pick")}}
    if kind == "map" and "reuse" in spec:
        work["reuse"] = spec["reuse"]
    if kind == "audit" and ctx.get("desktop"):
        work["with_map"] = True             # the audit's analysis is saved as the repo map too
    remote_policy = kind == "audit" and ctx.get("desktop") and (ctx.get("policy") or "").startswith("github:")
    if remote_policy:
        try:
            pol, _ = policy_mod.load(ctx["policy"])
            work["mode"] = policy_mod.resolve(pol, spec["repo"], None)["mode"] or _preferred(ctx)
            exceptions = list(policy_mod.accepted_for(pol, spec["repo"]).values())
        except Exception:
            work["mode"] = _preferred(ctx)
            exceptions = None
    elif kind in ("audit", "map"):
        work["mode"] = _mode(ctx, spec["repo"])
    if kind == "flow":
        work.update(sha=local_sha(ctx, dict(spec, others=None)) if spec.get("others") else sha,   # its own commit
                    others=[_at(_clone(ctx, s), local_sha(ctx, {"kind": "audit", "repo": s, "branch": b}))
                            for s, b in map(_repo_branch, spec.get("others") or [])],
                    explain=bool(spec.get("explain")) and bool(ctx.get("local")) and not ctx.get("desktop"),
                    refresh=bool(spec.get("refresh")))
    data = _analyze(ctx, work)
    if remote_policy:
        data.update(policy_source=ctx["policy"], exceptions=exceptions or [], policy_error=exceptions is None)
    return sha, data


def _at(path, sha):
    """How the engine names a repo at a commit; a working tree is just its path."""
    return path if sha.startswith("wt-") else f"{path}@{sha}"


def _run_review(ctx, spec, path):
    """The Impact report: the review plus team rules (the repo's own file at head), accepted findings and the
    reach into the other repos, all from one job so every section is about the same commits."""
    local = bool(ctx.get("local"))
    if spec.get("worktree") and (not local or gitutil.is_url(spec["repo"])):
        raise RuntimeError("The working tree needs a local checkout.")
    for item in spec.get("others") or []:
        _prepare(ctx, _repo_branch(item)[0])
    work = {"kind": "review", "path": path, "repo": spec["repo"], "accepted": _accepted(ctx, spec["repo"]),
            "mode": _mode(ctx, spec["repo"])}
    if spec.get("pr"):
        if local and not gitutil.is_url(spec["repo"]):     # a PR lives on GitHub: never fetched into a working copy
            raise RuntimeError("to review a PR here, give the repo as its GitHub URL, or compare its branch with the base")
        slug = "/".join(diff._gh_owner_repo(spec["repo"])) if local else spec["repo"]
        work["refs"], base_from = fetch_pr(ctx, path, slug, spec["pr"])
        work["pr"] = {"number": spec["pr"], "base_from": base_from}
    else:
        work["refs"] = _review_shas(path, spec, local)
        if spec.get("worktree"):
            work["worktree"] = worktree_sha(path)
    work["others"] = []
    for item in spec.get("others") or []:
        slug, branch = _repo_branch(item)
        work["others"].append(_at(_clone(ctx, slug), local_sha(ctx, {"kind": "audit", "repo": slug, "branch": branch})))
    # The cache key must describe the resolved commits we passed to the child even
    # when a branch moves between resolution and analysis.
    refs = work["refs"]
    key = refs["head"][:12] if spec.get("pr") else "..".join(v[:12] for v in refs.values())
    if work.get("worktree"):
        key += ".." + work["worktree"]
    key = _plus_others(ctx, spec, key)
    return key, _analyze(ctx, work)


def _save(store, spec, sha, data, began, job_id=None, unless_same=False):
    """`unless_same`: keep a saved result of this same revision and mode (an audit's copy of the map must not
    replace the map's own record: a saved API is pinned to that record's time)."""
    kind, repo, name = target(spec)
    rec = {"sha": sha, "job_id": job_id, "branch": spec.get("branch"), "computed_at": _now(),
           "took_s": round(time.time() - began, 1), "began": began, "data": data, "engine": diff._lenscheck_version()}
    if kind == "map":
        # Two different map jobs may finish in the same second, even at the same revision.
        rec["computed_at"] = datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
    # The worker and server share the result directory. Hold the existing file lock convention across
    # the comparison, history update and atomic write; the lock lives beside the prunable results tree.
    with _SAVE_LOCK, dash.repo_lock(store.root):
        prev = store.get(kind, repo, name) or {}
        if prev.get("began", 0) > began:       # an older run finishing late must not replace a newer one
            return
        if unless_same and prev.get("sha") == sha and (prev.get("data") or {}).get("mode") == (data or {}).get("mode"):
            return
        if kind == "audit":                     # one point per commit, so a branch's risk has a trend line
            counts = {}
            for r in (data or {}).get("rows") or []:
                counts[r["sev"]] = counts.get(r["sev"], 0) + 1
            mode = severity_mode((data or {}).get("mode"))
            # a strict count is not comparable with a balanced one: the trend restarts when the mode changes
            hist = [p for p in prev.get("history") or [] if p.get("sha") != sha and severity_mode(p.get("mode")) == mode]
            hist.append({"sha": sha, "at": rec["computed_at"], "crit": counts.get(CRIT, 0), "high": counts.get(HIGH, 0),
                         "med": counts.get(MED, 0), "mode": mode})
            rec["history"] = hist[-TREND_KEEP:]
        store.put(kind, repo, name, rec)


def prewarm(store, ctx, slugs, runner=run_job, resolver=local_sha):
    """Save the audit of each repo's default branch whose commit changed, so a first visit has something to show.

    A failing repo is reported and skipped. Returns the repos it recomputed."""
    done = []
    for slug in slugs:
        spec = {"kind": "audit", "repo": slug, "branch": None}
        try:
            sha = resolver(ctx, spec)
            rec = store.get(*target(spec))
            if sha is None or (rec and rec["sha"] == sha):
                continue
            began = _began()
            sha, data = runner(ctx, spec)
            _save(store, spec, sha, data, began)
            done.append(slug)
        except Exception as e:
            print(f"warning: audit of {slug} failed: {type(e).__name__}: {str(e)[-ERR_LIMIT:]}", file=sys.stderr)
    return done


def _size(root):
    total = 0
    for d, _, files in os.walk(root):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(d, f))
            except OSError:
                pass
    return total


def _age_days(path, now):
    try:
        return (now - os.path.getmtime(path)) / 86400
    except OSError:
        return None


_SHA = re.compile(r"^[0-9a-f]{7,40}$")


def prune(results_root, clone_dir, monitored, results_days=30, clone_days=30, now=None):
    """Free the disk the hosted dashboard fills: saved results older than `results_days` or of a branch the
    clone no longer has, and clones nobody fetched for `clone_days` that are not monitored. Returns what it did
    and the sizes left, for Settings."""
    now = now or time.time()
    gone = 0
    for d, _, files in os.walk(results_root):
        for fn in files:
            path = os.path.join(d, fn)
            rec = None
            try:
                with open(path, encoding="utf-8") as f:
                    rec = json.load(f)
            except (OSError, ValueError):
                pass
            old = (_age_days(path, now) or 0) > results_days
            branch = (rec or {}).get("branch") if isinstance(rec, dict) else None
            slug = os.path.relpath(d, results_root).split(os.sep)[0].replace("__", "/", 1)
            clone = _clone({"clone_dir": clone_dir}, slug) if branch and not _SHA.match(branch) else None
            if old or (clone and branch not in branches(clone)):
                try:
                    os.remove(path)
                    gone += 1
                except OSError:
                    pass
    keep = {m.lower() for m in monitored}
    dropped = []
    for owner in sorted(os.listdir(clone_dir)) if os.path.isdir(clone_dir) else []:
        for name in sorted(os.listdir(os.path.join(clone_dir, owner))) if os.path.isdir(os.path.join(clone_dir, owner)) else []:
            slug, path = f"{owner}/{name}", os.path.join(clone_dir, owner, name)
            if slug.lower() in keep or not os.path.isdir(os.path.join(path, ".git")):
                continue
            with dash.repo_lock(path):           # a job fetching it now has just made it "used"
                last = min((a for a in (_age_days(os.path.join(path, ".git", f), now) for f in ("FETCH_HEAD", "HEAD"))
                            if a is not None), default=0)
                if last > clone_days:
                    shutil.rmtree(path, ignore_errors=True)
                    dropped.append(slug)
    return {"results_pruned": gone, "clones_pruned": dropped, "clone_bytes": _size(clone_dir),
            "results_bytes": _size(results_root), "at": _now()}


# ---- the job table ---------------------------------------------------------------------------------------

class Jobs:
    """One job per result (so ten people pressing Refresh run it once), a few at a time, newest result on disk."""

    def __init__(self, store, ctx, runner=None, resolver=None, workers=2):
        self.store = store
        self.ctx = ctx
        self.runner = runner or run_job
        self.resolver = resolver or local_sha
        self.slots = threading.Semaphore(workers)
        self.lock = threading.Lock()
        self.on_finished = None
        self.by_key = {}        # result key -> its latest job
        self.by_id = {}
        self.forced = {}        # (who, key) -> when they last forced a refresh

    @staticmethod
    def _key(spec):
        return "|".join(target(spec))

    def _view(self, job):
        return {k: job.get(k) for k in ("id", "kind", "repo", "state", "queued_at", "started_at",
                                        "finished_at", "error", "sha")} if job else None

    def get_job(self, job_id):
        with self.lock:
            return self._view(self.by_id.get(job_id))

    def _active(self, job):
        return bool(job) and job["state"] in ("queued", "running")

    def _start(self, spec, key, who):
        job = {"id": uuid.uuid4().hex[:12], "kind": spec["kind"], "repo": target(spec)[1], "state": "queued",
               "queued_at": _now(), "started_at": None, "finished_at": None, "error": None, "sha": None,
               "_at": time.time(), "_by": who}
        self.by_key[key] = job
        self.by_id[job["id"]] = job
        for old in sorted((j for j in self.by_id.values() if not self._active(j)), key=lambda j: j["_at"])[
                :max(0, len(self.by_id) - KEEP_JOBS)]:
            self.by_id.pop(old["id"], None)
        threading.Thread(target=self._work, args=(spec, key, job), daemon=True).start()
        print(json.dumps({"audit": "job", "job": job["id"], "kind": spec["kind"], "target": key, "user": who,
                          "at": job["queued_at"]}), flush=True)
        return job

    def _work(self, spec, key, job):
        with self.slots:
            with self.lock:
                job.update(state="running", started_at=_now())
            began = _began()
            try:
                sha, data = self.runner(self.ctx, spec)
                same = data.pop("_map", None) if spec["kind"] == "audit" and isinstance(data, dict) else None
                if self.on_finished and spec["kind"] == "map":
                    with self.lock:
                        job["_publishing"] = threading.Event()
                _save(self.store, spec, sha, data, began, job["id"])
                if same is not None:
                    _save(self.store, dict(spec, kind="map"), sha, same, began, job["id"], unless_same=True)
                final = dict(state="done", sha=sha, finished_at=_now())
            except Exception as e:                      # a failed analysis must not kill the server
                final = dict(state="failed", error=str(e)[-ERR_LIMIT:] or type(e).__name__, finished_at=_now(),
                             _at=time.time())
                data = None
            if self.on_finished:
                try:
                    # Publish the terminal state only after the corresponding history entry is visible.
                    self.on_finished(spec, self._view(dict(job, **final)), began, data)
                except Exception:
                    # Optional desktop history cannot change the outcome of an analysis.
                    print("Could not record scan history.", file=sys.stderr)
            with self.lock:
                job.update(final)
                if "_publishing" in job:
                    job.pop("_publishing").set()

    def submit(self, spec, who="", force=False):
        """Queue a job for this result. Returns (job view, why): why is "" when queued, else "running" (one is
        already on it), "throttled" (this person forced it a moment ago) or "fresh" (nothing new to compute)."""
        key = self._key(spec)
        # A map can already be visible in Saved APIs while its completion hook is still
        # publishing history. A new edit must not be coalesced with that finished scan.
        if self.on_finished and spec["kind"] == "map":
            with self.lock:
                publishing = (self.by_key.get(key) or {}).get("_publishing")
            if publishing and not publishing.wait(timeout=10):
                raise ValueError("Still saving the previous map. Retry in a moment.")
        with self.lock:
            cur = self.by_key.get(key)
            if self._active(cur):
                return self._view(cur), "running"
            if force and time.time() - self.forced.get(self._forcer(spec, who, key), 0) < self._every(spec):
                return self._view(cur), "throttled"
        sha = None if spec["kind"] in ("sync", "dashboard") else self.resolver(self.ctx, spec)
        if sha and not force:
            rec = self.store.get(*target(spec))
            if rec and rec["sha"] == sha and not rec["data"].get("outdated"):
                # Switching modes must allow a full verification at the exact same revision,
                # even when a previous manual refresh was less than a minute ago.
                if "reuse" not in spec or spec["reuse"] == ("run" in rec["data"]):
                    return self._view(cur), "fresh"
        with self.lock:
            cur = self.by_key.get(key)
            if self._active(cur):
                return self._view(cur), "running"
            if force:
                self.forced[self._forcer(spec, who, key)] = time.time()
            return self._view(self._start(spec, key, who)), ""

    @staticmethod
    def _forcer(spec, who, key):
        return ("*" if spec["kind"] == "dashboard" else who, key)      # the Overview refresh is throttled for all

    @staticmethod
    def _every(spec):
        return DASHBOARD_EVERY if spec["kind"] == "dashboard" else FORCE_EVERY

    def current(self, spec):
        """The latest job on this result (running or finished), without starting one."""
        with self.lock:
            return self._view(self.by_key.get(self._key(spec)))

    def view(self, spec, who="", *, start=True):
        """What a page shows now: the saved result (maybe old) and the state of its refresh.

        A missing result starts its first job unless start=False. Old results wait for Refresh."""
        kind, repo, name = target(spec)
        sha = self.resolver(self.ctx, spec)             # may raise ValueError (unknown branch / ref)
        rec = self.store.get(kind, repo, name)
        key = self._key(spec)
        with self.lock:
            job = self.by_key.get(key)
        failed_lately = bool(job) and job["state"] == "failed" and time.time() - job["_at"] < RETRY_AFTER
        if start and rec is None and not self._active(job) and not failed_lately:
            job = self._start_locked(spec, key, who)
        fresh = bool(rec) and rec["sha"] == sha and not rec["data"].get("outdated")
        if self._active(job):
            state = "running"
        elif rec is None:
            state = "failed" if job and job["state"] == "failed" else "missing"
        else:
            state = "fresh" if fresh else "stale"
        return {"state": state, "data": rec["data"] if rec else None, "sha": rec["sha"] if rec else None,
                "history": rec.get("history") if rec else None,
                "latest_sha": sha, "computed_at": rec.get("computed_at") if rec else None,
                "took_s": rec.get("took_s") if rec else None, "job": self._view(job),
                "error": job["error"] if job and job["state"] == "failed" else None}

    def _start_locked(self, spec, key, who):
        with self.lock:
            cur = self.by_key.get(key)
            if self._active(cur):
                return cur
            return self._start(spec, key, who)


# ---- reading a request -----------------------------------------------------------------------------------

_REF = re.compile(r"^[\w][\w./+-]{0,199}$")
_RULE_ID = re.compile(r"^[a-z0-9-]+(:[^,\s]{1,180})?$")      # a rule id, as the settings' accepted entries write it
_JOURNEY = re.compile(r"^[\w.-]{1,120}\.(ya?ml|json)$")      # a file name in the repo's .lenscheck/journeys
MAX_TARGETS = 20


def _ref(value, what):
    if value in (None, ""):
        return None
    if not isinstance(value, str) or not _REF.match(value) or ".." in value:
        raise ValueError(f"invalid {what}")
    return value


def _items(value):
    if isinstance(value, str):
        value = value.split(",")
    return list(dict.fromkeys(v.strip() for v in (value or []) if isinstance(v, str) and v.strip()))


def job_specs(kind, params, slug_ok, canon=None):
    """The job specs a request asks for: one, or one per audit target. `params` are plain values (a query or a
    JSON body); `slug_ok(repo)` says whether this server may analyze that repo, and `canon(repo)` (local mode)
    gives its one id. A ValueError carries a reason fit to show the person."""
    if kind not in KINDS:
        raise ValueError(f"unknown kind {kind!r}")

    def repo_of(slug):
        if not isinstance(slug, str) or not slug_ok(slug):
            raise ValueError(f"repo {slug!r} is not available here")
        return canon(slug) if canon else slug

    def others_of(repo):        # the other repos a review or a trace reaches into, each at an optional branch
        out = []
        for item in _items(params.get("others")):
            slug, branch = _repo_branch(item)
            other = repo_of(slug)
            if other.lower() != repo.lower():
                out.append(f"{other}@{_ref(branch, 'branch')}" if branch else other)
        if len(out) > MAX_TARGETS:
            raise ValueError(f"at most {MAX_TARGETS} other repos")
        return sorted(out)

    if kind == "dashboard":
        return [{"kind": kind}]
    if kind == "invariants":
        return [{"kind": kind, "repo": repo_of(params.get("repo"))}]
    if kind == "blame":
        rule, route = params.get("id"), params.get("route") or None
        if not isinstance(rule, str) or not _RULE_ID.match(rule):
            raise ValueError("invalid rule id")
        if route is not None and (not isinstance(route, str) or len(route) > 300 or route.startswith("-")
                                  or any(ord(ch) < 32 for ch in route)):
            raise ValueError("invalid route")
        return [{"kind": kind, "repo": repo_of(params.get("repo")), "id": rule, "route": route}]
    if kind == "flow":
        q, journey, pick = params.get("q") or None, params.get("journey") or None, params.get("pick")
        if bool(q) == bool(journey):
            raise ValueError("give q (an entrypoint) or journey (a file name), not both")
        if q is not None and (not isinstance(q, str) or len(q) > 300 or q.startswith("-")
                              or any(ord(ch) < 32 for ch in q)):
            raise ValueError("invalid q")
        if journey is not None and (not isinstance(journey, str) or not _JOURNEY.match(journey)):
            raise ValueError("invalid journey: a file name in .lenscheck/journeys")
        if pick not in (None, ""):
            if not re.fullmatch(r"[1-9][0-9]?", str(pick)):
                raise ValueError("invalid pick")
            pick = int(pick)
        else:
            pick = None
        spec = {"kind": kind, "repo": repo_of(params.get("repo")), "branch": _ref(params.get("branch"), "branch"),
                "q": q, "journey": journey, "pick": pick}
        others = others_of(spec["repo"])
        if others:
            spec["others"] = others
        if params.get("explain") in ("1", 1, True):          # Claude explains it (a local server only, see run_job)
            spec["explain"] = True
            if params.get("refresh") in ("1", 1, True):      # ask again instead of reusing the cached explanation
                spec["refresh"] = True
        return [spec]

    if kind == "crossrepo":
        raw = params.get("repos")
        if isinstance(raw, str) and raw.startswith("["):
            raw = json.loads(raw)
        structured = isinstance(raw, list) and any(isinstance(v, dict) for v in raw)
        if structured and not all(isinstance(v, dict) for v in raw):
            raise ValueError("Invalid repository selection.")
        items = raw if structured else _items(raw)
        if len(items) < 2 or len(items) > MAX_TARGETS:
            raise ValueError(f"cross-repo needs 2 to {MAX_TARGETS} repos")
        out = []
        for item in items:
            slug, branch = _repo_branch(item)
            if structured:
                out.append({"repo": repo_of(slug), "branch": _ref(branch, "branch")})
            else:
                out.append(f"{repo_of(slug)}@{_ref(branch, 'branch')}" if branch else repo_of(slug))
        return [{"kind": kind, "repos": out, "writes_only": bool(params.get("writes_only"))}]
    if kind == "review":
        spec = {"kind": kind, "repo": repo_of(params.get("repo"))}
        for k in ("base", "head", "merge", "commit"):
            spec[k] = _ref(params.get(k), k)
        pr = params.get("pr")
        if pr not in (None, ""):
            if not re.fullmatch(r"[1-9][0-9]{0,8}", str(pr)):
                raise ValueError("invalid pr")
            spec["pr"] = int(pr)
        if params.get("worktree") in (True, "1", "true"):
            if spec.get("head") or spec.get("merge") or spec.get("commit") or spec.get("pr"):
                raise ValueError("A working-tree review compares one base with the files on disk.")
            spec["base"] = spec["base"] or "HEAD"
            spec["worktree"] = True
        if not (spec.get("pr") or spec["merge"] or spec["commit"] or (spec["base"] and spec["head"])
                or spec.get("worktree")):
            raise ValueError("review needs a PR number, base and head, a merge, or a commit")
        others = others_of(spec["repo"])
        if others:
            spec["others"] = others
        return [spec]
    if kind == "audit" and params.get("targets"):
        items = _items(params["targets"])
        if len(items) > MAX_TARGETS:
            raise ValueError(f"at most {MAX_TARGETS} targets")
        specs = []
        for item in items:
            slug, branch = _repo_branch(item)
            specs.append({"kind": kind, "repo": repo_of(slug), "branch": _ref(branch, "branch")})
        return specs
    return [{"kind": kind, "repo": repo_of(params.get("repo")), "branch": _ref(params.get("branch"), "branch")}]


def audit_targets(value, slug_ok, canon=None):
    """[(audit spec, base audit spec or None)] from `repo[@branch][:base]` items. The base is the branch the NEW
    badges compare with (git refs never contain ":"), itself just another saved audit."""
    items = _items(value)
    if len(items) > MAX_TARGETS:
        raise ValueError(f"at most {MAX_TARGETS} targets")
    out = []
    for item in items:
        main, sep, base = item.rpartition(":")
        if not sep or gitutil.is_url(item):
            main, base = item, ""
        spec = job_specs("audit", {"targets": main}, slug_ok, canon)[0]
        out.append((spec, {"kind": "audit", "repo": spec["repo"], "branch": _ref(base, "base")} if base else None))
    return out


def audit_rows(repo, branch, sha, data):
    """One saved audit as flat rows: every endpoint and team-rule break. A result saved before rows existed
    (a map of apps) still reads, as its critical and high endpoints."""
    data = data or {}
    if "rows" not in data:
        return flatten_audit(repo, branch, sha, data)
    return [dict(r, repo=repo, branch=branch, sha=sha) for r in data["rows"]]


def row_key(r):
    """What makes a finding the same one on two branches (for NEW): where, how bad, which rule."""
    return r["route"], r["sev"], r.get("rule") or ""


def recheck_verdict(item, rows):
    """Is a tracked finding still in a fresh audit's rows? {"verdict": "still" | "fixed" | "gone", "sev", "why"}.
    Fixed means below 🟠 (a tracked 🟡 needs 🟢): 🔴 → 🟠 is better but still 🟠, never hidden (D25). An endpoint is
    matched by route + handler, else by route alone; a rule break by rule + route. A missing break is fixed; a
    missing endpoint is "gone" (removed, or renamed: the page says to check)."""
    if item.get("kind") == "rule":
        hit = next((r for r in rows if r.get("kind") == "rule" and r.get("rule") == item.get("rule")
                    and r["route"] == item["route"]), None)
    else:
        eps = [r for r in rows if r.get("kind") == "endpoint" and r["route"] == item["route"]]
        hit = next((r for r in eps if r.get("handler") == item.get("handler")), eps[0] if eps else None)
    if hit is None:
        return {"verdict": "fixed" if item.get("kind") == "rule" else "gone", "sev": None, "why": None}
    bar = max(SEV_ORDER[item["sev"]], SEV_ORDER[HIGH])
    return {"verdict": "fixed" if SEV_ORDER[hit["sev"]] > bar else "still", "sev": hit["sev"], "why": hit.get("why")}


def mark_shared(rows, cross):
    """Mark each row whose endpoint writes a table another of these repos reads or writes (from a cross-repo
    result of the same repos). Repos are matched by name: the cross-repo graph names them by folder."""
    index = {}
    for t in (cross or {}).get("shared_tables") or []:
        for rn, a in t["by_repo"].items():
            others = [{"repo": o.split("@")[0], "how": "writes" if b.get("written_by") else "reads", "table": t["table"]}
                      for o, b in t["by_repo"].items() if o != rn]
            for e in a.get("written_by") or []:
                index.setdefault((rn.split("@")[0], e["route"]), []).extend(others)
    for r in rows:
        hit = index.get((r["repo"].split("/")[-1], r["route"]))
        if hit:
            r["shared_with"] = hit


def flatten_audit(repo, branch, sha, data):
    """The critical and high endpoints of one saved audit, one flat row each (the call graphs stay behind)."""
    rows = []
    for app in (data or {}).get("apps") or []:
        for r in app["endpoints"]:
            if r["sev"] in (CRIT, HIGH):
                rows.append({"kind": "endpoint", "repo": repo, "branch": branch, "sha": sha, "app": app["app"],
                             "route": r["route"],
                             "handler": r["handler"], "auth": r["auth"], "sev": r["sev"], "why": r["why"],
                             "loc": r["loc"], "entry": r["kind"], "methods": r["methods"], "tags": r["tags"]})
    return sorted(rows, key=lambda r: (SEV_ORDER[r["sev"]], r["repo"], r["route"]))
