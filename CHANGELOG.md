# Changelog

## 5.10.1 — 2027-01-02

Measured on the 28 public evaluation repos: no endpoint, login check or severity changes.
- In the four repos with a `src/` layout (dispatch, pretix, addons-server, sentry), facts now point at the right module
  file.
- Two sentry endpoints already stop at the walk budget. They now reach a slightly different set of deep facts.

### Added

- **`lenscheck mcp`, a read-only MCP server for coding agents.** It runs over stdio and offers three tools: the map,
  provenance and flow.
  - It does not run git status or build worktrees. That way an agent cannot make Lenscheck run a repo's own git helpers.
  - `lenscheck init --agent` also writes `.mcp.json` for Claude Code ([#157], @shyamsundar-v3).

### Changed

- The engine now reads four more patterns:
  - a project decorator that hands the view to another project decorator, followed to the real login check (up to three
    levels) ([#152], @Shiva-Chunbuk);
  - a `check_permissions()` override inherited from a base view ([#151], @Shiva-Chunbuk);
  - a URL helper that returns several `path()` patterns, expanded where it is called ([#150], @Shiva-Chunbuk);
  - absolute imports in `src/` and setuptools layouts ([#85], @namanraii).
- Outside-call labels name the Twilio resource and method, for example `twilio.messages.create` ([#142], @guirbmuller).
- Money paths: route and job names are split into words, CamelCase included. Only explicit non-money words such as
  `border` are skipped, so `prepayment` and `reorder` still count ([#128], @namanraii).
- Dashboard pages now ask only about the jobs still running, waiting up to 10 seconds between checks. Before, they
  reloaded the whole saved report every 2.5 seconds ([#155], @wenayy).

### Fixed

- **PR reviews now start at the merge-base.** This covers `review --pr`, the GitHub Action and the PR bot. A branch that
  is behind its base no longer shows the base's newer commits as removed or added endpoints ([#176]).
- `lenscheck dashboard worker --once` exits 1 when the sync, poll or refresh step fails ([#167], @jay23606).

[#85]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/85
[#128]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/128
[#142]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/142
[#150]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/150
[#151]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/151
[#152]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/152
[#155]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/155
[#157]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/157
[#167]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/167
[#176]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/176

## 5.10.0 — 2027-01-02

The analysis is unchanged: no engine code changed since 5.9.0.

### Changed

- **The macOS and Windows apps open in their own window.** They no longer open in a Chrome window.
  - The window uses the system web engine: WKWebView on macOS and WebView2 on Windows. It comes from
    [pywebview](https://pywebview.flowrl.com/) 6.2.1.
  - The Dock, Cmd-Tab and the taskbar now show Lenscheck, and the apps no longer need Chrome, Edge or Brave.
  - If the window cannot start, the app opens a browser window as before. On Windows the app checks for the WebView2
    runtime first, because without it pywebview would quietly use Internet Explorer, which cannot run the dashboard.
    Linux keeps the browser window.
  - With pip: `pipx install 'lenscheck-semantic-reviewer[app]'` adds the window to `lenscheck serve --desktop`. The
    plain install is unchanged and has no dependencies ([#173]).
  - The `.dmg` and the Windows installer are about 13 MB each, up from 10–11 MB, because they carry the libraries
    the window needs.
  - The Windows window was tested in CI only: the app builds, installs and loads its window backend and the WebView2
    libraries.
- **The apps carry the Lenscheck icon.** Before, they showed PyInstaller's default icon ([#172]).
  - On macOS it is drawn on Apple's rounded-square grid.
  - On Windows it is used for the app, the Start menu entry, the installer and the uninstaller.

[#172]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/172
[#173]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/173

## 5.9.0 — 2027-01-02

The analysis is unchanged: on the public evaluation repos, 5.9.0 gives byte-identical output to 5.8.0.

### Added

- **The desktop app on macOS and Windows.** Git must be installed. Neither app is code-signed yet, so the first
  launch needs one extra click.
  - macOS (Apple silicon): `Lenscheck-latest-macos-arm64.dmg`. Choose **Open Anyway** in System Settings → Privacy &
    Security. On an Intel Mac, run `pipx install lenscheck-semantic-reviewer` and `lenscheck serve --desktop`
    ([#159], [#162]).
  - Windows (64-bit): `Lenscheck-latest-windows-x64-setup.exe` installs for your user only, with no admin prompt,
    and adds Lenscheck to the Start menu. SmartScreen asks once: choose **More info** and then **Run anyway**
    ([#170]).
  - The folder picker uses each system's own dialog. The app window opens in Chrome, Edge, Brave or Chromium from
    the standard install folders.
  - `serve --desktop` reads `~/.config/lenscheck/app.env` on every OS, as plain `KEY=VALUE` lines.
- **GitHub App login for the team dashboard.** Set `LENSCHECK_GITHUB_APP_ID`, `LENSCHECK_GITHUB_APP_KEY_FILE` and
  `LENSCHECK_GITHUB_APP_INSTALLATION_ID`, and the dashboard reads GitHub with an installation token instead of a
  personal `GITHUB_TOKEN`. GitHub expires each token after an hour; Lenscheck gets a new one before that. Settings
  shows which login is in use and the last login error. `openssl` is needed; the Docker image has it ([#168]).

### Changed

- **The team dashboard gives each job one home**, like the desktop app ([#163]):
  - Search (Ctrl K), Alerts, Settings and Help are in the top bar.
  - The sidebar has three groups: Team, Code and Across repos.
  - Findings opens with the monitored repos (up to 20) and has a Tracked by me tab.
  - Architecture holds Shared tables and Service calls.
  - The Repositories page is folded into the Overview table, whose ⋯ menu opens a repo's map, findings and rules.
  - The Overview has one summary strip and one trend chart.

  Role trimming, counts and severities are unchanged.
- The team dashboard and the desktop app use the same page names: Review changes, Findings, Repository rules, Trace
  flow, Architecture and Personal data. Old links keep working ([#160], [#163]).
- The website shows the dark app screenshots in both site themes ([#164]), and the roadmap says what signing the
  macOS and Windows apps costs ([#161]).

### Fixed

- Lenscheck works on Windows ([#165]):
  - Reports use `/` paths.
  - Text is read and written as UTF-8.
  - Saved settings keep their exact bytes.
  - Result files are locked.
  - A folder whose name contains `@` stays one folder.
  - The app never shares a port with another server.
  - A late run cannot replace a newer result when two runs start in the same clock tick.
  - A file rewritten with the same size and time is read again.

### Maintenance

- Tests run on macOS and Windows in CI, and the Windows job must pass ([#159], [#170]).
- The desktop builds install Lenscheck from a local wheel, with hash-pinned build tools ([#166]).

[#159]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/159
[#160]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/160
[#161]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/161
[#162]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/162
[#163]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/163
[#164]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/164
[#165]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/165
[#166]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/166
[#168]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/168
[#170]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/170

## 5.8.0 — 2027-01-01

Measured against 5.7.0 on the 28 public evaluation repos (8,131 endpoints): no endpoint, login result or Critical
or High finding changed. 78 facts were added (outside calls and tables, listed below), and 9 `<instance>` reads on
taiga-back now name their table.

### Added

- **A desktop workspace for your own repos.** Open **Lenscheck** from the applications menu or run
  `lenscheck serve --desktop`:
  - An Overview of several local repos.
  - Review changes, Findings, Repo map, Trace flow, Architecture and Repository rules.
  - Saved APIs, with their history, watched changes and a side-by-side compare.
  - Saved traces, notes, scan activity, search across evidence, and repository collections.
  - An optional AI assistant, off by default.

  Everything stays on your computer ([#136], [#137], [#140], [#141], [#143], [#147]).
- **Review your uncommitted work**: Review changes compares a base with the files on disk, before you commit ([#144]).
- **`ignore_paths` in `.lenscheck/config.json`** skips files Python cannot parse, such as old copies or Python 2 files,
  which otherwise mark every scan incomplete. It is never silent:
  - A scan lists the skipped files.
  - An endpoint whose code is in a skipped file says so, and its login stays unknown.
  - A PR that changes a skipped file gets a "Partial review" verdict.

  A PR is checked with its base branch's config, so it cannot skip its own files. In the desktop app, an incomplete
  scan offers "Skip these files" ([#147]).
- **Mode in the desktop Preferences**: strict, balanced or quiet for every local scan and review. A connected team
  policy still decides for the repos it names ([#147]).
- **Incremental analysis (Beta, off by default)**: a repeat local map can reuse endpoints whose files did not change.
  Turn it on in Preferences. Findings, reviews and branch scans still run in full ([#147]).
- **`lenscheck review --evidence FILE`** writes a small, versioned record of what a review analyzed:
  - the revisions and engine
  - the mode and config digests
  - the unread and skipped files
  - the verdict counts

  The Action uploads it with the other review files. The schema and examples ship in `lenscheck/contracts/` ([#153]).
- **More outside calls are found**:
  - Kafka producers, with the topic as the destination ([#86], thanks @Square-4).
  - Slack SDK clients, and a call on a client built in the same expression, such as
    `boto3.client("s3").get_object()` ([#90], thanks @guirbmuller).
  - Twilio REST resources ([#91], thanks @guirbmuller).
  - HTTP clients typed as `Optional[...]`, `Union[...]` or `X | None` ([#89], thanks @guirbmuller).

  On the public evaluation repos this adds outside calls to 9 endpoints (sentry 1, zulip 8). The other libraries are
  not used that way there.
- **Tables loaded with `apps.get_model("app", "Model")`** are read like a direct import ([#92], thanks @yogesh2902).
  On taiga-back, 52 endpoints gain 69 table facts, with no severity change.
- **`lenscheck flow --max-readers N`**: a flow skips a table read by more than N endpoints, unless `--follow` names
  it ([#88], thanks @adarshdesigner-in).
- Security rules are tagged with their OWASP Top 10:2025 category ([#98]).
- A GitLab CI recipe in SETUP.md ([#106], thanks @himanshu748).
- The dashboard pages through rule findings with more than 200 routes ([#115], thanks @wenayy).
- The PR feed can filter checks that did not run ([#149]).

### Changed

- **Faster scans**: each file is read and parsed once per run. A full map takes 12.6 → 9.6 s on netbox, 5.7 → 3.9 s
  on saleor and 22.5 → 20.3 s on zulip. Results are identical ([#146]).
- A new outside call on a changed endpoint whose route mentions `invoice` or `coupon` ranks 🟠, like payment and
  order ([#84], thanks @namanraii).
- The landing page and dashboard have a new look ([#125]), and the README demo has a dark version ([#129]). The
  dashboard respects `prefers-reduced-motion` ([#87], thanks @adarshdesigner-in).
- The digest counts a repo as live when any workflow uses the Action ([#135], thanks @A2-37).
- The Action docs say `inline` is off by default and list `upload_sarif` ([#154]).
- The website leads with the desktop app and says plainly what is free (the engine, desktop app, Action and team
  dashboard) and what Lenscheck Org, a paid service for organisations in early pilot, adds.

### Fixed

- `lenscheck review --out` crashed on Windows, where files defaulted to cp1252; `lenscheck invariants` could fail the
  same way. Both now read and write UTF-8 ([#139], thanks @Loki-27).
- The digest counted a repo it could not read as "not adopted". It now says how many it could not read ([#135]).
- The PR feed showed a skipped or neutral Lenscheck check as passed ([#134], thanks @adarshdesigner-in).
- A dashboard job that finished late could replace a newer result ([#127], thanks @Primaverah).
- A multi-table endpoint's tables came out in a different order in each process ([#145]).

### Maintenance

- User docs moved to `guides/`, `demo/` was removed, and packaging files moved ([#108]).
- New PRs get a welcome comment ([#107]).
- A flaky cache test is isolated ([#109]).
- Images are smaller ([#94]).
- Two code scanning alerts are closed ([#148]).

[#84]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/84
[#86]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/86
[#87]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/87
[#88]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/88
[#89]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/89
[#90]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/90
[#91]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/91
[#92]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/92
[#94]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/94
[#98]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/98
[#106]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/106
[#107]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/107
[#108]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/108
[#109]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/109
[#115]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/115
[#125]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/125
[#127]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/127
[#129]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/129
[#134]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/134
[#135]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/135
[#136]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/136
[#137]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/137
[#139]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/139
[#140]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/140
[#141]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/141
[#143]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/143
[#144]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/144
[#145]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/145
[#146]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/146
[#147]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/147
[#148]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/148
[#149]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/149
[#153]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/153
[#154]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/154

## 5.7.0 — 2026-12-28

### Added

- **Lenscheck in your app menu.** The .deb and .rpm add a menu entry that opens the dashboard in its own window, using
  the app mode of Chrome, Chromium, Edge or Brave (otherwise a browser tab). The window has its own icon in the dock
  (checked on GNOME on Wayland). Closing it stops the server that click started; a second click while it runs opens
  another window on it ([#93]).
- **App controls in that window only**: About in place of the website footer, Ctrl+K to jump to a view, a repo or a
  command, Ctrl+1…9 for the views, Ctrl+R to reload the data, and a "Lenscheck stopped" message when the server goes
  away. A browser tab never gets them ([#93]).
- **Your org's branch rules in the app**: put `LENSCHECK_POLICY=github:OWNER/REPO/PATH@REF` in
  `~/.config/lenscheck/app.env` and a local review ranks and accepts findings the way the org's CI does. A private
  rules repo uses your `gh` login. Your code stays on your machine; only the rules file is read ([#93]).
- **The dashboard says what is missing or still building** instead of showing empty views: no data yet, a refresh
  running or failed, a repo it couldn't read (its findings are unknown, not zero), PRs it couldn't read, and a
  `GITHUB_TOKEN` that wasn't set. Where the server can rebuild the data, the message has a Refresh button ([#93]).

### Changed

- **Dashboard contrast**: cards stand off the page and the small grey labels are readable. The faintest text goes
  from 3.8:1 to 5.4:1 in the dark theme and from 2.6:1 to 4.5:1 in the light one, both now WCAG AA; a card against
  the page goes from 1.06:1 to 1.16:1 (dark) and from 1.07:1 to 1.19:1 (light) ([#95]).
- The PR feed no longer says "No recent PRs found" when it couldn't read them; it says which repos it couldn't read.

### Maintenance

- The release's .deb and .rpm are checked for the menu entry when they are installed in CI. Their dependencies are
  unchanged.
- The README links the comparison blog post ([#83]).

[#83]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/83
[#93]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/93
[#95]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/95

## 5.6.0 — 2026-12-27

### Added

- **`lenscheck --version` and `-V`** print the installed version ([#40], thanks @adarshdesigner-in).
- **A two-minute walkthrough in CONTRIBUTING.md**: run one command on the test fixture and see a real 🔴 before
  reading any engine code ([#57], thanks @Lazorisnotgood).

### Changed

- **A positional argument now carries its class into the function it calls**, like a keyword argument already did:
  `run_delivery(lead, NonUserSink())` and `run_delivery(lead, sink=NonUserSink())` give the same facts ([#41], thanks
  @ReeceHarding).
- **Positional arguments to a plain dataclass bind to its fields in order**: `QueueSpec("fresh", FreshQueue)` keeps
  its model like `QueueSpec(label="fresh", model=FreshQueue)`. Anything unclear (inheritance, `field(...)`,
  `ClassVar`, `kw_only`) is left unresolved, never guessed ([#58], thanks @AyushPaul26).
- Measured on the evaluation corpus: no 🔴/🟠 and no auth result changed; write recall on one blind-labelled round
  went from 56% to 62%, and one wrong read finding went away on another. Analysis is about 12% slower on the corpus,
  as more calls are followed.
- **Branding**: Lenscheck is a PR reviewer for web backends, with Python (Django, Flask, FastAPI) supported today
  and Java, TypeScript and Go on the roadmap. The README, PyPI, Docker Hub, Marketplace and site say so.

### Maintenance

- The hash-pinned CI tools are refreshed by a monthly job instead of Dependabot, which dropped the Python 3.9 pins.
- `Dockerfile.source` stages the package on `python:3.15-slim`.

[#40]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/40
[#41]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/41
[#57]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/57
[#58]: https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/pull/58

## 5.5.0 — 2026-12-27

### Added

- **Signed releases.** The .deb, .rpm and `SHA256SUMS` on each GitHub release come with a Sigstore bundle
  (`<file>.sigstore.json`), signed keyless by the release workflow. The image on ghcr.io and Docker Hub is signed
  with cosign and carries an SBOM and build provenance. How to check them: [SECURITY.md](SECURITY.md).
- **A pinned supply chain.** The GitHub Action and every workflow pin their actions by commit SHA, the CI tools
  install from a hash-pinned `.github/requirements.txt`, and both Dockerfiles pin their base image by digest.
  Dependabot keeps all of them current.
- **OpenSSF badges**: Best Practices (passing), Baseline level 1 and Scorecard, in the README.
- **`SETUP.md`**: the full setup guide (Action, rules, dashboard, branch rules) moved out of a shorter README.

### Changed

- No engine change: every finding stays the same. The Action installs the package with `--no-deps` (it has no
  runtime dependencies).

## 5.4.1 — 2026-12-24

### Added

- **`Dockerfile.source`: build the dashboard image straight from the repo**, without the release .deb, for
  platforms that build from git (Devtron and the like) or a fork: `docker build -f Dockerfile.source -t lenscheck .`
  at a release tag. It makes the same image as the release one.

## 5.4.0 — 2026-12-22

### Added

- **Dashboard: track findings until they are really fixed.** **Track** on an Audit row adds it to a new
  **Tracked** page: mark it resolved (with a note) or reopen it, and **Recheck** runs the audit on the newest code
  (locally: the working tree). Only a recheck verifies a finding, and only when it is gone or below 🟠; a fix that
  leaves it at 🟠 or worse reopens it. The list is shared on a team server (`<out>/tracked.json`) and yours locally
  (`~/.cache/lenscheck/tracked.json`).

## 5.3.0 — 2026-12-22

### Added

- **`.lenscheck/config.json`: tell Lenscheck what your own auth classes and decorators are.**
  `{"auth": {"ApiKeyPermission": "app-key", "staff_only": "login"}}`. `app-key` means the class only checks a key
  the client carries (the endpoint becomes "verify"); `login` means it checks the user. A finding that is lower only
  because of a `login` entry says so in the PR comment, in every mode (quiet keeps it listed). A PR is reviewed with
  its base branch's config, and a PR that changes the file is called out. An invalid file is ignored with a warning.
- **`pii_fields` and `money_words` in the same file**: your own personal-data fields (counted like `email`, in code,
  raw SQL and `values_list`) and the route words of your money paths (🟠 like `payment`, the finding names the word).
  Both only add findings.
- **`auth` in the config also reads Flask and FastAPI**: decorators, Flask-RESTful `decorators = [...]` and FastAPI
  dependencies (on the route, a parameter, a dependency's own parameter, or a router). An `app-key` entry makes a
  dependency named like auth (`verify_api_key`) "verify" too.
- **The dashboard shows each repo's config** (Settings → Repositories and a Repo config card), or why Lenscheck
  ignores it. On the team server a lead or admin proposes a change as a pull request (`POST /api/repo-config`,
  `LENSCHECK_REPO_WRITE_TOKEN`); a config the engine would ignore is never proposed.

## 5.2.0 — 2026-12-21

### Added

- **Review modes: `strict`, `balanced` (default), `quiet`.** A mode changes how a finding is ranked when Lenscheck
  could not see a login check (strict: 🔴, balanced and quiet: 🟠 "verify") and how much the PR comment shows
  (strict: every item; quiet: only 🔴/🟠, with the "verify" ones folded and 🟡/🟢 left in the full report). A
  confirmed 🔴 is 🔴 in every mode. Set it with `lenscheck review --mode`, `lenscheck map --mode`, the Action's
  `mode` input, `LENSCHECK_MODE`, or per repo in the settings file and the dashboard's Settings page. The
  dashboard's Audit, repo map and trend follow the repo's mode; switching to or from strict restarts the trend.

### Changed

- **A permission class that only checks an app key is not a login.** When `has_permission()` compares a header,
  query or cookie with a key and never looks at the user (a shared `X-API-KEY`), an endpoint guarded only by it is
  shown as "verify": 🟠 when it writes or reads personal data (🔴 in strict mode). A key ships with a web or mobile
  client, so anyone who has the client can call it. Together with a login class (`IsAuthenticated`) it stays a login.
- **Personal-data columns read with `.values()`, `.values_list()` or `.only()` count as personal data**
  (`values_list('user_email')`).
- **An endpoint that returns a one-time code (`otp`) in its response is 🔴**, whatever its login: whoever asks for
  the code can pass the check. Sending the code by SMS or mail is not flagged.
- **An open endpoint that starts a background task which writes the database is 🔴**, like one that writes
  itself. The task's writes are not added to the endpoint's own facts.
- **A URL's view is found where the urls file imports it from.** `views.translate` is that module's `translate`,
  not a Celery task with the same name; a view imported from a library (`admin.site.urls`, allauth's views) is shown
  as a library's view instead of a same-named function of your repo. Class views pick the class nearest the urls
  file when two share a name.
- **A login decorator applied to a whole URLconf is read.** `urlpatterns = decorate_urlpatterns(urlpatterns,
  require_admin_access)` (Wagtail's admin) now guards every pattern above it and the modules they include; patterns
  added after it stay as they were.
- **`permission_classes = api_settings.DEFAULT_PERMISSION_CLASSES + [X]` is read** as your settings' default plus
  `X`; it was shown as an unknown constant.
- **An overridden `check_permissions()` that rejects anonymous callers is a login**, even with
  `permission_classes = []`; one that denies only for some HTTP methods is not.
- **A DRF permission list is open only when every class in it allows anyone.** DRF requires all of them, so
  `[IsAuthenticated, AllowAnyOrReadScope]` needs a login; it was shown as open (and its new writes as 🔴).
- **The image and the GitHub Action install the release .deb** instead of building from source or PyPI. The image is
  `debian:stable-slim` plus the `.deb` the same workflow built; the Action downloads the `.deb` of the release you
  pinned (`@v5`, `@v5.1.1`) and falls back to installing its own checkout for a branch or SHA, a runner without apt, or
  a release with no `.deb` yet.

### Added

- **Docker Hub overview:** `DOCKERHUB_README.md` is the page on hub.docker.com; each release updates it.

## 5.1.1 — 2026-12-21

### Added

- **Download links that never change:** every release also carries `lenscheck_latest_all.deb` and
  `lenscheck-latest.noarch.rpm`, so `releases/latest/download/<name>` always gets the newest package. The landing page
  has buttons for both.
- **Docker Hub:** the image is also `ankushsinghgandhi/lenscheck` (same tags as on ghcr.io).

### Changed

- **🔴 means confirmed open.** A new write or personal data on an endpoint whose login Lenscheck could not find is now
  🟠 "verify it needs a login" instead of 🔴: the login may sit in a URL wrapper, middleware or a custom decorator it
  doesn't read. It is still never shown as safe. Measured on 60 🔴/🟠 findings in 28 open-source apps, half of the
  🔴 that rested on an unknown login were wrong.
- The Action and the workflows run on the current majors of `actions/*` and `docker/*` (Node 24): no more Node 20
  deprecation warnings in your runs.

### Fixed

- Annotated permission classes are read: `permission_classes: ClassVar[list] = [IsAdminUser]` (and `authentication_classes: tuple[...] = (...)`) guard the view like a plain assignment; such views showed their login as unknown before.

## 5.1.0 (2026-12-20)

### Changed

- **The Action no longer uploads SARIF by default** (`upload_sarif` now defaults to `'false'`), so a repo without
  GitHub Advanced Security, or without `security-events: write`, stays green with no extra setting. Set
  `upload_sarif: 'true'` (and grant `security-events: write`) to keep sending findings to the Security tab.
  `lenscheck init` no longer asks for `security-events: write`.

### Added

- **Linux packages and a container image**, built and tested for every release:
  - `.deb` (Debian, Ubuntu) and `.rpm` (Fedora, RHEL), attached to the GitHub release. They run on the system
    `python3` (3.9+) and depend on `git` and `tar`; `gh` is recommended (for `lenscheck post` and the PR bot).
  - `ghcr.io/ankushsinghgandhi/lenscheck` (amd64, arm64): the team dashboard by default, with `git` and `gh`
    inside and the data in `/data`. Like everywhere else, it refuses to serve on 0.0.0.0 with no
    `LENSCHECK_TOKEN` and no SSO proxy. See [DASHBOARD.md](guides/DASHBOARD.md#running-it-in-docker).

## 5.0.0 (2026-12-18)

**One UI.** `lenscheck serve` now opens the same dashboard as the team server, on the repos of your own machine.

### Changed — please read before upgrading

- **Lenscheck is open source under the Apache License 2.0** (was the Elastic License 2.0). You may now also offer
  it as a hosted service or ship it inside your own product; keep the [LICENSE](LICENSE) and [NOTICE](NOTICE).
- **`lenscheck serve` opens the dashboard** at `http://127.0.0.1:8765/dashboard`: the Impact report, Repo map,
  Flow, Cross-repo, Audit and rule discovery. A repo is a path (or a git URL, cloned once into a cache), an empty
  branch means your working tree with uncommitted changes, and a working copy is never fetched, reset or checked
  out. Once `lenscheck dashboard refresh` has written data, the Overview and the other data pages show too.
- **It listens on `127.0.0.1` by default.** Binding another host needs `LENSCHECK_TOKEN` or an SSO proxy
  (`LENSCHECK_TRUST_PROXY=1`), or it refuses to start (`--insecure` overrides). A `--demo-dir` server on the
  network with neither shows only its examples.
- **The old pages are gone.** `/`, `/app`, `/map`, `/crossrepo` and `/flow` redirect to the matching dashboard
  view, with their parameters, so old links and PR comments still land. `--pr`, `--base/--head`, `--merge` and
  `--commit` open that change's Impact report. Static exports are unchanged (`review --html`, `map --html`,
  `flow --html`, the flow catalog); an exported map has no live mode any more.
- **The analysis endpoints answer with the saved result and its job**, on both servers: `/api/review`,
  `/api/map`, `/api/crossrepo`, `/api/invariants`, `/api/blame` and `/api/flow` return
  `{state, data, sha, job, …}` instead of the bare result, and `POST /api/jobs` recomputes one. A script that
  read the old JSON directly needs the `data` field (and to wait while `state` is `running`).
- `/api/config` returns `repo`, `hosted`, `mode` and `demo_only` (plus `dashboard_job` on the team server).
- **Confirm →** on `lenscheck serve` adds the rule from the saved discovery to the `--invariants` file, written
  in one go; a file that is not valid JSON is left alone.
- **A PR's verdict tells adding from removing.** What lenscheck no longer sees an endpoint do (a write, an outside
  call, a PII flow, a task) is listed as a 🟢 low-risk change, not a thing to check, and the summary says "No longer
  seen: …" (removed, or moved where it can't follow); before, such a PR read as "no changes". A new write on an endpoint whose login default could not be read (login middleware under an `if`,
  DRF settings built at runtime, an unresolved permission constant) is 🟠 "verify" instead of 🔴; a view with no
  login check at all stays 🔴.
- The demo reviews (`demo/*.json`) are re-baked with the current engine, so an example opens with the same verdict
  line as the PR comment.

### Added

- The dashboard's sidebar says who makes it: lenscheck.dev by Ankush Singh Gandhi, with links to warriorwhocodes.com,
  the GitHub repo and GitHub Sponsors.
- **Impact report:** every change opens into its flow graph (before → after), its lines in the diff and where to
  look; filters by severity, kind and text; `&f=<route>` links one change; a ranked blast-radius list; a
  **Files changed** card with a badge per finding; pre-baked examples (`#impact?demo=<id>`); glossary tooltips.
- **Your laptop or your team, a tutorial:** the two ways to run the dashboard, step by step with screenshots of
  both, in [LOCAL_VS_HOSTED.md](guides/LOCAL_VS_HOSTED.md) and on the site ([tutorial.html](https://warriorwhocodes.com/lenscheck-semantic-reviewer/tutorial.html)).
- **Flow:** saved journeys from `.lenscheck/journeys` or `.flows`, other repos to follow its calls into
  (`&others=`), entrypoint suggestions, and on your own machine **Explain with Claude** (Refresh asks again).
- **Engine:** a model read or written through another manager (`Topic.active.filter()`, a
  `QuerySet.as_manager()`, a manager declared on an abstract base) counts for that model, also as a generic
  view's `queryset`. Celery signal handlers (`@app.on_after_finalize.connect`, `@beat_init.connect`,
  `@worker_ready.connect`, …) are entrypoints, with the tasks they enqueue. Django 5.1's
  `LoginRequiredMiddleware`: when settings always add it, a view with no auth marker reads as login and a
  `@login_not_required` one as public; added only under an `if` (`if REQUIRE_LOGIN:`), the view stays unknown and
  says why. A view wrapped in the URLconf (`path("x/", login_required(view))`) is an endpoint now, and the wrapper
  counts like a decorator on it (its auth, or `login_not_required`). `sender.add_periodic_task(…, task.s())`
  enqueues its task. A built Django form runs its `__init__`, so the field querysets and choices it sets are read.
  SQLAlchemy 2 statements (`sa.select(User).where(…)`, `sa.update(Post)`, inline or in a variable) count once
  `execute`, `scalars`, `scalar`, `paginate` or `first_or_404` runs them, as do `session.get(Model, pk)` and
  `session.add(Post())`. A generic view whose `create()`, `update()` or `form_valid()` is your own runs that
  body: one that neither calls `super()` nor saves (`form.save()`, `serializer.save()`, `perform_create`) no
  longer reads as writing the view's model (a "validate only" endpoint); a `post()` that only adds to
  `super().post()` still runs it (when every repo `post()` up the chain calls `super()`; awx's attach/detach
  `post()` hands it to another repo `post()` that never creates). A bare call goes to the function that runs: `list()`, `set()` or `Exception()`
  is Python's builtin unless the module defines or imports that name, and a name imported from a library
  (`from django.shortcuts import redirect`) is the library's: neither follows a same-named function elsewhere in the
  repo any more. A `typing.overload` stub gives way to the real definition. A module imported by its dotted name
  from below a source folder (`from shop.helpers import cache`, code under `backend/apps/`) is
  followed when exactly one repo file ends with that name.
  A service object a class keeps on `self` (`self.dao = OrderDao()` in `__init__`, a module-level instance, or
  a class-level one) is followed, so `self.dao.question_list()` counts what the DAO reads and writes. A repo class
  that subclasses an HTTP client (`SafeSession(requests.Session)`, a urllib3 pool) is an outside client: building
  one, a function annotated to return one (read where that function is defined), or a parameter annotated with
  one; only HTTP verbs count on it (`merge_environment_settings` is local work).
  A Django queryset builder inside a longer chain (`using`, `select_related`, `select_for_update`, …) adds no read:
  `Log.objects.using("logs").bulk_create(...)` writes Log and reads nothing. `get_object_or_404(File.objects, …)`
  (a bare manager) reads the model, like `get_object_or_404(File, …)`.
  A library import stays the library's when the repo has a same-named package (a `requests/` or `django/` folder
  somewhere inside it): `from django.shortcuts import redirect` is Django's, so no repo `redirect` is followed.
  `get_or_create` and `update_or_create` count as a read and a write (they select the row first).
  Work handed to an in-process thread (`threading.Thread(target=send)`) or a `transaction.on_commit(fn)` hook
  counts for the endpoint, since it runs in the same process; a Celery task still does not. Elasticsearch and
  OpenSearch calls are outside calls (`.search(index=…)`, `.count(index=…)`, `.indices.create(index=…)`, the
  `helpers.bulk` / `scan` helpers), found by their shape since the client usually comes from a cached factory.
- **Open source under the Apache License 2.0** and **Action tag `@v5`**: workflows on `@v4` keep working on 4.x;
  move to `@v5` for this release.
- **Files a Python can't parse are no longer dropped silently:** `type X = …` aliases (Python 3.12) are blanked so
  the rest of the file still reads on an older Python, and anything else is listed: a review says which changed files
  it could not read (and no longer claims "nothing new" for them), and the Repo map names them.
- [COVERAGE.md](guides/COVERAGE.md#3-open-source-apps-it-is-measured-on) lists the 24 open-source apps Lenscheck's accuracy
  is measured on, with the commit measured.

### Removed

- The old cross-repo page's schema and change-impact inputs: use `lenscheck crossrepo --schema` / `--changed`;
  in the dashboard, a change's reach into other repos is part of its Impact report.
- The old flow page's free journeys folder: journeys come from `.lenscheck/journeys` or `.flows`.

### Fixed

- `lenscheck init --help` explains the command instead of writing the workflow file.
- A review's one-line summary counts new reads, background tasks, cache use and auth changes too, so it no
  longer says "no changes to routing, auth, data" next to the changes it lists; the example reviews carry the
  corrected line.
- **A credential in a URL the code calls is redacted for every query key that ends in a secret word**
  (`accessKey`, `secretKey`, `refresh_token`, `client_secret`, …): before, only exact names like `key` or `token`
  were, so such a value could reach a PR comment, a report or the dashboard.
- The PR comment keeps one finding shared by many endpoints as one item (grouped by its main line and where it
  happens), even when the endpoints differ in their other facts; a richer analysis no longer inflates "N things to
  check".
- A view opened without a repo opens on the one picked in the top bar (or the only one), and the branch field
  names the default branch it reads when left empty.
- A view that loads late no longer pulls the dashboard back from the page you just opened.
- A public demo server refuses every write.
