"""The human-readable outputs of `lenscheck review`: the Markdown full report and the short PR comment.
Pure rendering over the change records `diff.py` builds — no git, no analysis."""
import re
import sys

from lenscheck.engine.analyzer import CONFIG_LOGIN, CONFIG_PATH
from lenscheck.review.diff import CRIT, HIGH, MED, LOW, _dedupe, _kind, _plural, egress_payload, is_open, items, norm
from lenscheck.rules import enforce as enforce_mod
from lenscheck.rules.invariants import ext_dests


def render_egress_section(groups, only_routes=None, cap=8):
    """Markdown for the shared-egress groups. `only_routes` keeps just groups touching those routes
    (so a PR report shows only egress the change participates in); None shows all (full-repo view)."""
    rows = [g for g in egress_payload(groups, only_routes) if g["dest"] != "?"]   # unknown addresses aren't one place
    if not rows:
        return ""
    flag = {"partial": " (⚠ partial: part of the address is built at runtime)",
            "unresolved": " (address not worked out)", "ok": ""}
    L = ["### 🌐 Outside services these changes call\n",
         "_Each address below is called by several endpoints. Check the address once and it covers all of "
         "them." + (" **Bold** routes are part of this change._\n" if only_routes else "_\n")]
    for g in rows[:cap]:
        routes = g["routes"]
        shown = ", ".join(f"**{_route_label(r)}**" if only_routes and r in only_routes else _route_label(r)
                          for r in routes[:12])
        L.append(f"- `{g['dest']}`{flag[g['status']]}: {g['count']} endpoints")
        L.append("    " + shown + (f" +{len(routes) - 12} more" if len(routes) > 12 else ""))
    return "\n".join(L)


def render_intent_section(contradictions):
    """Markdown block — declared intent vs. observed behavior. Sits beside the invariant panel."""
    if not contradictions:
        return ""
    claim = contradictions[0]["claim"]
    L = ["## 🎭 Intent vs. behavior",
         f"**The PR describes itself as _{claim}_, but the facts disagree** — "
         f"{_plural(len(contradictions), 'contradiction')}:\n"]
    for c in contradictions:
        L.append(f"- {c['sev']} {c['why']}")
    L.append("\n_Declared intent = the PR title/description; each line is derived from Lenscheck's own "
             "facts (traceable to `file:line`), not an LLM reading the diff._\n")
    return "\n".join(L)


def _mm_id(s):
    return ("N" + re.sub(r"[^A-Za-z0-9]", "", str(s))[:24]) or "N"


def _mm_label(s):
    """Sanitize text for a Mermaid message label (no `;` `#` newlines, no `->` arrow confusion)."""
    return re.sub(r"[;#`\n<>|]", " ", str(s).replace("->", "→")).strip() or "?"


def mermaid_sequence(changes, cap=12):
    """A Mermaid `sequenceDiagram` of the PR's before→after flow — built from our own facts, not an
    LLM drawing. Wrapped in a ```mermaid fence so GitHub renders it inline in the PR comment.
    Only changed endpoints (new / changed / removed) participate; capped so large PRs stay legible."""
    drawn = [c for c in changes if c["kind"] in ("NEW ENDPOINT", "CHANGED", "REMOVED ENDPOINT")]
    if not drawn:
        return ""
    tag = {"NEW ENDPOINT": "🆕", "REMOVED ENDPOINT": "➖"}
    L = ["```mermaid", "sequenceDiagram", "    participant Client"]
    seen = set()
    for c in drawn[:cap]:
        ep = c["ep"]
        hid = _mm_id(ep.handler or c["route"])
        if hid not in seen:
            L.append(f"    participant {hid} as {_mm_label(ep.handler or c['route'])}")
            seen.add(hid)
        meth = ",".join(ep.methods) or "?"
        L.append(f"    Client->>{hid}: {tag.get(c['kind'], c['sev'])} {_mm_label(meth)} "
                 f"{_mm_label(c['route'] or '/')}")
        for t in sorted(items(ep, "e3_db_tables")):
            name, _, kind = t.partition(":")
            L.append(f"    {hid}->>Database: {_mm_label((kind or 'access') + ' ' + name)}")
        for x in sorted(items(ep, "e4_external")):
            L.append(f"    {hid}->>External: {_mm_label(x.split(' -> ', 1)[-1])}")
    L.append("```")
    return "\n".join(L)


def _short(s, n=100):
    s = str(s or "")
    return s if len(s) <= n else s[:n - 1] + "…"


def _anchor(c, main=""):
    """The one file:line a reviewer should open for a change: where its main finding happens (a fact named in `main`,
    its first `sub` line), else its first fact, else the handler."""
    facts = set(main.split(": ", 1)[1].split(", ")) if ": " in main else set()
    for fact, _, where in sorted((loc.partition(" @ ") for loc in (c.get("locs") or [])),
                                 key=lambda p: norm(p[0]) not in facts):
        if where:
            return where
    ep = c.get("ep")
    return f"{ep.file}:{ep.line}" if ep is not None else ""


