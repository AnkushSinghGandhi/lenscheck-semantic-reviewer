"""The dashboard page is public; its one data endpoint reads dashboard.json behind the same token gate."""
import json
import os
import threading
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer

import pytest

from lenscheck.server import serve

HERE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _start(tmp_path, token="", base_path="", data=None, **extra):
    d = tmp_path / "dash"
    d.mkdir(parents=True)
    if data is not None:
        (d / "dashboard.json").write_text(json.dumps(data))
    cfg = {"repo": "", "invariants": "", "token": token, "allowed": [], "base_path": base_path,
           "preload": {}, "demos": {}, "demo_dir": "", "dashboard_dir": str(d), **extra}
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), serve.make_handler(cfg))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


def _get(httpd, path, headers=None):
    c = HTTPConnection("127.0.0.1", httpd.server_address[1])
    c.request("GET", path, headers=headers or {})
    r = c.getresponse()
    return r.status, r.read().decode()


@pytest.fixture
def stop():
    servers = []
    yield servers.append
    for s in servers:
        s.shutdown()


def test_page_is_served_and_fetches_its_api(tmp_path, stop):
    httpd = _start(tmp_path)
    stop(httpd)
    code, body = _get(httpd, "/dashboard")
    assert code == 200 and "api/dashboard" in body
    assert _get(httpd, "/dashboard.html")[0] == 200


def test_api_returns_the_file(tmp_path, stop):
    data = {"schema": 1, "unit": "app", "name": "shop", "repos": []}
    httpd = _start(tmp_path, data=data)
    stop(httpd)
    code, body = _get(httpd, "/api/dashboard")
    got = json.loads(body)
    v = got.pop("viewer")
    assert code == 200 and {k: v[k] for k in ("pii", "pii_groups", "token", "sso")} == {
        "pii": True, "pii_groups": [], "token": False, "sso": False}
    assert v["roles"] == ["engineer", "security"] and got == data      # laptop: everything but editing


def test_missing_data_says_how_to_make_it(tmp_path, stop):
    httpd = _start(tmp_path)
    stop(httpd)
    code, body = _get(httpd, "/api/dashboard")
    assert code == 404 and "lenscheck dashboard refresh" in json.loads(body)["error"]


def test_data_needs_the_token_but_the_page_does_not(tmp_path, stop):
    httpd = _start(tmp_path, token="s3cret", data={"schema": 1})
    stop(httpd)
    assert _get(httpd, "/api/dashboard")[0] == 401
    assert _get(httpd, "/api/dashboard?token=s3cret")[0] == 200
    assert _get(httpd, "/dashboard")[0] == 200


def test_works_under_a_base_path(tmp_path, stop):
    httpd = _start(tmp_path, base_path="/lenscheck", data={"schema": 1})
    stop(httpd)
    assert _get(httpd, "/lenscheck/dashboard")[0] == 200
    assert _get(httpd, "/lenscheck/api/dashboard")[0] == 200


def test_page_ships_no_sample_or_company_data():
    with open(os.path.join(HERE, "lenscheck", "web", "dashboard.html"), encoding="utf-8") as f:
        page = f.read().lower()
    for word in ("c360", "cnext", "careers", "const repos=[", "const prs=["):
        assert word not in page, word
    assert ".innerhtml" not in page          # every value goes in via textContent


PII_DATA = {"schema": 1, "unit": "app", "totals": {"pii": 1},
            "repos": [{"name": "shop", "pii_count": 1,
                       "risky": [{"route": "orders/", "tags": ["open", "write", "pii"]}]}],
            "pii": [{"repo": "shop", "route": "orders/"}]}


def _pii_view(tmp_path, stop, headers=None, **cfg):
    httpd = _start(tmp_path, data=PII_DATA, **cfg)
    stop(httpd)
    code, body = _get(httpd, "/api/dashboard", headers)
    assert code == 200
    return json.loads(body)


def test_pii_detail_is_open_when_no_groups_are_configured(tmp_path, stop):
    d = _pii_view(tmp_path, stop)
    assert d["viewer"]["pii"] is True and d["pii"] == PII_DATA["pii"]


