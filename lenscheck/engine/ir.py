"""What a frontend tells the shared walk about one function (docs/design/step-0-function-ir.md). A frontend (Python
today) serves a Frame per function it is asked for; the walk follows the Frame's callees and scores its facts. No
language lives here: a Target's context belongs to the frontend that made it."""
from __future__ import annotations

from dataclasses import dataclass, field

VERIFIED, POTENTIAL, UNKNOWN, NA = "✓", "⚠", "?", "n/a"
OPEN_ITEM = "open: "         # an auth item a frontend in another language writes when anyone may call the endpoint


@dataclass
class Edge:
    status: str                       # ✓ / ⚠ / ? / n/a
    items: list = field(default_factory=list)   # human-readable resolved facts
    note: str = ""


@dataclass(frozen=True)
class Target:
    key: object                  # the follow key: one per function and context, compared, never looked into
    file: str                    # the file the function's facts are reported from
    ctx: object = field(default=None, compare=False, hash=False)    # frontend-private


@dataclass(frozen=True)
class Fact:
    kind: str                    # db | external | async | cache | pii | leak
    a: str                       # db: model · external: client · async: mechanism · cache: read/write · pii, leak: field
    b: str                       # db: read/write · external: destination · async: task · cache: detail · leak: sink
    file: str
    line: int


@dataclass
class Frame:
    facts: list                  # [Fact], in the order the frontend found them
    write_cols: dict             # (model, file, line) -> set of columns, or None when unknown
    notes: dict                  # assumed_defaults, unfollowed_params, manager_fallback
    callees: object              # Targets in follow order; may be lazy, so a capped walk never resolves the rest
