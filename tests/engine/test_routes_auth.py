"""Found by the blind eval on public repos: routers that were never discovered, and auth claims that were wrong."""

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


def test_an_annotated_dependency_alias_is_not_a_model_name(tmp_path):
    # `session: SessionDep` was reported as a `SessionDep` table; `user: CurrentUser` means the User model
    eps = _repo(tmp_path, {"main.py": (
        "from typing import Annotated\nfrom fastapi import FastAPI, Depends\nfrom sqlmodel import Session, SQLModel\n"
        "app = FastAPI()\n"
        "class User(SQLModel, table=True):\n    pass\n"
        "def get_db():\n    pass\n"
        "def get_current_user():\n    pass\n"
        "SessionDep = Annotated[Session, Depends(get_db)]\n"
        "CurrentUser = Annotated[User, Depends(get_current_user)]\n"
        "@app.delete('/me')\ndef delete_me(session: SessionDep, current_user: CurrentUser):\n"
        "    session.delete(current_user)\n    session.commit()\n")})
    items = [i.split(" @ ")[0] for i in eps[("/me", "delete_me")].e3_db_tables.items]
    assert not any(i.startswith(("SessionDep", "CurrentUser", "Session:")) for i in items), items
    assert "User:write" in items, items


def test_a_router_mounted_behind_an_auth_dependency_protects_its_routes(tmp_path):
    # dispatch: views define `router`; api.py mounts it on a router that is included with Depends(get_current_user)
    eps = _repo(tmp_path, {
        "app/__init__.py": "", "app/docs/__init__.py": "", "app/public/__init__.py": "",
        "app/auth.py": "def get_current_user():\n    pass\n",
        "app/docs/views.py": ("from fastapi import APIRouter\nrouter = APIRouter()\n"
                              "@router.get('/{id}')\ndef get_doc(id: int):\n    pass\n"),
        "app/public/views.py": ("from fastapi import APIRouter\nrouter = APIRouter()\n"
                                "@router.get('/health')\ndef health():\n    pass\n"),
        "app/api.py": ("from fastapi import APIRouter, Depends\nfrom app.auth import get_current_user\n"
                       "from app.docs.views import router as docs_router\n"
                       "from app.public.views import router as public_router\n"
                       "api_router = APIRouter()\nauthed = APIRouter()\n"
                       "authed.include_router(docs_router, prefix='/docs')\n"
                       "api_router.include_router(authed, dependencies=[Depends(get_current_user)])\n"
                       "api_router.include_router(public_router)\n")})
    assert eps[("/{id}", "get_doc")].e2_auth.status == "✓"
    assert eps[("/health", "health")].e2_auth.status == "?"


def test_a_custom_decorator_that_wraps_djangos_user_passes_test_is_login(tmp_path):
    eps = _repo(tmp_path, {
        "app/decorators.py": ("from django.contrib.auth.decorators import user_passes_test\n"
                              "def is_staff(u):\n    return u.is_staff\n"
                              "def staff_required(view):\n    return user_passes_test(is_staff)(view)\n"),
        "app/views.py": ("from django.views import View\nfrom django.contrib.auth.mixins import UserPassesTestMixin\n"
                         "from .decorators import staff_required\n"
                         "class MustBeStaffMixin(UserPassesTestMixin):\n    def test_func(self):\n        return True\n"
                         "@staff_required\ndef tickets(request):\n    pass\n"
                         "class Settings(MustBeStaffMixin, View):\n    def get(self, request):\n        pass\n"),
        "app/urls.py": ("from django.urls import path\nfrom . import views\n"
                        "urlpatterns = [path('t/', views.tickets), path('s/', views.Settings.as_view())]\n")})
    assert eps[("t/", "tickets")].e2_auth.status == "✓"
    assert eps[("s/", "Settings")].e2_auth.status == "✓"


def _facts(ep):
    return {i.split(" @ ")[0].replace(" (via call)", "") for i in ep.e3_db_tables.items}


def test_framework_provided_actions_read_and_write_the_views_model(tmp_path):
    eps = _repo(tmp_path, {
        "app/models.py": MODELS + "class Other(models.Model):\n    pass\n",
        "app/serializers.py": ("from rest_framework import serializers\nfrom .models import Item\n"
                               "class ItemSerializer(serializers.ModelSerializer):\n"
                               "    class Meta:\n        model = Item\n"),
        "app/views.py": (
            "from rest_framework import viewsets, generics\nfrom django.views.generic import UpdateView, ListView\n"
            "from .models import Item, Other\nfrom .serializers import ItemSerializer\n"
            "class ItemViewSet(viewsets.ModelViewSet):\n    queryset = Item.objects.filter(active=True)\n"
            "class ItemList(generics.ListCreateAPIView):\n    serializer_class = ItemSerializer\n"
            "class ItemEdit(UpdateView):\n    model = Item\n"
            "class OtherList(ListView):\n    model = Other\n    def get(self, request):\n        return 1\n"),
        "app/urls.py": ("from django.urls import path\nfrom rest_framework.routers import DefaultRouter\nfrom . import views\n"
                        "router = DefaultRouter()\nrouter.register('items', views.ItemViewSet)\n"
                        "urlpatterns = [path('list/', views.ItemList.as_view()), path('edit/', views.ItemEdit.as_view()),\n"
                        "               path('other/', views.OtherList.as_view())]\n")})
    coll, det = eps[("items/", "ItemViewSet")], eps[("items/{pk}/", "ItemViewSet")]
    assert {"Item:read", "Item:write"} <= _facts(coll) and {"Item:read", "Item:write"} <= _facts(det)
    lst = eps[("list/", "ItemList")]
    assert lst.methods == ["GET", "POST"] and {"Item:read", "Item:write"} <= _facts(lst)       # model via serializer Meta
    edit = eps[("edit/", "ItemEdit")]
    assert edit.methods == ["GET", "POST"] and {"Item:read", "Item:write"} <= _facts(edit)
    assert "Other:read" not in _facts(eps[("other/", "OtherList")])     # the repo's own get() replaces the framework one


