# Changelog

## Unreleased

**One UI.** `lenscheck serve` now opens the same dashboard as the team server, on the repos of your own machine.

### Changed — please read before upgrading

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
- The demo reviews (`demo/*.json`) are re-baked with the current engine, so an example opens with the same verdict
  line as the PR comment.

### Added

- **Impact report:** every change opens into its flow graph (before → after), its lines in the diff and where to
  look; filters by severity, kind and text; `&f=<route>` links one change; a ranked blast-radius list; a
  **Files changed** card with a badge per finding; pre-baked examples (`#impact?demo=<id>`); glossary tooltips.
- **Your laptop or your team, a tutorial:** the two ways to run the dashboard, step by step with screenshots of
  both, in [LOCAL_VS_HOSTED.md](LOCAL_VS_HOSTED.md) and on the site ([tutorial.html](https://warriorwhocodes.com/lenscheck-semantic-reviewer/tutorial.html)).
- **Flow:** saved journeys from `.lenscheck/journeys` or `.flows`, other repos to follow its calls into
  (`&others=`), entrypoint suggestions, and on your own machine **Explain with Claude** (Refresh asks again).
- **Engine:** a model read or written through another manager (`Topic.active.filter()`, a
  `QuerySet.as_manager()`, a manager declared on an abstract base) counts for that model, also as a generic
  view's `queryset`. Celery signal handlers (`@app.on_after_finalize.connect`, `@beat_init.connect`,
  `@worker_ready.connect`, …) are entrypoints, with the tasks they enqueue. Django 5.1's
  `LoginRequiredMiddleware`: when settings always add it, a view with no auth marker reads as login and a
  `@login_not_required` one as public; added only under an `if` (`if REQUIRE_LOGIN:`), the view stays unknown and
  says why.
- [COVERAGE.md](COVERAGE.md#3-open-source-apps-it-is-measured-on) lists the 24 open-source apps Lenscheck's accuracy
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
- A view opened without a repo opens on the one picked in the top bar (or the only one), and the branch field
  names the default branch it reads when left empty.
- A view that loads late no longer pulls the dashboard back from the page you just opened.
- A public demo server refuses every write.