def _verdict(changes, findings, contradictions, guards=()):
    """(emoji, headline, reason line) — the one-glance answer at the top of the comment."""
    alerts = [f for f in findings if f.get("kind") in ("NEW VIOLATION", "WEAKENING")]
    crit = [c for c in changes if c["sev"] == CRIT]
    high = [c for c in changes if c["sev"] == HIGH]
    med = [c for c in changes if c["sev"] == MED]
    loose = [g for g in guards if g.get("kind") in ("removed", "widened")]   # advisory, 🟠-worthy
    gchanged = [g for g in guards if g.get("kind") == "changed"]
    bits = []
    if alerts:
        bits.append(f"{len(alerts)} invariant alert" + ("s" if len(alerts) != 1 else ""))
    if contradictions:
        bits.append(f"{len(contradictions)} intent mismatch" + ("es" if len(contradictions) != 1 else ""))
    if guards:
        bits.append(f"{len(guards)} guard change" + ("s" if len(guards) != 1 else ""))
    sev = [f"{len(crit)} 🔴" for _ in [0] if crit] + [f"{len(high)} 🟠" for _ in [0] if high]
    if sev:
        bits.append(" / ".join(sev) + " change" + ("s" if len(crit) + len(high) != 1 else ""))
    total = len(changes)
    if alerts or crit or contradictions:
        return CRIT, "Behavior change needs review", " · ".join(bits)
    if high or loose:
        return HIGH, "Check these behavior changes", " · ".join(bits)
    if med or gchanged:
        return MED, "New behavior — give it a look", " · ".join(bits) or f"{total} behavior change" + ("s" if total != 1 else "")
    tail = (f"{total} refactor / low-risk change" + ("s" if total != 1 else "")) if total else "no behavior changes"
    return LOW, "Looks safe — no risky behavior change", tail


def _top_findings(changes, findings, contradictions, guards=(), n=3):
    """What to look at first: intent mismatches, then invariant alerts, then weakened guards, then changes."""
    out = []
    for c in contradictions:                     # `why` already reads "claims X, but does Y `route` @ `loc`"
        out.append(f'🔴 intent — {_short(c.get("why", ""), 150)}')
    for f in findings:
        if f.get("kind") not in ("NEW VIOLATION", "WEAKENING"):
            continue
        rows = f.get("rows") or []
        route, _, where = (rows[0] if rows else ("", "", ""))
        txt = f'{f.get("sev", CRIT)} {enforce_mod.plain_rule(f)[0]}'
        txt += f" — {_route_label(route)}" if route else ""
        txt += f" — look at `{where}`" if where else ""
        out.append(txt)
    for g in guards:
        txt = f'{g.get("sev", MED)} {g.get("text", "")} on `{g.get("route", "")}`'
        txt += f" — verify `{g['loc']}`" if g.get("loc") else ""
        out.append(txt)
    order = {CRIT: 0, HIGH: 1, MED: 2, LOW: 3}
    for c in sorted(changes, key=lambda c: order.get(c["sev"], 9)):
        anchor = _anchor(c)
        txt = f'{c["sev"]} {_change_title(c)} — {_plain_why(c)}'
        txt += f" — look at `{anchor}`" if anchor else ""
        txt += f" · {c['blast']} other endpoints share its data" if c.get("blast") else ""
        out.append(txt)
    return out[:n]


def _md(text):
    """Plain text safe for GitHub markdown: no code marks, escaped markdown and angle brackets."""
    out = []
    for ch in str(text or ""):
        if ch == "`":
            continue
        if ch in "\\*_[]|~":
            out.append("\\" + ch)
        elif ch == "<":
            out.append("&lt;")
        elif ch == ">":
            out.append("&gt;")
        else:
            out.append(ch)
    return "".join(out)


def _route_label(route, methods=()):
    s = re.sub(r"<(?:\w+:)?(\w+)>", r"{\1}", str(route or ""))
    if not s.startswith("/") and not re.match(r"^[a-z]+:", s):
        s = "/" + s
    if methods:
        s = ",".join(methods) + " " + s
    return _md(s)


def _link(where, blob=None):
    where = str(where or "")
    if not where:
        return ""
    path, sep, line = where.rpartition(":")
    if sep and line.isdigit():
        text = "/".join(path.split("/")[-3:]) + ":" + line
        text_md = _md(text)
        if blob:
            return f"[{text_md}]({blob}{path}#L{line})"
        return text_md
    return _md("/".join(where.split("/")[-3:]))


def _human(s):
    return _upper_first(_md(re.sub(r":(read|write)\b", "", str(s or ""))))


def _upper_first(s):
    return s[:1].upper() + s[1:] if s else s


