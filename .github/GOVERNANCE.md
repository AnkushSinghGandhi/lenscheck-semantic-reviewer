# Governance

Lenscheck is maintained by one person, [Ankush Singh Gandhi](https://warriorwhocodes.com)
([@AnkushSinghGandhi](https://github.com/AnkushSinghGandhi)), who has final say on design direction, what gets
merged, and release timing. There is no separate steering committee or foundation.

## How decisions get made

- Day-to-day fixes and small features: reviewed and merged directly by the maintainer.
- Larger changes (a new framework, a change to the fact model, a breaking change to the CLI or the dashboard API):
  discussed in an issue before a PR is written, so direction is agreed before the work is done.
- Accuracy-affecting changes to the engine go through the no-harm process described in
  [CONTRIBUTING.md](../CONTRIBUTING.md#making-a-change): every change needs a test that fails without it.

## Becoming a maintainer

There's no formal process yet — the project is young enough that it hasn't needed one. Someone who sends several
non-trivial, well-scoped PRs and engages with review feedback is exactly the kind of person this section will
eventually be written for. If you're in that position, open an issue and ask.

## If the maintainer goes away

Lenscheck is Apache License 2.0 (see [LICENSE](../LICENSE)): anyone can fork it, and a fork that picks up maintenance
needs no permission to do so.
