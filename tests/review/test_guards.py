"""Guard-weakened detection: classify a loosened condition around a sensitive op, and find it by
comparing a real endpoint's trace before vs after. Advisory — it flags, it never blocks."""
import os

import pytest

from lenscheck.review import guards
from lenscheck.engine import analyze_repo
from lenscheck.engine.analyzer import RepoIndex


def _write(root, rel, src):
    p = os.path.join(str(root), rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        f.write(src)


def _shop(root, guard):
    """A refund endpoint whose write to `orders` sits under `guard` (None = unconditional write)."""
    _write(root, "settings.py", "INSTALLED_APPS = ['orders']\n")
    _write(root, "orders/__init__.py", "")
    _write(root, "orders/models.py",
           "from django.db import models\nclass Order(models.Model):\n"
           "    status = models.CharField(max_length=20)\n    class Meta:\n        db_table = 'orders'\n")
    body = (f"    if {guard}:\n        order.status = 'refunded'\n        order.save()\n" if guard
            else "    order.status = 'refunded'\n    order.save()\n")
    _write(root, "orders/views.py",
           "from .models import Order\n\ndef refund(request, order_id):\n"
           "    order = Order.objects.get(id=order_id)\n" + body)
    _write(root, "urls.py",
           "from django.urls import path\nfrom orders import views\n"
           "urlpatterns = [path('orders/<int:order_id>/refund/', views.refund)]\n")


def _sig(root):
    eps = analyze_repo(str(root))
    ep = next(e for e in eps if "refund" in e.route)
    return guards.op_guards(ep, RepoIndex(str(root)))


# ---- classification (pure) ---------------------------------------------------------------

@pytest.mark.parametrize("before, after, want", [
    (["if order.status == 'paid'"], ["if order.status in ('paid', 'refunded')"], "widened"),   # the refund bug
    (["if order.status == 'paid'"], [], "removed"),
    (["if user.is_authenticated and user.is_staff"], ["if user.is_authenticated"], "widened"),  # conjunct dropped
    (["if amount > 0"], ["if amount >= 0"], "widened"),                                          # boundary loosened
    (["if order.status == 'paid'"], ["if order.status == 'paid'"], None),                        # unchanged
    (["if order.status == 'paid'"], ["if order.is_active"], "changed"),                          # swapped
    (["else (not: not serializer.is_valid())"], ["else (not: not serializer.is_valid())"], None),
    ([], ["if user.is_staff"], None),                                                            # tightened → not flagged
    (["atomic", "for each o in orders"], [], None),                                              # framing ignored
])
def test_delta_classifies_a_guard_change(before, after, want):
    d = guards.delta(before, after)
    assert (d[0]["kind"] if d else None) == want, d


# ---- tracing a real endpoint -------------------------------------------------------------

def test_op_guards_reads_the_condition_around_a_write(tmp_path):
    _shop(tmp_path, "order.status == 'paid'")
    sig = _sig(tmp_path)
    write = next((v for k, v in sig.items() if k[0] == "write"), None)
    assert write is not None and any("paid" in g for g in write["guards"]), sig
    assert write["loc"].startswith("orders/views.py:"), write


def test_a_weakened_refund_guard_is_flagged(tmp_path):
    base, head = tmp_path / "b", tmp_path / "h"
    _shop(base, "order.status == 'paid'")
    _shop(head, "order.status in ('paid', 'refunded')")
    bsig, hsig = _sig(base), _sig(head)
    key = next(k for k in hsig if k[0] == "write")
    found = guards.compare("orders/<int:order_id>/refund/", bsig, hsig)
    assert found and found[0]["kind"] == "widened" and found[0]["sev"] == guards.HIGH
    assert "allows more cases" in found[0]["text"] and "orders" in found[0]["op"]
    # same guard on both sides → nothing
    assert guards.compare("r", bsig, bsig) == []


def test_a_removed_guard_outranks_a_changed_one(tmp_path):
    base, head = tmp_path / "b2", tmp_path / "h2"
    _shop(base, "order.status == 'paid'")
    _shop(head, None)                                    # the write now runs unconditionally
    found = guards.compare("r", _sig(base), _sig(head))
    assert found and found[0]["kind"] == "removed" and found[0]["after"] is None

    # a check reduced to `if True` is the extreme widening, not a mere change
    hw = tmp_path / "hw"
    _shop(hw, "True")
    w = guards.compare("r", _sig(base), _sig(hw))
    assert w and w[0]["kind"] == "widened"


# ---- end to end: a real PR through run_review ---------------------------------------------

import json
import subprocess


def _git(repo, *a):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *a],
                          check=True, capture_output=True, text=True).stdout.strip()


def test_run_review_flags_a_weakened_guard_but_does_not_block(tmp_path):
    from lenscheck.review.diff import run_review, build_sarif
    r = tmp_path / "svc"
    _shop(r, "order.status == 'paid'")
    _git(r, "init", "-q"); _git(r, "add", "-A"); _git(r, "commit", "-qm", "base")
    base = _git(r, "rev-parse", "HEAD")
    _shop(r, "order.status in ('paid', 'refunded')")               # the PR loosens the refund guard
    _git(r, "add", "-A"); _git(r, "commit", "-qm", "loosen refund guard")

    res = run_review(str(r), base=base, head=_git(r, "rev-parse", "HEAD"))
    gf = res["review"]["guards"]
    assert gf and gf[0]["kind"] == "widened" and "orders" in gf[0]["op"]
    assert "Guard changes" in res["report"] and "allows more cases" in res["report"]   # in the comment
    assert res["review"]["guards"][0]["route"] == "orders/<int:order_id>/refund/"

    # advisory: it must NOT make `--fail-on violation` block (no invariant violation here)
    from lenscheck.review import diff as diff_pr
    assert diff_pr.gate_counts(res) == {"violations": 0, "crit_changes": 0}

    rids = {x["ruleId"] for x in build_sarif(res["review"])["runs"][0]["results"]}
    assert "lenscheck/guard-weakened" in rids


