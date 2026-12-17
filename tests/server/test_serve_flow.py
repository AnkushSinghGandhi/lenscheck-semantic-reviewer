"""`lenscheck serve` Flow: the old /flow page opens the dashboard's Flow view, and /api/flow(/candidates) run as
saved jobs behind the same trust boundary as every endpoint (token, repo allowlist for every repo, no option-like
values, a journey named by its file name only, never a path). Real handler on an ephemeral port."""
import contextlib
import json
import subprocess
import threading
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from urllib.parse import urlencode

import pytest

from lenscheck.server import serve
from lenscheck.server.jobs import Jobs, Store
from test_jobs import _settle

APPS = "from django.apps import AppConfig\nclass AppCfg(AppConfig):\n    name = 'app'\n"


@contextlib.contextmanager
def _serve(tmp, **over):
    """`lenscheck serve` on this machine, as main() builds it: the dashboard with a local job runner."""
    cfg = {"repo": "", "invariants": "", "token": "", "allowed": [], "base_path": "", "preload": {},
           "demos": {}, "demo_dir": "", "local_owner": True}
    cfg.update(over)
    cfg["jobs"] = Jobs(Store(str(tmp / "results")), {"local": True, "clone_dir": None, "allowed_orgs": [],
                                                     "timeout": 300, "policy": None, "out": str(tmp)})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), serve.make_handler(cfg))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield httpd.server_address, cfg["jobs"]
    finally:
        httpd.shutdown()


def _req(addr, path):
    c = HTTPConnection(*addr, timeout=60)
    c.request("GET", path)
    r = c.getresponse()
    return r.status, r.read().decode("utf-8"), r.getheader("Location")


def _api(addr, path, **params):
    status, body, _ = _req(addr, path + "?" + urlencode(params))
    return status, json.loads(body or "{}")


def _flow(addr, jobs, **params):
    """A trace as the dashboard reads it: the saved result, once the job that computes it is done."""
    status, v = _api(addr, "/api/flow", **params)
    if status == 200 and v.get("job"):
        _settle(jobs, v["job"])
        status, v = _api(addr, "/api/flow", **params)
    return status, v


def _write(root, rel, src):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(src)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "allowed" / "svc"
    _write(root, "app/apps.py", APPS)
    _write(root, "app/models.py", "from django.db import models\n"
           "class Lead(models.Model):\n    v = models.IntegerField()\n    class Meta:\n        db_table = 'leads'\n")
    _write(root, "app/views.py", "from .models import Lead\n"
           "def lead_upload(request):\n    Lead.objects.create(v=1)\n"
           "def user_upload(request):\n    Lead.objects.filter(v=1).first()\n")
    _write(root, "app/urls.py", "from django.urls import path\nfrom . import views\n"
           "urlpatterns = [path('lead/upload/', views.lead_upload), path('user/upload/', views.user_upload)]\n")
    _write(root, ".flows/push.json", json.dumps({"name": "push", "title": "Push",
                                                 "steps": [{"name": "Upload", "entries": ["lead_upload"]},
                                                           {"name": "Check", "entries": ["user_upload"]}]}))
    for cmd in (["init", "-q"], ["add", "-A"], ["-c", "user.email=a@b", "-c", "user.name=t", "commit", "-qm", "init"]):
        subprocess.run(["git", "-C", str(root), *cmd], check=True, capture_output=True)
    (tmp_path / "outside").mkdir()
    return {"root": str(root), "allowed": str(tmp_path / "allowed"), "outside": str(tmp_path / "outside"),
            "tmp": tmp_path}


def test_the_old_flow_page_opens_the_dashboards_flow_view(repo, tmp_path):
    with _serve(tmp_path) as (addr, _):
        _, _, to = _req(addr, "/flow?" + urlencode({"repo": "/x/svc", "q": "lead_upload", "journey": "/x/svc/.flows/push.json",
                                                    "crossrepo": "/x/b", "explain": "1"}))
    assert to == "/dashboard#flow?repo=%2Fx%2Fsvc&q=lead_upload&journey=push.json&others=%2Fx%2Fb&explain=1"


def test_candidates_list_entrypoints_and_repo_journeys(repo, tmp_path):
    with _serve(tmp_path) as (addr, _):
        status, body = _api(addr, "/api/flow/candidates", repo=repo["root"])
    assert status == 200
    assert {"lead_upload", "user_upload"} <= {e["handler"] for e in body["entries"]}
    assert [(j["name"], j["file"]) for j in body["journeys"]] == [("push", "push.json")]


def test_flow_returns_page_data_and_ambiguity_then_pick(repo, tmp_path):
    with _serve(tmp_path) as (addr, jobs):
        status, v = _flow(addr, jobs, repo=repo["root"], q="lead_upload")
        body = v["data"]
        assert status == 200 and body["narrative_meta"]["source"] == "facts"
        assert {"flow", "story", "timeline", "sources", "narrative"} <= set(body)
        assert any(t["table"] == "leads" for t in body["timeline"])
        status, v = _flow(addr, jobs, repo=repo["root"], q="upload")
        assert v["data"]["ambiguous"] and len(v["data"]["ranked"]) >= 2           # choices, not a failure
        status, v = _flow(addr, jobs, repo=repo["root"], q="upload", pick="1")
        assert v["data"]["flow"]["entry"]["handler"] in {"lead_upload", "user_upload"}


def test_flow_runs_a_journey_by_its_file_name(repo, tmp_path):
    with _serve(tmp_path) as (addr, jobs):
        status, v = _flow(addr, jobs, repo=repo["root"], journey="push.json")
    assert status == 200 and [p["kind"] for p in v["data"]["story"]] == ["step", "step"]


def test_flow_trust_boundary(repo, tmp_path):
    root, outside = repo["root"], repo["outside"]
    with _serve(tmp_path / "a", allowed=[repo["allowed"]]) as (addr, _):
        assert _api(addr, "/api/flow", repo=outside, q="x")[0] == 400               # not a repo it may analyze
        assert _api(addr, "/api/flow/candidates", repo=outside)[0] == 400
        assert _api(addr, "/api/flow", repo=root, q="lead_upload", others=outside)[0] == 400
        assert _api(addr, "/api/flow", repo=root, journey=root + "/.flows/push.json")[0] == 400   # a path
        assert _api(addr, "/api/flow", repo=root, journey="views.py")[0] == 400
        assert _api(addr, "/api/flow", repo=root, q="lead_upload", others="-x")[0] == 400
        assert _api(addr, "/api/flow", repo=root)[0] == 400                          # neither q nor journey
    with _serve(tmp_path / "b", token="s3cret") as (addr, _):
        assert _api(addr, "/api/flow", repo=root, q="lead_upload")[0] == 401
        assert _api(addr, "/api/flow", repo=root, q="lead_upload", token="s3cret")[0] == 200


def test_one_view_on_two_urls_is_not_ambiguous(tmp_path):
    from lenscheck.repo import flow
    root = tmp_path / "svc"
    _write(root, "app/apps.py", APPS)
    _write(root, "app/models.py", "from django.db import models\nclass Lead(models.Model):\n    v = models.IntegerField()\n")
    _write(root, "app/views.py", "from .models import Lead\ndef target(request):\n    Lead.objects.create(v=1)\n")
    _write(root, "app/urls.py", "from django.urls import path\nfrom . import views\n"
           "urlpatterns = [path('a/<int:pk>/', views.target), path('b/<int:pk>/target/', views.target)]\n")
    assert flow.resolve(flow.candidates(str(root)), "target")["handler"] == "target"
