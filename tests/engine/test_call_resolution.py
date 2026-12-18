"""A bare call resolves to the function that actually runs. `list(x)` is Python's builtin, not sentry's `list` CLI
command in another module; `redirect` imported from django.shortcuts is Django's, not kitsune's `redirect` view;
a `typing.overload` stub has no body, the def after it is the one that runs."""
from lenscheck.engine import analyze_repo


def _write(root, rel, src):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(src)


def _db(r):
    return {e.route: {x.split(" @ ")[0].replace(" (via call)", "") for x in e.e3_db_tables.items}
            for e in analyze_repo(str(r))}


def test_builtins_and_overload_stubs(tmp_path):
    r = tmp_path / "svc"
    _write(r, "app/models.py", "from django.db import models\nclass Audit(models.Model): pass\n"
           "class Note(models.Model): pass\n")
    _write(r, "app/cli.py", "from .models import Audit\ndef list():\n    Audit.objects.create()\n")
    _write(r, "app/helpers.py", "from typing import overload\nfrom .models import Note\n"
           "@overload\ndef touch(x: int) -> int: ...\n@overload\ndef touch(x: str) -> str: ...\n"
           "def touch(x):\n    Note.objects.create()\n    return x\n")
    _write(r, "app/views.py", "from django.http import JsonResponse\nfrom .helpers import touch\n"
           "def names(request):\n    return JsonResponse({'n': list(range(3))})\n"
           "def poke(request):\n    touch(1)\n    return JsonResponse({})\n")
    _write(r, "app/redirects.py", "from .models import Audit\ndef redirect(request, to):\n    Audit.objects.create()\n")
    _write(r, "app/pages.py", "from django.shortcuts import redirect\n"
           "def home(request):\n    return redirect('/start/')\n")
    _write(r, "app/local.py", "from django.http import JsonResponse\nfrom .models import Audit\n"
           "def list():\n    Audit.objects.create()\n"
           "def mine(request):\n    list()\n    return JsonResponse({})\n")
    _write(r, "app/urls.py", "from django.urls import path\nfrom . import views, local, pages\nurlpatterns = [\n"
           "    path('names/', views.names), path('poke/', views.poke), path('mine/', local.mine),\n"
           "    path('home/', pages.home)]\n")
    eps = _db(r)
    assert "Audit:write" not in eps["names/"], eps["names/"]          # builtin list(), not cli.list
    assert "Note:write" in eps["poke/"], eps["poke/"]                 # the implementation, not the stub
    assert "Audit:write" in eps["mine/"], eps["mine/"]                # this module's own list() shadows the builtin
    assert "Audit:write" not in eps["home/"], eps["home/"]            # Django's redirect, not app/redirects.py


def test_a_module_imported_by_its_dotted_name_under_a_source_dir(tmp_path):
    # a common Django layout: code under backend/apps/, imported as `shop.helpers` (apps/ is on sys.path, not the root)
    r = tmp_path / "svc"
    _write(r, "backend/apps/shop/models.py", "from django.db import models\nclass Audit(models.Model): pass\n")
    _write(r, "backend/apps/shop/helpers/cachex.py", "from shop.models import Audit\n"
           "def put(key):\n    Audit.objects.create()\n")
    _write(r, "backend/apps/shop/views.py", "from django.http import JsonResponse\n"
           "from shop.helpers import cachex as cx\n"
           "def stash(request):\n    cx.put('k')\n    return JsonResponse({})\n")
    _write(r, "backend/apps/shop/urls.py", "from django.urls import path\nfrom . import views\n"
           "urlpatterns = [path('stash/', views.stash)]\n")
    assert "Audit:write" in _db(r)["stash/"], _db(r)["stash/"]
