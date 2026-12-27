"""Injected models: a model that reaches `.objects` through an attribute, not its name. T0 — a class
attribute (`model = Job` + `self.model.objects`); T1 — a config object built with the model (a dataclass
`SPEC = QueueSpec(model=M)` or a service whose `__init__` stores it); T2 — that object passed on as an
argument. Bindings are made only on a fully static chain to a repo model, else the fact stays `<instance>`."""
from lenscheck.repo import provenance
from lenscheck.engine import analyze_repo


def _write(root, rel, src):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(src)


MODELS = ("from django.db import models\n"
          "class Job(models.Model):\n    class Meta:\n        db_table = 'jobs'\n"
          "class FreshQueue(models.Model):\n    class Meta:\n        db_table = 'fresh_q'\n"
          "class RetryQueue(models.Model):\n    class Meta:\n        db_table = 'retry_q'\n"
          "class NotAModel:\n    pass\n")


def _eps(tmp_path, files):
    r = tmp_path / "svc"
    _write(r, "app/models.py", MODELS)
    for rel, src in files.items():
        _write(r, rel, src)
    return {e.route: e for e in analyze_repo(str(r))}, str(r)


def _facts(ep):
    """{(model, kind)} with the via-call / location noise stripped."""
    return {tuple(i.split(" ")[0].split(":")[:2]) for i in ep.e3_db_tables.items}


URLS = "from django.urls import path\nfrom . import views\nurlpatterns = [path('jobs/', views.JobList.as_view())]\n"


def test_t0_class_attribute_model_on_the_view_and_its_base(tmp_path):
    eps, _ = _eps(tmp_path, {"app/urls.py": URLS, "app/views.py":
        "from django.views import View\nfrom . import models\nfrom .models import Job\n"
        "class Base(View):\n    model = Job\n"
        "class JobList(Base):\n"
        "    def get(self, request):\n        return list(self.model.objects.filter(active=1))\n"
        "    def post(self, request):\n        self.model.objects.filter(pk=1).update(active=0)\n"
        "        models.Job.objects.create(active=1)\n"})        # module-qualified model, also missed before
    assert _facts(eps["jobs/"]) == {("Job", "read"), ("Job", "write")}


ENGINE = ("from dataclasses import dataclass\nfrom typing import Any\n"
          "from django.core.management.base import BaseCommand\nfrom app.models import FreshQueue, RetryQueue\n"
          "@dataclass(frozen=True)\nclass QueueSpec:\n    label: str\n    model: Any\n"
          "    def pending(self):\n        return self.model.objects.filter(status=0)\n"
          "    def rows(self):\n        return list(self.pending())\n"
          "    def mark_done(self, row):\n        self.model.objects.filter(pk=row.pk).update(status=1)\n"
          "SPEC_FRESH = QueueSpec(label='fresh', model=FreshQueue)\n"
          "SPEC_RETRY = QueueSpec(label='retry', model=RetryQueue)\n"
          "def deliver(spec, row):\n    spec.mark_done(row)\n"
          "class BasePushCommand(BaseCommand):\n"
          "    def handle(self, *a, **k):\n        spec = self.spec\n"
          "        for row in spec.rows():\n            deliver(spec, row)\n"
          "        self.audit(spec)\n"
          "    def audit(self, spec):\n        spec.pending()\n")


def test_t1_t2_config_object_reads_and_writes_only_its_own_queue(tmp_path):
    eps, _ = _eps(tmp_path, {
        "app/engine.py": ENGINE,
        "app/management/commands/push_fresh.py":
            "from app.engine import BasePushCommand, SPEC_FRESH\nclass Command(BasePushCommand):\n    spec = SPEC_FRESH\n",
        "app/management/commands/push_retry.py":
            "from app.engine import BasePushCommand, SPEC_RETRY\nclass Command(BasePushCommand):\n    spec = SPEC_RETRY\n"})
    # T1 read (spec.rows → self.pending) + T2 write (deliver(spec, row) → spec.mark_done), per command
    assert _facts(eps["command:push_fresh"]) == {("FreshQueue", "read"), ("FreshQueue", "write")}
    assert _facts(eps["command:push_retry"]) == {("RetryQueue", "read"), ("RetryQueue", "write")}


