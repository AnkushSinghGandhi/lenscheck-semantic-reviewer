"""The Java frontend's Python side (experimental, ROADMAP step 1): Spring Boot endpoints from `java/` (a JVM process
running JavaParser + its Symbol Solver), walked and scored by the shared engine like Python's own.

    LENSCHECK_EXPERIMENTAL=java lenscheck map <repo>

The process answers one JSON request per line: `roots` (routes, verbs, handler, auth) and `frame` (one method's facts
and the repo methods it calls). It is started once per analysis and stopped at the end. Without the flag, a Java 17
or the jar, a repo gets no Java endpoints and one stderr note says why; a Python analysis never changes.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading

from lenscheck.engine.ir import OPEN_ITEM, UNKNOWN, VERIFIED, Edge, Fact, Frame, Target
from lenscheck.engine.walk import walk_endpoint

BUILD_FILES = ("pom.xml", "build.gradle", "build.gradle.kts")
TIMEOUT = 120                   # seconds per request; the first `roots` parses the whole repo


def enabled():
    return "java" in {x.strip() for x in os.environ.get("LENSCHECK_EXPERIMENTAL", "").split(",")}


def _jar():
    here = os.path.dirname(os.path.abspath(__file__))
    for p in (os.environ.get("LENSCHECK_JAVA_JAR"),
              os.path.join(here, "..", "java", "lenscheck-java.jar"),                 # shipped with the package
              os.path.join(here, "..", "..", "java", "target", "lenscheck-java.jar")):  # a source checkout's build
        if p and os.path.isfile(p):
            return os.path.abspath(p)
    return None


def _java():
    """A `java` of version 17 or newer: LENSCHECK_JAVA, JAVA_HOME, then PATH. None if there is none."""
    home = os.environ.get("JAVA_HOME")
    for cand in (os.environ.get("LENSCHECK_JAVA"), home and os.path.join(home, "bin", "java"), shutil.which("java")):
        if not cand or not os.path.isfile(cand):
            continue
        try:
            out = subprocess.run([cand, "-version"], capture_output=True, text=True, timeout=30).stderr
        except (OSError, subprocess.TimeoutExpired):
            continue
        m = re.search(r'version "(\d+)', out)
        if m and int(m.group(1)) >= 17:
            return cand
    return None


class JavaProcess:
    """One frontend process for one repo: `ask(request)` sends a JSON line and returns the JSON answer."""

    def __init__(self, java, jar, root, config):
        self._cfg = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        json.dump(config or {}, self._cfg)
        self._cfg.close()
        self.proc = subprocess.Popen([java, "-jar", jar, root, self._cfg.name], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8")

    def ask(self, request, timeout=TIMEOUT):
        timer = threading.Timer(timeout, self.proc.kill)        # a hung frontend is killed, never waited on
        timer.start()
        try:
            self.proc.stdin.write(json.dumps(request) + "\n")
            self.proc.stdin.flush()
            line = self.proc.stdout.readline()
        finally:
            timer.cancel()
        if not line:
            raise RuntimeError("the Java frontend stopped")
        answer = json.loads(line)
        if "error" in answer:
            raise RuntimeError(answer["error"])
        return answer

    def close(self):
        try:
            if self.proc.poll() is None:
                self.proc.stdin.write('{"cmd": "quit"}\n')
                self.proc.stdin.flush()
                self.proc.wait(timeout=10)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            self.proc.kill()
        os.unlink(self._cfg.name)


class JavaFrontend:
    """The shared walk's view of the process: one Frame per method key."""

    def __init__(self, process):
        self.process = process

    def frame(self, target, mode):
        from lenscheck.engine.analyzer import _sql_tables
        try:
            f = self.process.ask({"cmd": "frame", "key": target.key})
        except (RuntimeError, ValueError, OSError):
            return Frame([], {}, {}, [])
        facts = []
        for x in f.get("facts") or []:
            if x["kind"] == "sql":              # SQL text: the same table reading as Python's raw SQL
                facts += [Fact("db", tbl, kind, x["file"], x["line"]) for tbl, kind in _sql_tables(x["a"])]
            else:
                facts.append(Fact(x["kind"], x["a"], x["b"], x["file"], x["line"]))
        return Frame(facts, {}, f.get("notes") or {}, [Target(c["key"], c["file"]) for c in f.get("callees") or []])


def _auth_edge(auth):
    status, items, note = auth.get("status"), list(auth.get("items") or []), auth.get("note") or ""
    if status == "login":
        return Edge(VERIFIED, items, note=note)
    if status == "open":
        return Edge(VERIFIED, [OPEN_ITEM + i for i in items] or [OPEN_ITEM + "no check"], note=note)
    return Edge(UNKNOWN, items, note=note)                  # unknown and app-key: "verify"


def discover(root, config=None, skipped=None):
    """Spring Boot endpoints of a repo, walked and scored, or [] (with one stderr note) when Java analysis is off or
    cannot run. `skipped` collects the Java files the frontend could not parse."""
    from lenscheck.engine.analyzer import Endpoint
    if not enabled() or not any(os.path.isfile(os.path.join(root, b)) for b in BUILD_FILES):
        return []
    java, jar = _java(), _jar()
    if not java or not jar:
        print(f"note: Java analysis skipped: {'no Java 17+ (set JAVA_HOME)' if not java else 'no lenscheck-java.jar'}",
              file=sys.stderr)
        return []
    process = JavaProcess(java, jar, os.path.abspath(root), config)
    out = []
    try:
        answer = process.ask({"cmd": "roots"})
        if skipped is not None:
            skipped.extend(answer.get("skipped") or [])
        frontend = JavaFrontend(process)
        for r in answer.get("roots") or []:
            ep = Endpoint(route=r["route"], handler=r["handler"], file=r["file"], line=r["line"],
                          methods=list(r.get("methods") or []))
            ep.e1_route_handler = Edge(VERIFIED, [f"{r['handler']} @ {r['file']}:{r['line']}"])
            ep.e2_auth = _auth_edge(r.get("auth") or {})
            walk_endpoint(ep, frontend, [("base", [Target(r["key"], r["file"])])])
            out.append(ep)
    except (RuntimeError, ValueError, OSError) as e:
        print(f"note: Java analysis stopped: {e}", file=sys.stderr)
    finally:
        process.close()
    return out
