"""PR review starts at the merge-base, not the base tip, so a branch behind main doesn't
report main's newer endpoints as removed."""
import subprocess

import pytest

from lenscheck.review import diff
from lenscheck.review.diff import resolve_github_pr, run_review


def _git(repo, *args):
    return subprocess.run(["git", "-C", repo, *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def setup(tmp_path, monkeypatch):
    origin = tmp_path / "origin"
    origin.mkdir()
    d = str(origin)
    _git(d, "init", "-q")
    _git(d, "config", "user.email", "t@t.t")
    _git(d, "config", "user.name", "t")

    (origin / "settings.py").write_text("INSTALLED_APPS = ['app']\n")
    (origin / "app").mkdir()
    (origin / "app" / "__init__.py").write_text("")
    (origin / "app" / "models.py").write_text(
        "from django.db import models\n\n"
        "class Note(models.Model):\n"
        "    text = models.TextField()\n"
    )
    urls = "from django.urls import path\nfrom app import views\nurlpatterns = [path('a/', views.a)]\n"
    (origin / "urls.py").write_text(urls)
    (origin / "app" / "views.py").write_text("def a(request):\n    return None\n")
    _git(d, "add", "-A")
    _git(d, "commit", "-qm", "init")
    _git(d, "branch", "-M", "main")

    _git(d, "checkout", "-q", "-b", "pr")
    (origin / "app" / "notes.py").write_text(
        "from .models import Note\n\n"
        "def count():\n"
        "    return Note.objects.count()\n"
    )
    _git(d, "add", "-A")
    _git(d, "commit", "-qm", "add notes helper")

    _git(d, "checkout", "-q", "main")
    (origin / "urls.py").write_text(
        "from django.urls import path\nfrom app import views\n"
        "urlpatterns = [path('a/', views.a), path('b/', views.b)]\n"
    )
    (origin / "app" / "views.py").write_text(
        "from .models import Note\n\n"
        "def a(request):\n    return None\n\n"
        "def b(request):\n    Note.objects.create(text='x')\n"
    )
    _git(d, "add", "-A")
    _git(d, "commit", "-qm", "add b endpoint")

    _git(d, "update-ref", "refs/pull/1/head", "pr")
    _git(d, "config", "uploadpack.allowAnySHA1InWant", "true")

    clone = str(tmp_path / "clone")
    subprocess.run(["git", "clone", "-q", d, clone], check=True, capture_output=True, text=True)

    tip = _git(d, "rev-parse", "main")
    head = _git(d, "rev-parse", "pr")
    fork = _git(d, "merge-base", "main", "pr")
    return clone, tip, head, fork


def _patch_api(monkeypatch, tip, head, fork, compare_error=None):
    def fake(api):
        if api.endswith("/pulls/1"):
            return {"base": {"sha": tip, "ref": "main"}, "head": {"sha": head}, "title": "t", "body": ""}
        if "/compare/" in api:
            if compare_error:
                raise compare_error
            return {"merge_base_commit": {"sha": fork}}
        raise AssertionError(f"unexpected URL: {api}")

    monkeypatch.setattr(diff, "_github_json", fake)


def test_pr_review_starts_at_the_merge_base(setup, monkeypatch):
    clone, tip, head, fork = setup
    _patch_api(monkeypatch, tip, head, fork)
    assert resolve_github_pr("https://github.com/acme/shop", clone, 1)[0] == fork
    res = run_review(clone, base=fork, head=head, mode="balanced")
    changes = res["review"].get("changes") or []
    assert not [c for c in changes if c.get("kind") == "REMOVED ENDPOINT"]


def test_two_dot_from_the_tip_shows_the_phantom(setup):
    clone, tip, head, fork = setup
    res = run_review(clone, base=tip, head=head, mode="balanced")
    changes = res["review"].get("changes") or []
    assert [c for c in changes if c.get("kind") == "REMOVED ENDPOINT" and "b/" in c.get("route", "")]


def test_merge_base_lookup_failure_keeps_the_tip(setup, monkeypatch, capsys):
    clone, tip, head, fork = setup
    _patch_api(monkeypatch, tip, head, fork, compare_error=RuntimeError("rate limited"))
    assert resolve_github_pr("https://github.com/acme/shop", clone, 1)[0] == tip
    assert "could not read PR 1's merge-base" in capsys.readouterr().err
