"""Tiny git helpers shared by the differ and the invariant tools (avoids import cycles)."""
import hashlib
import os
import stat
from functools import lru_cache
from typing import NamedTuple
import subprocess
import tempfile

CACHE_ROOT = os.environ.get("LENSCHECK_CACHE", os.path.expanduser("~/.cache/lenscheck/repos"))
GIT_TIMEOUT = int(os.environ.get("LENSCHECK_GIT_TIMEOUT", "180"))

# Never let git block forever on a credential prompt (private repo w/o token) — fail fast.
os.environ.setdefault("GIT_TERMINAL_PROMPT", "0")


def sh(*args, check=False, timeout=GIT_TIMEOUT):
    try:
        r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", timeout=timeout)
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
        out = sh("git", "-C", path, "rev-parse", "--show-toplevel")
        # git prints C:/x on Windows; callers compare with os.path.realpath
        return os.path.normpath(out) if out else ""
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
                                repo, dest], capture_output=True, text=True, encoding="utf-8", timeout=GIT_TIMEOUT)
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


class Worktree(NamedTuple):
    sha: str
    head: str
    branch: str
    untracked: list
    skipped: list


def _file_hash(path, dest=None):
    digest = hashlib.sha256()
    with open(path, "rb") as src:
        if dest is None:
            for chunk in iter(lambda: src.read(128 * 1024), b""):
                digest.update(chunk)
        else:
            with open(dest, "wb") as dst:
                for chunk in iter(lambda: src.read(128 * 1024), b""):
                    digest.update(chunk)
                    dst.write(chunk)
    return digest.digest()


@lru_cache(maxsize=32768)
def _cached_hash(path, dev, inode, size, mtime, ctime):
    # Reuse unchanged content on workspace polls. Capture always hashes the actual bytes copied.
    return _file_hash(path)


def worktree_snapshot(repo, dest=None):
    """Identify exactly the Git-visible inputs. Optionally copy that same stream for analysis."""
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0")

    def paths(*flags):
        raw = subprocess.run(["git", "-C", repo, "ls-files", "-z", *flags], capture_output=True,
                             env=env, timeout=GIT_TIMEOUT, check=True).stdout
        return [os.fsdecode(p) for p in raw.split(b"\0") if p]

    head = sh("git", "-C", repo, "rev-parse", "--verify", "--quiet", "HEAD")
    branch = sh("git", "-C", repo, "symbolic-ref", "--short", "-q", "HEAD")
    digest = hashlib.sha256()
    digest.update(os.fsencode(head + "\0" + branch + "\0"))
    untracked = paths("--others", "--exclude-standard")
    cached = paths("--cached")
    from lenscheck.engine.analyzer import CONFIG_PATH      # lazy: the analyzer is heavy and only its path is needed
    config = CONFIG_PATH.replace(os.sep, "/")
    # the repo's Lenscheck config counts even when git ignores it (a work repo keeps it in .git/info/exclude),
    # or its ignore_paths would silently stop applying
    if config not in cached and config not in untracked and os.path.isfile(os.path.join(repo, config)):
        untracked.append(config)
    extra = set(untracked)
    skipped = []
    for rel in dict.fromkeys(cached + untracked):
        src = os.path.join(repo, rel)
        try:
            st = os.lstat(src)
        except FileNotFoundError:
            if rel in extra:
                raise ValueError("Working tree changed during capture. Scan again.") from None
            continue  # tracked deletion
        if not (stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode)):
            continue
        digest.update((b"u" if rel in extra else b"t") + os.fsencode(rel) + b"\0")
        if rel in extra and st.st_size > CAPTURE_MAX:
            digest.update(b"skipped\0")
            skipped.append(rel)
            continue
        dst = os.path.join(dest, rel) if dest else None
        if dst:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
        if stat.S_ISLNK(st.st_mode):
            link = os.readlink(src)
            digest.update(b"link\0" + os.fsencode(link) + b"\0")
            if dst:
                os.symlink(link, dst)
        else:
            # Windows' st_ctime is the creation time, so a rewrite that keeps size and mtime would look unchanged
            # shortcut: Windows hashes every file on each poll; read NTFS change time if polls get slow there
            content = _file_hash(src, dst) if dst or os.name == "nt" else _cached_hash(
                src, st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
            digest.update(b"file\0" + content)
    return Worktree("wt-" + digest.hexdigest()[:32], head, branch, untracked, skipped)


def capture(repo, dest):
    """Copy the working tree without modifying the checkout or index."""
    return worktree_snapshot(repo, dest).untracked
