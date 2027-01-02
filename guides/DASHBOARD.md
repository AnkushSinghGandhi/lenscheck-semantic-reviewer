# Lenscheck dashboard

One page for every repo you own, or just the one you're in: the risk trend, unauthenticated
writes, personal data, shared tables, repository rules, every entrypoint to trace, pull requests,
and a weekly Slack digest. The numbers come from the same engine as `lenscheck review`, so the page
and the PR check never disagree.

![The dashboard overview: totals, critical and high trend, worst repos first](../docs/images/readme/dashboard-overview.png)

```
 lenscheck dashboard refresh  ──writes──►  dashboard.json + snapshots/<date>.json
                                                 │
 lenscheck serve  →  /dashboard  ◄──GET /api/dashboard──┘   (one file, read on every request)
```

Analysis is heavy (minutes on a big repo), so it never runs on a page load: `refresh` builds one file
ahead of time, and the page only reads it.

## Quick start

```bash
# one repo: the page groups everything by Django app
lenscheck dashboard refresh . --backfill 12        # 12 weeks of trend straight from git history
lenscheck dashboard serve                          # → http://127.0.0.1:8765/dashboard

# many repos: the page groups by repo and shows cross-repo shared tables and API calls
lenscheck dashboard refresh ~/code/orders ~/code/billing ~/code/users --name acme --prs 30
```

`--backfill N` replays the last N weeks of the default branch from git, so the trend isn't empty on day
one. Past weeks are cached under `snapshots/` and never recomputed.

On your own machine (127.0.0.1, no SSO proxy) you are the admin: Settings is editable and saves to
`policy.json` next to the dashboard data.

### One page, two ways to start it

The page and its tools are the same everywhere; what differs is where the repos come from.

| | `lenscheck serve` (your machine) | `lenscheck dashboard serve` (the team server) |
|---|---|---|
| A repo is | a path on this machine, or a git URL (cloned once into a cache) | `owner/name`, cloned by the server |
| Before an analysis | nothing: your working copy is never fetched, reset or checked out | its clone is fetched |
| An empty branch means | your working tree, uncommitted changes included | the default branch |
| The data pages (Overview, Pull requests…) | shown once `lenscheck dashboard refresh` has written data; re-run it to update | kept fresh by the worker, and **Refresh** on the Overview |
| **Confirm →** on a discovered rule | adds it to the `--invariants` file the server was started with | opens a pull request on the repo's `.lenscheck/invariants.json` |
| Settings → **Repo config** | shows the repo's `.lenscheck/config.json`; you edit the file and commit it | shows it, and a lead or admin proposes a change as a pull request |
| **Tracked** findings | your list, in `~/.cache/lenscheck/tracked.json`; **Recheck** reads the working tree | the team's list, in `<out>/tracked.json`; **Recheck** fetches the newest commits |
| **Ask AI** on a trace | yes (optional agent) | no |

Both listen on `127.0.0.1` unless you pass `--host`; a server reachable from the network needs
`LENSCHECK_TOKEN` or an SSO proxy (`LENSCHECK_TRUST_PROXY=1`), or it refuses to start. A `lenscheck serve
--demo-dir` server on the network with neither shows only its pre-baked examples.

Step by step, with screenshots of both: [LOCAL_VS_HOSTED.md](LOCAL_VS_HOSTED.md).

## What's on the page

The top bar holds search (**Ctrl K**), **Alerts**, **Settings** and **Help**. Alerts and Settings appear only for the
roles that have them. The sidebar has three groups: **Team** (what is risky and what changed), **Code** (one repo up
close) and **Across repos**.

