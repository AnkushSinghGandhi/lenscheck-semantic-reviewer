#!/usr/bin/env python3
"""Turn human labels on a sampled claim set into precision per claim type."""
import argparse
import json
import sys

QUOTA = {"open_write": 15, "authed_write": 10, "write": 10, "pii": 8, "external": 7}
TYPE_ORDER = {t: i for i, t in enumerate(QUOTA)}
LABELS = ("true", "false", "unsure")


def _counts(entries):
    out = {"true": 0, "false": 0, "unsure": 0, "unlabeled": 0}
    for label in entries:
        key = label if label in LABELS else "unlabeled"
        out[key] += 1
    decided = out["true"] + out["false"]
    out["precision"] = round(out["true"] / decided, 3) if decided else None
    return out


def _fmt_precision(p):
    if p is None:
        return "—"
    return "{}%".format(round(p * 100))


def _table_rows(by_key, header):
    lines = ["| {} | True | False | Unsure | Unlabeled | Precision |".format(header),
             "|---|---|---|---|---|---|"]
    for key, c in by_key.items():
        lines.append("| {} | {} | {} | {} | {} | {} |".format(
            key, c["true"], c["false"], c["unsure"], c["unlabeled"], _fmt_precision(c["precision"])))
    return lines


def _label_of(labels, item_id):
    entry = labels.get(item_id) or {}
    label = entry.get("label") if isinstance(entry, dict) else None
    return label if label in LABELS else "unlabeled"


def _type_key(t):
    return (TYPE_ORDER.get(t, len(TYPE_ORDER)), t)


def main(argv=None):
    # Windows pipes default to the ANSI code page, which cannot print → or 🔴.
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure") and \
                (stream.encoding or "").lower().replace("-", "") != "utf8":
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Score labels on a Lenscheck sample.")
    ap.add_argument("sample", help="sample.jsonl")
    ap.add_argument("labels", help="labels.json")
    ap.add_argument("--json", dest="json_out", default=None)
    ap.add_argument("--md", dest="md_out", default=None)
    args = ap.parse_args(argv)

    items = []
    with open(args.sample, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                items.append(json.loads(line))

    labels = {}
    try:
        with open(args.labels, encoding="utf-8") as fh:
            labels = json.load(fh) or {}
    except (OSError, ValueError):
        labels = {}

    overall = _counts([_label_of(labels, i["id"]) for i in items])

    groups = {}
    for item in items:
        groups.setdefault(item["type"], []).append(_label_of(labels, item["id"]))
    by_type = {t: _counts(groups[t]) for t in sorted(groups, key=_type_key)}

    statuses = {}
    for item in items:
        statuses.setdefault(item.get("status", ""), []).append(_label_of(labels, item["id"]))
    by_status = {s: _counts(v) for s, v in sorted(statuses.items())}

    repo_groups = {}
    for item in items:
        repo_groups.setdefault(item["repo"], []).append(_label_of(labels, item["id"]))
    by_repo = {r: _counts(v) for r, v in sorted(repo_groups.items())}

    false_alarms = []
    for item in items:
        if _label_of(labels, item["id"]) == "false":
            entry = labels.get(item["id"]) or {}
            false_alarms.append({
                "type": item["type"],
                "repo": item["repo"],
                "route": item["route"],
                "claim": item["claim"],
                "note": entry.get("note", "") if isinstance(entry, dict) else "",
            })
    false_alarms.sort(key=lambda f: (_type_key(f["type"]), f["route"]))

    result = {"overall": overall, "by_type": by_type, "by_status": by_status,
              "by_repo": by_repo, "false_alarms": false_alarms}

    md = ["# Lenscheck precision", ""]
    md += _table_rows(by_type, "Type")
    md += ["", "## By status", ""]
    md += _table_rows(by_status, "Status")
    md += ["", "## False alarms", ""]
    if not false_alarms:
        md.append("_none_")
    else:
        grouped = {}
        for fa in false_alarms:
            grouped.setdefault(fa["type"], []).append(fa)
        for t in sorted(grouped, key=_type_key):
            md.append("### {}".format(t))
            md.append("")
            for fa in grouped[t]:
                note = fa["note"] or "—"
                md.append("- `{}` ({}): {} — {}".format(fa["route"], fa["repo"], fa["claim"], note))
            md.append("")
    md_text = "\n".join(md).rstrip() + "\n"

    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as fh:
            json.dump(result, fh, ensure_ascii=False, indent=2)
    if args.md_out:
        with open(args.md_out, "w", encoding="utf-8") as fh:
            fh.write(md_text)
    sys.stdout.write(md_text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
