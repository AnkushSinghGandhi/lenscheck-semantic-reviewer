"""Lifecycle of the desktop app: its server, and its window (a native one on macOS and Windows, else a browser window). An ordinary web server never owns an app window."""
import errno
import json
import os
import re
import shutil
import socket
import subprocess
import sys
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


class Server(ThreadingHTTPServer):
    # On Windows SO_REUSEADDR lets a second server bind a port that is already in use, and requests then reach
    # either one. Exclusive use makes a taken port fail there as it does elsewhere.
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def _bind(port, handler):
    try:
        return Server(("127.0.0.1", port), handler)
    except OSError as exc:
        if exc.errno not in (errno.EADDRINUSE, getattr(errno, "WSAEADDRINUSE", None)):
            raise
        return Server(("127.0.0.1", 0), handler)


def _browser() -> "str | None":
    names = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge", "brave-browser")
    for name in names:
        path = shutil.which(name)
        if path:
            return path
    if sys.platform == "darwin":
        for root in ("/Applications", os.path.expanduser("~/Applications")):
            for app in ("Google Chrome", "Microsoft Edge", "Brave Browser", "Chromium"):
                path = os.path.join(root, app + ".app", "Contents", "MacOS", app)
                if os.path.isfile(path):
                    return path
    if sys.platform == "win32":
        for base in (os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)"),
                     os.environ.get("LOCALAPPDATA")):
            if not base:
                continue
            for sub in ("Google\\Chrome\\Application\\chrome.exe", "Microsoft\\Edge\\Application\\msedge.exe",
                        "BraveSoftware\\Brave-Browser\\Application\\brave.exe"):
                path = os.path.join(base, sub)
                if os.path.isfile(path):
                    return path
    return None


def prepare_env() -> None:
    """Read app.env like the Linux launcher does, then reuse the gh login for a github: policy."""
    path = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
                        "lenscheck", "app.env")
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except (OSError, UnicodeDecodeError):
        lines = []
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep or not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", key):
            continue
        value = value.strip()
        quote = None
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            quote, value = value[0], value[1:-1]
        if quote != "'":
            value = os.path.expanduser(os.path.expandvars(value))
        os.environ.setdefault(key, value)
    if (os.environ.get("LENSCHECK_POLICY", "").startswith("github:")
            and not os.environ.get("LENSCHECK_POLICY_TOKEN") and not os.environ.get("GITHUB_TOKEN")):
        gh = shutil.which("gh")
        if gh:
            try:
                result = subprocess.run([gh, "auth", "token"], capture_output=True, text=True, encoding="utf-8", timeout=10)
                token = result.stdout.strip()
                if result.returncode == 0 and token:
                    os.environ["GITHUB_TOKEN"] = token
            except (OSError, subprocess.SubprocessError):
                pass


def _native_window(url, directory):
    """The app's own window (WKWebView on macOS, WebView2 on Windows), so the Dock and taskbar show Lenscheck.
    False when pywebview is missing or cannot start; the caller then opens a browser window as before."""
    if sys.platform not in ("darwin", "win32"):
        return False
    try:
        import webview
    except ImportError:
        return False
    webview.settings["ALLOW_DOWNLOADS"] = True   # exports are blob downloads
    try:
        if sys.platform == "win32":
            from webview.platforms import winforms
            # without the WebView2 runtime pywebview quietly uses IE11, which cannot run the dashboard
            if winforms.renderer != "edgechromium":
                raise RuntimeError("the WebView2 runtime is not installed")
        webview.create_window("Lenscheck", url, width=1340, height=980, min_size=(900, 600))
        webview.start(private_mode=False, storage_path=os.path.join(directory, "webview"))
    except Exception as exc:
        print(f"warning: the app window could not open ({exc}); using a browser window", file=sys.stderr)
        return False
    return True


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
    try:
        if _native_window(url, directory):
            return
        browser = _browser()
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
