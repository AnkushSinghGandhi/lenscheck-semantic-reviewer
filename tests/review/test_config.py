"""The repo config (`.lenscheck/config.json`) in a PR review: the base's config reads both sides, a finding it lowers
says so (in every mode), and a PR that changes it is called out."""
import json
import subprocess

from lenscheck.review import diff as diff_pr
from lenscheck.review.diff import HIGH, MED

FILES = {
    "app/__init__.py": "",
    "app/models.py": "from django.db import models\nclass Item(models.Model):\n    pass\n",
    "app/perms.py": "class ApiKeyPermission:\n    def has_permission(self, request, view):\n"
                    "        return request.META.get('HTTP_X_KEY') == 'k'\n",
    "app/views.py": "from rest_framework.views import APIView\nfrom .models import Item\nfrom .perms import ApiKeyPermission\n"
                    "class ListView(APIView):\n    permission_classes = [ApiKeyPermission]\n"
                    "    def get(self, request):\n        return Item.objects.all()\n",
    "app/urls.py": "from django.urls import path\nfrom . import views\nurlpatterns = [path('list', views.ListView.as_view())]\n",
}
NEW_VIEW = ("class AddView(APIView):\n    permission_classes = [ApiKeyPermission]\n"
            "    def post(self, request):\n        Item.objects.create()\n")
NEW_URL = "urlpatterns = [path('list', views.ListView.as_view()), path('add', views.AddView.as_view())]\n"
LOGIN = json.dumps({"auth": {"ApiKeyPermission": "login"}})


def _git(repo, *a):
    return subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True, check=True).stdout.strip()


