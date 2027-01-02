"""The eval harness: sample Lenscheck's claims from real repos for a human to label, then score precision.
Trust is measured, not assumed — every claim type gets a precision number and a list of false alarms."""
import json
import os
import subprocess
import sys

from conftest import BLOG

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SAMPLE = [sys.executable, os.path.join(HERE, "eval", "sample.py")]
SCORE = [sys.executable, os.path.join(HERE, "eval", "score.py")]
KEYS = {"id", "repo", "type", "route", "handler", "kind", "file", "line", "auth", "claim", "status",
        "evidence", "snippets"}


def _sample(tmp_path, *extra):
    out = tmp_path / "s"
    r = subprocess.run(SAMPLE + [BLOG, "--out", str(out), *extra], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    items = [json.loads(line) for line in (out / "sample.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    return out, items, r


def test_sample_covers_each_claim_type_with_evidence(tmp_path):
    out, items, r = _sample(tmp_path)
    assert {i["type"] for i in items} == {"open_write", "authed_write", "write", "pii", "external"}
    ow = [i for i in items if i["type"] == "open_write"]
    assert [i["route"] for i in ow] == ["api/open-write"] and ow[0]["repo"] == "blog"
    assert "without logging in" in ow[0]["claim"] and ow[0]["evidence"]
    assert all(" @ " in e for e in ow[0]["evidence"])
    assert {i["route"] for i in items if i["type"] == "authed_write"} == {"api/orders", "api/checkout"}
    assert len([i for i in items if i["type"] == "pii"]) == 2          # one claim per personal-data fact
    for i in items:
        assert set(i) >= KEYS, set(KEYS) - set(i)
        assert i["snippets"] and all(s["lines"] and s["path"] and s["start"] >= 1 for s in i["snippets"])
    assert len({i["id"] for i in items}) == len(items)
    assert "keep it out of public" in (r.stdout + r.stderr)          # the sample holds your code


def test_sample_is_deterministic_and_respects_n(tmp_path):
    _, a, _ = _sample(tmp_path / "a", "--seed", "7")
    _, b, _ = _sample(tmp_path / "b", "--seed", "7")
    assert [i["id"] for i in a] == [i["id"] for i in b]
    _, small, _ = _sample(tmp_path / "c", "--n", "2")
    assert 1 <= len(small) <= 2


def test_label_page_embeds_the_sample_safely(tmp_path):
    out, items, _ = _sample(tmp_path)
    page = (out / "label.html").read_text(encoding="utf-8")
    data = page.split('<script type="application/json" id="sample">', 1)[1].split("</script>", 1)[0]
    assert json.loads(data) == items                                   # "</" is escaped, so it can't end the tag
    for s in ("Download labels", "localStorage", "True", "False", "Unsure"):
        assert s in page, s
    assert "innerHTML" not in page


def test_score_reports_precision_and_false_alarms(tmp_path):
    out, items, _ = _sample(tmp_path)
    labels = {i["id"]: {"label": "true", "note": ""} for i in items}
    ow = next(i for i in items if i["type"] == "open_write")
    labels[ow["id"]] = {"label": "false", "note": "auth is done by middleware"}
    pii = [i for i in items if i["type"] == "pii"]
    labels[pii[0]["id"]] = {"label": "unsure", "note": ""}
    del labels[next(i for i in items if i["type"] == "external")["id"]]    # not labeled yet
    lf = tmp_path / "labels.json"
    lf.write_text(json.dumps(labels))

    r = subprocess.run(SCORE + [str(out / "sample.jsonl"), str(lf), "--json", str(tmp_path / "score.json")],
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    s = json.loads((tmp_path / "score.json").read_text(encoding="utf-8"))
    assert s["by_type"]["open_write"] == {"true": 0, "false": 1, "unsure": 0, "unlabeled": 0, "precision": 0.0}
    assert s["by_type"]["pii"]["unsure"] == 1 and s["by_type"]["pii"]["precision"] == 1.0
    assert s["by_type"]["external"]["unlabeled"] == 1
    assert s["overall"]["false"] == 1 and s["overall"]["unlabeled"] == 1
    assert set(s["by_status"]) <= {"✓", "⚠", "?"} and s["by_status"]
    assert s["false_alarms"] == [{"type": "open_write", "repo": "blog", "route": "api/open-write",
                                  "claim": ow["claim"], "note": "auth is done by middleware"}]
    assert "auth is done by middleware" in r.stdout and "open_write" in r.stdout and "precision" in r.stdout.lower()


def test_score_handles_a_type_with_no_decided_labels(tmp_path):
    out, items, _ = _sample(tmp_path)
    lf = tmp_path / "labels.json"
    lf.write_text(json.dumps({i["id"]: {"label": "unsure", "note": ""} for i in items}))
    r = subprocess.run(SCORE + [str(out / "sample.jsonl"), str(lf), "--json", str(tmp_path / "score.json")],
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    s = json.loads((tmp_path / "score.json").read_text(encoding="utf-8"))
    assert s["overall"]["precision"] is None and s["false_alarms"] == []
