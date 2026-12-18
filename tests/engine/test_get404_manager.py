"""`get_object_or_404(File.objects, pk=…)` and `get_object_or_404(Topic.active, …)` (a bare manager) read the model,
like `get_object_or_404(File, …)`; a non-manager attribute (`Thing.Meta`) is not a read."""
from lenscheck.engine import analyze_repo


def _write(root, rel, src):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(src)


def test_get_object_or_404_on_a_bare_manager(tmp_path):
    r = tmp_path / "svc"
    _write(r, "app/models.py", "from django.db import models\nclass ActiveManager(models.Manager): pass\n"
           "class File(models.Model): pass\nclass Topic(models.Model):\n    active = ActiveManager()\n")
    _write(r, "app/views.py", "from django.http import JsonResponse\nfrom django.shortcuts import get_object_or_404\n"
           "from .models import File, Topic\n"
           "def one(request, pk):\n    get_object_or_404(File.objects, pk=pk)\n    return JsonResponse({})\n"
           "def topic(request, slug):\n    get_object_or_404(Topic.active, slug=slug)\n    return JsonResponse({})\n"
           "def odd(request):\n    get_object_or_404(File.Meta, pk=1)\n    return JsonResponse({})\n")
    _write(r, "app/urls.py", "from django.urls import path\nfrom . import views\nurlpatterns = [\n"
           "    path('one/<pk>/', views.one), path('topic/<slug>/', views.topic), path('odd/', views.odd)]\n")
    eps = {e.route: {x.split(" @ ")[0].replace(" (via call)", "") for x in e.e3_db_tables.items}
           for e in analyze_repo(str(r))}
    assert "File:read" in eps["one/<pk>/"], eps["one/<pk>/"]
    assert "Topic:read" in eps["topic/<slug>/"], eps["topic/<slug>/"]
    assert "File:read" not in eps["odd/"], eps["odd/"]
