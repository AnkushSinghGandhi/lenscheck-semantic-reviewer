"""Reviewing the working tree: staged, unstaged and untracked edits are compared with a base commit from a captured
copy of the checkout, and nothing in git is written: not the index, the refs, the stash or a worktree."""
import hashlib
import os
import subprocess
import time

import pytest

from lenscheck import gitutil
from lenscheck.review import diff
from lenscheck.review.diff import run_review

LABEL = "wt-test"
MODELS = ("from django.db import models\nclass Order(models.Model):\n    email = models.EmailField()\n"
          "class Refund(models.Model):\n    amount = models.IntegerField()\n")
HELPERS = "from .models import Order\ndef known(email):\n    return Order.objects.filter(email=email).exists()\n"
VIEWS = ("from .helpers import known\nfrom .models import Order\ndef create(request):\n    known(request.POST['email'])\n"
         "    Order.objects.create(email=request.POST['email'])\n")
STATUS = "from .helpers import known\ndef status(request):\n    return known(request.GET['email'])\n"
URLS = ("from django.urls import path\nfrom orders import views, status_views, legacy, ping\n"
        "urlpatterns = [path('orders/', views.create), path('orders/status/', status_views.status),\n"
        "               path('orders/legacy/', legacy.old), path('orders/ping/', ping.ping)]\n")


def _git(repo, *args):
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0")       # our own reads must not refresh the index either
    return subprocess.run(["git", "-C", repo, *args], check=True, capture_output=True, text=True, env=env).stdout


def _write(root, rel, src):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        f.write(src)


@pytest.fixture
def repo(tmp_path):
    d = str(tmp_path / "shop")
    os.makedirs(d)
    _git(d, "init", "-q", "-b", "main")
    _git(d, "config", "user.email", "t@t.t")
    _git(d, "config", "user.name", "t")
    _write(d, "settings.py", "INSTALLED_APPS = ['orders']\n")
    _write(d, ".gitignore", "orders/private.py\n")
    _write(d, "orders/__init__.py", "")
    _write(d, "orders/models.py", MODELS)
    _write(d, "orders/helpers.py", HELPERS)
    _write(d, "orders/views.py", VIEWS)
    _write(d, "orders/status_views.py", STATUS)
    _write(d, "orders/legacy.py", "from .models import Order\ndef old(request):\n    Order.objects.all().delete()\n")
    _write(d, "orders/ping.py", "def ping(request):\n    return None\n")
    _write(d, "urls.py", URLS)
    _git(d, "add", "-A")
    _git(d, "commit", "-qm", "init")
    subprocess.run(["git", "-C", d, "status"], check=True, capture_output=True)   # let git settle its own index
    return d


def _state(repo):
    """Everything a review of the working tree must leave exactly as it was."""
    files = {}
    for root, dirs, names in os.walk(repo):
        dirs[:] = [x for x in dirs if x != ".git"]
        for n in names:
            p = os.path.join(root, n)
            with open(p, "rb") as f:
                files[os.path.relpath(p, repo)] = hashlib.sha256(f.read()).hexdigest()
    with open(os.path.join(repo, ".git", "index"), "rb") as f:
        index = hashlib.sha256(f.read()).hexdigest()
    return (index, _git(repo, "rev-parse", "HEAD"), _git(repo, "show-ref"), _git(repo, "stash", "list"),
            _git(repo, "status", "--porcelain"), files, os.path.exists(os.path.join(repo, ".git", "worktrees")))


def _kinds(review):
    return {c["route"]: c["kind"] for c in review["changes"]}


