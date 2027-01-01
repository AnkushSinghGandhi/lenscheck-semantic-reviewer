"""
frameworks.py — Flask & FastAPI endpoint discovery for the Lenscheck extractor.

Django puts routes in urls.py; Flask and FastAPI put the route on a decorator directly above
the handler function:

    @app.get("/users/{id}")            # FastAPI method shortcut
    @app.route("/users", methods=[…])  # Flask
    @router.post("/pay")               # FastAPI/Flask router or blueprint

This module finds those decorated handlers and hands each function to the SAME behaviour
analysis the Django path uses (`analyzer.build_edges`) — so external-call, DB, cache, async and
PII-taint tracing all come along unchanged, refactor-stable and never running the code. Only
route discovery and auth detection differ per framework, and that is all this file adds.

Honest by construction: a route whose prefix/path we can't fully resolve is still surfaced with
what we have; auth we can't see is reported "?" (unknown), never silently "safe".
"""
from __future__ import annotations
import ast
import re

from . import analyzer as A

# decorator attributes that mount a route
METHOD_DECOS = {"get", "post", "put", "patch", "delete", "head", "options", "trace"}
ROUTE_DECOS = {"route", "api_route"}                     # Flask .route / FastAPI .api_route (methods= kwarg)
MOUNT_CALLS = {"include_router", "register_blueprint"}   # carry a prefix / url_prefix

# Flask-style auth decorators (name-based). Extend freely — an unknown one just falls through to "?".
AUTH_DECORATORS = {
    "login_required", "jwt_required", "requires_auth", "auth_required", "token_required",
    "permission_required", "roles_required", "role_required", "requires_scope", "requires",
    "authenticated", "protected", "admin_required", "staff_member_required",
    "fresh_jwt_required", "jwt_required_optional", "login_exempt",
}
DEP_MARKERS = {"Depends", "Security"}                    # FastAPI dependency markers that imply auth
_CFG = " (your config)"                                   # marks a login only the repo config vouches for (D28)


def discover(index):
    """Every Flask/FastAPI route in the repo, as fully-formed Endpoint objects."""
    out = []
    for path in index._iter_py():
        try:
            src = index.source(path)
            if "@" not in src:          # every route here is a decorator
                continue
            tree = index.tree(path)
        except Exception:
            continue
        prefixes = _prefix_map(tree, src)
        consts = index.consts_for(path)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for methods, route, recv in _routes_of(node, prefixes, consts):
                    out.append(_make_endpoint(node, route, methods, path, index, recv))
    out.extend(_resource_endpoints(index))
    return out


def _routes_of(fn, prefixes, consts):
    """Every (methods, route) a function's decorators declare. Empty for non-handlers."""
    found = []
    for dec in fn.decorator_list:
        if not isinstance(dec, ast.Call) or not isinstance(dec.func, ast.Attribute):
            continue
        attr = dec.func.attr
        recv = dec.func.value.id if isinstance(dec.func.value, ast.Name) else None
        if attr in METHOD_DECOS:
            methods = [attr.upper()]
        elif attr in ROUTE_DECOS:
            methods = _methods_kw(dec) or ["GET"]
        else:
            continue
        if not dec.args:
            continue
        path = A._resolve_route(dec.args[0], consts)
        if not path:
            continue
        if not path.startswith("/"):       # Flask/FastAPI routes always start with "/" (drops mock.patch et al.)
            continue
        found.append((methods, _join(prefixes.get(recv, ""), path), recv))
    return found


def _make_endpoint(fn, route, methods, file, index, recv=None):
    key = ["r", A._rel(index, file), fn.name, fn.lineno, fn.col_offset, route, list(methods), recv]

    def compute():
        outer = index.begin(file)
        ep = None
        try:
            rel = A._rel(index, file)
            ep = A.Endpoint(route=route, handler=fn.name, file=rel, line=fn.lineno,
                            methods=[m.upper() for m in methods])
            ep.e1_route_handler = A.Edge(A.VERIFIED, [f"{fn.name} @ {rel}:{fn.lineno}"])
            ep.e2_auth = _auth_edge(fn, index)
            r = _router_auth(index).get((file, recv)) if ep.e2_auth.status == A.UNKNOWN and recv else None
            if r:
                ep.e2_auth = A.Edge(A.VERIFIED, ["include_router(dependencies=[…])" + ("" if r is True else _CFG)],
                                    note="login from the router it is mounted on" if r is True else f"{A.CONFIG_LOGIN}: {r}")
            A.build_edges(ep, [fn], index, file, self_type=None, class_methods={})
            return ep
        finally:
            if outer:
                if ep is not None:
                    index.end(ep)
                else:
                    index._frame = None
    return A._reuse_or(index, key, compute)


