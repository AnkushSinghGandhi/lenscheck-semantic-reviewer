"""Files must be read and written as UTF-8, even where the system default is cp1252."""
import builtins
import io
import json
import subprocess
import sys
import json
import os

import pytest

from lenscheck.review import diff
from lenscheck.rules import invariants


@pytest.fixture
def cp1252(monkeypatch):
    """Make open() without an encoding behave as it does on Western-locale Windows."""
    real_open = io.open

    def fake_open(file, mode="r", buffering=-1, encoding=None, *args, **kwargs):
        if "b" not in mode and encoding in (None, "locale"):
            encoding = "cp1252"
        return real_open(file, mode, buffering, encoding, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", fake_open)
    monkeypatch.setattr(io, "open", fake_open)


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t",
                    "-c", "commit.gpgsign=false", *args], check=True, capture_output=True)


def test_review_files_are_utf8(tmp_path, monkeypatch, cp1252):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    for body in ("x = 1\n", "x = 2\n"):
        (repo / "app.py").write_text(body, encoding="utf-8")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "c")
    rules = tmp_path / "rules.json"
    # the UTF-8 bytes of "←" cannot be decoded as cp1252
    rules.write_text('[{"id": "x", "confirmed": false, "note": "←"}]', encoding="utf-8")
    out, js, sarif = tmp_path / "r.md", tmp_path / "r.json", tmp_path / "r.sarif"
    monkeypatch.setattr(sys, "argv", [
        "review", str(repo), "--base", "HEAD~1", "--head", "HEAD", "--invariants", str(rules),
        "--out", str(out), "--json", str(js), "--sarif", str(sarif)])

    diff.main()

    assert "→" in out.read_text(encoding="utf-8")
    json.loads(js.read_text(encoding="utf-8"))
    json.loads(sarif.read_text(encoding="utf-8"))


def test_invariants_files_are_utf8(tmp_path, monkeypatch, cp1252):
    monkeypatch.setattr(invariants, "discover", lambda repo, n: (["abc"], []))
    monkeypatch.setattr(invariants, "render", lambda shas, cands: "a → b")
    monkeypatch.setattr(invariants, "corpus", lambda cands: [{"note": "a → b"}])
    report, out = tmp_path / "report.md", tmp_path / "corpus.json"
    monkeypatch.setattr(sys, "argv", [
        "invariants", str(tmp_path), "--report", str(report), "--out", str(out)])
    monkeypatch.setattr(invariants, "ensure_local", lambda repo: repo)

    invariants.main()

    assert report.read_text(encoding="utf-8") == "a → b"
    assert json.loads(out.read_text(encoding="utf-8")) == [{"note": "a → b"}]


@pytest.mark.skipif(sys.version_info < (3, 10), reason="EncodingWarning needs Python 3.10+")
def test_review_opens_no_file_without_an_encoding(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    for body in ("x = 1\n", "x = 2\n"):
        (repo / "app.py").write_text(body, encoding="utf-8")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "c")
    rules = tmp_path / "rules.json"
    rules.write_text("[]", encoding="utf-8")

    run = subprocess.run(
        [sys.executable, "-X", "warn_default_encoding", "-W", "always::EncodingWarning",
         "-m", "lenscheck", "review", str(repo), "--base", "HEAD~1", "--head", "HEAD",
         "--invariants", str(rules), "--out", str(tmp_path / "r.md"),
         "--json", str(tmp_path / "r.json"), "--sarif", str(tmp_path / "r.sarif")],
        capture_output=True, encoding="utf-8", errors="replace",
        # print(report) to a pipe is a separate cp1252 problem; this does not affect open()
        env={**os.environ, "PYTHONIOENCODING": "utf-8"})

    assert run.returncode == 0, run.stderr
    lines = run.stderr.splitlines()
    # the line after each warning is the source that raised it; Git calls (text=True) are a separate question
    opens = [f"{line}\n{source}" for line, source in zip(lines, lines[1:])
             if "EncodingWarning" in line and "open(" in source and "Popen(" not in source]
    assert not opens, "\n".join(opens)
