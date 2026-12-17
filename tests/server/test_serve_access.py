"""Roles on the server: the JSON is trimmed per role (not just hidden in the page), and the
dashboard-only app serves nothing but the dashboard."""
import copy
import json
import os
import subprocess
import sys
from http.client import HTTPConnection

from lenscheck.server.jobs import Jobs, Store
from test_access import ACCESS
from test_serve_dashboard import HERE, _get, _start, stop  # noqa: F401  (stop is a fixture)

DATA = {"schema": 1, "unit": "app", "totals": {"pii": 1, "crit": 1},
        "repos": [{"name": "shop", "pii_count": 1, "risky_total": 1,
                   "risky": [{"route": "orders/", "tags": ["open", "write", "pii"]}]}],
        "pii": [{"repo": "shop", "route": "orders/"}],
        "flows": [{"repo": "shop", "route": "orders/"}],
        "journeys": [{"repo": "shop", "name": "checkout"}],
        "prs": [{"repo": "shop", "number": 7,
                 "review": {"counts": {"crit": 1}, "changes": [{"route": "orders/"}], "flow": "orders/ → x"}}]}
POLICY = {"version": 1, "default": {"runner": "actions", "rules": [{"base": "*", "fail_on": "none"}]},
          "access": ACCESS}


def _srv(tmp_path, stop, pol=POLICY, **cfg):
    tmp_path.mkdir(parents=True, exist_ok=True)
    f = tmp_path / "policy.json"
    f.write_text(pol if isinstance(pol, str) else json.dumps(pol))
    httpd = _start(tmp_path, data=copy.deepcopy(DATA), policy=f"file:{f}", trust_proxy=True, **cfg)
    stop(httpd)
    return httpd


def _dash(httpd, groups):
    code, body = _get(httpd, "/api/dashboard", {"X-Forwarded-Groups": groups, "X-Forwarded-User": "ana"})
    return code, json.loads(body)


def test_a_viewer_gets_counts_but_no_endpoint_detail(tmp_path, stop):
    code, d = _dash(_srv(tmp_path, stop), "acme")
    assert code == 200 and d["viewer"]["roles"] == ["viewer"] and d["viewer"]["caps"] == ["view"]
    assert d["viewer"]["user"] == "ana"
    assert d["repos"][0]["risky"] == [] and d["repos"][0]["risky_total"] == 1        # counts stay
    assert d["pii"] == [] and d["flows"] == [] and d["journeys"] == []
    assert d["prs"][0]["review"]["changes"] == [] and d["prs"][0]["review"]["flow"] is None
    assert d["prs"][0]["review"]["counts"] == {"crit": 1} and d["totals"] == DATA["totals"]


def test_engineers_and_security_each_see_their_part(tmp_path, stop):
    httpd = _srv(tmp_path, stop)
    _, eng = _dash(httpd, "acme, acme:backend")
    assert eng["repos"][0]["risky"][0]["route"] == "orders/" and eng["flows"] and eng["journeys"]
    assert eng["pii"] == [] and eng["repos"][0]["risky"][0]["tags"] == ["open", "write"]
    _, sec = _dash(httpd, "acme:security")
    assert sec["pii"] and "pii" in sec["repos"][0]["risky"][0]["tags"] and sec["flows"] == []


def test_someone_with_no_role_is_turned_away(tmp_path, stop):
    code, d = _dash(_srv(tmp_path, stop), "other-org")
    assert code == 403 and "role" in d["error"]


def test_trace_needs_the_trace_capability(tmp_path, stop):
    jobs = Jobs(Store(str(tmp_path / "results")), {"local": True, "clone_dir": None, "allowed_orgs": [],
                                                   "timeout": 300, "policy": None, "out": str(tmp_path)})
    httpd = _srv(tmp_path, stop, jobs=jobs)
    viewer, eng = {"X-Forwarded-Groups": "acme"}, {"X-Forwarded-Groups": "acme:backend"}
    assert _get(httpd, "/api/flow?repo=/nope&q=x", viewer)[0] == 403
    assert _get(httpd, "/api/flow/candidates?repo=/nope", viewer)[0] == 403
    assert _get(httpd, "/api/flow?repo=/nope&q=x", eng)[0] == 400              # allowed; the repo is bad


def test_an_unreadable_policy_fails_closed_to_viewer(tmp_path, stop):
    httpd = _srv(tmp_path, stop, pol="{broken", admin_groups=["root"])
    code, d = _dash(httpd, "acme:backend")
    assert code == 200 and d["viewer"]["roles"] == ["viewer"] and d["repos"][0]["risky"] == []
    assert "admin" in _dash(httpd, "root")[1]["viewer"]["roles"]                # break-glass still works


