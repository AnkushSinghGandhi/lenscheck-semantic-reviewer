"""Interprocedural DB-read tracing: a read reached through a pass-through delegator must be found
(recall), and a call to a nested closure must not bind to a same-named module function elsewhere
(precision). Regression for a same-name facade `Helper.load()` delegating to a module-level
`load()` that missed a table read."""

import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "extractor"))
from analyzer import analyze_repo, to_dict  # noqa: E402


def _models_read(root):
    for ep in analyze_repo(root):
        d = to_dict(ep)
        if "/thing" in (d.get("route") or ""):
            return {i.split(":read")[0].split(":write")[0] for i in (d.get("e3_db_tables") or {}).get("items", [])}
    return set()


def _thing_ep(root):
    for ep in analyze_repo(root):
        if "/thing" in (ep.route or ""):
            return ep
    return None


def _deep_chain_repo(hops_read):
    """A handler → l1 → l2 → … chain where hop i runs `hops_read[i]`. Returns the temp repo dir."""
    d = tempfile.mkdtemp()
    body = ["from fastapi import FastAPI", "app = FastAPI()", "@app.get('/thing')",
            "def handler():", "    return l0()"]
    for i, stmt in enumerate(hops_read):
        nxt = f"    return l{i+1}()" if i + 1 < len(hops_read) else "    return 1"
        body += [f"def l{i}():", f"    {stmt}", nxt]
    with open(os.path.join(d, "app.py"), "w") as f:
        f.write("\n".join(body) + "\n")
    return d


def test_adaptive_depth_reaches_deep_new_facts():
    """5 fact-bearing hops, each reading a DISTINCT model. The old flat depth-3 cap stopped at the
    third — findings-driven follow keeps descending while every hop still reveals something new."""
    root = _deep_chain_repo([f"Model{c}.objects.all()" for c in "ABCDE"])
    models = _models_read(root)
    assert {"ModelA", "ModelB", "ModelC", "ModelD", "ModelE"} <= models, models  # D,E are depth 4,5
    ep = _thing_ep(root)
    assert ep.follow_depth >= 5                    # observability: reports how deep data actually went
    assert ep.follow_stop == "dried_out"           # natural, complete stop (never hit a cap)


def test_adaptive_depth_dries_out_and_still_reports_the_fact():
    """A chain that keeps re-reading the SAME model teaches nothing new past hop 1 → the branch
    brakes (dried_out) instead of walking to the ceiling; the one real read is still reported."""
    root = _deep_chain_repo(["Same.objects.all()"] * 6)
    models = _models_read(root)
    assert "Same" in models
    assert _thing_ep(root).follow_stop == "dried_out"


def test_adaptive_depth_ceiling_is_labelled_not_silently_complete():
    """A genuinely-productive chain deeper than DEPTH_CEILING is cut at the cap and MUST report
    'ceiling' (possibly-incomplete) — never a silent 'dried_out' that would imply completeness."""
    root = _deep_chain_repo([f"M{i}.objects.all()" for i in range(12)])   # 12 distinct models
    ep = _thing_ep(root)
    from analyzer import DEPTH_CEILING
    assert ep.follow_stop == "ceiling"                 # honest blindspot, not a false 'complete'
    assert ep.follow_depth == DEPTH_CEILING            # reached the cap while still learning


def test_custom_manager_method_is_followed():
    """`Model.objects.<custom>()` resolves the model's Manager class and follows its body, so a
    write hidden in the manager method is surfaced — not just the fallback read at the call site."""
    d = tempfile.mkdtemp()
    with open(os.path.join(d, "app.py"), "w") as f:
        f.write("from fastapi import FastAPI\napp = FastAPI()\n"
                "@app.get('/thing')\ndef handler():\n    return Thing.objects.bulk_thing([])\n"
                "class ThingManager:\n"
                "    def bulk_thing(self, rows):\n        AuditRow.objects.create(x=1)\n"
                "class Thing:\n    objects = ThingManager()\n")
    assert "AuditRow" in _models_read(d)      # the write inside the manager body is found


def test_instance_variable_helper_method_is_followed():
    """`flow = mod.Helper(req); flow.run()` — a helper stored in a variable — is resolved to its class
    and followed into `Helper.run`, where controllers hide the real DB writes (a controller-heavy service)."""
    d = tempfile.mkdtemp()
    with open(os.path.join(d, "helpers.py"), "w") as f:
        f.write("class ProfileFlow:\n"
                "    def __init__(self, req):\n        pass\n"
                "    def run(self):\n        User.objects.filter(id=1).update(name='x')\n")   # write hidden here
    with open(os.path.join(d, "app.py"), "w") as f:
        f.write("from fastapi import FastAPI\napp = FastAPI()\nimport helpers\n"
                "@app.get('/thing')\ndef handler(req):\n"
                "    flow = helpers.ProfileFlow(req)\n"        # instance = module.Helper(...)
                "    return flow.run()\n"                      # instance.method() → must follow
                "class User:\n    pass\n")
    facts = [i.split(" @ ")[0] for i in _thing_ep(d).e3_db_tables.items]
    assert any(f.startswith("User:write") for f in facts), facts   # the helper's write is surfaced


