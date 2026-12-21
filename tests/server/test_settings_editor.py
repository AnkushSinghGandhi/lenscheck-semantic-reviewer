"""The Settings editor: branch rules, monitored repos and roles are edited in the page and proposed via
/api/policy. Its branch matcher must agree with the runners' (Python fnmatch), or "Test a branch" lies."""
import fnmatch
import json
import os
import re
import shutil
import subprocess

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _page():
    with open(os.path.join(HERE, "lenscheck", "web", "dashboard.html"), encoding="utf-8") as f:
        return f.read()


def test_settings_page_has_the_editors():
    page = _page()
    for s in ('id="polEditor"', 'id="polMonitor"', 'id="polRoles"', '"api/policy"', '"X-Lenscheck"',
              "Save as PR", "Test a branch", "All other branches", "function globMatch"):
        assert s in page, s
    assert "Read-only: these live" not in page


PATTERNS = ["*", "base_feat", "release/*", "feat/??", "hot.fix-*", "*/main", "a*b*c"]
BRANCHES = ["base_feat", "base_feat_2", "release/2026.12", "release", "feat/ab", "feat/abc",
            "hot.fix-1", "hotxfix-1", "team/main", "main", "abc", "aXbYc", "", "release/a/b"]


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_the_page_matches_branches_exactly_like_the_runners():
    src = re.search(r"function globMatch\(.*?\n\}", _page(), re.S)
    assert src, "globMatch must be a top-level function ending with a closing brace on its own line"
    cases = [[b, p] for p in PATTERNS for b in BRANCHES]
    js = src.group(0) + "\nconsole.log(JSON.stringify(" + json.dumps(cases) + ".map(([b,p])=>globMatch(b,p))))"
    got = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
    want = [fnmatch.fnmatchcase(b, p) for b, p in cases]
    assert got == want, [c for c, g, w in zip(cases, got, want) if g != w]


def test_the_mode_picker_offers_exactly_the_modes_the_settings_accept():
    from lenscheck.rules.policy import MODES
    m = re.search(r"const MODE_LABEL=\{(.*?)\};", _page())
    assert m and tuple(re.findall(r"(\w+):", m.group(1))) == MODES
    page = _page()
    assert '"aria-label":"Mode"' in page and "delete DRAFT.mode" in page    # "same as default" saves no key
