# Demo — pre-baked reviews

Example reviews the dashboard shows without cloning or analyzing anything: instant, free and safe to put on
the internet. `manifest.json` lists them:

- `shop-scary-128` — a Django shop PR with three red flags (auth weakened, a public endpoint exposing PII,
  PII sent to an analytics vendor). Its source is `src/shop-demo.bundle`.
- `insta-growth-212` — an Instagram-style API PR with 10 changes across every lens. Source: `src/insta-demo.bundle`.

## Serve them

```bash
lenscheck serve --demo-dir demo          # the Impact report's picker gets an "Example" choice
```

An example opens at `#impact?demo=<id>`, in the same report as a real change: the verdict, each change's flow
graph, its lines in the diff and where to look. Reading a file's source needs a real repo, so an example says so.

On a server reachable from the network with no `LENSCHECK_TOKEN` and no SSO proxy, a `--demo-dir` server shows
**only** its examples: no analysis, no paths of the machine, no writes. That makes a public demo one command:

```bash
lenscheck serve --demo-dir demo --host 0.0.0.0 --port 8080
```

`GET /api/demos` lists the examples and `GET /api/review?demo=<id>` returns one; both are public.

## Add or rebuild an example

- The shop demo: `src/README.md` shows how to rebuild it from its bundle.
- A real PR: add a `bake owner/repo <pr> <id>` line to `bake.sh` (needs `gh`), run it, then list the file in
  `manifest.json` (`id`, `title`, `repo`, `pr`, `file`). Pick a PR that adds a route, changes permission classes
  or adds an outside call: a refactor reviews as empty.
