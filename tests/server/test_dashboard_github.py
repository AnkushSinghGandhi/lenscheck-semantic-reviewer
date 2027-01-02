"""Dashboard pieces that talk to GitHub / Slack: PR feed, weekly digest, alerts, and the PR bot.
GitHub is faked here (an injected fetch); nothing touches the network."""

import json
import os

from lenscheck.server import dashboard
from lenscheck.server import digest
from test_dashboard import _git, _shop, _write

OPEN = {"number": 7, "title": "open write", "html_url": "https://github.com/acme/shop/pull/7",
        "state": "open", "merged_at": None, "created_at": "2026-12-07T10:00:00Z",
        "updated_at": "2026-12-08T10:00:00Z", "user": {"login": "dev"},
        "labels": [{"name": "lenscheck:🔴security"}], "head": {"sha": "aaa", "ref": "feat/open"},
        "base": {"ref": "main"}}
MERGED = {"number": 6, "title": "refactor", "html_url": "https://github.com/acme/shop/pull/6",
          "state": "closed", "merged_at": "2026-12-05T10:00:00Z", "created_at": "2026-12-04T10:00:00Z",
          "updated_at": "2026-12-05T10:00:00Z", "user": {"login": "dev"},
          "labels": [{"name": "lenscheck:🟢safe-refactor"}], "head": {"sha": "bbb"}}


def _fetch(status=None, runs=None):
    def fetch(url):
        if "/pulls?" in url:
            return [OPEN, MERGED]
        if url.endswith("/commits/aaa/status"):
            return {"statuses": status or []}
        if "/commits/aaa/check-runs" in url:
            return {"check_runs": runs or []}
        raise AssertionError(f"unexpected GitHub call: {url}")
    return fetch


def _gh_shop(tmp_path, remote="git@github.com:acme/shop.git"):
    shop = tmp_path / "shop"
    _shop(shop)
    _git(shop, "init", "-q", "-b", "main")
    _git(shop, "add", "-A")
    _git(shop, "commit", "-qm", "base")
    _git(shop, "remote", "add", "origin", remote)
    return shop


def test_github_slug_from_ssh_or_https_origin(tmp_path):
    shop = _gh_shop(tmp_path)
    assert dashboard.github_slug(str(shop)) == "acme/shop"
    _git(shop, "remote", "set-url", "origin", "https://github.com/acme/shop")
    assert dashboard.github_slug(str(shop)) == "acme/shop"
    _git(shop, "remote", "set-url", "origin", "https://gitlab.com/acme/shop.git")
    assert dashboard.github_slug(str(shop)) is None


def test_pr_feed_reads_the_label_and_the_bot_status(tmp_path):
    shop = _gh_shop(tmp_path)
    fetch = _fetch(status=[{"context": "lenscheck", "state": "failure"}])
    data = dashboard.refresh([str(shop)], str(tmp_path / "out"), prs=10, fetch=fetch)

    got = [{k: p[k] for k in ("repo", "number", "state", "sev", "check", "url", "author")} for p in data["prs"]]
    assert got == [
        {"repo": "shop", "number": 7, "state": "open", "sev": "crit", "check": "blocked",
         "url": OPEN["html_url"], "author": "dev"},
        {"repo": "shop", "number": 6, "state": "merged", "sev": "low", "check": None,
         "url": MERGED["html_url"], "author": "dev"}]


def test_pr_gate_falls_back_to_the_actions_check_run(tmp_path):
    shop = _gh_shop(tmp_path)
    done = _fetch(runs=[{"name": "review / lenscheck", "status": "completed", "conclusion": "failure"}])
    assert dashboard.refresh([str(shop)], str(tmp_path / "a"), prs=10, fetch=done)["prs"][0]["check"] == "blocked"
    busy = _fetch(runs=[{"name": "Lenscheck", "status": "in_progress", "conclusion": None}])
    assert dashboard.refresh([str(shop)], str(tmp_path / "b"), prs=10, fetch=busy)["prs"][0]["check"] == "running"


