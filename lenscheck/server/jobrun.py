"""The child process of one dashboard job: `python -m lenscheck.server.jobrun SPEC.json OUT.json`.

It exists so an analysis gets a process of its own (the engine has module-level state, and a stuck one can be
killed). It trusts nothing from the network: the parent has already resolved every ref to a commit."""
import json
import os
import subprocess
import sys
import tempfile

DISCOVER_SNAPSHOTS = 6      # commits of history sampled to find the rules a repo already follows
BLAME_SNAPSHOTS = 8


def run(work):
    kind = work["kind"]
    if kind in ("map", "audit") and _worktree(work):
        from lenscheck.gitutil import worktree_snapshot
        with tempfile.TemporaryDirectory(prefix="lc_tree_") as tree:
            snapshot = worktree_snapshot(work["path"], tree)
            if snapshot.sha != work["sha"]:
                raise ValueError("Working tree changed during capture. Scan again.")
            data = _scan(dict(work, path=tree, checkout=work["path"]))
        for d in filter(None, (data, data.get("_map"))):    # an audit's map is the same snapshot: say so on both
            d.update(checked_out=snapshot.branch, commit=snapshot.head)
            d["unread"] = sorted(set(d["unread"]) | {p for p in snapshot.skipped if p.endswith(".py")})
            d["incomplete"] = bool(d["unread"])
        return data
    return _scan(work)


def _scan(work):
    kind = work["kind"]
    if kind == "audit":
        return _audit(work)
    if kind == "map":
        from lenscheck.repo import map as map_repo
        mode = work.get("mode") or "balanced"
        # Desktop choices override the environment switch used by standalone local jobs.
        opted_in = work.get("reuse", os.environ.get("LENSCHECK_REUSE") == "1")
        reuse = opted_in is True and _worktree(work) and bool(work.get("checkout"))
        data = map_repo.build_map(work["path"], ref=None if _worktree(work) else work["sha"], mode=mode,
                                  reuse=reuse, cache=work.get("checkout") if reuse else None)
        data.update(repo=work["repo"], ref=work.get("branch"), sha=work["sha"], mode=mode)
        return data
    if kind == "review":
        from lenscheck.review import diff
        from lenscheck.rules import policy
        refs = work["refs"]
        head = work.get("worktree") or _ends(refs)[1]
        base = refs["base"] if work.get("worktree") else _ends(refs)[0]
        # the rules the team already agreed to (the base's), so a change cannot loosen the rules it is checked by;
        # the server bot checks against the default branch's file too
        rules, new_rules = _rules_text(work["path"], base), _rules_text(work["path"], head)
        with tempfile.TemporaryDirectory(prefix="lc_inv_") as tmp:
            inv = None
            if rules:
                inv = os.path.join(tmp, "invariants.json")
                with open(inv, "w", encoding="utf-8") as f:
                    f.write(rules)
            review = diff.run_review(work["path"], base=refs.get("base"), head=refs.get("head"),
                                     merge=refs.get("merge"), commit=refs.get("commit"), invariants_path=inv,
                                     crossrepo=work.get("others") or None,
                                     accepted=policy.accepted_for({"accepted": work.get("accepted") or []},
                                                                  work["repo"]), mode=work.get("mode"),
                                     worktree=work.get("worktree"), verify_worktree=True)["review"]
        review["head_revision"] = review["head"] if work.get("worktree") else head
        review["base_revision"] = base
        review["rules_file"] = inv is not None
        review["rules_changed"] = rules != new_rules
        if work.get("pr"):
            review["pr"] = work["pr"]
        return review
    if kind == "dashboard":
        from lenscheck.server import dashboard
        return dashboard.refresh_monitored(work["policy"], work["clone_dir"], work["out"])
    if kind == "invariants":
        from lenscheck.rules import invariants
        _, cands = invariants.discover(work["path"], DISCOVER_SNAPSHOTS)
        try:
            current = json.loads(_rules_text(work["path"], work["sha"]) or "null")
        except ValueError:
            current = None
        confirmed = [c.get("id") for c in current if isinstance(c, dict) and c.get("confirmed")] \
            if isinstance(current, list) else []
        return {"candidates": invariants.corpus(cands), "confirmed_ids": confirmed,
                "rules_file": isinstance(current, list)}
    if kind == "flow":
        return _flow(work)
    if kind == "blame":
        from lenscheck.rules import invariants
        res = invariants.blame_invariant(work["path"], work["id"], route=work.get("route"), n=BLAME_SNAPSHOTS,
                                         exact=True)
        return {"id": work["id"], "route": work.get("route"), "result": res,
                "text": invariants.render_blame(res, work["id"], work.get("route"))}
    if kind == "crossrepo":
        from lenscheck.repo import crossrepo, xrepo_graph
        data = crossrepo.build(work["repos"], writes_only=bool(work.get("writes_only")), desktop=work.get("desktop", False))
        graph = xrepo_graph.build(data)
        data["graph"] = {"nodes": graph["nodes"], "edges": graph["edges"]}
        return data
    raise ValueError(f"unknown job kind {kind!r}")


RULE_ROWS = ("auth-before-write", "pii-egress-authed")     # + auth-group:*, the rules an endpoint can break