| Section | Shows | Comes from |
|---|---|---|
| Overview | 🔴/🟠 endpoints with the change since the last snapshot, open writes, personal data, every repo (or app, for one repo) worst first, and the critical and high trend. A repo's **⋯** opens its map, findings and rules; **Refresh** rebuilds the page | `map` + snapshots |
| Pull requests | recent PRs with Lenscheck's label and whether its gate blocked them; **Review →** opens a PR's review | GitHub (`--prs N`) |
| Review changes | one change (PR number, two branches, a merge or a commit): verdict, what changed, team rules broken, other repos reached, blast radius | `review`, saved per commit |
| Findings | what is risky on a branch now: every endpoint and team-rule break, NEW against a base branch, shared tables, a trend line. It starts with every monitored repo. The **Tracked by me** tab lists the findings someone is working on, with **Recheck** to confirm a fix | `map` + team rules, saved per commit |
| Repo map | every endpoint of any repo and branch with its graph and source. **Map →** on a row opens it | `map`, saved per commit |
| Trace flow | every route, task, command and signal; **Trace →** traces it in place | `flow --catalog`, `flow` |
| Repository rules | each confirmed rule × repo: held, or how many endpoints break it; also the rules a repo already follows, with **Blame** and **Confirm →** | `.lenscheck/invariants.json`, `invariants --discover` |
| Architecture | **Shared tables**: which repos (or apps) write and read the same table, and where data leaves. **Service calls**: the API calls and tasks between repos | `crossrepo` / `provenance`, saved per commit |
| Personal data | every endpoint that handles personal data, and where it leaves | the PII edge |
| Alerts (top bar) | the weekly Slack message and recent alerts | `dashboard digest`, `refresh --alert-webhook` |
| Settings (top bar) | how each repo is reviewed (Actions / server bot / both), gate, its repo config, access, GitHub, health | repo workflows, `bot-reviews.json`, `.lenscheck/config.json`, serve |

With two or more repos, pick one in the top bar (or press its name in the Overview table) to see that repo the way a single-repo dashboard looks: its apps, its app-level shared tables, its PII, flows and PRs. The link is shareable (`?repo=<name>`). Every long list has a search box.

![Every repo worst first; its ⋯ menu opens the repo map, findings and rules](../docs/images/readme/dashboard-drill.png)

| Architecture: shared tables | Personal data |
|---|---|
| ![Shared tables across repos, and egress destinations](../docs/images/readme/dashboard-shared.png) | ![Every endpoint that handles personal data](../docs/images/readme/dashboard-pii.png) |

## Commands

```bash
lenscheck dashboard refresh [REPO ...] [--repos-file F] [--out DIR] [--name NAME]
                            [--backfill N] [--prs N] [--alert-webhook URL] [--url URL]
                            [--policy SRC] [--clone-dir DIR]
lenscheck dashboard digest  [--out DIR] [--slack URL] [--url URL]
lenscheck dashboard poll    [REPO ...] [--repos-file F] [--out DIR] [--fail-on violation|crit|none] [--policy SRC] [--clone-dir DIR] [--dry-run]
lenscheck dashboard sync    [--policy SRC] --clone-dir DIR [--out DIR]
lenscheck dashboard worker  --clone-dir DIR [--policy SRC] [--out DIR] [--once] [--poll-every N]
                            [--refresh-every N] [--backfill N] [--fail-on violation|crit|none]
                            [--prs N] [--alert-webhook URL] [--url URL]
```

- `refresh` — analyze the repos (local clones) and write `dashboard.json`. One broken repo is reported,
  never fatal. `--prs N` reads the last N PRs per repo from GitHub (`GITHUB_TOKEN` for private repos).
  `--alert-webhook` posts to Slack only what got worse since the last refresh: a new 🔴 endpoint, or
  more invariant violations. `--clone-dir DIR` clones/updates the repos in Settings → Monitored repos
  and analyzes those clones (with no repo args and no `--repos-file`).
- `digest` — print the weekly summary; `--slack` posts it. Schedule it weekly.
- `poll` — the PR bot for repos **without GitHub Actions**: reviews each new PR push once, posts the
  sticky comment and the `lenscheck:*` label, and sets a `lenscheck` commit status. Require that status
  in branch protection to block merges. `--dry-run` prints everything and posts nothing. It also writes
  `bot-reviews.json` (the per-PR findings the PR feed shows). `--clone-dir DIR` works like refresh's.
- `sync` — clone or update every monitored repo under `--clone-dir` and write `sync.json`; prints one
  ✓/✗ line per repo and exits non-zero if any failed.
- `worker` — sync, poll and refresh on a schedule (see below); `--once` runs one cycle and exits.

Output goes to `--out`, default `$LENSCHECK_DASHBOARD_DIR` or `~/.cache/lenscheck/dashboard`;
`lenscheck serve` and `lenscheck dashboard serve` read the same place.

## Branch rules

One JSON file decides, per repo and per PR **base** branch, who reviews the PR and how strict the gate is.
Both runners read it: the GitHub Action (`policy` input) and the PR bot (`poll --policy`, or `LENSCHECK_POLICY`).