def _review(tmp_path, base_cfg, head_cfg, mode=None):
    r = tmp_path / "svc"
    for rel, src in dict(FILES, **({".lenscheck/config.json": base_cfg} if base_cfg else {})).items():
        (r / rel).parent.mkdir(parents=True, exist_ok=True)
        (r / rel).write_text(src)
    _git(r, "init", "-q"); _git(r, "add", "-A"); _git(r, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base")
    base = _git(r, "rev-parse", "HEAD")
    (r / "app/views.py").write_text(FILES["app/views.py"] + NEW_VIEW)
    (r / "app/urls.py").write_text(FILES["app/urls.py"].rsplit("urlpatterns", 1)[0] + NEW_URL)
    cfg = r / ".lenscheck/config.json"
    if head_cfg:
        cfg.parent.mkdir(exist_ok=True)
        cfg.write_text(head_cfg)
    elif cfg.exists():
        cfg.unlink()
    _git(r, "add", "-A"); _git(r, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "head")
    res = diff_pr.run_review(str(r), base=base, head=_git(r, "rev-parse", "HEAD"), mode=mode)
    new = next(c for c in res["changes"] if c["kind"] == "NEW ENDPOINT")
    return new, res["comment"]


def test_a_pr_cannot_change_the_config_it_is_reviewed_with(tmp_path):
    new, comment = _review(tmp_path, None, LOGIN)
    assert new["sev"] == HIGH and "app key" in new["why"], new["why"]      # the base had no config: still "verify"
    assert "This PR changes `.lenscheck/config.json`" in comment


def test_a_finding_the_config_lowers_says_so_even_in_quiet_mode(tmp_path):
    new, comment = _review(tmp_path, LOGIN, LOGIN, mode="quiet")
    assert new["sev"] == MED and new["why"].endswith("(its login is from your config: ApiKeyPermission)"), new["why"]
    assert "POST /add" in comment and "only because your Lenscheck config says so" in comment, comment
    assert "This PR changes" not in comment


def test_the_config_money_words_put_a_route_on_a_money_path(tmp_path):
    # `money_words` only raise: a logged-in read is 🟢 until the config calls its route a money path, and the why says
    # the config did it
    from lenscheck.engine import analyze_repo
    from lenscheck.review.diff import LOW, endpoint_risk
    files = {"app/models.py": FILES["app/models.py"],
             "app/views.py": "from rest_framework.views import APIView\nfrom rest_framework.permissions import "
                             "IsAuthenticated\nfrom .models import Item\nclass BalanceView(APIView):\n"
                             "    permission_classes = [IsAuthenticated]\n    def get(self, request):\n"
                             "        return Item.objects.all()\n",
             "app/urls.py": "from django.urls import path\nfrom . import views\n"
                            "urlpatterns = [path('wallet/balance', views.BalanceView.as_view())]\n"}

    def risk(cfg):
        root = tmp_path / str(len(list(tmp_path.iterdir())))
        for rel, src in dict(files, **({".lenscheck/config.json": json.dumps(cfg)} if cfg else {})).items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(src)
        return endpoint_risk(next(e for e in analyze_repo(str(root)) if e.route == "wallet/balance"))

    assert risk(None)[0] == LOW, risk(None)
    sev, why = risk({"money_words": ["Wallet"]})
    assert sev == HIGH and why.endswith("(wallet: a money word from your config)"), why

def test_new_external_call_on_invoice_route_uses_same_money_words(tmp_path):
    r = tmp_path / "inv"
    base_files = {
        "app/__init__.py": "",
        "app/models.py": FILES["app/models.py"],
        "app/views.py": (
            "from rest_framework.views import APIView\n"
            "from rest_framework.permissions import IsAuthenticated\n"
            "class SendInvoiceView(APIView):\n"
            "    permission_classes = [IsAuthenticated]\n"
            "    def post(self, request):\n"
            "        return None\n"
        ),
        "app/urls.py": (
            "from django.urls import path\n"
            "from . import views\n"
            "urlpatterns = [path('api/invoices/send', views.SendInvoiceView.as_view())]\n"
        ),
    }
    for rel, src in base_files.items():
        (r / rel).parent.mkdir(parents=True, exist_ok=True)
        (r / rel).write_text(src)
    _git(r, "init", "-q"); _git(r, "add", "-A")
    _git(r, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base")
    base = _git(r, "rev-parse", "HEAD")

    (r / "app/views.py").write_text(
        "import requests\n"
        "from rest_framework.views import APIView\n"
        "from rest_framework.permissions import IsAuthenticated\n"
        "class SendInvoiceView(APIView):\n"
        "    permission_classes = [IsAuthenticated]\n"
        "    def post(self, request):\n"
        "        return requests.post('https://billing.example.com/send')\n"
    )
    _git(r, "add", "-A")
    _git(r, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "head")
    res = diff_pr.run_review(str(r), base=base, head=_git(r, "rev-parse", "HEAD"))
    changed = next(c for c in res["changes"] if "api/invoices/send" in c["route"])
    assert changed["sev"] == HIGH, changed


def test_ignore_paths_keeps_a_file_out_and_lists_it(tmp_path):
    # a file Python cannot parse makes the scan incomplete, until the config names it; then it is listed as skipped
    from lenscheck.engine.analyzer import RepoIndex
    from lenscheck.repo.map import build_map
    root = tmp_path / "svc"
    for rel, src in dict(FILES, **{"app/helpers/solr copy.py": "def broken(:\n    pass\n"}).items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(src)
    assert RepoIndex(str(root)).skipped == ["app/helpers/solr copy.py"]
    (root / ".lenscheck").mkdir()
    for pats in (["* copy.py"], ["app/helpers"], ["./app/helpers/"]):       # a glob, a folder, a folder written loosely
        (root / ".lenscheck/config.json").write_text(json.dumps({"ignore_paths": pats}))
        index = RepoIndex(str(root))
        assert index.skipped == [] and index.ignored == {"app/helpers/solr copy.py"}, pats
    m = build_map(str(root))
    assert m["unread"] == [] and m["ignored"] == ["app/helpers/solr copy.py"]
    assert [r["route"] for a in m["apps"] for r in a["endpoints"]] == ["list"]


def test_ignore_paths_must_be_a_list_of_paths():
    import pytest
    from lenscheck.engine.analyzer import check_config
    for bad in ("legacy/*", [""], ["/"], [3]):
        with pytest.raises(ValueError, match="ignore_paths"):
            check_config({"ignore_paths": bad})


def _ignore_review(tmp_path, base_cfg, head_cfg, mode=None):
    r = tmp_path / "svc"
    for rel, src in dict(FILES, **({".lenscheck/config.json": base_cfg} if base_cfg else {})).items():
        (r / rel).parent.mkdir(parents=True, exist_ok=True)
        (r / rel).write_text(src)
    _git(r, "init", "-q"); _git(r, "add", "-A"); _git(r, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base")
    base = _git(r, "rev-parse", "HEAD")
    (r / "app/views.py").write_text(FILES["app/views.py"] + NEW_VIEW)
    (r / "app/urls.py").write_text(FILES["app/urls.py"].rsplit("urlpatterns", 1)[0] + NEW_URL)
    if head_cfg:
        (r / ".lenscheck").mkdir(exist_ok=True)
        (r / ".lenscheck/config.json").write_text(head_cfg)
    _git(r, "add", "-A"); _git(r, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "head")
    return diff_pr.run_review(str(r), base=base, head=_git(r, "rev-parse", "HEAD"), mode=mode)


def test_a_review_says_which_changed_files_the_base_config_skipped(tmp_path):
    # the route is in urls.py, which is read; its view is in a skipped file, so its login is unknown, and the why,
    # the comment (even quiet) and the report all say it is the config's doing
    skip = json.dumps({"ignore_paths": ["app/views.py"]})
    res = _ignore_review(tmp_path, skip, skip, mode="quiet")
    new = next(c for c in res["changes"] if c["kind"] == "NEW ENDPOINT")
    assert new["sev"] == MED and new["why"].endswith("its code is in app/views.py, which ignore_paths from your config "
                                                    "skips"), new["why"]
    assert "Skipped by `.lenscheck/config.json`:** 1 changed file matches its `ignore_paths`" in res["comment"]
    assert "New endpoint /add" in res["comment"] and "`app/views.py`" in res["report"]
    # nothing about the skipped file reads as safe: no green verdict, no "Nothing new on"
    assert res["review"]["verdict"]["headline"] == "🟡 Partial review · 1 changed file skipped by your config", res["review"]["verdict"]
    assert res["review"]["ignored"] == ["app/views.py"]
    assert "Nothing new on" not in res["comment"] and "Partial review" in res["report"]


def test_a_pr_cannot_skip_its_own_files(tmp_path):
    res = _ignore_review(tmp_path, None, json.dumps({"ignore_paths": ["app/views.py"]}))
    assert [c for c in res["changes"] if c["kind"] == "NEW ENDPOINT"], res["changes"]
    assert "Skipped by" not in res["comment"] and "This PR changes `.lenscheck/config.json`" in res["comment"]


def test_a_config_symlinked_out_of_the_repo_is_not_read(tmp_path, capsys):
    # a hosted server analyses other people's repos: their config must be a file of that repo, not a link to one outside
    from lenscheck.engine.analyzer import load_config
    outside, repo = tmp_path / "outside.json", tmp_path / "svc"
    outside.write_text(json.dumps({"money_words": ["wallet"]}))
    (repo / ".lenscheck").mkdir(parents=True)
    (repo / ".lenscheck/config.json").symlink_to(outside)
    assert load_config(str(repo)) == {} and "points outside the repository" in capsys.readouterr().err
    (repo / "shared.json").write_text(json.dumps({"money_words": ["wallet"]}))      # a link inside the repo is fine
    (repo / ".lenscheck/config.json").unlink()
    (repo / ".lenscheck/config.json").symlink_to(repo / "shared.json")
    assert load_config(str(repo))["money_words"] == ["wallet"]