def _audit(work):
    """One commit as flat rows, no graphs: every endpoint at the engine's severity, and every break of the repo's
    confirmed team rules (at the rule's severity), from a single analysis."""
    from lenscheck.engine import analyze_repo
    from lenscheck.repo import map as map_repo
    from lenscheck.rules import enforce
    with tempfile.TemporaryDirectory(prefix="lc_audit_") as snap:
        tree = _snapshot(work, snap)
        index = map_repo.RepoIndex(tree)
        eps = analyze_repo(tree, index=index)
        m = map_repo.build_map(tree, eps=eps, mode=work.get("mode") or "balanced")
        # desktop: this analysis is also the repo map (a map job takes the same mode), so a scan never leaves
        # Repo map on an older snapshot than Overview
        full_map = None
        if work.get("with_map"):
            full_map = dict(m, unread=index.skipped, ignored=sorted(index.ignored), repo=work["repo"],
                            ref=work.get("branch"), sha=work["sha"], mode=work.get("mode") or "balanced")
    rows, app_of = [], {}
    for a in m["apps"]:
        for r in a["endpoints"]:
            app_of.setdefault(r["route"], a["app"])
            rows.append({"kind": "endpoint", "app": a["app"],
                         "tables": sorted({n["label"] for n in r["graph"]["nodes"] if n["type"] == "table"}),
                         **{k: r[k] for k in ("route", "handler", "auth", "sev", "why", "loc", "methods", "tags", "unknowns")},
                         "entry": r["kind"]})
    try:
        corpus = json.loads(_rules_text(work["path"], work["sha"]) or "[]")
    except ValueError:
        corpus = []
    for inv in corpus if isinstance(corpus, list) else []:
        rid = (inv.get("id") or "") if isinstance(inv, dict) else ""
        if not rid or not inv.get("confirmed") or not (rid in RULE_ROWS or rid.startswith("auth-group:")):
            continue
        known = {e.get("route") for e in inv.get("baseline_exceptions") or [] if isinstance(e, dict)}
        title = enforce.plain_rule({"id": rid, "stmt": inv.get("statement", "")})[0]
        for route, why, loc in enforce._violators(rid, eps):
            rows.append({"kind": "rule", "rule": rid, "app": app_of.get(route, ""), "route": route, "sev":
                         enforce.SEV.get(inv.get("severity"), enforce.MED), "why": f"{title}: {why}" if why else title,
                         "loc": loc, "known": route in known, "tables": [], "tags": []})
    return {"unread": index.skipped, "incomplete": bool(index.skipped), "ignored": sorted(index.ignored),
            "rows": rows, "total": m["total"], "kinds": m["kinds"], "rules_file": isinstance(corpus, list) and bool(corpus),
            "mode": work.get("mode") or "balanced", **({"_map": full_map} if full_map else {})}


def _flow(work):
    """One entrypoint or saved journey, traced on a clean export of the commit (or, local, the working tree as it
    is), under the repo's own name and into the other repos picked. Several matching entrypoints come back as
    choices, not as a failure. Claude explains it when asked (run_job allows that on a local server only)."""
    from lenscheck.repo import flow
    with tempfile.TemporaryDirectory(prefix="lc_flow_") as tmp:
        root = os.path.join(tmp, os.path.basename(work["path"].rstrip("/")))     # the name the page shows
        os.makedirs(root)
        root = _snapshot(work, root)
        others = work.get("others") or None
        try:
            if work.get("journey"):
                spec = flow.load_journey(_journey_file(root, work["journey"]))
                f = flow.build_journey(root, spec, crossrepo_paths=others, follow=spec.get("follow") or None)
            else:
                f = flow.build_flow(root, work["q"], pick=work.get("pick"), crossrepo_paths=others)
        except flow.Ambiguous as e:
            return {"ambiguous": True, "ranked": e.ranked}
        return flow.page_data(f, explain=bool(work.get("explain")), refresh=bool(work.get("refresh")))


def _journey_file(root, name):
    """A saved journey: in the repo's .lenscheck/journeys, else in its .flows folder (the old flow page's default)."""
    for folder in (os.path.join(".lenscheck", "journeys"), ".flows"):
        if os.path.isfile(os.path.join(root, folder, name)):
            return os.path.join(root, folder, name)
    return os.path.join(root, ".lenscheck", "journeys", name)      # missing: load_journey says so


def _worktree(work):
    return str(work.get("sha") or "").startswith("wt-")


def _snapshot(work, into):
    """Where to analyze: a working tree as it is on disk (a "wt-" sha, local mode), else a clean export of the
    commit into `into`."""
    if _worktree(work):
        return work["path"]
    from lenscheck.gitutil import export
    export(work["path"], work["sha"], into)
    return into


def _ends(refs):
    """(base, head) of a review: a merge is compared with its first parent, a commit with its parent."""
    if refs.get("merge"):
        return f"{refs['merge']}^1", refs["merge"]
    if refs.get("commit"):
        return f"{refs['commit']}^", refs["commit"]
    return refs["base"], refs["head"]


def _rules_text(path, rev):
    """The repo's own team rules (`.lenscheck/invariants.json`) as of `rev` (a "wt-" rev: on disk), or None."""
    if str(rev).startswith("wt-"):
        try:
            with open(os.path.join(path, ".lenscheck", "invariants.json"), encoding="utf-8") as f:
                text = f.read()
        except OSError:
            return None
        return text if text.strip() else None
    r = subprocess.run(["git", "-C", path, "show", f"{rev}:.lenscheck/invariants.json"],
                       capture_output=True, text=True, encoding="utf-8")
    return r.stdout if r.returncode == 0 and r.stdout.strip() else None


def main(argv):
    from lenscheck.cli import utf8_stdout
    utf8_stdout()
    with open(argv[1], encoding="utf-8") as f:
        work = json.load(f)
    with open(argv[2], "w", encoding="utf-8") as f:
        json.dump(run(work), f, ensure_ascii=False)


if __name__ == "__main__":
    main(sys.argv)
