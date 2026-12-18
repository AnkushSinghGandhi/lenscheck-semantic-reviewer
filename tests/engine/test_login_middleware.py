"""Django 5.1's LoginRequiredMiddleware: when settings always add it, a plain view with no auth marker needs login and a
`@login_not_required` one is public; added only under an `if`, login can't be claimed. A middleware of the same name
from somewhere else is not Django's, and DRF views keep their own permissions."""
from lenscheck.engine import analyze_repo
from lenscheck.review.diff import auth_str, is_open

MW = "django.contrib.auth.middleware.LoginRequiredMiddleware"


def _write(root, rel, src):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(src)


def _eps(tmp_path, settings):
    r = tmp_path / "svc"
    _write(r, "svc/settings.py", settings)
    _write(r, "app/views.py",
           "from django.contrib.auth.decorators import login_not_required\n"
           "from django.utils.decorators import method_decorator\n"
           "from django.views import View\n"
           "from rest_framework.views import APIView\n"
           "def plain(request): pass\n"
           "@login_not_required\ndef public(request): pass\n"
           "@method_decorator(login_not_required, name='dispatch')\nclass Page(View):\n    def get(self, request): pass\n"
           "class SubPage(Page):\n    def get(self, request): pass\n"
           "@method_decorator(login_not_required, name='dispatch')\nclass Api(APIView):\n"
           "    permission_classes = [IsAuthenticated]\n    def get(self, request): pass\n")
    _write(r, "app/urls.py", "from django.urls import path\nfrom . import views\nurlpatterns = [\n"
           "    path('plain/', views.plain), path('public/', views.public), path('page/', views.Page.as_view()),\n"
           "    path('sub/', views.SubPage.as_view()), path('api/', views.Api.as_view())]\n")
    return {e.route: e for e in analyze_repo(str(r))}


def test_middleware_always_on_makes_login_the_default_and_login_not_required_public(tmp_path):
    eps = _eps(tmp_path, f"MIDDLEWARE = ['django.contrib.sessions.middleware.SessionMiddleware', '{MW}']\n")
    assert not is_open(eps["plain/"]) and eps["plain/"].e2_auth.items == ["LoginRequiredMiddleware"]
    for r in ("public/", "page/", "sub/"):                      # a decorated base's dispatch() is inherited
        assert is_open(eps[r]) and auth_str(eps[r]) == "open (@login_not_required)", (r, auth_str(eps[r]))
    assert not is_open(eps["api/"]) and "IsAuthenticated" in auth_str(eps["api/"])   # DRF permissions still decide


def test_middleware_under_an_if_claims_no_login(tmp_path):
    eps = _eps(tmp_path, f"REQUIRE_LOGIN = False\nMIDDLEWARE = []\nif REQUIRE_LOGIN:\n    MIDDLEWARE.insert(0, '{MW}')\n")
    e = eps["plain/"].e2_auth
    assert e.status == "?" and "login only if REQUIRE_LOGIN" in e.note, e.note
    assert is_open(eps["public/"]) and not is_open(eps["api/"])


def test_a_middleware_of_the_same_name_from_elsewhere_is_not_djangos(tmp_path):
    eps = _eps(tmp_path, "MIDDLEWARE = ['myapp.middleware.LoginRequiredMiddleware']\n")
    assert eps["plain/"].e2_auth.status == "?" and "LoginRequiredMiddleware" not in eps["plain/"].e2_auth.note
    assert is_open(eps["public/"])


def test_drf_settings_built_at_runtime_leave_drf_views_unread_not_unmarked(tmp_path):
    eps = _eps(tmp_path, "REST_FRAMEWORK = get_drf_settings(require_login=True)\n")
    plain = eps["plain/"].e2_auth
    assert not is_open(eps["api/"])                                   # its own permission_classes still decide
    assert plain.status == "?" and "REST_FRAMEWORK" not in plain.note   # DRF settings don't govern a plain view


def test_a_drf_view_without_permissions_under_runtime_settings_says_why(tmp_path):
    r = tmp_path / "svc"
    _write(r, "svc/settings.py", "REST_FRAMEWORK = get_drf_settings(require_login=True)\n")
    _write(r, "app/views.py", "from rest_framework.views import APIView\nclass Feed(APIView):\n"
           "    def get(self, request): pass\n")
    _write(r, "app/urls.py", "from django.urls import path\nfrom . import views\n"
           "urlpatterns = [path('feed/', views.Feed.as_view())]\n")
    e = {x.route: x for x in analyze_repo(str(r))}["feed/"].e2_auth
    assert e.status == "?" and e.note.startswith("the REST_FRAMEWORK settings are built at runtime"), e.note
