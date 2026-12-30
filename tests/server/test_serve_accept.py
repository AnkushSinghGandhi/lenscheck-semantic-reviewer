"""Accepting over HTTP: lead / security / admin may accept, the server stamps who and when (the page can't
claim to be someone else), and without a roles section only a break-glass admin may edit anything."""
import copy
import json

from lenscheck.server import access
from lenscheck.rules import policy
from test_policy import POL
from test_serve_access import DATA
from test_serve_dashboard import _get, _start, stop  # noqa: F401  (stop is a fixture)
from test_serve_policy import _post, _server

ROLES = {"viewer": ["*"], "engineer": ["acme:backend"], "security": ["acme:security"],
         "lead": ["acme:leads"], "admin": ["acme:admins"]}
ENTRY = {"repo": "acme/shop", "rule": "auth-before-write", "route": "orders/", "reason": "public order form"}


def _srv(tmp_path, stop):
    pol = dict(copy.deepcopy(POL), access=copy.deepcopy(ROLES))
    httpd, f = _server(tmp_path, stop, text=json.dumps(pol), trust_proxy=True)
    return httpd, f, pol


def _as(groups, email="x@acme.dev"):
    return {"X-Forwarded-Groups": groups, "X-Forwarded-Email": email}


def _sha(f):
    return policy.blob_sha(f.read_bytes())


def test_security_accepts_and_the_server_stamps_who_and_when(tmp_path, stop):
    httpd, f, pol = _srv(tmp_path, stop)
    sec = _as("acme:security", "sam@acme.dev")
    got = json.loads(_get(httpd, "/api/policy", sec)[1])
    assert got["can_accept"] is True and got["can_edit"] is False

    new = dict(copy.deepcopy(pol), accepted=[dict(ENTRY, by="someone-else@acme.dev", at="2001-01-01")])
    code, _ = _post(httpd, {"policy": new, "sha": _sha(f)}, sec)
    saved = json.loads(f.read_text())["accepted"][0]
    assert code == 200 and saved["by"] == "sam@acme.dev" and saved["at"] != "2001-01-01"

    rules = copy.deepcopy(json.loads(f.read_text()))
    rules["default"]["rules"][0]["fail_on"] = "crit"           # security may accept, not change rules
    assert _post(httpd, {"policy": rules, "sha": _sha(f)}, sec)[0] == 403


def test_a_lead_accepts_and_an_engineer_cannot(tmp_path, stop):
    httpd, f, pol = _srv(tmp_path, stop)
    new = dict(copy.deepcopy(pol), accepted=[ENTRY])
    code, res = _post(httpd, {"policy": new, "sha": _sha(f)}, _as("acme:backend"))
    assert code == 403 and "accept" in res["error"]
    assert _post(httpd, {"policy": new, "sha": _sha(f)}, _as("acme:leads", "lee@acme.dev"))[0] == 200
    assert json.loads(f.read_text())["accepted"][0]["by"] == "lee@acme.dev"


def test_an_unchanged_entry_keeps_who_accepted_it(tmp_path, stop):
    httpd, f, pol = _srv(tmp_path, stop)
    first = dict(copy.deepcopy(pol), accepted=[ENTRY])
    _post(httpd, {"policy": first, "sha": _sha(f)}, _as("acme:leads", "lee@acme.dev"))
    saved = json.loads(f.read_text())
    saved["default"]["rules"][0]["fail_on"] = "crit"            # an admin edits something else
    assert _post(httpd, {"policy": saved, "sha": _sha(f)}, _as("acme:admins", "ada@acme.dev"))[0] == 200
    assert json.loads(f.read_text())["accepted"][0]["by"] == "lee@acme.dev"


def test_without_a_roles_section_only_a_break_glass_admin_edits():
    legacy = access.mapping(None, pii_groups=[], admin_groups=["root"])
    assert "accept_findings" not in access.caps(access.roles([], legacy), legacy=True)
    assert "accept_findings" in access.caps(access.roles(["root"], legacy), legacy=True)
    assert "accept_findings" in access.caps(["security"])          # with a roles section, security may


def test_viewers_dont_get_the_violating_routes(tmp_path, stop):
    data = copy.deepcopy(DATA)
    data["generated_at"] = "today"
    data["repos"][0]["invariants"] = {"rules": 1, "confirmed": 1, "findings": [
        {"stmt": "s", "kind": "STILL-VIOLATING", "detail": "", "count": 1,
         "routes": [{"route": "orders/", "why": "open", "loc": "views.py:3"}]}]}
    f = tmp_path / "p.json"
    f.write_text(json.dumps(dict(copy.deepcopy(POL), access=copy.deepcopy(ROLES))))
    httpd = _start(tmp_path, data=data, policy=f"file:{f}", trust_proxy=True)
    stop(httpd)
    viewer = json.loads(_get(httpd, "/api/dashboard", _as("acme"))[1])
    assert viewer["repos"][0]["invariants"]["findings"][0]["routes"] == []
    page = "/api/dashboard?repo=shop&finding=0&generated_at=today&offset=0"
    assert _get(httpd, page, _as("acme"))[0] == 403
    assert viewer["repos"][0]["invariants"]["findings"][0]["count"] == 1          # the count stays
    eng = json.loads(_get(httpd, "/api/dashboard", _as("acme:backend"))[1])
    assert eng["repos"][0]["invariants"]["findings"][0]["routes"][0]["route"] == "orders/"


def test_a_viewer_does_not_get_guard_detail(tmp_path, stop):
    data = copy.deepcopy(DATA)
    data["prs"] = [{"repo": "shop", "number": 7, "review": {"counts": {"crit": 1},
                    "guards": [{"kind": "widened", "text": "guard weakened on write `orders`", "route": "orders/"}]}}]
    f = tmp_path / "p.json"
    f.write_text(json.dumps(dict(copy.deepcopy(POL), access=copy.deepcopy(ROLES))))
    httpd = _start(tmp_path, data=data, policy=f"file:{f}", trust_proxy=True)
    stop(httpd)
    viewer = json.loads(_get(httpd, "/api/dashboard", _as("acme"))[1])
    assert viewer["prs"][0]["review"]["guards"] == []
    eng = json.loads(_get(httpd, "/api/dashboard", _as("acme:backend"))[1])
    assert eng["prs"][0]["review"]["guards"][0]["kind"] == "widened"
