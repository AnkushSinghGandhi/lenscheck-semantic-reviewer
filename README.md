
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
  <a href="https://www.bestpractices.dev/projects/18855"><img src="https://www.bestpractices.dev/projects/18855/badge" alt="OpenSSF Best Practices"></a>
  <a href="https://www.bestpractices.dev/projects/18855/baseline"><img src="https://www.bestpractices.dev/projects/18855/baseline" alt="OpenSSF Baseline"></a>
  <a href="https://scorecard.dev/viewer/?uri=github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer"><img src="https://api.scorecard.dev/projects/github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/badge" alt="OpenSSF Scorecard"></a>
  <a href="https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/discussions"><img src="https://img.shields.io/badge/discussions-ask%20a%20question-7c6cf0" alt="GitHub Discussions"></a>
  <a href="https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/issues?q=is%3Aissue+is%3Aopen+label%3Aswag"><img src="https://img.shields.io/badge/swag%20issues-open%20%F0%9F%8E%81-ff69b4" alt="Issues that earn Lenscheck swag"></a>
</p>

<p align="center">
  <a href="https://lenscheck.dev"><b>Website</b></a> ·
  <a href="https://lenscheck.dev/tutorial.html"><b>Tutorial</b></a> ·
  <a href="https://lenscheck.dev/docs.html"><b>Docs</b></a> ·
  <a href="https://lenscheck.dev/features.html">Features</a> ·
  <a href="https://lenscheck.dev/compare.html">Compare</a> ·
  <a href="guides/SETUP.md">Full usage guide</a> ·
  <a href="CONTRIBUTING.md">Contributing</a>
</p>

