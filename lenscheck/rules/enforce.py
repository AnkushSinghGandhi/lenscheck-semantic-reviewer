"""
Milestone 5 — enforce a confirmed invariant corpus against a PR (base → head).

Re-evaluates each confirmed invariant on both snapshots and reports the *deltas* a PR review
cares about:

  🔴 NEW VIOLATION   a subject the PR added/changed now breaks the invariant (not baselined)
  🔴 WEAKENING       the definition of "acceptable" expanded — a new egress destination, or a
                     newly-permitted exception. Per the design docs this is a first-class event,
                     rendered MORE prominently than the code that motivated it (ratchet guard).
  🟢 RESOLVED        a baselined exception no longer violates (candidate to drop from baseline)
  ✓ HELD             invariant still satisfied

Nothing asserts safety beyond what the facts show; "auth unspecified" subjects are reported as
violations-to-check, not proven breaches.
"""
from lenscheck.rules.invariants import (eval_auth_before_write, eval_auth_by_group, eval_pii_egress, ext_dests)

CRIT, HIGH, MED, LOW = "🔴", "🟠", "🟡", "🟢"
SEV = {"critical": CRIT, "high": HIGH, "medium": MED, "low": LOW}

RULES_DOC = "https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/blob/main/RULES.md"
# the weakness each baseline invariant guards against: (CWE, OWASP Top 10:2021 category)
STANDARDS = {"auth-before-write": ("CWE-306", "A07:2021"),
             "pii-egress-authed": ("CWE-359", "A01:2021"),
             "external-egress-allowlist": ("CWE-201", "A01:2021")}


def rule_anchor(inv_id):
    """RULES.md section for an invariant id; mined `auth-group:<x>` ids share one section."""
    return str(inv_id).split(":")[0]


def _violators(inv_id, eps):
    """(route, why, location) triples that violate invariant `inv_id` in snapshot `eps`."""
    if inv_id == "auth-before-write":
        return eval_auth_before_write(eps)["auth-before-write"][2]
    if inv_id == "pii-egress-authed":
        return eval_pii_egress(eps)["pii-egress-authed"][2]
    if inv_id.startswith("auth-group:"):
        return eval_auth_by_group(eps).get(inv_id, (0, 0, []))[2]
    return []


# each team rule said plainly: (short title, what the rule asks for). A rule without an entry keeps its
# own statement as the title.
_PLAIN = {
    "pii-egress-authed": ("Personal data reachable without login",
                          "an endpoint that reads personal data and sends it out (in the response, to an "
                          "outside service or to a background job) must require login."),
    "auth-before-write": ("Database write without login",
                          "an endpoint that writes to the database must require login."),
    "external-egress-allowlist": ("Calls an outside address that is not approved",
                                  "the app may only send data to outside addresses on the approved list."),
}


def plain_rule(f):
    """(title, the rule in one plain sentence) for a finding."""
    rid = f.get("id") or ""
    if rid.startswith("auth-group:"):
        g = rid.split(":", 1)[1] or "/"
        return (f"Endpoint under {g} without login",
                f"every endpoint under {g} must require login, like the others there already do.")
    return _PLAIN.get(rid, (f.get("stmt", ""), ""))


def _all_dests(eps):
    out = set()
    for e in eps:
        out |= ext_dests(e)
    return out


def enforce(corpus, base_eps, head_eps, accepted=None):
    findings = []
    for inv in corpus:
        if not inv.get("confirmed"):
            continue
        sev = SEV.get(inv.get("severity"), MED)
        stmt = inv["statement"]
        first = len(findings)
        findings += _check(inv, sev, stmt, base_eps, head_eps, accepted=accepted)
        for f in findings[first:]:
            f["id"] = inv["id"]          # the rule's identity; kind is only its status this run

    order = {"NEW VIOLATION": 0, "WEAKENING": 0, "STILL-OUT": 2, "STILL-VIOLATING": 2,
             "ACCEPTED": 3, "RESOLVED": 3, "HELD": 4}
    findings.sort(key=lambda f: order.get(f["kind"], 5))
    return findings


