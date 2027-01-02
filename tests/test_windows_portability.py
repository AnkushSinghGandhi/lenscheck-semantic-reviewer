import ntpath
import os
import subprocess
import sys
from types import SimpleNamespace

from lenscheck import gitutil
from lenscheck.engine import analyzer


def test_engine_paths_use_forward_slashes(monkeypatch):
    monkeypatch.setattr(analyzer.os, "sep", "\\")
    monkeypatch.setattr(analyzer.os.path, "relpath", ntpath.relpath)
    index = SimpleNamespace(root="C:\\r")
    assert analyzer._rel(index, "C:\\r\\app\\views.py") == "app/views.py"
    assert analyzer._rel(index, "") == ""


def test_git_toplevel_matches_realpath_on_windows(monkeypatch):
    monkeypatch.setattr(gitutil.os.path, "normpath", ntpath.normpath)
    monkeypatch.setattr(gitutil, "sh", lambda *a, **k: "C:/Users/ann/shop")
    assert gitutil.git_toplevel("x") == "C:\\Users\\ann\\shop"
    monkeypatch.setattr(gitutil, "sh", lambda *a, **k: "")
    assert gitutil.git_toplevel("x") == ""


def test_cli_prints_arrows_through_a_cp1252_pipe():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    code = (
        "import io, sys\n"
        "sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='cp1252')\n"
        "from lenscheck.cli import utf8_stdout\n"
        "utf8_stdout()\n"
        "print('→ 🔴')\n"
        "sys.stdout.flush()\n"
    )
    env = dict(os.environ, PYTHONPATH=root)
    r = subprocess.run([sys.executable, "-c", code], cwd=root, env=env, capture_output=True)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")
    out = r.stdout.decode("utf-8").replace("\r\n", "\n")
    assert out == "→ 🔴\n"


def test_config_path_reads_the_same_everywhere():
    assert analyzer.CONFIG_PATH == ".lenscheck/config.json"


def test_rel_paths_turn_back_into_native_index_keys(monkeypatch):
    monkeypatch.setattr(analyzer.os.path, "join", ntpath.join)
    index = SimpleNamespace(root="C:\\r\\svc")
    assert analyzer._abs(index, "app/http.py") == "C:\\r\\svc\\app\\http.py"


def test_a_windows_path_with_an_at_sign_stays_one_folder(monkeypatch):
    from lenscheck.server import jobs
    monkeypatch.setattr(jobs.os.path, "isabs", ntpath.isabs)
    monkeypatch.setattr(jobs.os.path, "isdir", lambda p: p == "C:\\r\\other@v2")
    assert jobs._repo_branch("C:\\r\\other@v2") == ("C:\\r\\other@v2", None)
    assert jobs._repo_branch("C:\\r\\shop@main") == ("C:\\r\\shop", "main")


def test_run_start_times_never_tie_on_a_coarse_clock(monkeypatch):
    from lenscheck.server import jobs
    monkeypatch.setattr(jobs.time, "time", lambda: 1_800_000_000.0)
    first, second = jobs._began(), jobs._began()
    assert second > first >= 1_800_000_000.0
