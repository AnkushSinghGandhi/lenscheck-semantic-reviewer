import base64
import io
import json
import shutil
import subprocess
import urllib.error
from datetime import datetime, timezone

import pytest

from lenscheck import ghauth
from lenscheck.server import dashboard

APP_VARS = ("LENSCHECK_GITHUB_APP_ID", "LENSCHECK_GITHUB_APP_KEY_FILE", "LENSCHECK_GITHUB_APP_INSTALLATION_ID")

requires_openssl = pytest.mark.skipif(shutil.which("openssl") is None,
                                      reason="openssl command not available")


@pytest.fixture(autouse=True)
def _reset_ghauth(monkeypatch):
    ghauth._cache.update(token=None, expires=0.0, error=None)
    for var in APP_VARS + ("GITHUB_TOKEN",):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def keys(tmp_path):
    key = tmp_path / "key.pem"
    pub = tmp_path / "pub.pem"
    subprocess.run(["openssl", "genpkey", "-algorithm", "RSA",
                    "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(key)], check=True, capture_output=True)
    subprocess.run(["openssl", "pkey", "-in", str(key), "-pubout", "-out", str(pub)],
                   check=True, capture_output=True)
    return key, pub


def _set_app(monkeypatch, key):
    monkeypatch.setenv("LENSCHECK_GITHUB_APP_ID", "12345")
    monkeypatch.setenv("LENSCHECK_GITHUB_APP_KEY_FILE", str(key))
    monkeypatch.setenv("LENSCHECK_GITHUB_APP_INSTALLATION_ID", "42")


def _iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class _Resp:
    def __init__(self, data):
        self._raw = json.dumps(data).encode("utf-8")

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@requires_openssl
def test_app_token_is_minted_with_a_valid_jwt_and_cached(tmp_path, monkeypatch, keys):
    key, pub = keys
    _set_app(monkeypatch, key)
    reqs = []

    def fake_urlopen(req, timeout=None):
        reqs.append(req)
        return _Resp({"token": "ghs_one", "expires_at": _iso(__import__("time").time() + 3600)})

    monkeypatch.setattr(ghauth.urllib.request, "urlopen", fake_urlopen)

    assert ghauth.github_token() == "ghs_one"
    assert len(reqs) == 1
    req = reqs[0]
    assert req.full_url.endswith("/app/installations/42/access_tokens")
    assert req.get_method() == "POST"

    jwt = req.get_header("Authorization").split(" ", 1)[1]
    parts = jwt.split(".")
    assert len(parts) == 3

    def b64decode(s):
        return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))

    header = json.loads(b64decode(parts[0]))
    payload = json.loads(b64decode(parts[1]))
    assert header["alg"] == "RS256"
    assert payload["iss"] == "12345"
    assert payload["exp"] - payload["iat"] <= 600

    sig_path = tmp_path / "sig.bin"
    sig_path.write_bytes(b64decode(parts[2]))
    signing_input = f"{parts[0]}.{parts[1]}".encode("utf-8")
    verify = subprocess.run(["openssl", "dgst", "-sha256", "-verify", str(pub),
                             "-signature", str(sig_path)],
                            input=signing_input, capture_output=True)
    assert verify.returncode == 0

    assert ghauth.github_token() == "ghs_one"
    assert len(reqs) == 1


@requires_openssl
def test_token_is_renewed_five_minutes_before_expiry(monkeypatch, keys):
    key, _ = keys
    _set_app(monkeypatch, key)
    base = 1700000000
    clock = {"now": base}
    monkeypatch.setattr(ghauth.time, "time", lambda: clock["now"])
    tokens = iter(["ghs_one", "ghs_two"])

    def fake_urlopen(req, timeout=None):
        tok = next(tokens)
        return _Resp({"token": tok, "expires_at": _iso(clock["now"] + 3600)})

    monkeypatch.setattr(ghauth.urllib.request, "urlopen", fake_urlopen)

    assert ghauth.github_token() == "ghs_one"
    clock["now"] = base + 3299
    assert ghauth.github_token() == "ghs_one"
    clock["now"] = base + 3301
    assert ghauth.github_token() == "ghs_two"


@requires_openssl
def test_app_wins_over_github_token_and_falls_back_without_it(monkeypatch, keys):
    monkeypatch.setenv("GITHUB_TOKEN", "pat")
    assert ghauth.github_token() == "pat"
    assert ghauth.status()["mode"] == "token"

    key, _ = keys
    _set_app(monkeypatch, key)
    monkeypatch.setattr(ghauth.urllib.request, "urlopen",
                        lambda req, timeout=None: _Resp(
                            {"token": "ghs_app", "expires_at": _iso(__import__("time").time() + 3600)}))

    assert ghauth.github_token() == "ghs_app"
    assert ghauth.status()["mode"] == "app"


@requires_openssl
def test_failed_login_warns_and_continues_without_a_token(monkeypatch, capsys, keys):
    key, _ = keys
    _set_app(monkeypatch, key)
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["jwt"] = req.get_header("Authorization").split(" ", 1)[1]
        raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {},
                                     io.BytesIO(b'{"message":"Bad credentials"}'))

    monkeypatch.setattr(ghauth.urllib.request, "urlopen", fake_urlopen)

    assert ghauth.github_token() is None
    err = capsys.readouterr().err
    assert "GitHub App login failed (401): Bad credentials" in err
    assert "GitHub App login failed (401): Bad credentials" in ghauth.status()["error"]
    assert seen["jwt"] not in err
    assert str(key) not in err
    assert key.read_text() not in err


def test_missing_openssl_says_what_to_do(monkeypatch, capsys):
    monkeypatch.setenv("LENSCHECK_GITHUB_APP_ID", "12345")
    monkeypatch.setenv("LENSCHECK_GITHUB_APP_KEY_FILE", "/does/not/exist.pem")
    monkeypatch.setenv("LENSCHECK_GITHUB_APP_INSTALLATION_ID", "42")
    monkeypatch.setattr(ghauth.shutil, "which", lambda name: None)

    assert ghauth.github_token() is None
    err = capsys.readouterr().err
    assert "needs the openssl command" in err


@requires_openssl
def test_git_env_uses_the_app_token(monkeypatch, keys):
    key, _ = keys
    _set_app(monkeypatch, key)
    monkeypatch.setattr(ghauth.urllib.request, "urlopen",
                        lambda req, timeout=None: _Resp(
                            {"token": "ghs_one", "expires_at": _iso(__import__("time").time() + 3600)}))

    env = dashboard.git_env()
    basic = base64.b64encode(b"x-access-token:ghs_one").decode()
    assert env["GIT_CONFIG_VALUE_0"] == f"AUTHORIZATION: basic {basic}"


def test_network_error_warns_and_continues_without_a_token(monkeypatch, capsys, keys):
    _set_app(monkeypatch, keys[0])

    def down(req, timeout=None):
        raise ghauth.urllib.error.URLError("no route to host")

    monkeypatch.setattr(ghauth.urllib.request, "urlopen", down)
    assert ghauth.github_token() is None
    assert "GitHub App login failed" in capsys.readouterr().err
    assert "no route to host" in ghauth.status()["error"]
