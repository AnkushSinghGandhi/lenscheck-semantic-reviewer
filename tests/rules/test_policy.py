"""Branch rules: one policy file decides, per repo and PR base branch, who reviews and how strict the gate is.
GitHub is faked here (an injected http); nothing touches the network."""
import base64
import copy
import json
import os
import shutil
import subprocess
import sys

import pytest

from lenscheck.rules import policy

HERE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

POL = {"version": 1,
       "default": {"runner": "actions", "rules": [{"base": "*", "fail_on": "none"}]},
       "repos": {"Acme/Shop": {"runner": "bot", "rules": [
           {"base": "base_feat", "fail_on": "violation"},
           {"base": "release/*", "fail_on": "crit"},
           {"base": "*", "fail_on": "off"}]}}}


def test_first_matching_rule_wins_and_unknown_repos_use_the_default():
    assert policy.resolve(POL, "acme/shop", "base_feat") == {
        "runner": "bot", "fail_on": "violation", "mode": None, "rule": 0, "pattern": "base_feat", "source": "repo"}
    assert policy.resolve(POL, "ACME/shop", "release/2026.12")["fail_on"] == "crit"   # slugs ignore case
    assert policy.resolve(POL, "acme/shop", "master")["fail_on"] == "off"
    assert policy.resolve(POL, "acme/shop", "base_feat_2")["fail_on"] == "off"       # exact unless a glob says so
    assert policy.resolve(POL, "acme/billing", "base_feat") == {
        "runner": "actions", "fail_on": "none", "mode": None, "rule": 0, "pattern": "*", "source": "default"}


def test_a_valid_policy_has_no_errors():
    assert policy.validate(POL) == []


def _shop(p):
    return p["repos"]["Acme/Shop"]


@pytest.mark.parametrize("mutate, expect", [
    (lambda p: p.update(version=2), "version: must be 1"),
    (lambda p: _shop(p)["rules"].pop(), 'repos.Acme/Shop: the last rule must be "*"'),
    (lambda p: _shop(p)["rules"][1].update(fail_on="high"),
     "repos.Acme/Shop.rules[1]: fail_on must be one of off, none, violation, crit"),
    (lambda p: _shop(p)["rules"][0].update(base="feat;rm -rf"), "repos.Acme/Shop.rules[0]: base"),
    (lambda p: _shop(p)["rules"][0].update(base="[ab]"), "repos.Acme/Shop.rules[0]: base"),
    (lambda p: _shop(p)["rules"][0].update(base=""), "repos.Acme/Shop.rules[0]: base"),
    (lambda p: _shop(p)["rules"].insert(0, {"base": "release/*", "fail_on": "none"}), "duplicate"),
    (lambda p: _shop(p).update(runner="cron"), "repos.Acme/Shop: runner must be one of actions, bot, off"),
    (lambda p: p["repos"].update({"not-a-slug": copy.deepcopy(p["default"])}), "repos.not-a-slug: must be owner/name"),
    (lambda p: p["repos"].update({"acme/shop": copy.deepcopy(_shop(p))}), "duplicate"),
    (lambda p: p["default"]["rules"][0].update({"fail-on": "crit"}), "unknown key 'fail-on'"),
    (lambda p: p["default"].update(rules=[]), "default: rules must be a non-empty list"),
    (lambda p: p.pop("default"), "default:"),
])
def test_bad_policies_are_rejected_with_a_located_error(mutate, expect):
    p = copy.deepcopy(POL)
    mutate(p)
    errs = policy.validate(p)
    assert any(expect in e for e in errs), errs


def test_parse_rejects_broken_json_and_huge_files():
    pol, errs = policy.parse(json.dumps(POL))
    assert pol == POL and errs == []
    assert policy.parse("{nope")[0] is None and policy.parse("{nope")[1]
    assert any("too large" in e for e in policy.parse(" " * (64 * 1024 + 1) + "{}")[1])
    assert policy.parse(json.dumps(dict(POL, version=7)))[0] is None


def test_sources():
    assert policy.parse_source("github:acme/ci/lenscheck-policy.json@master") == {
        "kind": "github", "repo": "acme/ci", "path": "lenscheck-policy.json", "ref": "master"}
    assert policy.parse_source("github:acme/ci/conf/p.json@main")["path"] == "conf/p.json"
    assert policy.parse_source("file:/x/p.json") == {"kind": "file", "path": "/x/p.json"}
    assert policy.parse_source("/x/p.json") == {"kind": "file", "path": "/x/p.json"}
    for bad in ("github:acme/ci/p.json", "github:acme@main", "github:-x/ci/p.json@main",
                "github:acme/ci/../p.json@main", "github:acme/ci/p.json@-x", "github:acme/ci/p?x=1.json@main", ""):
        with pytest.raises(ValueError):
            policy.parse_source(bad)


