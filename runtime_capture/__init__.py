"""Runtime SQL evidence producer for `lenscheck review --runtime`.

`parse_sql`/`handler_name`/`write_evidence` are stdlib-only and safe to import anywhere. The Django
middleware is exposed lazily so importing this package (or `runtime_capture.sqlobs`) never requires
Django to be installed.
"""
from .sqlobs import handler_name, parse_sql, records_to_obs, merge_observations, write_evidence

__all__ = [
    "RuntimeEvidenceMiddleware",
    "parse_sql",
    "handler_name",
    "records_to_obs",
    "merge_observations",
    "write_evidence",
]


def __getattr__(name):
    if name == "RuntimeEvidenceMiddleware":
        from .middleware import RuntimeEvidenceMiddleware

        return RuntimeEvidenceMiddleware
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
