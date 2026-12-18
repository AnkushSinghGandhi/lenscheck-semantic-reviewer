"""`get_or_create` / `update_or_create` SELECT the row before they insert or update it: a read and a write. A
queryset `.delete()` stays a write (its SELECT only collects cascades), like `filter().update()`."""
from lenscheck.engine import analyze_repo


def _write(root, rel, src):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(src)


def test_get_or_create_reads_and_writes(tmp_path):
    r = tmp_path / "svc"
    _write(r, "app/models.py", "from django.db import models\nclass Thing(models.Model): pass\n"
           "class Tally(models.Model): pass\nclass Gone(models.Model): pass\n")
    _write(r, "app/views.py", "from django.http import JsonResponse\nfrom .models import Thing, Tally, Gone\n"
           "def ensure(request):\n    Thing.objects.get_or_create(name='x')\n"
           "    Tally.objects.update_or_create(pk=1, defaults={'n': 2})\n    return JsonResponse({})\n"
           "def wipe(request):\n    Gone.objects.filter(pk=1).delete()\n    return JsonResponse({})\n")
    _write(r, "app/urls.py", "from django.urls import path\nfrom . import views\nurlpatterns = [\n"
           "    path('ensure/', views.ensure), path('wipe/', views.wipe)]\n")
    eps = {e.route: {x.split(" @ ")[0].replace(" (via call)", "") for x in e.e3_db_tables.items}
           for e in analyze_repo(str(r))}
    assert {"Thing:read", "Thing:write", "Tally:read", "Tally:write"} <= eps["ensure/"], eps["ensure/"]
    assert "Gone:write" in eps["wipe/"] and "Gone:read" not in eps["wipe/"], eps["wipe/"]
