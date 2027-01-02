"""Settings work out of the box on your own machine: the person running lenscheck on 127.0.0.1 with no SSO
proxy owns it (admin), and with no LENSCHECK_POLICY the settings live next to the dashboard data."""
import copy
import json
import os

from lenscheck.server import dashboard
from lenscheck.rules import policy
from lenscheck.server import serve
from test_dashboard import _shop, _write
from test_policy import POL
from test_serve_dashboard import _get, _start, stop  # noqa: F401  (stop is a fixture)
from test_serve_policy import _post

ROLES = {"viewer": ["*"], "lead": ["acme:leads"], "admin": ["acme:admins"]}


def test_only_a_loopback_bind_without_a_proxy_is_the_owner():
    assert serve.local_owner("127.0.0.1", trust_proxy=False) is True
    assert serve.local_owner("localhost", trust_proxy=False) is True
    assert serve.local_owner("::1", trust_proxy=False) is True
    assert serve.local_owner("0.0.0.0", trust_proxy=False) is False          # reachable from the network
    assert serve.local_owner("10.0.0.5", trust_proxy=False) is False
    assert serve.local_owner("127.0.0.1", trust_proxy=True) is False         # a team deploy: roles decide


def test_the_owner_edits_everything_without_any_proxy_header(tmp_path, stop):
    f = tmp_path / "p.json"
    f.write_text(json.dumps(dict(copy.deepcopy(POL), access=ROLES)))     # nobody's groups match the owner
    httpd = _start(tmp_path, data={"schema": 1, "repos": []}, policy=f"file:{f}", local_owner=True)
    stop(httpd)
    got = json.loads(_get(httpd, "/api/policy")[1])
    assert got["can_edit"] and got["can_edit_access"] and got["can_accept"] and got["roles"] == ["admin"]
    assert got["path"] == str(f)

    new = dict(copy.deepcopy(POL), access=ROLES, monitor=["acme/shop"])
    assert _post(httpd, {"policy": new, "sha": got["sha"]})[0] == 200
    assert json.loads(f.read_text())["monitor"] == ["acme/shop"]
    assert json.loads(_get(httpd, "/api/dashboard")[1])["viewer"]["roles"] == ["admin"]


def test_without_a_configured_policy_the_settings_file_is_created_on_first_save(tmp_path, stop):
    src, is_default = serve.policy_source("", str(tmp_path / "dash"))
    assert (src, is_default) == (f"file:{tmp_path / 'dash' / 'policy.json'}", True)
    assert serve.policy_source("github:acme/ci/p.json@main", "/x") == ("github:acme/ci/p.json@main", False)

    httpd = _start(tmp_path, data={"schema": 1, "repos": []}, policy=src, policy_default=True, local_owner=True)
    stop(httpd)
    got = json.loads(_get(httpd, "/api/policy")[1])
    assert got["error"] is None and got["sha"] is None and got["policy"] == policy.starter()
    assert got["default"] is True and got["exists"] is False
    code, res = _post(httpd, {"policy": got["policy"], "sha": None})
    assert code == 200 and os.path.exists(tmp_path / "dash" / "policy.json")


def test_a_missing_default_file_is_no_policy_not_a_broken_one(tmp_path, stop):
    src, _ = serve.policy_source("", str(tmp_path / "dash"))
    httpd = _start(tmp_path, data={"schema": 1, "repos": []}, policy=src, policy_default=True)
    stop(httpd)
    roles = json.loads(_get(httpd, "/api/dashboard")[1])["viewer"]["roles"]
    assert roles == ["engineer", "security"]                     # today's open default, not fail-closed viewer


def test_an_explicitly_configured_missing_file_is_still_an_error(tmp_path, stop):
    httpd = _start(tmp_path, data={"schema": 1, "repos": []}, policy=f"file:{tmp_path}/nope.json",
                   local_owner=True)
    stop(httpd)
    got = json.loads(_get(httpd, "/api/policy")[1])
    assert got["error"] and got["policy"] is None


def test_refresh_reads_the_settings_saved_next_to_the_dashboard(tmp_path, monkeypatch):
    monkeypatch.delenv("LENSCHECK_POLICY", raising=False)
    shop, out = tmp_path / "shop", tmp_path / "out"
    _shop(shop)
    _write(shop, ".lenscheck/invariants.json", json.dumps([{
        "id": "auth-before-write", "statement": "Authenticated access before any DB write",
        "severity": "critical", "baseline_exceptions": [], "confirmed": True}]))
    out.mkdir()
    (out / "policy.json").write_text(json.dumps(dict(copy.deepcopy(POL), accepted=[
        {"repo": "local/shop", "rule": "auth-before-write", "route": "orders/", "reason": "public form"}])))
    import subprocess
    for a in (["init", "-q"], ["add", "-A"], ["-c", "user.email=a@b", "-c", "user.name=t", "commit", "-qm", "x"],
              ["remote", "add", "origin", "git@github.com:local/shop.git"]):
        subprocess.run(["git", "-C", str(shop), *a], check=True, capture_output=True)
    assert dashboard.main(["refresh", str(shop), "--out", str(out)]) == 0
    assert json.loads((out / "dashboard.json").read_text(encoding="utf-8"))["repos"][0]["accepted_count"] == 1


def test_the_settings_page_explains_read_only_and_where_it_saves():
    here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    page = open(os.path.join(here, "lenscheck", "web", "dashboard.html"), encoding="utf-8").read()
    for s in ("P.path", "Read-only", "needs lead or admin", "first Save creates"):
        assert s in page, s
