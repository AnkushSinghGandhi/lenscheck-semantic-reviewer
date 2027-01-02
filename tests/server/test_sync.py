"""Monitored repos become real: `sync` clones / updates every repo in the settings' `monitor` list, `refresh`
and `poll` analyze those clones, and `worker` runs it all on a schedule. Remotes here are local bare repos."""
import json
import os
import subprocess

from lenscheck.server import dashboard
from test_dashboard import _billing, _shop

STARTER = {"version": 1, "default": {"runner": "actions", "rules": [{"base": "*", "fail_on": "none"}]}}


def _git(cwd, *a):
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.email=a@b", "-c", "user.name=t", *a],
                          check=True, capture_output=True, text=True).stdout.strip()


def _remote(base, slug, make):
    """A bare repo at <base>/<slug>.git with one commit; returns (worktree, bare)."""
    work = base / "_work" / slug
    make(work)
    _git(work, "init", "-q", "-b", "main")
    _git(work, "add", "-A")
    _git(work, "commit", "-qm", "init")
    bare = base / f"{slug}.git"
    bare.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "clone", "-q", "--bare", str(work), str(bare)], check=True, capture_output=True)
    return work, bare


def _base(remotes):
    return f"file://{remotes}/"


def _policy(path, monitor):
    path.write_text(json.dumps(dict(STARTER, monitor=monitor)))
    return f"file:{path}"


def test_sync_clones_each_monitored_repo_and_records_failures(tmp_path):
    remotes, clones, out = tmp_path / "remotes", tmp_path / "clones", tmp_path / "out"
    work, _ = _remote(remotes, "acme/shop", _shop)
    res = dashboard.sync(["acme/shop", "acme/missing", "bad slug", "evil/x"], str(clones), str(out),
                         base_url=_base(remotes), allowed_orgs=["acme"])

    shop = res["acme/shop"]
    assert shop["error"] is None and shop["commit"] == _git(work, "rev-parse", "HEAD") and shop["synced_at"]
    assert shop["path"] == str(clones / "acme" / "shop") and (clones / "acme" / "shop" / ".git").is_dir()
    assert res["acme/missing"]["error"]                               # recorded, never fatal
    assert "owner/name" in res["bad slug"]["error"]
    assert "allowed" in res["evil/x"]["error"] and not (clones / "evil").exists()
    assert json.loads((out / "sync.json").read_text()) == res


def test_sync_updates_an_existing_clone_to_the_remote_head(tmp_path):
    remotes, clones, out = tmp_path / "remotes", tmp_path / "clones", tmp_path / "out"
    work, bare = _remote(remotes, "acme/shop", _shop)
    dashboard.sync(["acme/shop"], str(clones), str(out), base_url=_base(remotes))
    (work / "NOTE.md").write_text("x")
    _git(work, "add", "-A")
    _git(work, "commit", "-qm", "two")
    _git(work, "push", "-q", str(bare), "main")
    res = dashboard.sync(["acme/shop"], str(clones), str(out), base_url=_base(remotes))
    assert res["acme/shop"]["commit"] == _git(work, "rev-parse", "HEAD")
    assert (clones / "acme" / "shop" / "NOTE.md").exists()


def test_the_token_reaches_git_only_through_the_environment(tmp_path):
    calls = []

    class R:
        returncode, stdout, stderr = 0, "abc123\n", ""

    def run(argv, **kw):
        calls.append((list(argv), dict(kw.get("env") or {})))
        if "clone" in argv:
            os.makedirs(os.path.join(argv[-1], ".git"), exist_ok=True)
        return R()
    dashboard.sync(["acme/shop"], str(tmp_path / "c"), str(tmp_path / "o"), token="s3cret", run=run)
    import base64
    basic = base64.b64encode(b"x-access-token:s3cret").decode()
    argv = " ".join(" ".join(a) for a, _ in calls)
    assert calls and "s3cret" not in argv and basic not in argv               # never in argv or a URL
    assert all(env.get("GIT_CONFIG_VALUE_0") == f"AUTHORIZATION: basic {basic}" for _, env in calls)


def test_refresh_analyzes_the_monitored_repos_and_drops_removed_ones(tmp_path, monkeypatch):
    remotes, clones, out = tmp_path / "remotes", tmp_path / "clones", tmp_path / "out"
    _remote(remotes, "acme/shop", _shop)
    _remote(remotes, "acme/billing", _billing)
    monkeypatch.setenv("LENSCHECK_GIT_BASE", _base(remotes))
    pol = tmp_path / "p.json"

    src = _policy(pol, ["acme/shop", "acme/billing", "acme/gone"])
    code = dashboard.main(["refresh", "--policy", src, "--clone-dir", str(clones), "--out", str(out),
                           "--name", "acme"])
    data = json.loads((out / "dashboard.json").read_text())
    names = {r["name"]: r for r in data["repos"]}
    assert data["name"] == "acme"                                             # error rows never rename the org
    assert code == 0 and data["unit"] == "repo"                               # one failing repo is reported, not fatal
    assert not names["shop"].get("error") and names["shop"]["sync"]["commit"]
    assert names["gone"]["error"].startswith("clone failed")                  # a red row in Settings

    _policy(pol, ["acme/shop"])                                               # billing removed from settings
    assert dashboard.main(["refresh", "--policy", src, "--clone-dir", str(clones), "--out", str(out)]) == 0
    assert [r["name"] for r in json.loads((out / "dashboard.json").read_text())["repos"]] == ["shop"]
    assert (clones / "acme" / "billing").is_dir()                             # the clone stays on disk


