"""Read-only MCP tools over newline-delimited JSON-RPC on stdio."""
import argparse
import json
import os
import sys
from importlib import metadata

from lenscheck.gitutil import is_url
from lenscheck.repo import flow, provenance
from lenscheck.repo.map import build_map

PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")


def _tool(name, description, properties, required=()):
    return {"name": name, "description": description,
            "inputSchema": {"type": "object", "properties": properties,
                            "required": list(required), "additionalProperties": False}}


TOOLS = [
    _tool("map", "List endpoints by app, worst first. Set risky for critical and high risk only.",
          {"risky": {"type": "boolean"}, "app": {"type": "string"}}),
    _tool("provenance", "Find readers and writers for all tables or one exact table name.",
          {"table": {"type": "string"}}),
    _tool("flow", "Trace the ordered steps of a route or handler by name.",
          {"query": {"type": "string"}}, ["query"]),
]


def _run(repo, name, args):
    if name == "map":
        return build_map(repo, **args)
    if name == "provenance":
        report = provenance.build(repo)
        if "table" not in args:
            return report
        table = args["table"]
        if table not in report["tables"]:
            raise LookupError(f"Unknown table: {table}")
        return {"tables": {table: report["tables"][table]}}

    return flow.build_flow(repo, query=args["query"], local_only=True)


def _call(repo, params):
    name, args = params.get("name"), params.get("arguments", {})
    tool = next((t for t in TOOLS if t["name"] == name), None)
    if not tool or not isinstance(args, dict):
        return _error(-32602, "Expected a known tool name and an arguments object")
    schema = tool["inputSchema"]
    props = schema["properties"]
    if args.keys() - props.keys() or set(schema["required"]) - args.keys():
        return _error(-32602, f"Unexpected or missing arguments for {name}")
    for key, value in args.items():
        kind = props[key]["type"]
        if not isinstance(value, bool if kind == "boolean" else str) or value == "":
            return _error(-32602, f"Invalid {key}, expected {kind}")

    try:
        data = _run(repo, name, args)
        return {"result": {"content": [{"type": "text", "text": json.dumps(data)}],
                           "structuredContent": data}}
    except flow.Ambiguous as exc:
        choices = [f"{c['route']} ({c['handler']})" for c in exc.ranked]
        message = "Try a more specific query: " + ", ".join(choices) if choices else "No matching route or handler"
    except (LookupError, ValueError, OSError) as exc:
        message = str(exc)
    return {"result": {"isError": True, "content": [{"type": "text", "text": message}]}}


def _error(code, message):
    return {"error": {"code": code, "message": message}}


def _dispatch(repo, method, params):
    if not isinstance(params, dict):
        return _error(-32602, "Expected a params object")
    if method == "initialize":
        try:
            version = metadata.version("lenscheck-semantic-reviewer")
        except metadata.PackageNotFoundError:
            version = "unknown"
        protocol = params.get("protocolVersion")
        return {"result": {"protocolVersion": protocol if protocol in PROTOCOLS else PROTOCOLS[0],
                           "capabilities": {"tools": {}},
                           "serverInfo": {"name": "lenscheck", "version": version}}}
    if method == "ping":
        return {"result": {}}
    if method == "tools/list":
        return {"result": {"tools": TOOLS}}
    if method == "tools/call":
        return _call(repo, params)
    return _error(-32601, "Method not found")


def serve(repo, lines, output):
    for line in lines:
        request_id = None
        try:
            msg = json.loads(line)
        except (ValueError, RecursionError):
            reply = _error(-32700, "Parse error")
        else:
            if (not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0"
                    or not isinstance(msg.get("method"), str)
                    or ("id" in msg and type(msg["id"]) not in (int, str))):
                reply = _error(-32600, "Invalid request")
            elif "id" not in msg:
                continue  # Notifications (including notifications/initialized) have no reply.
            else:
                request_id = msg["id"]
                try:
                    reply = _dispatch(repo, msg["method"], msg.get("params", {}))
                except Exception as exc:
                    print(f"lenscheck mcp: {exc}", file=sys.stderr)
                    reply = _error(-32603, "Internal error")
        print(json.dumps({"jsonrpc": "2.0", "id": request_id, **reply}), file=output, flush=True)


def main():
    parser = argparse.ArgumentParser(prog="lenscheck mcp", description=__doc__)
    parser.add_argument("repo", nargs="?", default=".", help="local repository directory")
    repo = parser.parse_args().repo
    if is_url(repo) or is_url(os.path.abspath(repo)) or not os.path.isdir(repo):
        parser.error("expected a local repository directory")
    serve(os.path.abspath(repo), sys.stdin.buffer, sys.stdout)
