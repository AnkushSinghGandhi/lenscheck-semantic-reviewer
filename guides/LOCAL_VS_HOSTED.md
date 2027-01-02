# Local or hosted: one dashboard, two ways to run it

Lenscheck has one web UI, the dashboard. You start it in one of two ways:

- **`lenscheck serve`** on your own machine. It reads the repos on your disk as they are.
- **`lenscheck dashboard serve`** on a server for your team. It keeps its own clones of your GitHub repos.

The pages are the same code: Review changes, Findings, Repo map, Trace flow, Architecture and Repository rules work the same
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
| Overview, Pull requests and the other data pages | after `lenscheck dashboard refresh`; run it again to update | kept fresh by the worker, and **Refresh** on the Overview |
| **Confirm →** on a discovered rule | adds it to the `--invariants` file you started the server with | opens a pull request on the repo's `.lenscheck/invariants.json` |
| **Ask AI** on a trace | yes (optional agent) | no |
| Who can open it | this machine only, unless you add a token or an SSO proxy | your team through SSO; the data is trimmed per role on the server |
| Saved results | `~/.cache/lenscheck/results` | `<dashboard dir>/results` |

The same review, side by side: on the left a branch of a working copy on a laptop, on the right the
team server with `acme/shop`. Note the repo field, the sidebar (only the tools until there is dashboard data)
and **Reach into** (the other repos the team server watches).

| `lenscheck serve` | `lenscheck dashboard serve` |
|---|---|
| ![lenscheck serve: the review of a local branch, the repo given as a path, only the tools in the sidebar](../docs/images/readme/local-impact.png) | ![lenscheck dashboard serve: the review of acme/shop, with every page in the sidebar](../docs/images/readme/review-ui.png) |

---

## On your laptop: `lenscheck serve`

About five minutes, nothing to configure. Needs Python 3.9+, plus `git` and `tar`.

**1. Start it in your repo.**

```bash
pip install lenscheck-semantic-reviewer    # or the .deb / .rpm from the latest release
cd ~/code/shop
lenscheck serve                 # opens http://127.0.0.1:8765/dashboard
```

The page opens on **Review changes** with this repo filled in. Click **Choose repo** to search recent
repositories or **Browse folders…** to select a Git checkout on your computer. Select the folder that contains
`.git`. You can also paste a path or Git URL. Folder browsing requires a local desktop with Zenity, KDialog
or Python's Tkinter. The team dashboard lists the server's available clones and accepts `owner/name`.

**2. Check your branch before you open a PR.** Pick **Branches**: the base is your default branch and the head is
the branch you are on. **Show report** gives the verdict the PR comment will give, the team rules the change
breaks, and every change worst first. Open a change for its flow graph, its lines in the diff and where to look.

To check a pull request that is already on GitHub, give the repo as its URL (a working copy is never fetched into):

```bash
lenscheck serve --repo https://github.com/acme/shop --pr 481     # GITHUB_TOKEN for a private repo
```

**3. Trace a feature, uncommitted code included.** Open **Flow**, pick an entrypoint, or a saved journey from
`.lenscheck/journeys` or `.flows`, and leave the branch empty: the trace reads your working tree, and the page
says *dirty* when it has changes git doesn't have yet. In a local session, tick **Offer AI explanations**
to preview a single-repository trace and choose whether to send the prompt. Refreshing a trace never contacts
an agent. **Repo map** and **Findings** read the working tree the same way.

![lenscheck serve: a saved journey traced on the working tree, marked dirty](../docs/images/readme/local-flow.png)

**4. See all your repos (optional).**

```bash
lenscheck dashboard refresh ~/code/shop ~/code/billing --name acme --backfill 12
```

Reload the page: the Overview, Architecture, Personal data and Repository rules appear next to the tools.
Run `refresh` again to update the numbers. Your working copies stay as they are.

**5. Make a discovered rule a team rule (optional).** Start the server with the rules file it may write:

```bash
lenscheck serve --invariants .lenscheck/invariants.json
```

In **Repository rules**, **Find its rules** walks the repo's history (a rule needs some history to show up). **Confirm →**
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

Open **Lenscheck** from the applications menu or run `lenscheck serve --desktop`. The app starts a
local server on the loopback interface and opens a 1340 × 980 window with system controls. If another service occupies port 8765,
Lenscheck chooses an available port. The toolbar and sidebar stay in place as you scroll. External HTTPS
links open in your default browser.

