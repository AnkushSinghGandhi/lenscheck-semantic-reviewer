"""Exercise the local adapters without using real provider accounts."""
import json
import os
import sys
import threading

import pytest

from lenscheck.server import agents

ANSWER = {"notes": [{"text": "Check.", "refs": ["F1"]}]}


@pytest.mark.skipif(sys.platform == "win32", reason="runs shell-script stand-ins as executables")
@pytest.mark.parametrize("agent", ["claude", "codex", "gemini", "copilot", "custom"])
def test_agent_protocol(tmp_path, monkeypatch, agent):
    cmd = tmp_path / ("my " + agent)
    cmd.write_text('''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
name = Path(sys.argv[0]).name.split()[-1]
assert args[args.index("--model")+1] == "test/model:latest"
assert sys.stdin.read() == "Approved prompt"
assert "LENSCHECK_POLICY_TOKEN" not in os.environ
assert ("ANTHROPIC_API_KEY" in os.environ) == (name == "claude")
assert ("OPENAI_API_KEY" in os.environ) == (name == "codex")
assert not Path(".git").exists()
answer = {"notes": [{"text": "Check.", "refs": ["F1"]}]}
if name == "codex":
    assert args[0] == "exec" and args[-1] == "-"
    assert args[args.index("--sandbox")+1] == "read-only"
    assert "--ignore-user-config" in args and "--ephemeral" in args
    assert json.loads(Path(args[args.index("--output-schema")+1]).read_text())["required"] == ["notes"]
if name == "gemini":
    assert 'decision = "deny"' in Path(args[args.index("--policy")+1]).read_text()
    answer = {"response": "```json\\n" + json.dumps(answer) + "\\n```"}
if name == "copilot":
    assert "--silent" in args and "--deny-tool=*" in args and "--disable-builtin-mcps" in args
if name == "claude":
    answer = {"structured_output": answer}
if name == "custom":
    assert args == ["--model", "test/model:latest"]
print(json.dumps(answer))
''')
    cmd.chmod(0o700)
    for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "LENSCHECK_POLICY_TOKEN"):
        monkeypatch.setenv(key, "mock")
    monkeypatch.setenv("LENSCHECK_" + agent.upper(), str(cmd))
    assert agents.executable(agent) == str(cmd)
    assert agents.run(str(cmd), "Approved prompt", threading.Event(), agent, "test/model:latest") == ANSWER


@pytest.mark.skipif(sys.platform == "win32", reason="runs shell-script stand-ins as executables")
def test_connection_check_only_probes_local_wrapper(tmp_path, monkeypatch):
    cmd = tmp_path / "agent"
    cmd.write_text('#!/bin/sh\n[ "$1" = "--version" ] && [ -z "$(cat)" ] && echo version1\n')
    cmd.chmod(0o700)
    monkeypatch.setenv("LENSCHECK_CUSTOM", str(cmd))
    assert "responds locally" in agents.check("custom")["message"]
    monkeypatch.setenv("LENSCHECK_CUSTOM", "relative")
    assert agents.executable("custom") is None
    with pytest.raises(ValueError):
        agents.check("custom")


@pytest.mark.parametrize("body", [{"agent": "random"}, {"agent": []}, {"model": "--help"},
                                  {"model": "name extra"}, {"agent": "ollama", "model": "big:cloud"},
                                  {"agent": "ollama"}, {"model": 22}])
def test_no_arbitrary_flags_or_unknown_agents(body):
    with pytest.raises(ValueError):
        agents.selection(body)


def test_the_agent_name_on_a_command_line_is_the_allow_lists_own():
    sent = "".join(["cl", "aude"])                  # equal to a known name, but the request's own object
    assert agents.agent_id(sent) == "claude" and agents.agent_id(sent) is not sent
    assert agents.selection({"agent": sent})[0] is not sent


def test_ollama_checks_local_models_before_sending(monkeypatch):
    seen = []
    def local(endpoint, body=None, cancel=None):
        seen.append(endpoint)
        if endpoint == "tags":
            return {"models": [{"name": "small:1"}, {"name": "remote", "remote_host": "example.org"},
                               {"name": "large:cloud"}]}
        if endpoint == "show":
            return {"model": "small:1"}
        assert body == {"prompt": "Approved", "model": "small:1", "stream": False, "format": agents.SCHEMA}
        return {"response": json.dumps(ANSWER)}
    monkeypatch.setattr(agents, "_ollama", local)
    assert agents.check("ollama")["models"] == ["small:1"]
    with pytest.raises(ValueError):
        agents.run(agents.OLLAMA, "Approved", threading.Event(), "ollama", "remote")
    assert seen == ["tags", "tags"]
    assert agents.run(agents.OLLAMA, "Approved", threading.Event(), "ollama", "small:1") == ANSWER
    assert seen[-3:] == ["tags", "show", "generate"]


@pytest.mark.skipif(sys.platform == "win32", reason="runs shell-script stand-ins as executables")
def test_cancel_stops_waiting_for_cli(tmp_path):
    exe = tmp_path / "slow"
    exe.write_text("#!/bin/sh\nexec sleep 10\n")
    exe.chmod(0o700)
    cancel = threading.Event()
    timer = threading.Timer(0.25, cancel.set)
    timer.start()
    try:
        with pytest.raises(ValueError, match="stopped"):
            agents.run(os.fspath(exe), "Approved", cancel, "custom", "")
    finally:
        timer.cancel()