def test_file_source_loads_and_saves_with_a_stale_check(tmp_path):
    f = tmp_path / "policy.json"
    f.write_text(json.dumps(POL))
    pol, sha = policy.load(f"file:{f}")
    assert pol == POL and sha == policy.blob_sha(f.read_bytes())

    new = copy.deepcopy(POL)
    new["default"]["rules"][0]["fail_on"] = "violation"
    res = policy.save(f"file:{f}", new, sha, editor="ana@acme.dev")
    assert res["saved"] is True and json.loads(f.read_text()) == new
    assert res["sha"] == policy.blob_sha(f.read_bytes())

    with pytest.raises(policy.Conflict):
        policy.save(f"file:{f}", new, sha, editor="ana@acme.dev")      # someone saved since we loaded
    bad = copy.deepcopy(new)
    bad["version"] = 9
    with pytest.raises(policy.PolicyError) as e:
        policy.save(f"file:{f}", bad, res["sha"], editor="x")
    assert any("version" in m for m in e.value.errors)
    assert json.loads(f.read_text()) == new                              # nothing written


def test_a_missing_file_can_be_created_once(tmp_path):
    f = tmp_path / "new.json"
    with pytest.raises(policy.PolicyError):
        policy.load(f"file:{f}")
    assert policy.save(f"file:{f}", POL, None, editor="x")["saved"] is True
    with pytest.raises(policy.Conflict):
        policy.save(f"file:{f}", POL, None, editor="x")                  # it exists now


API = "https://api.github.com/"
SRC = "github:acme/ci/lenscheck-policy.json@master"


class FakeGitHub:
    def __init__(self, pol, sha="s1"):
        self.text, self.sha, self.calls = json.dumps(pol), sha, []

    def __call__(self, method, url, body=None):
        u = url.replace(API, "")
        self.calls.append((method, u, body))
        if method == "GET" and u == "repos/acme/ci/contents/lenscheck-policy.json?ref=master":
            return 200, {"sha": self.sha, "encoding": "base64",
                         "content": base64.b64encode(self.text.encode()).decode()}
        if method == "GET" and u == "repos/acme/ci/git/ref/heads/master":
            return 200, {"object": {"sha": "c0ffee"}}
        if method == "POST" and u == "repos/acme/ci/git/refs":
            return 201, {"ref": body["ref"]}
        if method == "PUT" and u == "repos/acme/ci/contents/lenscheck-policy.json":
            return 200, {"commit": {"sha": "c1"}}
        if method == "POST" and u == "repos/acme/ci/pulls":
            return 201, {"number": 12, "html_url": "https://github.com/acme/ci/pull/12"}
        if method == "GET" and u == "repos/acme/ci/pulls?state=open&per_page=50":
            return 200, [
                {"number": 12, "html_url": "https://github.com/acme/ci/pull/12", "title": "Lenscheck rules: default",
                 "user": {"login": "lc-bot"}, "created_at": "2026-12-09T00:00:00Z",
                 "head": {"ref": "lenscheck-policy/20261209-000000"}},
                {"number": 3, "html_url": "https://github.com/acme/ci/pull/3", "title": "unrelated",
                 "user": {"login": "dev"}, "created_at": "2026-12-01T00:00:00Z", "head": {"ref": "feat/x"}}]
        return 404, {"message": "Not Found"}


def test_github_source_reads_the_policy_branch_and_proposes_a_pr():
    gh = FakeGitHub(POL)
    assert policy.load(SRC, http=gh) == (POL, "s1")

    new = copy.deepcopy(POL)
    _shop(new)["rules"][0]["fail_on"] = "crit"
    res = policy.save(SRC, new, "s1", editor="ana@acme.dev", http=gh)
    assert res["pr"] == 12 and res["url"].endswith("/pull/12") and res["branch"].startswith("lenscheck-policy/")

    ref = next(b for m, u, b in gh.calls if (m, u) == ("POST", "repos/acme/ci/git/refs"))
    assert ref == {"ref": "refs/heads/" + res["branch"], "sha": "c0ffee"}
    put = next(b for m, u, b in gh.calls if m == "PUT")
    assert put["sha"] == "s1" and put["branch"] == res["branch"]
    assert json.loads(base64.b64decode(put["content"])) == new
    pr = next(b for m, u, b in gh.calls if (m, u) == ("POST", "repos/acme/ci/pulls"))
    assert pr["base"] == "master" and pr["head"] == res["branch"]
    assert "Acme/Shop" in pr["title"] and "ana@acme.dev" in pr["body"]
    assert all((b or {}).get("branch") != "master" for m, u, b in gh.calls if m == "PUT")   # never straight to master