def _auth_edge(fn, index=None):
    """E2 auth for a decorator-routed handler: Flask auth decorators + FastAPI Depends/Security
    (in the route's dependencies=[…] or as a parameter default / Annotated[...]). Only a dependency that
    really looks like auth counts: a DB session or a settings loader is also a Depends(). The repo config (D28) says
    first what a decorator or dependency is; a login only it vouches for is marked and noted, an app key is none."""
    hits, cfg = [], {}                  # cfg: the repo-config entries met, {name: "login" | "app-key"}
    for dec in fn.decorator_list:
        nm = _deco_name(dec)
        kind = A._config_auth(index, nm)
        if kind:
            cfg[nm] = kind
            if kind == "login":
                hits.append(nm + _CFG)
        elif nm in AUTH_DECORATORS:
            hits.append(nm)
        if isinstance(dec, ast.Call):
            deps = _kw_value(dec, "dependencies")
            if isinstance(deps, (ast.List, ast.Tuple)):
                for e in deps.elts:
                    d = _dep_name(e)
                    r = d and _is_auth_dep(index, e, d, cfg=cfg)
                    if r:
                        hits.append(f"Depends({d})" + ("" if r is True else _CFG))
    hits += _param_deps(fn.args, index, cfg=cfg)
    if hits and all(h.endswith(_CFG) for h in hits):
        return A.Edge(A.VERIFIED, _dedupe(hits),
                      note=f"{A.CONFIG_LOGIN}: {', '.join(sorted(n for n, k in cfg.items() if k == 'login'))}")
    if hits:
        return A.Edge(A.VERIFIED, _dedupe(hits), note="auth decorator / dependency detected")
    keys = sorted(n for n, k in cfg.items() if k == "app-key")
    if keys:
        return A._key_edge(keys, keys)
    return A.Edge(A.UNKNOWN, note="no auth decorator or dependency detected — verify")


def _strongest(a, b):
    """Of two auth results (True = the code shows a login, a str = only the repo config does, False = none): the one
    that rests least on the config."""
    return True if a is True or b is True else a or b


# ---- FastAPI routers mounted behind an auth dependency ----------------------------------

def _router_auth(index):
    """{(file, router var): True, or the repo-config login names it rests on} for the routers whose every mount path
    carries an auth dependency: `APIRouter(dependencies=[…])` or `parent.include_router(child,
    dependencies=[Depends(get_current_user)])`, across files.
    shortcut: a router mounted twice counts as protected only if BOTH mounts are; an unseen mount reads open."""
    memo = index.__dict__.get("_router_auth_map")
    if memo is not None:
        return memo
    own, parents = {}, {}
    for path in index._iter_py():
        try:
            src = index.source(path)
            if "include_router(" not in src and "APIRouter(" not in src:
                continue
            tree = index.tree(path)
        except Exception:
            continue
        for n in ast.walk(tree):
            if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name) \
                    and isinstance(n.value, ast.Call) and _callee_name(n.value.func) == "APIRouter":
                own[(path, n.targets[0].id)] = _deps_are_auth(index, _kw_value(n.value, "dependencies"))
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "include_router" \
                    and n.args:
                child = _router_key(index, path, n.args[0])
                if child:
                    parents.setdefault(child, []).append(
                        ((path, A._dotted(n.func.value)), _deps_are_auth(index, _kw_value(n, "dependencies"))))
    done = {}

    def authed(key, stack=()):
        if key not in done:
            if key in stack:
                return False
            via = []                    # each mount: its own dependencies, else its parent's
            for p, a in parents.get(key, []):
                via.append(a if a is True else _strongest(a, authed(p, stack + (key,))))
                if not via[-1]:
                    break
            mounted = bool(via) and all(via) and next((v for v in via if v is not True), True)
            done[key] = _strongest(own.get(key, False), mounted)
        return done[key]
    memo = {k: authed(k) for k in set(own) | set(parents) if authed(k)}
    index._router_auth_map = memo
    return memo


