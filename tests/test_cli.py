"""`lenscheck init`: writes the GitHub Action, never over an existing file, and --help only explains."""
import os

from lenscheck import cli


def test_init_help_only_explains_and_a_second_init_keeps_the_file(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert cli.cmd_init(["--help"]) == 0
    assert not os.path.exists(cli.WORKFLOW_PATH) and "--gate" in capsys.readouterr().out
    assert cli.cmd_init([]) == 0 and "fail_on: none" in open(cli.WORKFLOW_PATH).read()
    assert cli.cmd_init(["--gate"]) == 1 and "fail_on: none" in open(cli.WORKFLOW_PATH).read()
