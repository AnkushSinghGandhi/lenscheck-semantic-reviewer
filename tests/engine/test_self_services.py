"""A service object a class keeps on `self` is followed: `self.audit = AuditService()` in `__init__` (here in a repo
base class), or a class-level `repo = NOTE_REPO` (a module-level instance). A model kept on `self` is not a service."""
from lenscheck.engine import analyze_repo


def _write(root, rel, src):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(src)


def test_service_objects_kept_on_self_are_followed(tmp_path):
    r = tmp_path / "svc"
    _write(r, "app/models.py", "from django.db import models\nclass Audit(models.Model): pass\n"
           "class Note(models.Model): pass\n")
    _write(r, "app/services.py", "from .models import Audit, Note\n"
           "class AuditService:\n    def record(self):\n        Audit.objects.create()\n"
           "class NoteRepo:\n    def fetch(self):\n        return Note.objects.filter(pk=1).first()\n"
           "NOTE_REPO = NoteRepo()\n")
    _write(r, "app/views.py", "from rest_framework.views import APIView\n"
           "from .services import AuditService, NOTE_REPO\n"
           "class Base(APIView):\n    def __init__(self, **kw):\n        super().__init__(**kw)\n"
           "        self.audit = AuditService()\n"
           "class Things(Base):\n    repo = NOTE_REPO\n"
           "    def get(self, request):\n        self.audit.record()\n        self.repo.fetch()\n        return None\n")
    _write(r, "app/urls.py", "from django.urls import path\nfrom . import views\n"
           "urlpatterns = [path('things/', views.Things.as_view())]\n")
    eps = {e.route: {x.split(" @ ")[0].replace(" (via call)", "") for x in e.e3_db_tables.items}
           for e in analyze_repo(str(r))}
    assert {"Audit:write", "Note:read"} <= eps["things/"], eps["things/"]