def _deps_are_auth(index, deps):
    """True when a dependency in `deps` is auth by the code, else the repo-config login names it rests on, or False."""
    if not isinstance(deps, (ast.List, ast.Tuple)):
        return False
    cfg = {}
    rs = [_is_auth_dep(index, e, _dep_name(e), cfg=cfg) for e in deps.elts if _dep_name(e)]
    return True if True in rs else any(rs) and ", ".join(sorted(n for n, k in cfg.items() if k == "login"))


def _router_key(index, path, node):
    """(file, var) a mounted router expression refers to: a local var, `from m import router as x`, `views.router`."""
    if isinstance(node, ast.Name):
        for module, orig, level in index.from_imports.get(path, {}).get(node.id, ()):
            f = _module_file(index, module, level, path)
            if f:
                return (f, orig)
        return (path, node.id)
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        f = index.module_imports.get(path, {}).get(node.value.id)
        if not f:
            for module, orig, level in index.from_imports.get(path, {}).get(node.value.id, ()):
                f = _module_file(index, (module + "." if module else "") + orig, level, path)
        return (f, node.attr) if f else None
    return None


def _module_file(index, module, level, frm):
    """The repo file of a dotted module (`dispatch.document.views`, or relative with `level`), else None."""
    import os
    parts = os.path.relpath(frm, index.root)[:-3].split(os.sep)[:-1]
    if level:
        parts = parts[: len(parts) - (level - 1)] if level > 1 else parts
        want = parts + (module.split(".") if module else [])
    else:
        want = module.split(".")
    files = index.__dict__.setdefault("_py_files", list(index._iter_py()))
    hits = []
    for f in files:
        have = os.path.relpath(f, index.root)[:-3].split(os.sep)
        if have[-1] == "__init__":
            have = have[:-1]
        if want and have[len(have) - len(want):] == want:
            hits.append(f)
    return hits[0] if len(hits) == 1 else None


# ---- Flask-RESTful: api.add_resource(Resource, "/path") -------------------------------

def _resource_endpoints(index):
    """`api.add_resource(Cls, "/a", "/b")` (also redash's add_org_resource): one endpoint per URL, methods
    from the Resource's get/post/…, login from `decorators = [login_required]` on the class or its bases."""
    out = []
    for path in index._iter_py():
        try:
            src = index.source(path)
            if "add_resource(" not in src and "add_org_resource(" not in src:
                continue
            tree = index.tree(path)
        except Exception:
            continue
        for n in ast.walk(tree):
            if not (isinstance(n, ast.Call) and _callee_name(n.func) in ("add_resource", "add_org_resource")
                    and n.args):
                continue
            cname = _callee_name(n.args[0])
            urls = [A._const_str(a) for a in n.args[1:]]
            urls = [u for u in urls if u]
            if not cname or not urls or index.find_class(cname, near=path)[0] is None:
                continue
            auth = _resource_auth(index, cname, path)
            for url in urls:
                ep = A.analyze_handler(cname, index, near=path)
                ep.route = url
                if auth:
                    cfg_only = all(h.endswith(_CFG) for h in auth)
                    ep.e2_auth = A.Edge(A.VERIFIED, auth, note=f"{A.CONFIG_LOGIN}: "
                                        f"{', '.join(h[:-len(_CFG)] for h in auth)}" if cfg_only
                                        else "decorators on the Resource")
                out.append(ep)
    return out


def _resource_auth(index, cls_name, near, _seen=()):
    cls, cfile = index.find_class(cls_name, near=near)
    if cls is None or cls_name in _seen:
        return []
    hits = []
    for st in cls.body:
        if isinstance(st, ast.Assign) and any(isinstance(t, ast.Name) and t.id in ("decorators", "method_decorators")
                                              for t in st.targets):
            vals = st.value.elts if isinstance(st.value, (ast.List, ast.Tuple)) else []
            for e in vals:
                nm = _deco_name(e) or ""
                kind = A._config_auth(index, nm)
                if kind == "login":
                    hits.append(nm + _CFG)
                elif not kind and (nm in AUTH_DECORATORS or nm.endswith("_required") or nm.startswith("require")):
                    hits.append(nm)
    for b in cls.bases:
        bn = _callee_name(b)
        if bn:
            hits += _resource_auth(index, bn, cfile, _seen + (cls_name,))
    return _dedupe(hits)


