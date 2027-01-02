"""Django auth that lives outside a view's own `permission_classes`: function-view decorators, CBV
mixins / decorated dispatch, and a base view imported under an alias. Each must read as authed, not open."""
import pytest

from conftest import by_route
from lenscheck.review.diff import auth_str, is_open
from lenscheck.engine import analyze_repo


def _write(root, rel, src):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(src)


GUARDED = ("fbv_guarded", "drf_fbv", "Dispatched", "ClassDecorated", "Mixed", "Aliased", "custom_gate")
FBVS = ("fbv_guarded", "fbv_open", "drf_fbv", "custom_gate", "custom_no_user", "custom_no_deny")


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "svc"
    _write(r, "settings.py", "REST_FRAMEWORK = {}\n")       # DRF, no default → an unguarded view is AllowAny
    _write(r, "app/base.py", "from rest_framework.views import APIView\n"
           "class KeyedAPIView(APIView):\n    permission_classes = [ApiKeyPermission]\n")
    _write(r, "app/views.py",
           "from django.contrib.auth.decorators import login_required\n"
           "from django.contrib.auth.mixins import LoginRequiredMixin\n"
           "from django.utils.decorators import method_decorator\n"
           "from django.views import View\n"
           "from rest_framework.decorators import api_view, permission_classes\n"
           "from app.base import KeyedAPIView as APIView\n"
           "@login_required(login_url='/login')\ndef fbv_guarded(request): pass\n"
           "def fbv_open(request): pass\n"
           "@api_view(['POST'])\n@permission_classes([IsAuthenticated])\ndef drf_fbv(request): pass\n"
           "class Dispatched(View):\n"
           "    @method_decorator(login_required(login_url='/login'))\n"
           "    def dispatch(self, request, *a, **k): pass\n"
           "    def get(self, request): pass\n"
           "@method_decorator(login_required, name='dispatch')\nclass ClassDecorated(View):\n"
           "    def get(self, request): pass\n"
           "class Mixed(LoginRequiredMixin, View):\n    def get(self, request): pass\n"
           "class Aliased(APIView):\n    def get(self, request): pass\n"
           "from app.decorators import group_gate, recaptcha, personalize\n"
           "@group_gate(['can_edit'])\ndef custom_gate(request): pass\n"
           "@recaptcha\ndef custom_no_user(request): pass\n"
           "@personalize\ndef custom_no_deny(request): pass\n")
    _write(r, "app/decorators.py",
           "from django.http import HttpResponseForbidden\n"
           "def group_gate(perms):\n    def deco(fun):\n        def wrapper(request, *a, **k):\n"
           "            if request.user.get_user_id() in allowed(perms):\n                return fun(request, *a, **k)\n"
           "            return HttpResponseForbidden('Access Denied')\n        return wrapper\n    return deco\n"
           "def recaptcha(fun):\n    def wrapper(request, *a, **k):\n"           # denies, but never reads the user
           "        if not request.POST.get('g-recaptcha-response'):\n            return HttpResponseForbidden()\n"
           "        return fun(request, *a, **k)\n    return wrapper\n"
           "def personalize(fun):\n    def wrapper(request, *a, **k):\n"         # reads the user, never denies
           "        request.theme = request.user.theme\n        return fun(request, *a, **k)\n    return wrapper\n")
    _write(r, "app/urls.py", "from django.urls import path\nfrom . import views\nurlpatterns = [\n"
           + "".join(f"    path('{n}/', views.{n}),\n" for n in FBVS)
           + "".join(f"    path('{n}/', views.{n}.as_view()),\n"
                     for n in ("Dispatched", "ClassDecorated", "Mixed", "Aliased"))
           + "]\n")
    return str(r)


def test_django_auth_outside_permission_classes_is_not_open(repo):
    eps = analyze_repo(repo)
    for name in GUARDED:
        ep = by_route(eps, name)
        assert not is_open(ep), (name, auth_str(ep))
    assert is_open(by_route(eps, "fbv_open"))                  # no decorator → still the open DRF default
    # a custom decorator counts only when it reads the user AND can deny
    assert is_open(by_route(eps, "custom_no_user")) and is_open(by_route(eps, "custom_no_deny"))


def test_aliased_base_view_inherits_its_permissions(repo):
    ep = by_route(analyze_repo(repo), "Aliased")
    assert "ApiKeyPermission" in auth_str(ep) and "inherited from KeyedAPIView" in auth_str(ep)


def test_delegating_decorators_only_count_a_resolved_login_gate(tmp_path):
    _write(tmp_path, "settings.py", "REST_FRAMEWORK = {}\n")
    _write(tmp_path, "app/gates.py",
           "from django.core.exceptions import PermissionDenied\n"
           "def staff_required(view):\n"
           "    def inner(request):\n"
           "        if not request.user.is_staff: raise PermissionDenied\n"
           "        return view(request)\n"
           "    return inner\n"
           "def personalize(view):\n"
           "    def inner(request):\n"
           "        request.theme = request.user.theme\n"
           "        return view(request)\n"
           "    return inner\n")
    _write(tmp_path, "app/views.py",
           "from django.views.decorators.cache import cache_page\n"
           "from .gates import staff_required, personalize\n"
           "def admin_page(view): return staff_required(cache_page(60)(view))\n"
           "def dashboard(view): return admin_page(view)\n"
           "def themed(view): return personalize(view)\n"
           "def optional(view, staff_required=personalize): return staff_required(view)\n"
           "def cycle(view): return other(view)\n"
           "def other(view): return cycle(view)\n"
           "@dashboard\ndef settings_view(request): pass\n"
           "@themed\ndef home(request): pass\n"
           "@optional\ndef profile(request): pass\n"
           "@cycle\ndef loop(request): pass\n")
    _write(tmp_path, "app/urls.py", "from django.urls import path\nfrom . import views\n"
           "urlpatterns = [path('settings/', views.settings_view), path('home/', views.home),\n"
           "               path('profile/', views.profile), path('loop/', views.loop)]\n")
    eps = analyze_repo(str(tmp_path))
    assert auth_str(by_route(eps, "settings")) == "@dashboard (custom)"
    for route in ("home", "profile", "loop"):
        assert is_open(by_route(eps, route)), route