def test_manager_method_self_create_is_a_write():
    """`Model.objects.<custom>()` follows the Manager, and `self.create()` inside it is a WRITE to the
    managed model (not the fallback read the call site would guess). No spurious read is emitted."""
    d = tempfile.mkdtemp()
    with open(os.path.join(d, "app.py"), "w") as f:
        f.write("from fastapi import FastAPI\napp = FastAPI()\n"
                "@app.get('/thing')\ndef handler():\n    return Thing.objects.bulk_thing([])\n"
                "class ThingManager:\n"
                "    def bulk_thing(self, rows):\n        self.create(x=1)\n"
                "class Thing:\n    objects = ThingManager()\n")
    ep = _thing_ep(d)
    facts = [i.split(" @ ")[0] for i in ep.e3_db_tables.items]
    assert any(f.startswith("Thing:write") for f in facts)       # self.create → managed model write
    assert not any(f.startswith("Thing:read") for f in facts)    # no spurious fallback read


def test_helper_param_binds_to_passed_model():
    """A helper `def f(model): model.objects.all()` called as `f(Widget)` resolves to Widget — the
    param is bound to the model passed at the call site, not left as an anonymous <instance>."""
    d = tempfile.mkdtemp()
    with open(os.path.join(d, "app.py"), "w") as f:
        f.write("from fastapi import FastAPI\napp = FastAPI()\n"
                "@app.get('/thing')\ndef handler():\n    return fetch_all(Widget)\n"
                "def fetch_all(model):\n    return list(model.objects.all())\n"
                "class Widget:\n    pass\n")
    models = _models_read(d)
    assert "Widget" in models                 # bound to the passed model
    assert "model" not in models               # never the literal param name


def test_adaptive_depth_terminates_on_recursion():
    """Mutual recursion (a→b→a) and self-recursion must not hang or double-count — the `followed`
    set stops a callee being re-entered. Both real reads are still found exactly once."""
    d = tempfile.mkdtemp()
    with open(os.path.join(d, "app.py"), "w") as f:
        f.write("from fastapi import FastAPI\napp = FastAPI()\n"
                "@app.get('/thing')\ndef handler():\n    return a()\n"
                "def a():\n    Ay.objects.all()\n    return b()\n"
                "def b():\n    Bee.objects.all()\n    return a()\n")   # b → a cycle
    models = _models_read(d)
    assert models == {"Ay", "Bee"}                     # both found, walk terminated (no hang)


def test_delegator_and_closure_collision():
    d = tempfile.mkdtemp()
    # handler → facade (pure delegator, no facts) → worker (reads ModelA) → deep (reads ModelB)
    with open(os.path.join(d, "app.py"), "w") as f:
        f.write(
            "from fastapi import FastAPI\n"
            "app = FastAPI()\n"
            "@app.get('/thing')\n"
            "def handler():\n"
            "    return facade()\n"
            "def facade():\n"                       # delegator — should be a *free* hop
            "    return worker()\n"
            "def worker():\n"
            "    ModelA.objects.filter(id=1)\n"      # recovered only if the delegator was free
            "    def resolve():\n"                   # a LOCAL closure named like the global below
            "        return 1\n"
            "    resolve()\n"                        # must NOT bind to other.resolve()
            "    return deep()\n"
            "def deep():\n"
            "    ModelB.objects.all()\n"
        )
    # a same-named global in another module that reads a table we must NOT attribute to /thing
    with open(os.path.join(d, "other.py"), "w") as f:
        f.write("def resolve():\n    ModelC.objects.all()\n")

    models = _models_read(d)
    assert "ModelA" in models, f"delegator hop lost the read: {models}"   # recall (A)
    assert "ModelB" in models, f"deep read lost: {models}"                # recall (A, depth)
    assert "ModelC" not in models, f"closure bound to global resolve(): {models}"  # precision (B)


