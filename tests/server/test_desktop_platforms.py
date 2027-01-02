"""Native folder pickers, installed browsers and app.env on macOS and Windows."""
import os
import subprocess
import sys

import pytest

from lenscheck.server import desktop, picker


def _result(code, stdout=""):
    return subprocess.CompletedProcess(["cmd"], code, stdout=stdout)


def test_mac_picker_uses_osascript(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(picker.shutil, "which", lambda name: "/usr/bin/osascript" if name == "osascript" else None)
    cmd = picker.command()
    assert cmd[0] == "/usr/bin/osascript"
    assert "choose folder" in cmd[2]


def test_windows_picker_uses_powershell(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(picker.shutil, "which", lambda name: "C:\\PS\\powershell.exe" if name == "powershell" else None)
    cmd = picker.command()
    assert cmd[0] == "C:\\PS\\powershell.exe"
    assert "FolderBrowserDialog" in cmd[-1]


def test_picker_falls_back_to_tkinter(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(picker.shutil, "which", lambda name: None)
    monkeypatch.setattr(picker.importlib.util, "find_spec", lambda name: object())
    cmd = picker.command()
    assert cmd[0] == sys.executable


def test_windows_without_powershell_falls_back_to_tkinter(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(picker.shutil, "which", lambda name: None)
    monkeypatch.setattr(picker.importlib.util, "find_spec", lambda name: object())
    cmd = picker.command()
    assert cmd[0] == sys.executable


def test_choose_strips_a_trailing_separator_and_treats_osascript_cancel_as_empty(monkeypatch):
    outputs = iter([_result(0, "/Users/a/shop/\n"), _result(0, "/\n"), _result(1, "")])
    monkeypatch.setattr(picker.subprocess, "run", lambda *a, **k: next(outputs))
    assert picker.choose(["/usr/bin/osascript", "-e", "x"]) == "/Users/a/shop"
    assert picker.choose(["/usr/bin/osascript", "-e", "x"]) == "/"
    assert picker.choose(["/usr/bin/osascript", "-e", "x"]) == ""


@pytest.mark.skipif(sys.platform == "win32", reason="macOS paths use / ; os.path here is ntpath")
def test_browser_found_in_the_mac_applications_folder(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(desktop.shutil, "which", lambda name: None)
    target = "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"
    monkeypatch.setattr(desktop.os.path, "isfile", lambda path: path == target)
    assert desktop._browser() == target


def test_browser_found_in_windows_program_files(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(desktop.shutil, "which", lambda name: None)
    monkeypatch.setenv("PROGRAMFILES", "C:\\PF")
    monkeypatch.delenv("PROGRAMFILES(X86)", raising=False)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    target = os.path.join("C:\\PF", "Google\\Chrome\\Application\\chrome.exe")
    monkeypatch.setattr(desktop.os.path, "isfile", lambda path: path == target)
    assert desktop._browser() == target


def test_browser_prefers_path(monkeypatch):
    monkeypatch.setattr(desktop.shutil, "which",
                        lambda name: "/usr/bin/google-chrome" if name == "google-chrome" else None)
    assert desktop._browser() == "/usr/bin/google-chrome"


def test_browser_is_none_when_none_is_installed(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(desktop.shutil, "which", lambda name: None)
    assert desktop._browser() is None


def test_prepare_env_reads_app_env_without_overwriting(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("HOME", "/home/tester")
    for key in ("LENSCHECK_A", "LENSCHECK_B", "LENSCHECK_C", "9BAD"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("LENSCHECK_KEEP", "env")
    monkeypatch.delenv("LENSCHECK_POLICY", raising=False)
    conf = tmp_path / "lenscheck"
    conf.mkdir()
    (conf / "app.env").write_text(
        "# c\n\n"
        "export LENSCHECK_A=\"x y\"\n"
        "LENSCHECK_B='$HOME'\n"
        "LENSCHECK_C=$HOME/bin\n"
        "9BAD=1\n"
        "LENSCHECK_KEEP=file\n",
        encoding="utf-8")
    desktop.prepare_env()
    assert os.environ["LENSCHECK_A"] == "x y"
    assert os.environ["LENSCHECK_B"] == "$HOME"
    assert os.environ["LENSCHECK_C"] == "/home/tester/bin"
    assert "9BAD" not in os.environ
    assert os.environ["LENSCHECK_KEEP"] == "env"


def test_prepare_env_gets_the_gh_token_only_for_a_github_policy(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("LENSCHECK_POLICY_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setattr(desktop.shutil, "which", lambda name: "/usr/bin/gh" if name == "gh" else None)
    monkeypatch.setenv("LENSCHECK_POLICY", "github:o/r/p@main")
    calls = []
    def run(args, **kwargs):
        calls.append(args)
        return _result(0, "tok\n")
    monkeypatch.setattr(desktop.subprocess, "run", run)
    desktop.prepare_env()
    assert os.environ["GITHUB_TOKEN"] == "tok"
    assert calls == [["/usr/bin/gh", "auth", "token"]]

    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setenv("LENSCHECK_POLICY", "file:x")
    def never(*args, **kwargs):
        raise AssertionError("gh must not run for a file: policy")
    monkeypatch.setattr(desktop.subprocess, "run", never)
    desktop.prepare_env()
    assert "GITHUB_TOKEN" not in os.environ


def test_prepare_env_missing_file_is_fine(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("LENSCHECK_POLICY", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("LENSCHECK_POLICY_TOKEN", raising=False)
    before = dict(os.environ)
    desktop.prepare_env()
    assert dict(os.environ) == before
