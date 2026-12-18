"""A library import stays the library's when the repo has a same-named package (sentry has slack/requests/ and a
django/ dir): `from django.shortcuts import redirect` is Django's, not the repo's `redirect` view. A repo package
imported by its dotted name from below a source folder (cnext's `college_predictor.…` under backend/apps/, which has
an __init__.py) stays the repo's."""
from lenscheck.engine import analyze_repo


def _write(root, rel, src=""):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(src)


def test_library_names_shadowed_by_repo_packages(tmp_path):
    r = tmp_path / "svc"
    _write(r, "app/__init__.py")
    _write(r, "app/models.py", "from django.db import models\nclass Audit(models.Model): pass\n")
    _write(r, "app/integrations/__init__.py")
    _write(r, "app/integrations/django/__init__.py")            # a repo package named like the library
    _write(r, "app/redirects.py", "from .models import Audit\ndef redirect(request, to):\n    Audit.objects.create()\n")
    _write(r, "app/pages.py", "from django.shortcuts import redirect\n"
           "def home(request):\n    return redirect('/start/')\n")
    _write(r, "backend/__init__.py")
    _write(r, "backend/apps/__init__.py")                        # cnext: apps/ is a package and on sys.path
    _write(r, "backend/apps/shop/__init__.py")
    _write(r, "backend/apps/shop/helpers/__init__.py")
    _write(r, "backend/apps/shop/helpers/cachex.py", "from app.models import Audit\n"
           "def put(key):\n    Audit.objects.create()\n")
    _write(r, "backend/apps/shop/views.py", "from django.http import JsonResponse\n"
           "from shop.helpers.cachex import put\n"
           "def stash(request):\n    put('k')\n    return JsonResponse({})\n")
    _write(r, "app/urls.py", "from django.urls import path\nfrom . import pages\nfrom backend.apps.shop import views\n"
           "urlpatterns = [path('home/', pages.home), path('stash/', views.stash)]\n")
    eps = {e.route: {x.split(" @ ")[0].replace(" (via call)", "") for x in e.e3_db_tables.items}
           for e in analyze_repo(str(r))}
    assert "Audit:write" not in eps["home/"], eps["home/"]        # Django's redirect, despite app/integrations/django
    assert "Audit:write" in eps["stash/"], eps["stash/"]          # shop.helpers.cachex is the repo's
