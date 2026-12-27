"""The shared walk (Step 0, docs/design/step-0-function-ir.md): follow a frontend's frames from an endpoint's roots
with an adaptive depth, and score what they found into the endpoint's edges. It knows no language: a frontend serves
each frame (`frame(target, mode)`), this module never reads code."""
from __future__ import annotations

from lenscheck.engine.ir import NA, POTENTIAL, UNKNOWN, VERIFIED, Edge

# --- adaptive follow depth (was a flat MAX_FOLLOW_DEPTH=3) --------------------------------------
# Depth is no longer a magic constant. A branch deepens while it keeps revealing NEW facts and stops
# once it "dries out" — DRY_STREAK_K consecutive fact-bearing hops that add nothing new. This adapts
# to the repo, the endpoint, and its abstraction depth automatically: measured recall saturates at
# depth 4 on one service and 5 on another (measured on real Django repos), and a
# findings-driven stop reproduces each without per-repo tuning. Deeper follow is ~free — wall time is
# flat across depth because `followed` + pass-through-free already bound the work — so the ceiling is
# a loose safety net, not the primary limit.
DEPTH_CEILING = 8      # hard safety cap on fact-bearing hops; rarely the actual stop (dry-streak is)
DRY_STREAK_K = 3       # stop a branch after K fact-bearing hops that reveal NO new fact (the adaptive
                       # stop). K=3 makes the walk a provable recall-superset of the old flat depth-3.
FOLLOW_BUDGET = 250    # unchanged global backstop on total functions followed per endpoint. The
                       # `followed` set prevents re-visiting, so this only caps pathological fan-out.


def _fact_keys(frame):
    """Content identity of a frame's facts — the marginal-yield signal ("did this frame teach us
    anything new?"). Excludes the volatile line number (keeps the file, for cross-file distinctness)
    and the cosmetic '*'/'(via call)' tags — computed on the RAW frame before `_add_facts` tags it —
    so the new-vs-seen decision is a pure, hash-seed-independent function of the source."""
    return {(f.kind, f.a.rstrip("*") if f.kind == "cache" else f.a, f.b.rstrip("*") if f.kind == "db" else f.b, f.file)
            for f in frame.facts}