# how much the PR comment shows before pointing at the full report
SHOW_ITEMS = 10          # "Check these" and "Also changed" items each
SHOW_ROUTES = 8          # routes named per item
SHOW_DETAIL = 300        # chars of an item's one-line reason


def _routes_text(routes):
    if not routes:
        return ""
    shown = ", ".join(routes[:SHOW_ROUTES])
    if len(routes) > SHOW_ROUTES:
        shown += f" +{len(routes) - SHOW_ROUTES} more"
    return shown


def _plain_sub(sub):
    """One raw 'new external call: requests.post -> settings.X' fact as plain-language lines, one per
    thing (so nothing hides behind '+2 more'). Unknown shapes pass through unchanged."""
    head, _, rest = str(sub).partition(": ")
    items = [i.strip() for i in rest.split(", ") if i.strip()]
    if head == "new external call" and items:
        out = []
        for i in items:
            fn, _, dest = i.partition(" -> ")
            verb = fn.rsplit(".", 1)[-1].upper()
            out.append(f"New external call: {verb} request to {dest}" if dest and verb in
                       ("GET", "POST", "PUT", "PATCH", "DELETE") else f"New external call: {i}")
        return out
    if head == "new async dispatch" and items:
        return [f"New background task: {i.partition(' -> ')[2] or i}" for i in items]
    if head == "new PII signal" and items:
        fields = sorted({re.split(r"\s*(?:→|->)\s*", i)[0] for i in items})
        out = sorted({re.split(r"\s*(?:→|->)\s*", i)[1] for i in items if re.search(r"→|->", i)})
        return [f"New personal data: {', '.join(fields)}" + (f" (can leave the app via {', '.join(out)})" if out else "")]
    return [str(sub)]


def _auth_line(ep):
    """Who can call a new endpoint, in one plain line."""
    if _kind(ep) != "http":
        return "Not reachable over the web (runs in the background)"
    e = ep.e2_auth
    if e.status == "?":
        return "⚠️ Could not tell whether login is required — verify"
    if is_open(ep):
        return "🔓 Open to the public: no login needed"
    return "🔒 Login required" + (f" ({_md(', '.join(e.items))})" if e.items else "") + \
        (" — only because your Lenscheck config says so" if (e.note or "").startswith(CONFIG_LOGIN) else "")


_KIND = {"CHANGED": "Changed", "NEW ENDPOINT": "New endpoint", "REMOVED ENDPOINT": "Removed endpoint",
         "REFACTOR": "Renamed, same behaviour"}
_EDGE_WORDS = [("e2_auth", "Login check"), ("e3_db_tables", "Database"), ("e4_external", "Outside calls"),
               ("e5_async", "Background jobs"), ("e6_pii", "Personal data"), ("e7_cache", "Cache")]
# the analyzer's short notes, said plainly (longest first: one key can sit inside another)
_PLAIN_NOTE = [
    ("pattern-detected; not in a Celery-only view", "found from the .delay() / .apply_async() call pattern"),
    ("write hidden in manager/service", "some of this happens inside a helper or service; lenscheck followed "
                                        "the calls to find it"),
    ("no permission_classes and no DRF default resolvable", "could not tell whether login is required"),
    ("the REST_FRAMEWORK settings are built at runtime", "the DRF settings are built at runtime, so the default "
                                                         "login rule could not be read"),
    ("dest partially resolved", "part of the address is built at runtime"),
    ("dest unresolved", "lenscheck could not work out the address"),
    ("host in settings", "the address comes from settings, not from the code"),
    ("via helper", "used inside a helper"),
    ("indirect", "it happens inside a helper, not in the handler itself"),
]


def _change_title(c):
    """'Changed: GET,POST /campaigns/' — what happened, to which endpoint."""
    ep = c.get("ep")
    return f"{_KIND.get(c['kind'], c['kind'].title())}: " \
           f"{_route_label(c.get('route', ''), getattr(ep, 'methods', None) or ())}"


# analyzer reasons → plain words (report text only; the JSON keeps the raw reason)
_PLAIN_REASON = [("exposes a PII path with open/unspecified auth",
                  "returns personal data, and it is open or its login check is unclear"),
                 ("*unauthenticated* endpoint performs DB writes", "endpoint writes to the database with no login check"),
                 ("handler not resolved in repo (library/external view)",
                  "lenscheck could not find its code (a library or external view)"),
                 ("off-platform", "outside the app"), ("PII", "personal data"), ("a DB write", "a database write"),
                 ("money/payment path", "payment path")]


def _say_plainly(text):
    for key, plain in _PLAIN_REASON:
        text = text.replace(key, plain)
    return text


def _plain_reasons(c):
    return [_human(_say_plainly(p)) for s in (c.get("sub") or [c.get("why", "")]) for p in _plain_sub(s)]