# ---- route prefixes (routers / blueprints) -------------------------------------------

def _prefix_map(tree, src):
    """var -> route prefix, from `x = APIRouter(prefix='..')` / `x = Blueprint(.., url_prefix='..')`
    and `app.include_router(x, prefix='..')` / `app.register_blueprint(x, url_prefix='..')`."""
    pm = {}
    if "prefix" not in src:          # both loops need a `prefix=` / `url_prefix=` keyword
        return pm
    for n in ast.walk(tree):
        if isinstance(n, ast.Assign) and len(n.targets) == 1 \
                and isinstance(n.targets[0], ast.Name) and isinstance(n.value, ast.Call):
            if _callee_name(n.value.func) in {"APIRouter", "Blueprint"}:
                p = _kw_str(n.value, "prefix") or _kw_str(n.value, "url_prefix")
                if p:
                    pm[n.targets[0].id] = p
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) \
                and n.func.attr in MOUNT_CALLS and n.args and isinstance(n.args[0], ast.Name):
            p = _kw_str(n, "prefix") or _kw_str(n, "url_prefix")
            if p:
                v = n.args[0].id
                pm[v] = _join(p, pm.get(v, ""))
    return pm


# ---- small ast helpers ----------------------------------------------------------------

def _methods_kw(dec):
    v = _kw_value(dec, "methods")
    if isinstance(v, (ast.List, ast.Tuple, ast.Set)):
        return [A._const_str(e).upper() for e in v.elts if A._const_str(e)]
    return None


_AUTH_TOKENS = {"auth", "authenticate", "authenticated", "authentication", "authorizer", "authorize",
                "authorization", "login", "token", "permission", "permissions", "jwt", "oauth", "oauth2", "apikey",
                "security", "superuser", "admin", "credentials", "scope", "scopes", "role", "roles", "require",
                "requires", "verify", "bearer", "session"}
_AUTH_CLASSES = {"HTTPBearer", "HTTPBasic", "OAuth2PasswordBearer", "OAuth2AuthorizationCodeBearer", "APIKeyHeader",
                 "APIKeyQuery", "APIKeyCookie", "Security", "SecurityScopes"}


def _is_auth_dep(index, node, name, _seen=(), cfg=None):
    """Does `Depends(name)` look like an auth check? `Security(...)` always does. Otherwise the name has an
    auth word (get_current_user, require_admin, verify_token), or the repo function behind it raises
    401/403, uses a FastAPI security scheme, or itself depends on one that does.
    The repo config decides first: "app-key" is no login, "login" is one that rests on it ("config"). `cfg` collects
    the config entries met, for the note.
    shortcut: name and body heuristics, no data flow; an oddly named auth dependency reads as unknown."""
    kind = A._config_auth(index, name)
    if kind:
        if cfg is not None:
            cfg[name] = kind
        return "config" if kind == "login" else False
    if isinstance(node, ast.Call) and _callee_name(node.func) == "Security":
        return True
    inner = node.args[0] if isinstance(node, ast.Call) and node.args else None
    if isinstance(inner, ast.Call) and any(k.arg == "required" and isinstance(k.value, ast.Constant)
                                           and k.value.value is False for k in inner.keywords):
        return False                    # get_current_user(required=False): login is optional here
    toks = {t.lower() for t in re.split(r"[_\W]+|(?<=[a-z0-9])(?=[A-Z])", name or "") if t}
    if toks & _AUTH_TOKENS or {"current", "user"} <= toks:
        return True
    fn = index.find_func(name)[0] if index is not None and name and name not in _seen else None
    if fn is None:
        return False
    for n in ast.walk(fn):
        if isinstance(n, ast.Name) and n.id in _AUTH_CLASSES:
            return True
        if isinstance(n, ast.Attribute) and n.attr in _AUTH_CLASSES | {"HTTP_401_UNAUTHORIZED", "HTTP_403_FORBIDDEN"}:
            return True
        if isinstance(n, ast.Call) and _callee_name(n.func) == "HTTPException":
            codes = [k.value for k in n.keywords if k.arg == "status_code"] + n.args[:1]
            if any(isinstance(c, ast.Constant) and c.value in (401, 403) for c in codes):
                return True
    inner = _param_deps(fn.args, index, _seen + (name,), cfg)      # it depends on an auth dependency itself
    return True if any(not h.endswith(_CFG) for h in inner) else "config" if inner else False


