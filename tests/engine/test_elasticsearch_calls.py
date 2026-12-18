"""Elasticsearch / OpenSearch calls are outside calls, recognised by their shape because the clients hide behind
cached factories (`self.es = get_es_client()`): `.search(index=…)`, `.indices.create(index=…)`, and `bulk(...)` from
elasticsearch.helpers. Not on an ORM chain (a model with a field named `index`), and not in a repo that imports no ES
library."""
from lenscheck.engine import analyze_repo


def _write(root, rel, src):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(src)


def _ext(r):
    return {e.route: e.e4_external.items for e in analyze_repo(str(r))}


def test_elasticsearch_calls_by_shape(tmp_path):
    r = tmp_path / "svc"
    _write(r, "app/models.py", "from django.db import models\nclass Slot(models.Model):\n    index = models.IntegerField()\n")
    _write(r, "app/conn.py", "from elasticsearch import Elasticsearch\n_C = None\n"
           "def get_es_client():\n    global _C\n    _C = _C or Elasticsearch('http://es:9200')\n    return _C\n")
    _write(r, "app/views.py", "from django.http import JsonResponse\nfrom elasticsearch.helpers import bulk\n"
           "from .conn import get_es_client\nfrom .models import Slot\n"
           "class Cutoffs:\n    def __init__(self):\n        self.es = get_es_client()\n"
           "    def rows(self):\n        return self.es.search(index='cutoffs', body={})\n"
           "    def build(self, actions):\n        self.es.indices.create(index='cutoffs_v2')\n        bulk(self.es, actions)\n"
           "def find(request):\n    Cutoffs().rows()\n    return JsonResponse({})\n"
           "def load(request):\n    Cutoffs().build([])\n    return JsonResponse({})\n"
           "def slot(request):\n    Slot.objects.get(index=1, id=2)\n    return JsonResponse({})\n")
    _write(r, "app/urls.py", "from django.urls import path\nfrom . import views\nurlpatterns = [\n"
           "    path('find/', views.find), path('load/', views.load), path('slot/', views.slot)]\n")
    ext = _ext(r)
    assert any(x.startswith("elasticsearch.search -> cutoffs") for x in ext["find/"]), ext["find/"]
    assert any(x.startswith("elasticsearch.create -> cutoffs_v2") for x in ext["load/"]), ext["load/"]
    assert any(x.startswith("elasticsearch.bulk") for x in ext["load/"]), ext["load/"]
    assert not ext["slot/"], ext["slot/"]                          # an ORM get with a field named index


def test_no_es_library_no_es_call(tmp_path):
    r = tmp_path / "svc"
    _write(r, "app/views.py", "from django.http import JsonResponse\nfrom .search import engine\n"
           "def find(request):\n    engine.search(index='posts', q='x')\n    return JsonResponse({})\n")
    _write(r, "app/search.py", "class Engine:\n    def search(self, index, q):\n        return []\nengine = Engine()\n")
    _write(r, "app/urls.py", "from django.urls import path\nfrom . import views\nurlpatterns = [path('find/', views.find)]\n")
    assert not _ext(r)["find/"]
