<p align="center">
  <img src="https://raw.githubusercontent.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/main/docs/images/lenscheck-logo.png" alt="Lenscheck — semantic reviewer" width="260">
</p>

# Lenscheck Semantic Reviewer

**Git tells you which lines changed. Lenscheck tells you what changed in your backend: endpoints, login checks, tables and outside calls.**

Lenscheck reviews pull requests on **web backends**. Today it supports **Python** (Django, Flask, FastAPI); Java,
TypeScript and Go are on the [roadmap](https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/blob/main/guides/ROADMAP.md). It reads your code —
it never runs it, uses no AI, and uploads nothing — and turns a big diff into the few things a reviewer
must check: a new public endpoint, a write without login, personal data leaving the app, a safety check
that got weaker, or a rule your team has always followed that this PR breaks.

![A Lenscheck review comment on a pull request](https://raw.githubusercontent.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/main/docs/images/readme/pr-comment.png)

**Free.** No account, no API key, no paid tier. Runs on your laptop or in your CI.
Full docs, with every screenshot: **[GitHub](https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer)**.

## How it works

![How Lenscheck works](https://raw.githubusercontent.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/main/docs/images/readme/diagram-how.png)

- **It reads, never runs.** Nothing executes, so it is safe on any branch.
- **It is honest.** Every fact is `✓ verified`, `⚠ potential` or `? unknown` — never "safe" for something it didn't trace.
- **One engine everywhere.** The PR comment, the CI gate and the dashboard never disagree.

## What it catches

| Finding | Example |
|---|---|
| 🔴 A new or opened-up endpoint | `POST api/refunds/notify` is new and open to anyone |
| 🔴 A database write without login | a webhook writes `payments_payment` with no auth |
| 🔴 Personal data leaving the app | `customer.email` is sent to `api.mailgun.net` |
| 🟡 A safety check that got weaker | `if amount <= paid and not refunded` became `if amount <= paid` |
| 🔴 A broken team rule | "personal data only leaves from authenticated endpoints" |
| Tables shared across services | `shop_order` is written by both `shop` and `billing` |
| Risky dependency bumps | a bumped package gains network or subprocess powers |
| A PR description that contradicts the code | "refactor, no behaviour change" — but it adds an endpoint |

## Quick start

```bash
pip install lenscheck-semantic-reviewer

cd your-django-repo
lenscheck review          # this branch vs the default branch
lenscheck serve           # the same review in your browser → http://127.0.0.1:8765/dashboard
```

Needs Python 3.9+, plus `git` and `tar` on the PATH. No other dependencies.

![The Impact report: the verdict, what changed, and each change's flow graph](https://raw.githubusercontent.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/main/docs/images/readme/review-ui.png)

## Set it up for your team

![Adopt it one step at a time](https://raw.githubusercontent.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/main/docs/images/readme/diagram-ladder.png)

**1. Try it locally** — `lenscheck review`, `lenscheck serve`, `lenscheck map . --html map.html`.

**2. Comment on every PR** — in each repo:

```bash
lenscheck init            # writes .github/workflows/lenscheck.yml (comments only, never blocks)
```

Every PR then gets one sticky comment (updated on each push) and one `lenscheck:*` label.

**3. Lock in your rules** — learn the rules your git history has kept, and fail PRs that break one:

```bash
curl -O https://raw.githubusercontent.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/main/org-baseline.sample.json
lenscheck invariants . --bootstrap --baseline org-baseline.sample.json --out .lenscheck/invariants.json
```

```yaml
    steps:
      - uses: actions/checkout@v7                 # so the Action can read your rules file
      - uses: AnkushSinghGandhi/lenscheck-semantic-reviewer@v5
        with:
          invariants: .lenscheck/invariants.json
          fail_on: violation                      # none · violation · crit
```

Today's exceptions are frozen as a baseline, so only **new** breaks fail.

**4. One dashboard for every repo:**

```bash
lenscheck dashboard refresh ~/code/shop ~/code/billing --name acme --backfill 12
lenscheck serve                                   # → http://127.0.0.1:8765/dashboard
```

![The org dashboard](https://raw.githubusercontent.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/main/docs/images/readme/dashboard-overview.png)

The same page runs on your laptop or on a team server: [local vs hosted, step by step](https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/blob/main/guides/LOCAL_VS_HOSTED.md).

For a team, `lenscheck dashboard worker` clones the monitored repos, runs a PR bot for repos without
GitHub Actions, refreshes the data and posts a weekly Slack digest; `lenscheck dashboard serve` shows it
behind your SSO proxy, with five roles (viewer, engineer, security, lead, admin). One settings file
decides which repos are watched, who can see what, and how strict each branch is.

![Running the dashboard for a team](https://raw.githubusercontent.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/main/docs/images/readme/diagram-team.png)

Deployment guide: [DASHBOARD.md](https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/blob/main/guides/DASHBOARD.md).

## All commands

| Command | What it does |
|---|---|
| `lenscheck review` | review a PR (`--pr`), commit (`--commit`), merge (`--merge`) or range (`--base/--head`) |
| `lenscheck serve` | the dashboard on your machine: Impact report, repo map, flow, cross-repo and rules, on your working copies |
| `lenscheck init` | add the GitHub Action to a repo (`--gate` to start blocking) |
| `lenscheck invariants` | discover, confirm, enforce and `--blame` your codebase's rules |
| `lenscheck dashboard` | `refresh` · `serve` · `worker` · `sync` · `poll` · `digest` |
| `lenscheck policy` | `validate` / `check` the branch rules file |
| `lenscheck map` | every endpoint in a repo, worst first |
| `lenscheck flow` | one feature end to end ([FLOW.md](https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/blob/main/guides/FLOW.md)) |
| `lenscheck crossrepo` | tables shared by 2+ repos ([CROSSREPO.md](https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/blob/main/guides/CROSSREPO.md)) |
| `lenscheck provenance` | table → endpoint facts as JSON |
| `lenscheck post` | post a review to a GitHub PR |
| `lenscheck digest` | open PRs across an org by `lenscheck:*` label |

Output formats: Markdown, JSON, HTML (`--out`, `--json`, `--html`). Set `GITHUB_TOKEN`
for private repos. Every rule is explained in
[RULES.md](https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/blob/main/RULES.md), with its CWE / OWASP tag.

## License

Apache License 2.0: open source. Use, change, self-host and redistribute it; keep the license and NOTICE.
