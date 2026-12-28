"""`lenscheck init`: writes the GitHub Action, never over an existing file, and --help only explains."""
import os
import sys
from importlib import metadata

import pytest

from lenscheck import cli


@pytest.mark.parametrize("flag", ["--version", "-V"])
@pytest.mark.parametrize("installed", [True, False])
def test_version(flag, installed, monkeypatch, capsys):
    def version(name):
        assert name == "lenscheck-semantic-reviewer"
        if not installed:
            raise metadata.PackageNotFoundError(name)
        return "1.2.3"

    monkeypatch.setattr(metadata, "version", version)
    monkeypatch.setattr(sys, "argv", ["lenscheck", flag])
    with pytest.raises(SystemExit) as exit_info:
        cli.main()
    assert exit_info.value.code == 0
    expected = "1.2.3" if installed else "(unknown version)"
    assert capsys.readouterr().out == f"lenscheck {expected}\n"


def test_init_help_only_explains_and_a_second_init_keeps_the_file(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert cli.cmd_init(["--help"]) == 0
    assert not os.path.exists(cli.WORKFLOW_PATH) and "--gate" in capsys.readouterr().out
    assert cli.cmd_init([]) == 0 and "fail_on: none" in open(cli.WORKFLOW_PATH).read()
    assert cli.cmd_init(["--gate"]) == 1 and "fail_on: none" in open(cli.WORKFLOW_PATH).read()
