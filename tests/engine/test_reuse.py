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


def test_a_relative_root_with_a_same_named_package_inside_still_sees_the_edit(tmp_path, monkeypatch):
    shop = {"app.py": "from fastapi import FastAPI\nfrom shop.helpers import record\napp = FastAPI()\n"
                      "@app.post('/orders')\ndef create(email: str):\n    return record(email)\n",
            "helpers.py": "def record(email):\n    return email\n", "__init__.py": ""}
    _write(str(tmp_path / "shop"), shop)
    _write(str(tmp_path / "shop" / "shop"), shop)          # a package with the checkout's own name, same files
    monkeypatch.chdir(tmp_path)
    build_map("shop", reuse=True)
    again = build_map("shop", reuse=True)
    assert again["run"]["type"] == "incremental" and again["run"]["reused"] == again["total"] > 0
    _write("shop", {"helpers.py": "import requests\ndef record(email):\n"
                                  "    requests.post('https://x.example/hook', json={'email': email})\n    return email\n"})
    edited = build_map("shop", reuse=True)
    assert _same(edited, build_map("shop"))
    assert edited["run"]["reused"] < edited["total"]


def test_a_damaged_snapshot_is_dropped_never_trusted(tmp_path):
    root = str(tmp_path / "shop")
    _write(root, FILES)
    full = build_map(root)
    path = os.path.join(incremental.snapshot_dir(root), "reuse.json")

    def damaged(change):
        build_map(root, reuse=True)
        with open(path) as f:
            snap = json.load(f)
        change(snap)
        with open(path, "w") as f:
            json.dump(snap, f)
        out = build_map(root, reuse=True)
        assert out["run"]["type"] == "full" and out["run"]["why"] == "snapshot unreadable", out["run"]
        assert _same(out, full)

    first = lambda s: next(iter(s["entries"].values()))      # noqa: E731
    damaged(lambda s: first(s).pop("deps"))
    damaged(lambda s: first(s).update(deps={}))
    damaged(lambda s: first(s).update(ep=[]))
    damaged(lambda s: first(s)["ep"].update(e3_db_tables="oops"))
    damaged(lambda s: s.update(entries=[]))


def test_a_reordered_shared_permission_list_is_not_reused(tmp_path):
    files = {
        "settings.py": "INSTALLED_APPS = ['shop']\n",
        "shop/__init__.py": "",
        "shop/perms.py": "from rest_framework.permissions import IsAuthenticated, IsAdminUser\n"
                         "ORDER_PERMS = [IsAuthenticated, IsAdminUser]\n",
        "shop/views.py": "from rest_framework.views import APIView\nfrom .perms import ORDER_PERMS\n"
                         "class Orders(APIView):\n    permission_classes = ORDER_PERMS\n"
                         "    def get(self, request):\n        return None\n",
        "urls.py": "from django.urls import path\nfrom shop import views\nurlpatterns = [path('orders/', views.Orders.as_view())]\n",
    }
    root = str(tmp_path / "shop")
    _write(root, files)
    build_map(root, reuse=True)
    _write(root, {"shop/perms.py": files["shop/perms.py"].replace("[IsAuthenticated, IsAdminUser]", "[IsAdminUser, IsAuthenticated]")})
    full = build_map(root)
    assert _same(build_map(root, reuse=True), full)


def test_incomplete_auth_or_write_evidence_rebuilds_the_map(tmp_path):
    root = str(tmp_path / "shop")
    _write(root, FILES)
    full = build_map(root)
    build_map(root, reuse=True)
    path = os.path.join(incremental.snapshot_dir(root), "reuse.json")
    for field in ("e2_auth", "e3_db_tables"):
        with open(path) as f:
            snap = json.load(f)
        next(iter(snap["entries"].values()))["ep"].pop(field)
        with open(path, "w") as f:
            json.dump(snap, f)
        repaired = build_map(root, reuse=True)
        assert repaired["run"]["why"] == "snapshot unreadable" and _same(repaired, full)


def test_external_view_does_not_disable_reuse_for_local_handlers(tmp_path):
    root = str(tmp_path)
    _write(root, {"urls.py": "from django.contrib.auth import views as auth\n"
                  "urlpatterns=[path('login/', auth.LoginView.as_view()), path('home/', home)]\n"
                  "def home(request):\n    return None\n"})
    build_map(root, reuse=True)
    again = build_map(root, reuse=True)
    assert again["run"]["reused"] == 1 and again["total"] == 2
    assert _same(again, build_map(root))
    _write(root, {"urls.py": (tmp_path / "urls.py").read_text() + "\n"})
    edited = build_map(root, reuse=True)
    assert edited["run"]["type"] == "full" and edited["run"]["reused"] == 0
