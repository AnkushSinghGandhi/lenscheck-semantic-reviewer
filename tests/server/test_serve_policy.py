"""Branch rules over HTTP: GET /api/policy shows them; POST proposes a change — by role, CSRF-safe, stale-safe."""
import copy
import json
from http.client import HTTPConnection

from lenscheck.rules import policy
from test_policy import POL, SRC, FakeGitHub
from test_serve_dashboard import _get, _start, stop  # noqa: F401  (stop is a fixture)


def _server(tmp_path, stop, text=None, **cfg):
    tmp_path.mkdir(parents=True, exist_ok=True)
    f = tmp_path / "policy.json"
    f.write_text(text if text is not None else json.dumps(POL))
    cfg.setdefault("policy", f"file:{f}")
    httpd = _start(tmp_path, data={"schema": 1, "repos": []}, **cfg)
    stop(httpd)
    return httpd, f


def _post(httpd, body, headers=None, raw=None):
    c = HTTPConnection("127.0.0.1", httpd.server_address[1])
    h = {"Content-Type": "application/json", "X-Lenscheck": "1", **(headers or {})}
    c.request("POST", "/api/policy", body=raw if raw is not None else json.dumps(body), headers=h)
    r = c.getresponse()
    return r.status, json.loads(r.read() or b"{}")


ADMIN = {"admin_groups": ["leads"], "trust_proxy": True}       # break-glass admin group, no access section
LEAD = {"X-Forwarded-Groups": "eng, leads", "X-Forwarded-Email": "ana@acme.dev"}


def test_get_shows_the_rules_and_who_can_edit(tmp_path, stop):
    httpd, f = _server(tmp_path, stop, **ADMIN)
    code, body = _get(httpd, "/api/policy", LEAD)
    got = json.loads(body)
    assert code == 200 and got["policy"] == POL and got["kind"] == "file" and got["error"] is None
    assert got["can_edit"] is True and got["can_edit_access"] is True
    assert got["editor"] == "ana@acme.dev" and got["pending"] == [] and got["history_url"] is None
    assert json.loads(_get(httpd, "/api/policy", {"X-Forwarded-Groups": "eng"})[1])["can_edit"] is False

    r = json.loads(_get(httpd, "/api/policy?repo=acme/shop&base=release/1", LEAD)[1])["resolved"]
    assert (r["runner"], r["fail_on"], r["pattern"]) == ("bot", "crit", "release/*")


def test_nothing_configured_or_unreadable_is_a_message_not_a_crash(tmp_path, stop):
    httpd = _start(tmp_path / "a", data={"schema": 1, "repos": []})
    stop(httpd)
    got = json.loads(_get(httpd, "/api/policy")[1])
    assert got["source"] is None and got["policy"] is None and got["can_edit"] is False
    assert "LENSCHECK_POLICY" in got["error"]

    httpd, _ = _server(tmp_path / "b", stop, text="{broken", **ADMIN)
    got = json.loads(_get(httpd, "/api/policy", LEAD)[1])
    assert got["policy"] is None and got["error"]


def test_editing_needs_a_role_that_may_propose_rules(tmp_path, stop):
    httpd, f = _server(tmp_path, stop, trust_proxy=True)          # no access section, no admin groups
    assert json.loads(_get(httpd, "/api/policy", LEAD)[1])["can_edit"] is False
    code, _ = _post(httpd, {"policy": POL, "sha": "x"}, LEAD)
    assert code == 403 and json.loads(f.read_text()) == POL


def test_a_forged_group_header_cannot_edit_without_trust_proxy(tmp_path, stop):
    httpd, f = _server(tmp_path, stop, admin_groups=["leads"])
    assert _post(httpd, {"policy": POL, "sha": "x"}, LEAD)[0] == 403


def test_a_cross_site_post_is_refused(tmp_path, stop):
    httpd, f = _server(tmp_path, stop, **ADMIN)
    c = HTTPConnection("127.0.0.1", httpd.server_address[1])
    c.request("POST", "/api/policy", body=json.dumps({"policy": POL}),
              headers={"Content-Type": "text/plain", **LEAD})        # what a plain HTML form can send
    assert c.getresponse().status in (403, 415)
    assert _post(httpd, {"policy": POL}, {**LEAD, "X-Lenscheck": ""})[0] == 403


def test_saves_are_validated_and_stale_ones_refused(tmp_path, stop):
    httpd, f = _server(tmp_path, stop, **ADMIN)
    sha = json.loads(_get(httpd, "/api/policy", LEAD)[1])["sha"]

    bad = copy.deepcopy(POL)
    bad["repos"]["Acme/Shop"]["rules"].pop()                          # no catch-all
    code, got = _post(httpd, {"policy": bad, "sha": sha}, LEAD)
    assert code == 400 and any('"*"' in e for e in got["errors"])
    assert _post(httpd, None, LEAD, raw="{nope")[0] == 400

    new = copy.deepcopy(POL)
    new["default"]["rules"][0]["fail_on"] = "violation"
    code, got = _post(httpd, {"policy": new, "sha": sha}, LEAD)
    assert code == 200 and got["saved"] is True and json.loads(f.read_text()) == new

    code, got = _post(httpd, {"policy": POL, "sha": sha}, LEAD)       # loaded before the save above
    assert code == 409 and "reload" in got["error"]


