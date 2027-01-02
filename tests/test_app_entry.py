"""The frozen desktop entry point: it hands arguments to the CLI, a module or a code string."""
import importlib.util
import pathlib
import re
import runpy
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
ENTRY = ROOT / "packaging" / "app_entry.py"
WORKFLOW = ROOT / ".github" / "workflows" / "publish.yml"

DEFAULT = ["serve", "--desktop", "--host", "127.0.0.1", "--port", "8765"]


@pytest.fixture
def entry():
    spec = importlib.util.spec_from_file_location("app_entry", ENTRY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(autouse=True)
def keep_sys_argv(monkeypatch):
    monkeypatch.setattr(sys, "argv", list(sys.argv))


def test_no_arguments_start_the_desktop_app(entry, monkeypatch):
    seen = []
    monkeypatch.setattr("lenscheck.cli.main", lambda: seen.append(list(sys.argv)))
    entry.main([])
    assert seen == [["lenscheck", *DEFAULT]]


def test_cli_arguments_pass_through(entry, monkeypatch):
    seen = []
    monkeypatch.setattr("lenscheck.cli.main", lambda: seen.append(list(sys.argv)))
    entry.main(["--version"])
    entry.main(["-psn_0_123"])
    assert seen == [["lenscheck", "--version"], ["lenscheck", *DEFAULT]]


def test_a_job_runs_as_a_module(entry, monkeypatch):
    calls = []

    def fake_run_module(name, *args, **kwargs):
        calls.append((name, kwargs.get("run_name"), list(sys.argv)))

    monkeypatch.setattr(runpy, "run_module", fake_run_module)
    entry.main(["-m", "lenscheck.server.jobrun", "spec.json", "out.json"])
    assert calls == [
        ("lenscheck.server.jobrun", "__main__", ["lenscheck.server.jobrun", "spec.json", "out.json"])
    ]


def test_the_picker_fallback_runs_code(entry, tmp_path):
    path = tmp_path / "picker.txt"
    entry.main(["-I", "-c", f"open({str(path)!r},'w').write('ok')"])
    assert path.read_text() == "ok"


def test_the_workflow_builds_both_apps_and_pins_pyinstaller():
    text = WORKFLOW.read_text(encoding="utf-8")
    for needle in (
        "desktop-apps:",
        "macos-latest",
        "windows-latest",
        "--require-hashes -r .github/requirements-app.txt",
        "packaging/app_entry.py",
        "Lenscheck-latest-",
    ):
        assert needle in text, needle
    uses = [
        line.strip()
        for line in text.splitlines()
        if line.strip().startswith(("- uses:", "uses:"))
    ]
    assert uses
    for line in uses:
        assert re.search(r"uses:\s*\S+@[0-9a-f]{40}(\s+#.*)?$", line), line
