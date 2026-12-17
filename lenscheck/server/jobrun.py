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
        with tempfile.TemporaryDirectory(prefix="lc_inv_") as tmp:
            inv = _rules_at(work["path"], refs.get("merge") or refs.get("commit") or refs.get("head"), tmp)
            review = diff.run_review(work["path"], base=refs.get("base"), head=refs.get("head"),
                                     merge=refs.get("merge"), commit=refs.get("commit"), invariants_path=inv,
                                     crossrepo=work.get("others") or None,
                                     accepted=policy.accepted_for({"accepted": work.get("accepted") or []},
                                                                  work["repo"]))["review"]
        review["rules_file"] = inv is not None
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


def _rules_at(path, sha, tmp):
    """The repo's own team rules (`.lenscheck/invariants.json`) as of `sha`, copied to a file; None without."""
    r = subprocess.run(["git", "-C", path, "show", f"{sha}:.lenscheck/invariants.json"],
                       capture_output=True, text=True)
    if r.returncode != 0 or not r.stdout.strip():
        return None
    out = os.path.join(tmp, "invariants.json")
    with open(out, "w", encoding="utf-8") as f:
        f.write(r.stdout)
    return out


def main(argv):
    with open(argv[1], encoding="utf-8") as f:
        work = json.load(f)
    with open(argv[2], "w", encoding="utf-8") as f:
        json.dump(run(work), f, ensure_ascii=False)


if __name__ == "__main__":
    main(sys.argv)
