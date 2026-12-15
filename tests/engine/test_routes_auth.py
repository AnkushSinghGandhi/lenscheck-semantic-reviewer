"""Found by the blind eval on public repos: routers that were never discovered, and auth claims that were wrong."""
import os

from lenscheck.engine import analyze_repo


def _repo(tmp_path, files):
    for rel, src in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(src)
    return {(e.route, e.handler): e for e in analyze_repo(str(tmp_path))}


MODELS = "from django.db import models\nclass Item(models.Model):\n    pass\n"


def test_a_drf_router_registers_collection_detail_and_action_routes(tmp_path):
    eps = _repo(tmp_path, {
        "app/models.py": MODELS,
        "app/views.py": (
            "from rest_framework import viewsets\nfrom rest_framework.decorators import action\n"
            "from .models import Item\n"
            "class ItemViewSet(viewsets.ViewSet):\n"
            "    def list(self, request):\n        return Item.objects.all()\n"
            "    def create(self, request):\n        Item.objects.create()\n"
            "    def destroy(self, request, pk=None):\n        Item.objects.filter(pk=pk).delete()\n"
            "    @action(detail=True, methods=['post'])\n"
            "    def archive(self, request, pk=None):\n        Item.objects.filter(pk=pk).update(a=1)\n"),
        "app/urls.py": ("from rest_framework.routers import DefaultRouter\nfrom .views import ItemViewSet\n"
                        "router = DefaultRouter()\nrouter.register(r'items', ItemViewSet)\n"
                        "urlpatterns = router.urls\n")})
    coll, det, act = eps[("items/", "ItemViewSet")], eps[("items/{pk}/", "ItemViewSet")], \
        eps[("items/{pk}/archive/", "ItemViewSet")]
    assert coll.methods == ["GET", "POST"] and det.methods == ["DELETE"] and act.methods == ["POST"]
    assert any(i.startswith("Item:read") for i in coll.e3_db_tables.items)
    assert any(i.startswith("Item:write") for i in coll.e3_db_tables.items)      # create() writes
    assert any(i.startswith("Item:write") for i in det.e3_db_tables.items)


def test_a_viewset_gets_its_actions_from_drfs_own_base_class(tmp_path):
    eps = _repo(tmp_path, {
        "app/models.py": MODELS,
        "app/views.py": "from rest_framework import viewsets\nclass RoViewSet(viewsets.ReadOnlyModelViewSet):\n    pass\n",
        "app/urls.py": ("from rest_framework import routers\nfrom .views import RoViewSet\n"
                        "r = routers.SimpleRouter()\nr.register('ro', RoViewSet)\n")})
    assert eps[("ro/", "RoViewSet")].methods == ["GET"] and eps[("ro/{pk}/", "RoViewSet")].methods == ["GET"]


def test_flask_restful_add_resource_makes_one_endpoint_per_url_with_login_from_decorators(tmp_path):
    eps = _repo(tmp_path, {
        "app/models.py": "class Query:\n    pass\n",
        "app/api.py": (
            "from flask_restful import Resource\nfrom flask_login import login_required\nfrom .models import Query\n"
            "class Base(Resource):\n    decorators = [login_required]\n"
            "class QueryResource(Base):\n    def get(self, id):\n        return Query.query.get(id)\n"
            "    def post(self):\n        pass\n"
            "class PingResource(Resource):\n    def get(self):\n        return 'ok'\n"
            "api.add_resource(QueryResource, '/api/queries', '/api/queries/<id>')\n"
            "api.add_resource(PingResource, '/ping')\n")})
    q = eps[("/api/queries", "QueryResource")]
    assert q.methods == ["GET", "POST"] and ("/api/queries/<id>", "QueryResource") in eps
    assert q.e2_auth.status == "✓" and "login_required" in q.e2_auth.items
    assert eps[("/ping", "PingResource")].e2_auth.status == "?"          # no decorator: not claimed protected


DRF_SETTINGS = "REST_FRAMEWORK = {'DEFAULT_PERMISSION_CLASSES': ['rest_framework.permissions.IsAuthenticated']}\n"