def test_pr_feed_names_the_runner_and_the_branches(tmp_path):
    shop = _gh_shop(tmp_path)
    bot = _fetch(status=[{"context": "lenscheck", "state": "failure"}])
    pr = dashboard.refresh([str(shop)], str(tmp_path / "a"), prs=10, fetch=bot)["prs"][0]
    assert (pr["runner"], pr["head"], pr["base"], pr["sha"]) == ("bot", "feat/open", "main", "aaa")
    ci = _fetch(runs=[{"name": "review / lenscheck", "status": "completed", "conclusion": "failure"}])
    assert dashboard.refresh([str(shop)], str(tmp_path / "b"), prs=10, fetch=ci)["prs"][0]["runner"] == "actions"
    assert dashboard.refresh([str(shop)], str(tmp_path / "c"), prs=10, fetch=_fetch())["prs"][0]["runner"] is None


def test_pr_feed_is_off_by_default_and_never_breaks_the_refresh(tmp_path):
    shop = _gh_shop(tmp_path)
    assert dashboard.refresh([str(shop)], str(tmp_path / "a"))["prs"] is None

    def down(url):
        raise OSError("github is down")
    data = dashboard.refresh([str(shop)], str(tmp_path / "b"), prs=10, fetch=down)
    assert data["prs"] == [] and "github is down" in data["repos"][0]["prs_error"]
    assert data["totals"]["endpoints"] == 2


DIGEST_DATA = {
    "name": "acme", "unit": "repo", "generated_at": "2026-12-08T12:00:00Z",
    "totals": {"repos": 2, "endpoints": 100, "crit": 5, "high": 2, "open_writes": 1, "pii": 3},
    "repos": [{"name": "a", "counts": {"crit": 4}, "error": None,
               "invariants": {"findings": [{"kind": "STILL-VIOLATING", "count": 2}, {"kind": "HELD", "count": 0}]}},
              {"name": "b", "counts": {"crit": 1}, "error": None, "invariants": None}],
    "trend": [{"date": "2026-12-01", "totals": {"crit": 3, "high": 2}},
              {"date": "2026-12-08", "totals": {"crit": 5, "high": 2}}],
    "prs": [{"state": "open", "check": "blocked", "updated_at": "2026-12-07T00:00:00Z"},
            {"state": "merged", "check": None, "updated_at": "2026-11-01T00:00:00Z"}],
}


def test_digest_text_is_one_glanceable_message():
    lines = dashboard.digest_text(DIGEST_DATA, url="https://lc.example/dashboard").splitlines()
    assert lines == [
        "*Lenscheck weekly — acme* · 2 repos · 100 endpoints",
        "🔴 5 critical (▲2 vs last week) · 🟠 2 high (no change)",
        "🔓 1 unauthenticated DB writes · 🛡 3 PII endpoints",
        "📏 Invariant violations: a: 2",
        "☑ PRs in the last 7 days: 1 reviewed · ⛔ 1 blocked",
        "Worst: a 🔴4, b 🔴1",
        "<https://lc.example/dashboard|Open the dashboard>"]


def test_digest_text_without_history_prs_or_url():
    d = dict(DIGEST_DATA, trend=DIGEST_DATA["trend"][-1:], prs=None)
    text = dashboard.digest_text(d)
    assert "🔴 5 critical (no history yet)" in text
    assert "PRs" not in text and "Open the dashboard" not in text


def _cur(routes, viol):
    return {"repos": [{"name": "a", "error": None,
                       "risky": [{"route": r, "sev": "crit"} for r in routes] + [{"route": "x/", "sev": "high"}],
                       "invariants": {"findings": [{"kind": "STILL-VIOLATING", "count": viol}]}}]}


def test_alerts_fire_only_on_what_got_worse():
    assert dashboard.alerts(None, _cur(["a/"], 1)) == []
    assert dashboard.alerts(_cur(["a/"], 1), _cur(["a/"], 1)) == []
    assert dashboard.alerts(_cur(["a/"], 1), _cur(["a/", "b/"], 3)) == [
        "🔴 a: 1 new critical endpoint: b/",
        "📏 a: invariant violations 1 → 3"]


