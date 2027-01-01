"""Exercise the public stdio transport against the same app as the CLI."""
import json
from pathlib import Path
import subprocess
import sys

import pytest

from lenscheck import cli, mcp

BLOG = Path(__file__).parent / "fixtures" / "blog"


def request(id_, method, **params):
    return json.dumps({"jsonrpc": "2.0", "id": id_, "method": method, "params": params})


def exchange(*lines):
    proc = subprocess.run([sys.executable, "-m", "lenscheck", "mcp", str(BLOG)],
                          input="\n".join(lines) + "\n", text=True, capture_output=True,
                          check=True, timeout=30)
    return [json.loads(line) for line in proc.stdout.splitlines()]


def test_stdio_tools():
    replies = exchange(
        request(0, "initialize", protocolVersion="2025-06-18"),
        '{"jsonrpc":"2.0","method":"notifications/initialized"}',
        request(1, "tools/list"),
        request(2, "tools/call", name="map", arguments={"risky": True, "app": "(root)"}),
        request(3, "tools/call", name="provenance", arguments={"table": "Order"}),
        request(4, "tools/call", name="flow", arguments={"query": "api/open-write"}),
    )
    assert [r["id"] for r in replies] == list(range(5))
    assert all(r["jsonrpc"] == "2.0" for r in replies)
    init, listing, mapped, provenance, flow = [r["result"] for r in replies]
    assert init["protocolVersion"] == "2025-06-18" and "tools" in init["capabilities"]
    schemas = {t["name"]: t["inputSchema"] for t in listing["tools"]}
    assert set(schemas) == {"map", "provenance", "flow"}
    assert schemas["flow"]["required"] == ["query"]
    for result in (mapped, provenance, flow):
        assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    report = mapped["structuredContent"]
    assert report["shown"] == 3
    assert report["apps"][0]["endpoints"][0]["loc"] == "views.py:33"
    tables = provenance["structuredContent"]["tables"]
    assert list(tables) == ["Order"]
    assert any(w["handler"] == "OpenWrite" and w["loc"] == "views.py:33" for w in tables["Order"]["written_by"])
    trace = flow["structuredContent"]
    assert trace["entry"]["handler"] == "OpenWrite"
    assert any(step["kind"] == "write" for step in trace["steps"])


def test_bad_requests_do_not_end_session():
    replies = exchange("{", request(1, "unknown"), request(2, "tools/call", name="flow"),
                       request(3, "tools/call", name="map", arguments={"risky": "false"}),
                       request(4, "tools/call", name="map", arguments={"repo": "elsewhere"}),
                       request(5, "tools/call", name="flow", arguments={"query": "missingxyz"}),
                       request("alive", "ping"))
    assert [r["error"]["code"] for r in replies[:5]] == [-32700, -32601, -32602, -32602, -32602]
    assert replies[5]["result"]["isError"]
    assert replies[6] == {"jsonrpc": "2.0", "id": "alive", "result": {}}


def test_local_analysis_skips_git_and_disk_cache(tmp_path, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("MCP must not run subprocesses")

    monkeypatch.setattr(subprocess, "Popen", unexpected)
    monkeypatch.setenv("LENSCHECK_INDEX_DIR", str(tmp_path))
    assert mcp._run(str(BLOG), "flow", {"query": "OpenWrite"})["entry"]["route"] == "api/open-write"
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("existing", [cli.AGENT_PATH, cli.WORKFLOW_PATH])
def test_agent_setup_checks_both_files_before_writing(tmp_path, monkeypatch, existing):
    monkeypatch.chdir(tmp_path)
    target = Path(existing)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("keep")
    assert cli.cmd_init(["--agent"]) == 1
    assert target.read_text() == "keep"
    assert not Path(cli.WORKFLOW_PATH if existing == cli.AGENT_PATH else cli.AGENT_PATH).exists()
    assert cli.cmd_init(["--agent", "--force", "--gate"]) == 0
    assert "fail_on: violation" in Path(cli.WORKFLOW_PATH).read_text(encoding="utf-8")
    config = json.loads(Path(cli.AGENT_PATH).read_text())
    assert config["mcpServers"]["lenscheck"] == {"command": "lenscheck", "args": ["mcp"]}