def _walk_follow(frontend, target, mode, agg, followed, depth, seen=None, dry_streak=0, stop=None):
    """Collect the facts of `target`'s frame (served by `frontend` in `mode`); recurse into the functions it calls
    with an ADAPTIVE, findings-driven depth (see the constants above). A branch keeps descending while it reveals
    NEW facts and brakes once it dries out — so deep service/repository stacks get chased and thin handlers stop
    early, with no magic depth number.

    Facts in the handler itself (depth 0) are direct; anything reached through a call (depth ≥ 1) is
    tagged "(via call)" so the report stays honest about indirection.

    `seen` (per-endpoint, shared) is every fact key discovered so far; `dry_streak` (per-branch, by
    value) counts consecutive fact-bearing hops that revealed nothing new; `stop` (shared) records
    the deepest hop reached and why the walk ended — for the published-blindspot report.
    """
    if seen is None:
        seen = set()
    if stop is None:
        stop = {"reason": "dried_out", "depth": 0, "first_fact": None}
    frame = frontend.frame(target, mode)
    agg.assumed_defaults += [a for a in frame.notes.get("assumed_defaults", ()) if a not in agg.assumed_defaults]
    agg.unfollowed_params += [a for a in frame.notes.get("unfollowed_params", ()) if a not in agg.unfollowed_params]
    agg.db += [(f.a, f.b + ("*" if depth else ""), f.file, f.line) for f in frame.notes.get("fallback", ())]
    _add_facts(agg, frame, via=depth > 0)      # reached via a call → each fact is marked

    # marginal-yield signal: what did THIS frame teach us that we didn't already know? Computed on the
    # raw frame (line- and tag-independent) so it's deterministic and stable across runs.
    keys = _fact_keys(frame)
    new_keys = keys - seen
    # path-local novelty: children inherit this frame's + its ANCESTORS' facts, never a SIBLING's. A
    # single shared `seen` let an earlier sibling's finds count as "already seen" for a later branch,
    # advancing that branch's dry-streak on facts it never itself saw — silently dropping the branch's
    # own unique deep reads while still labelling the endpoint 'dried_out' (complete). Forking a fresh
    # set per frame keeps each branch's dry-out decision its own, restoring the equals-unbounded recall.
    child_seen = seen | keys
    contributed = bool(keys)                       # same "has any facts" test as before
    if new_keys and depth > stop["depth"]:
        stop["depth"] = depth                      # deepest hop that actually YIELDED a new fact
    if new_keys and stop["first_fact"] is None:
        stop["first_fact"] = depth

    # Depth AND the dry-streak both treat a pass-through frame — a facade/delegator carrying no facts
    # of its own, just forwarding — as FREE: plumbing layers never spend depth or advance the streak,
    # so we reach the real data logic through any amount of indirection. A fact-bearing frame advances
    # depth; it resets the streak if it revealed something new, else it extends the dry run.
    if depth == 0:
        child_depth, child_streak = depth + 1, 0
    elif contributed:
        child_depth = depth + 1
        child_streak = 0 if new_keys else dry_streak + 1
    else:
        child_depth, child_streak = depth, dry_streak

    # dry-out is the natural, COMPLETE stop — return with no reason so the label stays 'dried_out'.
    if child_streak >= DRY_STREAK_K:
        return

    def _capped():
        """Record a possibly-incomplete stop ONLY at the point a resolvable, not-yet-followed child is
        about to be skipped for a cap — so 'ceiling'/'budget' never fires on a leaf (or an all-already-
        followed frame) that merely touched the boundary while actually being complete."""
        if child_depth > DEPTH_CEILING:
            stop["reason"] = "ceiling"
            return True
        if len(followed) >= FOLLOW_BUDGET:
            stop["reason"] = "budget"
            return True
        return False

    for t in frame.callees:
        if t.key in followed: continue
        if _capped(): return
        followed.add(t.key)
        _walk_follow(frontend, t, mode, agg, followed, child_depth, seen=child_seen, dry_streak=child_streak,
                     stop=stop)


def _merge_write_cols(agg, sub):
    for k, v in sub.write_cols.items():
        if k in agg.write_cols:
            cur = agg.write_cols[k]
            agg.write_cols[k] = None if (cur is None or v is None) else (cur | v)
        else:
            agg.write_cols[k] = v


class EndpointFacts:
    """Every fact an endpoint's walks reached, as the scorers read them: per kind, in the order found."""

    def __init__(self):
        self.db, self.external, self.async_, self.cache, self.pii, self.leaks = [], [], [], [], [], []
        self.write_cols, self.assumed_defaults, self.unfollowed_params = {}, [], []


_AGG_LISTS = {"db": "db", "external": "external", "async": "async_", "cache": "cache", "leak": "leaks"}


def _add_facts(agg, frame, via):
    """Merge a frame's facts into the endpoint's. Facts found one call down (`via`) are still real, but flagged as
    inter-procedural: `read*`, `(via call)`. A PII read or a leak fully inside a helper keeps its plain form."""
    _merge_write_cols(agg, frame)
    for f in frame.facts:
        if f.kind == "pii":
            agg.pii.append((f.a, f.file, f.line))
            continue
        a, b = f.a, f.b
        if via and f.kind == "db":
            b += "*"
        elif via and f.kind == "external":
            b += " (via call)"
        elif via and f.kind == "async":
            a += " (via call)"
        elif via and f.kind == "cache":
            a += "*"
        getattr(agg, _AGG_LISTS[f.kind]).append((a, b, f.file, f.line))


