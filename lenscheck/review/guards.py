"""Guard-weakened detection — did a PR loosen the condition protecting a sensitive step?

The tracer records, for every DB write / external call / async dispatch, the `if`/`for`/`try`
conditions in force there (its `guards`). This module compares those guards before vs after a change
and flags when a guard was removed, widened (admits more than before), or swapped for a different one.

Advisory only: a loosened guard is a thing to *check* (a double-refund, a dropped auth conjunct), not a
proven bug — it never blocks a merge. Deterministic, no LLM.
"""
import ast
import re

from lenscheck.review.diff import CRIT, HIGH, MED, LOW  # noqa: F401  (severity emojis, shared vocabulary)
# Python-only (Step 0): reads guards from Python's ast and trace
from lenscheck.engine.trace import trace

SENSITIVE = ("write", "external", "async")


def _norm(g):
    """A tracer guard string → the bare boolean expression, or None for loop/transaction framing."""
    g = (g or "").strip()
    m = re.match(r"else \(not: (.*)\)$", g)          # an else-branch is rendered as its negation
    if m:
        return "not (" + m.group(1).rstrip("…").strip() + ")"
    g = re.sub(r"^(if|elif|while)\s+", "", g)
    if g.startswith("for each") or g == "atomic":
        return None
    return g.rstrip("…").strip() or None


def _subject(expr):
    """What a guard is about — its first name / attribute chain — so before/after guards can be paired."""
    try:
        tree = ast.parse(expr, mode="eval").body
    except SyntaxError:
        m = re.match(r"[\w.]+", expr)
        return m.group(0) if m else expr
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare):
            return ast.dump(node.left)
        if isinstance(node, (ast.Attribute, ast.Name)):
            return ast.dump(node)
    return ast.dump(tree)


def _widened(before, after):
    """True when `after` admits everything `before` did and more (a looser guard, same subject)."""
    try:
        b = ast.parse(before, mode="eval").body
        a = ast.parse(after, mode="eval").body
    except SyntaxError:
        return False
    if isinstance(a, ast.Constant) and a.value is True:                        # anything → True (always runs)
        return True
    if (isinstance(b, ast.Compare) and isinstance(b.ops[0], ast.Eq)            # == x  →  in (x, …)
            and isinstance(a, ast.Compare) and isinstance(a.ops[0], ast.In)):
        return True

    def conjuncts(n):
        return {ast.dump(v) for v in n.values} if isinstance(n, ast.BoolOp) and isinstance(n.op, ast.And) \
            else {ast.dump(n)}
    if conjuncts(a) < conjuncts(b):                                           # A and B  →  A
        return True
    loosen = {ast.Gt: ast.GtE, ast.Lt: ast.LtE}                               # >  →  >=
    if (isinstance(b, ast.Compare) and isinstance(a, ast.Compare)
            and type(b.ops[0]) in loosen and isinstance(a.ops[0], loosen[type(b.ops[0])])):
        return True
    return False


def delta(before, after):
    """Compare the guard chains around one matched sensitive op → findings, worst (removed) first."""
    nb = list(dict.fromkeys(x for x in (_norm(g) for g in before) if x))    # one finding per guard, not per write
    na = list(dict.fromkeys(x for x in (_norm(g) for g in after) if x))
    subj_of = {g: _subject(g) for g in na}
    leftover = [g for g in na if g not in nb]
    out = []
    for g in nb:
        if g in na:
            continue
        partner = next((a for a in leftover if subj_of[a] == _subject(g)), None)
        if partner is not None:
            out.append({"kind": "widened" if _widened(g, partner) else "changed", "before": g, "after": partner})
            leftover.remove(partner)
        elif leftover:                                   # the guard was swapped for a different one
            other = leftover.pop(0)
            out.append({"kind": "widened" if _widened(g, other) else "changed", "before": g, "after": other})
        else:                                            # it simply disappeared, nothing replaced it
            out.append({"kind": "removed", "before": g, "after": None})
    order = {"removed": 0, "widened": 1, "changed": 2}
    out.sort(key=lambda f: order[f["kind"]])
    return out


def op_guards(ep, index):
    """{(kind, table, function): {"guards": [...], "loc": "file:line"}} for one endpoint's sensitive ops.

    Guards are local to the function holding the op, so ops are matched per function: a new write in a
    new helper, or an op the trace budget cut off, is never read as "the check was removed".
    Returns {} when the endpoint can't be traced (never fatal)."""
    try:
        tr = trace(ep, index)
    except Exception:
        return {}
    sig = {}

    def walk(steps, fn):
        for s in steps:
            if s.get("kind") in SENSITIVE:
                rec = sig.setdefault((s["kind"], s.get("table") or s.get("text", ""), fn),
                                     {"guards": [], "loc": s.get("loc", "")})
                rec["guards"].extend(s.get("guards") or [])
            walk(s.get("children") or [], s.get("target") or (s.get("text") if s.get("boundary") else fn))
    walk(tr.get("steps") or [], "")
    return sig


# a loosened check around a write / external call risks money or state → 🟠; a mere change → 🟡
_SEV = {"removed": HIGH, "widened": HIGH, "changed": MED}


def _where(kind, table):
    """Plain-language name for the step a guard protects."""
    if kind == "write":
        return f"writing `{table}`"
    if kind == "external":
        return f"the call to `{table}`"
    return f"dispatching `{table}`"


def _message(d, where):
    """A one-sentence, jargon-free description a reviewer can read at a glance."""
    before, after = d["before"], d.get("after")
    if d["kind"] == "removed":
        return f"the check before {where} was removed — it now always runs (was `{before}`)"
    if d["kind"] == "widened":
        return f"the check before {where} now allows more cases — was `{before}`, now `{after}`"
    return f"the check before {where} changed — was `{before}`, now `{after}`"


def compare(route, base_sig, head_sig):
    """Guard findings for one route. Each: route, kind, op, sev, text, before/after, loc."""
    out = []
    for key, head in head_sig.items():
        base = base_sig.get(key)
        if base is None:                                 # a brand-new op is a NEW ENDPOINT/CHANGED finding, not this
            continue
        kind, table = key[0], key[1]
        for d in delta(base["guards"], head["guards"]):
            out.append({"route": route, "kind": d["kind"], "op": f"{kind} {table}",
                        "sev": _SEV[d["kind"]], "text": _message(d, _where(kind, table)),
                        "before": d["before"], "after": d.get("after"), "loc": head["loc"]})
    order = {"removed": 0, "widened": 1, "changed": 2}
    out.sort(key=lambda f: order[f["kind"]])
    return out
