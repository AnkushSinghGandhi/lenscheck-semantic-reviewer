# Local or hosted: one dashboard, two ways to run it

Lenscheck has one web UI, the dashboard. You start it in one of two ways:

- **`lenscheck serve`** on your own machine. It reads the repos on your disk as they are.
- **`lenscheck dashboard serve`** on a server for your team. It keeps its own clones of your GitHub repos.

The pages are the same code: the Impact report, Audit, Repo map, Flow, Cross-repo and the rules work the same
way in both. What differs is where the repos come from and who can open the page.

```
              lenscheck serve  (your machine)              lenscheck dashboard serve  (team server)
 a repo is    a path:  /home/you/code/shop                 owner/name:  acme/shop
 git          never touches your working copy              fetches its own clone before an analysis
 empty branch your working tree, uncommitted code too      the default branch
 who          you, on 127.0.0.1                            your team, behind SSO, with five roles
              └────────────── same pages, same engine, results saved per commit ──────────────┘
```

| | `lenscheck serve` | `lenscheck dashboard serve` |
|---|---|---|
| A repo is | a path on this machine, or a git URL (cloned once into a cache) | `owner/name`, cloned by the server |
| Before an analysis | nothing: your working copy is never fetched, reset or checked out | its clone is fetched |
| An empty branch means | your working tree, uncommitted changes included | the default branch |
| Overview, PR feed and the other data pages | after `lenscheck dashboard refresh`; run it again to update | kept fresh by the worker, and **Refresh** on the Overview |
| **Confirm →** on a discovered rule | adds it to the `--invariants` file you started the server with | opens a pull request on the repo's `.lenscheck/invariants.json` |
| **Explain with Claude** on a trace | yes (needs the Claude Code CLI) | no |
| Who can open it | this machine only, unless you add a token or an SSO proxy | your team through SSO; the data is trimmed per role on the server |
| Saved results | `~/.cache/lenscheck/results` | `<dashboard dir>/results` |

The same Impact report, side by side: on the left a branch of a working copy on a laptop, on the right the
team server with `acme/shop`. Note the repo field, the sidebar (only the tools until there is dashboard data)
and **Reach into** (the other repos the team server watches).

| `lenscheck serve` | `lenscheck dashboard serve` |
|---|---|
| ![lenscheck serve: the Impact report of a local branch, the repo given as a path, only the tools in the sidebar](../docs/images/readme/local-impact.png) | ![lenscheck dashboard serve: the Impact report of acme/shop, with every page in the sidebar](../docs/images/readme/review-ui.png) |

---

## On your laptop: `lenscheck serve`

About five minutes, nothing to configure. Needs Python 3.9+, plus `git` and `tar`.

**1. Start it in your repo.**

```bash
pip install lenscheck-semantic-reviewer    # or the .deb / .rpm from the latest release
cd ~/code/shop
lenscheck serve                 # opens http://127.0.0.1:8765/dashboard
```

The page opens on the Impact report with this repo filled in.

**2. Check your branch before you open a PR.** Pick **Branches**: the base is your default branch and the head is
the branch you are on. **Show report** gives the verdict the PR comment will give, the team rules the change
breaks, and every change worst first. Open a change for its flow graph, its lines in the diff and where to look.

To check a pull request that is already on GitHub, give the repo as its URL (a working copy is never fetched into):

```bash
lenscheck serve --repo https://github.com/acme/shop --pr 481     # GITHUB_TOKEN for a private repo
```

**3. Trace a feature, uncommitted code included.** Open **Flow**, pick an entrypoint, or a saved journey from
`.lenscheck/journeys` or `.flows`, and leave the branch empty: the trace reads your working tree, and the page
says *dirty* when it has changes git doesn't have yet. Tick **Explain with Claude** for a plain-language overview
(minutes the first time, cached after; **Refresh** asks again). **Repo map** and **Audit** read the working tree
the same way.

![lenscheck serve: a saved journey traced on the working tree, marked dirty, with Explain with Claude](../docs/images/readme/local-flow.png)

**4. See all your repos (optional).**

```bash
lenscheck dashboard refresh ~/code/shop ~/code/billing --name acme --backfill 12
```

Reload the page: the Overview, Repositories, Shared tables, PII inventory and Invariants appear next to the tools.
Run `refresh` again to update the numbers. Your working copies stay as they are.

**5. Make a discovered rule a team rule (optional).** Start the server with the rules file it may write:

```bash
lenscheck serve --invariants .lenscheck/invariants.json
```

In **Invariants**, **Find its rules** walks the repo's history (a rule needs some history to show up). **Confirm →**
adds the rule to that file. Commit it: a review checks the rules of its base branch, so the rule is enforced once
the commit is merged.

