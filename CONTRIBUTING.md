# Contributing

Thanks for looking at Lenscheck. It's a small, solo-maintained project — keep that in mind for scope and response
time.

Questions and ideas go to [GitHub Discussions](https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/discussions).

**Swag:** get a pull request merged for an issue labelled [`swag`](https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/issues?q=is%3Aissue+is%3Aopen+label%3Aswag) and we send you Lenscheck swag. Other
merged PRs and contributions that move the project forward (a bug report with a small repro, docs, a tutorial,
helping other users) may get swag too. Swag goes out while we
have it; we reach out on GitHub to ask where to send it.

## Before you write code

For anything bigger than a one-line fix, open an issue first describing the problem and your proposed approach.
That avoids a large PR landing on a direction the project won't take. Small fixes (typos, an obvious bug, a test
that was missing) can go straight to a PR.

## Dev setup

No install step: the package imports straight from a checkout.

```bash
git clone https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer
cd lenscheck-semantic-reviewer
pip install pytest
pytest
```

## See a finding in two minutes

From the repository root, run the map on the small Django fixture:

```bash
python -m lenscheck map tests/fixtures/blog
```

The map should show these findings:

```text
🔴 api/open-write   open (AllowAny)   unauthenticated — performs DB writes
🟠 api/orders       ...               on a money/payment path
🟠 api/stats        open (AllowAny)   is open to the public: no login needed
```

Red marks the highest-risk path; orange marks something worth reviewing. The red result comes from `OpenWrite` in [`tests/fixtures/blog/views.py`](tests/fixtures/blog/views.py#L33): `permission_classes = [AllowAny]` on line 34 leaves `Order.objects.create(total=0)` on line 37 open to unauthenticated requests. To watch the finding change, make the permission require `IsAuthenticated` in a disposable copy of the fixture and rerun the command. The tracked fixture is shared by tests, so do not commit that experiment.

## Making a change

- **Match the surrounding code**: comment density, naming, and the idiom already in the file you're touching.
- **Reuse what's already there** — a helper, a pattern, a constant — rather than adding a parallel one.
- **Engine changes** (`lenscheck/engine/analyzer.py` and friends) are the highest-risk part of this project: a rule
  that's too broad silently drops real facts from a PR review, and one that's too narrow misses real ones. For any
  change to what the engine detects:
  - add a test that **fails with the change reverted** (the test is the proof the rule does something, not just
    that it doesn't crash);
  - if the rule adds a shortcut or a known limitation, say so in a one-line `shortcut:` comment at the site;
  - run the full suite (`pytest`) before opening the PR.
- Keep the diff to what the issue needs. Lenscheck favors the smallest change that fully solves the problem over a
  bigger, more "complete" one.

## Pull requests

- Describe what changed and why, not just what the diff does.
- One logical change per PR where reasonable; unrelated cleanups make a change harder to review and to revert.
- CI runs the test suite across Python 3.9–3.12 ([.github/workflows/tests.yml](.github/workflows/tests.yml)); it
  must pass.

## Reporting bugs / requesting features

Open a [GitHub issue](https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/issues). For a false
positive or a missed finding in the engine, include the smallest repro you can (a few lines of code is more useful
than a link to a large repo) and what you expected instead.

Security issues go through [SECURITY.md](SECURITY.md), not a public issue.

## License

By contributing, you agree your contribution is licensed under the project's [Apache License 2.0](LICENSE).
