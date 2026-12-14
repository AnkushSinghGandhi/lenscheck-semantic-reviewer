"""Who sees what: the SSO proxy says who you are (headers), lenscheck maps your groups to fixed roles."""
import copy

from lenscheck.server import access
from lenscheck.rules import policy

ACCESS = {"viewer": ["acme"], "engineer": ["acme:backend"], "security": ["acme:security"],
          "lead": ["acme:leads"], "admin": ["acme:lc-admins"]}


def test_identity_is_only_believed_behind_a_trusted_proxy():
    h = {"X-Forwarded-User": "ana", "X-Forwarded-Email": "ana@acme.dev",
         "X-Forwarded-Groups": "acme, acme:backend ,"}
    assert access.identity(h, trust_proxy=True) == {"user": "ana", "email": "ana@acme.dev",
                                                    "groups": ["acme", "acme:backend"]}
    assert access.identity(h, trust_proxy=False) == {"user": None, "email": None, "groups": []}


def test_groups_map_to_fixed_roles_and_roles_add_up():
    m = access.mapping(ACCESS, pii_groups=[], admin_groups=[])
    assert access.roles(["acme"], m) == ["viewer"]
    assert access.roles(["acme", "acme:backend", "acme:security"], m) == ["viewer", "engineer", "security"]
    assert access.roles(["other-org"], m) == []
    assert access.caps(["viewer"]) == ["view"]
    assert access.caps(["engineer"]) == ["risky", "trace", "view"]
    assert access.caps(["security"]) == ["accept_findings", "pii", "risky", "view"]
    assert access.caps(["lead"]) == ["accept_findings", "propose_rules", "risky", "trace", "view"]
    assert access.caps(["admin"]) == ["accept_findings", "edit_access", "pii", "propose_rules", "risky", "trace",
                                       "view"]
    assert access.caps(["viewer", "security"]) == ["accept_findings", "pii", "risky", "view"]
    assert access.caps([]) == []


def test_star_means_anyone_who_got_past_the_proxy():
    m = access.mapping({"viewer": ["*"]}, pii_groups=[], admin_groups=[])
    assert access.roles([], m) == ["viewer"]


def test_without_an_access_section_todays_behaviour_stays():
    open_ = access.mapping(None, pii_groups=[], admin_groups=[])
    assert access.roles([], open_) == ["engineer", "security"]           # laptop: everything but editing
    pii = access.mapping(None, pii_groups=["sec"], admin_groups=[])
    assert access.roles([], pii) == ["engineer"] and "security" in access.roles(["sec"], pii)


def test_env_groups_are_a_break_glass_on_top_of_the_file():
    m = access.mapping(ACCESS, pii_groups=["ir-team"], admin_groups=["root"])
    assert "admin" in access.roles(["root"], m) and "security" in access.roles(["ir-team"], m)


def test_policy_accepts_an_access_section_and_checks_it():
    pol = {"version": 1, "default": {"runner": "actions", "rules": [{"base": "*", "fail_on": "none"}]},
           "access": ACCESS}
    assert policy.validate(pol) == []
    for mutate, expect in [
        (lambda p: p["access"].update(owner=["x"]), "access: unknown role 'owner'"),
        (lambda p: p["access"].update(viewer="acme"), "access.viewer: must be a list of group names"),
        (lambda p: p["access"]["lead"].append("a,b"), "access.lead[1]: group must be"),
        (lambda p: p["access"]["lead"].append(" padded"), "access.lead[1]: group must be"),
        (lambda p: p["access"]["lead"].append(""), "access.lead[1]: group must be"),
        (lambda p: p.update(access=["acme"]), "access: must be an object"),
    ]:
        p = copy.deepcopy(pol)
        mutate(p)
        errs = policy.validate(p)
        assert any(expect in e for e in errs), (expect, errs)
