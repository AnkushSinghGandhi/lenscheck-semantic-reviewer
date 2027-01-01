"""Lifecycle of the Linux menu launcher. An ordinary web server never owns an app window."""
import errno
import json
import os
import shutil
import subprocess
import threading
import urllib.request
import webbrowser
from http.server import ThreadingHTTPServer
from urllib.parse import urlencode

from lenscheck.server import dashboard


def _running(directory):
    try:
        with open(os.path.join(directory, "desktop.port"), encoding="ascii") as f:
            port = int(f.read())
        if not 1 <= port <= 65535:
            return None
        url = f"http://127.0.0.1:{port}/"
        with urllib.request.urlopen(url + "healthz", timeout=1) as res:
            if res.geturl() == url + "healthz" and json.loads(res.read(256)).get("profile") == "desktop":
                return url
    except (OSError, ValueError, AttributeError):
        pass
    return None


def _bind(port, handler):
    try:
        return ThreadingHTTPServer(("127.0.0.1", port), handler)
    except OSError as exc:
        if exc.errno != errno.EADDRINUSE:
            raise
        return ThreadingHTTPServer(("127.0.0.1", 0), handler)


def launch(cfg, port, handler):
    directory = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "lenscheck")
    os.makedirs(directory, mode=0o700, exist_ok=True)
    server = None
    with dashboard.repo_lock(os.path.join(directory, "desktop")):
        url = _running(directory)
        if not url:
            server = _bind(port, handler)
            url = f"http://127.0.0.1:{server.server_port}/"
            threading.Thread(target=server.serve_forever, daemon=True).start()
            with open(os.path.join(directory, "desktop.port"), "w", encoding="ascii") as f:
                f.write(str(server.server_port))
    url += "dashboard?app"
    if cfg["token"]:
        url += "&" + urlencode({"token": cfg["token"]})
    names = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge", "brave-browser")
    browser = next((shutil.which(name) for name in names if shutil.which(name)), None)
    try:
        if browser:
            subprocess.run([browser, "--window-size=1340,980", "--app=" + url, "--class=Lenscheck",
                            "--user-data-dir=" + os.path.join(directory, "window"), "--no-first-run",
                            "--no-default-browser-check"], check=True)
        elif webbrowser.open(url) and server:
            # A regular tab has no process to wait for. Keep serving until interrupted.
            threading.Event().wait()
    finally:
        if server:
            server.shutdown()
            server.server_close()
