# Lenscheck: Precision-First Semantic Code Review from Per-Endpoint AST Facts

**Status: draft, not peer-reviewed and not yet submitted.** Numbers and wording may change before a preprint.

The paper describes how Lenscheck works and how well it does:

- **The fact model:** for every HTTP endpoint and background entrypoint, facts read from the abstract syntax tree:
  route and handler, authentication, the database models it reads and writes, outside calls, enqueued tasks,
  personal data and cache keys.
- **Review as a fact delta:** a pull request is reviewed as the difference between the facts of its base and head
  commits, with precision-first severity: "unknown" is never shown as safe.
- **No-harm:** every engine change is diffed on a fixed corpus of repositories; it may add facts, each one
  explained, but may not lose one.
- **Evaluation:** blind labels on 311 endpoints in public applications, the same labels scored on every release,
  and the limits (dynamic dispatch, permissions picked at runtime).

Only public repositories are used in the paper's data.

## Build

Plain LaTeX, no extra files (the references are inline):

```bash
cd docs/paper
pdflatex lenscheck.tex && pdflatex lenscheck.tex     # twice, for the cross-references
```

## Plan

1. Fill in the comparisons: a rule engine (CodeQL / Semgrep queries for the same facts) and an LLM reviewer on the
   same labelled pull requests.
2. Validate on fresh repositories labelled without seeing the engine's output.
3. Release a reproducibility package (scripts and pinned commits), then post to arXiv (cs.SE).

## Citing

Not published yet. Until a preprint exists, link to the repository:
<https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer>.

Feedback is welcome in [GitHub Discussions](https://github.com/AnkushSinghGandhi/lenscheck-semantic-reviewer/discussions).
