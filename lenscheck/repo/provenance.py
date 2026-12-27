"""provenance.py — the QDD bridge (prototype).

Turns a repo's statically-extracted facts into the two things QDD can't compute on its own (it sees the
database, never the code):

  1. CODE PROVENANCE  — table -> which endpoints write it / read it ("what code created this data?").
  2. CONSISTENCY RULES — candidate data-integrity rules the code implies, in QDD's native format:
       * FK orphan checks   (every payments.lead_id must exist in leads.id)      — high confidence
       * write-without-relation anomalies (an endpoint writes A but never touches its FK target B)

Consumes only the free stdlib extractor. Output: a rich JSON on stdout, and a QDD-ready
`consistency_rules.yaml` snippet (--yaml FILE). Run:  python3 provenance.py <repo> [--yaml rules.yaml]
"""
import argparse
import ast
import json
import os
import sys
import warnings

# keep stdout pure JSON: the extractor parses the target repo and may emit SyntaxWarnings — silence them
# (progress/errors go to stderr) so a tool shelling out to us can `json.loads(stdout)` unconditionally.
warnings.filterwarnings("ignore", category=SyntaxWarning)

from lenscheck.engine import analyze_repo                                      # noqa: E402
# Python-only (Step 0): table names and routes from the Python index
from lenscheck.engine.analyzer import RepoIndex, full_routes  # noqa: E402

# Stable subprocess contract. Bump only on a breaking change to the JSON shape; consumers (e.g. QDD)
# check `schema` and refuse an unknown major. Exit codes: 0 ok · 2 usage · 3 repo unreadable.
SCHEMA = 1

_FK_CALLS = {"ForeignKey", "OneToOneField"}

def _fk_target(call):
    """The related model of a `models.ForeignKey(Target, ...)` field — a Name, a 'app.Model' string, or
    'self'. Returns the bare model name (or None if it can't be read statically)."""
    if not call.args:
        return None
    a = call.args[0]
    if isinstance(a, ast.Name):
        return a.id
    if isinstance(a, ast.Constant) and isinstance(a.value, str):
        s = a.value
        if s in ("self",):
            return "self"
        return s.split(".")[-1]          # 'app_label.Model' -> 'Model'
    if isinstance(a, ast.Attribute):     # module.Model
        return a.attr
    return None


def _fk_edges(index):
    """Scan every model class for ForeignKey/OneToOneField fields → (SrcModel, column, TargetModel)."""
    edges = []
    for name, entries in index.classes.items():
        for node, _file in entries:
            for stmt in node.body:
                if not isinstance(stmt, ast.Assign) or not isinstance(stmt.value, ast.Call):
                    continue
                f = stmt.value.func
                fname = f.attr if isinstance(f, ast.Attribute) else (f.id if isinstance(f, ast.Name) else "")
                if fname not in _FK_CALLS:
                    continue
                if not (len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name)):
                    continue
                field = stmt.targets[0].id
                target = _fk_target(stmt.value)
                if target == "self":
                    target = name
                if not target:
                    continue
                # Django's column for `lead = ForeignKey(Lead)` is `lead_id`, unless db_column= overrides
                col = field + "_id"
                for kw in stmt.value.keywords:
                    if kw.arg == "db_column" and isinstance(kw.value, ast.Constant):
                        col = kw.value.value
                edges.append((name, col, target))
    return edges


def _item_model_kind(item):
    """'Payment:write (via call) @ f:1' -> ('Payment','write')."""
    left = item.split(" @ ")[0].replace(" (via call)", "").strip()
    model, _, kind = left.rpartition(":")
    return (model or left), (kind or "read")


def _url_path(dest):
    """The URL *path* of an outbound-call destination, or None if there's no matchable path.
    Handles `https://host/api/x`, a bare `/api/x`, and the folded `{HOST}/api/x` form (an
    unresolved host placeholder before the first slash). A pure host/const yields None."""
    d = dest.replace(" (via call)", "").strip()
    if not d or d == "?":
        return None
    if d.startswith(("http://", "https://")):
        from urllib.parse import urlparse
        p = urlparse(d).path
    elif d.startswith("/"):
        p = d
    elif "/" in d:                           # '{HOST}/api/x' / 'host:8000/api/x' → drop the authority
        p = "/" + d.split("/", 1)[1]
    else:
        return None                          # just a host/const — nothing to match a route against
    p = p.split("?")[0].split("#")[0].strip()
    return p if p and p != "/" else None


