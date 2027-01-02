"""GitHub credentials for the team dashboard: a GitHub App installation token when the App is configured, else
GITHUB_TOKEN. One installation; the token is minted with an RS256 JWT signed by the openssl command (no
dependency) and replaced 5 minutes before it expires."""
import base64
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

API = "https://api.github.com"
ENV = ("LENSCHECK_GITHUB_APP_ID", "LENSCHECK_GITHUB_APP_KEY_FILE", "LENSCHECK_GITHUB_APP_INSTALLATION_ID")
_cache = {"token": None, "expires": 0.0, "error": None}
_lock = threading.Lock()


def app_configured() -> bool:
    """True when all three App settings are set (a partial set falls back to GITHUB_TOKEN)."""
    return all(os.environ.get(k) for k in ENV)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _jwt(app_id, key_file, now):
    """RS256 JWT for the App, signed via the openssl command (no Python crypto dependency)."""
    openssl = shutil.which("openssl")
    if openssl is None:
        raise RuntimeError("GitHub App login needs the openssl command. Install openssl, or set GITHUB_TOKEN instead.")
    header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8"))
    payload = _b64url(json.dumps({"iat": int(now) - 60, "exp": int(now) + 540, "iss": app_id},
                                separators=(",", ":")).encode("utf-8"))
    signing_input = f"{header}.{payload}"
    res = subprocess.run([openssl, "dgst", "-sha256", "-sign", key_file],
                         input=signing_input.encode("utf-8"), capture_output=True, timeout=10)
    if res.returncode != 0:
        stderr = (res.stderr or b"").decode("utf-8", errors="replace").strip()
        raise RuntimeError("openssl could not sign with LENSCHECK_GITHUB_APP_KEY_FILE: " + stderr)
    return signing_input + "." + _b64url(res.stdout)


def _mint(now):
    """Ask GitHub for a fresh installation token; returns (token, expiry epoch seconds)."""
    app_id = os.environ["LENSCHECK_GITHUB_APP_ID"]
    key_file = os.environ["LENSCHECK_GITHUB_APP_KEY_FILE"]
    installation_id = os.environ["LENSCHECK_GITHUB_APP_INSTALLATION_ID"]
    jwt = _jwt(app_id, key_file, now)
    url = f"{API}/app/installations/{installation_id}/access_tokens"
    req = urllib.request.Request(url, data=b"", method="POST", headers={
        "Authorization": f"Bearer {jwt}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "lenscheck",
    })
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        raw = b""
        try:
            raw = e.read()
        except Exception:
            pass
        message = None
        try:
            body = json.loads(raw) if raw else {}
            if isinstance(body, dict) and body.get("message"):
                message = body["message"]
        except ValueError:
            pass
        if not message:
            message = str(getattr(e, "reason", "") or "")
        raise RuntimeError(f"GitHub App login failed ({e.code}): {message}")
    body = json.loads(raw)
    token = body["token"]
    expires = datetime.strptime(body["expires_at"], "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=timezone.utc).timestamp()
    return token, expires


def app_token() -> str:
    """The cached installation token, minted again 5 minutes before it expires."""
    with _lock:
        now = time.time()
        if _cache["token"] and now < _cache["expires"] - 300:
            return _cache["token"]
        try:
            token, expires = _mint(now)
        except (RuntimeError, OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
            # network errors, an openssl timeout or an odd reply: one message, the caller carries on without a token
            msg = str(e) if isinstance(e, RuntimeError) else f"GitHub App login failed: {e!r}"
            _cache["error"] = msg
            raise RuntimeError(msg) from None
        _cache["token"] = token
        _cache["expires"] = expires
        _cache["error"] = None
        return token


def github_token():
    """The App token when the App is configured, else GITHUB_TOKEN, else None."""
    if app_configured():
        try:
            return app_token()
        except RuntimeError as e:
            print(f"warning: {e}; continuing without a GitHub token", file=sys.stderr)
            return None
    return os.environ.get("GITHUB_TOKEN") or None


def status() -> dict:
    """Which credential mode the dashboard is in, plus the last App login error (if any)."""
    if app_configured():
        mode = "app"
    elif os.environ.get("GITHUB_TOKEN"):
        mode = "token"
    else:
        mode = "none"
    return {"mode": mode, "error": _cache["error"]}
