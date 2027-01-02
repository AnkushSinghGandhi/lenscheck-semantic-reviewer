"""ReviewEvidenceV1: the small versioned record of what a review analyzed, its schema and fixtures."""
import importlib.resources
import json
import re
import subprocess
import sys

from lenscheck.review import diff as diff_pr

SCHEMA_NAME = "review-evidence-1.schema.json"
FIXTURES = "fixtures"


def _resource(*parts):
    return importlib.resources.files("lenscheck.contracts").joinpath(*parts)


def _type_ok(value, typ):
    if typ == "object":
        return isinstance(value, dict)
    if typ == "array":
        return isinstance(value, list)
    if typ == "string":
        return isinstance(value, str)
    if typ == "boolean":
        return isinstance(value, bool)
    if typ == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if typ == "null":
        return value is None
    return True


def _check_node(value, schema, path, errors):
    if "type" in schema:
        types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_type_ok(value, t) for t in types):
            errors.append(f"{path}: expected {types}, got {type(value).__name__}")
            return
    if "const" in schema and value != schema["const"]:
        errors.append(f"{path}: expected const {schema['const']!r}, got {value!r}")
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: {value!r} not in enum {schema['enum']}")
    if "pattern" in schema and isinstance(value, str):
        if re.fullmatch(schema["pattern"], value) is None:
            errors.append(f"{path}: {value!r} does not match {schema['pattern']}")
    if "minimum" in schema and isinstance(value, (int, float)) and not isinstance(value, bool):
        if value < schema["minimum"]:
            errors.append(f"{path}: {value} < minimum {schema['minimum']}")
    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                errors.append(f"{path}: missing required {key!r}")
        for key, sub in (schema.get("properties") or {}).items():
            if key in value:
                _check_node(value[key], sub, f"{path}.{key}" if path else key, errors)
    if isinstance(value, list) and "items" in schema:
        for i, item in enumerate(value):
            _check_node(item, schema["items"], f"{path}[{i}]", errors)


def _check(doc):
    schema = json.loads(_resource(SCHEMA_NAME).read_text(encoding="utf-8"))
    errors = []
    _check_node(doc, schema, "", errors)
    return errors


def _fixture(name):
    return json.loads(_resource(FIXTURES, name).read_text(encoding="utf-8"))


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def _commit(repo, msg):
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", msg)
    return _git(repo, "rev-parse", "HEAD")


def _two_commit_repo(tmp_path):
    r = tmp_path / "svc"
    (r / "app").mkdir(parents=True)
    (r / "app/__init__.py").write_text("")
    (r / "app/views.py").write_text("def home(request):\n    return None\n")
    _git(r, "init", "-q")
    base = _commit(r, "base")
    (r / "app/views.py").write_text("def home(request):\n    return 'ok'\n")
    head = _commit(r, "head")
    return r, base, head


def _run_cli(monkeypatch, *argv):
    monkeypatch.delenv("LENSCHECK_MODE", raising=False)
    monkeypatch.delenv("LENSCHECK_POLICY", raising=False)
    monkeypatch.setattr(sys, "argv", ["lenscheck", *argv])
    diff_pr.main()


def test_fixtures_match_the_schema():
    for name in ("complete", "incomplete", "partial"):
        assert _check(_fixture(f"review-evidence-1-{name}.json")) == []
    good = _fixture("review-evidence-1-complete.json")
    assert _check(dict(good, version="2.0"))
    no_base = {k: v for k, v in good.items() if k != "base"}
    assert _check(no_base)
    assert _check(dict(good, base="abc123"))


def test_review_writes_evidence_for_a_branch_pair(tmp_path, monkeypatch):
    from lenscheck.repo import crossrepo
    r, base, head = _two_commit_repo(tmp_path)
    out = tmp_path / "evidence.json"
    _run_cli(monkeypatch, str(r), "--base", base, "--head", head,
             "--out", str(tmp_path / "pr_review.md"), "--evidence", str(out))
    evidence = json.loads(out.read_text(encoding="utf-8"))
    assert _check(evidence) == []
    assert evidence["base"] == _git(r, "rev-parse", base)
    assert evidence["head"] == _git(r, "rev-parse", head)
    assert len(evidence["base"]) == 40 and len(evidence["head"]) == 40
    assert evidence["complete"] is True
    assert evidence["producer"]["engine"] == crossrepo._engine_fingerprint()
    assert evidence["mode"] == "balanced"
    assert set(evidence["verdict"]["counts"]) == {"critical", "high", "medium", "low"}


def test_review_json_keeps_its_shape(tmp_path, monkeypatch):
    r, base, head = _two_commit_repo(tmp_path)
    jout = tmp_path / "pr_review.json"
    eout = tmp_path / "evidence.json"
    _run_cli(monkeypatch, str(r), "--base", base, "--head", head,
             "--out", str(tmp_path / "pr_review.md"),
             "--json", str(jout), "--evidence", str(eout))
    review = json.loads(jout.read_text(encoding="utf-8"))
    assert "evidence" not in review
    assert _check(json.loads(eout.read_text(encoding="utf-8"))) == []


def test_unread_file_makes_evidence_incomplete(tmp_path, monkeypatch):
    r = tmp_path / "svc"
    (r / "app").mkdir(parents=True)
    (r / "app/views.py").write_text("def home(request):\n    return None\n")
    _git(r, "init", "-q")
    base = _commit(r, "base")
    (r / "app/broken.py").write_text("def f(:\n")
    head = _commit(r, "head")
    out = tmp_path / "evidence.json"
    _run_cli(monkeypatch, str(r), "--base", base, "--head", head,
             "--out", str(tmp_path / "pr_review.md"), "--evidence", str(out))
    evidence = json.loads(out.read_text(encoding="utf-8"))
    assert evidence["complete"] is False
    assert "app/broken.py" in evidence["unread"]


def test_ignored_file_is_listed(tmp_path, monkeypatch):
    r = tmp_path / "svc"
    (r / "app").mkdir(parents=True)
    (r / ".lenscheck").mkdir()
    cfg = json.dumps({"ignore_paths": ["app/views.py"]})
    (r / ".lenscheck/config.json").write_text(cfg)
    (r / "app/views.py").write_text("def home(request):\n    return None\n")
    _git(r, "init", "-q")
    base = _commit(r, "base")
    (r / "app/views.py").write_text("def home(request):\n    return 'ok'\n")
    head = _commit(r, "head")
    out = tmp_path / "evidence.json"
    _run_cli(monkeypatch, str(r), "--base", base, "--head", head,
             "--out", str(tmp_path / "pr_review.md"), "--evidence", str(out))
    evidence = json.loads(out.read_text(encoding="utf-8"))
    assert "app/views.py" in evidence["ignored"]
    assert evidence["complete"] is True
    assert evidence["config_digest"].startswith("sha256:")


def test_contracts_is_data_only():
    src = _resource("__init__.py").read_text(encoding="utf-8")
    assert "import lenscheck" not in src
    assert "from lenscheck" not in src
    assert "from ." not in src
