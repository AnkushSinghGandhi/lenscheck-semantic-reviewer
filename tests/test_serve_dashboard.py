"""The dashboard page is public; its one data endpoint reads dashboard.json behind the same token gate."""
import json
import os
import threading
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer

import pytest

import serve

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _start(tmp_path, token="", base_path="", data=None):
    d = tmp_path / "dash"
    d.mkdir()
    if data is not None:
        (d / "dashboard.json").write_text(json.dumps(data))
    cfg = {"repo": "", "invariants": "", "token": token, "allowed": [], "base_path": base_path,
           "preload": {}, "demos": {}, "demo_dir": "", "dashboard_dir": str(d)}
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), serve.make_handler(cfg))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


def _get(httpd, path):
    c = HTTPConnection("127.0.0.1", httpd.server_address[1])
    c.request("GET", path)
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
    assert code == 200 and json.loads(body) == data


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
    with open(os.path.join(HERE, "web", "dashboard.html"), encoding="utf-8") as f:
        page = f.read().lower()
    for word in ("c360", "cnext", "careers", "const repos=[", "const prs=["):
        assert word not in page, word
    assert ".innerhtml" not in page          # every value goes in via textContent


def test_flow_catalog_links_into_the_flow_page():
    with open(os.path.join(HERE, "web", "dashboard.html"), encoding="utf-8") as f:
        page = f.read()
    assert 'id="s-flow"' in page and 'data-s="flow"' in page
    assert '"flow?repo="' in page            # each entry deep-links to /flow, which auto-runs the trace