def test_dotted_model_refs_and_a_generic_viewset_base_are_understood(tmp_path):
    eps = _repo(tmp_path, {
        "app/__init__.py": "",
        "app/models.py": MODELS + "class Note(models.Model):\n    pass\n",
        "app/serializers.py": ("from rest_framework import serializers\nfrom . import models\n"
                               "class NoteSerializer(serializers.ModelSerializer):\n"
                               "    class Meta:\n        model = models.Note\n"),
        "app/views.py": (
            "from rest_framework.viewsets import ModelViewSet\nfrom rest_framework import generics\n"
            "from . import models, serializers\n"
            "class ItemViewSet(ModelViewSet[models.Item]):\n    queryset = models.Item.objects.all()\n"
            "class NoteList(generics.ListAPIView):\n    serializer_class = serializers.NoteSerializer\n"),
        "app/urls.py": ("from django.urls import path\nfrom rest_framework.routers import DefaultRouter\nfrom . import views\n"
                        "router = DefaultRouter()\nrouter.register('items', views.ItemViewSet)\n"
                        "urlpatterns = [path('notes/', views.NoteList.as_view())]\n")})
    det = eps[("items/{pk}/", "ItemViewSet")]
    assert det.methods == ["DELETE", "GET", "PATCH", "PUT"] and {"Item:read", "Item:write"} <= _facts(det)
    assert "Note:read" in _facts(eps[("notes/", "NoteList")])


def test_a_projects_own_route_helper_makes_endpoints(tmp_path):
    eps = _repo(tmp_path, {
        "app/models.py": MODELS,
        "app/rest.py": ("from django.urls import path\n"
                        "def dispatch(request, handlers):\n    pass\n"
                        "def rest_path(route, **handlers):\n    return path(route, dispatch, handlers)\n"),
        "app/views.py": ("from .models import Item\n"
                         "def list_items(request):\n    return Item.objects.all()\n"
                         "def add_item(request):\n    Item.objects.create()\n"),
        "app/urls.py": ("from django.urls import path\nfrom .rest import rest_path\nfrom . import views\n"
                        "urlpatterns = [rest_path('items', GET=views.list_items, POST=(views.add_item, {'x'}))]\n")})
    assert "Item:read" in _facts(eps[("items", "list_items")]) and "Item:write" in _facts(eps[("items", "add_item")])


def test_a_fact_from_a_viewset_mixin_in_another_file_is_located_in_that_file(tmp_path):
    eps = _repo(tmp_path, {
        "app/models.py": MODELS,
        "app/mixins.py": ("from .models import Item\n"
                          "class ExportMixin:\n    def list(self, request):\n        Item.objects.create()\n"),
        "app/views.py": ("from rest_framework import viewsets\nfrom .mixins import ExportMixin\n"
                         "class ItemViewSet(ExportMixin, viewsets.ViewSet):\n    pass\n"),
        "app/urls.py": ("from rest_framework.routers import DefaultRouter\nfrom .views import ItemViewSet\n"
                        "router = DefaultRouter()\nrouter.register('items', ItemViewSet)\n")})
    write = [i for i in eps[("items/", "ItemViewSet")].e3_db_tables.items if i.startswith("Item:write")]
    assert write and all("app/mixins.py:4" in i for i in write), write


def test_django_and_allauth_models_without_a_repo_class_are_still_models(tmp_path):
    eps = _repo(tmp_path, {
        "app/views.py": (
            "from allauth.socialaccount.models import SocialApp\nfrom django.contrib.auth.models import User\n"
            "from rest_framework import viewsets\nfrom sqlalchemy.orm import Session\n"
            "class AppViewSet(viewsets.ModelViewSet):\n    queryset = SocialApp.objects.all()\n"
            "def ban(user: User, db: Session):\n    user.save()\n    db.commit()\n"),
        "app/urls.py": ("from django.urls import path\nfrom rest_framework.routers import DefaultRouter\nfrom . import views\n"
                        "router = DefaultRouter()\nrouter.register('apps', views.AppViewSet)\n"
                        "urlpatterns = [path('ban/', views.ban)]\n")})
    assert {"SocialApp:read", "SocialApp:write"} <= _facts(eps[("apps/{pk}/", "AppViewSet")])
    assert eps[("apps/{pk}/", "AppViewSet")].tables["SocialApp"]["table"] == "socialaccount_socialapp"
    ban = _facts(eps[("ban/", "ban")])
    assert "User:write" in ban and not any(f.startswith("Session") for f in ban), ban