def _first_loc(seen, key, f, ln):
    """Keep the first source location seen for a fact key."""
    if key not in seen:
        seen[key] = f"{f}:{ln}"


def _score_db(agg) -> Edge:
    unfollowed = getattr(agg, "unfollowed_params", [])
    if not agg.db and not unfollowed:
        return Edge(NA)
    seen, indirect, unknown = {}, False, False
    for model, kind, f, ln in agg.db:
        ind = kind.endswith("*")
        indirect = indirect or ind
        unknown = unknown or model == "<instance>"
        _first_loc(seen, f"{model}:{kind.rstrip('*')}{' (via call)' if ind else ''}", f, ln)
    items = [f"{fact} @ {loc}" for fact, loc in seen.items()]
    assumed = getattr(agg, "assumed_defaults", [])
    status = POTENTIAL if (indirect or unknown or assumed or unfollowed) else VERIFIED
    notes = (["write hidden in manager/service"] if indirect else []) + (
        [f"assumed param default {', '.join(assumed)} (the caller passes its own object of unknown type)"]
        if assumed else []) + (
        [f"not followed: {'; '.join(unfollowed)} (the caller passes an object of unknown type)"]
        if unfollowed else [])
    return Edge(status, items, note="; ".join(notes))


def _score_external(agg) -> Edge:
    if not agg.external:
        return Edge(NA)
    seen = {}
    via = cfg = partial = unk = False
    for r, d, f, ln in agg.external:
        via = via or "via call" in d
        clean = d.replace(" (via call)", "")
        cfg = cfg or clean.startswith("settings.")
        unk = unk or clean == "?"           # nothing at all resolved → blunt ?
        partial = partial or "{" in clean   # host/path with a runtime {placeholder} → known-but-partial
        _first_loc(seen, f"{r} -> {d}", f, ln)
    items = [f"{fact} @ {loc}" for fact, loc in seen.items()]
    # never a clean ✓ when the destination isn't fully pinned down: verify by hand.
    status = POTENTIAL if (via or cfg or partial or unk) else VERIFIED
    note = "; ".join(x for x in ["indirect" if via else "", "host in settings" if cfg else "",
                                 "dest partially resolved" if partial else "",
                                 "dest unresolved" if unk else ""] if x)
    return Edge(status, items, note=note)


def _score_async(agg) -> Edge:
    if not agg.async_:
        return Edge(NA)
    seen = {}
    for mech, t, f, ln in agg.async_:
        _first_loc(seen, f"{mech} -> {t}", f, ln)
    items = [f"{fact} @ {loc}" for fact, loc in seen.items()]
    return Edge(POTENTIAL, items, note="pattern-detected; not in a Celery-only view")


def _score_cache(agg) -> Edge:
    if not agg.cache:
        return Edge(NA)
    seen, indirect, unk = {}, False, False
    for kind, detail, f, ln in agg.cache:
        ind = kind.endswith("*")
        indirect = indirect or ind
        unk = unk or "{" in detail or detail.endswith(" ?")   # key not fully pinned down
        _first_loc(seen, f"{kind.rstrip('*')} {detail}{' (via call)' if ind else ''}", f, ln)
    items = [f"{fact} @ {loc}" for fact, loc in seen.items()]
    status = POTENTIAL if (indirect or unk) else VERIFIED
    return Edge(status, items, note="via helper" if indirect else "")


PERSON_MODELS = {"User", "Profile", "UserProfile", "Student", "Customer", "Account",
                 "Applicant", "Lead", "Contact", "Address"}