def test_same_name_facade_is_followed():
    """A facade method `Helper.load()` that delegates to a module `load()` of the *same* name must
    still be followed — the root fn's own name is not 'local' (regression: cm-directory went empty)."""
    d = tempfile.mkdtemp()
    with open(os.path.join(d, "app.py"), "w") as f:
        f.write(
            "from fastapi import FastAPI\n"
            "app = FastAPI()\n"
            "@app.get('/thing')\n"
            "def handler():\n"
            "    return Helper.load()\n"
            "class Helper:\n"
            "    @staticmethod\n"
            "    def load():\n"
            "        return load()\n"                  # same-name delegation to the module fn below
            "def load():\n"
            "    ModelD.objects.all()\n"
        )
    models = _models_read(d)
    assert "ModelD" in models, f"same-name facade dropped: {models}"


def test_get_object_or_404_reads_real_model():
    """get_object_or_404(Model, …) is a genuine read (Django shortcut runs Model.objects.get)."""
    d = tempfile.mkdtemp()
    with open(os.path.join(d, "app.py"), "w") as f:
        f.write(
            "from fastapi import FastAPI\n"
            "app = FastAPI()\n"
            "@app.get('/thing')\n"
            "def handler(pk):\n"
            "    obj = get_object_or_404(RealModel, pk=pk)\n"
            "    return obj\n"
        )
    assert "RealModel" in _models_read(d)


def test_get_object_or_404_skips_local_model_alias():
    """A runtime model *alias* (`M = apps.get_model(...)` / `M = RealModel`) passed to
    get_object_or_404 must NOT be credited as a table literally named `M` — no such table exists.
    Regression for the `Alias` phantom found by the gain audit."""
    d = tempfile.mkdtemp()
    with open(os.path.join(d, "app.py"), "w") as f:
        f.write(
            "from fastapi import FastAPI\n"
            "app = FastAPI()\n"
            "@app.get('/thing')\n"
            "def handler(pk):\n"
            "    Alias = apps.get_model('app', 'Thing')\n"     # a Capitalized *variable*, not a model class
            "    obj = get_object_or_404(Alias, pk=pk)\n"
            "    return obj\n"
        )
    assert "Alias" not in _models_read(d), "credited a phantom table named after a local alias var"


def test_constructed_container_is_followed_into_getitem():
    """`return LazyRows(qs)`: a repo container whose reads run when something slices it later (Django's
    Paginator calls __getitem__). The read sits behind a function-local import, like cnext_cms's
    CampaignList → _fetch_live_lead_counts."""
    d = tempfile.mkdtemp()
    with open(os.path.join(d, "models.py"), "w") as f:
        f.write("class Lead:\n    pass\n")
    with open(os.path.join(d, "rows.py"), "w") as f:
        f.write("class LazyRows:\n"
                "    def __init__(self, qs):\n        self.qs = qs\n"
                "    def __getitem__(self, i):\n        return _counts()\n"
                "def _counts():\n"
                "    from models import Lead\n"                 # import inside the function body
                "    return Lead.objects.filter(status=1).count()\n")
    with open(os.path.join(d, "app.py"), "w") as f:
        f.write("from fastapi import FastAPI\napp = FastAPI()\nfrom rows import LazyRows\n"
                "@app.get('/thing')\ndef handler():\n    return LazyRows(1)\n")
    assert "Lead" in _models_read(d)


def test_a_bare_call_follows_the_imported_function_not_the_nearer_namesake(tmp_path):
    # two top-level `save_lead` defs: the view imports the one in helpers/, while views/ holds a nearer
    # namesake that writes another table. The imported one is what runs.
    (tmp_path / "app" / "views").mkdir(parents=True)
    (tmp_path / "app" / "helpers").mkdir()
    for d in ("app", "app/views", "app/helpers"):
        (tmp_path / d / "__init__.py").write_text("")
    (tmp_path / "app" / "models.py").write_text(
        "from django.db import models\nclass Lead(models.Model):\n    pass\nclass Audit(models.Model):\n    pass\n")
    (tmp_path / "app" / "helpers" / "submit.py").write_text(
        "from app.models import Lead\ndef save_lead(d):\n    Lead.objects.create(**d)\n")
    (tmp_path / "app" / "views" / "legacy.py").write_text(
        "from app.models import Audit\ndef save_lead(d):\n    Audit.objects.create(**d)\n")
    (tmp_path / "app" / "views" / "api.py").write_text(
        "from app.helpers.submit import save_lead\n"
        "def thing(request):\n    return save_lead(request.POST)\n")
    (tmp_path / "app" / "urls.py").write_text(
        "from django.urls import path\nfrom app.views.api import thing\nurlpatterns = [path('api/thing/', thing)]\n")
    facts = [i.split(" @ ")[0] for i in _thing_ep(str(tmp_path)).e3_db_tables.items]
    assert any(f.startswith("Lead:write") for f in facts), facts