def _plain_why(c):
    """The first reason, and how many more there are (cut whole, never mid-word)."""
    rs = _plain_reasons(c)
    return rs[0] + (f" (+{len(rs) - 1} more)" if len(rs) > 1 else "") if rs else ""


def _plain_fact(fact):
    """One fact ('requests.post -> X (via call)', 'Lead:write', 'email → requests.post') in plain words."""
    f = str(fact).replace(" (via call)", "").strip()
    m = re.match(r"^([\w<>]+):(read|write)$", f)
    if m:
        what = "an object of unknown type" if m.group(1) == "<instance>" else f"`{m.group(1)}`"
        return f"{'reads' if m.group(2) == 'read' else 'writes'} {what}"
    if " → " in f:
        field, _, sink = f.partition(" → ")
        return f"personal data `{field}` goes to " + ("the response" if sink == "response" else f"`{sink}`")
    if " -> " in f:
        fn, _, dest = f.partition(" -> ")
        verb = fn.rpartition(".")[2]
        if verb in ("delay", "apply_async", "send_task") or fn == "threading.Thread":
            return f"starts background job `{dest}`"
        if verb.upper() in ("GET", "POST", "PUT", "PATCH", "DELETE"):
            return f"{verb.upper()} request to `{dest}`"
        return f"calls `{fn}` → `{dest}`"
    m = re.fullmatch(r"reads (\w+)", f)
    if m:
        return f"reads `{m.group(1)}` (a table about people)"
    if re.fullmatch(r"\w+", f):
        return f"personal data field `{f}`"
    return f"`{f}`"


def _plain_note(note):
    for key, plain in _PLAIN_NOTE:
        note = note.replace(key, plain)
    return note


def _auth_short(ep):
    if _kind(ep) != "http":
        return "background only"
    if ep.e2_auth.status == "?":
        return "⚠️ unknown"
    return "🔓 anyone" if is_open(ep) else "🔒 logged-in users"


def _unsure(ep):
    """What lenscheck could not fully confirm for this endpoint, in plain words."""
    out = []
    for edge, label in _EDGE_WORDS:
        e = getattr(ep, edge, None)
        if e is None or e.status not in ("⚠", "?") or not (e.items or e.note):
            continue
        if edge == "e2_auth" and _kind(ep) != "http":
            continue
        out.append(f"{label}: " + (_plain_note(e.note) if e.note else "not fully confirmed, check by hand"))
    if getattr(ep, "follow_stop", "") in ("ceiling", "budget"):
        out.append(f"Lenscheck stopped following calls at its {ep.follow_stop} limit (depth {ep.follow_depth}), "
                   "so facts deeper down may be missing")
    return out


def _touches(ep):
    """Everything the endpoint does now, old and new, one line per kind."""
    tables = getattr(ep, "tables", {}) or {}

    def model(m):
        if m == "<instance>":
            return "an object of unknown type"
        t = tables.get(m, {}).get("table")
        return f"`{m}`" + (f" ({t})" if t else "")
    db = sorted(items(ep, "e3_db_tables"))
    rows = [("Reads", [model(x.rsplit(":", 1)[0]) for x in db if x.endswith(":read")]),
            ("Writes", [model(x.rsplit(":", 1)[0]) for x in db if x.endswith(":write")]),
            ("Calls out", [_plain_fact(x) for x in sorted(items(ep, "e4_external"))]),
            ("Background jobs", [_plain_fact(x) for x in sorted(items(ep, "e5_async"))]),
            ("Cache", [f"`{x}`" for x in sorted(items(ep, "e7_cache"))]),
            ("Personal data", [_plain_fact(x) for x in sorted(items(ep, "e6_pii"))])]
    return [f"- **{k}:** " + ", ".join(v) for k, v in rows if v]


def _change_section(c):
    ep = c["ep"]
    new = c["kind"] == "NEW ENDPOINT"
    L = [f"### {c['sev']} {_change_title(c)}", f"Handler `{ep.handler}` at `{ep.file}:{ep.line}`", ""]
    L.append("**What went away**" if c["kind"] == "REMOVED ENDPOINT" else "**What's new**")
    L += [f"- {r}" for r in _plain_reasons(c)]
    if c.get("detail") and not c["detail"].startswith("auth:"):     # auth has its own line below
        L.append(f"- {c['detail']}")
    L.append(f"\n**Who can call it:** {_auth_line(ep)}")
    if c.get("blast"):
        L.append(f"\n**Shared data:** {c['blast']} other endpoints use the same tables or services. If this "
                 "change breaks something, check them too.")
    where = {}
    for loc in _dedupe(c.get("locs") or []):
        fact, _, w = loc.partition(" @ ")
        where.setdefault(w, []).append(_plain_fact(fact))
    if where:
        L.append("\n**Where to look**")
        L += [f"- `{w}`: " + "; ".join(_dedupe(fs)) for w, fs in where.items() if w]
    unsure = _unsure(ep)
    if unsure:
        L.append("\n**Not 100% sure**")
        L += [f"- {u}" for u in unsure]
    touches = _touches(ep)
    if touches and new:
        L.append("\n**What it does**")
        L += touches
    elif touches:
        L += ["\n<details><summary>Everything this endpoint does now (old and new)</summary>\n"] + touches + \
             ["\n</details>"]
    L.append("")
    return L


