"""The child process of one dashboard job: `python -m lenscheck.server.jobrun SPEC.json OUT.json`.

It exists so an analysis gets a process of its own (the engine has module-level state, and a stuck one can be
killed). It trusts nothing from the network: the parent has already resolved every ref to a commit."""
import json
import os
import subprocess
import sys
import tempfile


def run(work):
    kind = work["kind"]
    if kind in ("map", "audit"):
        from lenscheck.repo import map as map_repo
        data = map_repo.build_map(work["path"], risky=(kind == "audit"), ref=work["sha"])
        data.update(repo=work["repo"], ref=work.get("branch"), sha=work["sha"])
        return data
    if kind == "review":
        from lenscheck.review import diff
        from lenscheck.rules import policy
        refs = work["refs"]
        base, head = _ends(refs)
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
                                                                  work["repo"]))["review"]
        review["rules_file"] = inv is not None
        review["rules_changed"] = rules != new_rules
        if work.get("pr"):
            review["pr"] = work["pr"]
        return review
    if kind == "dashboard":
        from lenscheck.server import dashboard
        return dashboard.refresh_monitored(work["policy"], work["clone_dir"], work["out"])
    if kind == "crossrepo":
        from lenscheck.repo import crossrepo, xrepo_graph
        data = crossrepo.build(work["repos"], writes_only=bool(work.get("writes_only")))
        graph = xrepo_graph.build(data)
        data["graph"] = {"nodes": graph["nodes"], "edges": graph["edges"]}
        return data
    raise ValueError(f"unknown job kind {kind!r}")


def _ends(refs):
    """(base, head) of a review: a merge is compared with its first parent, a commit with its parent."""
    if refs.get("merge"):
        return f"{refs['merge']}^1", refs["merge"]
    if refs.get("commit"):
        return f"{refs['commit']}^", refs["commit"]
    return refs["base"], refs["head"]


def _rules_text(path, rev):
    """The repo's own team rules (`.lenscheck/invariants.json`) as of `rev`, or None without one."""
    r = subprocess.run(["git", "-C", path, "show", f"{rev}:.lenscheck/invariants.json"],
                       capture_output=True, text=True)
    return r.stdout if r.returncode == 0 and r.stdout.strip() else None


def main(argv):
    with open(argv[1], encoding="utf-8") as f:
        work = json.load(f)
    with open(argv[2], "w", encoding="utf-8") as f:
        json.dump(run(work), f, ensure_ascii=False)


if __name__ == "__main__":
    main(sys.argv)