_HTTP_VERBS = {"get", "post", "put", "patch", "delete", "head", "options"}


def _call_method(item):
    """`'requests.post -> … @ f:1'` → "POST"; None when the call names no verb (`requests.request(...)`)."""
    verb = item.split(" -> ", 1)[0].rsplit(".", 1)[-1].strip().lower()
    return verb.upper() if verb in _HTTP_VERBS else None


def _call_path(item):
    """From an e4_external item `'requests.post -> {HOST}/api/x @ f:1'` pull the destination path."""
    if " -> " not in item:
        return None
    dest = item.split(" -> ", 1)[1].rsplit(" @ ", 1)[0]
    return _url_path(dest)


def build(repo, with_calls=False, index=None, eps=None):
    index = index or RepoIndex(repo)
    # HTTP views + background jobs (celery tasks / commands / signals); reuse the index, parse once
    eps = analyze_repo(repo, index=index) if eps is None else eps

    # model -> db_table, merged from the index (explicit Meta.db_table / __tablename__) and what the
    # endpoints resolved. Gives FK targets a real table name to point a rule at.
    model_table = dict(index.model_tables)
    for e in eps:
        for m, info in (e.tables or {}).items():
            model_table.setdefault(m, info.get("table"))

    def table_of(name):
        return model_table.get(name, name)     # a raw-SQL name is already a table

    # 1) provenance: table -> {written_by, read_by}
    tables = {}
    for e in eps:
        ep_ref = {"route": e.route, "handler": e.handler, "methods": e.methods,
                  "loc": f"{e.file}:{e.line}"}
        for it in (e.e3_db_tables.items or []):
            model, kind = _item_model_kind(it)
            if model == "<instance>":
                # SURFACE what we couldn't name, reads too: a dropped writer can hide a multi-writer, and a
                # dropped reader hides a consumer — this bucket is the measurable recall work-list
                model = "<unresolved>"
            tbl = table_of(model)
            rec = tables.setdefault(tbl, {"models": set(), "written_by": [], "read_by": [],
                                          "pii_off_platform": set(), "pii_to_client": set()})
            if model != tbl:
                rec["models"].add(model)
            bucket = "written_by" if kind.startswith("write") else "read_by"
            if ep_ref not in rec[bucket]:
                rec[bucket].append(ep_ref)
            # a code-flow fact a database tool can't see: does an endpoint touching this table leak a
            # sensitive field OFF-PLATFORM (✓, to an external API / log / queue) or back to the CLIENT
            # (⚠)? Heuristic (endpoint-level, not column-level) — a flag to verify, not a proof.
            status = getattr(getattr(e, "e6_pii", None), "status", None)
            if status == "✓":
                rec["pii_off_platform"].add(e.handler)
            elif status == "⚠":
                rec["pii_to_client"].add(e.handler)
    # columns written per table: the union of the writes whose columns we KNOW, plus a flag that stays
    # False if any write there had unknown columns (a whole-row save(), a manager/raw write). A known
    # column is never erased by an unknown write — "we know X is written" survives, honestly caveated.
    wcols, wcols_incomplete = {}, set()
    for e in eps:
        for it in (getattr(e, "writes_cols", None) or []):
            tbl = table_of(it["model"])
            if it["cols"] is None:
                wcols_incomplete.add(tbl)
            else:
                wcols.setdefault(tbl, set()).update(it["cols"])
    for rec in tables.values():
        rec["models"] = sorted(rec["models"])
        rec["pii_off_platform"] = sorted(rec["pii_off_platform"])
        rec["pii_to_client"] = sorted(rec["pii_to_client"])

    # 2) consistency rules
    rules = []
    fk_edges = _fk_edges(index)
    seen = set()
    for src_model, col, tgt_model in fk_edges:
        src_t, tgt_t = table_of(src_model), table_of(tgt_model)
        if not src_t or not tgt_t or src_t == tgt_t:
            continue
        key = (src_t, col, tgt_t)
        if key in seen:
            continue
        seen.add(key)
        rules.append({
            "id": f"fk-orphan::{src_t}.{col}->{tgt_t}",
            "kind": "referential_integrity",
            "confidence": "high",
            "statement": f"every `{src_t}.{col}` must reference an existing `{tgt_t}.id`",
            "source_fact": f"{src_model}.{col} ForeignKey -> {tgt_model}",
            "qdd": {"name": f"{src_t} references a valid {tgt_t}",
                    "source": {"table": src_t, "key": col},
                    "target": {"table": tgt_t, "key": "id"},
                    "expect": "exists"},
        })

    # 3) write-without-relation anomaly: an endpoint writes A but never touches A's FK target B
    def touched(ep, tbl):
        for it in (ep.e3_db_tables.items or []):
            m, _ = _item_model_kind(it)
            if table_of(m) == tbl:
                return True
        return False

    anomalies = []
    for src_model, col, tgt_model in fk_edges:
        src_t, tgt_t = table_of(src_model), table_of(tgt_model)
        if not src_t or not tgt_t or src_t == tgt_t:
            continue
        writers = [e for e in eps if any(
            table_of(_item_model_kind(it)[0]) == src_t and _item_model_kind(it)[1].startswith("write")
            for it in (e.e3_db_tables.items or []))]
        for e in writers:
            if not touched(e, tgt_t):
                anomalies.append({
                    "id": f"write-without-relation::{e.handler}::{src_t}-no-{tgt_t}",
                    "kind": "co_occurrence_anomaly",
                    "confidence": "medium",
                    "statement": (f"`{e.handler}` ({e.route}) writes `{src_t}` but never reads/writes its "
                                  f"FK target `{tgt_t}` — verify the link is set"),
                    "endpoint": {"route": e.route, "handler": e.handler, "loc": f"{e.file}:{e.line}"},
                })
    # de-dup anomalies by id
    seen_a, uniq = set(), []
    for a in anomalies:
        if a["id"] not in seen_a:
            seen_a.add(a["id"]); uniq.append(a)

    out = {
        "schema": SCHEMA,
        "repo": os.path.abspath(repo),
        "generated_by": "lenscheck provenance",
        "summary": {"endpoints": len(eps), "tables": len(tables),
                    "fk_edges": len(fk_edges), "orphan_rules": len(rules),
                    "anomalies": len(uniq)},
        "tables": {t: {"models": r["models"],
                       "written_by": r["written_by"], "read_by": r["read_by"],
                       "written_columns": sorted(wcols.get(t, ())),
                       "write_cols_complete": (t in wcols) and (t not in wcols_incomplete),
                       "pii_off_platform": r["pii_off_platform"], "pii_to_client": r["pii_to_client"]}
                   for t, r in sorted(tables.items())},
        "consistency_rules": rules + uniq,
    }
    if with_calls:
        # per-endpoint route + outbound-call paths — lets a cross-repo pass match "A calls /x" to the
        # repo whose route serves /x (HTTP coupling, the complement to shared-table coupling).
        # `full_routes` = the include()-chained path(s); `route` stays the local leaf (an identity key).
        fr = full_routes(index)
        out["endpoints"] = [
            {"route": e.route, "handler": e.handler, "loc": f"{e.file}:{e.line}", "methods": e.methods,
             "full_routes": fr.get((e.route, e.handler), []),
             "calls": sorted({p for it in (getattr(e.e4_external, "items", None) or [])
                              for p in (_call_path(it),) if p}),
             "call_methods": _call_methods(e),
             "kind": e.kind, "dispatches": _celery_dispatches(e),
             **({"task_names": _task_names(index, repo, e)} if e.kind == "task" else {})}
            for e in eps]
    return out


