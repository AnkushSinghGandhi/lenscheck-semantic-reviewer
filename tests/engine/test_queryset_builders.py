"""A Django queryset builder (`using`, `select_related`, `select_for_update`, …) runs no query: inside a longer chain
the outer call is the read or the write, so `Log.objects.using("logs").bulk_create(...)` writes Log and reads
nothing. On its own (`qs = Note.objects.select_related(...)`, iterated later) it is still a read."""
from lenscheck.engine import analyze_repo


def _write(root, rel, src):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(src)


def test_builders_in_a_write_chain_read_nothing(tmp_path):
    r = tmp_path / "svc"
    _write(r, "app/models.py", "from django.db import models\nclass Log(models.Model): pass\n"
           "class Note(models.Model): pass\nclass Seat(models.Model): pass\n")
    _write(r, "app/views.py", "from django.http import JsonResponse\nfrom .models import Log, Note, Seat\n"
           "def bulk(request):\n    Log.objects.using('logs').bulk_create([Log()])\n    return JsonResponse({})\n"
           "def lock(request):\n    Seat.objects.select_for_update().filter(pk=1).update(taken=True)\n"
           "    return JsonResponse({})\n"
           "def pick(request):\n    qs = Note.objects.select_related('owner')\n    return JsonResponse({'n': len(qs)})\n")
    _write(r, "app/urls.py", "from django.urls import path\nfrom . import views\nurlpatterns = [\n"
           "    path('bulk/', views.bulk), path('lock/', views.lock), path('pick/', views.pick)]\n")
    eps = {e.route: {x.split(" @ ")[0].replace(" (via call)", "") for x in e.e3_db_tables.items}
           for e in analyze_repo(str(r))}
    assert "Log:write" in eps["bulk/"] and "Log:read" not in eps["bulk/"], eps["bulk/"]
    assert "Seat:write" in eps["lock/"], eps["lock/"]
    assert "Note:read" in eps["pick/"], eps["pick/"]          # a builder on its own: the queryset is read later
