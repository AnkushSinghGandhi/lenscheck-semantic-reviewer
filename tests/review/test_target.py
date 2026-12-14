"""Smart default target (#8): with no flags, `lenscheck review` auto-detects current branch vs. the
repo's default branch. Builds a throwaway git repo so the branch helpers exercise real git."""
import os
import subprocess
import pytest
from lenscheck.gitutil import current_branch, default_branch
from lenscheck.review.diff import run_review


def _git(repo, *args):
    subprocess.run(["git", "-C", repo, *args], check=True, capture_output=True, text=True)


@pytest.fixture
def repo(tmp_path):
    """A local repo with a `main` branch (one commit) and a `feature` branch checked out."""
    d = str(tmp_path)
    _git(d, "init", "-q")
    _git(d, "config", "user.email", "t@t.t")
    _git(d, "config", "user.name", "t")
    (tmp_path / "a.txt").write_text("hello\n")
    _git(d, "add", "-A")
    _git(d, "commit", "-qm", "init")
    _git(d, "branch", "-M", "main")             # deterministic default-branch name across git versions
    _git(d, "checkout", "-q", "-b", "feature")
    (tmp_path / "a.txt").write_text("hello there\n")
    _git(d, "commit", "-aqm", "work")
    return d


def test_current_branch_reads_checked_out_branch(repo):
    assert current_branch(repo) == "feature"


def test_default_branch_falls_back_to_local_main(repo):
    assert default_branch(repo) == "main"       # no origin remote → local main


def test_run_review_auto_detects_feature_vs_main(repo):
    res = run_review(repo)                       # no target flags
    assert res["auto_target"] == ("main", "feature")


def test_merge_review_diffs_the_merge_not_a_stale_branch_tip(tmp_path):
    """A branch forked before the base gained an endpoint must not report that endpoint as removed."""
    d = str(tmp_path)
    _git(d, "init", "-q")
    _git(d, "config", "user.email", "t@t.t")
    _git(d, "config", "user.name", "t")
    (tmp_path / "views.py").write_text("def a(request): pass\ndef b(request): pass\n")
    urls = "from django.urls import path\nimport views\nurlpatterns = [path('a/', views.a){}]\n"
    (tmp_path / "urls.py").write_text(urls.format(""))
    _git(d, "add", "-A")
    _git(d, "commit", "-qm", "init")
    _git(d, "branch", "-M", "main")
    _git(d, "checkout", "-q", "-b", "feature")                  # forks before main gains b/
    (tmp_path / "notes.txt").write_text("unrelated\n")
    _git(d, "add", "-A")
    _git(d, "commit", "-qm", "work")
    _git(d, "checkout", "-q", "main")
    (tmp_path / "urls.py").write_text(urls.format(", path('b/', views.b)"))
    _git(d, "commit", "-aqm", "add b")
    _git(d, "merge", "-q", "--no-ff", "feature", "-m", "Merge feature")

    res = run_review(d, merge="HEAD")
    head = subprocess.run(["git", "-C", d, "rev-parse", "--short", "HEAD"],
                          capture_output=True, text=True, check=True).stdout.strip()
    assert res["review"]["head"] == head
    assert not [c for c in res["changes"] if c["kind"] == "REMOVED ENDPOINT"]


def test_run_review_errors_on_default_branch(repo):
    _git(repo, "checkout", "-q", "main")
    with pytest.raises(RuntimeError, match="default branch"):
        run_review(repo)
