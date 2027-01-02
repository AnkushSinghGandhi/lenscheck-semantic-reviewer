"""lenscheck digest — offline unit tests. The GitHub reads are injected, so no network."""
import base64
from urllib.error import HTTPError
from urllib.parse import unquote

import pytest

from lenscheck.server import digest


def test_severity_counts_maps_each_tier():
    def fake(url):
        if "security" in url:
            return {"total_count": 3}
        if "payment" in url:
            return {"total_count": 2}
        return {"total_count": 0}
    counts = digest.severity_counts("acme", fetch=fake)
    assert counts == {"🔴": 3, "🟠": 2, "🟡": 0}


def test_unfetchable_tier_is_none_not_zero():
    def boom(url):
        raise RuntimeError("network down")
    counts = digest.severity_counts("acme", fetch=boom)
    assert counts["🔴"] is None
    # honesty rule: an unknown renders as ? in the digest, never a fake 0
    assert "?" in digest.build_digest("acme", counts)
    assert "0" not in digest.build_digest("acme", counts)


def test_build_digest_shows_counts_and_adoption():
    text = digest.build_digest("acme", {"🔴": 4, "🟠": 9, "🟡": 12},
                               adoption={"total": 20, "live": 6, "moat": 2})
    assert "acme" in text
    assert "security / PII / unauth write" in text
    assert "6/20 repos live" in text
    assert "confirmed in 2" in text


ACTION = "    steps:\n      - uses: AnkushSinghGandhi/lenscheck-semantic-reviewer@v5\n"


def github(repos, errors=()):
    """A fake GitHub. `repos` is {repo: {path: text}}; a URL that starts with one of `errors` gives a 500."""
    def fake(url):
        rest = url.split("https://api.github.com/repos/", 1)[1]
        if any(rest.startswith(e) for e in errors):
            raise HTTPError(url, 500, "error", None, None)
        repo, _, path = unquote(rest).partition("/contents/")
        files = repos.get(repo)
        if files is not None:
            if not path:
                return {"full_name": repo}
            if path in files:
                return {"content": base64.encodebytes(files[path].encode()).decode()}
            inside = [p[len(path) + 1:] for p in files if p.startswith(path + "/")]
            if inside:
                return [{"name": n} for n in inside]
        raise HTTPError(url, 404, "Not Found", None, None)
    return fake


def test_adoption_counts_checks_both_markers():
    a = digest.adoption_counts(["acme/live", "acme/full", "acme/none"], fetch=github({
        "acme/live": {".github/workflows/lenscheck.yml": ACTION},
        "acme/full": {".github/workflows/lenscheck.yml": ACTION, digest.INVARIANTS_PATH: "{}"},
        "acme/none": {"README.md": "hi"}}))
    assert a == {"total": 3, "live": 2, "moat": 1, "unknown": 0}


@pytest.mark.parametrize("name, text, live", [
    ("review.yml", ACTION, 1),
    ("my checks.yaml", ACTION, 1),
    ("ci.yml", '      - name: review\n        uses: "acme/lenscheck-semantic-reviewer@main"\n', 1),
    ("ci.yml", "    uses: acme/shared/.github/workflows/lenscheck.yml@v1\n", 1),
    ("lenscheck.yml", "    run: pip install lenscheck\n", 1),   # the file `lenscheck init` writes
    ("ci.yml", "      # - uses: AnkushSinghGandhi/lenscheck-semantic-reviewer@v5\n", 0),
    ("ci.yml", "      - uses: actions/checkout@v4 # before lenscheck\n", 0),
    ("notes.txt", ACTION, 0),
])
def test_adoption_looks_for_the_action_in_every_workflow(name, text, live):
    files = {".github/workflows/a.yml": "on: push\n", f".github/workflows/{name}": text}
    a = digest.adoption_counts(["acme/app"], fetch=github({"acme/app": files}))
    assert a == {"total": 1, "live": live, "moat": 0, "unknown": 0}


@pytest.mark.parametrize("error", [
    "acme/app/contents/.github/workflows", "acme/app/contents/.github/workflows/ci.yml",
    f"acme/app/contents/{digest.INVARIANTS_PATH}"])
def test_a_repo_that_cannot_be_read_is_unknown(error):
    repos = {"acme/app": {".github/workflows/ci.yml": "on: push\n"}, "acme/none": {"README.md": "hi"}}
    a = digest.adoption_counts(["acme/app", "acme/none"], fetch=github(repos, errors=[error]))
    assert a == {"total": 2, "live": 0, "moat": 0, "unknown": 1}


def test_a_repo_the_token_cannot_see_is_unknown():
    # GitHub answers 404, not 403, for a private repo without access
    a = digest.adoption_counts(["acme/private"], fetch=github({}))
    assert a == {"total": 1, "live": 0, "moat": 0, "unknown": 1}


@pytest.mark.parametrize("unknown, note", [(0, None), (1, "1 repo couldn't be read"), (2, "2 repos couldn't be read")])
def test_build_digest_shows_unread_repos(unknown, note):
    text = digest.build_digest("acme", {}, adoption={"total": 9, "live": 6, "moat": 2, "unknown": unknown})
    assert note in text if note else "be read" not in text


def test_slack_payload():
    assert digest.slack_payload("hi") == {"text": "hi"}
