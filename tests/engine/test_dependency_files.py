"""Record mode: each endpoint lists the files its analysis read, and the index has a fingerprint of the repo-wide facts.
A later scan may reuse an endpoint only if none of those files changed and the fingerprint is the same, so a file
missing from the list could hide a real finding."""
import json

from lenscheck.engine import analyze_repo, to_dict
from lenscheck.engine.analyzer import RepoIndex

FILES = {
    "settings.py": "INSTALLED_APPS = ['shop']\n",
    "shop/__init__.py": "",
    "shop/models.py": "from django.db import models\nclass Order(models.Model):\n    email = models.EmailField()\n"
                      "class Refund(models.Model):\n    amount = models.IntegerField()\n",
    "shop/helpers.py": "from .models import Order\ndef record(email):\n    Order.objects.create(email=email)\n",
    "shop/base.py": "from django.views import View\nfrom .models import Refund\nclass BaseRefund(View):\n"
                    "    def post(self, request):\n        Refund.objects.create(amount=1)\n",
    "shop/views.py": "from .helpers import record\nfrom .base import BaseRefund\ndef create(request):\n"
                     "    record(request.POST['email'])\ndef ping(request):\n    return None\ndef again(request):\n"
                     "    record('x')\nclass RefundView(BaseRefund):\n    pass\n",
    "shop/unrelated.py": "def nothing():\n    return 1\n",
    "urls.py": "from django.urls import path\nfrom shop import views\nurlpatterns = [path('create/', views.create), "
               "path('ping/', views.ping), path('again/', views.again), path('refund/', views.RefundView.as_view())]\n",
}


def _repo(tmp_path, **changes):
    for rel, src in {**FILES, **changes}.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(src)
    return str(tmp_path)


def _dump(eps):
    return sorted(json.dumps(to_dict(e), sort_keys=True, default=str) for e in eps)


def test_each_endpoint_lists_the_files_its_analysis_read(tmp_path):
    root = _repo(tmp_path)
    eps = {e.route: e for e in analyze_repo(root, index=RepoIndex(root, record=True))}
    deps = {r: set(e.lc_deps) for r, e in eps.items()}
    assert {"shop/views.py", "shop/helpers.py", "urls.py"} <= deps["create/"]
    assert "shop/helpers.py" in deps["again/"]                 # the second caller of the same helper too
    assert "shop/base.py" in deps["refund/"]                   # a base class in another file
    assert "shop/helpers.py" not in deps["ping/"] and "shop/base.py" not in deps["ping/"]
    assert all("shop/unrelated.py" not in d for d in deps.values())
    assert all(isinstance(e.lc_deps, list) and e.lc_deps == sorted(e.lc_deps) for e in eps.values())


def test_record_mode_gives_the_same_endpoints_and_memos_never_change_them(tmp_path):
    root = _repo(tmp_path)
    plain = _dump(analyze_repo(root))
    assert _dump(analyze_repo(root, index=RepoIndex(root, record=True))) == plain
    index = RepoIndex(root)
    assert _dump(analyze_repo(root, index=index)) == plain
    assert _dump(analyze_repo(root, index=index)) == plain     # every memo already filled
    assert not hasattr(analyze_repo(root)[0], "lc_deps")         # off by default


def test_the_fingerprint_moves_with_repo_wide_facts_only(tmp_path):
    def fp(path, **changes):
        root = _repo(path, **changes)
        index = RepoIndex(root, record=True)
        analyze_repo(root, index=index)
        return index.fingerprint()
    base = fp(tmp_path / "a")
    assert fp(tmp_path / "b") == base
    assert fp(tmp_path / "c", **{"shop/helpers.py": FILES["shop/helpers.py"].replace("email=email", "email='y'")}) == base
    assert fp(tmp_path / "d", **{"shop/unrelated.py": FILES["shop/unrelated.py"] + "class Extra:\n    pass\n"}) != base
    assert fp(tmp_path / "e", **{".lenscheck/config.json": json.dumps({"pii_fields": ["nickname"]})}) != base
    assert fp(tmp_path / "f", **{"shop/models.py": FILES["shop/models.py"] + "    class Meta:\n        db_table = 'refunds'\n"}) != base
    # pyproject moves where absolute imports resolve, so reuse must not trust the old answers
    pyproject = "[tool.setuptools.packages.find]\nwhere = ['lib']\n"
    assert fp(tmp_path / "g", **{"lib/__init__.py": ""}) != fp(tmp_path / "h", **{"lib/__init__.py": "", "pyproject.toml": pyproject})
