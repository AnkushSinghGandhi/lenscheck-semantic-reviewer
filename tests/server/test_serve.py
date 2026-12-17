"""source_snippet: a flow-graph node's source read at a commit (what the dashboard's /api/source answers). The
analysis endpoints themselves run as saved jobs: test_jobs, test_explore, test_local."""
import subprocess

import pytest

from lenscheck.server import serve
from conftest import BLOG


def _git(repo, *args):
    subprocess.run(["git", "-C", repo, *args], check=True, capture_output=True, text=True)


@pytest.fixture
def repo(tmp_path):
    """A one-commit git repo built from the blog fixture."""
    d = str(tmp_path / "r")
    subprocess.run(["cp", "-r", BLOG, d], check=True)
    _git(d, "init", "-q")
    _git(d, "config", "user.email", "t@t.t")
    _git(d, "config", "user.name", "t")
    _git(d, "add", "-A")
    _git(d, "commit", "-qm", "init")
    return d


def test_source_snippet_reads_committed_file(repo):
    # a flow-graph node's source: git show HEAD:views.py around a line, target line centered
    snip = serve.source_snippet(repo, "HEAD", "views.py", 3, ctx=2)
    assert snip["found"] and snip["line"] == 3 and snip["start"] >= 1
    assert 1 <= len(snip["lines"]) <= 5


def test_source_snippet_missing_path_is_not_found(repo):
    assert serve.source_snippet(repo, "HEAD", "does_not_exist.py", 1)["found"] is False
