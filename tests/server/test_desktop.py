"""App-menu ownership, profile selection and saved workspace error handling."""
import json
import urllib.request
from pathlib import Path

import pytest

from lenscheck.server import desktop, serve, workspace
from test_local import _local, repo  # noqa: F401
from test_serve_dashboard import _get, stop  # noqa: F401
from test_jobs import _post, _settle


def test_launcher_avoids_unrelated_servers_and_reuses_its_own(tmp_path, stop, monkeypatch):
    ordinary, runner = _local(tmp_path, stop, "", local_owner=True)
    cfg = {"local_owner": True, "desktop": True, "jobs": runner, "mode": "local", "base_path": "", "token": ""}
    handler = serve.make_handler(cfg)
    port = ordinary.server_port
    directory = tmp_path / "lenscheck"
    directory.mkdir()
    (directory / "desktop.port").write_text(str(port))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setattr(desktop.shutil, "which", lambda exe: "/fake/chrome")
    windows = []
    def launch(args, check):
        assert "--window-size=1340,980" in args
        assert not {"--start-maximized", "--start-fullscreen", "--kiosk"}.intersection(args)
        target = next(a for a in args if a.startswith("--app="))
        windows.append(target)
        local = desktop._running(str(directory))
        assert local and target == "--app=" + local + "dashboard?app"
        assert local != f"http://127.0.0.1:{port}/"
        with urllib.request.urlopen(local + "api/config", timeout=2) as r:
            assert json.load(r)["profile"] == "desktop"
        if len(windows) == 1:
            desktop.launch(cfg, port, handler)
            assert desktop._running(str(directory)) == local
    monkeypatch.setattr(desktop.subprocess, "run", launch)
    desktop.launch(cfg, port, handler)
    assert len(windows) == 2 and windows[0] == windows[1]
    assert desktop._running(str(directory)) is None
    assert _get(ordinary, "/healthz")[0] == 200


def test_desktop_requires_a_loopback_local_owner(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))      # --desktop reads app.env: never the developer's own
    for cfg in ({"app": "dashboard", "jobs": object(), "local_owner": True},
                {"local_owner": False, "jobs": object()}, {"jobs": object(), "local_owner": True, "demo_only": True}):
        with pytest.raises(ValueError, match="loopback"):
            serve.make_handler(dict(cfg, desktop=True))
    with pytest.raises(SystemExit):
        serve.main(["--desktop", "--host", "0.0.0.0", "--no-open"])


def test_failed_workspace_read_never_overwrites_membership(tmp_path, stop):
    server, runner = _local(tmp_path, stop, "", local_owner=True, desktop=True)
    path = Path(workspace.path({"jobs": runner}))
    path.write_text("broken")
    assert _get(server, "/api/workspace")[0] == 409
    assert _post(server, "/api/workspace", {"action": "add", "repo": "https://example.com/repo"})[0] == 400
    assert path.read_text() == "broken"


def test_desktop_can_rescan_a_changed_worktree_immediately(tmp_path, stop, repo):
    server, runner = _local(tmp_path, stop, "", local_owner=True, desktop=True)
    body = {"kind": "audit", "repo": repo}
    for i in range(3):
        (Path(repo) / "NOTE.md").write_text(str(i))
        code, response = _post(server, "/api/jobs", body)
        assert code == 202
        job = response["jobs"][0]
        assert not job["note"] and _settle(runner, job["job"])["state"] == "done"