def test_t1_service_storing_ctor_models_and_two_specs_in_one_walk(tmp_path):
    eps, _ = _eps(tmp_path, {"app/urls.py":
        "from django.urls import path\nfrom . import views\n"
        "urlpatterns = [path('svc/', views.svc_view), path('both/', views.both)]\n",
        "app/engine.py": ENGINE,
        "app/views.py":
        "from .models import Job\nfrom .engine import SPEC_FRESH, SPEC_RETRY, deliver\n"
        "class JobService:\n    def __init__(self, job_model):\n        self.Job = job_model\n"
        "    def close(self):\n        self.Job.objects.filter(pk=1).delete()\n"
        "def svc_view(request):\n    svc = JobService(Job)\n    svc.close()\n"
        "def both(request):\n    deliver(SPEC_FRESH, 1)\n    deliver(SPEC_RETRY, 2)\n"})
    assert _facts(eps["svc/"]) == {("Job", "write")}
    # the same helper reached with two different specs → both get analyzed (binding is in the follow key)
    assert _facts(eps["both/"]) == {("FreshQueue", "write"), ("RetryQueue", "write")}


def test_t2_through_a_repo_module_imported_absolutely(tmp_path):
    # `from app import engine` + `engine.deliver(spec, …)` — the real legacy path (`push_queue.deliver_row`)
    # was invisible: only relative `from . import mod` modules were followed.
    eps, _ = _eps(tmp_path, {"app/engine.py": ENGINE, "app/urls.py":
        "from django.urls import path\nfrom . import views\nurlpatterns = [path('push/', views.push)]\n",
        "app/views.py": "from app import engine\n"
                        "def push(request):\n    engine.deliver(engine.SPEC_RETRY, 1)\n"})
    assert _facts(eps["push/"]) == {("RetryQueue", "write")}


def test_no_static_chain_means_no_guess_and_unresolved_reads_are_surfaced(tmp_path):
    eps, root = _eps(tmp_path, {"app/urls.py":
        "from django.urls import path\nfrom . import views\nurlpatterns = [path('x/', views.X.as_view())]\n",
        "app/views.py":
        "from django.views import View\nfrom .models import NotAModel\n"
        "class X(View):\n    model = NotAModel\n"                    # not a model → never bound
        "    def get(self, request):\n        return self.model.objects.all()\n"})
    assert _facts(eps["x/"]) == {("<instance>", "read")}
    tables = provenance.build(root)["tables"]
    assert any(e["route"] == "x/" for e in tables["<unresolved>"]["read_by"])


SINKS = ("from .models import Job, FreshQueue\n"
         "class LeadSink:\n    def finish(self, lead):\n        Job.objects.filter(pk=lead).update(active=1)\n"
         "class OtherSink:\n    def finish(self, lead):\n        FreshQueue.objects.create(lead=lead)\n"
         "DEFAULT_SINK = LeadSink()\n")
ENGINE2 = ("from . import sinks\n"
           "def run_delivery(lead, sink=sinks.DEFAULT_SINK):\n    sink.finish(lead)\n"
           "def run_unknown(lead, sink=None):\n    sink.finish(lead)\n")


def _cmd(name, body):
    return {f"app/management/commands/{name}.py":
            "from django.core.management.base import BaseCommand\nfrom app import dispatch\n"
            f"class Command(BaseCommand):\n    def handle(self, *a, **k):\n        {body}\n"}


def test_service_object_from_a_param_default_and_a_function_alias_is_followed(tmp_path):
    # a real delivery worker: `handler = a if s else b; handler(log)` → run_delivery(log) whose `sink` defaults to a
    # module singleton → sink.finish() writes. Both hops used to drop the write silently.
    eps, _ = _eps(tmp_path, {"app/sinks.py": SINKS, "app/engine.py": ENGINE2, "app/dispatch.py":
        "from .engine import run_delivery, run_unknown\n"
        "def reprocess_api(log):\n    run_delivery(log)\n"
        "def reprocess_sheet(log):\n    return None\n"
        "def process_pending(s):\n    handler = reprocess_sheet if s else reprocess_api\n    handler(1)\n"
        "def unknown():\n    run_unknown(1)\n",
        **_cmd("retry", "dispatch.process_pending(False)"), **_cmd("unknown", "dispatch.unknown()")})
    assert _facts(eps["command:retry"]) == {("Job", "write")}
    assert _facts(eps["command:unknown"]) == set()      # `sink=None` + an unrelated `finish()`: nothing invented