def _violation_line(rule_id, row, changes):
    """One endpoint that breaks a rule: who can call it, and the data that makes the rule apply."""
    route, auth = (list(row) + ["", ""])[:2]
    ep = next((c["ep"] for c in changes if c.get("route") == route and c.get("ep") is not None), None)
    what = []
    if ep is not None and rule_id == "pii-egress-authed":
        for x in sorted(items(ep, "e6_pii")):
            field, arrow, sink = x.partition(" → ")
            if arrow:
                what.append(f"sends {field} to " + ("the response" if sink == "response" else sink))
    elif ep is not None and rule_id == "auth-before-write":
        tables = sorted({t.rsplit(":", 1)[0] for t in items(ep, "e3_db_tables") if t.endswith(":write")})
        if tables:
            what.append("writes " + ", ".join(tables))
    who = "open to anyone, no login" if ep is not None and is_open(ep) else f"login check: {auth or 'none found'}"
    return f"{_route_label(route, getattr(ep, 'methods', None) or ())}: {_md(who)}" + \
        ("".join(f"; {_md(w)}" for w in what))


def _dest_line(dest, changes, blob):
    """One approved-list miss: the destination, the line that calls it, and the endpoints that reach it."""
    reach, where = [], ""
    for c in changes:
        ep = c.get("ep")
        if ep is None or dest not in ext_dests(ep):
            continue
        reach.append(_route_label(c.get("route", ""), getattr(ep, "methods", None) or ()))
        for loc in ([] if where else c.get("locs") or []):
            what, _, w = loc.partition(" @ ")
            if dest in what and w:
                where = w
                break
    line = _md(dest) + (f" — called at {_link(where, blob)}" if where else "")
    return line + (f" · reached by {_routes_text(reach)}" if reach else "")


_ORDER = {CRIT: 0, HIGH: 1, MED: 2, LOW: 3}