def _check(inv, sev, stmt, base_eps, head_eps, accepted=None):
    """The findings of one confirmed invariant (base → head)."""
    findings = []

    if inv["id"] == "external-egress-allowlist":
        allowed = set(inv.get("observed", {}).get("destinations", []))
        base_d, head_d = _all_dests(base_eps), _all_dests(head_eps)
        new = sorted((head_d - allowed) - base_d)          # introduced by this PR
        preexisting = sorted((head_d - allowed) & base_d)
        if new:
            findings.append(dict(kind="WEAKENING", sev=CRIT, stmt=stmt,
                                 detail=f"egress allowlist would expand — new destination(s) "
                                        f"not among the {len(allowed)} approved: {', '.join(new)}",
                                 dests=new, locs=[]))
        elif preexisting:
            findings.append(dict(kind="STILL-OUT", sev=MED, stmt=stmt,
                                 detail=f"unapproved destination(s) present (pre-existing): "
                                        f"{', '.join(preexisting)}", locs=[]))
        else:
            findings.append(dict(kind="HELD", sev=LOW, stmt=stmt, detail="", locs=[]))
        return findings

    baseline = {e["route"] for e in inv.get("baseline_exceptions", [])}
    base_v = {r for (r, _, _) in _violators(inv["id"], base_eps)}
    head_v = _violators(inv["id"], head_eps)
    head_routes = {r for (r, _, _) in head_v}

    new_viol = [(r, w, loc) for (r, w, loc) in head_v if r not in baseline and r not in base_v]
    still = [(r, w, loc) for (r, w, loc) in head_v if r not in baseline and r in base_v]

    acc = {route: e for (rule, route), e in (accepted or {}).items() if rule == inv["id"]}
    accepted_rows = []

    def _accept(rows):
        kept = []
        for route, why, where in rows:
            e = acc.get(route)
            if e is None or route in baseline:
                kept.append((route, why, where))
                continue
            note = (f"accepted by {e.get('by') or 'someone'}"
                    + (f" until {e['until']}" if e.get("until") else "")
                    + f": {e['reason']}")
            accepted_rows.append((route, note, where))
        return kept

    new_viol = _accept(new_viol)
    still = _accept(still)
    resolved = [e for e in inv.get("baseline_exceptions", []) if e["route"] not in head_routes]

    if new_viol:
        findings.append(dict(kind="NEW VIOLATION", sev=sev, stmt=stmt,
                             detail=f"{len(new_viol)} endpoint(s) introduced/changed by this PR "
                                    f"break this invariant",
                             rows=new_viol,
                             locs=[f"{r} — {w} @ {loc}" for (r, w, loc) in new_viol]))
    if still:
        findings.append(dict(kind="STILL-VIOLATING", sev=MED, stmt=stmt,
                             detail=f"{len(still)} pre-existing violation(s) (not this PR)",
                             rows=still, locs=[]))
    if accepted_rows:
        findings.append(dict(kind="ACCEPTED", sev=LOW, stmt=stmt,
                             detail=f"{len(accepted_rows)} violation(s) accepted",
                             rows=accepted_rows,
                             reasons={route: e["reason"] for route, e in acc.items()
                                      if any(row[0] == route for row in accepted_rows)},
                             locs=[]))
    if resolved:
        findings.append(dict(kind="RESOLVED", sev=LOW, stmt=stmt,
                             detail=f"{len(resolved)} baselined exception(s) no longer violate",
                             locs=[e["route"] for e in resolved]))
    if not (new_viol or still or resolved or accepted_rows):
        findings.append(dict(kind="HELD", sev=LOW, stmt=stmt, detail="", locs=[]))
    return findings


def render_section(findings):
    """Markdown block to prepend above the semantic-change list."""
    if not findings:
        return ""
    alerts = [f for f in findings if f["kind"] in ("NEW VIOLATION", "WEAKENING")]
    held = [f for f in findings if f["kind"] == "HELD"]
    L = ["## 🛡 Invariants"]
    if alerts:
        L.append(f"**{len(alerts)} invariant alert(s)** — a confirmed property of this codebase "
                 "is affected by this PR:\n")
    for f in findings:
        if f["kind"] == "HELD":
            continue
        icon = {"NEW VIOLATION": "🔴 NEW VIOLATION", "WEAKENING": "🔴 WEAKENING",
                "STILL-VIOLATING": "🟡 pre-existing", "STILL-OUT": "🟡 pre-existing",
                "RESOLVED": "🟢 RESOLVED", "ACCEPTED": "✅ ACCEPTED"}.get(f["kind"], f["kind"])
        why = ""
        if f.get("id"):
            cwe = STANDARDS.get(f["id"], ("",))[0]
            why = f" · {cwe + ' · ' if cwe else ''}[why?]({RULES_DOC}#{rule_anchor(f['id'])})"
        title, rule = plain_rule(f)
        L.append(f"- **{icon} — {title}**{why}")
        if rule:
            L.append(f"    - Team rule: {rule}" + (f" (`{f['stmt']}`)" if title != f["stmt"] else ""))
        if f["detail"]:
            L.append(f"    - {f['detail']}")
        if f["kind"] == "ACCEPTED":
            for route, note, _where in (f.get("rows") or []):
                L.append(f"    - `{route}` — {note}")
        else:
            for loc in (f.get("locs") or []):
                L.append(f"    - `{loc}`")
    if held:
        L.append(f"- ✓ {len(held)} other confirmed invariant(s) held.")
    L.append("")
    return "\n".join(L)