def test_a_keyword_argument_at_the_call_site_beats_the_param_default(tmp_path):
    eps, _ = _eps(tmp_path, {"app/sinks.py": SINKS, "app/engine.py": ENGINE2, "app/dispatch.py":
        "from .engine import run_delivery\nfrom .sinks import OtherSink\n"
        "def by_ctor():\n    run_delivery(1, sink=OtherSink())\n"
        "def by_var():\n    s = OtherSink()\n    run_delivery(1, sink=s)\n",
        **_cmd("ctor", "dispatch.by_ctor()"), **_cmd("var", "dispatch.by_var()")})
    for cmd in ("command:ctor", "command:var"):
        assert _facts(eps[cmd]) == {("FreshQueue", "write")}, (cmd, _facts(eps[cmd]))


def test_a_positional_argument_carries_its_class_like_the_keyword_form(tmp_path):
    engine = ENGINE2 + ("def run_only(lead, sink=sinks.DEFAULT_SINK, /):\n    sink.finish(lead)\n"
                        "class Runner:\n"
                        "    def run(self, lead, sink=sinks.DEFAULT_SINK):\n        sink.finish(lead)\n"
                        "    @staticmethod\n"
                        "    def fixed(lead, sink=sinks.DEFAULT_SINK):\n        sink.finish(lead)\n")
    calls = {"ctor": "run_delivery(1, OtherSink())", "var": "s = OtherSink()\n    run_delivery(1, s)",
             "keyword": "run_delivery(1, sink=OtherSink())", "only": "run_only(1, OtherSink())",
             "method": "Runner().run(1, OtherSink())", "static": "Runner.fixed(1, OtherSink())"}
    files = {"app/sinks.py": SINKS, "app/engine.py": engine, "app/dispatch.py":
             "from .engine import Runner, run_delivery, run_only\nfrom .sinks import OtherSink\n"
             + "".join(f"def by_{name}():\n    {body}\n" for name, body in calls.items())}
    for name in calls:
        files.update(_cmd(name, f"dispatch.by_{name}()"))
    eps, _ = _eps(tmp_path, files)
    for name in calls:
        assert _facts(eps[f"command:{name}"]) == {("FreshQueue", "write")}, (name, _facts(eps[f"command:{name}"]))


def test_an_unknown_positional_argument_is_not_guessed_and_a_spread_shifts_nothing(tmp_path):
    eps, _ = _eps(tmp_path, {"app/sinks.py": SINKS, "app/engine.py": ENGINE2, "app/dispatch.py":
        "from .engine import run_delivery\nfrom .sinks import OtherSink\n"
        "def by_unknown(target):\n    lead, sink = target\n    run_delivery(lead, sink)\n"
        "def by_spread(leads):\n    run_delivery(*leads, OtherSink())\n",
        **_cmd("unk", "dispatch.by_unknown(None)"), **_cmd("spread", "dispatch.by_spread([])")})
    unk = eps["command:unk"]
    assert _facts(unk) == set() and "not followed: sink" in unk.e3_db_tables.note, unk.e3_db_tables
    # after `*leads` the position is unknown, so `OtherSink()` is not tied to a parameter
    assert _facts(eps["command:spread"]) == {("Job", "write")}


def test_an_unknown_argument_is_not_guessed_when_another_class_fits(tmp_path):
    # a real delivery worker: `lead, sink = build_target(...)` then `run_delivery(lead, sink=sink)`. The sink may be LeadSink or
    # OtherSink (both have finish()), so following the default would be a guess: say so instead. A caller that
    # omits `sink` really gets the default.
    files = {"app/engine.py": ENGINE2, "app/dispatch.py":
        "from .engine import run_delivery\n"
        "def by_unknown(target):\n    lead, sink = target\n    run_delivery(lead, sink=sink)\n"
        "def by_default():\n    run_delivery(1)\n",
        **_cmd("unk", "dispatch.by_unknown(None)"), **_cmd("dflt", "dispatch.by_default()")}
    eps, _ = _eps(tmp_path / "two", {"app/sinks.py": SINKS, **files})
    unk, dflt = eps["command:unk"], eps["command:dflt"]
    assert _facts(unk) == set() and _facts(dflt) == {("Job", "write")}
    assert "not followed: sink" in unk.e3_db_tables.note and "OtherSink" in unk.e3_db_tables.note, unk.e3_db_tables
    assert unk.e3_db_tables.status == "⚠"
    assert "not followed" not in dflt.e3_db_tables.note and "assumed" not in dflt.e3_db_tables.note
    # the default's class is the only one with finish(): keep its writes, flagged as assumed
    one = SINKS.replace("class OtherSink:\n    def finish(self, lead):\n        FreshQueue.objects.create(lead=lead)\n", "")
    eps, _ = _eps(tmp_path / "one", {"app/sinks.py": one, **files})
    unk = eps["command:unk"]
    assert _facts(unk) == {("Job", "write")}
    assert "assumed param default sink=sinks.DEFAULT_SINK" in unk.e3_db_tables.note, unk.e3_db_tables.note