def _call_methods(e):
    """{call path: [HTTP verbs]} for the outbound calls whose verb is known (see _call_method)."""
    out = {}
    for it in (getattr(e.e4_external, "items", None) or []):
        p, m = _call_path(it), _call_method(it)
        if p and m:
            out.setdefault(p, set()).add(m)
    return {p: sorted(ms) for p, ms in sorted(out.items())}


def _celery_dispatches(e):
    """Celery sends from an endpoint's async edge (`celery.send_task -> name @ f:1`) as
    {mech, target, loc}. An unresolved target (`?`) is dropped: there is nothing to link it to."""
    out = []
    for it in (getattr(e.e5_async, "items", None) or []):
        fact, _, loc = it.partition(" @ ")
        mech, _, tgt = fact.partition(" -> ")
        if mech.startswith("celery.") and tgt and tgt != "?":
            out.append({"mech": mech, "target": tgt.strip(), "loc": loc.strip()})
    return out


def _task_names(index, repo, e):
    """Every name a Celery task answers to: the function name, an explicit `@task(name=...)`, and
    Celery's default `<module path>.<function>`."""
    names = [e.handler]
    node, _ = index.find_func(e.handler, near=os.path.join(os.path.abspath(repo), e.file),
                              toplevel_only=True)
    for d in getattr(node, "decorator_list", None) or []:
        for kw in (d.keywords if isinstance(d, ast.Call) else []):
            if kw.arg == "name" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                names.append(kw.value.value)
    if e.file.endswith(".py"):
        names.append(e.file[:-3].replace(os.sep, ".").replace("/", ".") + "." + e.handler)
    return list(dict.fromkeys(names))