On macOS (Apple silicon), download the app from the latest release: `Lenscheck-latest-macos-arm64.dmg`. Git must be installed. The app is not code-signed yet, so the first launch shows a warning: open **System Settings → Privacy & Security** and choose **Open Anyway**. On an Intel Mac, or if you prefer Python, install with `pipx install lenscheck-semantic-reviewer` (Python 3.9 or newer) and run `lenscheck serve --desktop`. The macOS and Windows apps open in their own window. On Windows that window needs the Microsoft Edge WebView2 runtime; without it the app opens a browser window instead. With pip or pipx, install `lenscheck-semantic-reviewer[app]` for that window; without it, and on Linux, the window opens in Chrome, Edge, Brave or Chromium when one is installed, otherwise in a browser tab. On 64-bit Windows, download and run `Lenscheck-latest-windows-x64-setup.exe`. It installs for your user only, with no admin prompt, and adds **Lenscheck** to the Start menu. Git for Windows must be installed. The installer is not code-signed yet, so SmartScreen shows **Windows protected your PC**: choose **More info** and then **Run anyway**.

Use **Choose repo** for a checkout or enter its path or Git URL. **Add repo** leaves the others open.
Workspace membership, branch choices, comparison bases and the selected scope are saved in
`~/.config/lenscheck/workspace.json` (under `XDG_CONFIG_HOME` when configured). Each repository's **⋯**
menu opens its map, saved APIs and rules, and **Branch and comparison…** compares a branch with a base or
removes the checkout from the workspace. Removing leaves its files alone.

The sidebar has three groups: **Workspace** (Overview, Review changes, Findings), **Code** (Repo map, Trace
flow, Architecture, Repository rules) and **Saved** (Saved APIs, Saved traces, Notes). The top bar holds the
search (**Ctrl+K**), **Scan activity**, **Preferences** and **Help**.

**Overview** reads saved local audits. Select **Scan** or **Scan all** to analyze changes; a scan also
refreshes that checkout's **Repo map**. A URL may need a clone or fetch during a scan. Only current results
contribute to Critical and High counts. Select a count in the summary strip to open the matching
**Findings**. Stale and failed scans keep their last report available.
**Tracked by me**, a tab in **Findings**, verifies a fix only after a complete audit of the current revision. If a file fails
to parse or the checkout changes during a recheck, fix the problem and recheck. A later complete scan
reopens a verified finding if it appears again. A stored team dashboard never enables team administration
in the desktop window. A configured policy still applies to analysis. Repository rules are read-only here.

### Skip files Python cannot parse

A file Python cannot parse, such as a stray copy or old Python 2 code, marks every scan of its repository
**Incomplete**. Select **Why?** on the repository row to see the files, then **Skip these files**. Lenscheck
adds them to `ignore_paths` in that checkout's `.lenscheck/config.json` and scans again. An endpoint whose
code is in a skipped file shows an unknown login, never a safe one, and the row says how many files were
skipped. To undo, choose **Skipped files…** in the repository's **⋯** menu. Commit the config to share it
with your team, or add `.lenscheck/` to `.git/info/exclude` to keep it on this computer.

### Choose a mode

**Preferences → Mode** sets how every local scan and review ranks a login Lenscheck could not see:
**Strict** (Critical), **Balanced** (High, "verify", the default) or **Quiet** (a review shows only Critical
and High). A connected team policy still decides for the repositories it names a mode for. Select **Scan all
now** after changing it to update existing results.

### Adjust the workspace

Drag the right edge of the sidebar, or focus it with Tab and press the left or right arrow. Double-click it
or press Enter to reset it. The app saves the width in local browser storage. At narrow widths, the layout
stacks automatically.

### Switch repository maps

With several repositories open, choose a tab in **Repo map**. The first visit starts an analysis
if there is no saved result. Each tab remembers its branch, search, filters, expanded endpoints
and scroll position for the current session. Switching tabs leaves the scope of **Overview** unchanged.
When files have changed, the app shows the saved map with a warning. Choose **Refresh** to update it
or rebuild a cleared result. Switching tabs in **Saved APIs** keeps you in saved snapshots.

### Try incremental analysis

**Preferences → Incremental analysis (Beta)** is off by default. The choice applies to all
local working-tree maps in this workspace, including map refreshes for watched APIs. It survives a restart.
The first scan without a usable snapshot runs in full. Later maps can reuse unchanged endpoints from
a local cache. The map shows how many entries it reused or why it ran a full analysis.

A missed dependency can leave an outdated graph or hide a Critical or High finding. Reuse can slow
down some repositories. For a fresh result, turn the option off and select **Refresh** in **Repo map**.
Changing the preference leaves saved reports and running jobs alone. Findings, tracked rechecks,
change reviews and scans of named branches keep their full analysis.

### Report an issue

