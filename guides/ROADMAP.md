# Roadmap: beyond Python

> **Status: planned, not started.** Lenscheck supports Python only today (Django, DRF, Flask, FastAPI).
> This page explains how it can reach other backend languages without becoming a pile of parsers that
> only look at syntax.

**Contents:** [Principle](#principle) · [Architecture](#architecture) · [Parsers](#parsers-per-language) ·
[Phases](#phases) · [What "supported" means](#what-supported-means) · [Candidate languages](#candidate-languages) ·
[Limits](#what-no-language-can-fully-resolve) · [Decisions](#decisions) · [How to help](#how-to-help)

---

## Principle

Lenscheck adds a language only when the backend behaviour of code in that language can be rebuilt from
the source: which endpoint runs, who may call it, which tables it reads and writes, which outside
services it calls and where personal data goes. **A file that parses is not a supported file.**

When something cannot be resolved statically, it keeps saying so. Every fact stays **verified**,
**potential** or **unknown**, the same as for Python today. A shorter list of facts you can trust beats a
longer list of guesses.

## Architecture

Each language gets its own frontend. Every frontend writes the same function-level facts, and the rest of
Lenscheck is shared.

```mermaid
flowchart LR
  subgraph F[Language frontends]
    PY[Python<br/>ast]
    JV[Java<br/>JavaParser + Symbol Solver]
    TS[TypeScript<br/>Compiler API]
    GO[Go<br/>go/parser + go/types]
  end
  F --> IR[Function-level IR<br/>local facts + resolved callees]
  IR --> W[Shared walk and scoring<br/>adaptive follow · budget · confidence]
  W --> E[Endpoint facts<br/>route · auth · DB · outside calls · PII]
  E --> P[Shared product<br/>PR review · dashboard · CI · reports]
```

### Why the boundary sits at the function

The engine's call walk (`_walk_follow` in [`lenscheck/engine/analyzer.py`](../lenscheck/engine/analyzer.py))
needs only two things from a language:

1. **The local facts of one function:** what it reads, writes, calls, enqueues and caches, each with its
   file and line. Today the Python `FactCollector` produces them.
2. **Its resolved callees:** which functions it calls, each with a confidence. Today `_callee_targets`
   produces them.

Everything after that has nothing to do with the language: adaptive depth, the dry-out stop, the
per-endpoint budget, merging the extended walk into the base walk, scoring and confidence. Sharing it
keeps every language's behaviour consistent, and every fix to it reaches all of them at once.

The endpoint facts (the `Endpoint` record) are already language-neutral, and the PR verdict, the
dashboard and the PR comment are built from them. **Some features still reach into the Python engine
itself:** the flow trace, guards, provenance, dependency checks and parts of the repo map and PR diff use
the Python index or `ast` directly. They keep working for Python, and each needs its own port before it
works for another language. The [Step 0 design](../docs/design/step-0-function-ir.md#code-outside-the-engine)
lists them.

### What the IR holds

| Item | Contents |
|---|---|
| Function | a stable id, its file and line, the class it belongs to |
| Local facts | DB read or write (model), outside call (client, destination), async work, cache use, personal data, each with file:line |
| Callees | target function id plus confidence: `verified`, `potential` or `unknown` |
| Endpoint roots | route, HTTP methods, the handler function, auth (with its evidence) |

The facts of a function depend on how it was reached (the class it runs for, the models and config objects
passed in), so the engine asks the frontend for one frame at a time instead of reading a precomputed IR. The
[Step 0 design](../docs/design/step-0-function-ir.md#the-hard-part-facts-depend-on-context) explains why.

Framework knowledge stays in the frontend's adapters, never in the IR. A Spring `@PostMapping` and a DRF
`@api_view(["POST"])` both become the same thing: an HTTP endpoint root.

<details>
<summary><b>Example: two frameworks, one set of facts</b></summary>

```python
# Django
@api_view(["POST"])
def update_profile(request):
    user = User.objects.get(id=request.data["id"])
    user.email = request.data["email"]
    user.save()
```

```java
// Spring Boot
@PostMapping("/profile")
public User updateProfile(@RequestBody ProfileRequest request) {
    User user = userRepository.findById(request.getId()).get();
    user.setEmail(request.getEmail());
    return userRepository.save(user);
}
```

Both frontends report the same facts: one `POST` endpoint, a read of `User`, a write of `User`, and a
personal field (`email`) taken from the request and written to the database. The shared engine scores
them without knowing which language they came from.

</details>

## Parsers per language

Every frontend needs **types and symbol resolution**, not syntax alone: which function a call actually
runs, which class implements an interface, which repository a method belongs to. Tree-sitter can parse
many languages, but it does not answer those questions, so it is not enough by itself.

| Language | Parser and semantic tooling |
|---|---|
| Python | `ast` (today) |
| Java | JavaParser + Symbol Solver, or Eclipse JDT |
| TypeScript / JavaScript | TypeScript Compiler API |
| Go | `go/parser` + `go/types` |
| C# | Roslyn |
| PHP | nikic/PHP-Parser |
| Ruby | Prism |
| Kotlin | Kotlin compiler APIs |
| Rust | `syn`, rust-analyzer |

A frontend that is not written in Python runs as its own process and writes the IR as JSON, so the
Python side of Lenscheck stays as it is.

## Phases

| Step | Work | Done when |
|---|---|---|
| **0** | Split the engine at the function-level IR. Python is the first frontend. No new language yet. Features that reach into the Python engine are listed and kept Python-only. **[Design](../docs/design/step-0-function-ir.md)** | Every endpoint's facts are identical on the evaluation corpus: no fact lost or gained, blind-label scores unchanged, same number of functions walked. |
| **1** | One pilot language as a complete vertical slice: endpoint discovery, auth, DB, outside calls, for one framework. | It runs end to end through the shared engine and the product: review, dashboard, PR comment. |
| **2** | A public corpus and blind labels for the pilot language. | Its numbers meet the [supported](#what-supported-means) bar. |
| **3** | Choose the next language from what the pilot cost and what it reached. | Decision recorded here. |

Step 0 changes no behaviour for Python users. Its only job is to make the seam real. It counts as done
when nothing measurable moves.

## What "supported" means

A language is listed as supported in the README only when, on blind labels from public repositories:

- routes and their HTTP methods are discovered,
- auth is classified, with **no open endpoint ever shown as login-protected** (the error that hides
  exposure),
- DB reads and writes, and outside calls, each meet a published precision and recall floor,
- every limit is documented in [COVERAGE.md](COVERAGE.md), the way it is for Python.

Before that, a language may ship as *experimental* behind a flag.

## Candidate languages

Ranked by how well their backend behaviour can be rebuilt statically, and how common they are for backends:

| Tier | Language | Frameworks to target first |
|---|---|---|
| 1 | Java | Spring Boot (Spring MVC, Spring Security, JPA) |
| 1 | TypeScript / JavaScript | NestJS, Express |
| 1 | Go | Gin, standard `net/http` |
| 1 | C# | ASP.NET Core (controllers, Minimal APIs, EF Core) |
| 2 | Kotlin | Spring Boot, Ktor |
| 2 | PHP | Laravel, Symfony |
| 2 | Ruby | Rails (heavy metaprogramming: more unknowns) |
| 2 | Rust | Axum, Actix Web |
| 2 | Scala | Play, http4s |
| Not now | C / C++, Swift, Dart, Elixir | possible, but a poor return for backend endpoint analysis |

Go and Java have the most explicit types and call structure. TypeScript's types disappear at run time and
plain JavaScript patterns remain, so its analysis has to stay conservative.

## What no language can fully resolve

These show up as **potential** or **unknown**, never as a confident claim:

| Pattern | Why |
|---|---|
| Reflection, dynamic imports | the target is picked at run time |
| Runtime dependency injection | conditional or config-driven bindings can be ambiguous |
| Generated code | it may not exist when the scan runs |
| Plugins loaded at run time | which ones get installed is not in the source |
| Remote APIs | the other service's code is not available |
| DB triggers, stored procedures | they need the schema, not the application code |
| SQL built at run time | the query text may not be known statically |
| Cross-language calls | each side needs its own frontend and a bridge |

```python
handler = getattr(module, settings.HANDLER_NAME)   # chosen by configuration at run time
handler(request)                                    # → unknown, with the reason shown
```

## Decisions

1. **When:** Step 0 starts once the current Django auth accuracy work lands, then the pilot. Not alongside
   it: both change the engine's call walk.
2. **Pilot language:** Java / Spring Boot, the largest backend ecosystem.
3. **Tooling:** JavaParser with its Symbol Solver, in its own JVM process that hands frames to the shared
   engine as JSON. Java users need a JVM, which a Java project already has; Python users see no change.

## How to help

Have a Java, TypeScript or Go backend you could share as an evaluation repo, or a framework you want
first? Open an issue with the `language-support` label. See [CONTRIBUTING.md](../CONTRIBUTING.md).
