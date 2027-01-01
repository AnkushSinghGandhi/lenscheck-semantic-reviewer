"""A view wrapped in the URLconf (`path("x/", login_required(views.x))`) is an endpoint, and the wrapper reads like a
decorator on it: an auth wrapper guards it, `login_not_required` makes it public, a cache or csrf wrapper changes
nothing. A class handed to a factory call without `.as_view()` is not a view."""
from lenscheck.engine import analyze_repo
from lenscheck.engine.analyzer import RepoIndex, full_routes
from lenscheck.review.diff import auth_str, is_open


def _write(root, rel, src):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(src)


def test_url_wrapped_views_are_endpoints_with_the_wrappers_auth(tmp_path):
    r = tmp_path / "svc"
    _write(r, "app/models.py", "from django.db import models\nclass Order(models.Model):\n    pass\n")
    _write(r, "app/gates.py",
           "from django.http import HttpResponseForbidden\n"
           "def staff_only(fun):\n    def wrapper(request, *a, **k):\n"
           "        if not request.user.is_staff:\n            return HttpResponseForbidden()\n"
           "        return fun(request, *a, **k)\n    return wrapper\n"
           "def make_view(model):\n    def view(request):\n        pass\n    return view\n")
    _write(r, "app/views.py",
           "from django.views import View\nfrom .models import Order\n"
           "def dash(request):\n    Order.objects.filter(pk=1).update(state=2)\n"
           "def pub(request): pass\n"
           "def nested(request): pass\n"
           "def staff(request): pass\n"
           "def plain(request): pass\n"
           "class Feed(View):\n    def get(self, request):\n        return Order.objects.all()\n")
    _write(r, "app/urls.py",
           "from django.urls import path\n"
           "from django.contrib.auth.decorators import login_required, login_not_required\n"
           "from django.views.decorators.cache import cache_page\nfrom django.views.decorators.csrf import csrf_exempt\n"
           "from django.views.generic import TemplateView\n"
           "from . import views\nfrom .gates import staff_only, make_view\nfrom .models import Order\n"
           "urlpatterns = [\n"
           "    path('dash/', login_required(views.dash)),\n"
           "    path('feed/', cache_page(60)(views.Feed.as_view())),\n"
           "    path('pub/', login_not_required(views.pub)),\n"
           "    path('nested/', csrf_exempt(login_required(views.nested))),\n"
           "    path('staff/', staff_only(views.staff)),\n"
           "    path('plain/', csrf_exempt(views.plain)),\n"
           "    path('help/', login_required(TemplateView.as_view(template_name='help.html'))),\n"
           "    path('made/', make_view(Order)),\n"
           "    path('picked/', getattr(views, 'pub')),\n"
           "]\n")
    eps = {e.route: e for e in analyze_repo(str(r))}
    tables = lambda e: {x.split(" @ ")[0] for x in e.e3_db_tables.items}   # noqa: E731
    assert "made/" not in eps                                       # `make_view(Order)`: Order is no view
    assert "picked/" not in eps                                     # a runtime lookup: not seen, not the module
    assert auth_str(eps["dash/"]) == "@login_required (urls)" and "Order:write" in tables(eps["dash/"])
    assert eps["feed/"].handler == "Feed" and "Order:read" in tables(eps["feed/"])
    assert is_open(eps["pub/"]) and auth_str(eps["pub/"]) == "open (@login_not_required)"
    assert not is_open(eps["nested/"]) and "@login_required (urls)" in auth_str(eps["nested/"])
    assert auth_str(eps["staff/"]) == "@staff_only (custom) (urls)"
    assert eps["plain/"].e2_auth.status == "?"                      # csrf_exempt guards nothing
    assert eps["help/"].handler == "TemplateView" and not is_open(eps["help/"])   # a package's view, guarded in urls


def test_url_helper_expands_patterns_at_each_call(tmp_path):
    _write(tmp_path, "urls.py", "from django.urls import include, path\n"
           "urlpatterns = [path('api/', include('app.urls'))]\n")
    _write(tmp_path, "app/views.py", "from django.views import View\n"
           "class OrderView(View): pass\nclass RefundView(View): pass\n")
    _write(tmp_path, "app/urls.py",
           "from django.urls import path\nfrom .views import OrderView, RefundView\n"
           "def crud(prefix, view):\n"
           "    return [path(f'{prefix}/', view.as_view(), name=f'{prefix}-list'),\n"
           "            path(f'{prefix}/<int:pk>/', view.as_view(), name=f'{prefix}-detail')]\n"
           "urlpatterns = [*crud('orders', OrderView), *crud('refunds', RefundView)]\n")
    expected = {("orders/", "OrderView"), ("orders/<int:pk>/", "OrderView"),
                ("refunds/", "RefundView"), ("refunds/<int:pk>/", "RefundView")}
    assert {(e.route, e.handler) for e in analyze_repo(str(tmp_path))} == expected
    assert full_routes(RepoIndex(str(tmp_path))) == {key: ["api/" + key[0]] for key in expected}


def test_url_helper_keeps_nested_include_routes(tmp_path):
    _write(tmp_path, "urls.py",
           "from django.urls import include, path\n"
           "def show(request): pass\n"
           "def routes(view):\n"
           "    return [path('company/', include([path('customers/', view)]))]\n"
           "urlpatterns = routes(show)\n")
    assert {(e.route, e.handler) for e in analyze_repo(str(tmp_path))} == {("customers/", "show")}


def test_url_helper_tuple_binds_keywords_and_skips_dynamic_routes(tmp_path):
    _write(tmp_path, "app/views.py", "def show(request): pass\ndef edit(request): pass\n")
    _write(tmp_path, "app/helpers.py",
           "from django.urls import re_path\nfrom django.conf.urls import url\n"
           "def routes(prefix, first, second):\n"
           "    return (re_path(f'^{prefix}/$', first), url(f'^{prefix}/edit/$', second))\n")
    _write(tmp_path, "app/urls.py",
           "from .helpers import routes\nfrom . import views\n"
           "urlpatterns = [*routes('items', second=views.edit, first=views.show),\n"
           "               *routes(get_prefix(), views.show, views.edit)]\n")
    assert {(e.route, e.handler) for e in analyze_repo(str(tmp_path))} == {
        ("^items/$", "show"), ("^items/edit/$", "edit")}


def test_url_helper_uses_defaults_but_skips_dynamic_patterns(tmp_path):
    _write(tmp_path, "urls.py",
           "from django.urls import path\nfrom django.views import View\n"
           "class OrderView(View): pass\nclass RefundView(View): pass\n"
           "def routes(cls=OrderView, prefix='orders'):\n"
           "    return [path(f'{prefix}/', cls.as_view())]\n"
           "def dynamic(prefixes, view):\n"
           "    return [path(f'{p}/', view.as_view()) for p in prefixes]\n"
           "urlpatterns = [*routes(), *routes(RefundView, 'refunds'), *routes(RefundView, **options),\n"
           "               *dynamic(get_prefixes(), OrderView)]\n")
    assert {(e.route, e.handler) for e in analyze_repo(str(tmp_path))} == {
        ("orders/", "OrderView"), ("refunds/", "RefundView")}