def test_a_github_source_opens_a_pr_signed_by_the_editor(tmp_path, stop):
    gh = FakeGitHub(POL)
    httpd, _ = _server(tmp_path, stop, policy=SRC, policy_http=gh, **ADMIN)
    got = json.loads(_get(httpd, "/api/policy", LEAD)[1])
    assert got["kind"] == "github" and got["sha"] == "s1" and [p["number"] for p in got["pending"]] == [12]
    assert got["history_url"] == "https://github.com/acme/ci/commits/master/lenscheck-policy.json"

    new = copy.deepcopy(POL)
    new["repos"]["Acme/Shop"]["rules"][0]["fail_on"] = "crit"
    code, res = _post(httpd, {"policy": new, "sha": "s1"}, LEAD)
    assert code == 200 and res["pr"] == 12 and res["url"].endswith("/pull/12")
    pr = next(b for m, u, b in gh.calls if (m, u) == ("POST", "repos/acme/ci/pulls"))
    assert "ana@acme.dev" in pr["body"]


def test_the_token_gate_covers_the_policy_api(tmp_path, stop):
    httpd, _ = _server(tmp_path, stop, token="t", **ADMIN)
    assert _get(httpd, "/api/policy", LEAD)[0] == 401
    assert _post(httpd, {"policy": POL, "sha": "x"}, LEAD)[0] == 401


ROLES = {"viewer": ["*"], "lead": ["acme:leads"], "admin": ["acme:admins"]}
LEAD_ONLY = {"X-Forwarded-Groups": "acme:leads", "X-Forwarded-Email": "lee@acme.dev"}
ADMIN_ONLY = {"X-Forwarded-Groups": "acme:admins", "X-Forwarded-Email": "ada@acme.dev"}


def _roles_server(tmp_path, stop, **cfg):
    pol = copy.deepcopy(POL)
    pol["access"] = copy.deepcopy(ROLES)
    pol["monitor"] = ["acme/shop"]
    return _server(tmp_path, stop, text=json.dumps(pol), trust_proxy=True, **cfg) + (pol,)


def test_a_lead_edits_branch_rules_but_not_roles_or_repos(tmp_path, stop):
    httpd, f, pol = _roles_server(tmp_path, stop)
    got = json.loads(_get(httpd, "/api/policy", LEAD_ONLY)[1])
    assert got["can_edit"] is True and got["can_edit_access"] is False

    rules = copy.deepcopy(pol)
    rules["default"]["rules"][0]["fail_on"] = "crit"
    code, res = _post(httpd, {"policy": rules, "sha": got["sha"]}, LEAD_ONLY)
    assert code == 200 and res["saved"] is True
    sha = res["sha"]

    roles = copy.deepcopy(rules)
    roles["access"]["admin"].append("acme:leads")                     # a lead making leads admins
    code, res = _post(httpd, {"policy": roles, "sha": sha}, LEAD_ONLY)
    assert code == 403 and "admin" in res["error"]
    repos = copy.deepcopy(rules)
    repos["monitor"].append("acme/billing")
    assert _post(httpd, {"policy": repos, "sha": sha}, LEAD_ONLY)[0] == 403
    assert json.loads(f.read_text()) == rules                         # the refused ones wrote nothing


def test_an_admin_edits_roles_and_repos_and_a_viewer_edits_nothing(tmp_path, stop):
    httpd, f, pol = _roles_server(tmp_path, stop)
    viewer = {"X-Forwarded-Groups": "acme"}
    got = json.loads(_get(httpd, "/api/policy", viewer)[1])
    assert got["can_edit"] is False and got["policy"] == pol          # everyone with a role can read it
    assert _post(httpd, {"policy": pol, "sha": got["sha"]}, viewer)[0] == 403

    new = copy.deepcopy(pol)
    new["monitor"].append("acme/billing")
    new["access"]["lead"].append("acme:security")
    code, res = _post(httpd, {"policy": new, "sha": got["sha"]}, ADMIN_ONLY)
    assert code == 200 and json.loads(f.read_text()) == new


def test_monitored_repos_must_come_from_the_allowed_orgs(tmp_path, stop):
    httpd, f, pol = _roles_server(tmp_path, stop, allowed_orgs=["acme"])
    sha = json.loads(_get(httpd, "/api/policy", ADMIN_ONLY)[1])["sha"]
    new = copy.deepcopy(pol)
    new["monitor"].append("someone-else/repo")
    code, res = _post(httpd, {"policy": new, "sha": sha}, ADMIN_ONLY)
    assert code == 400 and any("someone-else/repo" in e and "acme" in e for e in res["errors"])
    new["monitor"][-1] = "ACME/billing"                               # org names ignore case
    assert _post(httpd, {"policy": new, "sha": sha}, ADMIN_ONLY)[0] == 200


def test_no_policy_configured_means_nothing_to_save(tmp_path, stop):
    httpd = _start(tmp_path, data={"schema": 1, "repos": []}, admin_groups=["*"])
    stop(httpd)
    code, res = _post(httpd, {"policy": POL, "sha": None})
    assert code == 404 and "LENSCHECK_POLICY" in res["error"]



def test_only_an_admin_may_replace_an_unreadable_rules_file(tmp_path, stop):
    httpd, f, pol = _roles_server(tmp_path, stop)
    assert json.loads(_get(httpd, "/api/policy", LEAD_ONLY)[1])["can_edit"] is True   # roles now cached
    f.write_text("{broken")                                  # the file breaks while the lead still has a role
    no_roles = copy.deepcopy(pol)
    del no_roles["access"], no_roles["monitor"]              # with no file to compare, nothing looks changed
    code, res = _post(httpd, {"policy": no_roles, "sha": policy.blob_sha(b"{broken")}, LEAD_ONLY)
    assert code == 403 and "admin" in res["error"] and f.read_text() == "{broken"
    code, _ = _post(httpd, {"policy": pol, "sha": policy.blob_sha(b"{broken")}, ADMIN_ONLY)
    assert code == 200 and json.loads(f.read_text()) == pol