def test_positional_dataclass_fields_bind_in_declaration_order(tmp_path):
    engine = ENGINE.replace("SPEC_FRESH = QueueSpec(label='fresh', model=FreshQueue)",
                            "SPEC_FRESH = QueueSpec('fresh', FreshQueue)")
    engine = engine.replace("SPEC_RETRY = QueueSpec(label='retry', model=RetryQueue)",
                            "SPEC_RETRY = QueueSpec('retry', model=RetryQueue)")
    eps, _ = _eps(tmp_path, {
        "app/engine.py": engine,
        "app/management/commands/push_fresh.py":
            "from app.engine import BasePushCommand, SPEC_FRESH\nclass Command(BasePushCommand):\n    spec = SPEC_FRESH\n",
        "app/management/commands/push_retry.py":
            "from app.engine import BasePushCommand, SPEC_RETRY\nclass Command(BasePushCommand):\n    spec = SPEC_RETRY\n"})
    assert _facts(eps["command:push_fresh"]) == {("FreshQueue", "read"), ("FreshQueue", "write")}
    assert _facts(eps["command:push_retry"]) == {("RetryQueue", "read"), ("RetryQueue", "write")}


def test_positional_dataclass_binding_does_not_guess_field_order(tmp_path):
    # Check the binding itself: the fallback receiver must not invent a table even when a
    # constructor takes a spread, uses special fields, or is not a dataclass.
    import ast
    from lenscheck.engine.analyzer import RepoIndex, _ctor_binding
    source = (
        "import dataclasses\nfrom dataclasses import dataclass, field, KW_ONLY\n"
        "from other_module import dataclass as custom\n"
        "from typing import ClassVar as CV\n"
        "@dataclass\nclass Plain:\n    model: type\n    label: str = ''\n"
        "@dataclass\nclass Special:\n    excluded: CV[type]\n    model: type\n"
        "@dataclass\nclass SkipField:\n    excluded: type = field(init=False)\n    model: type\n"
        "@dataclass\nclass Only:\n    _: KW_ONLY\n    model: type\n"
        "@dataclass(kw_only=True)\nclass AllKeywords:\n    model: type\n"
        "@dataclass\nclass Inherited(Plain):\n    other: type\n"
        "class Ordinary:\n    model: type\n"
        "@dataclasses.dataclass\nclass Qualified:\n    model: type\n"
        "@custom\nclass Custom:\n    model: type\n"
        "@other.dataclass\nclass Foreign:\n    model: type\n"
        "@dataclass(init=False)\nclass NoInit:\n    model: type\n"
    )
    _write(tmp_path, "app/models.py", MODELS)
    _write(tmp_path, "app/specs.py", source)
    index = RepoIndex(str(tmp_path))
    for expr, expected in [
        ("Plain(FreshQueue, 'x')", {"model": "FreshQueue"}),
        ("Plain(model=FreshQueue, label='x')", {"model": "FreshQueue"}),
        ("Plain(FreshQueue, label='x')", {"model": "FreshQueue"}),
        ("Qualified(FreshQueue)", {"model": "FreshQueue"}),
        ("Custom(FreshQueue)", {}),
        ("Foreign(FreshQueue)", {}),
        ("NoInit(FreshQueue)", {}),
        ("Plain(*args, FreshQueue)", {}),
        ("Special(FreshQueue)", {}),
        ("SkipField(FreshQueue)", {}),
        ("Only(FreshQueue)", {}),
        ("AllKeywords(FreshQueue)", {}),
        ("Inherited(FreshQueue, RetryQueue)", {}),
        ("Ordinary(FreshQueue)", {}),
    ]:
        binding = _ctor_binding(index, ast.parse(expr, mode="eval").body)
        assert binding[1] == expected, (expr, binding)