def test_github_save_refuses_stale_or_empty_changes_and_lists_pending_prs():
    gh = FakeGitHub(POL, sha="s2")
    with pytest.raises(policy.Conflict):
        policy.save(SRC, POL, "s1", editor="x", http=gh)
    with pytest.raises(policy.PolicyError) as e:
        policy.save(SRC, POL, "s2", editor="x", http=gh)                 # nothing changed → no empty PR
    assert any("no changes" in m for m in e.value.errors)
    assert all(m == "GET" for m, _, _ in gh.calls)                       # nothing written

    assert [p["number"] for p in policy.pending(SRC, http=gh)] == [12]
    assert policy.pending("file:/x.json") == []


def test_a_github_error_is_reported_not_swallowed():
    gh = FakeGitHub(POL)
    new = copy.deepcopy(POL)
    new["default"]["rules"][0]["fail_on"] = "crit"

    def no_pr(method, url, body=None):
        if method == "POST" and url.endswith("/pulls"):
            return 422, {"message": "Validation Failed"}
        return gh(method, url, body)
    with pytest.raises(policy.PolicyError) as e:
        policy.save(SRC, new, "s1", editor="x", http=no_pr)
    assert any("422" in m for m in e.value.errors)


def _check(tmp_path, *args):
    out = tmp_path / "gh_output"
    if out.exists():
        out.unlink()
    assert policy.main(["check", *args, "--github-output", str(out)]) == 0
    return dict(line.split("=", 1) for line in out.read_text().splitlines())


def test_check_tells_a_runner_whether_to_run(tmp_path, capsys):
    f = tmp_path / "p.json"
    f.write_text(json.dumps(POL))
    src = f"file:{f}"
    got = _check(tmp_path, "--policy", src, "--repo", "acme/shop", "--base", "base_feat", "--runner", "bot")
    assert (got["run"], got["fail_on"]) == ("true", "violation") and got["reason"]
    got = _check(tmp_path, "--policy", src, "--repo", "acme/shop", "--base", "master", "--runner", "bot")
    assert (got["run"], got["fail_on"]) == ("false", "off")
    got = _check(tmp_path, "--policy", src, "--repo", "acme/shop", "--base", "base_feat", "--runner", "actions")
    assert got["run"] == "false"                                  # the bot owns this repo → no double comment
    got = _check(tmp_path, "--policy", src, "--repo", "acme/other", "--base", "x", "--runner", "actions")
    assert (got["run"], got["fail_on"]) == ("true", "none")

    got = _check(tmp_path, "--policy", f"file:{tmp_path}/missing.json", "--repo", "acme/shop", "--base", "x",
                 "--runner", "actions", "--fallback-fail-on", "violation")
    assert (got["run"], got["fail_on"]) == ("true", "violation")  # unreadable → old behaviour, never silently off
    assert "::warning::" in capsys.readouterr().out


def test_validate_command(tmp_path, capsys):
    f = tmp_path / "p.json"
    f.write_text(json.dumps(POL))
    assert policy.main(["validate", str(f)]) == 0
    f.write_text(json.dumps(dict(POL, version=3)))
    assert policy.main(["validate", str(f)]) == 1 and "version" in capsys.readouterr().out


def test_policy_py_runs_alone_with_only_the_standard_library(tmp_path):
    # the Action runs it before installing anything, so it must not import sibling modules
    shutil.copy(os.path.join(HERE, "lenscheck", "rules", "policy.py"), tmp_path / "policy.py")
    f = tmp_path / "p.json"
    f.write_text(json.dumps(POL))
    r = subprocess.run([sys.executable, "-I", str(tmp_path / "policy.py"), "validate", str(f)],
                       capture_output=True, text=True, cwd=str(tmp_path))
    assert r.returncode == 0, r.stderr


def test_the_cli_exposes_policy(tmp_path):
    f = tmp_path / "p.json"
    f.write_text(json.dumps(POL))
    r = subprocess.run([sys.executable, "-m", "lenscheck", "policy", "validate", str(f)],
                       capture_output=True, text=True, env=dict(os.environ, PYTHONPATH=HERE))
    assert r.returncode == 0, r.stdout + r.stderr


def test_the_monitored_repo_list_is_checked():
    assert policy.validate(dict(copy.deepcopy(POL), monitor=["acme/shop", "acme/billing"])) == []
    for monitor, expect in [
        ("acme/shop", "monitor: must be a list of owner/name"),
        (["acme"], "monitor[0]: must be owner/name"),
        (["acme/.."], "monitor[0]: must be owner/name"),
        (["../x"], "monitor[0]: must be owner/name"),
        (["acme/shop", "ACME/shop"], "monitor[1]: duplicate repo (names ignore case)"),
        ([f"acme/r{i}" for i in range(201)], "monitor: at most 200 repos"),
    ]:
        errs = policy.validate(dict(copy.deepcopy(POL), monitor=monitor))
        assert any(expect in e for e in errs), (expect, errs)