def test_the_drf_default_permission_does_not_cover_a_plain_django_view(tmp_path):
    eps = _repo(tmp_path, {
        "proj/settings.py": DRF_SETTINGS,
        "app/views.py": (
            "from django.views import View\nfrom rest_framework.views import APIView\n"
            "def plain_fn(request):\n    pass\n"
            "class PlainView(View):\n    def get(self, request):\n        pass\n"
            "class ApiView(APIView):\n    def get(self, request):\n        pass\n"),
        "app/urls.py": ("from django.urls import path\nfrom . import views\n"
                        "urlpatterns = [path('plain/', views.PlainView.as_view()), path('fn/', views.plain_fn),\n"
                        "               path('api/', views.ApiView.as_view())]\n")})
    assert eps[("api/", "ApiView")].e2_auth.status == "✓"                 # a DRF view really gets the default
    for key in (("plain/", "PlainView"), ("fn/", "plain_fn")):
        assert eps[key].e2_auth.status == "?", eps[key].e2_auth            # a plain view does not


FASTAPI = (
    "from typing import Annotated\nfrom fastapi import FastAPI, Depends, Security\n"
    "app = FastAPI()\n"
    "def get_db():\n    pass\n"
    "def get_current_user(token=Depends(get_db)):\n    pass\n"
    "def get_user_optional(required=True):\n    pass\n"
    "def get_article_loader(user=Depends(get_user_optional)):\n    pass\n"
    "CurrentUser = Annotated[str, Depends(get_current_user)]\n"
    "SessionDep = Annotated[str, Depends(get_db)]\n"
    "@app.get('/open')\ndef a(db=Depends(get_db), art=Depends(get_article_loader)):\n    pass\n"
    "@app.get('/named')\ndef b(user=Depends(get_current_user)):\n    pass\n"
    "@app.get('/alias')\ndef c(session: SessionDep, user: CurrentUser):\n    pass\n"
    "@app.get('/sec')\ndef d(x=Security(get_db)):\n    pass\n"
    "@app.get('/optional')\ndef e(user=Depends(get_current_user(required=False))):\n    pass\n"
    "def require_admin():\n    pass\n"
    "@app.get('/dep')\ndef f(dependencies=None):\n    pass\n"
    "@app.get('/deco', dependencies=[Depends(require_admin)])\ndef g():\n    pass\n")


def test_fastapi_only_an_auth_looking_dependency_counts_as_login(tmp_path):
    eps = _repo(tmp_path, {"main.py": FASTAPI})
    st = {h: e.e2_auth.status for (r, h), e in eps.items()}
    assert st["a"] == "?"                 # a DB session and a resource loader are not login
    assert st["b"] == st["c"] == st["d"] == st["g"] == "✓"       # name, Annotated alias, Security, dependencies=[]
    assert st["e"] == "?"                 # required=False: login is optional


def test_a_project_login_mixin_counts_as_login_on_a_plain_django_view(tmp_path):
    eps = _repo(tmp_path, {
        "proj/settings.py": DRF_SETTINGS,
        "app/views.py": (
            "from django.views import View\nfrom django.contrib.auth.mixins import LoginRequiredMixin\n"
            "class EventPermissionRequiredMixin(LoginRequiredMixin):\n    pass\n"
            "class GuardedView(EventPermissionRequiredMixin, View):\n    def get(self, request):\n        pass\n"
            "class OpenView(View):\n    def get(self, request):\n        pass\n"),
        "app/urls.py": ("from django.urls import path\nfrom . import views\n"
                        "urlpatterns = [path('g/', views.GuardedView.as_view()), path('o/', views.OpenView.as_view())]\n")})
    assert eps[("g/", "GuardedView")].e2_auth.status == "✓"
    assert any("PermissionRequiredMixin" in i for i in eps[("g/", "GuardedView")].e2_auth.items)
    assert eps[("o/", "OpenView")].e2_auth.status == "?"
