"""Desktop folder selection for a local Lenscheck session. No directory listing is sent to the browser."""
import importlib.util
import os
import shutil
import subprocess
import sys


def command():
    """Resolve once at startup. GUI calls run in a child, never on an HTTP thread's Tk event loop."""
    if sys.platform not in ("win32", "darwin"):
        if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            return None
        if zenity := shutil.which("zenity"):
            return [zenity, "--file-selection", "--directory", "--title=Choose a Git repository"]
        if kdialog := shutil.which("kdialog"):
            return [kdialog, "--title", "Choose a Git repository", "--getexistingdirectory", os.path.expanduser("~")]
    if importlib.util.find_spec("tkinter"):
        return [sys.executable, "-I", "-c",
                "from tkinter import filedialog; "
                "print(filedialog.askdirectory(title='Choose a Git repository', mustexist=True) or '')"]
    return None


def choose(cmd):
    """Only the native dialog supplies a path. A cancelled dialog returns an empty string."""
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if result.returncode == 1 and os.path.basename(cmd[0]) in ("zenity", "kdialog"):
        return ""
    result.check_returncode()
    return result.stdout.rstrip("\r\n")