def _req(httpd, method, path, body=None):
    c = HTTPConnection("127.0.0.1", httpd.server_address[1])
    c.request(method, path, body=body, headers={"Content-Type": "application/json"} if body else {})
    r = c.getresponse()
    r.read()
    return r


def test_dashboard_mode_serves_only_the_dashboard(tmp_path, stop):
    httpd = _start(tmp_path, data=copy.deepcopy(DATA), app="dashboard")
    stop(httpd)
    r = _req(httpd, "GET", "/")
    assert r.status == 302 and r.getheader("Location") == "/dashboard"
    for p in ("/dashboard", "/glossary.js", "/healthz", "/api/dashboard", "/api/config"):
        assert _get(httpd, p)[0] == 200, p
    assert _req(httpd, "GET", "/flow?repo=acme/shop&q=orders/").getheader("Location") == \
        "/dashboard#flow?repo=acme%2Fshop&q=orders%2F"                       # a catalog link: the Flow view
    for p in ("/app", "/map", "/crossrepo", "/api/review?repo=x", "/api/map?repo=x", "/api/source?repo=x",
              "/api/prs", "/api/demos", "/api/refs?repo=x", "/api/invariants?repo=x", "/api/crossrepo?repos=x"):
        assert _get(httpd, p)[0] == 404, p
    assert _req(httpd, "POST", "/api/invariants/confirm", json.dumps({"id": "x"})).status == 404


def test_dashboard_mode_redirect_keeps_the_base_path(tmp_path, stop):
    httpd = _start(tmp_path, data=copy.deepcopy(DATA), app="dashboard", base_path="/lc")
    stop(httpd)
    r = _req(httpd, "GET", "/lc/")
    assert r.status == 302 and r.getheader("Location") == "/lc/dashboard"


def test_full_serve_sends_the_old_pages_to_the_dashboard(tmp_path, stop):
    httpd = _start(tmp_path, data=copy.deepcopy(DATA), preload={"pr": "12"})
    stop(httpd)
    loc = lambda p: _req(httpd, "GET", p).getheader("Location")  # noqa: E731
    assert loc("/") == "/dashboard#impact?pr=12"                         # `lenscheck serve --pr 12`
    assert loc("/?pr=3&token=t") == "/dashboard?token=t#impact?pr=3" and loc("/app") == "/dashboard#impact"
    assert loc("/map.html?repo=/x&ref=dev") == "/dashboard#map?repo=%2Fx&branch=dev"
    assert loc("/crossrepo?repos=/x,/y") == "/dashboard#crossrepo?repos=%2Fx%2C%2Fy"
    assert _get(httpd, "/dashboard")[0] == 200


def test_dashboard_serve_refuses_an_open_bind_without_auth(tmp_path):
    env = {k: v for k, v in os.environ.items()
           if k not in ("LENSCHECK_TOKEN", "LENSCHECK_TRUST_PROXY", "HOST", "PORT")}
    env["PYTHONPATH"] = HERE
    r = subprocess.run([sys.executable, "-m", "lenscheck", "dashboard", "serve",
                        "--host", "0.0.0.0", "--port", "0", "--no-open"],
                       capture_output=True, text=True, timeout=30, env=env, cwd=str(tmp_path))
    assert r.returncode == 2 and "--insecure" in (r.stdout + r.stderr)


def test_the_page_follows_the_roles():
    with open(os.path.join(HERE, "lenscheck", "web", "dashboard.html"), encoding="utf-8") as f:
        page = f.read()
    for s in ("function can(", 'can("trace")', 'can("risky")', "oauth2/sign_out", "no Lenscheck role"):
        assert s in page, s


def test_a_github_outage_is_read_once_per_ttl_not_per_request(tmp_path, stop):
    calls = []

    def down(method, url, body=None):
        calls.append(url)
        return 500, {"message": "GitHub is down"}
    httpd = _start(tmp_path, data=copy.deepcopy(DATA), trust_proxy=True,
                   policy="github:acme/ci/lenscheck-policy.json@main", policy_http=down)
    stop(httpd)
    for _ in range(3):
        code, d = _dash(httpd, "acme:backend")
        assert code == 200 and d["viewer"]["roles"] == ["viewer"]          # fail closed
    assert len(calls) == 1