def _score_pii(agg) -> Edge:
    seen = {}
    for attr, f, ln in agg.pii:
        _first_loc(seen, attr, f, ln)
    for model, kind, f, ln in agg.db:
        if model in PERSON_MODELS and kind.rstrip("*").startswith("read"):
            _first_loc(seen, f"reads {model}", f, ln)
    # Split traced leaks by WHERE the PII goes. A sensitive field reaching a THIRD PARTY — an external
    # API, a log, a task queue — is the real egress concern (✓). The same field merely returned to the
    # CLIENT in the response is worth surfacing but is a weaker signal (⚠): ~85% of "traced leaks"
    # across the repos we measured are just an endpoint handing a caller back its own data, and lumping those
    # in with third-party egress buried the ~3-per-1000 that actually matter.
    offplatform, client = {}, {}
    for field, sink, f, ln in agg.leaks:
        _first_loc(client if sink == "response" else offplatform, f"{field} → {sink}", f, ln)
    egress = bool(agg.external or agg.async_)
    if not seen and not offplatform and not client:
        return Edge(NA)
    src_items = [f"{fact} @ {loc}" for fact, loc in seen.items()]
    off_items = [f"{fact} @ {loc}" for fact, loc in offplatform.items()]
    cli_items = [f"{fact} @ {loc}" for fact, loc in client.items()]
    if offplatform:
        # a sensitive field flows OFF-PLATFORM (external call / log / queue) — the real leak.
        return Edge(VERIFIED, off_items + cli_items + src_items,
                    note="traced: a sensitive field flows off-platform (external / log / task queue)")
    if client:
        # PII flows back to the client in the response — real, but not a third-party leak.
        return Edge(POTENTIAL, cli_items + src_items,
                    note="a sensitive field is returned to the client — verify the caller is authorised")
    if egress:
        # source and an egress path co-occur but no flow was traced between them → honestly potential
        return Edge(POTENTIAL, src_items,
                    note="PII source co-occurs with an egress path — object-level taint not traced")
    return Edge(UNKNOWN, src_items, note="PII source read; downstream egress not proven")


def follow(frontend, roots, mode, agg):
    """One walk over an endpoint's root Targets in `mode`, its facts merged into `agg`. Returns how it ended:
    {"reason": dried_out | ceiling | budget, "depth": deepest hop with a new fact, "first_fact": its depth}."""
    followed, seen = set(), set()                   # seen: every fact key found ANYWHERE in this endpoint
    stop = {"reason": "dried_out", "depth": 0, "first_fact": None}
    for root in roots:
        _walk_follow(frontend, root, mode, agg, followed, depth=0, seen=seen, dry_streak=0, stop=stop)
    return stop


def walk_endpoint(ep, frontend, walks, http=True, implicit_db=()):
    """The shared entry for any frontend: walk an endpoint once per (mode, root Targets) that `walks` yields (a
    generator may decide on the next walk after the previous one ran), merge every fact, and score them into `ep`.
    `implicit_db` are facts the frontend knows without a walk; they go last, so a walked fact keeps its location."""
    agg = EndpointFacts()
    stops = [follow(frontend, roots, mode, agg) for mode, roots in walks]
    agg.db += list(implicit_db or ())
    score(ep, agg, stops, http)
    return agg


def score(ep, agg, stops, http=True):
    """Fill an endpoint's behaviour edges (E3–E7), how far its walks went, and the columns it writes."""
    ep.follow_depth = max(s["depth"] for s in stops)    # deepest fact-bearing hop reached (observability)
    # 'dried_out' complete, else possibly-incomplete (either walk hitting a cap may have missed facts)
    ep.follow_stop = next((s["reason"] for s in stops if s["reason"] != "dried_out"), "dried_out")
    if not http:          # a command/task/signal has no HTTP response: a returned value goes nowhere public
        agg.leaks = [lk for lk in agg.leaks if lk[1] != "response"]
    ep.e3_db_tables = _score_db(agg)
    ep.e4_external = _score_external(agg)
    ep.e5_async = _score_async(agg)
    ep.e6_pii = _score_pii(agg)
    ep.e7_cache = _score_cache(agg)
    ep.writes_cols = [{"model": m, "cols": (sorted(c) if c is not None else None), "loc": f"{f}:{ln}"}
                      for (m, f, ln), c in sorted(agg.write_cols.items())]