def test_a_repo_class_named_like_a_django_model_wins(tmp_path):
    eps = _repo(tmp_path, {
        "app/models.py": "from django.db import models\nclass Group(models.Model):\n    class Meta:\n        db_table = 'my_groups'\n",
        "app/views.py": ("from rest_framework import viewsets\nfrom .models import Group\n"
                         "class GroupViewSet(viewsets.ModelViewSet):\n    queryset = Group.objects.all()\n"),
        "app/urls.py": ("from rest_framework.routers import DefaultRouter\nfrom .views import GroupViewSet\n"
                        "r = DefaultRouter()\nr.register('g', GroupViewSet)\n")})
    assert eps[("g/", "GroupViewSet")].tables["Group"]["table"] == "my_groups"


def test_an_annotated_session_alias_never_becomes_the_django_session_model(tmp_path):
    # SessionDep = Annotated[Session, Depends(get_db)] is a DB session, even though Django also has a `Session` model
    eps = _repo(tmp_path, {"main.py": (
        "from typing import Annotated\nfrom fastapi import FastAPI, Depends\nfrom sqlmodel import Session\n"
        "app = FastAPI()\ndef get_db():\n    pass\n"
        "SessionDep = Annotated[Session, Depends(get_db)]\n"
        "@app.delete('/x')\ndef x(session: SessionDep):\n    session.commit()\n")})
    assert not any(i.startswith("Session") for i in _facts(eps[("/x", "x")]))


def test_outside_calls_through_a_client_variable_and_mail_helpers_are_found(tmp_path):
    eps = _repo(tmp_path, {
        "app/views.py": (
            "import boto3\nimport requests\nimport smtplib\nfrom django.core.mail import send_mail, EmailMessage\n"
            "from urllib.request import urlopen\n"
            "def s3(request):\n    c = boto3.client('s3')\n    c.put_object(Bucket='b', Key='k')\n"
            "def http(request):\n    with requests.Session() as s:\n        s.post('https://api.example.com/x')\n"
            "def smtp(request):\n    server = smtplib.SMTP('mail.example.com')\n    server.sendmail('a', 'b', 'c')\n"
            "def mail(request):\n    send_mail('s', 'm', 'a@x.com', ['b@x.com'])\n"
            "    EmailMessage('s', 'm', 'a@x.com', ['b@x.com']).send()\n    m = EmailMessage('s')\n    m.attach('f', 'x')\n"
            "    m.send()\n"
            "def fetch(request):\n    return urlopen('https://api.example.com/y')\n"
            "def quiet(request):\n    m = EmailMessage('s')\n    m.attach('f', 'x')\n"),
        "app/urls.py": ("from django.urls import path\nfrom . import views\n"
                        "urlpatterns = [path('s3/', views.s3), path('http/', views.http), path('smtp/', views.smtp),\n"
                        "               path('mail/', views.mail), path('fetch/', views.fetch), path('quiet/', views.quiet)]\n")})

    def ext(route, handler):
        return " ".join(eps[(route, handler)].e4_external.items)
    assert "boto3.put_object" in ext("s3/", "s3") and "requests.post" in ext("http/", "http")
    assert "smtplib.sendmail" in ext("smtp/", "smtp") and "mail.send_mail" in ext("mail/", "mail")
    assert "mail.send" in ext("mail/", "mail") and "urllib.urlopen" in ext("fetch/", "fetch")
    assert not eps[("quiet/", "quiet")].e4_external.items           # building a message without sending is no egress


def test_a_repos_own_send_mail_is_followed_not_counted_as_django_mail(tmp_path):
    eps = _repo(tmp_path, {
        "app/mailer.py": "def send_mail(to):\n    return to\n",
        "app/views.py": "from .mailer import send_mail\ndef go(request):\n    send_mail('a')\n",
        "app/urls.py": "from django.urls import path\nfrom . import views\nurlpatterns = [path('go/', views.go)]\n"})
    assert not eps[("go/", "go")].e4_external.items


def test_a_response_object_is_not_an_outside_client(tmp_path):
    eps = _repo(tmp_path, {
        "app/views.py": ("import requests\ndef go(request):\n    r = requests.post('https://api.example.com/x')\n"
                         "    r.raise_for_status()\n    return r.json()\n"),
        "app/urls.py": "from django.urls import path\nfrom . import views\nurlpatterns = [path('go/', views.go)]\n"})
    assert [i.split(" @ ")[0] for i in eps[("go/", "go")].e4_external.items] == ["requests.post -> https://api.example.com/x"]