```json
{"version": 1,
 "default": {"runner": "actions", "rules": [{"base": "*", "fail_on": "violation"}]},
 "repos": {"acme/orders": {"runner": "bot", "rules": [
     {"base": "base_feat", "fail_on": "violation"},
     {"base": "release/*", "fail_on": "crit"},
     {"base": "*",         "fail_on": "off"}]}}}
```

- Rules are checked top to bottom; the first match wins; the last one must be `*`. Patterns take `*` and `?`.
- `fail_on`: `off` (no review; the check still goes green) · `none` (comment only) · `violation` · `crit`.
- `runner`: `actions` · `bot` · `off`. The other runner stays out, so a PR never gets two reviews.
- Repos not listed use `default`. Repo names ignore case.
- Source: `github:OWNER/REPO/PATH@REF` (read through the API; `LENSCHECK_POLICY_TOKEN` or `GITHUB_TOKEN`) or a
  file path. Keep it on a protected branch of a separate repo: a PR must never be able to edit its own gate.
- If the file can't be read, the Action falls back to its `fail_on` input and the bot to its last good copy
  (then `--fail-on`), with a warning. It never silently turns reviews off.

```bash
lenscheck policy validate lenscheck-policy.json                     # run it in CI on PRs that touch the file
lenscheck policy check --policy file:lenscheck-policy.json --repo acme/orders --base release/2 --runner bot
```

```yaml
- uses: AnkushSinghGandhi/lenscheck-semantic-reviewer@v5
  with:
    fail_on: violation                                   # used only if the rules can't be read
    policy: github:acme/lenscheck-config/lenscheck-policy.json@main
    policy_token: ${{ secrets.LENSCHECK_POLICY_TOKEN }}  # read access to that repo
```

## Who sees what

Sign-in is the SSO proxy's job (it sends `X-Forwarded-User` / `-Email` / `-Groups`). Lenscheck maps
your groups to five fixed roles and trims the dashboard JSON on the server — the page only ever
receives what your role may see.

| Role | Sees | Can do |
|---|---|---|
| `viewer` | counts and totals | view |
| `engineer` | endpoint detail and risky endpoints | view, risky, trace |
| `security` | endpoint detail and per-endpoint PII | view, risky, pii |
| `lead` | engineer's view | view, risky, trace, propose rules |
| `admin` | everything | view, risky, trace, pii, propose rules, edit access |

Add an optional top-level `access` section to the policy:

```json
"access": {"viewer": ["acme"], "engineer": ["acme:backend"], "security": ["acme:security"],
           "lead": ["acme:tech-leads"], "admin": ["acme:lenscheck-admins"]}
```

- A role's list holds group names; `"*"` means anyone who got past the proxy.
- Without the section, today's behaviour stays: everyone may see and trace, and PII is controlled by
  `LENSCHECK_PII_GROUPS`.
- `LENSCHECK_ADMIN_GROUPS` and `LENSCHECK_PII_GROUPS` add groups on top of the file (env break-glass).
- If the policy is set but unreadable, the server fails closed to `viewer` (counts only); the env
  break-glass still applies.
- With oauth2-proxy's GitHub provider the groups are the org (`acme`) and `org:team` slugs; give it
  `--scope="user:email read:org"`.

`lenscheck dashboard serve` runs a dashboard-only web app: every other page and API is a 404. It
refuses an open bind with no login, so put it behind the SSO proxy or set `LENSCHECK_TOKEN` (or pass
`--insecure` for a local demo).

## Changing it from the dashboard

Settings has these editors, all reading and writing the policy file through `GET` / `POST /api/policy`:

![Settings: repositories with their runner and gate, branch rules, monitored repos and roles](../docs/images/readme/dashboard-settings.png)

