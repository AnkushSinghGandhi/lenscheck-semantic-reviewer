"""One analysis run parses each file once: every pass (Django urls, DRF routers, Flask/FastAPI routes) shares it."""
import ast

from lenscheck.engine import analyze_repo
from lenscheck.engine import frameworks


def _write(root, rel, src):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(src)


def test_each_file_is_parsed_once_per_run(tmp_path, monkeypatch):
    _write(tmp_path, "settings.py", "INSTALLED_APPS = ['shop']\n")
    _write(tmp_path, "shop/__init__.py", "")
    _write(tmp_path, "shop/models.py", "from django.db import models\nclass Order(models.Model):\n    pass\n")
    _write(tmp_path, "shop/views.py", "from .models import Order\ndef create(request):\n    Order.objects.create()\n")
    _write(tmp_path, "shop/api.py", "from rest_framework import viewsets, routers\nfrom .models import Order\n"
           "class OrderViewSet(viewsets.ModelViewSet):\n    queryset = Order.objects.all()\n"
           "router = routers.DefaultRouter()\nrouter.register('orders', OrderViewSet)\n")
    _write(tmp_path, "urls.py", "from django.urls import path\nfrom shop import views\n"
           "urlpatterns = [path('create/', views.create)]\n")
    _write(tmp_path, "web/flask_app.py", "from flask import Blueprint\nbp = Blueprint('b', __name__, url_prefix='/b')\n"
           "@bp.route('/ping')\ndef ping():\n    return 'ok'\n")
    _write(tmp_path, "web/fast.py", "from fastapi import APIRouter, FastAPI, Depends\nfrom typing import Annotated\n"
           "app = FastAPI()\nr = APIRouter(prefix='/v1')\ndef user():\n    return 1\nUser = Annotated[int, Depends(user)]\n"
           "@r.get('/me')\ndef me(u: User):\n    return u\napp.include_router(r, prefix='/api')\n")
    parsed = []
    real = ast.parse

    def counting(source, *a, **k):
        if k.get("mode", a[1] if len(a) > 1 else "exec") == "exec":
            parsed.append(source)
        return real(source, *a, **k)

    monkeypatch.setattr(ast, "parse", counting)
    eps = analyze_repo(str(tmp_path))
    py_files = 8
    assert len(parsed) == py_files, f"{len(parsed)} module parses for {py_files} files"
    routes = {e.route for e in eps}
    assert {"/b/ping", "/api/v1/me"} <= routes and any("create" in r for r in routes), routes
    assert any("orders" in r for r in routes), routes


def test_prefix_map_needs_a_prefix_keyword_in_the_source():
    src = "r = APIRouter(prefix='/v1')\napp.include_router(r, prefix='/api')\n"
    assert frameworks._prefix_map(ast.parse(src), src) == {"r": "/api/v1"}
    plain = "r = APIRouter()\napp.include_router(r)\n"
    assert frameworks._prefix_map(ast.parse(plain), plain) == {}