def test_configuring_or_closing_a_client_is_not_egress(tmp_path):
    eps = _repo(tmp_path, {
        "app/views.py": ("import requests\ndef go(request):\n    s = requests.Session()\n"
                         "    s.mount('http://', object())\n    s.close()\n"),
        "app/urls.py": "from django.urls import path\nfrom . import views\nurlpatterns = [path('go/', views.go)]\n"})
    labels = {i.split(" @ ")[0].split(" -> ")[0] for i in eps[("go/", "go")].e4_external.items}
    assert labels <= {"requests.Session"}, labels          # building the session was already reported; mount/close add nothing


def test_authentication_classes_alone_do_not_make_a_view_login_only(tmp_path):
    eps = _repo(tmp_path, {
        "app/base.py": ("from rest_framework.views import APIView\nfrom rest_framework.permissions import IsAuthenticated\n"
                        "class GuardedBase(APIView):\n    permission_classes = [IsAuthenticated]\n"),
        "app/views.py": (
            "from rest_framework.views import APIView\nfrom rest_framework.authentication import SessionAuthentication\n"
            "from .base import GuardedBase\n"
            "class WhoAmI(APIView):\n    authentication_classes = (SessionAuthentication,)\n    def get(self, r):\n        pass\n"
            "class Child(GuardedBase):\n    authentication_classes = (SessionAuthentication,)\n    def get(self, r):\n        pass\n"),
        "app/urls.py": ("from django.urls import path\nfrom . import views\n"
                        "urlpatterns = [path('me/', views.WhoAmI.as_view()), path('c/', views.Child.as_view())]\n")})
    assert eps[("me/", "WhoAmI")].e2_auth.status == "?" or any("AllowAny" in i for i in eps[("me/", "WhoAmI")].e2_auth.items)
    assert eps[("c/", "Child")].e2_auth.status == "✓" and any("IsAuthenticated" in i for i in eps[("c/", "Child")].e2_auth.items)


def test_an_authenticator_that_refuses_anonymous_callers_is_a_login_gate(tmp_path):
    # a real app: `authentication_classes = APIAuthentication,` and APIAuthentication raises when there is no user.
    # With no DRF default permission that endpoint is login-only, not open. Without the comma it stays unknown.
    eps = _repo(tmp_path, {
        "proj/settings.py": "REST_FRAMEWORK = {}\n",
        "app/auth.py": ("from rest_framework.authentication import BaseAuthentication\n"
                        "from rest_framework.exceptions import NotAuthenticated\n"
                        "class APIAuthentication(BaseAuthentication):\n"
                        "    def authenticate(self, request):\n"
                        "        if not request.user_info:\n            raise NotAuthenticated()\n"),
        "app/views.py": (
            "from rest_framework.views import APIView\nfrom rest_framework.authentication import SessionAuthentication\n"
            "from .auth import APIAuthentication\n"
            "class Gated(APIView):\n    authentication_classes = APIAuthentication,\n    def get(self, r):\n        pass\n"
            "class NoComma(APIView):\n    authentication_classes = APIAuthentication\n    def get(self, r):\n        pass\n"
            "class Who(APIView):\n    authentication_classes = (SessionAuthentication,)\n    def get(self, r):\n        pass\n"),
        "app/urls.py": ("from django.urls import path\nfrom . import views\n"
                        "urlpatterns = [path('g/', views.Gated.as_view()), path('n/', views.NoComma.as_view()),\n"
                        "               path('w/', views.Who.as_view())]\n")})
    from lenscheck.review.diff import is_open
    g = eps[("g/", "Gated")]
    assert g.e2_auth.status == "✓" and not is_open(g), g.e2_auth
    assert eps[("n/", "NoComma")].e2_auth.status == "?"
    assert is_open(eps[("w/", "Who")])            # built-in SessionAuthentication lets anonymous callers through



def test_annotated_permission_classes_are_read(tmp_path):
    # django-helpdesk / sentry style: `permission_classes: ClassVar[list] = [IsAdminUser]` is still the view's gate
    eps = _repo(tmp_path, {
        "app/views.py": "from typing import ClassVar\nfrom rest_framework import viewsets\n"
                        "from rest_framework.permissions import IsAdminUser, IsAuthenticated\n"
                        "class Admin(viewsets.ViewSet):\n    permission_classes: ClassVar[list] = [IsAdminUser]\n"
                        "    def list(self, request):\n        return None\n"
                        "class Typed(viewsets.ViewSet):\n    permission_classes: tuple = (IsAuthenticated,)\n"
                        "    def list(self, request):\n        return None\n"
                        "class Bare(viewsets.ViewSet):\n    permission_classes: ClassVar[list]\n"
                        "    def list(self, request):\n        return None\n",
        "app/urls.py": "from rest_framework.routers import DefaultRouter\nfrom . import views\n"
                       "router = DefaultRouter()\nrouter.register('admin', views.Admin, basename='a')\n"
                       "router.register('typed', views.Typed, basename='t')\nrouter.register('bare', views.Bare, basename='b')\n"
                       "urlpatterns = router.urls\n"})
    auth = {h: e.e2_auth for (r, h), e in eps.items() if r.endswith("/") and "{" not in r and "<" not in r}
    assert any("IsAdminUser" in x for x in auth["Admin"].items), auth["Admin"]
    assert any("IsAuthenticated" in x for x in auth["Typed"].items), auth["Typed"]
    assert auth["Bare"].status == "?", auth["Bare"]            # declared, never set: nothing to read


