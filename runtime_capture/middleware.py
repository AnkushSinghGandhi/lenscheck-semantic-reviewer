"""Django adapter: observe the SQL each request's handler runs and persist it as evidence for
`lenscheck review --runtime`. All real logic lives in `sqlobs`; this only wires the hook and the
resolver_match handler name. Imported only inside a host Django app (Django need not be installed
for the pure-logic tests)."""
import contextlib
import os

from django.db import connections

from .sqlobs import handler_name, parse_sql, write_evidence


class RuntimeEvidenceMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response
        self.out = os.environ.get("LENSCHECK_RUNTIME_OUT", "runtime-evidence.json")

    def __call__(self, request):
        records = []

        def hook(execute, sql, params, many, context):
            op, table = parse_sql(sql)
            if table:
                alias = getattr(context.get("connection", None), "alias", "default")
                records.append((table, op, alias))
            return execute(sql, params, many, context)

        with contextlib.ExitStack() as stack:
            for conn in connections.all():
                stack.enter_context(conn.execute_wrapper(hook))
            response = self.get_response(request)

        rm = getattr(request, "resolver_match", None)
        handler = handler_name(getattr(rm, "func", None))
        write_evidence(self.out, handler, records)
        return response
