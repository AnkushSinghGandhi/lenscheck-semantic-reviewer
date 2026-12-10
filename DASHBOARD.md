# Lenscheck dashboard

One page for every repo you own, or just the one you're in: the risk trend, unauthenticated
writes, the PII inventory, shared tables, invariants, the flow catalog, the PR feed,
and a weekly Slack digest. The numbers come from the same engine as `lenscheck review`, so the page
and the PR check never disagree.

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
lenscheck serve                                    # → http://127.0.0.1:8765/dashboard

# many repos: the page groups by repo and shows cross-repo shared tables and API calls
lenscheck dashboard refresh ~/code/orders ~/code/billing ~/code/users --name acme --prs 30
```

`--backfill N` replays the last N weeks of the default branch from git, so the trend isn't empty on day
one. Past weeks are cached under `snapshots/` and never recomputed.

## What's on the page

| Section | Shows | Comes from |
|---|---|---|
| Overview | endpoints, 🔴/🟠 with week-over-week change, open writes, PII count, trend, worst-first, recent PRs | `map` + snapshots |
| PR feed | recent PRs with Lenscheck's label and whether its gate blocked them | GitHub (`--prs N`) |
| Repositories / Apps | one card per repo (or per app for a single repo) | `map` |
| Shared tables | which repos (or apps) write and read the same table | `crossrepo` / `provenance` |
| PII inventory | every endpoint that handles personal data, and where it leaves | the PII edge |
| Invariants | each confirmed rule × repo: held, or how many endpoints break it | `.lenscheck/invariants.json` |
| Flow catalog | every route, task, command and signal; **Trace →** opens `/flow` for it | `flow --catalog` |
| Digest & alerts | the weekly Slack message and recent alerts | `dashboard digest`, `refresh --alert-webhook` |
| Settings | how each repo is reviewed (Actions / server bot / both), gate, access, GitHub, health | repo workflows, `bot-reviews.json`, serve |

With two or more repos, pick one in the top bar (or **Open →** on its card) to see that repo the way a single-repo dashboard looks: its apps, its app-level shared tables, its PII, flows and PRs. The link is shareable (`?repo=<name>`). Every long list has a search box.

## Commands

```bash
lenscheck dashboard refresh [REPO ...] [--repos-file F] [--out DIR] [--name NAME]
                            [--backfill N] [--prs N] [--alert-webhook URL] [--url URL]
lenscheck dashboard digest  [--out DIR] [--slack URL] [--url URL]
lenscheck dashboard poll    [REPO ...] [--repos-file F] [--out DIR] [--fail-on violation|crit|none] [--policy SRC] [--dry-run]
```

- `refresh` — analyze the repos (local clones) and write `dashboard.json`. One broken repo is reported,
  never fatal. `--prs N` reads the last N PRs per repo from GitHub (`GITHUB_TOKEN` for private repos).
  `--alert-webhook` posts to Slack only what got worse since the last refresh: a new 🔴 endpoint, or
  more invariant violations.
- `digest` — print the weekly summary; `--slack` posts it. Schedule it weekly.
- `poll` — the PR bot for repos **without GitHub Actions**: reviews each new PR push once, posts the
  sticky comment and the `lenscheck:*` label, and sets a `lenscheck` commit status. Require that status
  in branch protection to block merges. `--dry-run` prints everything and posts nothing. It also writes
  `bot-reviews.json` (the per-PR findings the PR feed shows).

Output goes to `--out`, default `$LENSCHECK_DASHBOARD_DIR` or `~/.cache/lenscheck/dashboard`;
`lenscheck serve` reads the same place.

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
- uses: AnkushSinghGandhi/lenscheck-semantic-reviewer@v3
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

Settings has three editors, all reading and writing the policy file through `GET` / `POST /api/policy`:

| Editor | Who can change it |
|---|---|
| Branch rules: runner, ordered branch rules, "Test a branch" | `lead`, `admin` |
| Monitored repos: the optional top-level `"monitor": ["owner/name", …]` list | `admin` |
| Roles: the groups in each role | `admin` |
| Accepted findings: Invariants → `viol:N` → **Accept** / **Revoke** ([details](RULES.md#accepting-a-finding)) | `lead`, `security`, `admin` |

- With a `github:` source, **Save opens a pull request** on the policy file; it applies once merged (the
  bot on its next poll, Actions on the next push). With a `file:` source it saves the file directly.
- The server checks every save again: the role (a lead can't touch roles or the monitored repos), the
  schema, `LENSCHECK_ALLOWED_ORGS` for monitored repos, and that nobody saved since you loaded the page
  (409 → reload). A rules file that can't be read can only be replaced by an admin.
- Saves need `Content-Type: application/json` and an `X-Lenscheck: 1` header, so a cross-site form can't
  post one. Each save prints an audit line (`"audit": "policy_proposed"`) with who and what.

## Running it for a team

Run `refresh` on a schedule next to `lenscheck serve`, behind your SSO proxy. One pod is enough:

```
 oauth2-proxy :4180 ──► lenscheck serve (HOST=127.0.0.1) ──reads──► /data/dashboard
 worker loop: git pull repos · poll every 5 min · refresh every 15 min · digest weekly ──writes──┘
```

```bash
# the worker loop, in its simplest form
while true; do
  for r in /data/repos/*; do git -C "$r" pull -q; done
  lenscheck dashboard poll /data/repos/svc-without-actions --out /data/dashboard
  lenscheck dashboard refresh /data/repos/* --prs 30 --out /data/dashboard --alert-webhook "$SLACK_WEBHOOK_URL"
  sleep 900
done
```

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
| `LENSCHECK_ALLOWED_ORGS` | monitored repos may only come from these GitHub owners |

Without `LENSCHECK_PII_GROUPS` everyone sees everything (the right default on your laptop). With it,
the server strips the per-endpoint PII detail from the JSON for everyone else; counts stay.

## The data file

`dashboard.json` (schema 1) is plain JSON, safe to read from your own tools: `totals`, `repos[]`
(counts, apps, risky endpoints, invariants status, errors), `tables[]`, `api_links[]`, `egress[]`,
`pii[]`, `flows[]`, `journeys[]`, `prs[]` (or `null` when the feed is off, each with its `review`),
`settings`, `trend[]`, `digest`, `alerts[]`.