def test_drf_ands_a_permission_list(tmp_path):
    # InvenTree: `[IsAuthenticated, AllowAnyOrReadScope]` needs a login (DRF requires every class), not "open"
    from lenscheck.review.diff import auth_str, is_open
    eps = _repo(tmp_path, {
        "app/views.py": "from rest_framework.views import APIView\n"
                        "from rest_framework.permissions import AllowAny, IsAuthenticated\n"
                        "class AllowAnyOrReadScope(AllowAny):\n    pass\n"
                        "class Both(APIView):\n    permission_classes = [IsAuthenticated, AllowAnyOrReadScope]\n"
                        "    def get(self, request):\n        return None\n"
                        "class Anyone(APIView):\n    permission_classes = [AllowAny]\n"
                        "    def get(self, request):\n        return None\n"
                        "class Nobody(APIView):\n    permission_classes = []\n"
                        "    def get(self, request):\n        return None\n",
        "app/urls.py": "from django.urls import path\nfrom . import views\nurlpatterns = [\n"
                       "    path('both/', views.Both.as_view()), path('anyone/', views.Anyone.as_view()),\n"
                       "    path('nobody/', views.Nobody.as_view())]\n"})
    by = {h: e for (r, h), e in eps.items()}
    assert not is_open(by["Both"]) and by["Both"].e2_auth.note == "", (by["Both"].e2_auth, auth_str(by["Both"]))
    assert is_open(by["Anyone"]) and auth_str(by["Anyone"]) == "open (AllowAny)"
    assert is_open(by["Nobody"]) and by["Nobody"].e2_auth.note == "open — no permission classes"
    from lenscheck.engine.analyzer import allows_anyone
    assert allows_anyone("permission_classes=[] (inherited from JiraWebhookBase)")      # sentry's inherited lists
    assert not allows_anyone("permission_classes=['IsAuthenticated', 'AllowAny'] (inherited from Base)")


def test_a_url_handler_is_found_where_its_import_points(tmp_path):
    # kitsune: `views.translate` is the view, not the Celery task `translate` in tasks.py; taiga/paperless: a library's
    # view (`admin.site.urls`, `allauth_mfa_views.authenticate`) is not a same-named def of the repo
    eps = _repo(tmp_path, {
        "wiki/__init__.py": "",
        "wiki/models.py": MODELS,
        "wiki/tasks.py": "from wiki.models import Item\ndef translate(payload):\n    Item.objects.create()\n",
        "wiki/views.py": "from django.contrib.auth.decorators import login_required\nfrom wiki.models import Item\n"
                         "@login_required\ndef translate(request):\n    return Item.objects.count()\n",
        "wiki/routers.py": "class BaseRouter:\n    @property\n    def urls(self):\n        return []\n",
        "wiki/auth.py": "def authenticate(request, token):\n    return None\n",
        "wiki/urls.py": "from django.urls import path\nfrom django.contrib import admin\n"
                        "from allauth.mfa.base import views as allauth_mfa_views\nfrom wiki import views\n"
                        "urlpatterns = [path('translate', views.translate), path('admin/', admin.site.urls),\n"
                        "               path('2fa/authenticate/', allauth_mfa_views.authenticate)]\n"})
    by = {r: e for (r, h), e in eps.items()}
    assert by["translate"].file == "wiki/views.py" and by["translate"].e2_auth.status == "✓", by["translate"]
    for r in ("admin/", "2fa/authenticate/"):
        assert by[r].file == "" and by[r].e1_route_handler.note == "a library's view, not in the repo", by[r]


def test_a_urlconf_wide_auth_decorator_wraps_the_patterns_above_it(tmp_path):
    # wagtail: `urlpatterns = decorate_urlpatterns(urlpatterns, require_admin_access)` guards the patterns above it and
    # the modules they include; `login/`, added after, stays open
    eps = _repo(tmp_path, {
        "admin/__init__.py": "",
        "admin/models.py": MODELS,
        "admin/auth.py": "from django.core.exceptions import PermissionDenied\n"
                         "def require_admin_access(view):\n    def wrapped(request, *a):\n"
                         "        if not request.user.is_staff:\n            raise PermissionDenied\n"
                         "        return view(request, *a)\n    return wrapped\n",
        "admin/patterns.py": "def decorate_urlpatterns(urlpatterns, decorator):\n    for p in urlpatterns:\n"
                             "        p.callback = decorator(p.callback)\n    return urlpatterns\n",
        "admin/views.py": "from admin.models import Item\n"
                          "def account(request):\n    Item.objects.create()\n"
                          "def edit(request):\n    Item.objects.create()\n"
                          "def login(request):\n    Item.objects.create()\n",
        "admin/urls/__init__.py": "from django.urls import include, path\nfrom admin import views\n"
                                  "from admin.auth import require_admin_access\nfrom admin.patterns import decorate_urlpatterns\n"
                                  "from admin.urls import pages as pages_urls\n"
                                  "urlpatterns = [path('account/', views.account), path('pages/', include(pages_urls))]\n"
                                  "urlpatterns = decorate_urlpatterns(urlpatterns, require_admin_access)\n"
                                  "urlpatterns += [path('login/', views.login)]\n",
        "admin/urls/pages.py": "from django.urls import path\nfrom admin import views\n"
                               "urlpatterns = [path('<int:pk>/edit/', views.edit)]\n"})
    by = {r: e for (r, h), e in eps.items()}
    assert by["account/"].e2_auth.status == "✓", by["account/"].e2_auth
    assert by["<int:pk>/edit/"].e2_auth.status == "✓", by["<int:pk>/edit/"].e2_auth
    assert by["login/"].e2_auth.status != "✓", by["login/"].e2_auth


