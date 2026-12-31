"""Repeat scans: an endpoint whose recorded files are unchanged is reused from the last scan, everything else is analyzed
again, and the map is exactly the full map. Any reused endpoint that differs from a fresh analysis could hide a finding."""
import json
import os

from conftest import BLOG
from lenscheck.engine import analyze_repo, incremental, to_dict
from lenscheck.engine import analyzer as A
from lenscheck.engine.analyzer import Endpoint, RepoIndex
from lenscheck.repo.map import build_map

FILES = {
    "settings.py": "INSTALLED_APPS = ['shop']\n",
    "shop/__init__.py": "",
    "shop/models.py": "from django.db import models\nclass Order(models.Model):\n    email = models.EmailField()\n"
                      "class Refund(models.Model):\n    amount = models.IntegerField()\n",
    "shop/helpers.py": "from .models import Order\ndef record(email):\n    Order.objects.create(email=email)\n",
    "shop/base.py": "from django.views import View\nfrom .models import Refund\nclass BaseRefund(View):\n"
                    "    def post(self, request):\n        Refund.objects.create(amount=1)\n",
    "shop/views.py": "from .helpers import record\nfrom .base import BaseRefund\ndef create(request):\n"
                     "    record(request.POST['email'])\ndef ping(request):\n    return None\ndef again(request):\n"
                     "    record('x')\nclass RefundView(BaseRefund):\n    pass\n",
    "shop/unrelated.py": "def nothing():\n    return 1\n",
    "urls.py": "from django.urls import path\nfrom shop import views\nurlpatterns = [path('create/', views.create), "
               "path('ping/', views.ping), path('again/', views.again), path('refund/', views.RefundView.as_view())]\n",
}


def _write(root, files):
    for rel, src in files.items():
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(src)


def _same(a, b):
    a, b = dict(a), dict(b)
    a.pop("run", None)
    b.pop("run", None)
    return json.dumps(a, sort_keys=True, default=str) == json.dumps(b, sort_keys=True, default=str)


def test_an_endpoint_rebuilds_from_its_dict():
    for ep in analyze_repo(BLOG):
        assert to_dict(Endpoint.from_dict(to_dict(ep))) == to_dict(ep)


def test_a_repeat_scan_reuses_what_did_not_change_and_equals_a_full_map(tmp_path):
    root = str(tmp_path / "shop")
    _write(root, FILES)
    first = build_map(root, reuse=True)
    assert first["run"]["type"] == "full" and first["run"]["why"] == "no snapshot"
    again = build_map(root, reuse=True)
    assert again["run"] == {"type": "incremental", "reused": again["total"], "total": again["total"], "why": ""}
    assert _same(again, build_map(root))
    _write(root, {"shop/helpers.py": FILES["shop/helpers.py"].replace("from .models import Order",
                                                                    "from .models import Order, Refund")
                  + "    Refund.objects.create(amount=2)\n"})
    edited = build_map(root, reuse=True)
    full = build_map(root)
    assert _same(edited, full)
    assert edited["run"]["type"] == "incremental"
    assert edited["run"]["reused"] == edited["run"]["total"] - 2          # create/ and again/ call the helper
    writes = {r["route"]: r for a in edited["apps"] for r in a["endpoints"]}
    assert "refunds" in json.dumps(writes["create/"]["graph"]) or "Refund" in json.dumps(writes["create/"]["graph"])


def test_repo_wide_changes_and_a_new_engine_mean_a_full_run(tmp_path, monkeypatch):
    root = str(tmp_path / "shop")
    _write(root, FILES)
    build_map(root, reuse=True)
    _write(root, {"shop/unrelated.py": FILES["shop/unrelated.py"] + "class Extra:\n    pass\n"})
    moved = build_map(root, reuse=True)
    assert moved["run"]["type"] == "full" and moved["run"]["why"].startswith("repo-wide facts changed")
    assert _same(moved, build_map(root))
    _write(root, {".lenscheck/config.json": json.dumps({"pii_fields": ["nickname"]})})
    assert build_map(root, reuse=True)["run"]["type"] == "full"
    assert build_map(root, reuse=True)["run"]["type"] == "incremental"
    monkeypatch.setattr(A, "_engine_sha1", lambda: "another engine")
    newer = build_map(root, reuse=True)
    assert newer["run"]["type"] == "full" and newer["run"]["why"] == "engine changed"


def test_an_entry_whose_file_is_gone_or_changed_is_not_reused(tmp_path):
    root = str(tmp_path / "shop")
    _write(root, FILES)
    build_map(root, reuse=True)
    index = RepoIndex(root, record=True)
    snap = incremental.load(index)
    entry = next(iter(index.reuse.values()))
    assert snap == "" and incremental.valid(index, entry)
    assert not incremental.valid(index, {**entry, "deps": {**entry["deps"], "shop/gone.py": "0" * 32}})
    first_dep = next(iter(entry["deps"]))
    assert not incremental.valid(index, {**entry, "deps": {**entry["deps"], first_dep: "0" * 32}})


def test_reuse_off_is_todays_map(tmp_path):
    root = str(tmp_path / "shop")
    _write(root, FILES)
    plain = build_map(root)
    assert "run" not in plain
    assert not os.path.exists(os.path.join(incremental.snapshot_dir(root), "reuse.json"))
    assert _same(plain, build_map(root, reuse=True))


def test_two_handlers_with_one_name_and_route_in_one_file_are_kept_apart(tmp_path):
    root = str(tmp_path / "api")
    _write(root, {"app.py": "from fastapi import APIRouter, Depends\nr = APIRouter()\ndef session():\n    return 1\n"
                            "@r.get('/authorize')\ndef _authorize(s=Depends(session)):\n    return s\n"
                            "@r.get('/authorize')\ndef _authorize():\n    return None\n"})
    full = build_map(root)
    build_map(root, reuse=True)
    again = build_map(root, reuse=True)
    assert again["run"]["type"] == "incremental" and _same(again, full)
