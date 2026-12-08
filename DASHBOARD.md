# Lenscheck dashboard

One page for every repo you own, or just the one you're in: the risk trend, unauthenticated
writes, the PII inventory, shared tables, invariants, the flow catalog, the PR feed, slow endpoints,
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
| Slow endpoints | where real requests spent their time, joined to handlers | `whyslow --save` runs (`--whyslow`) |
| Digest & alerts | the weekly Slack message and recent alerts | `dashboard digest`, `refresh --alert-webhook` |
| About this data | when it was built, which commit of each repo, errors | — |

## Commands

```bash
lenscheck dashboard refresh [REPO ...] [--repos-file F] [--out DIR] [--name NAME]
                            [--backfill N] [--prs N] [--alert-webhook URL] [--url URL]
                            [--whyslow [REPO=]FILE ...]
lenscheck dashboard digest  [--out DIR] [--slack URL] [--url URL]
lenscheck dashboard poll    [REPO ...] [--repos-file F] [--out DIR] [--fail-on violation|crit|none] [--dry-run]
```

- `refresh` — analyze the repos (local clones) and write `dashboard.json`. One broken repo is reported,
  never fatal. `--prs N` reads the last N PRs per repo from GitHub (`GITHUB_TOKEN` for private repos).
  `--alert-webhook` posts to Slack only what got worse since the last refresh: a new 🔴 endpoint, or
  more invariant violations.
- `digest` — print the weekly summary; `--slack` posts it. Schedule it weekly.
- `poll` — the PR bot for repos **without GitHub Actions**: reviews each new PR push once, posts the
  sticky comment and the `lenscheck:*` label, and sets a `lenscheck` commit status. Require that status
  in branch protection to block merges. `--dry-run` prints everything and posts nothing.

Output goes to `--out`, default `$LENSCHECK_DASHBOARD_DIR` or `~/.cache/lenscheck/dashboard`;
`lenscheck serve` reads the same place.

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

Without `LENSCHECK_PII_GROUPS` everyone sees everything (the right default on your laptop). With it,
the server strips the per-endpoint PII detail from the JSON for everyone else; counts stay.

## The data file

`dashboard.json` (schema 1) is plain JSON, safe to read from your own tools: `totals`, `repos[]`
(counts, apps, risky endpoints, invariants status, errors), `tables[]`, `api_links[]`, `egress[]`,
`pii[]`, `flows[]`, `journeys[]`, `prs[]` (or `null` when the feed is off), `slow[]`, `trend[]`,
`digest`, `alerts[]`.