Choose **Report an issue** in the **Help** menu (**?** in the top bar) or search for it with **Ctrl+K**. GitHub opens the public
issue forms for bugs, incorrect findings and feature requests. **Email the maintainer** opens a draft
in your email app. If you have no mail app configured, use **Copy email** instead. You decide what to
include and when to submit. Remove sensitive details before sharing. For security issues, use the
private reporting link in the dialog.

### Review your uncommitted changes

In **Review changes**, choose **Working tree**. It compares `HEAD` (or a branch or commit you pick) with your
staged, unstaged and untracked files, read from a copy, so Git (branch, index, stash) is never changed. An edit
after the report marks it out of date (press Refresh). Untracked files the analyzer does not read are listed as
**Not analyzed** and ignored files are not read. An edit that changes no endpoint's behaviour shows under
**Files changed** but not as a changed endpoint. Source links require the exact revision.
If a working tree changes, refresh the report before opening source again.

### Save and watch an API

In **Repo map**, expand an HTTP endpoint and select **Bookmark API**. Reopen it from **Saved APIs** in the
sidebar or **Saved APIs** in its repository's **⋯** menu in **Overview**.
The desktop app keeps every version of the graph, evidence locations and analysis revision in
`history.db` beside `workspace.json`, readable only by you. A version omits source files and survives
cache cleanup. Bookmarks from an earlier release are imported once from `saved-apis.json`, which stays as it was.

Opening, comparing or reviewing a bookmark runs no analysis. Each new map of that repository and branch
adds a version when the scan finishes, even while the library is closed. **Save version** pins the current map as the baseline.
Choose two versions and select **Compare** to see added and removed reads, writes, calls and tasks on the
graph and as a list. The 30 newest automatic versions of each API are kept, plus every saved, baseline and
reviewed one.

Select **Watch changes** to follow an API. **Scan** then maps that repository too, and **Overview** lists
each watched API that changed since your last review. **Mark reviewed** clears it. A map with unreadable
files shows **Needs recheck** instead of reporting no change, and an edit made after the last map shows
**Map update needed**. **Remove bookmark** deletes the API and all its versions. Closing a repository keeps
its bookmarks for when you add the same path again.

A handler renamed on the same route keeps its history. When a route moves, the saved API offers **Relink**
to the new route and joins the histories only after you confirm. If you checked out another branch since
your last review, choose **Compare across branches** or **Start a separate baseline**. **Changes only**
hides the parts of the compared graph that stayed the same.

**Side by side** shows the two versions next to each other with one zoom (Zoom in, Zoom out, Reset zoom;
Ctrl + wheel, drag to pan); selecting a change highlights both ends of its path; the Saved APIs tab shows
how much history is stored, and **Clean up** previews which old automatic versions it would remove (saved,
baseline, reviewed, latest and note-linked versions stay) before you confirm.

### Find and keep local evidence

Type a query into **Ctrl+K** and choose its last row, **Search workspace for …**. Search reads
the last maps and findings for the configured branches, plus saved APIs, traces and personal notes.
Results include endpoint handlers, models and tables represented in the map. A missing map is listed
separately. Filter by checkout, type, HTTP method and severity. **Open evidence** reads the exact
revision shown in the results. Back restores your query and filters. Searches and saved reads run no
analysis. Open **Repo map** to build or refresh a missing map.

The **Saved** group holds saved APIs (**All** or **Watched**), saved traces and notes; **Scan activity** in
the top bar lists recent scans. Use
**Save trace** on a single-repository flow to keep its overview, steps and timeline. Reopening a saved
trace works after the result cache is cleared. Snapshots omit embedded source excerpts and screenshots.
**Add note** attaches local text to a finding, endpoint, saved API or saved trace. Notes keep the recorded
revision. A note shows **Historical** when the original analysis remains available after a newer scan.
Deleting a saved trace or API keeps its notes. A missing reference appears as **Detached**.
Use **Relink** to choose other evidence in the same checkout. The original reference stays on the
note. Edit or delete notes from the Notes tab.

The desktop app stores notes, trace snapshots and up to 200 recent scan records per checkout in
`library.db` beside `workspace.json`. Scan history starts with this version and records the outcome,
duration, scope and available revision. **Open result** shows retained facts from a map, audit, review,
architecture comparison or complete single-repo trace. The app keeps up to 20 results per checkout
within a 32 MiB compressed budget, skipping individual results larger than 8 MiB. Explicitly saved
APIs and traces are independent of these limits. Older entries, including ui12 records, can have only
metadata. Raw diffs and source excerpts are excluded. Removing a checkout hides its records. Add the
same path again to see them. Use **Reconnect** if a checkout moves. Tracked findings move with its library and history.
Existing histories stay separate.

### Group repositories