def _to_yaml(rules):
    """Emit the FK orphan rules as a QDD-ready consistency_rules.yaml (no yaml dep — hand-rendered)."""
    out = ["# generated by lenscheck provenance — drop into QDD's local/consistency_rules.yaml", ""]
    for r in rules:
        if r["kind"] != "referential_integrity":
            continue
        q = r["qdd"]
        out += [f"- name: {q['name']!r}",
                f"  source: {{table: {q['source']['table']}, key: {q['source']['key']}}}",
                f"  target: {{table: {q['target']['table']}, key: {q['target']['key']}}}",
                f"  expect: {q['expect']}", ""]
    return "\n".join(out)


def main(argv=None):
    """Subprocess contract for tools that shell out to us (e.g. QDD): pure JSON on stdout, human text on
    stderr, exit 0 on success. A consumer can safely `json.loads(subprocess stdout)`."""
    ap = argparse.ArgumentParser(
        prog="lenscheck provenance",
        description="Emit table→endpoint code provenance + candidate data-consistency rules as JSON.")
    ap.add_argument("repo", help="path to the application's source repo (read-only, never executed)")
    ap.add_argument("--out", metavar="FILE", help="write the JSON to FILE — hand this to someone who has "
                    "no repo/code access (it's facts only: table/endpoint/FK names, no source).")
    ap.add_argument("--yaml", metavar="FILE", help="also write the FK rules as a QDD consistency_rules.yaml")
    ap.add_argument("--compact", action="store_true", help="single-line JSON (default is indented)")
    a = ap.parse_args(argv)

    if not os.path.isdir(a.repo):
        print(f"lenscheck provenance: not a directory: {a.repo}", file=sys.stderr)
        return 3
    try:
        data = build(a.repo)
    except Exception as e:                       # never leak a traceback onto stdout the consumer parses
        print(f"lenscheck provenance: failed to analyze {a.repo}: {e}", file=sys.stderr)
        return 3

    if a.yaml:
        try:
            with open(a.yaml, "w", encoding="utf-8") as f:
                f.write(_to_yaml(data["consistency_rules"]))
        except OSError as e:
            print(f"lenscheck provenance: could not write {a.yaml}: {e}", file=sys.stderr)
            return 3

    blob = json.dumps(data, separators=(",", ":")) if a.compact else json.dumps(data, indent=2)
    if a.out:
        try:
            with open(a.out, "w", encoding="utf-8") as f:
                f.write(blob)
        except OSError as e:
            print(f"lenscheck provenance: could not write {a.out}: {e}", file=sys.stderr)
            return 3

    s = data["summary"]
    print(f"lenscheck provenance: {s['endpoints']} endpoints · {s['tables']} tables · "
          f"{s['orphan_rules']} orphan rules · {s['anomalies']} anomalies"
          + (f"  → {a.out}" if a.out else ""), file=sys.stderr)
    if not a.out:
        print(blob)              # stdout stays the default channel for piping/subprocess use
    return 0


if __name__ == "__main__":
    sys.exit(main())
