"""A file the running Python can't parse is never silently dropped: `type X = ...` aliases (PEP 695) are blanked so
the rest of a modern file still reads on an older Python, anything else unparseable is listed as skipped, and a review
says which changed files it could not read instead of calling them unchanged."""
import subprocess

from lenscheck.engine import analyze_repo
from lenscheck.engine.analyzer import RepoIndex


def _write(root, rel, src):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(src)


def _git(repo, *a):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *a],
                          check=True, capture_output=True, text=True).stdout.strip()


def _repo(r):
    _write(r, "app/models.py", "from django.db import models\nclass Order(models.Model): pass\n")
    _write(r, "app/views.py", "from .models import Order\ntype Key = tuple[str, int]\n"
           "class Cart:\n    type Line = list[Key]\n"
           "def orders(request):\n    return Order.objects.all()\n")
    _write(r, "app/urls.py", "from django.urls import path\nfrom . import views\nurlpatterns = [path('orders/', views.orders)]\n")


def test_type_aliases_still_read_and_a_broken_file_is_listed(tmp_path):
    r = tmp_path / "svc"
    _repo(r)
    _write(r, "app/broken.py", "def half(:\n    pass\n")
    eps = {e.route: e for e in analyze_repo(str(r))}
    assert any(x.startswith("Order:read") for x in eps["orders/"].e3_db_tables.items)
    assert RepoIndex(str(r)).skipped == ["app/broken.py"]


def test_a_review_names_the_changed_files_it_could_not_read(tmp_path):
    from lenscheck.review.diff import run_review
    r = tmp_path / "svc"
    _repo(r)
    _git(r, "init", "-q"); _git(r, "add", "-A"); _git(r, "commit", "-qm", "base")
    base = _git(r, "rev-parse", "HEAD")
    _write(r, "app/views.py", (r / "app/views.py").read_text() + "def refund(request:\n    Order.objects.all().delete()\n")
    _git(r, "add", "-A"); _git(r, "commit", "-qm", "refund, half written")
    res = run_review(str(r), base=base, head=_git(r, "rev-parse", "HEAD"))
    assert res["review"]["unread"] == ["app/views.py"]
    assert "**Not read:** 1 changed file" in res["comment"] and "`app/views.py`" in res["comment"]
    assert "Nothing new on" not in res["comment"]
