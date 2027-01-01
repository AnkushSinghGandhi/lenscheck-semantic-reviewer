"""Local explanation adapters. The browser selects an ID and model, never a command or URL."""
import http.client
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time

from lenscheck.repo import narrate

NAMES = {"claude": "Claude Code", "codex": "OpenAI Codex", "gemini": "Gemini CLI",
         "copilot": "GitHub Copilot CLI", "ollama": "Ollama", "custom": "Custom agent"}
AUTH = {
    "claude": ("CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY",
               "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"),
    "codex": ("CODEX_HOME", "OPENAI_API_KEY", "CODEX_API_KEY"),
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_CLOUD_PROJECT", "GOOGLE_APPLICATION_CREDENTIALS"),
    "copilot": ("COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN", "GH_CONFIG_DIR"),
    "custom": (),
}
SCHEMA = narrate._obj({"notes": narrate._arr(narrate._obj({"text": {"type": "string"},
                                                         "refs": narrate._arr({"type": "string"})}))})
STOPPED = "Explanation stopped. The original report is unchanged."
LIMIT = 131072
OLLAMA = "127.0.0.1:11434"


def agent_id(agent):
    # the allow-list's own string, not the request's: nothing a request sends reaches a command line
    known = next((name for name in NAMES if name == agent), None) if isinstance(agent, str) else None
    if known is None:
        raise ValueError("Choose a supported agent.")
    return known


def selection(body):
    agent = agent_id(body.get("agent", "claude"))
    model = body.get("model", "")
    if not isinstance(model, str) or model and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9./:+_-]{0,119}", model):
        raise ValueError("Enter a model name without spaces or command flags.")
    if agent == "ollama" and (not model or "cloud" in model.lower()):
        raise ValueError("Choose a downloaded local Ollama model.")
    return agent, model


def executable(agent):
    if agent == "ollama":
        return OLLAMA
    configured = os.environ.get("LENSCHECK_" + agent.upper())
    if configured:
        return shutil.which(configured) if os.path.isabs(configured) else None
    if agent == "custom":
        return None
    home = Path.home()
    found = shutil.which(agent)
    if found and os.path.isabs(found):
        return found
    candidates = [home / ".local/bin" / agent, home / ".npm-global/bin" / agent]
    candidates.extend(sorted(home.glob(".nvm/versions/node/*/bin/" + agent), reverse=True))
    if agent == "codex" and platform.system() == "Linux":
        suffix = platform.machine().replace("arm64", "aarch64")
        candidates.extend(sorted(home.glob(".vscode/extensions/openai.chatgpt-*/bin/linux-" + suffix + "/codex"),
                                 reverse=True))
    return next((str(path) for path in candidates if shutil.which(str(path))), None)


def catalog():
    return [{"id": key, "name": name, "path": executable(key),
             "setting": "" if key == "ollama" else "LENSCHECK_" + key.upper()} for key, name in NAMES.items()]


def _ollama(endpoint, body=None, cancel=None):
    # Fixed loopback destination. No environment proxy, redirects or model downloads.
    conn = http.client.HTTPConnection(OLLAMA, timeout=3)
    done = threading.Event()
    def interrupt(sock):
        while not done.wait(0.1):
            if cancel.is_set():
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                return
    try:
        conn.connect()
        if cancel is not None:
            conn.sock.settimeout(90)
            threading.Thread(target=interrupt, args=(conn.sock,), daemon=True).start()
            if cancel.is_set():
                raise ValueError(STOPPED)
        conn.request("GET" if body is None else "POST", "/api/" + endpoint,
                     None if body is None else json.dumps(body), {"Content-Type": "application/json"})
        with conn.getresponse() as response:
            data = response.read(LIMIT + 1)
            if response.status != 200 or len(data) > LIMIT:
                raise ValueError("Check the local Ollama server and model.")
            return json.loads(data)
    except (OSError, http.client.HTTPException, json.JSONDecodeError):
        raise ValueError(STOPPED if cancel and cancel.is_set() else "Cannot reach Ollama on " + OLLAMA + ".") from None
    finally:
        done.set()
        conn.close()


def models():
    result = _ollama("tags")
    if not isinstance(result, dict) or not isinstance(result.get("models"), list):
        raise ValueError("Ollama did not return a model list.")
    return [m["name"] for m in result["models"] if isinstance(m, dict) and isinstance(m.get("name"), str)
            and "cloud" not in m["name"].lower() and not m.get("remote_model") and not m.get("remote_host")]