| Editor | Who can change it |
|---|---|
| Branch rules: runner, ordered branch rules, "Test a branch" | `lead`, `admin` |
| Monitored repos: the optional top-level `"monitor": ["owner/name", …]` list | `admin` |
| Roles: the groups in each role | `admin` |
| Accepted findings: Repository rules → `viol:N` → **Accept** / **Revoke** ([details](../RULES.md#accepting-a-finding)) | `lead`, `security`, `admin` |

- With a `github:` source, **Save opens a pull request** on the policy file; it applies once merged (the
  bot on its next poll, Actions on the next push). With a `file:` source it saves the file directly.
- The server checks every save again: the role (a lead can't touch roles or the monitored repos), the
  schema, `LENSCHECK_ALLOWED_ORGS` for monitored repos, and that nobody saved since you loaded the page
  (409 → reload). A rules file that can't be read can only be replaced by an admin.
- Saves need `Content-Type: application/json` and an `X-Lenscheck: 1` header, so a cross-site form can't
  post one. Each save prints an audit line (`"audit": "policy_proposed"`) with who and what.

**Repo config.** The Repositories table says what each repo's `.lenscheck/config.json` holds (its own auth
checks, personal-data fields and money words, see the [README](SETUP.md#tell-it-what-your-code-means)), or that
Lenscheck ignores it and why. The **Repo config** card below it shows the file. On `lenscheck dashboard serve` a lead
or admin edits it there and **Propose as a pull request** (`POST /api/repo-config`, needs
`LENSCHECK_REPO_WRITE_TOKEN`): the server checks it the way the engine reads it, and a config the engine would ignore
is never proposed. Reviews read the config of the PR's base branch, so a change applies once merged. Each proposal
prints an audit line (`"audit": "repo_config_proposed"`).

## Review changes, findings, map and cross-repo from the dashboard

The same server that serves the dashboard also runs the other tools, so a developer needs only the dashboard
URL. These sections are shown to engineer, security, lead and admin:

- **Review changes** (is this change safe?): pick a repo and a PR number, two branches, a merge or a commit. One
  background job computes every section, so they all describe the same commits:
  - the **verdict**: the PR comment's own headline and counts, so the comment and the dashboard never disagree;
  - **what changed**, worst first; **team rules** broken or weakened (the repo's `.lenscheck/invariants.json` at
    the base, so a change cannot loosen the rules it is checked by, the same file the server bot uses; accepted
    findings shown but not counted) and loosened guards;
  - **other repos affected**: tick which cloned repos to check (all of them, up to 10, by default). A row there is
    rated as the change that reaches it, never higher; one reached only from a changed file has no rating;
  - **blast radius** (context, no rating), **egress and intent**, and what the engine could **not see**.
  - A PR number is fetched from GitHub (`pull/N/head`). Its base comes from the GitHub API when `GITHUB_TOKEN` can
    read the PR, else it is the merge-base with the default branch, and the page says which.
- **Findings** (what is risky now): add repos as `owner/name` and pick a branch for each (or leave the default). One
  list, worst first, at the same severity as the PR comment and Review changes: every endpoint (🟡 medium behind
  a toggle, 🟢 low counted only) and every break of the repo's confirmed team rules (`auth-before-write`,
  `pii-egress-authed`, `auth-group:*`), a rule's grandfathered breaks marked **known exception**.
  - **Compare with** a base branch: findings the base does not have get **NEW** (and **only NEW** filters them).
  - **Accepted** findings come from the settings when the page is read, so accepting one needs no recompute: they
    stay listed with ✅, their reason and date, and leave the counts.
  - **Shared tables across these repos** (two or more): an endpoint that writes a table another picked repo reads
    or writes says **shared with &lt;repo&gt; (reads/writes)**.
  - Each branch keeps a point per commit (up to 90), drawn as a trend line next to it. **Export CSV** saves the
    rows on screen.
- **Tracked** (is it really fixed?): **Track** on a Findings row follows that finding. A person can **Mark resolved**
  (with a note: the PR or commit) or **Reopen**; only **Recheck** verifies. It runs the audit again on the newest
  code (hosted: the branch's newest commit; local: the working tree, uncommitted changes included) and checks the
  same finding (an endpoint by route and handler, a team-rule break by rule and route):
  - **verified** when it is gone or now below 🟠 (a tracked 🟡 needs 🟢): "Fixed at abc1234: now 🟡 …", or "Gone:
    the endpoint is not there any more" (removed, or renamed: check the new route);
  - **still there** otherwise, and a resolved finding goes back to open. 🔴 → 🟠 is better, not fixed.

  The list lives on the server (`GET` / `POST /api/tracked`, the engineer role like Findings, the
  `X-Lenscheck: 1` header on writes, an audit line per change), so on a team server everyone sees the same one.
  A recheck shares the Refresh limit: once a minute per person per branch.
- **Repo map**: every endpoint of a repo and branch, grouped by app, with filters, search and posture chips. Open one
  for its graph, its enqueued tasks and **where to look**: a fact (or a node of the graph) opens its source at the
  exact commit that was analyzed. **⚖ Invariant seed** downloads a starter team-rules file.
- **Architecture → Service calls**: pick several repos (a branch each): the tables they share (who writes, who reads, columns both
  write), the API calls and the Celery tasks between them, with filters. How one change reaches other repos is in
  its review, not here.
- **Repository rules**: **Find its rules** discovers the rules a repo's history already follows (a saved job), each with
  how often it holds and its known exceptions; **Blame** finds the commit that first broke it; **Confirm →** (lead or
  admin) opens a pull request in that repo adding the rule to `.lenscheck/invariants.json`, today's breaks kept as
  known exceptions so only new ones fire. Confirm needs `LENSCHECK_REPO_WRITE_TOKEN`; without it the page says so.
- **Trace flow**: **Trace →** in its list of entrypoints (or on any finding) traces that entrypoint in place: the overview, story
  lanes, table timeline and every step with its source, the same page `flow --html` exports. The hosted server
  takes the repo as `owner/name` only and traces a clean export of the commit, never a path on the server.
  Several matching entrypoints come back as choices. **Ask AI** is offered by `lenscheck serve` on
  your own machine only.

Every row of Review changes and Findings has **Look closer** buttons: **Map →** (the repo map, searched for
that route), **Trace →** (Trace flow, filtered to it), **Shared with →** (Service calls, with the other repos)
and **Rule →** (Repository rules, filtered to the rule). Each view keeps its state in the address, so any
view is a link you can share: `#impact?repo=acme/shop&pr=12` (or `&base=main&head=feat`, `&merge=<sha>`,
`&commit=<sha>`, plus `&others=acme/billing`), `#audit?targets=acme/shop@feat:main,acme/billing&cross=1`,
`#map?repo=acme/shop&branch=dev&q=orders/`, `#crossrepo?repos=acme/shop,acme/billing&route=orders/`,
`#flow?repo=acme/shop&q=orders/`, `#inv?repo=acme/shop&rule=auth-before-write`. A button on a Review changes row
opens the view at the exact commit that was reviewed. The old standalone pages (`/app`, `/map`, `/crossrepo`,
`/flow`) send you to the same view of the dashboard, with the same parameters. With `LENSCHECK_DASHBOARD_URL` set, the server bot's PR comment links
**Full report** to that PR's review.

**Refresh** on the Overview fetches the monitored repos and rebuilds the dashboard data in the background, with
the same PR-feed size and name the last refresh used, and posts alerts to the worker's webhook. One runs at a time,
at most once every 5 minutes whoever presses it, and never at the same time as the worker's own refresh.

Analysis is slow, so the dashboard never makes you wait for it:

- The **last result is saved** on disk, per repo, branch and commit, and shown at once, even after a restart.
- Nothing saved yet: the first request starts a background job, and the page shows "analysing…" until it lands.
- A saved result whose branch has moved on says **a newer commit exists**. **Refresh** fetches the newest
  commits and recomputes in the background, and the old result stays on screen until the new one is ready.
- The worker saves the audit of every monitored repo's default branch after each cycle in which its commit changed,
  so the first visit already has something to show.
- Ten people pressing Refresh run it once, and one person can force a refresh of the same result once a minute.

Any repo of an owner in `LENSCHECK_ALLOWED_ORGS` can be picked; it is cloned on first use. With no allowed orgs
set, only repos the server already has cloned (the monitored ones) can be picked. On the team server a repo is
always `owner/name`: paths and URLs are refused, and so are branch names that look like git options. (`lenscheck
serve` on your machine takes paths instead, and never touches your working copy.)

```
 page ──► GET /api/audit  ──► saved result (instantly) + state: fresh · stale · running · missing · failed
 page ──► POST /api/jobs  ──► one background job per result ──► a child process runs the engine ──► saved
```

Each analysis runs in its own child process, so a slow or stuck one can be killed
(`LENSCHECK_JOB_TIMEOUT`) and two never share the engine's state. Only one process at a time changes a clone
(clone, fetch, reset) or analyzes its working tree, so the worker and the server never trip over each other. The
worker also cleans up after each refresh: saved results older than `LENSCHECK_RESULTS_DAYS` or of a branch that no
longer exists, and clones picked on demand that nobody used for `LENSCHECK_CLONE_DAYS` (monitored repos are never
removed). Settings → Health shows the disk this takes.

## Running it for a team

One `lenscheck dashboard worker` process does everything: it clones/updates the monitored repos, polls
the PRs, refreshes the dashboard on a schedule and posts the weekly digest. Run it next to
`lenscheck dashboard serve`, behind your SSO proxy. One pod is enough:

![Running the dashboard for a team: worker and serve share one data folder; the settings file and SSO decide the rest](../docs/images/readme/diagram-team.png)

```
 oauth2-proxy :4180 ──► lenscheck dashboard serve (127.0.0.1) ──reads──► /data/dashboard
 worker: sync · poll every 5 min · refresh every 15 min · digest weekly ──writes──┘
```

```bash
lenscheck dashboard worker --clone-dir /data/repos --out /data/dashboard \
  --alert-webhook "$SLACK_WEBHOOK"          # settings from LENSCHECK_POLICY; alerts + Monday digest to Slack
```

Prefer cron / k8s / Actions? Run one cycle with `--once` on a schedule. It exits 1 when the sync, poll or refresh
step fails, so the scheduler shows a failed run. `--once` skips the weekly digest,
so schedule `lenscheck dashboard digest --slack URL` yourself:

```bash
# cron
*/15 * * * * lenscheck dashboard worker --once --clone-dir /data/repos --out /data/dashboard
30 4 * * 1   lenscheck dashboard digest --out /data/dashboard --slack "$SLACK_WEBHOOK"
```
```yaml
# k8s CronJob
containers:
  - name: lenscheck
    args: ["dashboard", "worker", "--once", "--clone-dir", "/data/repos", "--out", "/data/dashboard"]
```
```yaml
# GitHub Actions (in the repo that holds lenscheck-policy.json). A runner's disk is thrown away after
# each run, so the cache keeps the clones and the trend, and the artifact is the dashboard data.
on:
  schedule:
    - cron: "*/15 * * * *"
jobs:
  worker:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - uses: actions/setup-python@v7
        with: { python-version: '3.11' }
      - run: pip install lenscheck-semantic-reviewer
      - uses: actions/cache@v6
        with: { path: data, key: "lenscheck-${{ github.run_id }}", restore-keys: lenscheck- }
      - run: lenscheck dashboard worker --once --policy file:lenscheck-policy.json --clone-dir data/repos --out data/dashboard
        env: { GITHUB_TOKEN: "${{ secrets.LENSCHECK_REPOS_TOKEN }}" }   # Contents: read on the monitored repos
      - uses: actions/upload-artifact@v7
        with: { name: dashboard, path: data/dashboard }
```

- The repo list comes from Settings → Monitored repos (the policy's top-level `"monitor"`), and it is
  re-read every cycle — a merged "add repo" PR takes effect on the next cycle.
- Private repos need `GITHUB_TOKEN` with **Contents: read**. Set `LENSCHECK_GIT_BASE` for GitHub
  Enterprise (defaults to `https://github.com/`).

- Clones are partial (`--filter=blob:none`): full history for `--backfill`, blobs fetched lazily.
- A repo removed from the list stops being analyzed; its clone stays on disk.

The settings for `serve`:

| Env var (serve) | What |
|---|---|
| `LENSCHECK_DASHBOARD_DIR` | where `refresh` writes |
| `LENSCHECK_TOKEN` | require `?token=` on `/api/*` |
| `LENSCHECK_PII_GROUPS` | only these groups see **which** endpoints handle personal data |
| `LENSCHECK_TRUST_PROXY=1` | believe `X-Forwarded-Groups` (set by oauth2-proxy). Bind `HOST=127.0.0.1` so only the proxy can reach serve |
| `LENSCHECK_ALLOWED_REPOS` | Trace links only into these paths |
| `LENSCHECK_POLICY` | the policy file: `file:PATH` or `github:OWNER/REPO/PATH@REF` (branch rules, roles, monitored repos) |
| `LENSCHECK_POLICY_TOKEN` | token that can write that GitHub repo (contents + pull requests), for saving from Settings |
| `LENSCHECK_ADMIN_GROUPS` | break-glass admins, on top of the policy's roles |
| `LENSCHECK_ALLOWED_ORGS` | monitored repos, and repos picked in Findings, may only come from these GitHub owners |
| `LENSCHECK_CLONE_DIR` | where repos are cloned (default `<dashboard dir>/repos`). Set it to the worker's `--clone-dir` so they share clones |
| `LENSCHECK_JOB_WORKERS` | analyses that may run at once (default 2) |
| `LENSCHECK_JOB_TIMEOUT` | seconds before one analysis is killed (default 900) |
| `LENSCHECK_GIT_TIMEOUT` | seconds before a clone or fetch is killed (default 900) |
| `LENSCHECK_REPO_WRITE_TOKEN` | token that can open pull requests in the analyzed repos (contents + pull requests), for **Confirm →** on a discovered rule and Settings → **Repo config** |
| `LENSCHECK_DASHBOARD_URL` | the dashboard's address: the server bot's PR comment links **Full report** to that PR's review |
| `LENSCHECK_RESULTS_DAYS` | worker: days a saved result is kept (default 30) |
| `LENSCHECK_CLONE_DAYS` | worker: days an on-demand clone may sit unused before it is removed (default 30) |

`serve` also needs `GITHUB_TOKEN` or the GitHub App below (**Contents: read** on the repos people may pick) to clone private repos on demand.
Saved results live in `<dashboard dir>/results`.

### GitHub App login (instead of a token)

The dashboard can log in as a GitHub App installation instead of reading `GITHUB_TOKEN`. Nobody has to create or
rotate a personal token.

1. Register a GitHub App owned by the organization, with **Only on this account**.
2. Give it the repository permissions **Metadata: read**, **Contents: read** and **Pull requests: read**.
   - The PR bot also needs **Commit statuses: write** and **Pull requests: write**.
   - Saving Settings through a pull request needs **Contents: write** and **Pull requests: write** on the policy repo.
3. Install it on the repositories the dashboard watches, and download a private key.
4. Set `LENSCHECK_GITHUB_APP_ID` (the App ID or its client ID), `LENSCHECK_GITHUB_APP_KEY_FILE` (the key's path;
   mount it read-only) and `LENSCHECK_GITHUB_APP_INSTALLATION_ID`.

The dashboard mints a one-hour installation token and replaces it 5 minutes before it expires. When both the App and
`GITHUB_TOKEN` are set, the App wins. Signing needs the `openssl` command: the Docker image includes it and the .deb
recommends it. One dashboard uses one installation. Settings shows **GitHub access: GitHub App**.

Without `LENSCHECK_PII_GROUPS` everyone sees everything (the right default on your laptop). With it,
the server strips the per-endpoint PII detail from the JSON for everyone else; counts stay.

## Running it in Docker

Each release publishes `ghcr.io/ankushsinghgandhi/lenscheck`, also on Docker Hub as `ankushsinghgandhi/lenscheck` (tags `latest`, the major `5`, `5.1` and the full version; amd64 and arm64)
built from the release .deb, with Python, `git` and `gh` inside. It serves the dashboard by default and keeps everything in `/data`:

```bash
docker volume create lenscheck-data
# the server: refuses to start on 0.0.0.0 without a token or an SSO proxy in front
docker run -d --name lenscheck -p 8765:8765 -v lenscheck-data:/data \
  -e LENSCHECK_TOKEN="$(openssl rand -hex 16)" ghcr.io/ankushsinghgandhi/lenscheck
# the worker, from the same image and the same volume
docker run -d --name lenscheck-worker -v lenscheck-data:/data -e GITHUB_TOKEN \
  ghcr.io/ankushsinghgandhi/lenscheck lenscheck dashboard worker --clone-dir /data/repos --out /data/dashboard
```

Behind an SSO proxy (oauth2-proxy), set `LENSCHECK_TRUST_PROXY=1` instead of a token and do not publish port 8765
to the outside; only the proxy should reach it. Pin a full version tag in production so a rebuild never
changes the engine by surprise.

A platform that builds from git (Devtron and the like) or a fork can build the same image from source, without
the .deb: check out a release tag and `docker build -f Dockerfile.source -t lenscheck .`.

## The data file

`dashboard.json` (schema 1) is plain JSON, safe to read from your own tools: `totals`, `repos[]`
(counts, apps, risky endpoints, invariants status, errors), `tables[]`, `api_links[]`, `egress[]`,
`pii[]`, `flows[]`, `journeys[]`, `prs[]` (or `null` when the feed is off, each with its `review`),
`settings`, `trend[]`, `digest`, `alerts[]`.