def comment_items(changes, meta, changed_lines=None, blob=None):
    """What the PR comment lists, sorted (broken rules first, then worst first): `(items, alerts)`.
    The dashboard's Impact report ranks from the same list, so the two never disagree."""
    findings = meta.get("findings") or []
    contradictions = meta.get("contradictions") or []
    guards = meta.get("guards") or []
    order = _ORDER
    alerts = [f for f in findings if f.get("kind") in ("NEW VIOLATION", "WEAKENING")]
    items = []

    for c in contradictions:
        items.append(dict(sev=CRIT, title="Intent mismatch", rule=True,
                          detail=_md(_short(c.get("why", ""), SHOW_DETAIL)), where="",
                          routes=[], check=True))

    for f in alerts:
        rows = f.get("rows") or []
        where = rows[0][2] if rows and len(rows[0]) > 2 else ""
        rtitle, rule = enforce_mod.plain_rule(f)
        broke = ("" if not rows else " This endpoint does not:" if len(rows) == 1
                 else f" These {len(rows)} endpoints do not:")
        item = dict(sev=f.get("sev", CRIT), title=_md(rtitle), rule=True,
                    detail=_md(f"Team rule: {rule}") + broke if rule else "", where=where, routes=[], check=True,
                    lines=[_violation_line(f.get("id") or "", r, changes) for r in rows if r])
        if f.get("dests"):      # allowlist rule: name every new destination, where it is called, who reaches it
            item["detail"] = ((_md(f"Team rule: {rule}") + " ") if rule else "") + (
                "This PR calls outside addresses that are not on the list. "
                "Approve them in the team rules file, or remove the call:")
            item["lines"] = [_dest_line(d, changes, blob) for d in f["dests"]]
        items.append(item)

    if changed_lines is not None:
        grouped = {}
        for g in guards:
            loc = g.get("loc") or ""
            path, sep, line = loc.rpartition(":")
            if not sep or not line.isdigit():
                continue
            if int(line) not in changed_lines.get(path, ()):
                continue
            # one guard can read as several findings (one per old condition term): "… (was not a)", "… (was not b)"
            base, _, was = g.get("text", "").partition(" (was ")
            key = (base, loc)
            entry = grouped.setdefault(key, dict(sev=g.get("sev", MED), title="", detail="",
                                                 where=loc, routes=[], check=True, was=[]))
            r = _route_label(g.get("route", ""))
            if r not in entry["routes"]:
                entry["routes"].append(r)
            if was and was.rstrip(")") not in entry["was"]:
                entry["was"].append(was.rstrip(")"))
        for (text, loc), entry in grouped.items():
            was = entry.pop("was")
            entry["title"] = _upper_first(_md(text)) + (f" (was: {_md('; '.join(was))})" if was else "")
            items.append(entry)

    changed_groups = {}
    for c in changes:
        if c.get("kind") != "CHANGED":
            continue
        sub = tuple(c.get("sub") or [c.get("why", "")])
        # one item per main finding (the first `sub` line) and where it happens: an endpoint's other new facts (a
        # form's reads) are in the report, and would otherwise split one cause into many items
        changed_groups.setdefault((c.get("sev"), sub[0], _anchor(c, sub[0])), []).append(c)
    for (_, _, anchor), group in changed_groups.items():
        first = group[0]
        sub = tuple(first.get("sub") or [first.get("why", "")])
        why = first.get("why", "")
        lines = [_human(p) for s in sub for p in _plain_sub(s)]
        label = lines[0]
        if len(group) > 1:
            label += f" on {len(group)} endpoints"
        check = (first.get("sev") in (CRIT, HIGH)
                 or re.search(r"\b(write|external|pii|auth|async)\b", why.lower()) is not None) \
            and not all(s.startswith("no longer seen") for s in sub)        # what vanished is listed, not a check
        routes = []
        for c in group:
            ep = c.get("ep")
            methods = getattr(ep, "methods", None) or ()
            routes.append(_route_label(c.get("route", ""), methods))
        items.append(dict(sev=first.get("sev", MED), title=label, detail="", where=anchor,
                          routes=routes, check=check, lines=lines[1:], verify=bool(first.get("verify")),
                          config=bool(first.get("config"))))

    for c in changes:
        if c.get("kind") != "NEW ENDPOINT":
            continue
        ep = c.get("ep")
        label = _route_label(c.get("route", ""), getattr(ep, "methods", None) or ())
        why = c.get("why", "")
        items.append(dict(sev=c.get("sev", MED), title="New endpoint " + label,
                          detail="" if "open to the public" in why else _md(_short(_upper_first(_say_plainly(why)), SHOW_DETAIL)), where=_anchor(c),
                          routes=[label], check=True, lines=[_auth_line(ep)] if ep is not None else [],
                          verify=bool(c.get("verify")), config=bool(c.get("config"))))

    removed = [c for c in changes if c.get("kind") == "REMOVED ENDPOINT"]
    if removed:
        routes = []
        for c in removed:
            ep = c.get("ep")
            routes.append(_route_label(c.get("route", ""), getattr(ep, "methods", None) or ()))
        items.append(dict(sev=MED, title=f"{len(removed)} endpoint(s) removed", detail="",
                          where="", routes=routes, check=False))

    refactors = [c for c in changes if c.get("kind") == "REFACTOR"]
    if refactors:
        items.append(dict(sev=LOW, title=f"{len(refactors)} handler(s) renamed, behaviour unchanged",
                          detail="", where="", routes=[], check=False))

    # broken team rules and intent mismatches lead, then the worst changes
    items.sort(key=lambda i: (0 if i["check"] else 1, 0 if i.get("rule") else 1, order.get(i["sev"], 9),
                              -len(i["routes"])))
    return items, alerts


def verdict(items, alerts, unread=None, ignored=None):
    """The one-glance answer: `{"sev", "headline", "counts"}`, counts per severity of the items to check.
    One rule for the PR comment and the dashboard: a broken team rule is 🔴, else the worst item to check."""
    check_items = [i for i in items if i["check"]]
    other_items = [i for i in items if not i["check"]]
    counts = {}
    for i in check_items:
        counts[i["sev"]] = counts.get(i["sev"], 0) + 1
    if alerts:
        n = len(alerts)
        sev, headline = CRIT, f"🔴 Breaks {n} team rule" + ("s" if n != 1 else "")
        if n == 1:
            headline += f": {_md(enforce_mod.plain_rule(alerts[0])[0])}"
    elif check_items:
        n = len(check_items)
        sev = min((i["sev"] for i in check_items), key=lambda s: _ORDER.get(s, 9))
        headline = f"{sev} {n} thing" + ("s" if n != 1 else "") + " to check"
        if sev != CRIT:
            headline += " · no security findings"
    elif other_items:
        n = len(other_items)
        sev, headline = LOW, f"🟢 Nothing to check · {n} low-risk change" + ("s" if n != 1 else "")
    else:
        sev, headline = LOW, "🟢 No behavior change"
    if unread or ignored:           # unknown is never shown as safe, whether Python failed or the config chose it
        sev = MED if sev == LOW else sev
        headline = (f"{sev} Incomplete review · {_plural(len(unread), 'changed file')} unread" if unread else
                    f"{sev} Partial review · {_plural(len(ignored), 'changed file')} skipped by your config")
        if alerts:
            headline += f" · {_plural(len(alerts), 'broken team rule')}"
    return {"sev": sev, "headline": headline, "counts": counts}


