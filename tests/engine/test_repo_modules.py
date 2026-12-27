"""A library import stays the library's when the repo has a same-named package (sentry has slack/requests/ and a
django/ dir): `from django.shortcuts import redirect` is Django's, not the repo's `redirect` view. A repo package
imported by its dotted name from below a source folder (`shop.…` under backend/apps/, which has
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
    _write(r, "backend/apps/__init__.py")                        # apps/ is a package and on sys.path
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


def test_src_layout_absolute_module_import_follows_writes(tmp_path):
    r = tmp_path / "svc"
    _write(r, "src/shop/__init__.py")
    _write(r, "src/shop/models.py", "from django.db import models\nclass Refund(models.Model): pass\n")
    _write(r, "src/shop/services.py",
           "from shop.models import Refund\n"
           "def refund(order_id):\n"
           "    Refund.objects.create()\n")
    _write(r, "src/shop/views.py",
           "from django.http import JsonResponse\n"
           "from shop import services\n"
           "def refund_order(request):\n"
           "    services.refund(1)\n"
           "    return JsonResponse({})\n")
    _write(r, "src/shop/urls.py",
           "from django.urls import path\n"
           "from shop import views\n"
           "urlpatterns = [path('refund/', views.refund_order)]\n")

    from lenscheck.engine.analyzer import RepoIndex
    idx = RepoIndex(str(r))
    views_path = str(r / "src/shop/views.py")
    assert idx.imports_for(views_path).get("services") == str(r / "src/shop/services.py")

    eps = {e.route: {x.split(" @ ")[0].replace(" (via call)", "") for x in e.e3_db_tables.items}
           for e in analyze_repo(str(r))}
    assert "Refund:write" in eps["refund/"], eps


def test_pyproject_setuptools_source_root_and_repo_boundary(tmp_path):
    outside = tmp_path / "outside"
    _write(outside, "pkg/leak.py", "def boom(): pass\n")

    r = tmp_path / "svc"
    _write(r, "pyproject.toml",
           '[tool.setuptools.packages.find]\nwhere = ["lib", "../outside"]\n')
    _write(r, "lib/shop/__init__.py")
    _write(r, "lib/shop/models.py", "from django.db import models\nclass Ledger(models.Model): pass\n")
    _write(r, "lib/shop/services.py",
           "from shop.models import Ledger\n"
           "def record():\n"
           "    Ledger.objects.create()\n")
    _write(r, "lib/shop/views.py",
           "from django.http import JsonResponse\n"
           "from shop import services\n"
           "from pkg import leak\n"
           "def post_entry(request):\n"
           "    services.record()\n"
           "    return JsonResponse({})\n")
    _write(r, "lib/shop/urls.py",
           "from django.urls import path\n"
           "from shop import views\n"
           "urlpatterns = [path('ledger/', views.post_entry)]\n")

    from lenscheck.engine.analyzer import RepoIndex
    idx = RepoIndex(str(r))
    views_path = str(r / "lib/shop/views.py")
    assert idx.imports_for(views_path).get("services") == str(r / "lib/shop/services.py")
    assert "leak" not in idx.imports_for(views_path)

    eps = {e.route: {x.split(" @ ")[0].replace(" (via call)", "") for x in e.e3_db_tables.items}
           for e in analyze_repo(str(r))}
    assert "Ledger:write" in eps["ledger/"], eps