Choose **Manage collections** in the repository selector. Name a collection, check the repositories
and save. A checkout can appear in several collections. Use the same menu to rename, duplicate or
delete a collection. The selected collection filters Overview, Findings, the Saved pages and search.
Review the checkout list before any multi-repo scan. Deleting a collection leaves the repositories intact.

### Explore relationships and coverage

In **Architecture**, explicitly add two or more repositories to the comparison. Filter the service graph
by repository or relationship. Expand a row in the evidence table for the matched locations. Partial
HTTP and task matches need verification. Select a relationship in the graph to expand its evidence.
Unmatched destinations appear in the table as unresolved. Shared access to a table does not establish
a direct service call.

In **Review changes** or **Repo map**, expand **Test coverage** and choose a coverage.py JSON report. Supply the exact revision
of the report if the file lacks `meta.revision`. Only use the displayed working-tree fingerprint when the
report was collected from that same tree. Lenscheck compares the supplied revision string with the map or the reviewed head revision.
It cannot independently verify the origin of an imported report. Paths must be repository-relative or
absolute under the checkout. Measurements describe the handler and graph evidence lines recorded in the
graph. A removed location has no current measurement. Execution alone cannot establish what a test
asserted. Unmeasured lines are unknown. The report stays in this view and clears on a new analysis.

### Optional AI Assistant

In **Preferences**, enable **AI Assistant**. Select a default agent and optionally a model.
Lenscheck remembers your choices for this browser profile and local server address. **Test connection**
checks the local CLI or lists models on the local Ollama server. It sends no prompt and does not verify
a provider login. Sign in through your CLI. Lenscheck has no separate AI subscription or API key form.
Your provider’s usage terms and charges apply.

When comparing two complete saved API versions with changes, choose **Ask about this change**.
The prompt includes labels from the saved comparison, which may contain project identifiers.
Use **Select evidence** to narrow a comparison or trace to specific evidence IDs. **Ask a follow-up**
can include your preceding question and answer. Each send requires a fresh preview and approval.
Personal notes are excluded.

Choose **Ask about this finding** on a current Critical or High finding or **Ask AI** on a single-repository trace. Choose an explanation,
verification steps or a test suggestion. Switch agents and models for this request without changing your
default. Check the exact Lenscheck prompt before you select **Send**. If an agent fails, you choose what
to try next. **Cancel** stops waiting and discards the answer. It cannot recall data already submitted.

By default, the prompt includes categories such as severity and effects or trace step IDs and event types.
**Include source snippets** adds up to three short lines per location, at most four locations per trace.
Check for secrets before sending. Each new request starts with snippets off. The agent can add its own instructions,
use its own credentials, and retain data under its own settings. Lenscheck keeps answers out of saved
reports. Evidence references must exist in the preview, but suggestions can still be wrong.
Only the static analysis determines the verdict.

#### Agent setup

The launcher checks PATH and common installation directories. To override an executable, put its
absolute path in `~/.config/lenscheck/app.env` and restart the app. This file is read by your shell.
For example, `LENSCHECK_CODEX="/home/me/.local/bin/codex"`. Keep it private and use trusted tools.
The dashboard cannot set commands or executable paths.

| Agent | Setup |
| --- | --- |
| Claude Code | `LENSCHECK_CLAUDE` · requires safe mode and restricted mode |
| [OpenAI Codex](https://developers.openai.com/codex/cli/reference/) | `LENSCHECK_CODEX` · uses an ephemeral, read-only run with user configuration disabled |
| [Gemini CLI](https://geminicli.com/docs/reference/policy-engine/) | `LENSCHECK_GEMINI` · requires policy support |
| [GitHub Copilot CLI](https://docs.github.com/en/copilot/reference/copilot-cli-reference/cli-programmatic-reference) | `LENSCHECK_COPILOT` · requires piped requests and tool restrictions |
| [Ollama](https://docs.ollama.com/api/generate) | Run the local server at `127.0.0.1:11434` and select a downloaded model. Lenscheck does not pull models. |
| Custom agent | `LENSCHECK_CUSTOM` · an absolute path to a trusted, read-only wrapper |

CLIs run in a temporary folder. Built-in adapters request restricted tool access. A custom wrapper runs
with your account permissions and must enforce its own read-only behavior. The wrapper should answer
`--version` locally, accept an optional `--model NAME`, read a UTF-8 prompt from standard input and
write one JSON object to standard output, such as
`{"notes":[{"text":"Check how the route enforces access.","refs":["F1"]}]}`. Return one to four notes,
each citing IDs in the prompt.

The separate `lenscheck flow --explain` CLI command retains its own Claude settings and may include source excerpts.

Press **?** outside a text field, or choose **Keyboard shortcuts** in the **Help** menu or the command palette.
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
review of any PR by number. Everything under Explore drills into the same repos as `owner/name`.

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
