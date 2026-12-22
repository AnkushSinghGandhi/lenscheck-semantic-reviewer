<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/readme/lenscheck-logo-dark.png">
    <img src="docs/images/lenscheck-logo.png" alt="Lenscheck — semantic reviewer" width="280">
  </picture>
</p>

<h3 align="center">Git tells you which lines changed. Lenscheck tells you what changed in your backend: endpoints, login checks, tables and outside calls.</h3>

<p align="center">
  <a href="https://pypi.org/project/lenscheck-semantic-reviewer/"><img src="https://img.shields.io/pypi/v/lenscheck-semantic-reviewer?color=7c6cf0" alt="PyPI version"></a>
  <a href="https://pypi.org/project/lenscheck-semantic-reviewer/"><img src="https://img.shields.io/badge/python-3.9%2B-3776ab" alt="Python 3.9+"></a>
  <a href="https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/actions/workflows/tests.yml"><img src="https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/actions/workflows/tests.yml/badge.svg" alt="tests"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache%202.0-blue" alt="License: Apache 2.0"></a>
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#set-it-up-for-your-team-4-steps">Set up for a team</a> ·
  <a href="#step-2--comment-on-every-pr">GitHub Action</a> ·
  <a href="#step-4--one-dashboard-for-every-repo">Dashboard</a> ·
  <a href="#all-commands">Commands</a> ·
  <a href="blog/lenscheck-complete-guide.md">Complete guide</a>
</p>

Lenscheck reviews pull requests on **Python web backends** (Django, Flask, FastAPI). It reads your code
— it never runs it, uses no AI, and uploads nothing — and turns a big diff into the few things a reviewer
must check: a new public endpoint, a write without login, personal data leaving the app, a safety check
that got weaker, or a rule your team has always followed that this PR breaks.

![A Lenscheck review comment on a pull request](docs/images/readme/pr-comment.png)

<sub>Every screenshot here comes from `acme`, a small demo organisation built for these docs.</sub>

**Free.** No account, no API key, no paid tier. Runs on your laptop or in your CI.

---

## How it works

![How Lenscheck works: it reads your backend, records facts per endpoint, and shows them in a PR comment, a CI gate and a dashboard](docs/images/readme/diagram-how.png)

- **It reads, never runs.** Lenscheck parses the source. Nothing executes, so it is safe on any branch.
- **It is honest.** Every fact is `✓ verified`, `⚠ potential` or `? unknown`. It never says "safe" about
  something it couldn't trace.
- **One engine everywhere.** The PR comment, the web UI, the CI gate and the dashboard use the same
  analysis, so they never disagree.

## Our rule: never hide a real critical

**Lenscheck never hides a real critical or high finding, and is as precise as that allows.** A false alarm costs
a reviewer a minute; a real critical shown as low can cost a breach. So:

- When Lenscheck cannot see a login check, it says **"verify"**, never "safe" or "logged in".
- Every engine change is measured on the open-source apps in [COVERAGE.md](COVERAGE.md#3-open-source-apps-it-is-measured-on)
  before release, and one that lowers a 🔴 or 🟠 is held back until someone reads that code and agrees.
- What it cannot see yet is listed as a known gap in the same file, not dropped silently.

You choose how loud it is with a **mode**: `strict`, `balanced` (default) or `quiet`. A confirmed 🔴 is 🔴 in
all three; the mode only changes how an unknown login is ranked and how much the PR comment shows
([review modes](#review-modes)).

## What it catches

| Finding | Example from the demo |
|---|---|
| 🔴 **A new or opened-up endpoint** | `POST api/refunds/notify` is new and open to anyone (`AllowAny`) |
| 🔴 **A database write without login** | `POST api/payments/webhook` writes `payments_payment` with no auth |
| 🔴 **Personal data leaving the app** | `customer.email` is sent to `api.mailgun.net` |
| 🟡 **A safety check that got weaker** | `if amount <= paid and not refunded` became `if amount <= paid` before a Stripe refund |
| 🔴 **A broken team rule** | "personal data only leaves from authenticated endpoints" — held for months, broken by this PR |
| 🔴 **A new destination for data** | the allow-list of external hosts grows by one |
| 🟠 **A money path** | a change touches an endpoint that charges or refunds |
| **Tables shared across services** | `shop_order` is written by both `shop` and `billing` |
| **Risky dependency bumps** | a bumped package gains network, subprocess or native-code powers |
| **A PR description that contradicts the code** | "refactor, no behaviour change" — but it adds an endpoint |

Severity: 🔴 look first (security, data flow) · 🟠 money path · 🟡 new write or external call · 🟢 read-only or refactor.

---

## Quick start

```bash
pip install lenscheck-semantic-reviewer      # gives you the `lenscheck` command

cd your-django-repo
lenscheck review                             # this branch vs the default branch, in the terminal
lenscheck serve                              # the same review in your browser → http://127.0.0.1:8765/dashboard
```

Needs **Python 3.9+**, plus `git` and `tar` on the PATH. No other dependencies.

Other ways to get it, from each [release](https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/releases):

```bash
curl -LO https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/releases/latest/download/lenscheck_latest_all.deb && sudo apt install ./lenscheck_latest_all.deb        # Debian, Ubuntu
curl -LO https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/releases/latest/download/lenscheck-latest.noarch.rpm && sudo dnf install ./lenscheck-latest.noarch.rpm   # Fedora, RHEL
docker run --rm -v "$PWD:/repo" ghcr.io/ankushsinghgandhi/lenscheck lenscheck map /repo   # no install at all
```

The image runs the team dashboard by default; see [DASHBOARD.md](DASHBOARD.md#running-it-in-docker).

`lenscheck serve` opens the dashboard on your repo. Its **Impact report** gives the verdict, the team rules the
change breaks and the other repos it reaches, and opens every finding into its flow graph, its lines in the diff
and the exact `file:line` to read:

![The Impact report: the verdict, what changed worst first, and one change opened into its before → after flow graph](docs/images/readme/review-ui.png)

---

## Set it up for your team (4 steps)

![Adopt it one step at a time: try locally, comment on every PR, lock in your rules, see every repo](docs/images/readme/diagram-ladder.png)

Each step is useful on its own. A good rhythm: run step 2 for a week, read what it says, then turn on
the gate in step 3.

### Step 1 — Try it on your machine

```bash
lenscheck review                                    # current branch vs default branch
lenscheck review . --base main --head my-feature    # any two branches or commits
lenscheck review . --commit 9cca6d24                # one commit
lenscheck review https://github.com/acme/shop --pr 481     # a GitHub PR (GITHUB_TOKEN for private repos)
lenscheck map . --html map.html                     # every endpoint in the repo, worst first
```

The repo can be a local path or a GitHub URL (URLs are cloned into `~/.cache/lenscheck` and reused).

<details>
<summary><b>See the whole-repo map</b> (<code>lenscheck map</code>)</summary>

![lenscheck map: every endpoint grouped by app, worst first, with open/write/PII tags](docs/images/readme/repo-map.png)

</details>

### Step 2 — Comment on every PR

In each repo:

```bash
lenscheck init                                      # writes .github/workflows/lenscheck.yml
git add .github/workflows/lenscheck.yml
git commit -m "add lenscheck review" && git push
```

That's it. The next PR gets:

- a **sticky comment** (the screenshot at the top): a verdict, the three things to check first, and the
  full analysis folded underneath. It updates in place on every push;
- **inline comments** pinned to the exact changed lines, off by default (add `inline: 'true'` to opt in);
- one **triage label**: `lenscheck:🔴security`, `lenscheck:🟠payment`, `lenscheck:🟡new-write` or
  `lenscheck:🟢safe-refactor`.

It never blocks a merge in this mode. The workflow `lenscheck init` writes:

```yaml
name: Lenscheck Semantic Review
on: pull_request
permissions:
  contents: read
  pull-requests: write     # post the review comment
  issues: write            # apply the lenscheck:* label
jobs:
  lenscheck:
    runs-on: ubuntu-latest
    steps:
      - uses: AnkushSinghGandhi/lenscheck-semantic-reviewer@v5
        with:
          fail_on: none
```

<details>
<summary><b>All Action inputs</b></summary>

| Input | Default | What it does |
|---|---|---|
| `fail_on` | `none` | `none` = comment only · `violation` = fail on a broken confirmed rule · `crit` = fail on any 🔴 |
| `mode` | `balanced` | `strict` · `balanced` · `quiet`: how a finding with an unknown login is ranked and how much the comment shows ([modes](#review-modes)) |
| `invariants` | — | path to your confirmed rules file (step 3), e.g. `.lenscheck/invariants.json` |
| `comment` | `true` | post / update the sticky PR comment |
| `inline` | `true` | pin each finding to its changed line |
| `label` | `true` | apply one `lenscheck:*` label |
| `scan_deps` | `true` | look up bumped dependencies on PyPI (off = no network, shown as ⚠) |
| `policy` | — | branch rules file: `github:OWNER/REPO/PATH@REF` or a path ([branch rules](#branch-rules)) |
| `policy_token` | `github_token` | token that can read the policy repo |
| `github_token` | `${{ github.token }}` | for PR data and posting |

`@v5` always points at the latest 5.x release. Pin a full commit SHA if you need fully reproducible builds.

</details>

#### Review modes

A mode only changes how a finding is ranked when Lenscheck could not see a login check, and how much the PR
comment shows ([our rule](#our-rule-never-hide-a-real-critical)):

| Mode | A finding whose login Lenscheck could not see (write or personal data) | The PR comment |
|---|---|---|
| `strict` | 🔴 | lists every item |
| `balanced` (default) | 🟠 "verify it needs a login" | up to 10 items to check |
| `quiet` | 🟠 "verify it needs a login" | only 🔴/🟠; the "verify" ones are folded, 🟡/🟢 are counted and stay in the full report |

Set it with the Action's `mode` input, `lenscheck review --mode quiet`, `lenscheck map --mode strict`,
`LENSCHECK_MODE`, or per repo in the settings file / the dashboard's Settings page (`"mode": "strict"` next to
`"runner"`). The settings file wins over the input. The dashboard's Audit, repo map and trend follow the repo's
mode too; switching to or from `strict` restarts the trend, since its counts are not comparable. With
`fail_on: crit`, `strict` also fails the build on a finding whose login is unknown.

#### Tell it what your code means

Lenscheck reads your permission classes, field names and routes, but it cannot always tell what a custom one means.
Say it in `.lenscheck/config.json`:

```json
{"auth": {"ApiKeyPermission": "app-key", "staff_only": "login"},
 "pii_fields": ["roll_number", "guardian_mobile"],
 "money_words": ["wallet", "payout"]}
```

- `"app-key"`: the class or decorator only checks a key the client carries. An endpoint guarded by nothing else is
  "verify" (🟠 when it writes or reads personal data).
- `"login"`: it checks the user. An endpoint whose login rests only on it says so in the PR comment ("only because
  your Lenscheck config says so") in every mode, so a wrong entry is never silent.
- `pii_fields`: your own personal-data fields, counted wherever a built-in one (`email`, `phone`…) is: read, sent
  out, returned, in raw SQL or `values_list`. A name counts on any object, so pick specific ones (`roll_number`,
  not `code`).
- `money_words`: route words that mean money in your app, ranked 🟠 like `payment` or `order`; the finding names the
  word. Both lists only add findings, never remove one.

The dashboard's Settings page shows each repo's config, and on a team server a lead can propose a change there as a
pull request ([DASHBOARD.md](DASHBOARD.md#changing-it-from-the-dashboard)). A PR is always reviewed with its base
branch's config, so a PR cannot change the rules it is checked by; a PR that
changes the file is called out in the comment. An invalid file is ignored with a warning. `auth` covers Django/DRF
permission classes and view decorators, Flask decorators (and Flask-RESTful `decorators = [...]`) and FastAPI
dependencies, on the route, a parameter or a router.

### Step 3 — Lock in your rules

Your codebase already follows rules nobody wrote down — "every DB write needs a logged-in user", "personal
data only leaves from authenticated endpoints". Lenscheck finds the ones your git history has kept, and
fails a PR that breaks one.

```bash
curl -O https://raw.githubusercontent.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/main/org-baseline.sample.json
lenscheck invariants . --bootstrap --baseline org-baseline.sample.json --out .lenscheck/invariants.json
git add .lenscheck && git commit -m "confirm lenscheck rules" && git push
```

`--bootstrap` confirms the safe rules and **freezes today's exceptions as a baseline**. Old debt is
grandfathered; only **new** breaks fail. Then point the workflow at the file:

```yaml
    steps:
      - uses: actions/checkout@v7                 # so the Action can read your rules file
      - uses: AnkushSinghGandhi/lenscheck-semantic-reviewer@v5
        with:
          invariants: .lenscheck/invariants.json
          fail_on: violation                      # block a PR that breaks a confirmed rule
```

A PR that breaks a rule now fails its check, and the comment opens with the rule, the endpoint and the line:

```
🔴 NEW VIOLATION — PII read + egress only on authenticated endpoints · CWE-359
   api/refunds/notify — open (AllowAny) @ refunds/views.py:25
🔴 WEAKENING — External/PII egress limited to known destinations · CWE-201
   new destination(s) not among the 1 approved: https://api.mailgun.net/v3/acme/messages
```

- **A finding you've checked and accept?** Accept it with a reason and an expiry, so it stops failing
  until that date ([how](RULES.md#accepting-a-finding)).
- **Want `main` strict and feature branches relaxed?** Use [branch rules](#branch-rules).
- **Why did a rule break?** `lenscheck invariants . --blame <rule-id>` finds the commit.
- Every rule and finding is explained in [RULES.md](RULES.md) — what it means, why it matters, how to fix it.

### Step 4 — One dashboard for every repo

![The org dashboard: endpoints, critical and high findings with trend, open writes, PII, worst repos first](docs/images/readme/dashboard-overview.png)

**On your laptop** — point it at local clones:

```bash
lenscheck dashboard refresh ~/code/shop ~/code/billing ~/code/accounts --name acme --backfill 12
lenscheck serve                              # → http://127.0.0.1:8765/dashboard
```

`--backfill 12` replays 12 weeks of git history, so the trend isn't empty on day one; re-run `refresh` to update
the numbers. The Impact report, Repo map, Flow and the other tools run on your working copies as they are (never
fetched or reset). On your own machine you are the admin: **Settings** is editable and saves to
`~/.cache/lenscheck/dashboard/policy.json`. How the laptop and the team server differ, step by step with
screenshots of both: **[LOCAL_VS_HOSTED.md](LOCAL_VS_HOSTED.md)**.

**For the team** — one small server runs two processes:

![Running the dashboard for a team: a worker clones the monitored repos, polls PRs, refreshes and posts a digest; serve shows the page behind your SSO proxy](docs/images/readme/diagram-team.png)

1. **Make a settings file** in a separate repo (say `acme/lenscheck-config`). This one file lists the repos
   to watch, who can see what, and how strict each branch is:

   ```json
   {
     "version": 1,
     "monitor": ["acme/shop", "acme/billing", "acme/accounts", "acme/insta"],
     "default": {"runner": "actions", "rules": [{"base": "*", "fail_on": "violation"}]},
     "repos": {
       "acme/insta": {"runner": "bot", "rules": [{"base": "*", "fail_on": "none"}]}
     },
     "access": {"viewer": ["acme"], "engineer": ["acme:eng"], "security": ["acme:security"],
                "lead": ["acme:leads"], "admin": ["acme:platform"]}
   }
   ```

   Check it with `lenscheck policy validate file:lenscheck-policy.json`.

2. **Start the worker and the page:**

   ```bash
   export GITHUB_TOKEN=...                       # Contents: read on the monitored repos
   export LENSCHECK_POLICY=github:acme/lenscheck-config/lenscheck-policy.json@main
   export LENSCHECK_POLICY_TOKEN=...             # can open PRs on lenscheck-config (Settings saves)
   export LENSCHECK_DASHBOARD_DIR=/data/dashboard

   lenscheck dashboard worker --clone-dir /data/repos --name acme &   # clone · PR bot · refresh · digest
   LENSCHECK_TRUST_PROXY=1 lenscheck dashboard serve                  # 127.0.0.1:8765, behind your SSO proxy
   ```

   The worker clones every repo in `monitor`, re-reads the settings every cycle (adding a repo is just a
   merged PR), refreshes every 15 minutes, and with `--alert-webhook <slack-url>` posts alerts and a
   Monday digest to Slack. Prefer cron, a Kubernetes CronJob or a scheduled Action? Run `worker --once`
   on a schedule, plus `lenscheck dashboard digest --slack <url>` once a week.

3. **Sign-in:** put [oauth2-proxy](https://oauth2-proxy.github.io/oauth2-proxy/) (or your ingress) in front of
   `serve`. Lenscheck maps the user's groups to five roles — viewer, engineer, security, lead, admin — and
   trims the data on the server, so a viewer never even receives per-endpoint detail.

Full deployment guide — Kubernetes, cron, scheduled Actions, every env var: **[DASHBOARD.md](DASHBOARD.md)**.

#### A quick tour

| | |
|---|---|
| **Every repo, worst first** — open one for its apps, or its map<br>![Every repo worst first, each with Open → and Map →](docs/images/readme/dashboard-drill.png) | **Shared tables across services**<br>![Tables written or read by more than one repo, and where data leaves](docs/images/readme/dashboard-shared.png) |
| **PII inventory** — every endpoint that touches personal data, and where it goes<br>![PII inventory](docs/images/readme/dashboard-pii.png) | **Invariants** — each confirmed rule × repo, with accepted findings<br>![Invariants by repo](docs/images/readme/dashboard-inv.png) |

**Settings** — how each repo is reviewed, branch rules, monitored repos, roles and accepted findings,
all editable from the page (with a `github:` settings file, saving opens a pull request):

![Settings: repositories, branch rules, monitored repos and roles](docs/images/readme/dashboard-settings.png)

#### Branch rules

One rule list per repo decides **who reviews a PR** (the GitHub Action or the server bot) and **how strict
the gate is**, by the PR's base branch:

```json
"acme/shop": {"runner": "actions", "rules": [
  {"base": "main",      "fail_on": "violation"},
  {"base": "release/*", "fail_on": "crit"},
  {"base": "*",         "fail_on": "none"}
]}
```

Point the Action at it with `policy: github:acme/lenscheck-config/lenscheck-policy.json@main`. Keep the
file on a protected branch of a separate repo — a PR must never be able to edit its own gate.
Details: [DASHBOARD.md → Branch rules](DASHBOARD.md#branch-rules).

#### Repos that can't use GitHub Actions

Set `"runner": "bot"` for them. The worker's PR bot reviews each new push, posts the same comment and
label, and sets a `lenscheck` commit status you can require in branch protection.

---

## Reading a review

![One endpoint through the lens: auth, tables, external calls, PII, blast radius and rules](docs/images/readme/diagram-lens.png)

For every endpoint Lenscheck follows the same edges: **route → handler**, **auth**, **tables read and
written** (resolved to the real SQL table), **external calls**, **background jobs**, **cache keys**,
**personal data**, and the **checks guarding each write**. A review is the difference in those facts
between the base and the head of a PR.

- **Severity:** 🔴 look first · 🟠 money path · 🟡 new write / external call · 🟢 safe or refactor.
- **Status:** `✓` sure · `⚠` probably (follow the location) · `?` couldn't tell.
- **"via call":** found one hop from the handler (for example a write inside a service function); the
  location points at the real line.
- A rename with no behaviour change shows as a green "refactor, nothing to see" — facts match on the
  URL route, not on class names.

---

## All commands

| Command | What it does |
|---|---|
| `lenscheck review` | review a PR, branch range or commit |
| `lenscheck serve` | the dashboard on your machine: Impact report, repo map, flow, cross-repo and rules, on your working copies |
| `lenscheck init` | add the GitHub Action to a repo |
| `lenscheck invariants` | discover, confirm, enforce and blame your codebase's rules |
| `lenscheck dashboard` | `refresh` · `serve` · `worker` · `sync` · `poll` · `digest` — the org dashboard ([guide](DASHBOARD.md)) |
| `lenscheck policy` | `validate` / `check` the branch rules file |
| `lenscheck map` | every endpoint in a repo, grouped by app, worst first |
| `lenscheck flow` | one feature end to end: ordered steps, conditions and tables ([guide](FLOW.md)) |
| `lenscheck crossrepo` | tables shared by 2+ repos: who writes, who reads, cross-service calls ([guide](CROSSREPO.md)) |
| `lenscheck provenance` | table → endpoint map as JSON (facts only, no source — safe to share) |
| `lenscheck post` | post a review to a GitHub PR: sticky comment, inline comments, label |
| `lenscheck digest` | open PRs across an org by `lenscheck:*` label, for leadership |

<details>
<summary><b><code>lenscheck review</code> — every option</b></summary>

```bash
lenscheck review <repo> --pr 481                    # a GitHub PR
lenscheck review <repo> --commit 9cca6d24           # one commit vs its parent
lenscheck review <repo> --merge <merge-sha>         # a merge commit (^1..merge)
lenscheck review <repo> --base main --head feature  # any two refs

# outputs (Markdown is always written, for CI comments)
lenscheck review <repo> --pr 481 --out review.md --json review.json --html review.html

# enforce your rules and gate CI
lenscheck review <repo> --pr 481 --invariants .lenscheck/invariants.json --fail-on violation   # or: crit

# how far the change reaches into other services (shared DB, HTTP calls, Celery tasks)
lenscheck review ./orders --base main --head feature --crossrepo ../billing ../notifications

# confirm static findings with runtime evidence from lenscheck-contract's record mode
lenscheck review ./orders --base main --head feature --runtime observed.json
```

With `--invariants`, the review opens with a 🛡 panel that separates violations this PR **introduced**
from pre-existing ones, and flags any **weakening** of a rule (such as a new allowed external
destination). `--crossrepo` adds a 🔗 section listing every endpoint in the other repos that reads data
the change writes, up to 3 hops ([details](CROSSREPO.md#change-impact)). `--runtime` takes
[lenscheck-contract](https://github.com/AnkushSinghGandhi/lenscheck-contract)'s observations: it can
confirm a ⚠ or add what only runtime saw, but never removes a static fact.

Set `GITHUB_TOKEN` for private repos and to avoid GitHub API rate limits.

</details>

<details>
<summary><b><code>lenscheck serve</code> — the web UI</b></summary>

```bash
cd /path/to/repo && lenscheck serve      # opens http://127.0.0.1:8765/dashboard on this repo
lenscheck serve --pr 481                 # straight into a PR's Impact report (the repo as its GitHub URL)
lenscheck serve --base A --head B        # or two branches, --commit SHA, --merge SHA
```

The same dashboard the team server runs, on your own machine: a repo is a path (or a git URL), and an empty
branch means your working tree, uncommitted changes included. The **Impact report** takes a PR, two branches, a
merge or a commit; every change opens into its flow graph (`route → handler → tables / external / jobs`, PII
flagged), its lines in the diff and **Where to look**, with filters and a link per change. **Repo map**,
**Flow** (with *Explain with Claude*), **Cross-repo**, **Audit** and rule discovery sit in the sidebar. Each
result is saved for the commit it read and refreshed in the background. Options: `--repo <path-or-url>` ·
`--port 8765` · `--invariants <file>` (where **Confirm →** adds a discovered rule) · `--demo-dir <dir>` ·
`--host` · `--no-open`. Old links to `/app`, `/map`, `/crossrepo` and `/flow` open the matching view.
Local vs the team server, step by step: [LOCAL_VS_HOSTED.md](LOCAL_VS_HOSTED.md).

> `lenscheck serve` listens on this machine only (`127.0.0.1`). To serve it on a network, pass `--host` and
> set `LENSCHECK_TOKEN` or put it behind an SSO proxy (`LENSCHECK_TRUST_PROXY=1`); with neither it refuses, and
> a `--demo-dir` server shows only its demos.

</details>

<details>
<summary><b><code>lenscheck invariants</code> — discover, confirm, blame</b></summary>

```bash
lenscheck invariants . --snapshots 8          # discover → invariants_report.md + invariants.discovered.json
lenscheck invariants . --bootstrap --baseline org-baseline.sample.json --out .lenscheck/invariants.json
lenscheck invariants . --blame <rule-id>      # which commit broke it
```

Rules are ranked by how long they have held in git history — a rule that held for 800 commits was
almost certainly on purpose. Example: *"Authenticated access before any DB write"* held at 100% for most
of the project's history, then dropped to 80% — here are the 4 endpoints that broke it. Seed many repos
from one shared [`org-baseline.sample.json`](org-baseline.sample.json); auto-confirmed rules are tagged
`owner: auto-bootstrap` for later human review.

</details>

<details>
<summary><b><code>lenscheck crossrepo</code>, <code>flow</code>, <code>map</code>, <code>provenance</code>, <code>digest</code></b></summary>

```bash
lenscheck crossrepo ./orders ./billing --html crossrepo.html       # shared tables + API calls across repos
lenscheck flow . "user login" --html flow.html                     # one feature end to end
lenscheck flow . --list                                            # every entrypoint to pick from
lenscheck map . --risky --html map.html                            # only 🔴/🟠 endpoints
lenscheck provenance . --out facts.json                            # table → endpoint facts as JSON
lenscheck digest --org acme --slack "$SLACK_WEBHOOK"               # open PRs by lenscheck:* label
```

- **crossrepo** groups shared tables worst first: 🔴 **multi-writer** (2+ services write it — they must
  agree on schema and write logic), 🟡 **producer → consumer**, and read-only. `--schema` adds column-level
  rules. Guide: [CROSSREPO.md](CROSSREPO.md).
- **flow** walks one route, task or command step by step, with the tables each step touches and the
  conditions that branch it. `--explain` adds a plain-language overview written by Claude (needs the
  Claude Code CLI); everything else is deterministic. Guide: [FLOW.md](FLOW.md).
- **digest** counts open PRs per `lenscheck:*` label across an org. No re-analysis and no GitHub Advanced
  Security needed; a tier it couldn't fetch shows `?`, never a fake `0`.

</details>

### Already on SonarQube or code scanning?

Lenscheck adds the layer those tools don't see — which endpoints share a table, auth before write, where
personal data goes. Run it next to them on the same PR. Security rules carry their CWE and OWASP category
(`auth-before-write` → CWE-306 / A07:2021, `pii-egress-authed` → CWE-359 / A01:2021,
`external-egress-allowlist` → CWE-201 / A01:2021).

---

## Framework support

| | Django | Flask / FastAPI |
|---|---|---|
| Routes, methods, auth | ✓ `urls.py` + `include()` chains, DRF | ✓ decorators, blueprint / router prefixes, auth dependencies |
| DB reads / writes | ✓ Django ORM, raw SQL | ✓ SQLAlchemy models (`__tablename__`) |
| External calls, PII leaving the system | ✓ | ✓ |
| Background jobs | ✓ Celery tasks, management commands, signal receivers | ✓ Celery tasks |

Django is the most battle-tested path. If a route or write is missed on Flask or FastAPI, please open an
issue with a small example.

**Other languages** (Java, TypeScript, Go, C#…): not yet. How Lenscheck will get there, and what
"supported" will mean, is in the **[roadmap](ROADMAP.md)**.

## How accurate is it?

When it names a table it is right (0 invented in a real-world spot check), but it doesn't see everything
yet. Measured numbers, and exactly what it can and can't see: [COVERAGE.md](COVERAGE.md).
It is measured on 24 open-source Django, Flask and FastAPI apps, [listed with the commit measured](COVERAGE.md#3-open-source-apps-it-is-measured-on).

**What it does not see, on purpose:**

- **Logic inside a function** — ordering, off-by-one, a wrong condition. Tests catch those.
- **Very dynamic Python** — runtime-generated behaviour, string-dispatched tasks. Shown as ⚠ or ?.
- **Data after it leaves the process** — through a queue or another service, static reading stops.
- **Field-level data flow inside objects** — a whole `user` passed around is PII *potential*, never proven.

## FAQ

**Does my code leave my machine?** No. Lenscheck runs locally or in your CI. It calls the GitHub API for
PR data (`--pr`, the Action, the dashboard's PR feed) and PyPI for dependency bumps
(`LENSCHECK_SCAN_DEPS=0` turns that off).

**Does it use an LLM?** No. The only optional exception is `lenscheck flow --explain`, which asks the
Claude Code CLI for a written overview.

**Will it block my team on day one?** No. The Action comments only (`fail_on: none`) until you choose
`violation` or `crit`, and bootstrapped rules only fail on **new** breaks.

**Where do I learn everything?** [The Complete Guide](blog/lenscheck-complete-guide.md) explains every
command, flag and concept in plain English.

## What's in the repo

```
lenscheck/
├── cli.py              `lenscheck <command>` router (also `python -m lenscheck`)
├── gitutil.py          shared git helpers
├── engine/             reads code → facts: analyzer, frameworks (Flask/FastAPI), trace
├── review/             lenscheck review: diff (semantic diff, JSON / HTML), report (Markdown report
│                       and PR comment), guards, deps, runtime, post (sticky comment, inline comments, label)
├── rules/              invariants (discover rules from history), enforce (check a PR),
│                       policy (branch rules; stdlib only, runs before install in the Action)
├── repo/               map, flow + narrate, provenance, crossrepo + xrepo_graph, schema_dump, factindex
├── server/             serve (web UI + API), dashboard, digest, access (SSO groups → roles)
└── web/                dashboard.html + views/ (the one UI), map.html and *.template.html (static exports)
action.yml              the published GitHub Action
RULES.md                every rule: what it means, why it matters, how to fix it, CWE / OWASP
ROADMAP.md              beyond Python: the shared IR, the pilot language, what "supported" means
scripts/run.py          dev-only: dump the extractor's facts for one repo
tests/                  one folder per package (engine/, review/, rules/, repo/, server/), shared fixtures/
```

`engine/` and `rules/` never import a feature package (`tests/test_layers.py` checks it).

## License

[Apache License 2.0](LICENSE): open source. Use it, change it, self-host it, ship it inside your own product
or service; keep the license and the [NOTICE](NOTICE). There is no paid tier.