**6. Show it to someone else.** `lenscheck serve` answers on `127.0.0.1` only. To open it on a network, pass
`--host` and set `LENSCHECK_TOKEN`, or put an SSO proxy in front (`LENSCHECK_TRUST_PROXY=1`); with neither it
refuses to start. For a public demo, save reviews of your own repo as examples and serve only those:

```bash
mkdir demos
lenscheck review . --base main --head HEAD --json demos/my-pr.json
echo '[{"id": "my-pr", "title": "My PR", "file": "my-pr.json"}]' > demos/manifest.json
lenscheck serve --demo-dir demos
```

### Using the installed app

Open **Lenscheck** from the applications menu. The toolbar and sidebar stay in place while you
scroll a report. External HTTPS links open in your default browser.

Press **?** outside a text field or choose **Keyboard shortcuts** in the command palette.
**Ctrl+K** opens the palette, **Ctrl+1** through **Ctrl+9** select the first nine visible views
and **Ctrl+R** reloads the data. A regular browser tab keeps its usual shortcuts.

---

## For the team: `lenscheck dashboard serve`

About an hour, on one small server. Two processes share one data folder: a **worker** that clones the repos,
reviews PRs on repos without GitHub Actions and refreshes the data, and **serve**, the page.

**1. Write the settings file** in a repo of its own (say `acme/lenscheck-config`): which repos to watch, who can
see what, and how strict each branch is.

```json
{
  "version": 1,
  "monitor": ["acme/shop", "acme/insta", "acme/billing"],
  "default": {"runner": "actions", "rules": [{"base": "main", "fail_on": "violation"}, {"base": "*", "fail_on": "crit"}]},
  "repos": {"acme/insta": {"runner": "actions", "rules": [{"base": "*", "fail_on": "none"}]}},
  "access": {"viewer": ["acme"], "engineer": ["acme:eng"], "security": ["acme:security"],
             "lead": ["acme:leads"], "admin": ["acme:platform"]}
}
```

Check it with `lenscheck policy validate file:lenscheck-policy.json`.

**2. Start the worker and the page.**

```bash
export GITHUB_TOKEN=...                       # Contents: read on the monitored repos
export LENSCHECK_POLICY=github:acme/lenscheck-config/lenscheck-policy.json@main
export LENSCHECK_DASHBOARD_DIR=/data/dashboard
export LENSCHECK_CLONE_DIR=/data/repos        # the page and the worker share the clones

lenscheck dashboard worker --clone-dir /data/repos --name acme &
LENSCHECK_TRUST_PROXY=1 lenscheck dashboard serve      # 127.0.0.1:8765, behind your SSO proxy
```

**3. Put sign-in in front.** [oauth2-proxy](https://oauth2-proxy.github.io/oauth2-proxy/) or your ingress passes
the user's groups; the settings file maps them to five roles (viewer, engineer, security, lead, admin), and the
server trims the data per role, so a viewer never even receives per-endpoint detail.

**4. What the team gets.** The Overview with the risk trend of every repo (and **Refresh**), the PR feed, and the
Impact report of any PR by number. Everything under Explore drills into the same repos as `owner/name`.

![lenscheck dashboard serve: the Overview of every repo, with Refresh](../docs/images/readme/dashboard-overview.png)

**5. Settings and rules.** Settings shows how each repo is reviewed (its workflow, or the server bot), the branch
rules, the monitored repos and the roles; with a `github:` settings file, saving opens a pull request
(`LENSCHECK_POLICY_TOKEN`). **Confirm →** on a discovered rule opens a pull request on the repo's
`.lenscheck/invariants.json` (`LENSCHECK_REPO_WRITE_TOKEN`, with contents and pull requests).

![lenscheck dashboard serve: Settings with each repo's workflow, branch rules, monitored repos and roles](../docs/images/readme/dashboard-settings.png)

Kubernetes, cron, scheduled Actions and every environment variable: [DASHBOARD.md](DASHBOARD.md#running-it-for-a-team).

---

## Moving from one to the other

- **Links keep their view.** `#impact?repo=…&pr=12`, `#map?repo=…&branch=dev`, `#flow?repo=…&q=orders/`: only
  the repo changes, a path on your laptop (`/home/you/code/shop`) and `owner/name` on the team server
  (`acme/shop`).
- **The files carry over.** The settings file, `.lenscheck/invariants.json` and journeys in `.lenscheck/journeys`
  work the same in both.
- **One engine.** The PR comment, the CI gate and both dashboards give the same verdict for the same commits.