def test_monitored_specs_without_a_monitor_list_falls_back(tmp_path):
    pol = tmp_path / "p.json"
    pol.write_text(json.dumps(STARTER))
    specs, sync = dashboard.monitored_specs(f"file:{pol}", str(tmp_path / "c"), str(tmp_path / "o"))
    assert specs == [] and sync == {}


def test_worker_once_runs_sync_poll_refresh_and_survives_a_failing_step(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(dashboard, "monitored_specs",
                        lambda *a, **k: (calls.append("sync") or (["/x/shop"], {"acme/shop": {}})))

    def bad_poll(*a, **k):
        calls.append("poll")
        raise RuntimeError("github is down")
    monkeypatch.setattr(dashboard, "poll", bad_poll)
    monkeypatch.setattr(dashboard, "refresh",
                        lambda specs, out, **k: calls.append(("refresh", specs, k.get("backfill_weeks"),
                                                               k.get("policy"))) or {})
    out = tmp_path / "out"
    dashboard.worker("file:/p.json", str(tmp_path / "c"), str(out), once=True)
    assert calls == ["sync", "poll", ("refresh", ["/x/shop"], 12, "file:/p.json")]   # first run: 12 weeks of trend

    out.mkdir(exist_ok=True)
    (out / "dashboard.json").write_text("{}")
    calls.clear()
    dashboard.worker("file:/p.json", str(tmp_path / "c"), str(out), once=True)
    assert calls[-1][2] == 0                                                  # no backfill once data exists


def test_worker_once_exits_nonzero_when_a_step_failed(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "monitored_specs", lambda *a, **k: (["/x/shop"], {"acme/shop": {}}))
    monkeypatch.setattr(dashboard, "poll", lambda *a, **k: None)
    monkeypatch.setattr(dashboard, "refresh", lambda *a, **k: {})
    out = tmp_path / "out"
    assert dashboard.worker("file:/p.json", str(tmp_path / "c"), str(out), once=True) == 0   # clean run

    def bad_poll(*a, **k):
        raise RuntimeError("github is down")
    monkeypatch.setattr(dashboard, "poll", bad_poll)
    assert dashboard.worker("file:/p.json", str(tmp_path / "c"), str(out), once=True) == 1   # partial run


def test_the_cli_has_sync_and_worker(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(dashboard, "worker", lambda policy, clone_dir, out, **k: seen.update(
        policy=policy, clone_dir=clone_dir, out=out, **k) or 0)
    assert dashboard.main(["worker", "--once", "--policy", "file:/p.json", "--clone-dir", "/c", "--out", "/o",
                           "--name", "acme"]) == 0
    assert seen["policy"] == "file:/p.json" and seen["clone_dir"] == "/c" and seen["once"] is True
    assert seen["name"] == "acme"


def test_settings_show_each_repos_sync_status():
    here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    page = open(os.path.join(here, "lenscheck", "web", "dashboard.html"), encoding="utf-8").read()
    for s in ("r.sync", "synced ", "not synced yet"):
        assert s in page, s



def test_a_slug_that_walks_out_of_the_clone_dir_is_refused(tmp_path):
    calls = []

    class R:
        returncode, stdout, stderr = 0, "", ""

    def run(argv, **kw):
        calls.append(list(argv))
        return R()
    res = dashboard.sync(["acme/..", "../x", "./y", "acme/.github"], str(tmp_path / "c"), str(tmp_path / "o"),
                         run=run)
    for s in ("acme/..", "../x", "./y"):
        assert res[s]["error"] == "must be owner/name", s
    assert res["acme/.github"]["error"] is None                               # a real repo name stays valid
    assert sum(1 for a in calls if "clone" in a) == 1                         # only .github was attempted


def test_the_cli_never_overwrites_the_dashboard_with_nothing(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "dashboard.json").write_text('{"keep": true}')
    pol = tmp_path / "p.json"
    pol.write_text(json.dumps(STARTER))                                       # no monitor list
    args = ["--clone-dir", str(tmp_path / "c"), "--out", str(out)]
    assert dashboard.main(["refresh", "--policy", f"file:{pol}", *args]) == 1
    assert json.loads((out / "dashboard.json").read_text()) == {"keep": True}
    assert dashboard.main(["refresh", "--policy", f"file:{tmp_path}/nope.json", *args]) == 2   # unreadable: clean error
    assert json.loads((out / "dashboard.json").read_text()) == {"keep": True}
