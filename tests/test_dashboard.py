"""lenscheck dashboard — the roll-up the dashboard page reads. Must be useful for ONE repo, not only many."""
import datetime
import json
import os
import shutil
import subprocess

import map_repo
import dashboard


def _write(root, rel, src):
    p = os.path.join(str(root), rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        f.write(src)


def _shop(root, with_view=True):
    """Two apps on one table: `orders` writes it over HTTP (open), `reports` reads it in a command."""
    _write(root, "settings.py", "INSTALLED_APPS = ['orders', 'reports']\n")
    _write(root, "orders/__init__.py", "")
    _write(root, "orders/models.py", "from django.db import models\nclass Order(models.Model):\n"
           "    email = models.EmailField()\n    class Meta:\n        db_table = 'orders'\n")
    _write(root, "reports/__init__.py", "")
    _write(root, "reports/management/commands/report.py",
           "from django.core.management.base import BaseCommand\nfrom orders.models import Order\n"
           "class Command(BaseCommand):\n    def handle(self, *a, **k):\n"
           "        print(Order.objects.filter(email='x').count())\n")
    if with_view:
        _write(root, "orders/views.py", "from .models import Order\ndef create(request):\n"
               "    Order.objects.create(email=request.POST['email'])\n")
        _write(root, "urls.py", "from django.urls import path\nfrom orders import views\n"
               "urlpatterns = [path('orders/', views.create)]\n")


def _billing(root):
    """A second service that only reads the same `orders` table."""
    _write(root, "settings.py", "INSTALLED_APPS = ['invoices']\n")
    _write(root, "invoices/models.py", "from django.db import models\nclass Order(models.Model):\n"
           "    class Meta:\n        db_table = 'orders'\n")
    _write(root, "invoices/management/commands/bill.py",
           "from django.core.management.base import BaseCommand\nfrom invoices.models import Order\n"
           "class Command(BaseCommand):\n    def handle(self, *a, **k):\n        print(list(Order.objects.all()))\n")


def _git(root, *args, when=None):
    env = dict(os.environ)
    if when:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = when
    return subprocess.run(["git", "-C", str(root), "-c", "user.email=a@b.c", "-c", "user.name=t", *args],
                          check=True, capture_output=True, text=True, env=env).stdout.strip()


def test_single_repo_groups_by_app_and_still_finds_shared_tables(tmp_path):
    shop = tmp_path / "shop"
    _shop(shop)
    out = tmp_path / "out"
    data = dashboard.refresh([str(shop)], str(out))

    on_disk = json.loads((out / "dashboard.json").read_text())
    assert on_disk == data and data["schema"] == 1 and data["unit"] == "app"
    assert data["totals"]["repos"] == 1 and data["totals"]["endpoints"] == 2
    assert data["totals"]["crit"] == 1 and data["totals"]["open_writes"] == 1

    repo = data["repos"][0]
    assert repo["name"] == "shop" and repo["error"] is None
    assert [r["route"] for r in repo["risky"]] == ["orders/"] and repo["risky"][0]["sev"] == "crit"
    assert {a["app"] for a in repo["apps"]} == {"orders", "reports"}
    orders_app = next(a for a in repo["apps"] if a["app"] == "orders")
    assert orders_app["open_writes"] == 1 and orders_app["pii_count"] == 0   # 1-repo cards need per-app numbers

    orders = next(t for t in data["tables"] if t["table"] == "orders")
    assert orders["units"] == ["orders", "reports"] and orders["writers"] == ["orders"]
    assert "reports" in orders["readers"] and orders["shared"] is True
    assert data["api_links"] == [] and data["task_links"] == []

    today = datetime.date.today().isoformat()
    assert [p["date"] for p in data["trend"]] == [today]
    assert (out / "snapshots" / f"{today}.json").exists()


def test_many_repos_switch_the_unit_to_repo(tmp_path):
    shop, billing = tmp_path / "shop", tmp_path / "billing"
    _shop(shop)
    _billing(billing)
    data = dashboard.refresh([str(shop), str(billing)], str(tmp_path / "out"), name="acme")

    assert data["unit"] == "repo" and data["name"] == "acme" and data["totals"]["repos"] == 2
    orders = next(t for t in data["tables"] if t["table"] == "orders")
    assert orders["units"] == ["billing", "shop"] and orders["writers"] == ["shop"]
    assert orders["kind"] == "producer_consumer" and orders["shared"] is True


def test_a_broken_repo_is_reported_not_fatal(tmp_path):
    shop = tmp_path / "shop"
    _shop(shop)
    data = dashboard.refresh([str(shop), str(tmp_path / "missing")], str(tmp_path / "out"))

    bad = next(r for r in data["repos"] if r["name"] == "missing")
    assert bad["error"] and data["totals"]["repos"] == 1 and data["unit"] == "app"
    assert dashboard.main(["refresh", str(tmp_path / "missing"), "--out", str(tmp_path / "o2")]) == 1


def test_flow_catalog_lists_every_entrypoint_and_saved_journeys(tmp_path):
    shop = tmp_path / "shop"
    _shop(shop)
    _write(shop, ".lenscheck/journeys/checkout.json",
           json.dumps({"title": "Checkout", "steps": [{"name": "buy", "entries": ["orders/"]}]}))
    data = dashboard.refresh([str(shop)], str(tmp_path / "out"))

    flows = {f["route"]: f for f in data["flows"]}
    assert flows["orders/"]["kind"] == "http" and flows["orders/"]["writes"] == ["orders"]
    assert flows["command:report"]["app"] == "reports" and flows["command:report"]["reads"] == ["orders"]
    assert all(f["repo"] == "shop" for f in data["flows"])
    assert [(j["repo"], j["name"], j["steps"]) for j in data["journeys"]] == [("shop", "checkout", 1)]


def test_a_failed_rerun_keeps_todays_trend_point(tmp_path):
    shop, out = tmp_path / "shop", str(tmp_path / "out")
    _shop(shop)
    dashboard.refresh([str(shop)], out)
    shutil.rmtree(shop)                            # e.g. the next cron run's clone failed
    data = dashboard.refresh([str(shop)], out)
    assert data["repos"][0]["error"] and data["trend"][-1]["repos"]["shop"]["crit"] == 1


def test_duplicate_repo_names_are_refused(tmp_path):
    a, b = tmp_path / "a" / "svc", tmp_path / "b" / "svc"
    _shop(a)
    _shop(b)
    assert dashboard.main(["refresh", str(a), str(b), "--out", str(tmp_path / "out")]) == 2


def test_confirmed_invariants_show_current_violations(tmp_path):
    shop = tmp_path / "shop"
    _shop(shop)
    _write(shop, ".lenscheck/invariants.json", json.dumps([{
        "id": "auth-before-write", "statement": "Authenticated access before any DB write",
        "severity": "critical", "baseline_exceptions": [], "confirmed": True}]))
    inv = dashboard.refresh([str(shop)], str(tmp_path / "out"))["repos"][0]["invariants"]

    assert inv["rules"] == 1 and inv["confirmed"] == 1
    assert any(f["kind"] == "STILL-VIOLATING" and f["count"] == 1 for f in inv["findings"])


def test_backfill_reads_git_history_once(tmp_path, monkeypatch):
    shop = tmp_path / "shop"
    _shop(shop, with_view=False)
    now = datetime.datetime.now()
    _git(shop, "init", "-q", "-b", "main")
    _git(shop, "add", "-A")
    _git(shop, "commit", "-qm", "base", when=(now - datetime.timedelta(days=20)).isoformat())
    old = _git(shop, "rev-parse", "HEAD")
    _shop(shop)                                    # the open write lands 2 days ago
    _git(shop, "add", "-A")
    _git(shop, "commit", "-qm", "view", when=(now - datetime.timedelta(days=2)).isoformat())
    out = tmp_path / "out"

    data = dashboard.refresh([str(shop)], str(out), backfill_weeks=2)
    week_ago = (datetime.date.today() - datetime.timedelta(days=7)).isoformat()
    point = next(p for p in data["trend"] if p["date"] == week_ago)
    assert point["repos"]["shop"]["commit"] == old and point["repos"]["shop"]["crit"] == 0
    assert data["trend"][-1]["repos"]["shop"]["crit"] == 1 and len(data["trend"]) == 3

    calls = []
    real = map_repo.build_map
    monkeypatch.setattr(map_repo, "build_map", lambda *a, **k: calls.append(k.get("ref")) or real(*a, **k))
    dashboard.refresh([str(shop)], str(out), backfill_weeks=2)
    assert [c for c in calls if c] == []           # past snapshots are cached on disk, never recomputed


RUN = {"title": "staging", "requests": 120,
       "rows": [{"endpoint": "POST /orders/", "reqs": 120, "p95_ms": 820.0,
                 "ms": {"queued": 400, "sql": 250, "off-cpu": 10, "cpu": 80, "gc": 90},
                 "q": 37, "n1": "N+1", "top_query": None, "calls": [], "connects": []}],
       "fixes": [{"kind": "N+1", "endpoint": "POST /orders/", "saved_ms": 200, "reqs": 120, "label": "saved",
                  "total_ms": 24000, "what": "37 queries per request", "fix": "select_related"}]}


def test_whyslow_runs_are_attached_to_their_repo(tmp_path):
    shop = tmp_path / "shop"
    _shop(shop)
    run, bad = tmp_path / "run.json", tmp_path / "bad.json"
    run.write_text(json.dumps(RUN))
    bad.write_text("{nope")
    data = dashboard.refresh([str(shop)], str(tmp_path / "out"), whyslow=[str(run), f"shop={bad}"])

    ok, broken = data["slow"]
    assert (ok["repo"], ok["file"], ok["title"], ok["requests"]) == ("shop", "run.json", "staging", 120)
    assert ok["rows"][0]["endpoint"] == "POST /orders/" and ok["fixes"][0]["fix"] == "select_related"
    assert broken["repo"] == "shop" and broken["file"] == "bad.json" and broken["error"]
    assert dashboard.refresh([str(shop)], str(tmp_path / "o2"))["slow"] == []


def test_whyslow_repo_must_be_named_when_there_are_many(tmp_path):
    shop, billing = tmp_path / "shop", tmp_path / "billing"
    _shop(shop)
    _billing(billing)
    run = tmp_path / "run.json"
    run.write_text(json.dumps(RUN))
    slow = dashboard.refresh([str(shop), str(billing)], str(tmp_path / "out"),
                             whyslow=[str(run), f"billing={run}", f"nope={run}"])["slow"]
    assert [s["repo"] for s in slow] == [None, "billing", "nope"]
    assert "error" not in slow[1] and "unknown repo" in slow[2]["error"]