def _unread_line(files):
    """Changed files the review could not parse: say so, never let them read as unchanged."""
    py = f"{sys.version_info[0]}.{sys.version_info[1]}"
    shown = ", ".join(f"`{_md(f)}`" for f in files[:5]) + (f" +{len(files) - 5} more" if len(files) > 5 else "")
    return (f"⚠️ **Not read:** {_plural(len(files), 'changed file')} could not be parsed by Python {py} (a syntax "
            f"error, or syntax newer than this Python), so {'its' if len(files) == 1 else 'their'} changes are not "
            f"reviewed: {shown}")


def _ignored_line(files):
    """Changed files the base config's `ignore_paths` kept out: a choice, but never one that reads as reviewed."""
    shown = ", ".join(f"`{_md(f)}`" for f in files[:5]) + (f" +{len(files) - 5} more" if len(files) > 5 else "")
    return (f"⚠️ **Skipped by `{CONFIG_PATH}`:** {_plural(len(files), 'changed file')} "
            f"{'matches' if len(files) == 1 else 'match'} its `ignore_paths`, so "
            f"{'its' if len(files) == 1 else 'their'} changes are not reviewed: {shown}")


def render_comment(changes, meta, changed_lines=None, blob=None, report_url=None, full_report=""):
    """A short triage note for the PR: verdict, at most five things to check, what else changed,
    and a link to the full report (or the report folded below when there is no link)."""
    findings = meta.get("findings") or []
    title = meta.get("title") or ""
    shortstat = meta.get("shortstat") or ""
    mode = meta.get("mode") or "balanced"
    items, alerts = comment_items(changes, meta, changed_lines, blob)
    lower, folded = [], []
    if mode == "quiet":         # less noise, never less 🔴/🟠: 🟡/🟢 stay in the full report, "verify login" is folded
        # what the repo config lowered stays listed: a config never lowers a finding silently
        lower = [i for i in items if _ORDER.get(i["sev"], 9) > 1 and not i.get("rule") and not i.get("config")]
        folded = [i for i in items if i.get("verify") and i not in lower]
        items = [i for i in items if i not in lower and i not in folded]
    check_items = [i for i in items if i["check"]]
    other_items = [i for i in items if not i["check"]]
    headline = verdict(items + folded, alerts, meta.get("unread"), meta.get("ignored"))["headline"]
    show = None if mode == "strict" else SHOW_ITEMS

    L = [f"### Lenscheck · {headline}"]
    subline = " · ".join(p for p in [_md(title), _md(shortstat.strip())] if p)
    if subline:
        L.append(subline)
    L.append("")
    unread = meta.get("unread") or []
    if unread:
        L += [_unread_line(unread), ""]
    if meta.get("ignored"):
        L += [_ignored_line(meta["ignored"]), ""]
    if meta.get("config_changed"):
        L += [f"⚠️ **This PR changes `{CONFIG_PATH}`**, which tells Lenscheck your auth classes, personal-data "
              "fields and money words. It was "
              "reviewed with the base branch's config; the change applies once merged, so review it like code.", ""]

    def numbered(its):
        for i, it in enumerate(its, 1):
            L.append(f"{i}. {it['sev']} **{it['title']}**")
            if it["detail"]:
                L.append(f"   {it['detail']}")
            for extra in it.get("lines") or []:
                L.append(f"   - {extra}")
            parts = [p for p in [_link(it["where"], blob), _routes_text(it["routes"])] if p]
            if parts:
                L.append("   " + " · ".join(parts))

    if check_items:
        L.append("**Check these**")
        numbered(check_items[:show])
        if show and len(check_items) > show:
            L.append(f"+{len(check_items) - show} more to check in the full report")
        L.append("")

    if folded:
        L.append(f"<details><summary>🟠 Verify the login on {_plural(len(folded), 'change')}: Lenscheck could not "
                 "see one, it may sit in a URL wrapper, middleware or custom decorator</summary>\n")
        numbered(folded)
        L += ["", "</details>", ""]
    if lower:
        L += [f"{_plural(len(lower), 'lower-risk change')} (🟡/🟢) not listed here: quiet mode. They are in the full "
              "report.", ""]

    if other_items:
        L.append("**Also changed**")
        for it in other_items[:show]:
            line = f"- {it['sev']} {it['title']}"
            link = _link(it["where"], blob)
            if link:
                line += f" — {link}"
            L.append(line)
        if show and len(other_items) > show:
            L.append(f"- +{len(other_items) - show} more in the full report")
        L.append("")

    whys = " ".join(str(c.get("why", "")) for c in changes).lower()
    categories = []
    opened = any(c.get("kind") == "NEW ENDPOINT" and c.get("ep") is not None and is_open(c["ep"])
                 for c in changes)
    if not re.search(r"\bauth\b", whys) and not opened:     # a new public endpoint is a login-check change
        categories.append("login checks")
    if "pii" not in whys:
        categories.append("personal data leaving the app")
    if "external" not in whys:
        categories.append("external calls")
    if findings and not alerts:
        held = sum(1 for f in findings if f.get("kind") == "HELD")
        categories.append("team rules" + (f" ({held} held)" if held else ""))
    if categories and not unread and not meta.get("ignored"):   # a file it did not read may hold any of them
        L.append("**Nothing new on:** " + " · ".join(categories))
        L.append("")

    rules = f"[What each finding means]({enforce_mod.RULES_DOC})"
    if mode != "balanced":
        rules = f"Mode: **{mode}** · " + rules
    if report_url:
        L.append(f"[Full report]({report_url}) · {rules}")
        return "\n".join(L)

    L.append(rules)
    prefix = "\n".join(L) + "\n<details><summary>Full report</summary>\n\n"
    suffix = "\n</details>"
    note = "\n\n… cut here, run lenscheck review locally for the rest"
    budget = 60_000 - len(prefix) - len(suffix) - len(note)
    body = full_report
    if len(body) > budget:
        body = body[:max(0, budget)] + note
    return prefix + body + suffix


