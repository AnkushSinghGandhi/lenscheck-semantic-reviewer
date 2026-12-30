"""The before/after graph: nodes/edges tagged added / removed / same."""
import copy

from conftest import BLOG, by_route
from lenscheck.engine import analyze_repo
from lenscheck.review.diff import build_diff_graph, build_review, diff


def test_same_endpoint_has_no_changes():
    ep = by_route(analyze_repo(BLOG), "api/orders")
    g = build_diff_graph(ep, ep)
    assert g["nodes"] and all(n["state"] == "same" for n in g["nodes"])
    assert all(e["state"] == "same" for e in g["edges"])


def test_added_fact_is_marked_added_others_same():
    head = by_route(analyze_repo(BLOG), "api/orders")
    base = copy.deepcopy(head)
    base.e5_async.items = []              # pretend the async dispatch didn't exist before
    g = build_diff_graph(base, head)
    async_nodes = [n for n in g["nodes"] if n["type"] == "async"]
    assert async_nodes and all(n["state"] == "added" for n in async_nodes)
    # a table that exists in both sides stays "same"
    assert any(n["state"] == "same" for n in g["nodes"] if n["type"] == "table")


def test_removed_fact_is_marked_removed():
    base = by_route(analyze_repo(BLOG), "api/orders")
    head = copy.deepcopy(base)
    head.e4_external.items = []           # external call removed in head
    g = build_diff_graph(base, head)
    assert any(n["type"] == "external" and n["state"] == "removed" for n in g["nodes"])


def test_new_endpoint_graph_is_all_added():
    head = analyze_repo(BLOG)
    base = [e for e in head if "checkout" not in e.route]      # checkout is introduced by the PR
    review = build_review(diff(base, head), [], {"title": "t", "base": "a", "head": "b", "shortstat": ""})
    ch = next(c for c in review["changes"] if "checkout" in c["route"])
    assert ch["kind"] == "NEW ENDPOINT"
    assert all(n["state"] == "added" for n in ch["graph"]["nodes"])


def test_the_graph_is_the_same_in_every_process(tmp_path):
    """Python salts string hashes per process: an endpoint's graph must not depend on it, or a saved API would
    record a new version for unchanged code after every restart."""
    import json
    import os
    import subprocess
    import sys
    names = ["Order", "Refund", "Invoice", "Payment", "Coupon", "Ticket"]
    (tmp_path / "settings.py").write_text("INSTALLED_APPS = ['shop']\n")
    (tmp_path / "shop").mkdir()
    (tmp_path / "shop" / "__init__.py").write_text("")
    (tmp_path / "shop" / "models.py").write_text("from django.db import models\n" + "".join(
        f"class {n}(models.Model):\n    class Meta:\n        db_table = '{n.lower()}s'\n" for n in names))
    (tmp_path / "shop" / "views.py").write_text("from .models import " + ", ".join(names) + "\n"
                                                "def report(request):\n" + "".join(
                                                    f"    {n}.objects.count()\n" for n in names))
    (tmp_path / "urls.py").write_text("from django.urls import path\nfrom shop import views\n"
                                      "urlpatterns = [path('report/', views.report)]\n")
    code = ("import json, sys\nfrom lenscheck.engine import analyze_repo\nfrom lenscheck.review.diff import build_graph\n"
            "print(json.dumps([build_graph(e) for e in analyze_repo(sys.argv[1])]))")
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    graphs = {subprocess.run([sys.executable, "-c", code, str(tmp_path)], capture_output=True, text=True, check=True,
                             cwd=root, env=dict(os.environ, PYTHONHASHSEED=str(seed), PYTHONPATH=root)).stdout
              for seed in range(5)}
    assert len(graphs) == 1
    assert sum(n["type"] == "dbtable" for n in json.loads(graphs.pop())[0]["nodes"]) == len(names)