def test_refresh_posts_alerts_and_keeps_them(tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr(digest, "post_slack", lambda hook, text: sent.append((hook, text)))
    shop, out = tmp_path / "shop", str(tmp_path / "out")
    _shop(shop, with_view=False)
    dashboard.refresh([str(shop)], out, alert_webhook="https://hooks/x")
    assert sent == []                               # first run = baseline, nothing to compare
    _shop(shop)                                     # an open write appears
    data = dashboard.refresh([str(shop)], out, alert_webhook="https://hooks/x")
    assert sent and sent[0][0] == "https://hooks/x" and "orders/" in sent[0][1]
    assert "orders/" in data["alerts"][0]["text"] and data["alerts"][0]["at"] == data["generated_at"]
    assert data["digest"].startswith("*Lenscheck weekly — shop*")


def test_digest_command(tmp_path, capsys):
    shop, out = tmp_path / "shop", str(tmp_path / "out")
    _shop(shop)
    assert dashboard.main(["digest", "--out", str(tmp_path / "none")]) == 1
    dashboard.refresh([str(shop)], out)
    assert dashboard.main(["digest", "--out", out]) == 0
    assert "*Lenscheck weekly — shop*" in capsys.readouterr().out


def _bot(tmp_path, findings):
    shop = _gh_shop(tmp_path)
    _write(shop, ".lenscheck/invariants.json", "[]")
    reviews, posts = [], []

    def review(url, pr=None, invariants_path=None):
        reviews.append((url, pr, invariants_path))
        return {"report": "## review", "review": {"changes": []}, "findings": findings, "changes": []}

    def post(slug, number, sha, res, blocked, dry):
        posts.append((slug, number, sha, blocked, dry))
    return shop, reviews, posts, review, post


def test_poll_reviews_each_new_open_pr_head_once(tmp_path):
    shop, reviews, posts, review, post = _bot(tmp_path, [{"kind": "NEW VIOLATION"}])
    out = str(tmp_path / "out")
    kw = dict(review=review, post=post, fetch=_fetch())

    res = dashboard.poll([str(shop)], out, **kw)
    assert reviews == [("https://github.com/acme/shop", 7, str(shop / ".lenscheck" / "invariants.json"))]
    assert posts == [("acme/shop", 7, "aaa", True, False)]            # merged PR #6 is ignored
    assert res == [{"repo": "shop", "number": 7, "sha": "aaa", "blocked": True}]

    assert dashboard.poll([str(shop)], out, **kw) == [] and len(posts) == 1   # same head → skipped


def test_poll_reviews_every_open_pr_across_pages(tmp_path):
    shop, reviews, posts, review, post = _bot(tmp_path, [])
    many = [dict(OPEN, number=n, head={"sha": f"s{n}", "ref": "feat"}) for n in range(1, 121)]

    def fetch(url):                     # GitHub pages: per_page items, page N (1-based)
        if "/pulls?" in url:
            per = int(url.split("per_page=")[1].split("&")[0])
            page = int(url.split("&page=")[1]) if "&page=" in url else 1
            return many[(page - 1) * per: page * per]
        raise AssertionError(f"unexpected GitHub call: {url}")
    dashboard.poll([str(shop)], str(tmp_path / "out"), review=review, post=post, fetch=fetch)
    assert len(reviews) == 120, f"reviewed {len(reviews)} of 120 open PRs"


def test_poll_retries_a_head_whose_post_failed(tmp_path):
    shop, reviews, posts, review, _ = _bot(tmp_path, [])
    out = str(tmp_path / "out")

    def flaky(*a):
        posts.append(a)
        if len(posts) == 1:
            raise RuntimeError("gh api 502")
    assert dashboard.poll([str(shop)], out, review=review, post=flaky, fetch=_fetch()) == []
    assert len(dashboard.poll([str(shop)], out, review=review, post=flaky, fetch=_fetch())) == 1
    assert len(posts) == 2


def test_poll_dry_run_and_gates(tmp_path):
    shop, reviews, posts, review, post = _bot(tmp_path, [])
    out = str(tmp_path / "out")
    dashboard.poll([str(shop)], out, dry=True, review=review, post=post, fetch=_fetch())
    dashboard.poll([str(shop)], out, dry=True, review=review, post=post, fetch=_fetch())
    assert [p[3:] for p in posts] == [(False, True), (False, True)]     # dry never records state

    crit = {"report": "", "review": {}, "findings": [], "changes": [{"sev": "🔴"}]}
    assert dashboard.gate(crit, "crit") is True and dashboard.gate(crit, "violation") is False
    assert dashboard.gate({"findings": [{"kind": "WEAKENING"}], "changes": []}, "violation") is True
    assert dashboard.gate({"findings": [{"kind": "NEW VIOLATION"}], "changes": []}, "none") is False


CHANGES = [{"sev": "🔴", "kind": "NEW ENDPOINT", "route": "orders/", "why": "writes orders with no auth",
            "flow": "orders/ → orders.views.create → {orders}"},
           {"sev": "🟡", "kind": "CHANGED", "route": "command:report", "why": "reads orders", "flow": "x"}]


GUARDS = [{"sev": "🟠", "kind": "widened", "op": "write orders", "route": "orders/",
           "text": "guard weakened on write `orders`: `a == 1` -> `a in (1, 2)`",
           "before": "a == 1", "after": "a in (1, 2)", "loc": "views.py:33"}]


def _reviewer(url, pr=None, invariants_path=None):
    return {"report": "", "review": {"changes": CHANGES, "guards": GUARDS}, "findings": [], "changes": CHANGES}


def test_poll_saves_each_review_and_the_feed_shows_it(tmp_path):
    shop, out = _gh_shop(tmp_path), tmp_path / "out"
    dashboard.poll([str(shop)], str(out), fail_on="crit", review=_reviewer, post=lambda *a: None, fetch=_fetch())

    bot = json.loads((out / "bot-reviews.json").read_text(encoding="utf-8"))
    assert bot["repos"]["acme/shop"]["fail_on"] == "crit" and bot["repos"]["acme/shop"]["polled_at"]
    assert bot["repos"]["acme/shop"]["error"] is None
    rv = bot["reviews"]["acme/shop#7"]
    assert rv["sha"] == "aaa" and rv["blocked"] is True and rv["reviewed_at"]
    assert rv["counts"] == {"crit": 1, "high": 0, "med": 1, "low": 0}
    assert rv["changes"][0] == {"sev": "crit", "kind": "NEW ENDPOINT", "route": "orders/",
                                "why": "writes orders with no auth"}
    assert rv["flow"] == "orders/ → orders.views.create → {orders}"
    assert rv["guards"] == [{"sev": "🟠", "kind": "widened", "route": "orders/",
                             "text": GUARDS[0]["text"], "loc": "views.py:33"}]

    open_pr, merged = dashboard.refresh([str(shop)], str(out), prs=10, fetch=_fetch())["prs"]
    assert open_pr["review"]["counts"]["crit"] == 1 and open_pr["review"]["flow"] == rv["flow"]
    assert open_pr["review"]["guards"][0]["kind"] == "widened"
    assert open_pr["runner"] == "bot"                  # the bot reviewed it, even with no status found
    assert merged["review"] is None

    bot["reviews"]["acme/shop#7"]["sha"] = "old"       # a newer push the bot hasn't reviewed yet
    (out / "bot-reviews.json").write_text(json.dumps(bot))
    assert dashboard.refresh([str(shop)], str(out), prs=10, fetch=_fetch())["prs"][0]["review"] is None


def test_poll_records_a_repo_it_could_not_read_and_dry_runs_record_nothing(tmp_path):
    shop = _gh_shop(tmp_path)

    def down(url):
        raise OSError("github is down")
    dashboard.poll([str(shop)], str(tmp_path / "out"), review=_reviewer, post=lambda *a: None, fetch=down)
    bot = json.loads((tmp_path / "out" / "bot-reviews.json").read_text(encoding="utf-8"))
    assert "github is down" in bot["repos"]["acme/shop"]["error"] and bot["reviews"] == {}

    dashboard.poll([str(shop)], str(tmp_path / "dry"), dry=True, review=_reviewer,
                   post=lambda *a: None, fetch=_fetch())
    assert not (tmp_path / "dry" / "bot-reviews.json").exists()


ACTION = "on: pull_request\njobs:\n  r:\n    steps:\n      - uses: acme/lenscheck-semantic-reviewer@v3\n" \
         "        with:\n          fail_on: violation\n"
REUSABLE = "on: pull_request\njobs:\n  review:\n    uses: acme/acme-lenscheck-ci/.github/workflows/review.yml@main\n"


def test_settings_show_how_each_repo_is_reviewed(tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    shop, out = _gh_shop(tmp_path), tmp_path / "out"
    _write(shop, ".github/workflows/ci.yml", "on: push\njobs:\n  t:\n    steps:\n      - uses: actions/checkout@v4\n")
    data = dashboard.refresh([str(shop)], str(out))
    assert data["repos"][0]["slug"] == "acme/shop"
    assert data["repos"][0]["ci"] == {"runner": None, "workflow": None, "fail_on": None,
                                      "polled_at": None, "poll_error": None}
    assert data["settings"] == {"prs": 0, "github_token": False, "github_auth": "none", "alert_webhook": False}

    _write(shop, ".github/workflows/review.yml", ACTION)
    ci = dashboard.refresh([str(shop)], str(out))["repos"][0]["ci"]
    assert (ci["runner"], ci["workflow"], ci["fail_on"]) == ("actions", ".github/workflows/review.yml", "violation")

    (out / "bot-reviews.json").write_text(json.dumps({"reviews": {}, "repos": {
        "acme/shop": {"polled_at": "2026-12-09T00:00:00Z", "fail_on": "crit", "error": None}}}))
    ci = dashboard.refresh([str(shop)], str(out))["repos"][0]["ci"]
    assert ci["runner"] == "both" and ci["polled_at"] == "2026-12-09T00:00:00Z"   # two runners → two comments

    _write(shop, ".github/workflows/review.yml", REUSABLE)     # gate lives in the called workflow
    ci = dashboard.refresh([str(shop)], str(out))["repos"][0]["ci"]
    assert (ci["runner"], ci["fail_on"]) == ("both", None)

    os.remove(shop / ".github" / "workflows" / "review.yml")
    ci = dashboard.refresh([str(shop)], str(out), alert_webhook="https://hooks.example/x")["repos"][0]["ci"]
    assert (ci["runner"], ci["workflow"], ci["fail_on"]) == ("bot", None, "crit")

    monkeypatch.setenv("GITHUB_TOKEN", "t")
    s = dashboard.refresh([str(shop)], str(out), prs=5, fetch=_fetch(),
                          alert_webhook="https://hooks.example/x")["settings"]
    assert s == {"prs": 5, "github_token": True, "github_auth": "token", "alert_webhook": True}


def _policy_file(path, rules, runner="bot"):
    path.write_text(json.dumps({"version": 1,
                                "default": {"runner": "actions", "rules": [{"base": "*", "fail_on": "none"}]},
                                "repos": {"acme/shop": {"runner": runner, "rules": rules}}}))
    return f"file:{path}"


def test_poll_follows_the_branch_rules(tmp_path):
    shop, out = _gh_shop(tmp_path), str(tmp_path / "out")
    reviews, posts, statuses = [], [], []

    def review(url, pr=None, invariants_path=None):
        reviews.append(pr)
        return _reviewer(url, pr, invariants_path)
    kw = dict(review=review, post=lambda slug, n, sha, res, blocked, dry: posts.append((n, blocked)),
              status=lambda slug, sha, state, desc, dry: statuses.append((sha, state, desc)), fetch=_fetch())

    off = _policy_file(tmp_path / "p1.json", [{"base": "base_feat", "fail_on": "violation"},
                                              {"base": "*", "fail_on": "off"}])
    res = dashboard.poll([str(shop)], out, policy=off, **kw)          # PR #7 targets main → off
    assert reviews == [] and posts == [] and statuses == [("aaa", "success", "off for main")]
    assert res[0]["off"] is True and res[0]["blocked"] is False
    dashboard.poll([str(shop)], out, policy=off, **kw)
    assert len(statuses) == 1                                         # recorded: no status spam every poll

    crit = _policy_file(tmp_path / "p2.json", [{"base": "main", "fail_on": "crit"}, {"base": "*", "fail_on": "off"}])
    dashboard.poll([str(shop)], out, policy=crit, **kw)               # the rule changed → reviewed now
    assert reviews == [7] and posts == [(7, True)]                    # CHANGES has a 🔴, crit blocks it

    actions = _policy_file(tmp_path / "p3.json", [{"base": "*", "fail_on": "violation"}], runner="actions")
    assert dashboard.poll([str(shop)], str(tmp_path / "o2"), policy=actions, **kw) == []
    assert reviews == [7]                                             # Actions owns the repo → the bot stays out
    assert "acme/shop" not in json.loads((tmp_path / "o2" / "bot-reviews.json").read_text(encoding="utf-8"))["repos"]


def test_poll_keeps_the_last_good_policy_when_the_file_breaks(tmp_path):
    shop, out = _gh_shop(tmp_path), tmp_path / "out"
    p = tmp_path / "p.json"
    src = _policy_file(p, [{"base": "*", "fail_on": "off"}])
    reviewed = []

    def review(*a, **k):
        reviewed.append(1)
        return _reviewer(*a, **k)
    kw = dict(review=review, post=lambda *a: None, status=lambda *a: None, fetch=_fetch())

    dashboard.poll([str(shop)], str(out), policy=src, **kw)
    assert (out / "policy.last-good.json").exists() and reviewed == []
    p.write_text("{broken")
    dashboard.poll([str(shop)], str(out), policy=src, **kw)
    assert reviewed == []                                             # still off, from the last good copy
    assert json.loads((out / "bot-reviews.json").read_text(encoding="utf-8"))["policy_error"]

    dashboard.poll([str(shop)], str(tmp_path / "fresh"), policy=src, fail_on="violation", **kw)
    assert reviewed == [1]                                            # no good copy yet → the old --fail-on behaviour


def test_skipped_and_neutral_actions_checks_are_not_shown_as_pass():
    def fetch_for(conclusion):
        def fetch(url):
            if url.endswith("/status"):
                return {"statuses": []}
            return {"check_runs": [{"name": "lenscheck", "status": "completed", "conclusion": conclusion}]}
        return fetch

    assert dashboard._gate("acme/shop", "abc", fetch_for("success")) == ("pass", "actions")
    assert dashboard._gate("acme/shop", "abc", fetch_for("skipped")) == ("skipped", "actions")
    assert dashboard._gate("acme/shop", "abc", fetch_for("neutral")) == ("skipped", "actions")
    assert dashboard._gate("acme/shop", "abc", fetch_for("failure")) == ("blocked", "actions")


def test_every_check_state_has_a_pr_feed_filter():
    # a state the Check filter cannot pick hides its PRs everywhere but "All" (a skipped check once did)
    import inspect
    import re
    html = open(os.path.join(os.path.dirname(dashboard.__file__), os.pardir, "web", "dashboard.html"), encoding="utf-8").read()
    options = set(re.findall(r'value="([a-z]+)"', re.search(r'<select id="prCheck".*?</select>', html, re.S).group(0)))
    states = {w for line in inspect.getsource(dashboard._gate).splitlines() if line.strip().startswith("return")
              for w in re.findall(r'"([a-z]+)"', line)} - {"actions", "bot", "success"}   # runners, a compared conclusion
    assert states == {"pass", "blocked", "running", "skipped"}, states
    assert states <= options, states - options