def test_a_working_tree_review_sees_staged_unstaged_untracked_deleted_and_renamed_edits(repo):
    _write(repo, "orders/views.py", VIEWS.replace("from .models import Order", "from .models import Order, Refund")
           + "    Refund.objects.create(amount=1)\n")
    _git(repo, "add", "orders/views.py")                                            # staged
    _write(repo, "orders/status_views.py", STATUS.replace("    return", "    Order.objects.update(email='')\n    return")
           .replace("from .helpers import known", "from .helpers import known\nfrom .models import Order"))   # unstaged
    _write(repo, "orders/refunds.py", "from .models import Refund\ndef refund(request):\n"
           "    Refund.objects.create(amount=2)\n")                                    # untracked
    os.remove(os.path.join(repo, "orders/legacy.py"))                                 # deleted
    _git(repo, "mv", "orders/ping.py", "orders/health.py")                            # renamed, same view
    _write(repo, "urls.py", URLS.replace("legacy, ping", "refunds, health")
           .replace("path('orders/legacy/', legacy.old), path('orders/ping/', ping.ping)",
                    "path('orders/ping/', health.ping), path('orders/refund/', refunds.refund)"))
    subprocess.run(["git", "-C", repo, "status"], check=True, capture_output=True)
    before = _state(repo)
    review = run_review(repo, base="HEAD", worktree=LABEL)["review"]
    assert _state(repo) == before
    head = _git(repo, "rev-parse", "--short", "HEAD").strip()
    assert review["worktree"] is True and review["base"] == head and review["head"] == LABEL
    assert review["title"] == f"Working tree vs {head}"
    kinds = _kinds(review)
    assert kinds["orders/"] == "CHANGED"
    assert kinds["orders/status/"] == "CHANGED"
    assert kinds["orders/refund/"] == "NEW ENDPOINT"
    assert kinds["orders/legacy/"] == "REMOVED ENDPOINT"
    assert kinds.get("orders/ping/") in (None, "REFACTOR")   # a moved file is never a removed + new endpoint
    assert {"orders/views.py", "orders/refunds.py", "urls.py"} <= set(review["changed_lines"])
    raw = review["raw_diff"]
    assert "b/orders/refunds.py" in raw and "a/orders/legacy.py" in raw
    assert "diff --git a/orders/views.py b/orders/views.py" in raw and repo not in raw
    assert review["shortstat"] and review["skipped"] == []


def test_a_shared_helper_edit_shows_every_endpoint_that_calls_it(repo):
    _write(repo, "orders/helpers.py", HELPERS.replace("from .models import Order", "from .models import Order, Refund")
           .replace("    return", "    Refund.objects.create(amount=0)\n    return"))
    review = run_review(repo, base="HEAD", worktree=LABEL)["review"]
    changed = {c["route"]: c for c in review["changes"]}
    assert changed["orders/"]["kind"] == changed["orders/status/"]["kind"] == "CHANGED"
    for route in ("orders/", "orders/status/"):
        assert changed[route]["graph"]["nodes"], route


def test_untracked_files_it_cannot_read_are_listed_and_ignored_files_are_never_copied(repo, tmp_path):
    _write(repo, "notes.txt", "todo\n")
    _write(repo, "tests/test_orders.py", "def test_x():\n    pass\n")
    _write(repo, "orders/big.py", "# " + "x" * (1024 * 1024 + 10) + "\n")
    _write(repo, "orders/private.py", "SECRET = 1\n")                     # gitignored
    dest = str(tmp_path / "copy")
    os.makedirs(dest)
    untracked = gitutil.capture(repo, dest)
    assert sorted(untracked) == ["notes.txt", "orders/big.py", "tests/test_orders.py"]
    assert os.path.exists(os.path.join(dest, "orders/views.py")) and os.path.exists(os.path.join(dest, "notes.txt"))
    assert not os.path.exists(os.path.join(dest, "orders/private.py"))
    assert not os.path.exists(os.path.join(dest, "orders/big.py"))         # over 1 MB: not copied
    review = run_review(repo, base="HEAD", worktree=LABEL)["review"]
    assert review["skipped"] == ["notes.txt", "orders/big.py", "tests/test_orders.py"]
    assert "private.py" not in review["raw_diff"]


def test_a_clean_tree_is_an_empty_review_without_analysis(repo, monkeypatch):
    monkeypatch.setattr(diff, "analyze_repo", lambda *a, **k: pytest.fail("a clean tree needs no analysis"))
    started = time.monotonic()
    review = run_review(repo, base="HEAD", worktree=LABEL)["review"]
    assert review["changes"] == [] and review["raw_diff"] == "" and review["worktree"] is True
    assert time.monotonic() - started < 5


def test_a_working_tree_review_against_another_branch(repo):
    _git(repo, "checkout", "-q", "-b", "feature")
    _write(repo, "orders/ping.py", "from .models import Order\ndef ping(request):\n    Order.objects.all().delete()\n")
    _git(repo, "commit", "-qam", "ping deletes")
    _write(repo, "orders/views.py", VIEWS.replace("from .models import Order", "from .models import Order, Refund")
           + "    Refund.objects.create(amount=3)\n")                # a new write: the edit on top of the branch
    review = run_review(repo, base="main", worktree=LABEL)["review"]
    kinds = _kinds(review)
    assert kinds["orders/ping/"] == "CHANGED" and kinds["orders/"] == "CHANGED"   # the branch's commit and the edit