def test_a_permission_list_built_on_the_drf_default_is_read(tmp_path):
    # label-studio: `permission_classes = api_settings.DEFAULT_PERMISSION_CLASSES + [ProjectImportPermission]`, the
    # default set in a split settings module
    eps = _repo(tmp_path, {
        "app/models.py": MODELS,
        "core/settings/base.py": "REST_FRAMEWORK = {'DEFAULT_PERMISSION_CLASSES': "
                                 "['rest_framework.permissions.IsAuthenticated']}\n",
        "app/views.py": "from rest_framework.generics import CreateAPIView\nfrom rest_framework.settings import api_settings\n"
                        "from .models import Item\n"
                        "class ImportPermission:\n    pass\n"
                        "class ImportAPI(CreateAPIView):\n"
                        "    permission_classes = api_settings.DEFAULT_PERMISSION_CLASSES + [ImportPermission]\n"
                        "    def post(self, request):\n        Item.objects.create()\n",
        "app/urls.py": "from django.urls import path\nfrom .views import ImportAPI\n"
                       "urlpatterns = [path('import', ImportAPI.as_view())]\n"})
    e = eps[("import", "ImportAPI")]
    assert e.e2_auth.status == "✓", e.e2_auth


def test_an_overridden_check_permissions_that_rejects_anonymous_is_a_login(tmp_path):
    # awx: `permission_classes = []` but `check_permissions` raises for anonymous callers; one that denies only on POST
    # is not a login for every method
    view = ("    permission_classes = []\n"
            "    def post(self, request):\n        Item.objects.create()\n"
            "    def check_permissions(self, request):\n{}")
    eps = _repo(tmp_path, {
        "app/models.py": MODELS,
        "app/views.py": "from rest_framework.views import APIView\nfrom rest_framework.exceptions import PermissionDenied\n"
                        "from .models import Item\n"
                        "class Gated(APIView):\n" + view.format(
                            "        if not request.user.is_authenticated:\n            raise PermissionDenied()\n") +
                        "class PostOnly(APIView):\n" + view.format(
                            "        if request.method == 'POST':\n            if request.user.is_anonymous:\n"
                            "                self.permission_denied(request)\n"),
        "app/urls.py": "from django.urls import path\nfrom .views import Gated, PostOnly\n"
                       "urlpatterns = [path('gated', Gated.as_view()), path('post-only', PostOnly.as_view())]\n"})
    gated, post_only = eps[("gated", "Gated")].e2_auth, eps[("post-only", "PostOnly")].e2_auth
    assert gated.status == "✓" and gated.note == "" and gated.items == ["check_permissions() rejects anonymous (custom)"], gated
    assert post_only.note == "open — no permission classes", post_only


def test_inherited_check_permissions_uses_the_nearest_override(tmp_path):
    eps = _repo(tmp_path, {
        "app/base.py": "from rest_framework.views import APIView\n"
                       "from rest_framework.exceptions import PermissionDenied\n"
                       "class SecureAPIView(APIView):\n"
                       "    permission_classes = []\n"
                       "    def check_permissions(self, request):\n"
                       "        if not request.user.is_authenticated:\n            raise PermissionDenied()\n"
                       "        super().check_permissions(request)\n",
        "app/views.py": "from .base import SecureAPIView as Base\n"
                        "class OrderView(Base):\n    permission_classes = []\n"
                        "class PostOnly(Base):\n"
                        "    def check_permissions(self, request):\n"
                        "        if request.method == 'POST':\n            super().check_permissions(request)\n"
                        "class PartialView(PostOnly):\n    permission_classes = []\n",
        "app/urls.py": "from django.urls import path\nfrom .views import OrderView, PostOnly, PartialView\n"
                       "urlpatterns = [path('orders', OrderView.as_view()), path('post', PostOnly.as_view()),"
                       " path('partial', PartialView.as_view())]\n"})
    auth = eps[("orders", "OrderView")].e2_auth
    assert auth.status == "✓" and auth.note == "" and auth.items == ["check_permissions() rejects anonymous (custom)"]
    for key in (("post", "PostOnly"), ("partial", "PartialView")):
        assert eps[key].e2_auth.note == "open — no permission classes"


