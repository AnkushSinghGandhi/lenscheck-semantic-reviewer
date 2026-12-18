"""An in-process thread (`threading.Thread(target=fn)`) and a `transaction.on_commit(fn)` hook run in the request's
own process, so their body is the handler's work: cnext's LeadSquared push runs `requests.post` in a thread. A
Celery `.delay()` is not followed (a worker runs it)."""
from lenscheck.engine import analyze_repo


def _write(root, rel, src):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(src)


def test_thread_and_on_commit_targets_are_followed(tmp_path):
    r = tmp_path / "svc"
    _write(r, "app/models.py", "from django.db import models\nclass PushLog(models.Model): pass\n"
           "class Seen(models.Model): pass\n")
    _write(r, "app/push.py", "import threading\nimport requests\nfrom django.db import transaction\n"
           "from .models import PushLog, Seen\n"
           "def send(uid):\n    requests.post('https://api.example.com/lead')\n    PushLog.objects.create(uid=uid)\n"
           "def clear():\n    Seen.objects.filter(pk=1).delete()\n"
           "class Pusher:\n    def run(self, uid):\n        threading.Thread(target=self._go, args=(uid,)).start()\n"
           "    def _go(self, uid):\n        send(uid)\n"
           "def push(uid):\n    threading.Thread(target=send, args=(uid,)).start()\n"
           "    transaction.on_commit(clear)\n")
    _write(r, "app/views.py", "from django.http import JsonResponse\nfrom .push import push, Pusher\n"
           "def a(request):\n    push(1)\n    return JsonResponse({})\n"
           "def b(request):\n    Pusher().run(1)\n    return JsonResponse({})\n")
    _write(r, "app/urls.py", "from django.urls import path\nfrom . import views\n"
           "urlpatterns = [path('a/', views.a), path('b/', views.b)]\n")
    eps = {e.route: e for e in analyze_repo(str(r))}
    db = lambda e: {x.split(" @ ")[0].replace(" (via call)", "") for x in e.e3_db_tables.items}  # noqa: E731
    assert any(x.startswith("requests.post") for x in eps["a/"].e4_external.items), eps["a/"].e4_external.items
    assert {"PushLog:write", "Seen:write"} <= db(eps["a/"]), db(eps["a/"])
    assert "PushLog:write" in db(eps["b/"]), db(eps["b/"])          # target=self._go
