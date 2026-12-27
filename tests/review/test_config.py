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


def test_money_words_match_whole_route_words_only():
    from types import SimpleNamespace
    from lenscheck.review.diff import _money

    ep = SimpleNamespace(money_word="")
    assert _money(ep, "api/orders/<id>/refund") == (True, "")
    assert _money(ep, "api/invoices/send") == (True, "")
    assert _money(ep, "api/payment/webhook") == (True, "")
    assert _money(ep, "api/reorder-widgets") == (False, "")
    assert _money(ep, "api/border-styles") == (False, "")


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
