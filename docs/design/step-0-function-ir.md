# Design: Step 0, the function-level IR

> **Status: done (2026-12-22).** Part of the [roadmap](../../ROADMAP.md). Step 0 adds no language and
> changes no behaviour. It splits the engine where a second language could plug in, and proves the split
> by showing that nothing measurable moved: every `Endpoint` of the 40-repo evaluation corpus is byte-identical
> before and after each step. See [What was built](#what-was-built) for where it differs from this draft.

**Contents:** [Goal](#goal) · [The engine today](#the-engine-today) · [The hard part](#the-hard-part-facts-depend-on-context) ·
[Design](#design-the-frontend-serves-frames) · [Schema](#schema) · [What stays in the frontend](#what-stays-in-the-frontend) ·
[Consumers](#code-outside-the-engine) · [Performance](#performance) · [Work plan](#work-plan) · [Tests](#tests) ·
[Risks](#risks-and-when-to-stop) · [Open questions](#open-questions)

---

## Goal

After Step 0:

- the call walk and the scoring (`_walk_follow`, `_score_*` in
  [`lenscheck/engine/analyzer.py`](../../lenscheck/engine/analyzer.py)) no longer touch Python's `ast`;
- they talk to a **frontend** through a small interface, and Python is the first frontend;
- every `Endpoint` the engine returns is **identical** to what it returned before, field for field.

**Not in Step 0:** a second language, a new package layout, porting the modules outside the engine
(see [Consumers](#code-outside-the-engine)), any accuracy change.

## The engine today

```text
analyze_repo
 ├─ parse_endpoints / router_registrations / frameworks.discover / job_entrypoints   ← route discovery
 └─ analyze_handler ── build_edges ── _walk_follow (base walk, then extended walk)
                                         │  per frame:
                                         │   _frame_collector → FactCollector.visit(fn)   ← local facts (Python ast)
                                         │   _callee_targets(local, …)                     ← resolved callees (Python ast)
                                         │   adaptive depth · dry streak · budget          ← language-neutral
                                         └─ _score_db / _score_external / … → Endpoint.e3…e7
```

`_walk_follow` needs two things from each frame: **its local facts** (`FactCollector.db`, `.external`,
`.async_`, `.cache`, `.pii`, `.leaks`, `.write_cols`, plus the notes `assumed_defaults`,
`unfollowed_params`, `manager_fallback`) and **its callees** (`_callee_targets` yields `_Target` records).
Everything else it does is language-neutral: `DEPTH_CEILING`, `DRY_STREAK_K`, `FOLLOW_BUDGET`, path-local
novelty, the `(via call)` tagging, `follow_depth` / `follow_stop`.

## The hard part: facts depend on context

A frame's facts are **not** a property of the function alone. A `_Target` carries context down the walk:

```python
_Target = namedtuple("_Target", "key fn file classmethods self_type seed_types bindings manager_model")
```

- `self_type`: the class the method runs for (`self.objects` → that model);
- `seed_types`: models passed at the call site (`fetch_all(Product)` → `model` is `Product`);
- `bindings`: config objects and class attributes (`self.model = Job`, `spec = SPEC_X`);
- `manager_model`: inside a custom manager, `self.create()` writes the managed model.

The same helper reached with different bindings gives different facts, which is why the follow key
includes `_bind_sig(bindings)`. A static "one IR record per function" would lose exactly the precision
the Python engine has spent most of its effort gaining.

The walk also runs **twice** (`_EXT` false, then true: the base walk and the extended walk), and the
frontend resolves calls differently in each (`_ext_would_fire`, `RepoIndex._visible`).

## Design: the frontend serves frames

The engine does not receive a precomputed IR. It **asks** the frontend for one frame at a time, the way
it does today, through an interface. Context stays opaque to the engine.

```text
shared walk                                   frontend (Python today)
───────────                                   ───────────────────────
frame(target, mode) ───────────────────────►  visit the function with that context
                    ◄───────────────────────  Frame(facts, notes, callees=[Target…])
```

- A **target** is what the frontend gave the engine as a callee: an opaque, hashable key plus a
  frontend-private context. The engine uses the key for `followed` and never looks inside.
- **mode** is `base` or `extended`, the two walks of today.
- The engine keeps its walk exactly as it is, but it calls the interface instead of `_frame_collector`
  and `_callee_targets`.

Why this design: laziness, the follow keys and the context all stay as they are, so the Python result
can stay identical. A frontend in another process implements the same two calls over JSON.

## Schema

The engine-facing types. Python dataclasses in `lenscheck/engine/ir.py`; the JSON form is the same names.

```python
@dataclass(frozen=True)
class Target:
    key: str                  # stable follow key, unique per function + context (today: the _Target key)
    file: str                 # repo-relative, for reporting
    ctx: object = None        # frontend-private: never read by the engine

@dataclass
class Fact:
    kind: str                 # "db" | "external" | "async" | "cache" | "pii" | "leak"
    a: str                    # db: model · external: client.verb · async: mechanism · cache: read|write · pii: field
    b: str                    # db: read|write · external: destination · async: task · cache: detail · pii: ""
    file: str
    line: int

@dataclass
class Frame:
    facts: list[Fact]
    write_cols: dict          # (model, file, line) -> set of columns | None (unknown)
    notes: dict               # assumed_defaults, unfollowed_params, manager_fallback
    callees: list[Target]     # in follow order

class Frontend(Protocol):
    def roots(self) -> list[Root]: ...                    # Step 0: unchanged discovery, wrapped
    def frame(self, target: Target, mode: str) -> Frame: ...
```

`Fact` is the tuple shape the scorers already consume (`(model, kind, file, line)` and so on), so the
`_score_*` functions change their input type, not their logic. Endpoint discovery and auth stay in the
frontend in Step 0: `roots()` returns today's `Endpoint` shells with `e1`/`e2` filled.

## What stays in the frontend

| Concern | Where | Why |
|---|---|---|
| Parsing, `RepoIndex`, imports, class lookup | frontend | language-specific |
| `FactCollector` (ORM, clients, PII, cache) | frontend | language and framework specific |
| Callee resolution and context (`self_type`, `bindings`, …) | frontend | language-specific; opaque to the engine |
| `_EXT`, `_ext_would_fire`, `_visible` | frontend, driven by `mode` | they change resolution, not the walk |
| Route discovery, auth | frontend (`roots()`) | framework-specific |
| Adaptive follow, budget, dry streak, `(via call)` tags | **shared** | language-neutral |
| Scoring into `Edge`s, `follow_depth`, `follow_stop` | **shared** | language-neutral |

## Code outside the engine

These modules reach past `analyze_repo` into Python-specific internals. Step 0 leaves them **working on
the Python frontend** and records them as Python-only; porting them is later work, per language.

| Module | Uses | Step 0 | Later |
|---|---|---|---|
| `review/diff.py` | `RepoIndex(…).skipped` (files it could not parse) | keep; expose `skipped` on the frontend | read it from the frontend |
| `repo/map.py` | `RepoIndex`, `ast.parse` | keep | frontend-provided file list |
| `repo/provenance.py` | `RepoIndex` (`model_tables`, `find_func`, `classes`), `full_routes` | keep, Python-only | table names via the frontend |
| `repo/flow.py` | `RepoIndex`, `parse_endpoints`, `job_entrypoints`, `trace` | keep, Python-only | needs a frame-level trace from the shared walk |
| `review/guards.py` | `trace`, `ast` | keep, Python-only | guards per language |
| `review/deps.py` | `ast` (imports of bumped packages) | keep, Python-only | per-language import lists |
| `repo/crossrepo.py`, `repo/factindex.py` | `RepoIndex` loading | keep | frontend index |

`rules/invariants.py`, `server/dashboard.py` and `server/jobrun.py` use only `analyze_repo` and need nothing.

## Performance

- The interface keeps today's laziness: a frame is built only when the walk reaches it, at most once per
  follow key in each endpoint's walk, as now. No whole-repo IR is built up front.
- The added cost is one method call and a few small objects per frame. Measure it as "functions walked"
  (must stay identical) and wall time (within noise) on the evaluation corpus.
- An out-of-process frontend would pay a JSON round trip per frame. That is a pilot concern; batching
  callees or caching frames by key are the options, decided when a pilot exists.

## Work plan

Each step lands on its own, keeps every `Endpoint` identical, and passes the full suite.

1. **Equivalence harness first.** A script that runs the engine on the evaluation corpus and writes every
   `to_dict(Endpoint)` sorted. Its output on `main` is the reference. Every later step must reproduce it
   byte for byte.
2. **Introduce `ir.py`** (`Target`, `Fact`, `Frame`) and convert at the edges only: `_walk_follow` turns
   `_Target` into `Target` and the collector's lists into `Fact`s. No behaviour change.
3. **Move the scorers** to consume `Fact` / `Frame` instead of `FactCollector` attributes.
4. **Extract `PythonFrontend.frame(target, mode)`** from `_frame_collector` + `_callee_targets`, with
   `mode` replacing the module-global `_EXT`.
5. **Make `_walk_follow` frontend-agnostic:** it receives a `Frontend` and calls only `frame()`.
6. **Wrap discovery** as `PythonFrontend.roots()`; `analyze_repo` becomes "frontend roots → shared walk →
   score".
7. **Document the Python-only consumers** in code (one comment each) and in [COVERAGE.md](../../COVERAGE.md).

## Tests

- **Equivalence (the gate):** the harness output equals the reference on every repo of the corpus, after
  every step. Plus the usual no-harm comparison: no fact lost or gained, no auth change, the same
  functions walked, the same blind-label scores.
- **Unit:** a fake `Frontend` in `tests/engine/` that serves hand-written frames, to test the shared walk
  alone: dry-out after `DRY_STREAK_K`, the budget stop, path-local novelty, `(via call)` tagging, the base
  plus extended union.
- **Layering:** extend `tests/test_layers.py` so the shared walk module never imports `ast` or `RepoIndex`.
- The existing suite stays green with no test edited for behaviour.

## Risks and when to stop

| Risk | Sign | Response |
|---|---|---|
| Context cannot be made opaque without losing a case | the equivalence harness differs | keep that case in the frontend, document it; stop if the shared part shrinks to scoring only |
| A global hides in the walk (`_EXT`, memo dicts on `RepoIndex`) | order-dependent results | thread it through `mode` / the frontend explicitly |
| Slower | functions walked equal but wall time up beyond noise | profile the boundary; frames are small, so expect object churn |
| Scope creep into consumers | a step touches `flow.py` or `guards.py` | out of Step 0, move it to the pilot |

**Stop rule:** if steps 2 to 5 cannot keep the harness identical, Step 0 ends with only the scorers
shared, and the roadmap is revised before any pilot.

## Open questions

1. Is `Fact` with two string slots enough for every kind, or do PII leaks (field, sink) need their own type?
2. Should `roots()` return auth as a fact list, so a framework with global auth rules (a security filter
   chain) fits the same shape?
3. Where does `RepoIndex.skipped` (files that did not parse) belong: on the frontend, or as a `Frame`-level
   note?

## What was built

- `lenscheck/engine/ir.py`: `Target`, `Fact`, `Frame`, and `Edge` with its statuses.
- `lenscheck/engine/walk.py`: the adaptive walk, the scorers, and `walk_endpoint(ep, frontend, walks)`, the entry
  any frontend calls. It imports no `ast` and no `RepoIndex` (`tests/test_layers.py`), and a fake frontend tests
  it alone (`tests/engine/test_walk.py`).
- `PythonFrontend.frame(target, mode)` in `analyzer.py`. `mode` sets `_EXT` only while the frontend works for
  that frame, including when the walk later asks for a lazy callee, so the walk never sees it.
- **Callees stay lazy.** A capped walk never resolves the callees it skips, as before; a list would have resolved
  them and could have started the extended walk where it did not run before.
- **No `roots()` for Python.** Python's discovery decides the extended walk's roots per handler, so it keeps
  calling the walk itself through `walk_endpoint`. A frontend in another process (Java) builds its endpoints and
  calls `walk_endpoint` the same way. `walks` is a generator, so the Python frontend decides on the extended walk
  only after the base walk ran.
- Open questions: a leak is `Fact("leak", field, sink)`; a frontend decides auth before the walk; the files a
  frontend could not parse stay on the frontend.
- The evaluation harness: `nh.py exact` (every `to_dict(Endpoint)`, `PYTHONHASHSEED=0`) and `nh.py same`.
