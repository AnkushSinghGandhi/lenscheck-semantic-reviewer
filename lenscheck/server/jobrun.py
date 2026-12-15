"""The child process of one dashboard job: `python -m lenscheck.server.jobrun SPEC.json OUT.json`.

It exists so an analysis gets a process of its own (the engine has module-level state, and a stuck one can be
killed). It trusts nothing from the network: the parent has already resolved every ref to a commit."""
import json
import sys


def run(work):
    kind = work["kind"]
    if kind in ("map", "audit"):
        from lenscheck.repo import map as map_repo
        data = map_repo.build_map(work["path"], risky=(kind == "audit"), ref=work["sha"])
        data.update(repo=work["repo"], ref=work.get("branch"), sha=work["sha"])
        return data
    if kind == "review":
        from lenscheck.review import diff
        refs = work["refs"]
        return diff.run_review(work["path"], base=refs.get("base"), head=refs.get("head"),
                               merge=refs.get("merge"), commit=refs.get("commit"))["review"]
    if kind == "crossrepo":
        from lenscheck.repo import crossrepo, xrepo_graph
        data = crossrepo.build(work["repos"], writes_only=bool(work.get("writes_only")))
        graph = xrepo_graph.build(data)
        data["graph"] = {"nodes": graph["nodes"], "edges": graph["edges"]}
        return data
    raise ValueError(f"unknown job kind {kind!r}")


def main(argv):
    with open(argv[1], encoding="utf-8") as f:
        work = json.load(f)
    with open(argv[2], "w", encoding="utf-8") as f:
        json.dump(run(work), f, ensure_ascii=False)


if __name__ == "__main__":
    main(sys.argv)