def _command(agent, exe, cwd, model):
    if agent == "claude":
        cmd = [exe, "-p", "--safe-mode", "--restricted", "--strict-mcp-config", "--tools", "",
               "--disable-slash-commands", "--no-chrome", "--no-session-persistence", "--output-format", "json",
               "--json-schema", json.dumps(SCHEMA)]
    elif agent == "codex":
        schema = Path(cwd) / "schema.json"
        schema.write_text(json.dumps(SCHEMA), encoding="utf-8")
        cmd = [exe, "exec", "--ignore-user-config", "--skip-git-repo-check", "--ephemeral", "--sandbox",
               "read-only", "--web-search", "disabled", "--no-subagents", "--no-read-memories",
               "--disable", "shell_tool", "-c", "project_doc_max_bytes=0", "--output-schema", str(schema)]
    elif agent == "gemini":
        policy = Path(cwd) / "deny.toml"
        policy.write_text('[[rule]]\ntoolName = "*"\ndecision = "deny"\npriority = 999\n', encoding="utf-8")
        cmd = [exe, "--output-format", "json", "--policy", str(policy), "--extensions", "none",
               "--allowed-mcp-server-names", "none"]
    elif agent == "copilot":
        cmd = [exe, "--silent", "--no-auto-update", "--no-ask-user", "--no-custom-instructions",
               "--disable-builtin-mcps", "--available-tools=lenscheck_no_tools", "--deny-tool=*"]
    elif agent == "custom":
        cmd = [exe]
    else:
        raise ValueError("Unknown CLI.")
    if model:
        cmd.extend(["--model", model])
    if agent == "codex":
        cmd.append("-")
    return cmd


def _invoke(agent, cmd, cwd, prompt, cancel, timeout):
    keys = ("HOME", "PATH", "LANG", "HTTPS_PROXY", "NO_PROXY", "SSL_CERT_FILE", "XDG_CONFIG_HOME") + AUTH[agent]
    env = {k: os.environ[k] for k in keys if k in os.environ}
    # Node-based CLIs may be installed outside the desktop launcher's PATH.
    if agent in ("gemini", "copilot", "codex"):
        env["PATH"] = os.pathsep.join((os.path.dirname(cmd[0]), str(Path.home() / ".local/bin"),
                                      env.get("PATH", os.defpath)))
    if cancel.is_set():
        raise ValueError(STOPPED)
    with tempfile.TemporaryFile() as out, subprocess.Popen(
            cmd, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=out, stderr=subprocess.DEVNULL,
            start_new_session=True) as proc:
        deadline = time.monotonic() + timeout
        payload = prompt.encode("utf-8")
        while True:
            if cancel.is_set() or time.monotonic() > deadline or os.fstat(out.fileno()).st_size > LIMIT:
                try:
                    if os.name == "posix":
                        os.killpg(proc.pid, signal.SIGKILL)
                    else:
                        proc.kill()
                except ProcessLookupError:
                    pass
                raise ValueError(STOPPED)
            try:
                proc.communicate(payload, timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                payload = None
        if proc.returncode:
            raise ValueError(NAMES[agent] + " failed. Check the CLI version, model, login and usage limit.")
        out.seek(0)
        raw = out.read(LIMIT + 1)
        if len(raw) > LIMIT:
            raise ValueError("The agent response was too large.")
        return raw.decode("utf-8").strip()


def check(agent):
    if agent == "ollama":
        return {"models": models(), "message": "Local Ollama server reached."}
    exe = executable(agent)
    if not exe:
        raise ValueError("Set LENSCHECK_" + agent.upper() + " to an absolute executable path and restart.")
    with tempfile.TemporaryDirectory(prefix="lenscheck-check-") as cwd:
        args = ["exec"] if agent == "codex" else []
        args.append("--version" if agent == "custom" else "--help")
        help_text = _invoke(agent, [exe, *args], cwd, "", threading.Event(), 10)
        if agent != "custom":
            flags = [v.split("=")[0] for v in _command(agent, exe, cwd, "") if v.startswith("--")]
            if any(flag not in help_text for flag in flags):
                raise ValueError("This CLI version does not advertise all required controls. Check for updates.")
    return {"message": NAMES[agent] + " responds locally. Login and model access are checked on send."}


def run(exe, prompt, cancel, agent, model):
    if agent == "ollama":
        if model not in models():
            raise ValueError("Select a downloaded model from the local Ollama server.")
        info = _ollama("show", {"model": model})
        if not isinstance(info, dict) or not info or info.get("remote_model") or info.get("remote_host"):
            raise ValueError("Only local Ollama models are supported.")
        raw = _ollama("generate", {"model": model, "prompt": prompt, "stream": False, "format": SCHEMA},
                      cancel)["response"]
    else:
        with tempfile.TemporaryDirectory(prefix="lenscheck-assist-") as cwd:
            cmd = _command(agent, exe, cwd, model)
            raw = _invoke(agent, cmd, cwd, prompt, cancel, 90)
        if agent == "claude":
            return json.loads(raw)["structured_output"]
        if agent == "gemini":
            raw = json.loads(raw)["response"]
    if not isinstance(raw, str):
        raise TypeError
    fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", raw.strip(), re.S)
    return json.loads(fenced.group(1) if fenced else raw)