def test_a_pr_that_leaves_guards_alone_says_nothing(tmp_path):
    from lenscheck.review.diff import run_review
    r = tmp_path / "svc2"
    _shop(r, "order.status == 'paid'")
    _git(r, "init", "-q"); _git(r, "add", "-A"); _git(r, "commit", "-qm", "base")
    base = _git(r, "rev-parse", "HEAD")
    _write(r, "orders/models.py",                                   # unrelated change, same guard
           "from django.db import models\nclass Order(models.Model):\n"
           "    status = models.CharField(max_length=30)\n    class Meta:\n        db_table = 'orders'\n")
    _git(r, "add", "-A"); _git(r, "commit", "-qm", "widen status column")
    res = run_review(str(r), base=base, head=_git(r, "rev-parse", "HEAD"))
    assert res["review"]["guards"] == []



def _two_apps(root, extra_write):
    """Two apps under one package that both route `<int:pk>/publish/` and both save the `campaigns`
    table, each under its own guard. `extra_write` makes the second also save its own table via a helper."""
    pkg = "apps/shop"
    _write(root, "settings.py", "INSTALLED_APPS = ['apps.shop.campaigns', 'apps.shop.units']\n")
    _write(root, "urls.py", "from django.urls import path, include\nurlpatterns = ["
           "path('campaigns/', include('apps.shop.campaigns.urls')), path('units/', include('apps.shop.units.urls'))]\n")
    for d in ("apps", pkg):
        _write(root, f"{d}/__init__.py", "")
    for app, model in (("campaigns", "Campaign"), ("units", "Unit")):
        _write(root, f"{pkg}/{app}/__init__.py", "")
        _write(root, f"{pkg}/{app}/models.py",
               f"from django.db import models\nclass {model}(models.Model):\n    status = models.CharField(max_length=9)\n"
               f"    active = models.BooleanField()\n    class Meta:\n        db_table = '{app}'\n")
        _write(root, f"{pkg}/{app}/urls.py", f"from django.urls import path\nfrom . import views\n"
               f"urlpatterns = [path('<int:pk>/publish/', views.publish_{app})]\n")
    _write(root, f"{pkg}/campaigns/views.py", "from .models import Campaign\n\n"
           "def publish_campaigns(request, pk):\n    c = Campaign.objects.get(pk=pk)\n"
           "    if c.status == 'paused':\n        c.save()\n")
    touch, call = ("def touch(pk):\n    Unit.objects.filter(pk=pk).update(status='touched')\n\n",
                   "    touch(pk)\n") if extra_write else ("", "")
    _write(root, f"{pkg}/units/views.py", "from apps.shop.campaigns.models import Campaign\n"
           f"from .models import Unit\n\n{touch}def publish_units(request, pk):\n    c = Campaign.objects.get(pk=pk)\n"
           f"{call}    if c.active:\n        c.save()\n")


def test_a_shared_route_in_two_apps_is_not_compared_across_apps(tmp_path):
    from lenscheck.review.diff import run_review
    r = tmp_path / "two"
    _two_apps(r, extra_write=False)
    _git(r, "init", "-q"); _git(r, "add", "-A"); _git(r, "commit", "-qm", "base")
    base = _git(r, "rev-parse", "HEAD")
    _two_apps(r, extra_write=True)                    # the PR only adds touch(); no guard is touched
    _git(r, "add", "-A"); _git(r, "commit", "-qm", "touch on publish")
    res = run_review(str(r), base=base, head=_git(r, "rev-parse", "HEAD"))
    assert res["review"]["guards"] == [], res["review"]["guards"]
    # and the new write is reported on the endpoint that got it, not hidden behind the other app's route
    changed = [c for c in res["changes"] if c["kind"] == "CHANGED"]
    assert [c["ep"].file for c in changed] == ["apps/shop/units/views.py"], [(c["ep"].file, c["why"]) for c in changed]


def test_a_repeated_guard_is_reported_once():
    d = guards.delta(["if a.ok", "if a.ok", "if b.ok"], [])
    assert [x["before"] for x in d] == ["a.ok", "b.ok"]


def test_both_uis_render_guard_findings():
    import os
    here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    app = open(os.path.join(here, "lenscheck", "web", "app.html"), encoding="utf-8").read()
    assert "DATA.guards" in app and "guard change" in app
    dash = open(os.path.join(here, "lenscheck", "web", "dashboard.html"), encoding="utf-8").read()
    assert "p.review.guards" in dash and "Guard changes" in dash


def test_serve_viewer_has_search_for_prs_branches_commits():
    import os
    here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    app = open(os.path.join(here, "lenscheck", "web", "app.html"), encoding="utf-8").read()
    for s in ('id="prSearch"', 'id="branchSearch"', 'id="commitSearch"',
              "function renderPRs", "function renderBranches", "function renderCommits", "ALL_COMMITS"):
        assert s in app, s