def _dep_aliases(index):
    """{alias: dependency name} for module-level `CurrentUser = Annotated[User, Depends(get_current_user)]`."""
    m = index.__dict__.get("_dep_alias_map")
    if m is None:
        m = {}
        for path in index._iter_py():
            try:
                src = index.source(path)
            except Exception:
                continue
            if "Annotated" not in src:
                continue
            try:
                tree = index.tree(path)
            except Exception:           # a file newer than this Python parses: fall back to the plain pattern
                for a, d in re.findall(r"^(\w+)\s*=\s*Annotated\[[^\n]*?Depends\((\w+)", src, re.M):
                    m.setdefault(a, d)
                continue
            for n in tree.body:
                if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
                    d = _annotated_dep(n.value)
                    if d:
                        m[n.targets[0].id] = d
        index._dep_alias_map = m
    return m


def _param_deps(args, index=None, _seen=(), cfg=None):
    """FastAPI: `x = Depends(f)` / `x: Annotated[T, Depends(f)]` / `x: CurrentUser` in the signature → auth,
    when the dependency looks like auth (see `_is_auth_dep`)."""
    hits = []
    all_args = list(args.posonlyargs) + list(args.args) + list(args.kwonlyargs)
    positional = list(args.posonlyargs) + list(args.args)
    defaults = list(args.defaults)
    tail = positional[len(positional) - len(defaults):] if defaults else []
    for a, d in zip(tail, defaults):
        n = _dep_name(d)
        r = n and _is_auth_dep(index, d, n, _seen, cfg)
        if r:
            hits.append(f"{a.arg}=Depends({n})" + ("" if r is True else _CFG))
    for a, d in zip(args.kwonlyargs, args.kw_defaults):
        n = _dep_name(d) if d is not None else None
        r = n and _is_auth_dep(index, d, n, _seen, cfg)
        if r:
            hits.append(f"{a.arg}=Depends({n})" + ("" if r is True else _CFG))
    for a in all_args:
        n = _annotated_dep(a.annotation)
        if n is None and isinstance(a.annotation, ast.Name) and index is not None:
            n = _dep_aliases(index).get(a.annotation.id)        # `current_user: CurrentUser`
        r = n and _is_auth_dep(index, a.annotation, n, _seen, cfg)
        if r:
            hits.append(f"{a.arg}: Depends({n})" + ("" if r is True else _CFG))
    return hits


def _annotated_dep(ann):
    if isinstance(ann, ast.Subscript) and _callee_name(ann.value) == "Annotated":
        sl = ann.slice
        for e in (sl.elts if isinstance(sl, ast.Tuple) else [sl]):
            n = _dep_name(e)
            if n:
                return n
    return None


def _dep_name(node):
    """The dependency callable inside Depends(x) / Security(x); None if not a dep marker."""
    if isinstance(node, ast.Call) and _callee_name(node.func) in DEP_MARKERS:
        if not node.args:
            return "?"
        a = node.args[0]
        return (_callee_name(a.func if isinstance(a, ast.Call) else a)) or "?"   # Depends(get_user()) → get_user
    return None


def _deco_name(dec):
    return _callee_name(dec.func) if isinstance(dec, ast.Call) else _callee_name(dec)


def _callee_name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _kw_value(call, name):
    for kw in getattr(call, "keywords", []) or []:
        if kw.arg == name:
            return kw.value
    return None


def _kw_str(call, name):
    return A._const_str(_kw_value(call, name))


def _join(prefix, path):
    prefix, path = (prefix or "").strip(), (path or "").strip()
    if not prefix:
        return path or "/"
    if not path or path == "/":
        return "/" + prefix.strip("/")
    return "/" + prefix.strip("/") + "/" + path.strip("/")


def _dedupe(xs):
    seen, out = set(), []
    for x in xs:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out