def test_an_app_key_permission_is_not_a_login(tmp_path):
    # D23: a permission that only compares a header with the app's key lets in anyone who has the client; DRF ANDs a
    # list, so the key plus IsAuthenticated is still a login, and a permission that reads the user stays one
    perms = ("from django.conf import settings\nfrom rest_framework.permissions import BasePermission\n"
             "class ApiKeyPermission(BasePermission):\n    def has_permission(self, request, view):\n"
             "        return request.META.get('HTTP_X_API_KEY') == settings.WEB_API_KEY\n"
             "class StaffKey(BasePermission):\n    def has_permission(self, request, view):\n"
             "        return request.headers.get('X-Key') == 'k' and request.user.is_staff\n")
    view = ("from rest_framework.views import APIView\nfrom rest_framework.permissions import IsAuthenticated\n"
            "from .models import Item\nfrom .perms import ApiKeyPermission, StaffKey\n"
            "class KeyOnly(APIView):\n    permission_classes = [ApiKeyPermission]\n"
            "    def post(self, request):\n        Item.objects.create()\n"
            "class KeyAndLogin(KeyOnly):\n    permission_classes = [ApiKeyPermission, IsAuthenticated]\n"
            "class Staff(KeyOnly):\n    permission_classes = [StaffKey]\n")
    eps = _repo(tmp_path, {
        "app/models.py": MODELS, "app/perms.py": perms, "app/views.py": view,
        "app/urls.py": "from django.urls import path\nfrom .views import KeyOnly, KeyAndLogin, Staff\n"
                       "urlpatterns = [path('k', KeyOnly.as_view()), path('kl', KeyAndLogin.as_view()),"
                       " path('s', Staff.as_view())]\n"})
    from lenscheck.review.diff import CRIT, HIGH, endpoint_risk
    key = eps[("k", "KeyOnly")]
    assert key.e2_auth.status == "?" and "only an app key (ApiKeyPermission)" in key.e2_auth.note, key.e2_auth
    assert endpoint_risk(key) == (HIGH, "new endpoint performs DB writes and its only check is an app key, which the "
                                        "client carries: verify it needs a login")
    assert endpoint_risk(key, "strict")[0] == CRIT
    assert eps[("kl", "KeyAndLogin")].e2_auth.status == "✓" and eps[("s", "Staff")].e2_auth.status == "✓"


def test_pii_columns_read_with_values_list_are_pii(tmp_path):
    # c360: an open autocomplete returns `values_list('user_email')` / `('user_phone_number')` of every lead; a
    # column that only ends like a PII word (`email_verified`) is not one
    eps = _repo(tmp_path, {
        "app/models.py": MODELS, "proj/settings.py": "REST_FRAMEWORK = {}\n",      # DRF, no default: open
        "app/views.py": "from django.http import JsonResponse\nfrom .models import Item\n"
                        "def search(request):\n"
                        "    return JsonResponse(list(Item.objects.values_list('user_email', 'user_phone_number')), safe=False)\n"
                        "def flags(request):\n"
                        "    return JsonResponse(list(Item.objects.values_list('email_verified', flat=True)), safe=False)\n",
        "app/urls.py": "from django.urls import path\nfrom . import views\n"
                       "urlpatterns = [path('s', views.search), path('f', views.flags)]\n"})
    from lenscheck.review.diff import CRIT, endpoint_risk
    s = eps[("s", "search")]
    assert {i.split(" @ ")[0] for i in s.e6_pii.items} >= {"user_email", "user_phone_number"}, s.e6_pii
    assert not eps[("f", "flags")].e6_pii.items, eps[("f", "flags")].e6_pii
    assert endpoint_risk(s)[0] == CRIT


def test_a_one_time_code_returned_in_the_response_is_critical(tmp_path):
    # c360 `adm/send-otp`: the code is sent by SMS and also returned to the caller; sending it out is its job, so
    # `send_sms(..., otp)` alone is not a leak
    send = ("import random\nimport requests\nfrom django.http import JsonResponse\n"
            "def send_otp(request):\n    code = str(random.randint(1000, 9999))\n"
            "    requests.post('https://sms.example/send', data={'otp': code})\n"
            "BODY")
    eps = _repo(tmp_path, {
        "app/models.py": MODELS,
        "app/leaky.py": send.replace("BODY", "    out = {'status': 0}\n    out['otp'] = code\n    return JsonResponse(out)\n"),
        "app/fine.py": send.replace("BODY", "    return JsonResponse({'status': 0})\n"),
        "app/urls.py": "from django.urls import path\nfrom app import leaky, fine\n"
                       "urlpatterns = [path('leaky', leaky.send_otp), path('fine', fine.send_otp)]\n"})
    from lenscheck.review.diff import CRIT, endpoint_risk
    leaky = next(e for (r, h), e in eps.items() if r == "leaky")
    fine = next(e for (r, h), e in eps.items() if r == "fine")
    assert endpoint_risk(leaky) == (CRIT, "new endpoint returns the one-time code (otp) in its response: whoever asks "
                                          "for it can pass the check"), leaky.e6_pii
    assert endpoint_risk(fine)[0] != CRIT and not any("otp" in i for i in fine.e6_pii.items), fine.e6_pii