def test_pii_detail_needs_a_configured_group_from_the_trusted_proxy(tmp_path, stop):
    cfg = {"pii_groups": ["security"], "trust_proxy": True}
    ok = _pii_view(tmp_path / "a", stop, {"X-Forwarded-Groups": "eng, security"}, **cfg)
    assert {k: ok["viewer"][k] for k in ("pii", "pii_groups", "token", "sso")} == {
        "pii": True, "pii_groups": ["security"], "token": False, "sso": True}
    assert ok["pii"] == PII_DATA["pii"]

    no = _pii_view(tmp_path / "b", stop, {"X-Forwarded-Groups": "eng,security-team"}, **cfg)
    assert no["viewer"]["pii"] is False and no["pii"] == []
    assert no["repos"][0]["risky"][0]["tags"] == ["open", "write"]           # no per-endpoint PII marker
    assert no["totals"]["pii"] == 1 and no["repos"][0]["pii_count"] == 1     # counts stay


def test_a_forged_group_header_is_ignored_without_trust_proxy(tmp_path, stop):
    d = _pii_view(tmp_path, stop, {"X-Forwarded-Groups": "security"}, pii_groups=["security"])
    assert d["viewer"]["pii"] is False and d["pii"] == []


def test_flow_catalog_links_into_the_flow_page():
    with open(os.path.join(HERE, "lenscheck", "web", "dashboard.html"), encoding="utf-8") as f:
        page = f.read()
    assert 'id="s-flow"' in page and 'data-s="flow"' in page
    assert '"flow?repo="' in page            # each entry deep-links to /flow, which auto-runs the trace


def test_pr_feed_and_digest_sections_exist():
    with open(os.path.join(HERE, "lenscheck", "web", "dashboard.html"), encoding="utf-8") as f:
        page = f.read()
    for s in ('id="s-prs"', 'data-s="prs"', 'id="s-alerts"', 'data-s="alerts"', ".slack{", 'id="prQ"'):
        assert s in page, s


def test_viewer_says_how_the_page_is_protected(tmp_path, stop):
    httpd = _start(tmp_path, token="t", data={"schema": 1, "repos": []})
    stop(httpd)
    v = json.loads(_get(httpd, "/api/dashboard?token=t")[1])["viewer"]
    assert v["token"] is True and v["sso"] is False


def test_settings_and_pr_feed_match_the_design():
    with open(os.path.join(HERE, "lenscheck", "web", "dashboard.html"), encoding="utf-8") as f:
        page = f.read()
    assert 'id="h-settings">Settings</h1>' in page and "About this data" not in page
    for s in ('id="setRepos"', 'id="kvRuns"', 'id="kvAccess"', 'id="kvGitHub"', 'id="kvHealth"',
              "--prs 30", "Semantic changes", "Flow (after)", 'aria-expanded'):
        assert s in page, s


def test_finding_routes_page_through_the_saved_snapshot(tmp_path, stop, monkeypatch):
    from lenscheck.server import dashboard

    (tmp_path / ".lenscheck").mkdir()
    (tmp_path / ".lenscheck/invariants.json").write_text("[]")
    rows = [(f"orders/{i}", "why", f"views.py:{i}") for i in range(401)]
    finding = {"stmt": "orders", "kind": "ACCEPTED", "detail": "", "rows": rows}
    monkeypatch.setattr(dashboard.enforce, "enforce", lambda *a, **kw: [dict(finding, rows=rows[:1]), finding])
    inv = dashboard._invariants(tmp_path, [])
    data = {"generated_at": "today", "repos": [{"name": "shop", "invariants": inv}]}
    httpd = _start(tmp_path, data=data)
    stop(httpd)

    code, body = _get(httpd, "/api/dashboard")
    first = json.loads(body)["repos"][0]["invariants"]["findings"][1]
    assert code == 200 and first["count"] == 401 and len(first["routes"]) == 200

    page = "/api/dashboard?repo=shop&finding=1&generated_at=today&offset="
    routes = first["routes"]
    for offset, size in [(200, 200), (400, 1), (401, 0)]:
        code, body = _get(httpd, page + str(offset))
        got = json.loads(body)
        assert code == 200 and len(got["routes"]) == size
        routes.extend(got["routes"])
    assert [r["route"] for r in routes] == [row[0] for row in rows]
    assert _get(httpd, page.replace("today", "yesterday") + "200")[0] == 409
    assert _get(httpd, page.replace("finding=1", "finding=-1") + "200")[0] == 400
    assert _get(httpd, page + "-1")[0] == 400
    assert _get(httpd, page + "bad")[0] == 400
    assert _get(httpd, page.replace("shop", "missing") + "200")[0] == 404
