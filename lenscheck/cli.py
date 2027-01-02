#!/usr/bin/env python3
"""
Lenscheck CLI Entrypoint
"""
import json
import os
import sys
from importlib import metadata

WORKFLOW_PATH = ".github/workflows/lenscheck.yml"
AGENT_PATH = ".mcp.json"

WORKFLOW_TEMPLATE = """\
# Added by `lenscheck init`. Reviews every PR and comments on it.
name: Lenscheck Semantic Review
on: pull_request
permissions:
  contents: read
  pull-requests: write     # to post the review comment
  issues: write            # to apply the lenscheck:* label
jobs:
  lenscheck:
    runs-on: ubuntu-latest
    steps:
      - uses: AnkushSinghGandhi/lenscheck-semantic-reviewer@v5
        with:
          fail_on: {fail_on}          # none = comment only · violation = block on a broken confirmed rule · crit = block on any 🔴
          mode: balanced          # strict = unknown login is 🔴 · balanced = 🟠 "verify" · quiet = only 🔴/🟠 in the comment
"""


def cmd_init(argv):
    """Drop a ready-to-run GitHub Action into the current repo — the one-command way to adopt.

    Writes .github/workflows/lenscheck.yml in advisory mode (comments, never blocks). Refuses to
    clobber an existing file unless --force; --gate starts it blocking on a confirmed-rule violation.
    --agent also writes .mcp.json for Claude Code. --force replaces entire files.
    """
    if "-h" in argv or "--help" in argv:        # explain only: never write a file for a help request
        print("usage: lenscheck init [--gate] [--agent] [--force]\n\n" + cmd_init.__doc__.strip())
        return 0
    force = "--force" in argv
    gate = "--gate" in argv
    fail_on = "violation" if gate else "none"
    path = WORKFLOW_PATH

    agent = "--agent" in argv
    for target in ([path, AGENT_PATH] if agent else [path]):
        if os.path.lexists(target) and not force:
            print(f"{target} already exists — re-run with --force to overwrite.")
            return 1

    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(WORKFLOW_TEMPLATE.format(fail_on=fail_on))

    mode = "gating (blocks on a confirmed-rule violation)" if gate else "advisory (comments, never blocks)"
    print(f"✓ wrote {path}  —  {mode}")
    if agent:
        config = {"mcpServers": {"lenscheck": {"command": "lenscheck", "args": ["mcp"]}}}
        with open(AGENT_PATH, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=2)
            f.write("\n")
        print(f"✓ wrote {AGENT_PATH} for Claude Code")
    print("\nNext:")
    files = f"{path} {AGENT_PATH}" if agent else path
    print(f"  1. commit it:   git add {files} && git commit -m 'add lenscheck'")
    print("  2. open a PR    — Lenscheck reviews it and comments automatically.")
    print("  3. (later) confirm your rules, then re-run `lenscheck init --gate` to block new violations.")
    return 0


def utf8_stdout():
    """Windows pipes default to the ANSI code page, which cannot print → or 🔴."""
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure") and \
                (stream.encoding or "").lower().replace("-", "") != "utf8":
            stream.reconfigure(encoding="utf-8", errors="replace")


def main():
    utf8_stdout()
    if len(sys.argv) > 1 and sys.argv[1] in ("--version", "-V"):
        try:
            version = metadata.version("lenscheck-semantic-reviewer")
        except metadata.PackageNotFoundError:
            version = "(unknown version)"
        print(f"lenscheck {version}")
        sys.exit(0)

    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print("Lenscheck Semantic Reviewer")
        print("\nUsage: lenscheck <command> [options]")
        print("  -V, --version  Show the installed version")
        print("\nCommands:")
        print("  init      Add the GitHub Action to this repo (one-command setup)")
        print("  mcp       Serve map, provenance and flow over stdio")
        print("  map       Map every endpoint in a repo, grouped by app, worst-first")
        print("  provenance  Table→endpoint code map + data-consistency rules")
        print("  crossrepo Shared DB tables across 2+ repos: who writes, who reads, cross-service calls")
        print("  flow      Ordered flow of one route/command/task: steps, conditions, tables")
        print("  review    Run a semantic review of a PR or commit range")
        print("  post      Post a review to a PR (sticky comment, inline comments, label)")
        print("  serve     Start the Lenscheck web UI")
        print("  invariants Discover baseline invariants from a repository's history")
        print("  digest    Org-wide leadership roll-up from the labels Lenscheck applies to PRs")
        print("  dashboard Every repo on one page: refresh | digest | poll | sync | worker | serve")
        print("  policy    Branch rules: validate | check (who reviews which PRs, how strict)")
        print("\nRun 'lenscheck <command> --help' for more information on a command.")
        sys.exit(0)

    command = sys.argv[1]
    # Remove the command from sys.argv so sub-parsers work correctly
    sys.argv.pop(1)

    if command == "init":
        sys.exit(cmd_init(sys.argv[1:]))
    elif command == "mcp":
        from lenscheck import mcp
        sys.exit(mcp.main())
    elif command == "map":
        from lenscheck.repo import map as map_repo
        map_repo.main()
    elif command == "provenance":
        from lenscheck.repo import provenance                          # local, key-free: runs the free extractor only
        sys.exit(provenance.main())
    elif command == "crossrepo":
        from lenscheck.repo import crossrepo                           # local, key-free: provenance across >1 repo
        if len(sys.argv) == 1:
            sys.argv.append("--help")
        sys.exit(crossrepo.main())
    elif command == "flow":
        from lenscheck.repo import flow
        if len(sys.argv) == 1:
            sys.argv.append("--help")
        sys.exit(flow.main())
    elif command == "review":
        from lenscheck.review import diff as diff_pr
        # No args → review the current repo's branch vs. its default branch (diff_pr resolves it).
        diff_pr.main()
    elif command == "post":
        from lenscheck.review import post as post_review
        if len(sys.argv) == 1:
            sys.argv.append("--help")
        post_review.main()
    elif command == "serve":
        from lenscheck.server import serve
        serve.main()
    elif command == "invariants":
        from lenscheck.rules import invariants
        if len(sys.argv) == 1:
            sys.argv.append("--help")
        invariants.main()
    elif command == "digest":
        from lenscheck.server import digest
        if len(sys.argv) == 1:
            sys.argv.append("--help")
        digest.main()
    elif command == "dashboard":
        from lenscheck.server import dashboard
        if len(sys.argv) == 1:
            sys.argv.append("--help")
        sys.exit(dashboard.main())
    elif command == "policy":
        from lenscheck.rules import policy
        if len(sys.argv) == 1:
            sys.argv.append("--help")
        sys.exit(policy.main())
    else:
        print(f"Unknown command: {command}")
        sys.exit(1)

if __name__ == "__main__":
    main()
