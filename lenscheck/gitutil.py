"""Tiny git helpers shared by the differ and the invariant tools (avoids import cycles)."""
import hashlib
import os
import shutil
import subprocess
import tempfile

CACHE_ROOT = os.environ.get("LENSCHECK_CACHE", os.path.expanduser("~/.cache/lenscheck/repos"))
GIT_TIMEOUT = int(os.environ.get("LENSCHECK_GIT_TIMEOUT", "180"))

# Never let git block forever on a credential prompt (private repo w/o token) — fail fast.
os.environ.setdefault("GIT_TERMINAL_PROMPT", "0")


def sh(*args, check=False, timeout=GIT_TIMEOUT):
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"git command timed out after {timeout}s: {' '.join(args)}")
    if check and r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or f"git command failed: {' '.join(args)}")
    return r.stdout.strip()


def is_url(s):
    return s.startswith(("http://", "https://", "git@", "ssh://")) or s.endswith(".git")


def git_toplevel(path="."):
    """Return the root of the git repo containing `path`, or '' if not inside a repo."""
    try:
        return sh("git", "-C", path, "rev-parse", "--show-toplevel")
    except Exception:
        return ""


def current_branch(repo="."):
    """Short name of the checked-out branch, or '' if detached HEAD / not a repo."""
    b = sh("git", "-C", repo, "rev-parse", "--abbrev-ref", "HEAD")
    return "" if b in ("", "HEAD") else b


def default_branch(repo="."):
    """Best guess at the repo's mainline branch, as a ref usable for a diff base: `origin/HEAD`
    if the remote advertises one, else a local/remote `main` or `master`. '' if none is found."""
    ref = sh("git", "-C", repo, "rev-parse", "--abbrev-ref", "origin/HEAD")   # e.g. "origin/main"
    if ref and ref != "origin/HEAD":
        return ref
    for name in ("main", "master"):
        for cand in (f"origin/{name}", name):
            if sh("git", "-C", repo, "rev-parse", "--verify", "--quiet", cand):
                return cand
    return ""


def _cache_roots():
    roots = [CACHE_ROOT]
    if "LENSCHECK_CACHE" not in os.environ:
        roots.append(os.path.join(tempfile.gettempdir(), "lenscheck-cache", "repos"))
    return roots


def cached_clone(repo):
    """Where `ensure_local` keeps the clone of git URL `repo`, if it has made one; None otherwise."""
    key = hashlib.sha1(repo.encode()).hexdigest()[:16]
    return next((os.path.join(r, key) for r in _cache_roots() if os.path.isdir(os.path.join(r, key, ".git"))), None)


def ensure_local(repo, update=True):
    """Accept a local path OR a git URL. URLs are cloned into a cache and reused; returns a
    local path either way — so every command that takes a `repo` also takes a GitHub link."""
    if not is_url(repo):
        return repo
    key = hashlib.sha1(repo.encode()).hexdigest()[:16]
    last_err = None
    for root in _cache_roots():
        dest = os.path.join(root, key)
        if os.path.isdir(os.path.join(dest, ".git")):
            if update:
                sh("git", "-C", dest, "fetch", "--quiet", "origin", check=True)
            return dest
        try:
            os.makedirs(root, exist_ok=True)
        except OSError as e:
            last_err = e
            continue
        try:
            # "--": a repo string like `--upload-pack=…x.git` passes is_url() — never let it parse as an option
            r = subprocess.run(["git", "clone", "--quiet", "--depth=1", "--",
                                repo, dest], capture_output=True, text=True, timeout=GIT_TIMEOUT)
        except subprocess.TimeoutExpired:
            last_err = RuntimeError(f"git clone timed out after {GIT_TIMEOUT}s for {repo}")
            continue
        if r.returncode == 0:
            return dest
        last_err = RuntimeError(f"git clone failed for {repo}: {r.stderr.strip()}")
    raise last_err or RuntimeError(f"git clone failed for {repo}")


def export(repo, ref, dest):
    """Extract a clean snapshot of `ref` into `dest` — working tree untouched."""
    if not ref:
        raise RuntimeError("cannot export an empty git ref")
    if ref.startswith("-"):              # `git archive --remote=<url>` / `--output=<file>`: never an option
        raise RuntimeError(f"refusing an option-like git ref: {ref!r}")
    p = subprocess.Popen(["git", "-C", repo, "archive", ref], stdout=subprocess.PIPE)
    try:
        subprocess.run(["tar", "-x", "-C", dest], stdin=p.stdout, check=True, timeout=GIT_TIMEOUT)
    except subprocess.TimeoutExpired:
        p.kill()
        raise RuntimeError(f"git archive timed out after {GIT_TIMEOUT}s for {ref}")
    finally:
        if p.stdout:
            p.stdout.close()
    if p.wait() != 0:
        raise RuntimeError(f"git archive failed for {ref}")


CAPTURE_MAX = 1024 * 1024          # an untracked file bigger than this is not copied (it is reported as skipped)


def capture(repo, dest):
    """Copy what `git status` would show of the working tree into `dest`: tracked files as they are on disk,
    plus untracked files that are not ignored. Reads only; returns the untracked paths (repo-relative)."""
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0")     # not even git's own index refresh may write
    def ls(*flags):
        r = subprocess.run(["git", "-C", repo, "ls-files", "-z", *flags], capture_output=True, env=env,
                           timeout=GIT_TIMEOUT, check=True)
        return [p for p in r.stdout.decode("utf-8", "surrogateescape").split("\0") if p]
    untracked = ls("--others", "--exclude-standard")
    untracked_set = set(untracked)
    for rel in ls("--cached") + untracked:
        src, dst = os.path.join(repo, rel), os.path.join(dest, rel)
        if os.path.islink(src):
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            os.symlink(os.readlink(src), dst)
        elif os.path.isfile(src) and not (rel in untracked_set and os.path.getsize(src) > CAPTURE_MAX):
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copyfile(src, dst)
    return untracked