def test_an_open_endpoint_that_starts_a_writing_task_is_critical(tmp_path):
    # c360 `dj-api/lead-push-upload/`: the view only calls `process.delay()`, the task copies users into the push
    # queue. The task's writes stay off the endpoint's facts (D12) but rank it: open + a writing task = 🔴
    eps = _repo(tmp_path, {
        "app/models.py": MODELS, "proj/settings.py": "REST_FRAMEWORK = {}\n",
        "app/tasks.py": "from celery import shared_task\nfrom .models import Item\n"
                        "@shared_task\ndef process(uid):\n    Item.objects.create()\n"
                        "@shared_task\ndef ping():\n    return 1\n",
        "app/views.py": "from django.http import JsonResponse\nfrom .tasks import process, ping\n"
                        "def upload(request):\n    process.delay(1)\n    return JsonResponse({})\n"
                        "def poke(request):\n    ping.delay()\n    return JsonResponse({})\n",
        "app/urls.py": "from django.urls import path\nfrom . import views\n"
                       "urlpatterns = [path('up', views.upload), path('poke', views.poke)]\n"})
    from lenscheck.review.diff import CRIT, diff, endpoint_risk
    up, poke = eps[("up", "upload")], eps[("poke", "poke")]
    assert up.task_writes == ["Item:write via task process"] and not any(":write" in i for i in up.e3_db_tables.items)
    assert endpoint_risk(up) == (CRIT, "new *unauthenticated* endpoint starts a background task process that writes the DB")
    assert not poke.task_writes and endpoint_risk(poke)[0] != CRIT
    import copy
    before = copy.deepcopy(poke)                 # the same open endpoint, which now also starts the writing task
    after = copy.deepcopy(up)
    after.route, after.handler, after.file = before.route, before.handler, before.file
    assert diff([before], [after])[0]["sev"] == CRIT


def test_the_repo_config_says_what_an_auth_class_or_decorator_is(tmp_path, capsys):
    # `.lenscheck/config.json` names what the engine can't tell from the code: a key check it reads as a login is
    # an app key, a custom decorator it can't read is a login. The note says when only the config vouches for a login
    import json
    views = ("from rest_framework.views import APIView\nfrom rest_framework.permissions import IsAuthenticated\n"
             "from .models import Item\nfrom .perms import OwnerPerm, ApiKeyPermission\nfrom .deco import staff_only\n"
             "class KeyView(APIView):\n    permission_classes = [ApiKeyPermission]\n"
             "    def post(self, request):\n        Item.objects.create()\n"
             "class BothView(APIView):\n    permission_classes = [ApiKeyPermission, IsAuthenticated]\n"
             "    def post(self, request):\n        Item.objects.create()\n"
             "class OwnerView(APIView):\n    permission_classes = [OwnerPerm]\n"
             "    def post(self, request):\n        Item.objects.create()\n"
             "@staff_only\ndef staff(request):\n    Item.objects.create()\n")
    files = {
        "app/models.py": MODELS, "app/views.py": views,
        "app/perms.py": "class OwnerPerm:\n    def has_permission(self, request, view):\n        return request.user.is_staff\n"
                        "class ApiKeyPermission:\n    def has_permission(self, request, view):\n"
                        "        return request.META.get('HTTP_X_KEY') == 'k'\n",
        "app/deco.py": "def staff_only(view):\n    return view\n",
        "app/urls.py": "from django.urls import path\nfrom . import views\n"
                       "urlpatterns = [path('key', views.KeyView.as_view()), path('both', views.BothView.as_view()),\n"
                       "               path('owner', views.OwnerView.as_view()), path('staff', views.staff)]\n"}

    def auth(cfg):
        root = tmp_path / str(len(list(tmp_path.iterdir())))
        extra = {".lenscheck/config.json": json.dumps(cfg) if isinstance(cfg, dict) else cfg} if cfg is not None else {}
        eps = _repo(root, {**files, **extra})
        return {r: (e.e2_auth.status, e.e2_auth.note) for (r, _h), e in eps.items()}

    plain = auth(None)
    assert plain["key"][0] == "?" and plain["staff"][0] == "?" and plain["owner"] == ("✓", ""), plain
    got = auth({"auth": {"ApiKeyPermission": "login", "OwnerPerm": "app-key", "staff_only": "login"}})
    assert got["key"] == ("✓", "login per your config: ApiKeyPermission"), got
    assert got["both"] == ("✓", ""), got                     # IsAuthenticated is a login without the config
    assert got["staff"] == ("✓", "login per your config: staff_only"), got
    assert got["owner"][0] == "?" and got["owner"][1].startswith("only an app key (OwnerPerm)"), got
    capsys.readouterr()
    assert auth({"auth": {"ApiKeyPermission": "logged-in"}}) == plain      # an invalid config is ignored, loudly
    assert ".lenscheck/config.json ignored" in capsys.readouterr().err
