"""App-menu ownership, profile selection and saved workspace error handling."""
import json
import sys
import types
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



def _app(tmp_path, stop, monkeypatch, platform, renderer="edgechromium", **webview):
    """A desktop launcher on `platform` with a fake pywebview; returns (cfg, port, handler, data directory, fake).
    `renderer` is the engine pywebview's Windows backend picked."""
    ordinary, runner = _local(tmp_path, stop, "", local_owner=True)
    cfg = {"local_owner": True, "desktop": True, "jobs": runner, "mode": "local", "base_path": "", "token": ""}
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setattr(desktop.sys, "platform", platform)
    monkeypatch.setattr(desktop.shutil, "which", lambda exe: "/fake/chrome")
    fake = types.SimpleNamespace(settings={}, create_window=lambda *a, **k: None, start=lambda *a, **k: None)
    fake.__dict__.update(webview)
    monkeypatch.setitem(sys.modules, "webview", fake)
    monkeypatch.setitem(sys.modules, "webview.platforms", types.SimpleNamespace(
        winforms=types.SimpleNamespace(renderer=renderer)))
    return cfg, ordinary.server_port, serve.make_handler(cfg), tmp_path / "lenscheck", fake


def _no_browser(args, check):
    raise AssertionError("browser subprocess should not run")


def test_native_window_is_the_app_window_on_macos(tmp_path, stop, monkeypatch):
    windows, starts, local = [], [], []

    def start(*args, **kwargs):
        starts.append(kwargs)
        local.append(desktop._running(str(directory)))
        assert local[0]                                   # the server is up while the window is open
    cfg, port, handler, directory, fake = _app(tmp_path, stop, monkeypatch, "darwin", start=start,
                                               create_window=lambda *a, **k: windows.append((a, k)))
    monkeypatch.setattr(desktop.subprocess, "run", _no_browser)
    desktop.launch(cfg, port, handler)
    assert len(windows) == 1 and len(starts) == 1
    args, kwargs = windows[0]
    assert args[0] == "Lenscheck" and args[1].startswith(local[0]) and args[1].endswith("dashboard?app")
    assert kwargs["width"] == 1340 and kwargs["height"] == 980
    assert starts[0]["private_mode"] is False and starts[0]["storage_path"] == str(directory / "webview")
    assert fake.settings["ALLOW_DOWNLOADS"] is True
    assert desktop._running(str(directory)) is None       # closing the window stopped the server


def test_native_window_uses_webview2_on_windows(tmp_path, stop, monkeypatch):
    starts = []
    cfg, port, handler, directory, _ = _app(tmp_path, stop, monkeypatch, "win32", start=lambda *a, **k: starts.append(k))
    monkeypatch.setattr(desktop.subprocess, "run", _no_browser)
    desktop.launch(cfg, port, handler)
    assert len(starts) == 1
    assert desktop._running(str(directory)) is None


def test_windows_without_webview2_opens_a_browser_window(tmp_path, stop, monkeypatch, capsys):
    # pywebview falls back to IE11 instead of failing, so the launcher must check the engine itself
    starts, runs = [], []
    cfg, port, handler, directory, _ = _app(tmp_path, stop, monkeypatch, "win32", renderer="mshtml",
                                            start=lambda *a, **k: starts.append(k))
    monkeypatch.setattr(desktop.subprocess, "run", lambda args, check: runs.append(args))
    desktop.launch(cfg, port, handler)
    assert starts == [] and len(runs) == 1 and any(a.startswith("--app=") for a in runs[0])
    assert "WebView2 runtime is not installed" in capsys.readouterr().err
    assert desktop._running(str(directory)) is None


def test_native_window_failure_falls_back_to_the_browser(tmp_path, stop, monkeypatch, capsys):
    def start(*args, **kwargs):
        raise RuntimeError("no WebView2")
    cfg, port, handler, directory, _ = _app(tmp_path, stop, monkeypatch, "darwin", start=start)
    runs = []
    monkeypatch.setattr(desktop.subprocess, "run", lambda args, check: runs.append(args))
    desktop.launch(cfg, port, handler)
    assert len(runs) == 1 and any(a.startswith("--app=") for a in runs[0])
    assert "warning: the app window could not open" in capsys.readouterr().err
    assert desktop._running(str(directory)) is None


def test_linux_keeps_the_browser_window(tmp_path, stop, monkeypatch):
    opened = []
    cfg, port, handler, directory, _ = _app(tmp_path, stop, monkeypatch, "linux",
                                            create_window=lambda *a, **k: opened.append(a))
    runs = []
    monkeypatch.setattr(desktop.subprocess, "run", lambda args, check: runs.append(args))
    desktop.launch(cfg, port, handler)
    assert opened == [] and len(runs) == 1
    assert desktop._running(str(directory)) is None