Lenscheck reviews pull requests on **web backends**. Today it supports **Python** (Django, Flask, FastAPI); Java,
TypeScript and Go are on the [roadmap](#roadmap). It reads your code. It never runs it, uses no AI and uploads
nothing. It turns a big diff into the few things a reviewer must check:

- a new public endpoint
- a write without login
- personal data leaving the app
- a safety check that got weaker
- a rule your team has always followed that this PR breaks

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/readme/demo-dark.gif">
  <img alt="Git says a PR changes 3 files with 22 lines added and looks fine; Lenscheck's comment on the same PR says it breaks 2 team rules: personal data is reachable without login and the app calls an outside address that is not approved" src="docs/images/readme/demo.gif">
</picture>

<sub>Every screenshot here comes from `acme`, a small demo organisation built for these docs.</sub>

**Free and open source.** No account, no API key, no seat limit. The engine, the desktop app, the GitHub Action and
the team dashboard are free and run on your laptop, in your CI or on your own server. Only Lenscheck Org, for
organisations with many teams (in early pilot), is paid, and it never hides a finding.

---

## Contents

- [Quick start](#quick-start) · [Add it to your PRs](#add-it-to-your-prs) · [What it catches](#what-it-catches)
- [Why Lenscheck?](#why-lenscheck) · [How it works](#how-it-works) · [Our rule](#our-rule-never-hide-a-real-critical)
- [Documentation](#documentation) · [Framework support](#framework-support) · [How accurate is it?](#how-accurate-is-it)
- [Architecture](#architecture) · [Contributing](#contributing) · [Roadmap](#roadmap) · [FAQ](#faq)
- [Support the project](#support-the-project) · [License](#license)

---

## Quick start

```bash
pip install lenscheck-semantic-reviewer      # gives you the `lenscheck` command

cd your-django-repo
lenscheck review                             # this branch vs the default branch, in the terminal
lenscheck serve                              # the same review in your browser → http://127.0.0.1:8765/dashboard
```

You need **Python 3.9+**, with `git` and `tar` on the PATH. There are no other dependencies.

You can also install it from each [release](https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/releases):

```bash
curl -LO https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/releases/latest/download/lenscheck_latest_all.deb && sudo apt install ./lenscheck_latest_all.deb        # Debian, Ubuntu
curl -LO https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/releases/latest/download/lenscheck-latest.noarch.rpm && sudo dnf install ./lenscheck-latest.noarch.rpm   # Fedora, RHEL
docker run --rm -v "$PWD:/repo" ghcr.io/ankushsinghgandhi/lenscheck lenscheck map /repo   # no install at all
```

On a Mac (Apple silicon) or Windows, download the desktop app instead:
[`Lenscheck-latest-macos-arm64.dmg`](https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/releases/latest/download/Lenscheck-latest-macos-arm64.dmg)
or [`Lenscheck-latest-windows-x64-setup.exe`](https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/releases/latest/download/Lenscheck-latest-windows-x64-setup.exe).
It opens in its own window, and Git must be installed. The apps are not code-signed yet, so the first launch asks once:
on macOS choose **Open Anyway** in System Settings → Privacy & Security, and on Windows choose **More info** → **Run anyway**.

The .deb and .rpm also add **Lenscheck** to your app menu: one click opens the dashboard in its own window (with
Chrome, Chromium, Edge or Brave installed; otherwise in a browser tab). Closing the window stops the UI that click
started; a second click while it runs opens another window on it.

To review with your org's branch rules (the same mode and accepted findings as its CI), put one line in
`~/.config/lenscheck/app.env`:

```bash
LENSCHECK_POLICY=github:OWNER/REPO/lenscheck-policy.json@main   # a private repo uses your `gh` login
```

Your code stays on your machine; only the rules file is read.

`lenscheck serve` opens **Review changes**:

- the verdict
- the team rules the change breaks
- the other repos it reaches
- for every finding: its flow graph, its lines in the diff and the exact `file:line` to read

![Review changes: the verdict, what changed worst first, and one change opened into its before → after flow graph](docs/images/readme/review-ui.png)

New to it? The **[tutorial](https://lenscheck.dev/tutorial.html)** walks through it step by step, first on your
laptop, then for a team.

## Add it to your PRs

```bash
lenscheck init          # writes .github/workflows/lenscheck.yml; commit it and push
```

From the next PR on, Lenscheck adds:

- a **sticky comment** with the verdict and the three things to check first; it updates on every push
- one **triage label**: `lenscheck:🔴security`, `lenscheck:🟠payment`, `lenscheck:🟡new-write` or
  `lenscheck:🟢safe-refactor`

![A Lenscheck review comment on a pull request](docs/images/readme/pr-comment.png)

It never blocks a merge until you ask it to:

```yaml
- uses: AnkushSinghGandhi/lenscheck-semantic-reviewer@v5
  with:
    fail_on: none        # none · violation (break a confirmed team rule) · crit (any 🔴)
```

When you're ready, there are three more steps:

1. **Lock in your team's rules** so a PR that breaks one fails its check.
2. **Run one dashboard** for every repo.
3. **Set branch rules**, for example strict on `main` and relaxed on feature branches.

All of it is in the **[usage guide](guides/SETUP.md#set-it-up-for-your-team-4-steps)**.

### Use Lenscheck in Claude Code

With `lenscheck` on your PATH, run `lenscheck init --agent` from the project root.
It creates both the PR workflow and [Claude Code's project config](https://code.claude.com/docs/en/mcp).
If either file exists, setup stops before writing. **`--force` replaces both files**, including
other MCP servers. To keep an existing setup, add the Lenscheck entry to `.mcp.json` by hand:

```json
{
  "mcpServers": {
    "lenscheck": { "command": "lenscheck", "args": ["mcp"] }
  }
}
```

Start Claude Code in the project root, approve the server and check `/mcp`. Try asking
“Use Lenscheck to find every writer of `shop_order`, then trace `place_order`.”
`lenscheck mcp [repo]` reads a local directory (default `.`) over stdio. It exposes
`map` (optional `risky` and `app`), `provenance` (optional exact `table`) and `flow`
(required route or handler `query`). Results include file and line evidence.

## What it catches

| Finding | Example from the demo |
|---|---|
| 🔴 **A new or opened-up endpoint** | `POST api/refunds/notify` is new and open to anyone (`AllowAny`) |
| 🔴 **A database write without login** | `POST api/payments/webhook` writes `payments_payment` with no auth |
| 🔴 **Personal data leaving the app** | `customer.email` is sent to `api.mailgun.net` |
| 🟡 **A safety check that got weaker** | `if amount <= paid and not refunded` became `if amount <= paid` before a Stripe refund |
| 🔴 **A broken team rule** | "personal data only leaves from authenticated endpoints" was followed for months, and this PR breaks it |
| 🔴 **A new destination for data** | the allow-list of external hosts grows by one |
| 🟠 **A money path** | a change touches an endpoint that charges or refunds |
| **Tables shared across services** | `shop_order` is written by both `shop` and `billing` |
| **Risky dependency bumps** | a bumped package gains network, subprocess or native-code powers |
| **A PR description that contradicts the code** | it says "refactor, no behaviour change", but the PR adds an endpoint |

Severity:

- 🔴 look first (security, data flow)
- 🟠 money path
- 🟡 new write or external call
- 🟢 read-only or refactor

All the features, with screenshots: **[lenscheck.dev/features](https://lenscheck.dev/features.html)**.

## Why Lenscheck?

Code review tools fall into two camps:

- **LLM reviewers** read like a teammate, but can guess wrong.
- **Static scanners** are exact, but flag whole files instead of what the PR changed.

Lenscheck is deterministic like a scanner and looks at behavior like a reviewer.

| | LLM reviewers<br><sub>CodeRabbit, Copilot</sub> | Static scanners<br><sub>SonarQube, Semgrep</sub> | Lenscheck |
|---|:---:|:---:|:---:|
| Same PR, same review | ✗ | ✓ | ✓ |
| Your code isn't sent to an AI vendor | ✗ | ✓ | ✓ |
| Reviews the behavior change, not whole files | ~ | ~ | ✓ |
| Per endpoint: routes, auth, tables, outside calls, PII | ~ | ~ | ✓ |
| A pure rename makes no noise | ✗ | ✗ | ✓ |
| Learns your repo's own rules | ✗ | ✗ | ✓ |
| Says "verify", never "safe", when it couldn't see | ✗ | ~ | ✓ |

<sub>✓ yes · ~ partly, or with extra setup · ✗ no. Each tool's default PR review, December 2026.
Every row, per tool: [lenscheck.dev/compare](https://lenscheck.dev/compare.html).</sub>

Lenscheck doesn't replace your tests, type checker or scanner. It covers a different layer: what each endpoint
does, and whether a change broke a promise. Run it next to them.

## How it works

![How Lenscheck works: it reads your backend, records facts per endpoint, and shows them in a PR comment, a CI gate and a dashboard](docs/images/readme/diagram-how.png)

- **It reads, never runs.** Lenscheck parses the source. Nothing executes, so it is safe on any branch.
- **It is honest.** Every fact is `✓ verified`, `⚠ potential` or `? unknown`. It never says "safe" about
  something it couldn't trace.
- **One engine everywhere.** The PR comment, the web UI, the CI gate and the dashboard all use the same analysis,
  so they never disagree.

For each endpoint it follows the same edges:

- **route → handler**
- **auth**
- **tables read and written**
- **external calls**
- **background jobs**
- **cache keys**
- **personal data**

A review is the difference in those facts between the base and the head of a PR
([reading a review](guides/SETUP.md#reading-a-review)).

## Our rule: never hide a real critical

**Lenscheck never hides a real critical or high finding, and is as precise as that allows.** A false alarm costs a
reviewer a minute. A real critical shown as low can cost a breach. So:

- When Lenscheck cannot see a login check, it says **"verify"**. It never says "safe" or "logged in".
- Every engine change is measured on the open-source apps in [COVERAGE.md](guides/COVERAGE.md#3-open-source-apps-it-is-measured-on)
  before release. A change that lowers a 🔴 or 🟠 is held back until someone reads that code and agrees.
- What it cannot see yet is listed as a known gap in the same file. Nothing is dropped silently.

You choose how loud it is with a **mode**: `strict`, `balanced` (the default) or `quiet`. A confirmed 🔴 is 🔴 in
all three ([review modes](guides/SETUP.md#review-modes)).

## Documentation

| I want to… | Read |
|---|---|
| Try it step by step | [Tutorial](https://lenscheck.dev/tutorial.html) (your laptop, then your team) |
| Look up a command or flag | [Docs](https://lenscheck.dev/docs.html) · [Usage guide](guides/SETUP.md#all-commands) |
| Set it up for a team (Action, rules, gate) | [Usage guide](guides/SETUP.md#set-it-up-for-your-team-4-steps) |
| Run the team dashboard (Docker, Kubernetes, SSO) | [DASHBOARD.md](guides/DASHBOARD.md) · [Local vs hosted](guides/LOCAL_VS_HOSTED.md) |
| Understand a finding and fix it | [RULES.md](RULES.md) (every rule, with its CWE / OWASP) |
| Trace one feature end to end | [FLOW.md](guides/FLOW.md) |
| See what is shared across services | [CROSSREPO.md](guides/CROSSREPO.md) |
| Know what it can and can't see | [COVERAGE.md](guides/COVERAGE.md) |
| Compare it with CodeRabbit, Copilot, SonarQube, Semgrep | [lenscheck.dev/compare](https://lenscheck.dev/compare.html) · [CodeRabbit vs SonarQube vs Lenscheck](<https://dev.to/ankushsinghgandhi/coderabbit-vs-sonarqube-vs-lenscheck-three-different-answers-to-is-this-pr-safe-3079>) (blog) |
| Confirm findings at runtime | [lenscheck-contract](https://lenscheck.dev/contract.html) |
| Read everything in plain English | [The Complete Guide](guides/GUIDE.md) |

## Framework support

| | Django | Flask / FastAPI |
|---|---|---|
| Routes, methods, auth | ✓ `urls.py` + `include()` chains, DRF | ✓ decorators, blueprint / router prefixes, auth dependencies |
| DB reads / writes | ✓ Django ORM, raw SQL | ✓ SQLAlchemy models (`__tablename__`) |
| External calls, PII leaving the system | ✓ | ✓ |
| Background jobs | ✓ Celery tasks, management commands, signal receivers | ✓ Celery tasks |

Django is the most battle-tested path. If Lenscheck misses a route or write on Flask or FastAPI, please
[open an issue](https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/issues/new/choose) with a small
example.

**Other languages** are coming: Java (Spring Boot) first, then TypeScript and Go. See the [roadmap](#roadmap).

## How accurate is it?

When it names a table, it is right: a real-world spot check found 0 invented tables. It doesn't see everything yet.
It is measured on 24 open-source Django, Flask and FastAPI apps,
[listed with the commit measured](guides/COVERAGE.md#3-open-source-apps-it-is-measured-on). The numbers, and exactly what
it can and can't see, are in [COVERAGE.md](guides/COVERAGE.md).

What it does not see, on purpose:

- **Logic inside a function**, such as ordering, off-by-one or a wrong condition. Tests catch those.
- **Very dynamic Python**, such as runtime-generated behaviour or string-dispatched tasks. These show as ⚠ or ?.
- **Data after it leaves the process.** Once data goes through a queue or another service, static reading stops.

## Architecture

```
your repo ──► engine/  reads the code → one set of facts per endpoint
                       (route, auth, tables, external calls, jobs, cache, PII)
                 │
                 ├──► review/  base facts vs head facts → PR comment, label, HTML, JSON
                 ├──► rules/   team rules found in git history → CI gate
                 ├──► repo/    map, flow, cross-repo, provenance
                 └──► server/  web UI + team dashboard (same facts, never re-derived)
```

| Folder | What it holds |
|---|---|
| `lenscheck/engine/` | parses the code into facts: `analyzer` (Django), `frameworks` (Flask/FastAPI), `trace` |
| `lenscheck/review/` | `lenscheck review`: the semantic diff, the Markdown report and PR comment, guards, deps, posting |
| `lenscheck/rules/` | invariants (rules discovered from history), enforce (check a PR), policy (branch rules) |
| `lenscheck/repo/` | map, flow, provenance, crossrepo, schema dump |
| `lenscheck/server/` | `serve`, the dashboard, digest, access (SSO groups → roles) |
| `lenscheck/web/` | `dashboard.html` and its views (the one UI), plus static export templates |
| `action.yml` | the published GitHub Action |
| `tests/` | one folder per package, with shared fixtures |

`engine/` and `rules/` never import a feature package; `tests/test_layers.py` checks this. How new languages plug
into the same engine (a shared IR, one frontend per language) is in [ROADMAP.md](guides/ROADMAP.md).

## Contributing

> 🎁 **Swag:** fix an issue labelled [`swag`](https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/issues?q=is%3Aissue+is%3Aopen+label%3Aswag), get your PR merged, and we send you Lenscheck swag.
> Other merged PRs and contributions that help the project may get swag too.
>
> 🏆 **Landing page contest:** redesign [lenscheck.dev](https://lenscheck.dev) by **28 February 2027**. The winning
> design goes live, with credit. Rules in [#55](https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/issues/55).

Contributions are welcome: code, bug reports, docs, or a "this finding is wrong" report.

```bash
git clone https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer
cd lenscheck-semantic-reviewer
pip install pytest && pytest          # no install step: the package imports straight from the checkout
```

- **First contribution?** Pick a
  [good first issue](https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22).
  Each one names the file and line to change, the test to add, and when it is done. Comment on it to take it.
- **Start here:** [CONTRIBUTING.md](CONTRIBUTING.md) explains the dev setup, how a change is measured and what a
  good PR looks like.
- **Found a wrong finding?** Use the
  [wrong finding](https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/issues/new?template=wrong-finding.yml)
  template. These reports are the most useful ones we get.
- **Bigger idea?** Open an issue or a
  [discussion](https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/discussions) first.
- **Language support:**
  [Java](https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/issues/29),
  [TypeScript](https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/issues/30) and
  [Go](https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/issues/31) each have an issue with their
  plan. These are good places to help.

See also: [GOVERNANCE.md](.github/GOVERNANCE.md) · [SECURITY.md](SECURITY.md) (report vulnerabilities privately) ·
[CHANGELOG.md](CHANGELOG.md).

Thanks to everyone who has contributed:

<a href="https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=AnkushSinghGandhi/lenscheck-semantic-reviewer" alt="Contributors">
</a>

## Roadmap

1. **Now:** Python (Django, Flask, FastAPI).
2. **Next:** Java / Spring Boot as the pilot second language, on the same engine and the same PR comment.
3. **Then:** TypeScript (NestJS, Express) and Go (Gin, net/http).

What "supported" means for a language, and how each one is measured before it is called supported:
**[ROADMAP.md](guides/ROADMAP.md)**.

## FAQ

**Does my code leave my machine?** Lenscheck analyzes local checkouts on your machine.
Git remotes, GitHub reviews, an external policy or PyPI dependency checks can make network requests.
Set `LENSCHECK_SCAN_DEPS=0` to disable PyPI checks.

**Does it use an LLM?** The analysis and verdict run without one. In the installed app, enable **AI Assistant** in
**Preferences** to use Claude Code, Codex, Gemini CLI, Copilot CLI, Ollama or a trusted custom agent.
You can change agents for one question. Review the prompt and approve each request. Snippets are opt-in.
The separate CLI command `lenscheck flow --explain` can also include source excerpts in its request.
[Desktop workspace and privacy](guides/LOCAL_VS_HOSTED.md#using-the-installed-app)

**Will it block my team on day one?** No. The Action only comments until you choose `violation` or `crit`. Rules
you bootstrap fail only on **new** breaks.

**Already on SonarQube or code scanning?** Run Lenscheck next to them. It adds the layer they don't see: which
endpoints share a table, auth before write, and where personal data goes
([more](guides/SETUP.md#already-on-sonarqube-or-code-scanning)).

## Support the project

Everything in this repo is free. To help it keep going:

- ⭐ **Star the repo.** It helps other teams find it.
- 💜 **[Sponsor on GitHub](https://github.com/sponsors/ankushsinghgandhi).** Sponsorships first pay for signed macOS and Windows installers: about $607 the first year,
  then $228 a year ([what it buys](https://lenscheck.dev/community.html#signing)).
- 📣 **Tell us you use it** in [Discussions](https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/discussions).

## License

[Apache License 2.0](LICENSE). Use it, change it, self-host it, or ship it inside your own product or service.
Keep the license and the [NOTICE](NOTICE).

<p align="center"><sub>Made by <a href="https://warriorwhocodes.com">Ankush Singh Gandhi</a> ·
<a href="https://lenscheck.dev">lenscheck.dev</a> · ⭐ Star the repo if Lenscheck caught something for you.</sub></p>
