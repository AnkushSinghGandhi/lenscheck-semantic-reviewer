#!/usr/bin/env python3
"""Authentication is the SSO proxy's job: it sets X-Forwarded-User/-Email/-Groups.
This module maps those groups to the fixed Lenscheck roles and their capabilities."""
from lenscheck.rules.policy import ROLES

CAPS = {"viewer":   ("view",),
        "engineer": ("view", "risky", "trace"),
        "security": ("view", "risky", "pii", "accept_findings"),
        "lead":     ("view", "risky", "trace", "propose_rules", "accept_findings"),
        "admin":    ("view", "risky", "trace", "pii", "propose_rules", "edit_access", "accept_findings")}
FAIL_CLOSED = {"viewer": ["*"]}   # the policy is set but unreadable: everyone may only look at counts


def identity(headers, trust_proxy):
    """Who the trusted proxy says this is; forged headers are ignored when it is not trusted."""
    if not trust_proxy:
        return {"user": None, "email": None, "groups": []}
    user = headers.get("X-Forwarded-User") or headers.get("X-Forwarded-Preferred-Username") or None
    email = headers.get("X-Forwarded-Email") or None
    groups = [g.strip() for g in (headers.get("X-Forwarded-Groups") or "").split(",")]
    return {"user": user, "email": email, "groups": [g for g in groups if g]}


def mapping(section, pii_groups, admin_groups):
    """The policy's access section → {role: [groups]}; no section keeps the legacy open behaviour."""
    if section is None:
        m = {"engineer": ["*"], "security": list(pii_groups) or ["*"]}
    else:
        m = {r: list(section.get(r) or []) for r in ROLES}
        m["security"] += list(pii_groups)
    m.setdefault("admin", [])
    m["admin"] += list(admin_groups)          # env break-glass applies on top of any policy
    return m


def roles(groups, m):
    """The roles this identity holds, in canonical order."""
    return [r for r in ROLES if any(g == "*" or g in groups for g in m.get(r) or [])]


def caps(roles, legacy=False):
    """The union of the capabilities of `roles`, sorted. Without a roles section only a break-glass
    admin may propose, edit access or accept findings."""
    out = {c for r in roles for c in CAPS.get(r, ())}
    if legacy and "admin" not in roles:
        out -= {"propose_rules", "edit_access", "accept_findings"}
    return sorted(out)