def render(changes, meta):
    findings = meta.get("findings") or []
    contradictions = meta.get("contradictions") or []
    guards = meta.get("guards") or []
    emoji, headline, reason = _verdict(changes, findings, contradictions, guards)
    if meta.get("unread") or meta.get("ignored"):
        if emoji == LOW:
            emoji, reason = MED, ""
        headline = "Incomplete review" if meta.get("unread") else "Partial review: changed files skipped by your config"
    L = [f"# Lenscheck review — {meta['title']}",
         f"\n`{meta['base']}` → `{meta['head']}` · {meta['shortstat']}\n",
         f"### {emoji} {headline}"]
    if reason:
        L.append(reason + "\n")
    tops = _top_findings(changes, findings, contradictions, guards)
    if tops:
        L.append("**Review these first**")
        L += [f"{i}. {t}" for i, t in enumerate(tops, 1)]
        L.append("")
    body = _body(changes, meta)
    if changes and body.strip():
        L.append("<details>")
        L.append(f"<summary>Details: {len(changes)} change(s), one section each</summary>\n")
        L.append(body)
        L.append("</details>")
    elif body.strip():                               # nothing to collapse — just the footer / any sections
        L.append(body)
    return "\n".join(L)


def _body(changes, meta):
    L = []
    if meta.get("summary"):
        L.append(f"> **{meta['summary']}**\n")
    if meta.get("unread"):
        L.append(_unread_line(meta["unread"]) + "\n")
    if meta.get("ignored"):
        L.append(_ignored_line(meta["ignored"]) + "\n")
    guards = meta.get("guards") or []
    if guards:
        L.append("## ⚠ Guard changes")
        L.append("_A condition protecting a sensitive step changed. Advisory — check it; it does not block._\n")
        for g in guards:
            loc = f" — `{g['loc']}`" if g.get("loc") else ""
            L.append(f"- {g.get('sev', MED)} {g.get('text', '')} on {_route_label(g.get('route', ''))}{loc}")
        L.append("")
    for key in ("intent_section", "deps_section", "inv_section"):
        if meta.get(key):
            L.append(meta[key])
    if changes:
        buckets = {CRIT: 0, HIGH: 0, MED: 0, LOW: 0}
        for c in changes:
            buckets[c["sev"]] = buckets.get(c["sev"], 0) + 1
        tally = "  ".join(f"{s} {n}" for s, n in buckets.items() if n)
        L.append(f"### {len(changes)} endpoint change(s) — {tally}\n")
        L.append("| | What | Endpoint | Handler | Who can call it |")
        L.append("|--|------|----------|---------|-----------------|")
        for c in changes:
            ep = c["ep"]
            L.append(f"| {c['sev']} | {_KIND.get(c['kind'], c['kind'].title())} | "
                     f"{_route_label(c['route'], getattr(ep, 'methods', None) or ())} | `{ep.handler}` | "
                     f"{_auth_short(ep)} |")
        L.append("\n---\n")
    for c in changes:
        L += _change_section(c)
    for key in ("egress_section", "crossrepo_section", "runtime_section"):
        if meta.get(key):
            L.append(meta[key])
    mer = mermaid_sequence(changes)
    if mer:
        L.append("\n<details><summary>🔀 Diagram: what each changed endpoint touches</summary>\n")
        L.append(mer)
        L.append("\n</details>")
    L.append("\n---")
    L.append("_**What lenscheck can't see:** logic inside a function, the order things run in, concurrency and "
             "off-by-one bugs. It sees routes, login checks, database tables, outside calls, background jobs, "
             "cache and personal data._")
    L.append(f"_What each finding means and how to fix it: [Lenscheck rules]({enforce_mod.RULES_DOC})._")
    return "\n".join(L)
