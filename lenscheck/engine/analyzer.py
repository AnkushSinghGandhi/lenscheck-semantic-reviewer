"""
Milestone 1 extractor — a crude static pass over a Django repo for the lens:

    HTTP endpoint -> auth -> DB tables -> external calls -> async -> PII egress

Pure stdlib `ast`. No imports of the target app (safe on any checkout). Emits per-endpoint
facts with an explicit resolution status per edge:  ✓ resolved / ⚠ potential / ? unknown.

The design principle baked in here: never render "not observed" as "doesn't exist".
Anything we cannot resolve is surfaced as ⚠ or ? and linked to source, never dropped.
"""
from __future__ import annotations

import ast
import builtins
import fnmatch
import hashlib
import json
import os
import re
import sys
from collections import namedtuple
from copy import deepcopy
from dataclasses import dataclass, field, asdict
from typing import Optional

from lenscheck.engine.source_roots import setuptools_source_dirs

# ---- config --------------------------------------------------------------------------

SKIP_DIRS = {".git", "venv", ".venv", "node_modules", "__pycache__", "migrations",
             "site-packages", "tests", "test"}

HTTP_METHODS = {"get", "post", "put", "patch", "delete"}

# outbound-call roots we recognise; value = how to label the destination
EXTERNAL_ROOTS = {"requests", "httpx", "urllib", "urllib2", "aiohttp",
                  "stripe", "razorpay", "boto3", "sendgrid", "smtplib", "twilio", "slack_sdk"}
EXTERNAL_VERBS = {"get", "post", "put", "patch", "delete", "request", "send", "post_async"}
# urllib's string helpers build or parse a URL locally; only urlopen/Request/… go over the network
_URL_STRING_HELPERS = {"urlencode", "parse_qs", "parse_qsl", "quote", "quote_plus", "unquote", "unquote_plus",
                       "urlparse", "urlsplit", "urlunparse", "urlunsplit", "urljoin", "urldefrag", "splitquery"}


def _is_egress_root(root, attr):
    return root in EXTERNAL_ROOTS and not (root in ("urllib", "urllib2") and attr in _URL_STRING_HELPERS)

# Django field lookups — the token after `field__` when it's a WHERE operator, not an FK traversal.
# `status__in` / `target_year__gt` / `removed_at__isnull` filter the LOCAL column (no join, no related
# read); only `fk__relatedcol` joins a table. Used to stop the FK-traversal heuristic hallucinating a
# read of a model that merely shares a name with a filtered field's stem (Status/EntityType/…).
_DJANGO_LOOKUPS = {
    "exact", "iexact", "contains", "icontains", "in", "gt", "gte", "lt", "lte", "startswith",
    "istartswith", "endswith", "iendswith", "range", "date", "year", "iso_year", "month", "day",
    "week", "week_day", "iso_week_day", "quarter", "time", "hour", "minute", "second", "isnull",
    "regex", "iregex", "search", "overlap", "contained_by", "has_key", "has_keys", "has_any_keys",
    "len", "trigram_similar", "unaccent", "isempty",
    "id", "pk",   # `fk__id`/`fk__pk` resolve to the LOCAL fk column — no join to the related table
}

# ORM read vs write method names
ORM_READ = {"get", "filter", "all", "values", "values_list", "count", "exists",
            "first", "last", "aggregate", "annotate", "none", "get_or_none"}
# Django queryset builders: they shape a query and run nothing, so inside a longer chain the outer call is the read
# or the write (`X.objects.using(db).bulk_create(...)` writes X and reads nothing)
_QS_BUILDERS = {"using", "select_related", "prefetch_related", "only", "defer", "order_by", "distinct",
                "select_for_update", "reverse", "alias"}
# they SELECT the row first, then insert or update it: a read and a write (a queryset .delete() stays a write)
_READ_THEN_WRITE = {"get_or_create", "update_or_create"}
ORM_WRITE = {"create", "update", "save", "delete", "bulk_create", "bulk_update",
             "get_or_create", "update_or_create", "insert", "add", "set", "remove"}

# receivers where a bare .save()/.delete() is NOT a DB write — cache, session, file/blob storage.
# Excluding these stops `cache.delete(key)` etc. from being mislabeled a table write (`<instance>`).
NON_ORM_RECEIVERS = {"cache", "caches", "session", "storage", "default_storage", "fs"}

# class-name suffixes that are NOT ORM tables (a `serializer.save()` writes to its Meta.model, not a
# table named "FooSerializer"). We resolve these to Meta.model when known, else fall back to unknown.
NON_MODEL_SUFFIXES = ("Serializer", "Form")

# shortcut: explicit list of non-ORM classes, widen when a new library shows up as a table
_NON_ORM_CLASSES = {"Workbook", "Document", "Presentation", "Image", "ZipFile", "BytesIO", "StringIO", "DataFrame", "Path"}

# Django cache ops — surfaced as the E7 cache lens (read vs mutate/invalidate), not DB writes.
CACHE_READ = {"get", "get_many", "has_key", "keys", "ttl"}
CACHE_WRITE = {"set", "set_many", "add", "delete", "delete_many", "clear",
               "incr", "decr", "touch", "get_or_set"}

# sensitive attribute names for the PII edge
SENSITIVE = {"email", "phone", "mobile", "password", "ssn", "aadhaar", "aadhar",
             "pan", "card", "card_number", "address", "dob", "date_of_birth",
             "contact", "contact_number", "user_email", "billing_email"}

# a one-time code is a secret, not personal data: sending it by SMS/mail is its job, returning it to the caller
# defeats the check. So it only counts at a response sink.
SECRET_KEYS = {"otp", "otp_code", "one_time_password"}

# taint sinks (feature #9): where a tainted value "leaves". Egress to a third party / log / client.
LOG_ROOTS = {"logger", "logging", "log", "LOG", "logfire"}
LOG_METHODS = {"debug", "info", "warning", "warn", "error", "exception", "critical"}
RESPONSE_CALLS = {"Response", "JsonResponse", "HttpResponse", "HttpResponseBadRequest"}
# calls we propagate taint *through* (they serialize/wrap, they don't sanitize)
TAINT_WRAPPERS = {"dumps", "dump", "str", "format", "dict", "list", "tuple", "join"}

VERIFIED, POTENTIAL, UNKNOWN, NA = "✓", "⚠", "?", "n/a"


# ---- fact model ----------------------------------------------------------------------

@dataclass
class Edge:
    status: str                       # ✓ / ⚠ / ? / n/a
    items: list = field(default_factory=list)   # human-readable resolved facts
    note: str = ""


@dataclass
class Endpoint:
    route: str
    handler: str
    file: str = ""
    line: int = 0
    methods: list = field(default_factory=list)
    e1_route_handler: Edge = None
    e2_auth: Edge = None
    e3_db_tables: Edge = None
    e4_external: Edge = None
    e5_async: Edge = None
    e6_pii: Edge = None
    e7_cache: Edge = None
    tables: dict = field(default_factory=dict)   # model -> {"table": name, "explicit": bool}
    follow_depth: int = 0     # deepest fact-bearing hop the adaptive follow actually reached
    follow_stop: str = ""     # why it stopped: 'dried_out' (complete) / 'ceiling' / 'budget' (⚠ maybe more)
    kind: str = "http"        # what triggers it: http | task (celery) | command (manage.py) | signal (Django)
    writes_cols: list = field(default_factory=list)   # [{model, cols (list|None=unknown), loc}] per ORM write
    # "Model:write via task t": what the repo tasks it enqueues write. Not a fact of its own (labels don't count a
    # Celery task, D12), but an open endpoint that starts one is as exposed as one that writes (severity only)
    task_writes: list = field(default_factory=list)
    money_word: str = ""      # the repo config's money word in its route (a job's: route + handler), severity only

    @classmethod
    def from_dict(cls, d):
        d = dict(d)
        for k in ("e1_route_handler", "e2_auth", "e3_db_tables", "e4_external", "e5_async", "e6_pii", "e7_cache"):
            if isinstance(d.get(k), dict):
                d[k] = Edge(**d[k])
        return cls(**d)


# ---- repo config -----------------------------------------------------------------------

CONFIG_PATH = ".lenscheck/config.json"   # "/" works as a path on Windows too, and reads the same in messages
AUTH_KINDS = ("login", "app-key")
CONFIG_LOGIN = "login per your config"       # the note on an endpoint whose login only the config vouches for
CONFIG_SKIPPED = "its code is in a file your config skips: "   # + the file (ignore_paths)
CONFIG_LISTS = ("pii_fields", "money_words")  # names that only add: more personal data, more money paths
CONFIG_KEYS = ("auth", *CONFIG_LISTS, "ignore_paths")


def load_config(root):
    """The repo's `.lenscheck/config.json`: what the engine cannot always tell from the code. `auth` says what its own
    auth classes and decorators are (`{"ApiKeyPermission": "app-key", "staff_only": "login"}`), `pii_fields` names
    its personal-data fields (`["roll_number"]`), `money_words` the route words of its money paths (`["wallet"]`),
    `ignore_paths` the files it must not read (globs from the repo root, `["legacy/*", "* copy.py"]`): they are listed
    as skipped wherever a result is shown, never dropped silently.
    A missing file is {}; an unreadable or invalid one is {} with a warning, so a broken config never lowers a finding.
    `auth` is read here for Django/DRF and in frameworks.py for Flask/FastAPI decorators and dependencies."""
    root = os.path.realpath(root)
    path = os.path.realpath(os.path.join(root, CONFIG_PATH))
    if not path.startswith(root + os.sep):         # symlinked out of the repo: not the repo's own config
        print(f"warning: {CONFIG_PATH} ignored: it points outside the repository", file=sys.stderr)
        return {}
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
        out = check_config(cfg)
        unknown = sorted(set(cfg) - set(CONFIG_KEYS))
        if unknown:
            print(f"warning: {CONFIG_PATH}: ignoring unknown keys {unknown}", file=sys.stderr)
    except (OSError, ValueError) as e:
        print(f"warning: {CONFIG_PATH} ignored: {e}", file=sys.stderr)
        return {}
    return out


def check_config(cfg):
    """A parsed config as the engine reads it, or ValueError saying what is wrong (shared with the dashboard, which
    proposes a config only when this accepts it). Unknown keys are left to the caller."""
    if not isinstance(cfg, dict):
        raise ValueError("it must be a JSON object")
    auth = cfg.get("auth", {})
    if not isinstance(auth, dict) or any(not isinstance(k, str) or v not in AUTH_KINDS for k, v in auth.items()):
        raise ValueError('"auth" must map a class or decorator name to "login" or "app-key"')
    for key in CONFIG_LISTS:
        names = cfg.get(key, [])
        if not isinstance(names, list) or not all(isinstance(n, str) and n.strip() for n in names):
            raise ValueError(f'"{key}" must be a list of names')
    ignore = cfg.get("ignore_paths", [])
    if not isinstance(ignore, list) or not all(isinstance(n, str) and n.strip().strip("/") for n in ignore):
        raise ValueError('"ignore_paths" must be a list of file or folder paths')
    return {"auth": dict(auth), "pii_fields": [n.strip() for n in cfg.get("pii_fields", [])],
            "money_words": [n.strip().lower() for n in cfg.get("money_words", [])],
            "ignore_paths": [n.strip().replace("\\", "/").removeprefix("./").strip("/") for n in ignore]}


def _config_auth(index, name):
    """What the repo config says class/decorator `name` is ("login" | "app-key"), else None."""
    return (getattr(index, "config", None) or {}).get("auth", {}).get(name) if index is not None else None


# ---- repo index ----------------------------------------------------------------------

class _ByName(dict):
    """name -> [(node, file, ...)]: while an endpoint is recorded, reading an entry records the files it came from."""
    __slots__ = ("index",)

    def __getitem__(self, key):
        value = dict.__getitem__(self, key)
        self.index._touch_entries(value)
        return value

    def get(self, key, default=None):
        value = dict.get(self, key, default)
        if value is not default:
            self.index._touch_entries(value)
        return value

    def items(self):
        for v in dict.values(self):
            self.index._touch_entries(v)
        return dict.items(self)

    def values(self):
        for v in dict.values(self):
            self.index._touch_entries(v)
        return dict.values(self)


class _ByFile(dict):
    """file -> {...}: reading a file's entry records that file."""
    __slots__ = ("index",)

    def __getitem__(self, key):
        self.index._touch(key)
        return dict.__getitem__(self, key)

    def get(self, key, default=None):
        self.index._touch(key)
        return dict.get(self, key, default)


_ENDPOINT_MEMOS = ("_prop_defs", "_attr_models", "_rel_fields", "_col_maps", "_repo_mod_memo",
                   "_tops", "_imported_memo", "_instance_const_memo", "_model_map_memo", "_is_model_memo",
                   "_class_bindings_memo", "_ret_cls_memo", "_ret_memo", "_ret_tuple_memo", "_known_models",
                   "_http_lib_memo", "_key_check_memo", "_self_attr_memo", "_impl_memo")

_ENGINE_SHA1 = None


def _engine_sha1():
    global _ENGINE_SHA1
    if _ENGINE_SHA1 is None:
        h = hashlib.sha1()
        here = os.path.dirname(__file__)
        for fn in ("analyzer.py", "frameworks.py"):
            with open(os.path.join(here, fn), "rb") as f:
                h.update(f.read())
        _ENGINE_SHA1 = h.hexdigest()
    return _ENGINE_SHA1


class RepoIndex:
    """Parse every .py once; index class + function defs by name, and url path() calls."""

    def __init__(self, root: str, config=None, record=False):
        self.record = record
        self._frame = None
        self.cache_id = None                       # the checkout a reuse snapshot belongs to (else the root)
        self.reuse = None
        self.reuse_out = {}
        self.reused = 0
        self.root = root
        self._real_root = os.path.realpath(root)
        self.source_roots = self._discover_source_roots()
        # a PR review passes the base's config, so a PR cannot change the rules it is checked by
        self.config = load_config(root) if config is None else config
        # personal data: the built-in names plus the config's `pii_fields` (read by every FactCollector)
        extra = tuple(self.config.get("pii_fields", ()))
        self.sensitive = SENSITIVE | set(extra)
        self.sql_pii_cols = _SQL_PII_COLS + tuple(n.lower() for n in extra)
        self.sql_pii_re = re.compile(r"\b(" + "|".join(map(re.escape, self.sql_pii_cols)) + r")\b", re.I) \
            if extra else _SQL_PII_RE
        self.classes: dict[str, list] = {}     # name -> [(node, file)]
        self.funcs: dict[str, list] = {}       # name -> [(node, file, toplevel)]
        self.url_files: list[str] = []
        self.skipped: list[str] = []          # files this Python could not parse (relative): never read, so said
        self.ignored: set = set()             # files the config's `ignore_paths` keeps out (relative): also said
        self.recovered: set = set()           # files read only once their `type X = ...` aliases were blanked
        self.overloaded = False                # some `typing.overload` stub was indexed (see _visible)
        self.drf_present = False               # REST_FRAMEWORK settings seen
        self.drf_unreadable = False            # REST_FRAMEWORK built at runtime (`= get_drf_settings(...)`): default unknown
        self.default_permissions = None        # DEFAULT_PERMISSION_CLASSES (list) or None
        self.login_middleware = None           # Django's LoginRequiredMiddleware: "always", or the `if` it sits under
        self.module_consts: dict[str, dict] = {}   # file -> {NAME: folded string}
        self.global_consts: dict[str, str] = {}    # repo-wide URL constants (unambiguous only)
        self.class_models: dict[str, str] = {}     # Serializer/Form/etc. name -> its Meta.model table
        self.perm_consts: dict[str, list] = {}     # PERMISSION_CONSTANT -> [class names] (unambiguous)
        self.model_tables: dict[str, str] = {}     # Model -> explicit Meta.db_table (SQL table name)
        self.model_managers: dict[str, str] = {}   # Model -> its custom Manager class (from `objects = X()`)
        self.named_managers: dict[str, set] = {}   # Model -> other names it assigns a manager to (`active = X()`)
        self.module_imports: dict[str, dict] = {}  # file -> {alias: stem} for relative module imports
        self.far_imports: dict[str, dict] = {}     # file -> {alias: module file} found by dotted suffix (extended walk)
        self.uses_es = False                       # some file imports an Elasticsearch / OpenSearch client library
        self.py_names: set = set()                 # every directory and module name in the repo
        self._mod_parts: dict = {}                 # last name -> [dotted parts of a repo module or package]
        self._pkg_dirs: set = set()                # dotted parts of every package (a dir with __init__.py)
        self.import_aliases: dict[str, dict] = {}  # file -> {asname: name} from `from x import Name as Alias`
        self.from_imports: dict[str, dict] = {}    # file -> {local name: [(module, name, level)]} from `from m import n`
        self.signal_connects: list = []            # (handler, signal, sender) from `post_save.connect(h, sender=M)`
        self.instance_consts: dict[str, list] = {}  # NAME -> [(Call, file)] for a module-level `NAME = Cls(...)`
        self.model_maps: dict[str, list] = {}       # NAME -> [(models tuple, file)] for `NAME = {k: Model, …}`
        if record:
            for name in ("classes", "funcs", "instance_consts", "model_maps"):
                m = _ByName()
                m.index = self
                setattr(self, name, m)
            for name in ("module_consts", "module_imports", "import_aliases", "from_imports"):
                m = _ByFile()
                m.index = self
                setattr(self, name, m)
        self._sources: dict[str, str] = {}          # path -> text, and path -> module tree: every pass reads and
        self._trees: dict[str, ast.Module] = {}     # parses a file once per run
        self._build()

    def _inside_repo(self, path: str) -> bool:
        try:
            return os.path.commonpath([self._real_root, os.path.realpath(path)]) == self._real_root
        except (OSError, ValueError):
            return False

    def _discover_source_roots(self) -> list[str]:
        """Return ordered directories inside `self.root` to resolve absolute imports against:
        the repo root itself, `src/` if present, and any setuptools `where` / `package-dir`
        directories declared in `pyproject.toml` that stay inside the repo."""
        roots = [self.root]
        seen = {self._real_root}

        def _add(rel: str) -> None:
            if not isinstance(rel, str) or not rel.strip():
                return
            cand = os.path.normpath(os.path.join(self.root, rel))
            if not self._inside_repo(cand):
                return
            real_cand = os.path.realpath(cand)
            if real_cand not in seen and os.path.isdir(cand):
                seen.add(real_cand)
                roots.append(cand)

        _add("src")
        pyproject = os.path.join(self.root, "pyproject.toml")
        if os.path.isfile(pyproject) and self._inside_repo(pyproject):
            try:
                with open(pyproject, encoding="utf-8") as fh:
                    for directory in setuptools_source_dirs(fh.read()):
                        _add(directory)
            except (OSError, UnicodeError):
                pass
        return roots

    def _resolve_abs_module(self, module: str | None, name: str) -> str | None:
        if not module:
            return None
        parts = module.split(".")
        for src_root in self.source_roots:
            f = os.path.join(src_root, *parts, name + ".py")
            if os.path.isfile(f) and self._inside_repo(f):
                return f
        return None

    def _touch(self, file):
        if self._frame is not None and file:
            self._frame.add(file)

    def _touch_entries(self, entries):
        if self._frame is not None:
            for e in entries or ():
                if isinstance(e, tuple) and len(e) > 1 and isinstance(e[1], str):
                    self._frame.add(e[1])

    def begin(self, *files):
        """Start recording one endpoint: the memos of other endpoints are dropped so every lookup is redone, and seen."""
        if not self.record or self._frame is not None:
            return False
        for k in _ENDPOINT_MEMOS:
            self.__dict__.pop(k, None)
        self._frame = set()
        for f in files:
            self._touch(f)
        return True

    def end(self, ep):
        if not self.record or self._frame is None:
            return
        files = self._frame | ({ep.file} if ep.file else set())
        self._frame = None
        ep.lc_deps = sorted({_rel(self, f) if os.path.isabs(f) else f for f in files})

    def _fingerprint_facts(self):
        if "_fp_facts" in self.__dict__:
            return self._fp_facts
        self._fp_facts = self._fingerprint_facts_now()
        return self._fp_facts

    def _fingerprint_facts_now(self):
        def rel(p):
            return _rel(self, p) if isinstance(p, str) and os.path.isabs(p) else p

        def entries(m):
            return {n: sorted({rel(e[1]) for e in v}) for n, v in dict.items(m)}

        def scan(k):
            v = self.__dict__.get(k)
            if v is None:
                return None
            if k == "_router_auth_map":
                return {f"{rel(f)}|{recv}": val for (f, recv), val in v.items()}
            return {str(a): str(b) for a, b in v.items()}

        # build the repo-wide lazy tables now so the fingerprint is the same before and after analysis
        old, self._frame = self._frame, None
        try:
            _annotated_aliases(self)
            from lenscheck.engine import frameworks as F
            F._router_auth(self)
            F._dep_aliases(self)
        finally:
            self._frame = old

        facts = {
            "py": sys.version_info[:2],
            "engine": _engine_sha1(),
            "config": self.config,
            "classes": entries(self.classes),
            "funcs": entries(self.funcs),
            "instance_consts": entries(self.instance_consts),
            "model_maps": entries(self.model_maps),
            "global_consts": self.global_consts,
            "perm_consts": self.perm_consts,       # in order: the auth note lists the classes as written
            "default_permissions": self.default_permissions,
            "drf_present": self.drf_present,
            "drf_unreadable": self.drf_unreadable,
            "login_middleware": self.login_middleware,
            "uses_es": self.uses_es,
            "recovered": sorted(rel(p) for p in self.recovered),
            "overloaded": self.overloaded,
            "far_imports": {rel(f): {a: rel(p) for a, p in sorted(d.items())}
                            for f, d in sorted(self.far_imports.items())},
            "mod_parts": {k: [list(t) for t in v] for k, v in self._mod_parts.items()},
            "pkg_dirs": sorted([list(t) for t in self._pkg_dirs]),
            "py_names": sorted(self.py_names),
            "source_roots": [rel(p) for p in self.source_roots],   # a pyproject change moves where imports resolve
            "signal_connects": [list(x) for x in self.signal_connects],
            "url_files": [rel(p) for p in self.url_files],
            "class_models": self.class_models,
            "model_tables": self.model_tables,
            "model_managers": self.model_managers,
            "named_managers": {k: sorted(v) for k, v in self.named_managers.items()},
            "scans": {k: scan(k) for k in ("_router_auth_map", "_dep_alias_map", "_annotated_alias_map")},
            "reverse_rels": (self.reverse_relation("", ""),
                             sorted(f"{t}|{n}|{s}|{k}" for (t, n), (s, k) in self._reverse_rels.items()))[1],
        }
        return facts

    def fingerprint(self) -> str:
        if "_fp" not in self.__dict__:      # once per run: the lazy repo-wide maps are built on the first call
            self._fp = hashlib.sha256(json.dumps(self._fingerprint_facts(), sort_keys=True, default=str)
                                      .encode("utf-8")).hexdigest()
        return self._fp

    def source(self, path):
        if path not in self._sources:
            with open(path, encoding="utf-8") as f:
                self._sources[path] = f.read()
        return self._sources[path]

    def tree(self, path):
        """The file's module tree, shared by every pass of this run: read it, never change it."""
        if path not in self._trees:
            self._trees[path] = parse_source(self.source(path))
        return self._trees[path]

    def _iter_py(self):
        # sorted traversal (dirs + files) so the index is filesystem-order-independent: on a same-name
        # helper/class collision `_pick` breaks proximity ties on the first-indexed candidate, so an
        # unsorted os.walk would resolve the name differently across machines/CI checkouts.
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
            for fn in sorted(filenames):
                if fn.endswith(".py"):
                    path = os.path.join(dirpath, fn)
                    if self._ignore(path):
                        continue
                    yield path

    def _ignore(self, path):
        """True when the config's `ignore_paths` names this file, itself or a folder above it."""
        pats = self.config.get("ignore_paths")
        if not pats:
            return False
        rel = _rel(self, path).replace(os.sep, "/")
        if any(fnmatch.fnmatchcase(rel, p) or fnmatch.fnmatchcase(rel, p + "/*") for p in pats):
            self.ignored.add(rel)
            return True
        return False

    def _build(self):
        seen, ambiguous = {}, set()        # for the repo-wide string-constant table
        pseen, pamb = {}, set()            # for the repo-wide permission-list constant table
        by_stem, pending = {}, []          # absolute module imports the repo root alone can't place
        for path in self._iter_py():
            parts = os.path.relpath(path, self.root)[:-3].split(os.sep)
            self.py_names.update(parts)
            mod = tuple(parts[:-1]) if parts[-1] == "__init__" else tuple(parts)
            if parts[-1] == "__init__":
                self._pkg_dirs.add(mod)
            if mod:
                self._mod_parts.setdefault(mod[-1], []).append(mod)
            by_stem.setdefault(parts[-1], []).append((parts, path))
            try:
                src = self.source(path)
                try:
                    tree = ast.parse(src)
                except SyntaxError:
                    tree = parse_source(src)
                    self.recovered.add(path)
                self._trees[path] = tree
            except (SyntaxError, UnicodeDecodeError, ValueError):
                self.skipped.append(_rel(self, path))
                continue
            if os.path.basename(path) == "urls.py" or os.sep + "urls" + os.sep in path:
                self.url_files.append(path)
            if "settings" in path:
                self._scan_drf(tree)
                self._scan_login_middleware(tree)
            mc = _module_str_consts(tree)              # this module's top-level string constants
            self.module_consts[path] = mc
            for name, val in mc.items():               # merge into the repo-wide table
                if name in seen and seen[name] != val:
                    ambiguous.add(name)                # same name, different value across files → drop
                seen[name] = val
            for name, lst in _module_perm_consts(tree).items():   # permission-list constants
                if name in pseen and pseen[name] != lst:
                    pamb.add(name)
                pseen[name] = lst
            self._index_defs(tree, path)
            for n in tree.body:                        # config singletons: `SPEC_X = QueueSpec(model=M, …)`
                if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name) \
                        and _ctor_name(n.value):
                    self.instance_consts.setdefault(n.targets[0].id, []).append((n.value, path))
                if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name) \
                        and isinstance(n.value, ast.Dict) \
                        and all(isinstance(v, ast.Name) for v in n.value.values):
                    self.model_maps.setdefault(n.targets[0].id, []).append(
                        (tuple(v.id for v in n.value.values), path))
            # collect relative module imports: `from . import rows` / `from .rows import fn`
            # so `rows.fn()` typed calls can be resolved as module-level functions in rows.py
            file_dir = os.path.dirname(path)
            mod_imports, aliases, from_imps = {}, {}, {}
            # `ast.walk`, not `iter_child_nodes`: the import can be *function-local* (a view that does
            # `from . import interactions` inside its `get()` to dodge a cycle), and that method-body
            # import is exactly the one whose `interactions.build_response(...)` we need to follow.
            for node in ast.walk(tree):
                sig = _signal_connect(node)                 # `post_save.connect(handler, sender=Order)`
                if sig:
                    self.signal_connects.append(sig)
                    continue
                if isinstance(node, ast.Import) and any(x.name.split(".")[0] in _ES_LIBS for x in node.names) or \
                        isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] in _ES_LIBS:
                    self.uses_es = True
                if not isinstance(node, ast.ImportFrom):
                    continue
                for a in node.names:
                    from_imps.setdefault(a.asname or a.name, []).append((node.module or "", a.name, node.level))
                # `from .views import KeyedAPIView as APIView` — a base named `APIView` is really the repo class
                aliases.update({a.asname: a.name for a in node.names if a.asname})
                if not node.level:
                    # `from pkg.sub import mod` — a repo module imported absolutely; `mod.fn()` follows like a
                    # relative one. Checked against repo root plus src/ and setuptools source roots inside the repo.
                    for alias in node.names:
                        f = self._resolve_abs_module(node.module, alias.name)
                        if f:
                            mod_imports[alias.asname or alias.name] = f
                        elif node.module:
                            pending.append((path, alias.asname or alias.name, node.module.split(".") + [alias.name]))
                    continue
                if node.module is None:
                    # `from . import rows, tiles` — each alias IS the module stem
                    for alias in node.names:
                        stem = alias.asname or alias.name
                        mod_imports[stem] = os.path.join(file_dir, alias.name + ".py")
                # `from .rows import list_entities` — module is the stem, names are members (not modules)
                # we don't need to handle that: it imports names, not the module itself
            if mod_imports:
                self.module_imports[path] = mod_imports
            if aliases:
                self.import_aliases[path] = aliases
            if from_imps:
                self.from_imports[path] = from_imps
        self.global_consts = {n: v for n, v in seen.items() if n not in ambiguous}
        self.perm_consts = {n: v for n, v in pseen.items() if n not in pamb}
        # `from shop.helpers import cache` when the code lives under backend/apps/: the one
        # repo module whose path ends with that dotted name. shortcut: suffix match, not sys.path; ambiguous → none
        for path, local, want in pending:
            hits = [p for parts, p in by_stem.get(want[-1], ()) if parts[-len(want):] == want]
            if len(hits) == 1 and local not in self.module_imports.get(path, {}):
                self.far_imports.setdefault(path, {})[local] = hits[0]

    def _index_defs(self, node, path, toplevel=True):
        """Index ClassDefs and FunctionDefs, recursing through the module, class bodies, and
        control-flow (if/try/with) — but NOT into function bodies. Handlers and the helpers we
        follow are module-level or class methods, never nested inside a function, so pruning
        function bodies (the bulk of the AST) skips ~all the cost with no loss.

        Each `self.funcs` entry carries a `toplevel` flag (module-level def vs class method). Both
        kinds are indexed — a classmethod can be a view (`path(..., Helper.search)` resolves by
        name) — but the *bare-call follow* path filters to toplevel only: a bare `foo()` never
        resolves to a class method in Python (needs `self.`/`Cls.`), so a same-named method must
        not shadow the real module helper (e.g. `Helper.load()` -> module `load()` was resolving
        back to itself and losing the module read)."""
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                self.classes.setdefault(child.name, []).append((child, path))
                m = _class_meta_model(child)                  # DRF/Django `class Meta: model = X`
                if m:
                    self.class_models[child.name] = m
                t = _class_db_table(child) or _class_tablename(child)   # Django Meta.db_table / SQLAlchemy __tablename__
                if t:
                    self.model_tables[child.name] = t
                mgr = _class_manager(child)                   # `objects = OrderManager()` → custom manager
                if mgr:
                    self.model_managers[child.name] = mgr
                named = _class_named_managers(child)          # `active = ActiveManager()` → `Topic.active.filter()`
                if named:
                    self.named_managers.setdefault(child.name, set()).update(named)
                self._index_defs(child, path, toplevel=False)  # methods live under the class, not the module
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if "overload" in _deco_names(child):     # a typing.overload stub has no body: the real def follows
                    child.lc_overload = self.overloaded = True
                self.funcs.setdefault(child.name, []).append((child, path, toplevel))
                # prune: a function body holds no module-level handlers/helpers to index
            else:
                self._index_defs(child, path, toplevel=toplevel)   # if/try/with/… wrap defs, same level

    def consts_for(self, file: str) -> dict:
        """String constants visible in `file`: the repo-wide table, with this module's own on top."""
        self._touch(file)
        return {**self.global_consts, **self.module_consts.get(file, {})}

    def table_for(self, model: str):
        """(table, explicit) for a model: its declared `Meta.db_table` if present (explicit=True),
        else Django's default `{app_label}_{model_lower}` from where the class lives (explicit=False),
        or (None, False) if the model isn't in the repo."""
        if model in self.model_tables:
            return self.model_tables[model], True
        defs = self.classes.get(model)
        if defs:
            app = _app_label(defs[0][1])
            if app:
                return f"{app}_{model.lower()}", False
        return None, False

    def reverse_relation(self, model, accessor):
        """(source model, kind) for a reverse accessor on `model`: `Credential.user = FK(User,
        related_name="credentials")` makes `user.credentials` a manager of Credential; without a `related_name`
        a ForeignKey/ManyToMany gives `<source lower>_set` and a OneToOne gives `<source lower>`.
        kind is "fk", "m2m" or "o2o"."""
        rev = self.__dict__.get("_reverse_rels")
        if rev is None:
            rev = self.__dict__["_reverse_rels"] = {}
            kinds = {"ForeignKey": "fk", "OneToOneField": "o2o", "ManyToManyField": "m2m"}
            # a repo-wide table (in the fingerprint), so building it records no files for the endpoint asking
            for src, defs in dict.items(self.classes):
                for node, _path in defs[:1]:
                    for st in getattr(node, "body", []):
                        if not (isinstance(st, ast.Assign) and isinstance(st.value, ast.Call) and st.value.args):
                            continue
                        kind = kinds.get(_dotted(st.value.func).split(".")[-1])
                        target = _class_ref(st.value.args[0]) if kind else None
                        if not target:
                            continue
                        target = src if target == "self" else target
                        name = next((k.value.value for k in st.value.keywords if k.arg == "related_name"
                                     and isinstance(k.value, ast.Constant) and isinstance(k.value.value, str)), None)
                        if name is None:
                            name = src.lower() if kind == "o2o" else f"{src.lower()}_set"
                        rev.setdefault((target, name), (src, kind))   # related_name="+" registers a name nothing can match
        return rev.get((model, accessor))

    def property_def(self, cls_name, attr):
        """The `@property` / `@cached_property` def `attr` on repo class `cls_name` (own or inherited), else None."""
        cache = self.__dict__.setdefault("_prop_defs", {})
        key = (cls_name, attr)
        if key not in cache:
            fn = _inherited_methods(self, cls_name).get(attr)
            cache[key] = fn if fn is not None and _deco_names(fn) & {"property", "cached_property"} else None
        return cache[key]

    def class_attr_models(self, cls_name):
        """{attr: model} for class-body annotations of a repo class (`profile: Profile`): a request or
        context class that declares which models hang off it."""
        cache = self.__dict__.setdefault("_attr_models", {})
        if cls_name not in cache:
            out = {}
            node, _ = self.find_class(cls_name)
            for st in getattr(node, "body", []):
                if isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name):
                    am = _anno_model(st.annotation)
                    if am and _is_model(self, am):
                        out[st.target.id] = am
            cache[cls_name] = out
        return cache[cls_name]

    def model_field(self, model, field):
        """(kind, target, through) for a relation field declared on a repo model: kind "fk"
        (ForeignKey / OneToOneField) or "m2m" (ManyToManyField), target = the related class name
        ("self" resolved to `model`), through = an explicit M2M `through=` model or None. None when
        `field` isn't a relation field this can read."""
        return self.relation_fields(model).get(field)

    def relation_fields(self, model):
        """{field: (kind, target, through)} for the relation fields declared on `model` (see model_field)."""
        cache = self.__dict__.setdefault("_rel_fields", {})
        if model not in cache:
            out = {}
            for node, _path in (self.classes.get(model) or [])[:1]:
                for st in getattr(node, "body", []):
                    if not (isinstance(st, ast.Assign) and len(st.targets) == 1
                            and isinstance(st.targets[0], ast.Name) and isinstance(st.value, ast.Call)):
                        continue
                    kind = {"ForeignKey": "fk", "OneToOneField": "fk", "ManyToManyField": "m2m"}.get(
                        _dotted(st.value.func).split(".")[-1])
                    if not kind or not st.value.args:
                        continue
                    tgt = _class_ref(st.value.args[0])
                    thr = next((_class_ref(k.value) for k in st.value.keywords if k.arg == "through"), None)
                    if tgt:
                        out[st.targets[0].id] = (kind, model if tgt == "self" else tgt, thr)
            cache[model] = out
        return cache[model]

    def column_map(self, model):
        """{field: column} for the model's declared fields: an explicit `db_column`, `{fk}_id` for a
        ForeignKey/OneToOneField, else the field name."""
        cache = self.__dict__.setdefault("_col_maps", {})
        if model not in cache:
            out = {}
            for node, _path in (self.classes.get(model) or [])[:1]:
                for st in getattr(node, "body", []):
                    if not (isinstance(st, ast.Assign) and len(st.targets) == 1
                            and isinstance(st.targets[0], ast.Name) and isinstance(st.value, ast.Call)):
                        continue
                    fname = _dotted(st.value.func).split(".")[-1]
                    if not (fname.endswith("Field") or fname in ("ForeignKey", "OneToOneField")):
                        continue
                    name = st.targets[0].id
                    col = next((k.value.value for k in st.value.keywords if k.arg == "db_column"
                                and isinstance(k.value, ast.Constant) and isinstance(k.value.value, str)), None)
                    if col is None:
                        col = f"{name}_id" if fname in ("ForeignKey", "OneToOneField") else name
                    out[name] = col
            cache[model] = out
        return cache[model]

    def _scan_drf(self, tree):
        for n in ast.walk(tree):
            if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "REST_FRAMEWORK" for t in n.targets) \
                    and not isinstance(n.value, ast.Dict):
                self.drf_unreadable = True
            if isinstance(n, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == "REST_FRAMEWORK" for t in n.targets) \
                    and isinstance(n.value, ast.Dict):
                self.drf_present = True
                for k, v in zip(n.value.keys, n.value.values):
                    if _const_str(k) == "DEFAULT_PERMISSION_CLASSES" and isinstance(v, (ast.List, ast.Tuple)):
                        self.default_permissions = [
                            (_const_str(e) or _dotted(e) or "").split(".")[-1] for e in v.elts]

    def _scan_login_middleware(self, tree):
        """Django 5.1's LoginRequiredMiddleware in MIDDLEWARE: "always" when a module-level statement adds it, else
        the `if` it sits under (weblate: `if REQUIRE_LOGIN:`). A conditional one wins: login can't be claimed then."""
        for st in tree.body:
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) or not _adds_login_middleware(st):
                continue
            if isinstance(st, (ast.Assign, ast.AugAssign, ast.AnnAssign, ast.Expr)):
                where = "always"
            elif isinstance(st, ast.If):
                where = ("if " if any(map(_adds_login_middleware, st.body)) else "unless ") + ast.unparse(st.test)
            else:
                where = "under a runtime condition"            # try / for / with
            if self.login_middleware in (None, "always"):
                self.login_middleware = where

    def _visible(self, cands):
        """Defs from a file only the alias fallback could read, and the real def behind `typing.overload` stubs,
        are followed by the extended walk alone: the older walk follows exactly what it did before (the stub), so
        more followable code never pushes its facts out of the budget."""
        if not cands:
            return cands
        stubs = self.overloaded and any(getattr(c[0], "lc_overload", False) for c in cands)
        if _EXT:
            return ([c for c in cands if not getattr(c[0], "lc_overload", False)] or cands) if stubs else cands
        if stubs:
            _ext_would_fire()
        if not self.recovered:
            return cands
        keep = [c for c in cands if c[1] not in self.recovered]
        if len(keep) != len(cands):
            _ext_would_fire()
        return keep

    def is_repo_module(self, module: str) -> bool:
        """Is the dotted `module` this repo's, not a library's? A dotted name must match a repo module or package by
        all of its path (`shop.helpers` ↔ …/shop/helpers.py). A bare top name (`requests`)
        must be importable at the top: a module or package outside any package, or the top of a dotted import that
        matched. sentry's `slack/requests/` package does not make `requests` a repo module."""
        memo = self.__dict__.setdefault("_repo_mod_memo", {})
        if module not in memo:
            segs = tuple(module.split("."))
            if len(segs) > 1:
                memo[module] = any(m[-len(segs):] == segs for m in self._mod_parts.get(segs[-1], ()))
            else:
                memo[module] = segs[0] in self._repo_tops()
        return memo[module]

    def _repo_tops(self):
        if "_tops" not in self.__dict__:
            tops = {m[-1] for ms in self._mod_parts.values() for m in ms if m[:-1] not in self._pkg_dirs}
            for imps in self.from_imports.values():
                for lst in imps.values():
                    for module, _o, level in lst:
                        if not level and "." in module and self.is_repo_module(module):
                            tops.add(module.split(".")[0])
            self._tops = tops
        return self._tops

    def find_class(self, name: str, near: str = ""):
        node, file = _pick(self._visible(self.classes.get(name)), near)
        self._touch(file)
        return node, file

    def is_manager(self, model: str, attr: str, _seen=()) -> bool:
        """Is `Model.<attr>` a manager: `objects`, or a name the model or a repo base class assigns one to
        (`active = ActiveManager()` on an abstract base counts for every subclass)."""
        if attr == "objects" or attr in self.named_managers.get(model, ()):
            return True
        if model in _seen:
            return False
        return any(self.is_manager(_base_id(b), attr, _seen + (model,))
                   for cls, _ in self.classes.get(model, []) for b in cls.bases if _base_id(b))

    def find_func(self, name: str, near: str = "", toplevel_only: bool = False):
        """Resolve a function by name. `toplevel_only=True` (the bare-call follow path) drops class
        methods so a bare `foo()` binds only to a module-level `foo`, never a same-named method."""
        cands = self.funcs.get(name)
        if cands:
            cands = [(n, p) for (n, p, tl) in cands if tl or not toplevel_only]
        node, path = _pick(self._visible(cands), near)
        self._touch(path)
        return node, path

    def find_func_imported(self, name: str, file: str):
        """The module-level `name` that `file` explicitly imports (`from pkg.mod import name [as x]`), when
        exactly one repo def matches that module — else (None, None). `find_func` alone only prefers the
        nearest directory, which picks the wrong one of two same-named functions in sibling modules.
        shortcut: module match is by dotted-path suffix (no sys.path / src-layout resolution), so an
        ambiguous match returns nothing and the caller keeps the nearest-directory pick."""
        if not _EXT and (self.recovered or self.overloaded):   # the older walk sees other defs: never memoized
            res = self._find_func_imported(name, file)
            self._touch(res[1])
            return res
        memo = self.__dict__.setdefault("_imported_memo", {})
        if (name, file) not in memo:
            memo[(name, file)] = self._find_func_imported(name, file)
        res = memo[(name, file)]
        self._touch(res[1])
        return res

    def _find_func_imported(self, name: str, file: str):
        found = []
        for module, orig, level in self.from_imports.get(file, {}).get(name, ()):
            cands = self._visible([(n, p) for (n, p, tl) in self.funcs.get(orig, ()) if tl])
            if level:
                parts = os.path.relpath(file, self.root)[:-3].split(os.sep)[:-1]
                parts = parts[: len(parts) - (level - 1)] if level > 1 else parts
                module = ".".join(parts + ([module] if module else []))
            want = module.split(".") if module else []
            for n, p in cands:
                have = os.path.relpath(p, self.root)[:-3].split(os.sep)
                if have[-1] == "__init__":
                    have = have[:-1]
                if want and have[len(have) - len(want):] == want:
                    found.append((n, p))
        return found[0] if len(set(p for _n, p in found)) == 1 else (None, None)

    def imports_for(self, path: str) -> dict:
        """Return {alias: module_file} for relative module imports in `path` (e.g. `from . import rows`).
        Used to resolve `module.fn()` typed calls where the callee is a sibling module, not a class."""
        self._touch(path)
        return self.module_imports.get(path, {})

    def instance_const(self, name: str, near: str = ""):
        """(Cls, {field: model}) of a module-level `NAME = Cls(...)` config object, else None."""
        call, cfile = _pick(self.instance_consts.get(name), near)
        self._touch(cfile)
        if call is None:
            return None
        memo = self.__dict__.setdefault("_instance_const_memo", {})
        if id(call) not in memo:
            memo[id(call)] = _ctor_binding(self, call)
        return memo[id(call)]

    def model_map(self, name: str, near: str = ""):
        """The repo models a module-level `NAME = {…}` config maps to, sorted; () when none."""
        entries = self.model_maps.get(name)
        names, mfile = _pick(entries, near)
        self._touch(mfile)
        memo = self.__dict__.setdefault("_model_map_memo", {})
        key = (name, near)
        if key not in memo:
            memo[key] = tuple(sorted({n for n in names if _is_model(self, n)})) if names else ()
        return memo[key]


def _pick(candidates, near: str):
    """Disambiguate a name collision by preferring the def defined nearest `near`."""
    if not candidates:
        return (None, None)
    if len(candidates) == 1 or not near:
        return candidates[0]
    near_parts = near.split(os.sep)

    def common(path):
        p = path.split(os.sep)
        n = 0
        for a, b in zip(near_parts, p):
            if a != b:
                break
            n += 1
        return n
    return max(candidates, key=lambda c: common(c[1]))


# ---- url parsing ---------------------------------------------------------------------

def _const_str(node) -> Optional[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _resolve_route(node, str_consts: dict) -> str:
    """Handle plain strings and f-strings like f'{prefix}/submit'."""
    s = _const_str(node)
    if s is not None:
        return s
    if isinstance(node, ast.JoinedStr):
        out = []
        for part in node.values:
            if isinstance(part, ast.Constant):
                out.append(str(part.value))
            elif isinstance(part, ast.FormattedValue) and isinstance(part.value, ast.Name):
                out.append(str_consts.get(part.value.id, "{" + part.value.id + "}"))
            else:
                out.append("{?}")
        return "".join(out)
    return "?"


LIBRARY_VIEW = "<library>"     # `near` for a view a library module defines: never looked up by name in the repo


def _view_home(index, urls_path, view):
    """Where a URL's handler is defined, from how the urls file names it: `views.translate` → the file `views` is
    imported from, so a same-named Celery task elsewhere is not picked; a library module (`admin.site.urls`,
    `allauth_mfa_views.authenticate`) → LIBRARY_VIEW; a bare name → the urls file (nearest def), as before."""
    base = view.func.value if isinstance(view, ast.Call) and isinstance(view.func, ast.Attribute) \
        and view.func.attr == "as_view" else view
    root = base
    while isinstance(root, ast.Attribute):
        root = root.value
    if base is root or not isinstance(root, ast.Name):
        return urls_path
    home = index.imports_for(urls_path).get(root.id) or index.far_imports.get(urls_path, {}).get(root.id)
    if home:
        return home
    src = index.from_imports.get(urls_path, {}).get(root.id)
    if src and all(not lvl and mod and not index.is_repo_module(mod) for mod, _o, lvl in src):
        return LIBRARY_VIEW
    return urls_path


def _handler_name(node) -> Optional[str]:
    """From `X.as_view()` or `mod.Cls.as_view()` or bare `view` return the class/func name."""
    if isinstance(node, ast.Call):
        f = node.func
        if isinstance(f, ast.Attribute) and f.attr == "as_view":
            base = f.value
            if isinstance(base, ast.Attribute):
                return base.attr
            if isinstance(base, ast.Name):
                return base.id
    if isinstance(node, ast.Name):          # bare function view
        return node.id
    if isinstance(node, ast.Attribute):     # mod.view
        return node.attr
    return None


_TYPE_ALIAS = re.compile(r"^([ \t]*)type[ \t]+[A-Za-z_]\w*(\[[^\]\n]*\])?[ \t]*=.*$", re.M)


def parse_source(src):
    """ast.parse, and on a Python older than 3.12 a second try with PEP 695 `type X = ...` aliases blanked, so the rest
    of a modern file still reads (an alias carries no facts). Raises SyntaxError when it still does not parse."""
    try:
        return ast.parse(src)
    except SyntaxError:
        fixed = _TYPE_ALIAS.sub(lambda m: m.group(1) + "pass", src) if sys.version_info < (3, 12) else src
        if fixed == src:
            raise
        return ast.parse(fixed)


def _unwrap_view(node):
    """`login_required(views.dash)` / `cache_page(60)(View.as_view())` in a URLconf: the view inside, and the wrappers
    (outermost first) to read like decorators on it. `X.as_view()`, `include()` and `getattr(views, name)` (a
    runtime lookup: not seen) are not wrappers."""
    wraps = []
    while isinstance(node, ast.Call) and node.args and not (
            isinstance(node.func, ast.Attribute) and node.func.attr == "as_view") \
            and _dotted(node.func).split(".")[-1] not in ("include", "getattr"):
        wraps.append(node.func)
        node = node.args[0]
    return node, wraps


_URL_FUNCS = {"path", "re_path", "url"}


def _route_return(fn):
    body = [n for n in fn.body if not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant))]
    if len(body) == 1 and isinstance(body[0], ast.Return):
        return body[0].value


def _route_wrapper(index, name):
    """True when repo function `name` just returns `path(route, …)` / `re_path` / `url` with its own first
    parameter as the route (zulip's `rest_path("realm", PATCH=update_realm)`). Memoized."""
    memo = index.__dict__.setdefault("_route_wrapper_memo", {})
    if name not in memo:
        memo[name] = False
        for fn, _f, top in index.funcs.get(name, ()):
            c = _route_return(fn) if top else None
            if not isinstance(c, ast.Call):
                continue
            callee = c.func.id if isinstance(c.func, ast.Name) else getattr(c.func, "attr", "")
            first = fn.args.args[0].arg if fn.args.args else None
            if callee in _URL_FUNCS and c.args and isinstance(c.args[0], ast.Name) and c.args[0].id == first:
                memo[name] = True
    return memo[name]


class _BindUrlArgs(ast.NodeTransformer):
    def __init__(self, fn, call):
        params = [a.arg for a in fn.args.posonlyargs + fn.args.args]
        self.args = dict(zip(reversed(params), reversed(fn.args.defaults)))
        self.args.update((a.arg, v) for a, v in zip(fn.args.kwonlyargs, fn.args.kw_defaults) if v is not None)
        self.args.update(zip(params, call.args))
        self.args.update((kw.arg, kw.value) for kw in call.keywords)

    def visit_Name(self, node):
        return self.args.get(node.id, node)


def _is_url_call(node):
    return isinstance(node, ast.Call) and len(node.args) >= 2 and _dotted(node.func).split(".")[-1] in _URL_FUNCS


def _url_calls(index, path, tree, str_consts):
    """Expand URL helpers at the call site, never counting their templates as routes.
    shortcut: only a single return of a literal list or tuple of path/re_path/url calls."""
    local = {fn.name: fn for fn in tree.body if isinstance(fn, ast.FunctionDef)}
    templates = set()
    for fn in local.values():
        patterns = _route_return(fn)
        if isinstance(patterns, (ast.List, ast.Tuple, ast.ListComp)):
            templates.update(ast.walk(patterns))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or node in templates:
            continue
        yield node
        if not isinstance(node.func, ast.Name) or node.func.id in _URL_FUNCS:
            continue
        fn = local.get(node.func.id) or index.find_func_imported(node.func.id, path)[0]
        patterns = _route_return(fn) if fn else None
        if not isinstance(patterns, (ast.List, ast.Tuple)) or not all(_is_url_call(c) for c in patterns.elts):
            continue
        if any(isinstance(a, ast.Starred) for a in node.args) or any(kw.arg is None for kw in node.keywords):
            continue
        bound = _BindUrlArgs(fn, node).visit(deepcopy(patterns))
        for call in ast.walk(bound):
            if not _is_url_call(call):
                continue
            route = _fold_str(call.args[0], str_consts)
            if route is not None and not _unresolved(route):
                call.args[0] = ast.Constant(value=route)
                yield ast.copy_location(call, node)


def _decorates_patterns(index, name):
    """True when repo function `name(patterns, decorator)` sets each pattern's `.callback = …decorator(…)…`
    (wagtail's `decorate_urlpatterns`). Memoized."""
    memo = index.__dict__.setdefault("_decorates_patterns_memo", {})
    if name not in memo:
        fn, _ = index.find_func(name, toplevel_only=True)
        deco = fn.args.args[1].arg if fn is not None and len(fn.args.args) >= 2 else None
        memo[name] = deco is not None and any(
            isinstance(n, ast.Assign) and any(isinstance(t, ast.Attribute) and t.attr == "callback" for t in n.targets)
            and any(isinstance(c, ast.Call) and isinstance(c.func, ast.Name) and c.func.id == deco for c in ast.walk(n.value))
            for n in ast.walk(fn))
    return memo[name]


def _url_level_wrappers(index, trees):
    """{urls file: [(line, decorator)]} from `urlpatterns = decorate_urlpatterns(urlpatterns, require_admin_access)`:
    the auth decorator wraps every pattern written above that line, and every pattern of a module included there
    (`include(pages_urls)`, recursively). Patterns added after it stay unwrapped (wagtail's `login/`).
    shortcut: module-object includes only (not dotted strings) and no hook-added urls (`hooks.get_hooks`); upgrade
    when a repo needs them."""
    out = {}
    for path, tree in trees.items():
        for st in tree.body:
            v = st.value if isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name) else None
            if not (isinstance(v, ast.Call) and isinstance(v.func, ast.Name) and len(v.args) == 2
                    and isinstance(v.args[0], ast.Name) and v.args[0].id == st.targets[0].id
                    and _deco_auth([v.args[1]], index) and _decorates_patterns(index, v.func.id)):
                continue
            todo, seen = [(path, st.lineno)], set()
            while todo:
                f, line = todo.pop()
                if f in seen or f not in trees:
                    continue
                seen.add(f)
                out.setdefault(f, []).append((line, v.args[1]))
                for c in ast.walk(trees[f]):
                    if isinstance(c, ast.Call) and _dotted(c.func).split(".")[-1] == "include" and c.args \
                            and isinstance(c.args[0], ast.Name) and c.lineno < line:
                        a = c.args[0].id
                        inc = index.imports_for(f).get(a) or index.far_imports.get(f, {}).get(a)
                        if inc:
                            todo.append((inc, float("inf")))
    return out


def parse_endpoints(index: RepoIndex) -> list:
    endpoints = []
    trees = {}
    for path in index.url_files:
        try:
            trees[path] = index.tree(path)
        except Exception:
            continue
    url_wraps = _url_level_wrappers(index, trees)
    for path, tree in trees.items():
        # module-level string consts (for f-string route prefixes)
        str_consts = {}
        for n in tree.body:
            if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
                s = _const_str(n.value)
                if s is not None:
                    str_consts[n.targets[0].id] = s
        for node in _url_calls(index, path, tree, str_consts):
            if isinstance(node, ast.Call) and isinstance(node.func, (ast.Name, ast.Attribute)):
                fname = node.func.id if isinstance(node.func, ast.Name) else node.func.attr
                if fname not in _URL_FUNCS and node.args and _route_wrapper(index, fname):
                    # a project's own route helper: every handler it is given is an endpoint on that route
                    route = _resolve_route(node.args[0], str_consts)
                    for v in list(node.args[1:]) + [k.value for k in node.keywords]:
                        v = v.elts[0] if isinstance(v, (ast.Tuple, ast.List)) and v.elts else v
                        h = _handler_name(v)
                        if h:
                            endpoints.append((route, h, _view_home(index, path, v), ()))
                    continue
                if fname not in _URL_FUNCS or len(node.args) < 2:
                    continue
                route = _resolve_route(node.args[0], str_consts)
                view, wraps = _unwrap_view(node.args[1])
                handler = _handler_name(view)
                outer = [d for line, d in url_wraps.get(path, ()) if node.lineno < line]
                if wraps and handler and not isinstance(view, ast.Call) and index.find_class(handler)[0] is not None:
                    handler = None      # a class handed to a call without .as_view() is a factory's argument, not a view
                if handler:
                    endpoints.append((route, handler, _view_home(index, path, view), tuple(outer + wraps)))
    # dedupe, preserve order; where the view is defined rides along to pick among same-named defs, and the URL-level
    # wrappers (`login_required(view)`) to read like the view's decorators
    seen, out = set(), []
    for r, h, u, w in endpoints:
        if (r, h) not in seen:
            seen.add((r, h))
            out.append((r, h, u, w))
    return out


def _strip_anchors(p):
    """`^api/` / `leads/$` → `api/` / `leads/`. Regex anchors only belong at a pattern's edges, so they must
    go BEFORE pieces are concatenated — else `api/^leads/` turns into a literal `^leads` segment."""
    return (p or "").lstrip("^").rstrip("$")


def _unresolved(p):
    """A route piece `_resolve_route` couldn't fold: the whole thing ("?", e.g. a
    `'{}'.format(settings.URL_PREFIX)` mount) or an f-string placeholder (`{NAME}` / `{?}`). A regex
    quantifier (`{4}`, `{2,3}`) is not one."""
    return p == "?" or bool(re.search(r"\{(?![\d,]+\})[^}]*\}", p or ""))


def full_routes(index: RepoIndex) -> dict:
    """Each URLconf endpoint's FULL route, built by chaining `path(prefix, include('dotted.urls'))` from the
    root down to the leaf. `ep.route` deliberately stays the local leaf pattern — it's an identity key
    across the tool (baselines, runtime joins) — so this is a separate map, used only where a full path
    must match (cross-repo API links). Returns {(leaf_route, handler): [full_route, ...]}: a module
    included under two prefixes yields two. Dotted-string includes only; router / inline-list / tuple
    includes are skipped, and a prefix we can't fold (a settings-driven mount) yields an EMPTY list — in
    both cases the endpoint simply keeps its leaf route."""
    def dotted(p):
        rel = os.path.relpath(p, index.root)[:-3]                      # drop ".py"
        if rel.endswith(os.sep + "__init__"):                          # `urls/` package
            rel = rel[: -len(os.sep + "__init__")]
        return rel.replace(os.sep, ".")
    mods = {p: dotted(p) for p in index.url_files}

    def resolve(mod):
        hits = [p for p, d in mods.items() if d == mod or d.endswith("." + mod)]
        return hits[0] if len(hits) == 1 else None                      # unknown / ambiguous → unresolved

    leaves, parents = {}, {}
    for path in index.url_files:
        try:
            tree = index.tree(path)
        except Exception:
            continue
        str_consts = {}                                                 # mirrors parse_endpoints → keys match
        for n in tree.body:
            if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
                s = _const_str(n.value)
                if s is not None:
                    str_consts[n.targets[0].id] = s
        for node in _url_calls(index, path, tree, str_consts):
            if not (isinstance(node, ast.Call) and isinstance(node.func, (ast.Name, ast.Attribute))):
                continue
            fname = node.func.id if isinstance(node.func, ast.Name) else node.func.attr
            if fname not in _URL_FUNCS or len(node.args) < 2:
                continue
            route, tgt = _resolve_route(node.args[0], str_consts), node.args[1]
            inc = tgt.func if isinstance(tgt, ast.Call) else None
            if inc is not None and (getattr(inc, "id", None) or getattr(inc, "attr", None)) == "include":
                mod = _const_str(tgt.args[0]) if tgt.args else None
                child = resolve(mod) if mod else None
                if child and child != path:
                    parents.setdefault(child, []).append((path, route))
                continue
            handler = _handler_name(tgt)
            if handler:
                leaves.setdefault(path, []).append((route, handler))

    memo = {}

    def prefixes(f, stack=()):
        """Every root→f prefix; None marks a chain with a piece we couldn't fold."""
        if f in memo:
            return memo[f]
        if f in stack:                                                  # include cycle (invalid Django)
            return [None]
        out = [None if (pp is None or _unresolved(p)) else pp + _strip_anchors(p)
               for parent, p in parents.get(f, []) for pp in prefixes(parent, stack + (f,))]
        memo[f] = out or [""]                                           # included by nobody → a root
        return memo[f]

    result, unknown = {}, set()
    for f, items in leaves.items():
        pre = prefixes(f)
        for route, handler in items:
            if None in pre or _unresolved(route):
                unknown.add((route, handler))
                continue
            bucket = result.setdefault((route, handler), [])
            for pp in pre:
                full = pp + _strip_anchors(route)
                if full not in bucket:
                    bucket.append(full)
    # Never claim a full path we can't see: concatenating an unfolded "?" yields a route that matches
    # nothing and silently drops REAL links. No full route → the caller falls back to the leaf ("tail").
    for key in unknown:
        result[key] = []
    return result


# ---- view analysis -------------------------------------------------------------------

def _written_cols(method, node):
    """Columns a write names, or None when not statically knowable. node is the ast.Call."""
    def _str_list(v):
        if isinstance(v, (ast.List, ast.Tuple)):
            names = [e.value for e in v.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
            return set(names) if len(names) == len(v.elts) else None
        return None
    if method in ("create", "update", "get_or_create", "update_or_create", "acreate", "aupdate"):
        if any(k.arg is None for k in node.keywords):      # `**spread` → the column set is incomplete
            return None
        cols = {k.arg for k in node.keywords if k.arg and k.arg != "defaults"}
        for k in node.keywords:
            if k.arg == "defaults" and isinstance(k.value, ast.Dict):
                dk = [c.value for c in k.value.keys if isinstance(c, ast.Constant) and isinstance(c.value, str)]
                if len(dk) == len(k.value.keys):
                    cols |= set(dk)
                else:
                    return None
            elif k.arg == "defaults":      # dynamic `defaults=` (not a literal dict) → can't know
                return None
        return cols or None
    if method == "save":
        for k in node.keywords:
            if k.arg == "update_fields":
                return _str_list(k.value)
        return None        # save() with no update_fields → whole row, columns unknown
    if method in ("bulk_update", "abulk_update"):
        if len(node.args) >= 2:
            return _str_list(node.args[1])
        for k in node.keywords:
            if k.arg == "fields":
                return _str_list(k.value)
        return None
    return None


class FactCollector(ast.NodeVisitor):
    """Walk a function body; collect lens facts. Records callees for 1-level follow."""

    def __init__(self, file: str = "", consts=None, class_models=None, self_type=None, known_models=None,
                 manager_model=None, index=None, ret_depth=0):
        self.file = file
        self.class_models = class_models or {}   # Serializer/Form name -> its Meta.model table
        self.known_models = known_models or set()  # all repo model/class names — for FK traversal detection
        self.self_type = self_type               # enclosing class, so `self.objects.x()` names its table
        self.manager_model = manager_model       # set when walking a Manager method: `self.create()` → this model
        self.db = []           # (model, kind, file, line)
        self.maybe_db = []     # (models_tuple, kind, file, line) — a runtime-chosen model (one of)
        self.var_unions = {}   # local var name -> tuple of models it may hold
        self.write_cols = {}   # (model, file, line) -> set of column names, or None = written, cols unknown
        self.where_only = set()  # ids of filter()/exclude() Call nodes that are only an UPDATE/DELETE
                                 # WHERE clause (no SELECT) — their read must not be recorded
        self.twilio_lookups = set()  # resource selectors already reported with their final method
        self.external = []     # (root, dest, file, line)
        self.async_ = []       # (mechanism, target, file, line)
        self.pii = []          # (attr, file, line)
        self.cache = []        # (kind, detail, file, line): cache read / mutate (E7)
        self.self_calls = []   # method names called as self.x(...)
        self.func_calls = []   # bare names called x(...)
        self.typed_calls = []  # (ClassName, method) called as Model.method(...)
        self.manager_calls = []  # (Model, method) for Model.objects.<custom>() — follow into its Manager
        self.manager_fallback = []  # (Model, method, file, line) — a read added only if the Manager is unresolved
        self._chained = set()       # ids of calls that are the receiver of a longer call chain
        self.call_arg_models = {}  # call-key -> [model|None per positional arg]; binds a helper's param
                                   # to the model actually passed (`fetch_all(Product)` → param=Product)
        self.call_arg_insts = {}   # call-key -> [[binding|None per positional arg], …] — one list per distinct
                                   # call site, so `deliver(SPEC_A, …)` + `deliver(SPEC_B, …)` follow both
        self.inst_fields = {}      # var key ("spec", "self.spec") -> (Cls, {field: model}) — a config object
        self.var_types = {}    # local var name -> Model (so `order.save()` → Order:write)
        self.sa_stmts = {}     # local var name -> (Model, read|write): `q = sa.select(Post).where(...)`
        self.instance_vars = set()  # vars holding ONE object (a loop row, `M()`, `.first()`), not a queryset
        self.func_aliases = {}    # local var -> the functions it may hold (`handler = a if c else b` → [a, b])
        self.call_unknown_args = {}  # call-key -> positions / keywords passed with an unknown type (`sink=sink`)
        self.ext_clients = {}      # var key -> (root, methods): `s = requests.Session()`, `m = EmailMessage(..)`
        self.assumed_defaults = []  # "param=DEFAULT @ file:line" taken although the caller passed its own object
        self.unfollowed_params = []  # params the caller fills with an unknown object that other classes also fit
        self.instance_types = {}  # local var name -> repo class it holds (`h = mod.Helper(req)` → Helper),
                                  # so a later `h.method()` follows into Helper.method (the write hides there)
        # local var name -> resolved string (so `requests.post(url)` names the dest); seeded with
        # module/repo-level URL constants so an imported `requests.post(LEARN_API)` resolves too.
        self.str_vars = dict(consts or {})
        self.tainted = {}      # local var name -> {sensitive field labels it carries}
        self.secrets = {}      # local var name -> {SECRET_KEYS it carries}
        self.leaks = []        # (field, sink, file, line): a tainted field that reaches an egress sink
        self.local_names = set()  # names bound *inside* this fn (nested defs/closures, params) —
                                  # a call to one of these must never resolve to a module-level helper
        self.assigned_names = set()  # names bound by a local `x = …` assignment. A Capitalized one is
                                     # often a runtime model *alias* (`Alias = apps.get_model(…)` /
                                     # `Alias = RealModel`), NOT an imported model class — so a
                                     # get_object_or_404(<that name>, …) must not be credited as a
                                     # read of a table literally called `Alias`.
        self.model_aliases = {}   # local var -> Model it was loaded as: `M = apps.get_model("shop", "Order")`
        self._fn_depth = 0        # nesting level while walking, so we don't treat the root fn's own
                                  # name as "local" (a facade `X()` that delegates to a module `X` must
                                  # still be followed — only genuinely nested defs are closures)
        self.index = index        # attached while walking a followed frame → enables return-type inference
        self._ret_depth = ret_depth
        self.sensitive = getattr(index, "sensitive", SENSITIVE)          # + the repo config's `pii_fields`
        self.sql_pii_cols = getattr(index, "sql_pii_cols", _SQL_PII_COLS)
        self.sql_pii_re = getattr(index, "sql_pii_re", _SQL_PII_RE)

    def _loc(self, node):
        return (self.file, getattr(node, "lineno", 0))

    def _receiver_model(self, expr):
        """The repo model `expr` evaluates to, at any depth: a typed name, a dotted key typed from an annotation
        (`request.profile`), an FK field (`channel.project`) or a `@property` annotated `-> Model`
        (`self.owner_profile`). None when it can't be pinned down."""
        if isinstance(expr, ast.Name):
            return self._typed_model(expr)
        if not isinstance(expr, ast.Attribute) or self.index is None:
            return None
        typed = self.var_types.get(_receiver_key(expr))
        if typed and _is_model(self.index, typed):
            return typed
        owner = self._receiver_model(expr.value)
        if not owner:
            return None
        rel = self.index.model_field(owner, expr.attr)
        if rel and rel[0] == "fk":
            return rel[1]
        rev = self.index.reverse_relation(owner, expr.attr)
        if rev and rev[1] == "o2o":
            return rev[0]
        prop = self.index.property_def(owner, expr.attr)
        m = _anno_model(prop.returns) if prop is not None else None
        return m if m and _is_model(self.index, m) else None

    def _es_call(self, node, f):
        """The index (or scroll id) of an Elasticsearch / OpenSearch API call recognised by its shape, else None:
        `.search(index=…)`, `.count(index=…)`, `.scroll(scroll_id=…)`, `.indices.create(index=…)`, `.get(index=…, id=…)`,
        `.index(index=…, document=…)`. Only in a repo that imports an ES library, never on an ORM chain (a model may
        have a field named `index`)."""
        if self.index is None or not self.index.uses_es or _orm_model_method(f, dotted=True)[0] \
                or self._named_manager(f)[0]:
            return None
        kws = {k.arg for k in node.keywords if k.arg}
        on_indices = isinstance(f.value, ast.Attribute) and f.value.attr == "indices"
        if not (f.attr in _ES_QUERY and "index" in kws or f.attr in _ES_SCROLL and "scroll_id" in kws
                or f.attr in _ES_DOC and {"index", "id"} <= kws or on_indices and "index" in kws
                or f.attr == "index" and "index" in kws and kws & {"document", "body"}):
            return None
        v = next(k.value for k in node.keywords if k.arg in ("index", "scroll_id"))
        return _const_str(v) or ("{" + _dotted(v) + "}" if isinstance(v, (ast.Name, ast.Attribute)) else "?")

    def _self_service(self, expr):
        """The repo class behind `self.<attr>` when the class builds it as a service object, else None."""
        if not (isinstance(expr.value, ast.Name) and expr.value.id in ("self", "cls") and self.self_type
                and self.index is not None):
            return None
        return _self_attr_types(self.index, self.self_type, _abs(self.index, self.file)).get(expr.attr)

    def _typed_model(self, expr):
        """The repo model a receiver holds: `self` in a model method, or a local typed by an ORM fetch."""
        if isinstance(expr, ast.Name):
            if expr.id in ("self", "cls"):
                return self.self_type
            t = self.var_types.get(expr.id)
            return t if t and t[:1].isupper() else None
        return None

    def _relation(self, f):
        """For `<recv>.<field>.<method>(...)`: (owner model, field, (kind, target, through)) or None."""
        if not (isinstance(f, ast.Attribute) and isinstance(f.value, ast.Attribute) and self.index is not None):
            return None
        owner = self._typed_model(f.value.value)
        rel = self.index.model_field(owner, f.value.attr) if owner else None
        return (owner, f.value.attr, rel) if rel else None

    def _reverse_m2m(self, f):
        """`check.channel_set.set(...)` where `Channel.checks = ManyToManyField(Check)`: the reverse side of an
        M2M on a typed receiver. Returns (model holding the field, field, through) or None."""
        if not (isinstance(f, ast.Attribute) and isinstance(f.value, ast.Attribute)
                and f.value.attr.endswith("_set") and self.index is not None):
            return None
        owner = self._typed_model(f.value.value)
        stem = f.value.attr[:-4].replace("_", "").lower()
        hits = [m for m in self.known_models if m.lower() == stem]
        if not owner or len(hits) != 1:
            return None
        for field, (kind, target, through) in self.index.relation_fields(hits[0]).items():
            if kind == "m2m" and target == owner:
                return hits[0], field, through
        return None

    def _property_manager(self, f):
        """`check.visible_pings.order_by(...)` where Check has `@property def visible_pings(self) ->
        QuerySet[Ping]`: the declared return type names the model the property's queryset reads."""
        if not isinstance(f, ast.Attribute) or self.index is None \
                or f.attr not in (ORM_READ | ORM_WRITE | _SAME_MODEL_METHODS):
            return None, None
        cur = f.value
        while isinstance(cur, ast.Call):
            cur = cur.func.value if isinstance(cur.func, ast.Attribute) else None
        if not isinstance(cur, ast.Attribute):
            return None, None
        owner = self._receiver_model(cur.value)
        prop = self.index.property_def(owner, cur.attr) if owner else None
        m = _anno_model(prop.returns) if prop is not None else None
        if m and _is_model(self.index, m):
            return m, (f.attr if f.attr in (ORM_READ | ORM_WRITE) else "all")
        return None, None

    def _named_manager(self, f):
        """`Topic.active.filter(...)`: a manager under another name than `objects`, declared on the model or a
        repo base class. Only a declared manager counts, so a nested class or `_meta` (`Topic.Status.choices`)
        never reads as a table."""
        if self.index is None or not isinstance(f, ast.Attribute) \
                or f.attr not in (ORM_READ | ORM_WRITE | _SAME_MODEL_METHODS):
            return None, None
        cur = f.value
        while isinstance(cur, ast.Call):
            cur = cur.func.value if isinstance(cur.func, ast.Attribute) else None
        if not (isinstance(cur, ast.Attribute) and isinstance(cur.value, ast.Name)) or cur.attr == "objects" \
                or not self.index.is_manager(cur.value.id, cur.attr):
            return None, None
        return cur.value.id, (f.attr if f.attr in (ORM_READ | ORM_WRITE) else "all")

    def _reverse_manager(self, f):
        """`check.flip_set.order_by(...)` — Django's default reverse-FK manager is `<model name lowercased>_set`.
        Resolve the stem against the repo's class names; no unique match records nothing (never invent a
        table). Queryset-building methods count as a read, like `Model.objects.filter(...)`."""
        if not isinstance(f, ast.Attribute) or f.attr not in (ORM_READ | ORM_WRITE | _SAME_MODEL_METHODS):
            return None, None
        if f.attr in {"add", "remove", "set", "clear"} and self._reverse_m2m(f):
            return None, None                    # an M2M join-table write, recorded by the m2m block
        cur = f.value
        while isinstance(cur, ast.Call):
            cur = cur.func.value if isinstance(cur.func, ast.Attribute) else None
        if isinstance(cur, ast.Attribute) and self.index is not None:       # `user.credentials.filter(...)`
            owner = self._receiver_model(cur.value)
            rev = self.index.reverse_relation(owner, cur.attr) if owner else None
            if rev and rev[1] in {"fk", "m2m"}:
                return rev[0], (f.attr if f.attr in (ORM_READ | ORM_WRITE) else "all")
        if not (isinstance(cur, ast.Attribute) and cur.attr.endswith("_set") and len(cur.attr) > 4):
            return None, None
        stem = cur.attr[:-4].replace("_", "").lower()
        hits = [m for m in self.known_models if m.lower() == stem]
        if len(hits) != 1:
            return None, None
        return hits[0], (f.attr if f.attr in (ORM_READ | ORM_WRITE) else "all")

    def _note_write_cols(self, model, method, node, fl, ln):
        if not model or model == "<instance>":
            return
        cols = _written_cols(method, node)
        key = (model, fl, ln)
        if key in self.write_cols:
            cur = self.write_cols[key]
            self.write_cols[key] = None if (cur is None or cols is None) else (cur | cols)
        else:
            self.write_cols[key] = cols

    def visit_Call(self, node: ast.Call):
        f = node.func
        fl, ln = self._loc(node)
        # `.values_list('user_email')` / `.only('phone')`: the query reads that column, the ORM's way to read PII
        if isinstance(f, ast.Attribute) and f.attr in ("values", "values_list", "only"):
            for a in node.args:
                col = (_const_str(a) or "").split("__")[-1].lower()
                if any(col == c or col.endswith("_" + c) for c in self.sql_pii_cols):
                    self.pii.append((col, fl, ln))
        cur = f.value if isinstance(f, ast.Attribute) else None
        while isinstance(cur, ast.Call) and isinstance(cur.func, ast.Attribute):   # visited before its receivers
            self._chained.add(id(cur))
            cur = cur.func.value
        # inside a followed custom-Manager method: `self.create()/save()/filter()/…` acts on the model
        # the manager MANAGES (set via manager_model), so resolve it to that model's table — this is
        # what makes `Order.objects.import_batch()`'s `self.create()` a real write, not a fallback read.
        if self.manager_model and isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) \
                and f.value.id == "self" and f.attr in (ORM_WRITE | ORM_READ):
            self.db.append((self.manager_model, "write" if f.attr in ORM_WRITE else "read", fl, ln))
        # many-to-many: `channel.checks.add(*xs)` writes the join table (an explicit `through=` model, or
        # Django's default `<owner table>_<field>`); `channel.checks.all()/filter()` reads the target model
        rel = self._relation(f)
        m2m = None
        if rel and rel[2][0] == "m2m":
            owner, field, (_k, target, through) = rel
            m2m = (owner, field, target, through)
        elif isinstance(f, ast.Attribute) and f.attr in {"add", "remove", "set", "clear"} and self._reverse_m2m(f):
            holder, field, through = self._reverse_m2m(f)
            m2m = (holder, field, holder, through)     # the join table belongs to the model holding the field
        if m2m:
            owner, field, target, through = m2m
            if f.attr in {"add", "remove", "set", "clear"}:
                tbl = through or (self.index.table_for(owner)[0] and f"{self.index.table_for(owner)[0]}_{field}")
                if tbl:
                    self.db.append((tbl, "write", fl, ln))
            elif f.attr in (ORM_READ | _SAME_MODEL_METHODS):
                self.db.append((target, "read", fl, ln))
        # ORM:  <Model>.objects.<method>(...)  and chained querysets
        model, method = _orm_model_method(f, dotted=True)
        if not model:
            model, method = self._reverse_manager(f)
        if not model:
            model, method = self._property_manager(f)
        if not model:
            model, method = self._named_manager(f)
        if not model and self.index is not None:
            sub, meth = _subscript_objects(f)
            if sub and isinstance(sub.value, ast.Name) and meth in ORM_READ | ORM_WRITE:
                models = self.index.model_map(sub.value.id,
                                              near=_abs(self.index, self.file))
                if models:
                    self.maybe_db.append((models, "write" if meth in ORM_WRITE else "read", fl, ln))
        if model and method:
            union = ()
            if model in ("self", "cls"):                 # `self.objects.x()` in a model method →
                model = self.self_type or "<instance>"   # the enclosing class, not a table named "self"
            elif "." in model:                           # `self.model.objects` / `spec.model.objects` /
                model = self._attr_model(model) or "<instance>"   # `models.Job.objects` (see _attr_model)
            elif model in self.model_aliases:            # `M = apps.get_model("shop", "Order")`
                model = self.model_aliases[model]
            elif model[:1].islower():
                # a lowercase receiver before `.objects` is a *variable* (a param, a local, a runtime
                # `apps.get_model(...)` result), never a model class — Django/SQLAlchemy models are
                # PascalCase. Resolve it to the concrete model if we tracked its binding (e.g.
                # `link_model = SynonymLink`), else record an honest `<instance>` rather than
                # inventing a table literally named `model`/`link_model`/`target_model`.
                var = model
                model = self.var_types.get(model) or "<instance>"
                if model == "<instance>":
                    union = self.var_unions.get(var, ())
            if method in {"annotate", "aggregate"} and self.index is not None and model[:1].isupper():
                for arg in list(node.args) + [k.value for k in node.keywords]:    # `Count("checks")` joins checks
                    if isinstance(arg, ast.Call) and _dotted(arg.func).split(".")[-1] in _AGG_FUNCS \
                            and arg.args and isinstance(arg.args[0], ast.Constant) \
                            and isinstance(arg.args[0].value, str):
                        rel = self.index.model_field(model, arg.args[0].value.split("__")[0])
                        if rel:
                            self.db.append((rel[1], "read", fl, ln))
            if method == "raw":
                pass   # `<Model>.objects.raw(sql)` — the raw SQL text (parsed below into FROM/JOIN
                       # tables) names the real table; a model-level read here would double-count it.
            elif method == "none":
                pass   # `.none()` is an empty queryset: no query runs
            elif method in _QS_BUILDERS and id(node) in self._chained:
                pass   # a builder inside a longer chain: the outer call is the read or the write
            elif method not in ORM_READ and method not in ORM_WRITE and model[:1].isupper():
                # a non-standard method on `Model.objects` is a CUSTOM MANAGER method (`Order.objects.
                # import_batch(...)`). Follow into the Manager to get its real reads/writes; the read
                # is only a FALLBACK, added in `_walk_follow` iff the Manager can't be resolved — so a
                # resolved write (`self.create` inside the method) isn't shadowed by a spurious read.
                self.manager_calls.append((model, method))
                self.manager_fallback.append((model, method, fl, ln))
            else:
                kind = "write" if method in ORM_WRITE else "read"
                # `Model.objects.filter(...).update()/.delete()` — the filtered queryset feeding a
                # terminal write is a WHERE clause, not a SELECT; mark its read-method Call nodes so the
                # phantom read (and the phantom person-read PII it triggers) is never recorded.
                if method in {"update", "delete"} and isinstance(f, ast.Attribute) \
                        and isinstance(f.value, ast.Call):
                    cur = f.value
                    while isinstance(cur, ast.Call) and isinstance(cur.func, ast.Attribute):
                        if cur.func.attr in ORM_READ:
                            self.where_only.add(id(cur))
                        cur = cur.func.value
                if not (kind == "read" and id(node) in self.where_only):
                    self.db.append((model, kind, fl, ln))
                    if union:
                        self.maybe_db.append((union, kind, fl, ln))
                    if method in _READ_THEN_WRITE:
                        self.db.append((model, "read", fl, ln))
                        if union:
                            self.maybe_db.append((union, "read", fl, ln))
                if kind == "write":
                    self._note_write_cols(model, method, node, fl, ln)
            # Django FK traversal in filter/exclude/get kwargs: `fk_field__col__gte=val`
            # causes a JOIN on the related table. The kwarg stem is the FK field name (snake_case);
            # convert to CamelCase and check the repo index — if it's a known model, record a read.
            if method in {"filter", "exclude", "get", "get_or_create", "update_or_create"}:
                for kw in node.keywords:
                    # only a REAL traversal `fk__relatedcol[...]` joins a table. `field__lookup`
                    # (status__in, target_year__gt, removed_at__isnull, fk__in) is a plain WHERE on the
                    # local column — the token after the stem being a Django lookup means NO join.
                    if kw.arg and "__" in kw.arg and kw.arg.split("__")[1] not in _DJANGO_LOOKUPS:
                        stem = kw.arg.split("__")[0]
                        related = "".join(w.capitalize() for w in stem.split("_"))
                        if related in self.known_models:
                            # point at the FK-kwarg line (`fk__col=…`), NOT the whole `.filter(` call:
                            # the parent model already owns the call line, so sharing it made the two
                            # models resolve to the same source — clicking the FK'd table showed the
                            # parent's query. `ast.keyword` carries `lineno` on 3.9+ (else fall back).
                            kln = getattr(kw, "lineno", ln)
                            self.db.append((related, "read", fl, kln))
        # get_object_or_404(Model, …) / get_list_or_404(Model, …) — a Django shortcut that runs a
        # real query (Model.objects.get/filter under the hood). A common in-body read the ORM
        # matcher above misses because there is no literal `.objects`.
        if isinstance(f, ast.Name) and f.id in {"get_object_or_404", "get_list_or_404"} \
                and node.args and isinstance(node.args[0], ast.Name) and node.args[0].id[:1].isupper() \
                and node.args[0].id not in self.assigned_names:      # skip a local model *alias* (see __init__)
            self.db.append((node.args[0].id, "read", fl, ln))
        elif isinstance(f, ast.Name) and f.id in {"get_object_or_404", "get_list_or_404"} and node.args \
                and isinstance(node.args[0], ast.Name) and node.args[0].id in self.model_aliases:
            self.db.append((self.model_aliases[node.args[0].id], "read", fl, ln))
        # get_object_or_404(File.objects, pk=…) / (Addon.unfiltered, …): a bare manager, no method call to match
        elif isinstance(f, ast.Name) and f.id in {"get_object_or_404", "get_list_or_404"} and node.args \
                and isinstance(node.args[0], ast.Attribute) and isinstance(node.args[0].value, ast.Name) \
                and node.args[0].value.id[:1].isupper() and self.index is not None \
                and self.index.is_manager(node.args[0].value.id, node.args[0].attr):
            self.db.append((node.args[0].value.id, "read", fl, ln))
        # instance .save()/.delete() — resolve `var.save()` to its model when we know the type,
        # but skip non-ORM receivers (cache/session/storage) so they aren't mislabeled DB writes.
        if isinstance(f, ast.Attribute) and f.attr in {"save", "delete"} and not model \
                and not _is_non_orm_receiver(f.value) and _sa_stmt(node) is None \
                and self.instance_types.get(_root_name(f.value) or "") not in _NON_ORM_CLASSES:  # wb = Workbook(); wb.save()
            who = self._value_model(f.value)                 # a typed var, or `self.get_object(pk).save()`
            who = self.class_models.get(who, who)            # FooSerializer.save() → its Meta.model
            if who and who.endswith(NON_MODEL_SUFFIXES):     # a serializer/form we couldn't map → unknown
                who = None
            self.db.append((who or "<instance>", "write", fl, ln))
            if f.attr == "save":
                self._note_write_cols(who or None, "save", node, fl, ln)
        # queryset write via a typed var: `qs = Model.objects.filter(...); qs.update(...)` — the `.objects`
        # chain is gone by the time we reach `qs.update`, so only the var's resolved type names the table.
        # Unlike save/delete, require a KNOWN model: a bare `x.update(...)` is almost always a dict/context.
        # shortcut: `.extra(tables=,where=)` writes still miss — rare/deprecated.
        if isinstance(f, ast.Attribute) and f.attr == "update" and not model \
                and not _is_non_orm_receiver(f.value):
            who = self._value_model(f.value)                 # a typed var, or `self.get_object(pk).save()`
            who = self.class_models.get(who, who)
            # a single row (`for d in dates: d.update({...})`, `x = OrderedDict()`) has no ORM .update(): it's
            # a dict, unless the repo class defines its own update()
            if who and isinstance(f.value, ast.Name) and f.value.id in self.instance_vars \
                    and self.index is not None and _find_method(self.index, who, "update")[0] is None:
                who = None
            # `odict.get(k, {}).update({...})` on a built non-repo object (OrderedDict, dict subclass)
            if who and who not in self.known_models and (_root_name(_chain_root(f.value)) or "") in self.instance_vars:
                who = None
            if who and not who.endswith(NON_MODEL_SUFFIXES):
                self.db.append((who, "write", fl, ln))
                self._note_write_cols(who, "update", node, fl, ln)
        # SQLAlchemy (Flask/FastAPI stacks) — high-signal patterns, never a false ✓:
        #   session.query(Model) / db.session.query(Model)  → read
        if isinstance(f, ast.Attribute) and f.attr == "query" and node.args \
                and isinstance(node.args[0], ast.Name) and node.args[0].id[:1].isupper():
            self.db.append((node.args[0].id, "read", fl, ln))
        #   session.add(obj) / db.session.add(obj) / .delete(obj) / .merge(obj)  → write
        if isinstance(f, ast.Attribute) and f.attr in {"add", "delete", "merge"} \
                and _is_session_receiver(f.value):
            who = (self.var_types.get(_root_name(node.args[0])) or _ctor_name(node.args[0])) if node.args else None
            self.db.append((who or "<instance>", "write", fl, ln))
        #   session.execute / scalars / scalar(select(Model) / insert / update / delete(Model)) (SQLAlchemy 2.x) and
        #   db.paginate / first_or_404 / one_or_404(stmt) (Flask-SQLAlchemy 3): inline, chained or in a variable
        if isinstance(f, ast.Attribute) and f.attr in _SA_CONSUMERS and node.args:
            st = _sa_stmt(node.args[0], self.sa_stmts)
            if st:
                self.db.append((st[0], st[1], fl, ln))
        #   session.get(Model, pk) / db.get_or_404(Model, pk)  → read
        if isinstance(f, ast.Attribute) and node.args and isinstance(node.args[0], ast.Name) \
                and _class_like(node.args[0].id) and (f.attr == "get" and _is_session_receiver(f.value)
                                                       or f.attr == "get_or_404" and _root_name(f.value) == "db"):
            self.db.append((node.args[0].id, "read", fl, ln))
        # raw SQL: cursor.execute(sql, …) / .executemany(sql) / <qs>.raw(sql). The SQL text may be a
        # string literal, an f-string, or a module constant (a `_SQL = """…"""` folded into str_vars).
        # We pull table names straight out of its FROM/JOIN/INTO/UPDATE clauses — DB access the ORM
        # matchers above never see because there is no `.objects`. The table names ARE the SQL tables,
        # so they need no model→table resolution downstream (build_edges leaves them as-is).
        if isinstance(f, ast.Attribute) and f.attr in {"execute", "executemany", "raw"} and node.args:
            sql = _extract_sql(node.args[0], self.str_vars)
            if sql:
                for tbl, kind in _sql_tables(sql):
                    self.db.append((tbl, kind, fl, ln))
                # a sensitive column in the SQL (`SELECT u.email …`) is a PII read the ORM lens misses
                pii_cols = {m.group(1).lower() for m in self.sql_pii_re.finditer(sql)}
                for col in pii_cols:
                    self.pii.append((col, fl, ln))
                # taint the cursor so `rows = cursor.fetchall()` carries the PII and a later
                # `yield row` / `return rows` registers where it egresses (a raw-SQL PII export).
                if pii_cols and isinstance(f.value, ast.Name):
                    self.tainted.setdefault(f.value.id, set()).update(pii_cols)
        # cache read / mutate (E7): cache.get(k) / cache.set(k, …) / cache.delete(k) / caches['x'].clear()
        if isinstance(f, ast.Attribute) and _is_cache_receiver(f.value) \
                and f.attr in (CACHE_READ | CACHE_WRITE):
            kind = "read" if f.attr in CACHE_READ else "write"
            detail = f"{f.attr} {_cache_key(node, self.str_vars)}".strip()
            self.cache.append((kind, detail, fl, ln))
        # external calls — ANY method call on a known network/SDK root is egress. The verb list is no
        # longer a filter (it missed `stripe.Charge.create`, `boto3.client(...).put_object`, …): these
        # libraries exist to talk to external services, and the root is already gated to EXTERNAL_ROOTS
        # (so `Order.objects.create` — root `Order`, not a lib — never matches). `request`-family verbs
        # still lead the label when present, for readability.
        n_ext = len(self.external)
        kafka_sink = None
        if isinstance(f, ast.Attribute):
            root = _root_name(f.value)
            if _is_egress_root(root, f.attr):
                self.external.append((f"{root}.{f.attr}", _dest_of(node, self.str_vars), fl, ln))
            else:                               # a call on a variable that holds an outside client / mail object
                c = self.ext_clients.get(_receiver_key(f.value) or "")
                # client.messages.create() and client.messages(sid).fetch() each make one call.
                # shortcut: only one resource level is tracked, not chains such as client.api.v2010.accounts.
                destination = node
                resource = f.value.func if isinstance(f.value, ast.Call) else f.value
                if not c and isinstance(resource, ast.Attribute):
                    receiver = resource.value
                    owner = self.ext_clients.get(_receiver_key(receiver) or "")
                    if not owner and isinstance(receiver, ast.Call):
                        owner = _client_of(receiver, self.index,
                                           _abs(self.index, self.file) if self.index else None)
                    if owner and owner[0] == "twilio":
                        c = (f"twilio.{resource.attr}", owner[1])
                        if isinstance(f.value, ast.Call):
                            self.twilio_lookups.add(f.value)
                            destination = f.value
                if not c and isinstance(f.value, ast.Call):
                    c = _client_of(f.value, self.index,
                                   _abs(self.index, self.file) if self.index else None)
                    c = c or self._kafka_client(f.value) or self._repo_client(f.value)
                if not c and isinstance(f.value, ast.Attribute) and self._self_service(f.value):
                    svc = self._self_service(f.value)
                    sfile = self.index.find_class(svc, near=_abs(self.index, self.file))[1]
                    lib = _http_lib(self.index, svc, sfile) if sfile else None
                    c = (lib, _HTTP_VERBS) if lib else None
                if c and node not in self.twilio_lookups and (c[1] is None or f.attr in c[1]) and f.attr not in _CLIENT_SETUP:
                    dest = "email" if c[0] == "mail" else _dest_of(destination, self.str_vars)
                    self.external.append((f"{c[0]}.{f.attr}", dest, fl, ln))
                    if c[0] in _KAFKA_PRODUCERS:
                        kafka_sink = f"{c[0]}.{f.attr}"
            es = self._es_call(node, f) if len(self.external) == n_ext else None
            if es is not None:
                self.external.append((f"elasticsearch.{f.attr}", es, fl, ln))
        elif isinstance(f, ast.Name):
            if f.id in _MAIL_FUNCS and (self.index is None or self.index.find_func(f.id)[0] is None):
                self.external.append((f"mail.{f.id}", "email", fl, ln))
            elif f.id[:1].islower() and self.index is not None and any(      # `bulk(es, actions)` from elasticsearch.helpers
                    m.split(".")[0] in _ES_LIBS for (m, _o, _l) in self.index.from_imports.get(
                        _abs(self.index, self.file), {}).get(f.id, ())):
                self.external.append((f"elasticsearch.{f.id}", "?", fl, ln))
            elif f.id == "urlopen" and self.index is not None and any(
                    m.startswith("urllib") for (m, _o, _l) in self.index.from_imports.get(
                        _abs(self.index, self.file), {}).get("urlopen", ())):
                self.external.append(("urllib.urlopen", _dest_of(node, self.str_vars), fl, ln))
        # async: threading.Thread(target=fn)
        if _is_threading_thread(f):
            tgt = _kw(node, "target")
            self.async_.append(("threading.Thread", tgt or "?", fl, ln))
        # an in-process thread or an on_commit hook runs in this request's process: its body is the handler's work
        # (a Celery task is not: a worker runs it). Only the extended walk follows it, so the older walk's budget is
        # spent as before.
        run = next((k.value for k in node.keywords if k.arg == "target"), None) if _is_threading_thread(f) else (
            node.args[0] if isinstance(f, (ast.Attribute, ast.Name)) and getattr(f, "attr", getattr(f, "id", "")) ==
            "on_commit" and node.args else None)
        if isinstance(run, ast.Name) or (isinstance(run, ast.Attribute) and isinstance(run.value, ast.Name)
                                          and run.value.id in ("self", "cls")):
            if not _EXT:
                _ext_would_fire()
            elif isinstance(run, ast.Name):
                self.func_calls.append(run.id)
            else:
                self.self_calls.append(run.attr)
        # async: .delay(...) / .apply_async(...)
        if isinstance(f, ast.Attribute) and f.attr in {"delay", "apply_async"}:
            self.async_.append((f"celery.{f.attr}", _root_name(f.value) or "?", fl, ln))
        # async: sender.add_periodic_task(60, task.s()) puts the task on beat's schedule
        if isinstance(f, ast.Attribute) and f.attr == "add_periodic_task":
            sig = node.args[1] if len(node.args) > 1 else next((k.value for k in node.keywords if k.arg == "sig"), None)
            if isinstance(sig, ast.Call) and isinstance(sig.func, ast.Attribute) and sig.func.attr in {"s", "si", "signature"}:
                self.async_.append(("celery.add_periodic_task", _root_name(sig.func.value) or "?", fl, ln))
        # async: send_task('name')
        if (isinstance(f, ast.Name) and f.id == "send_task") or \
           (isinstance(f, ast.Attribute) and f.attr == "send_task"):
            self.async_.append(("celery.send_task", _first_const(node) or "?", fl, ln))
        # follow targets
        if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id in ("self", "cls"):
            self.self_calls.append(f.attr)   # a classmethod reaches siblings via `cls.x()`, same as `self.x()`
            self._note_args(f"self.{f.attr}", node)
        elif isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) \
                and f.value.id[:1].isupper() and f.attr not in {"objects", "as_view"}:
            # Class.classmethod(...)  e.g. OrderedItems.insert_ordered_item(...) / OrderService.create(...).
            # ORM-verb names (create/update/…) are NOT excluded: a service/repo method is often named
            # exactly `create`/`save`, and an unresolved callee simply doesn't follow (see _walk_follow).
            self.typed_calls.append((f.value.id, f.attr))
            self._note_args(f"{f.value.id}.{f.attr}", node)
        elif isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) \
                and f.value.id[:1].islower() and f.value.id not in {"self", "cls"}:
            # module.fn(...) / instance.method(...) — e.g. rows.list_entities(...) or uc.create(...).
            # Same: don't exclude ORM verbs; resolution (mod_imports / instance_types) gates the follow.
            self.typed_calls.append((f.value.id, f.attr))
            self._note_args(f"{f.value.id}.{f.attr}", node)
        elif isinstance(f, ast.Attribute) and isinstance(f.value, ast.Attribute) and self._receiver_model(f.value):
            # `check.project.update_next_nag_dates()` / `request.project.num_checks_available()` /
            # `self.owner_profile.num_checks_available()`: a method on the model an FK, a typed request attribute
            # or a `-> Model` property points to
            target = self._receiver_model(f.value)
            self.typed_calls.append((target, f.attr))
            self._note_args(f"{target}.{f.attr}", node)
        elif isinstance(f, ast.Attribute) and isinstance(f.value, ast.Attribute) and self._self_service(f.value):
            # `self.dao.list_orders()` where `__init__` set `self.dao = OrderDao()`: only the extended walk
            # follows it, so the older walk's budget is spent exactly as before
            if _EXT:
                target = self._self_service(f.value)
                self.typed_calls.append((target, f.attr))
                self._note_args(f"{target}.{f.attr}", node)
            else:
                _ext_would_fire()
        elif isinstance(f, ast.Attribute) and isinstance(f.value, ast.Call) \
                and isinstance(f.value.func, ast.Name) and f.value.func.id[:1].isupper():
            # Service().method(...)  e.g. ProductService().get_product_details(...)
            self.typed_calls.append((f.value.func.id, f.attr))
            self._note_args(f"{f.value.func.id}.{f.attr}", node)
        elif isinstance(f, ast.Name):
            self.func_calls.append(f.id)
            self._note_args(f.id, node)
        # taint sink: a tainted (sensitive) value passed into an egress call → a traced leak
        sink = _sink_label(f) or kafka_sink
        if sink:
            for arg in list(node.args) + [kw.value for kw in node.keywords]:
                for label in self._taint_labels(arg) | (self._secret_labels(arg) if sink == "response" else set()):
                    self.leaks.append((label, sink, fl, ln))
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute):
        if isinstance(node.ctx, ast.Load) and self.index is not None:     # reading a @property runs its body
            owner = self._receiver_model(node.value)
            if owner and self.index.property_def(owner, node.attr) is not None:
                self.typed_calls.append((owner, node.attr))
            rev = self.index.reverse_relation(owner, node.attr) if owner else None
            if rev and rev[1] == "o2o":                      # `user.profile` is a query on the profile table
                self.db.append((rev[0], "read", self.file, getattr(node, "lineno", 0)))
        if node.attr in self.sensitive:
            self.pii.append((node.attr, self.file, getattr(node, "lineno", 0)))
        # SQLAlchemy declarative query: `Model.query.filter(...)` → a read of Model
        if node.attr == "query" and isinstance(node.value, ast.Name) and node.value.id[:1].isupper():
            self.db.append((node.value.id, "read", self.file, getattr(node, "lineno", 0)))
        self.generic_visit(node)

    def _kafka_client(self, call):
        """(library, sending methods) when `call` builds a Kafka producer: `KafkaProducer(..)`, `Producer(..)` or
        `confluent_kafka.Producer(..)`. The import decides: kombu and repo code have a `Producer` too.
        shortcut: a producer built at module level or in another method is not tracked, like the other clients."""
        if not isinstance(call, ast.Call) or self.index is None:
            return None
        f = call.func
        imps = self.index.from_imports.get(_abs(self.index, self.file), {})
        if isinstance(f, ast.Name):
            refs = [(m.split(".")[0], orig) for (m, orig, level) in imps.get(f.id, ()) if not level]
        elif isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id not in imps:
            refs = [(f.value.id, f.attr)]
        else:
            return None
        for lib, name in refs:
            ctor, sends = _KAFKA_PRODUCERS.get(lib, (None, None))
            if name == ctor:
                return lib, sends
        return None

    def _repo_client(self, call):
        """(library, verbs) when `call` builds an HTTP client through repo code: a repo subclass of one
        (`SafeSession()`), or a function or method annotated to return one (`build_session()`,
        `self.build_session()` → SafeSession)."""
        if not isinstance(call, ast.Call) or self.index is None:
            return None
        near = _abs(self.index, self.file)
        f, c = call.func, _ctor_name(call)
        cfile = near
        if c and isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name):     # `http.SafeSession()`
            cfile = self.index.imports_for(near).get(f.value.id) or \
                self.index.far_imports.get(near, {}).get(f.value.id) or near
        lib = _http_lib(self.index, c, cfile) if c else None
        if not lib:
            fn = ffile = None
            if isinstance(f, ast.Name):
                fn, ffile = self.index.find_func_imported(f.id, near)
                if fn is None:
                    fn, ffile = self.index.find_func(f.id, near=near, toplevel_only=True)
            elif isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id in ("self", "cls") \
                    and self.self_type:
                fn = _inherited_methods(self.index, self.self_type, near=near, resolve=True).get(f.attr)
                ffile = getattr(fn, "lc_file", None) or near
            if getattr(fn, "returns", None) is not None:
                # read the annotation where the function is defined: `-> Session` there may be objectstore's
                lib = _anno_http(self.index, fn.returns, ffile)
        return (lib, _HTTP_VERBS) if lib else None

    def _note_client(self, target, value):
        v = value.value if isinstance(value, ast.Await) else value
        c = _client_of(v, self.index,
                       _abs(self.index, self.file) if self.index is not None else None) \
            or self._kafka_client(v) or self._repo_client(v)
        key = _receiver_key(target) if target is not None else None
        if c and key:
            self.ext_clients[key] = c

    def visit_With(self, node):
        for it in node.items:                    # `with requests.Session() as s:` / `with smtplib.SMTP(h) as smtp:`
            self._note_client(it.optional_vars, it.context_expr)
        self.generic_visit(node)
    visit_AsyncWith = visit_With

    def visit_Assign(self, node: ast.Assign):
        if len(node.targets) == 1:
            self._note_client(node.targets[0], node.value)
            st = _sa_stmt(node.value, self.sa_stmts)
            if st and isinstance(node.targets[0], ast.Name):
                self.sa_stmts[node.targets[0].id] = st          # `q = sa.select(Post)`: read once it is run
        # remember `x = <something that reveals a Model>` so a later `x.save()` names the table — an ORM
        # chain, a typed var (`row = qs.first()`, `x = y`), or a repo helper's return type (`obj = self.get_object(pk)`)
        model = self._value_model(node.value)
        loaded = _get_model_name(self.index, node.value)                # `M = apps.get_model("shop", "Order")`
        for tgt in node.targets:
            if isinstance(tgt, ast.Name):
                if self.model_aliases.pop(tgt.id, None):                # rebound: it may hold another model now
                    self.var_types.pop(tgt.id, None)
                if loaded:
                    self.model_aliases[tgt.id] = model = loaded
        if not model and isinstance(node.value, ast.Name) and node.value.id in self.known_models:
            model = node.value.id                                      # `link_model = SynonymLink`
            # a bare class alias: a later `link_model.objects.filter()` now resolves to the real model
        if not model and self.index is not None and len(node.targets) == 1 \
                and isinstance(node.targets[0], ast.Name):
            union = _class_union(self.index, node.value, _abs(self.index, self.file))
            if not union and isinstance(node.value, ast.Call):
                fn, ffile, _ = self._resolve_callee(node.value.func)
                union = _return_classes(self.index, fn, ffile) if fn is not None else ()
            if union:
                self.var_unions[node.targets[0].id] = union
        if len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            f = node.value.func if isinstance(node.value, ast.Call) else None
            one = _ctor_name(node.value) or (isinstance(f, ast.Attribute) and f.attr in _INSTANCE_METHODS)
            (self.instance_vars.add if one else self.instance_vars.discard)(node.targets[0].id)
        # `h = Helper(...)` / `h = module.Helper(...)` where Helper is a repo class → remember the type
        # so `h.method()` can be followed into Helper.method (where controllers hide the real DB writes).
        if len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) and isinstance(node.value, ast.Call):
            callee = node.value.func
            cls = callee.id if isinstance(callee, ast.Name) else (
                callee.attr if isinstance(callee, ast.Attribute) else None)
            if cls and cls[:1].isupper():
                self.instance_types[node.targets[0].id] = cls
        # `handler = reprocess_sheet if s else reprocess_api` → a later `handler(log)` may run either function
        if len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):     # read only by the extended walk
            alts = [node.value.body, node.value.orelse] if isinstance(node.value, ast.IfExp) else [node.value]
            names = [a.id for a in alts if isinstance(a, ast.Name) and a.id[:1].islower()]
            if names and len(names) == len(alts):
                self.func_aliases[node.targets[0].id] = names
        # `spec = self.spec` / `spec = SPEC_X` / `svc = Service(Job)` → the config object, and the models it
        # carries, ride along so `spec.jobs()` follows into its class with `self.model` bound
        if len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            b = self._binding_of(node.value)
            if b:
                self.inst_fields[node.targets[0].id] = b
                self.instance_types[node.targets[0].id] = b[0]
        for tgt in node.targets:
            if isinstance(tgt, ast.Name):
                self.assigned_names.add(tgt.id)                        # a locally-bound name (see __init__)
            if isinstance(tgt, (ast.Name, ast.Attribute)) and model:   # x = … / self.x = Model(…)
                self.var_types[_receiver_key(tgt)] = model
            elif isinstance(tgt, (ast.Tuple, ast.List)) and tgt.elts \
                    and isinstance(tgt.elts[0], ast.Name) and isinstance(node.value, ast.Call):
                m, meth = _orm_model_method(node.value.func)           # obj, created = M.objects.get_or_create()
                if m and meth in {"get_or_create", "update_or_create"}:
                    self.var_types[tgt.elts[0].id] = m
                elif self.index is not None and self._ret_depth < RET_DEPTH:
                    fn, ffile, owner = self._resolve_callee(node.value.func)       # a, b = helper(...)
                    cols = _return_tuple(self.index, fn, ffile, owner, self._ret_depth) if fn is not None else None
                    for elt, em in zip(tgt.elts, cols or []):
                        if isinstance(elt, ast.Name) and em:
                            self.var_types[elt.id] = em
        if len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            val = _fold_str(node.value, self.str_vars)       # `url = 'x' + settings.Y` → resolve dest later
            if val is not None:
                self.str_vars[name] = val
            labels = self._taint_labels(node.value)          # `email = user.email` → var is tainted
            if labels:
                self.tainted[name] = set(labels)
            sec = self._secret_labels(node.value)
            if sec:
                self.secrets.setdefault(name, set()).update(sec)
        for t in node.targets:                               # `return_json['otp'] = code`
            if isinstance(t, ast.Subscript) and isinstance(t.value, ast.Name) and _subscript_key(t) in SECRET_KEYS:
                self.secrets.setdefault(t.value.id, set()).add(_subscript_key(t))
        self.generic_visit(node)

    def visit_FunctionDef(self, node):
        self._fn_depth += 1
        if self._fn_depth > 1:                   # a genuinely nested def/closure — local, not a helper
            self.local_names.add(node.name)
        # a parameter annotated with a model type resolves `param.save()` inside the body
        for a in node.args.posonlyargs + node.args.args + node.args.kwonlyargs:
            self.local_names.add(a.arg)          # a param (e.g. a callback) shadows any global name
            lib = _anno_http(self.index, a.annotation, _abs(self.index, self.file)) \
                if a.annotation is not None and self.index is not None else None
            if lib:                              # `session: SafeSession`: what it sends goes out
                self.ext_clients[a.arg] = (lib, _HTTP_VERBS)
            m = _anno_model(a.annotation)
            if m and self.index is not None and self.index.find_class(m)[0] is None \
                    and not _is_external_model(self.index, m, _abs(self.index, self.file)):
                # `session: SessionDep` / `db: Session` is not a model: only a repo class names a table.
                # An `Annotated[User, Depends(...)]` alias (`user: CurrentUser`) means its first type.
                m = _annotated_aliases(self.index).get(m)
                m = m if m and (self.index.find_class(m)[0] is not None
                                or (m in EXTERNAL_MODELS and m not in _NOT_A_TYPE)) else None
            if m:
                self.var_types[a.arg] = m
                if self.index is not None:           # `request: AuthenticatedHttpRequest` declares `profile: Profile`
                    for attr, am in self.index.class_attr_models(m).items():
                        self.var_types[f"{a.arg}.{attr}"] = am
        if self._fn_depth == 1 and self.index is not None:
            # `def run_delivery(lead, sink=sinks.DEFAULT_SINK)`: with no type from the call site, the param holds
            # the default module singleton, so `sink.finish()` follows into its class. A call-site binding
            # (seeded before this visit) wins.
            pos = node.args.posonlyargs + node.args.args
            pairs = list(zip(pos[len(pos) - len(node.args.defaults):], node.args.defaults)) + [
                (a, d) for a, d in zip(node.args.kwonlyargs, node.args.kw_defaults) if d is not None]
            for a, d in pairs:
                if a.arg not in self.instance_types and isinstance(d, (ast.Name, ast.Attribute)):
                    b = self._binding_of(d)
                    if b and not _EXT:
                        _ext_would_fire()
                    elif b:
                        if f"?{a.arg}" in self.var_types:   # the caller passed its own object of unknown type
                            alts = _duck_alternatives(self.index, b[0])
                            if alts:    # any of these could arrive: following the default would be a guess
                                self.unfollowed_params.append(
                                    f"{a.arg} @ {self.file}:{node.lineno} (default {b[0]}; also fits "
                                    f"{', '.join(alts[:3])}{' …' if len(alts) > 3 else ''})")
                                continue
                            self.assumed_defaults.append(f"{a.arg}={_dotted(d)} @ {self.file}:{node.lineno}")
                        self.inst_fields[a.arg] = b
                        self.instance_types[a.arg] = b[0]
        self.generic_visit(node)
        self._fn_depth -= 1
    visit_AsyncFunctionDef = visit_FunctionDef

    def _bind_loop_var(self, node: ast.For):
        # `for order in Order.objects.filter(...)` → loop var is an Order (resolves `order.save()`). Not when
        # iterating `.values()`/`.values_list()` directly: those rows are dicts/tuples, not instances.
        if isinstance(node.target, ast.Name):
            it = node.iter
            rows = isinstance(it, ast.Call) and _orm_model_method(it.func)[1] in ("values", "values_list")
            model = None if rows else self._value_model(it)
            if model:
                self.var_types[node.target.id] = model
                self.instance_vars.add(node.target.id)
            labels = self._taint_labels(node.iter)           # iterating a tainted collection
            if labels:
                self.tainted[node.target.id] = set(labels)

    def visit_For(self, node: ast.For):
        self._bind_loop_var(node)
        self.generic_visit(node)

    def visit_Return(self, node: ast.Return):
        # returning a tainted value → it leaves via the HTTP response
        if node.value is not None:
            fl, ln = self._loc(node)
            for label in self._taint_labels(node.value) | self._secret_labels(node.value):
                self.leaks.append((label, "response", fl, ln))
        self.generic_visit(node)

    def visit_Yield(self, node: ast.Yield):
        # `yield <tainted>` in a streaming generator (e.g. a raw-SQL CSV export) sends PII to the
        # client the same way `return` does — the row fetched from a PII SELECT leaves here.
        if node.value is not None:
            fl, ln = self._loc(node)
            for label in self._taint_labels(node.value):
                self.leaks.append((label, "response", fl, ln))
        self.generic_visit(node)
    visit_YieldFrom = visit_Yield

    def _secret_labels(self, node) -> set:
        """SECRET_KEYS a response value carries: a dict literal with such a key, a variable that got one, or either
        through a serialize-only wrapper (`json.dumps(d)`)."""
        if isinstance(node, ast.Dict):
            return {k for k in map(_const_str, node.keys) if k in SECRET_KEYS}
        if isinstance(node, ast.Name):
            return set(self.secrets.get(node.id, ()))
        if isinstance(node, ast.Call):
            f = node.func
            if (f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")) in TAINT_WRAPPERS:
                return set().union(*(self._secret_labels(a) for a in node.args))
        return set()

    def _taint_labels(self, node) -> set:
        """Sensitive field labels an expression carries — the taint half of the flow. Conservative:
        propagates through attribute/subscript reads of a sensitive name, request `.get('field')`,
        dict/list/f-string/concat construction, and serialize-only wrappers — but NOT arbitrary
        calls (which may sanitize), so a resulting leak is trustworthy, not a guess."""
        if node is None:
            return set()
        labels = set()
        if isinstance(node, ast.Attribute):
            if node.attr in self.sensitive:
                labels.add(node.attr)
            if isinstance(node.value, ast.Name) and node.value.id in self.tainted:
                labels |= self.tainted[node.value.id]
        elif isinstance(node, ast.Name):
            labels |= self.tainted.get(node.id, set())
        elif isinstance(node, ast.Subscript):
            key = _subscript_key(node)
            if key in self.sensitive:
                labels.add(key)
            labels |= self._taint_labels(node.value)
        elif isinstance(node, ast.Call):
            f = node.func
            fname = f.attr if isinstance(f, ast.Attribute) else (f.id if isinstance(f, ast.Name) else "")
            if isinstance(f, ast.Attribute) and f.attr == "get" and node.args:
                if _const_str(node.args[0]) in self.sensitive:
                    labels.add(_const_str(node.args[0]))
            if fname in TAINT_WRAPPERS:
                for a in list(node.args) + [k.value for k in node.keywords]:
                    labels |= self._taint_labels(a)
            # `cursor.fetchone/fetchmany/fetchall()` on a tainted cursor carries the cursor's taint —
            # so PII selected by a raw SQL SELECT flows into the fetched rows.
            if isinstance(f, ast.Attribute) and f.attr in {"fetchone", "fetchmany", "fetchall"} \
                    and isinstance(f.value, ast.Name):
                labels |= self.tainted.get(f.value.id, set())
        elif isinstance(node, ast.Dict):
            labels |= {_const_str(k) for k in node.keys if _const_str(k) in self.sensitive}
            for v in node.values:
                labels |= self._taint_labels(v)
        elif isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            for e in node.elts:
                labels |= self._taint_labels(e)
        elif isinstance(node, ast.JoinedStr):
            for part in node.values:
                if isinstance(part, ast.FormattedValue):
                    labels |= self._taint_labels(part.value)
        elif isinstance(node, ast.BinOp):
            labels |= self._taint_labels(node.left) | self._taint_labels(node.right)
        return labels

    def _arg_models(self, node):
        """Positional args of a call resolved to concrete model names (or None), so a followed helper
        can bind its param to the model actually passed — `fetch_all(Product)` lets `model.objects` in
        `def fetch_all(model)` resolve to Product instead of degrading to <instance>."""
        out = []
        for a in node.args:
            if isinstance(a, ast.Name) and a.id in self.known_models:
                out.append(a.id)                       # a model class passed by name
            elif self.var_types.get(_receiver_key(a) or ""):
                out.append(self.var_types[_receiver_key(a)])   # a local / `self.model` known to hold a model
            else:
                out.append(None)
        return out

    def _note_args(self, key, node):
        """Record what a call passes: models (`fetch_all(Product)`) and config objects (`deliver(spec)`)."""
        self.call_arg_models[key] = self._arg_models(node)
        insts = [self._binding_of(a) if isinstance(a, (ast.Name, ast.Attribute)) else None for a in node.args]
        # `run_delivery(lead, NonUserSink())` / `(lead, sink=NonUserSink())`: the passed object (or just its repo
        # class) binds the callee's param, beating that param's default.
        # shortcut: nothing after a `*args` is matched by position, and an unbound `Cls.method(obj, x)` call
        # still counts from the param after `self`
        for i, a in enumerate(node.args):
            if isinstance(a, ast.Starred):
                break
            if not insts[i]:
                insts[i] = self._passed_binding(key, i, a)
        kw = {}
        for k in node.keywords:
            b = self._passed_binding(key, k.arg, k.value) if k.arg else None
            if b:
                kw[k.arg] = b
        entry = (insts, kw) if kw else insts
        if (any(insts) or kw) and entry not in self.call_arg_insts.setdefault(key, []):
            self.call_arg_insts[key].append(entry)

    def _passed_binding(self, key, slot, expr):
        """The object one call argument carries: a config object, or a plain instance's repo class as (Cls, {}).
        `slot` (position or keyword) is recorded when the type is unknown. The extended walk's alone."""
        b = self._binding_of(expr) if isinstance(expr, (ast.Name, ast.Attribute, ast.Call)) else None
        if not b and isinstance(expr, ast.Name) and expr.id in self.instance_types:
            b = (self.instance_types[expr.id], {})
        if not b and isinstance(expr, ast.Call) and self.index is not None:
            c = _ctor_name(expr)
            if c and self.index.find_class(c)[0] is not None:
                b = (c, {})
        if not _EXT:
            if b:
                _ext_would_fire()
            return None
        if not b:
            self.call_unknown_args.setdefault(key, set()).add(slot)
        return b

    def _binding_of(self, expr):
        """The config object an expression holds: a bound var (`spec`, `self.spec`), a module const
        (`SPEC_X`), or a repo-class ctor with model args (`Service(Job)`) — else None."""
        key = _receiver_key(expr)
        if key in self.inst_fields:
            return self.inst_fields[key]
        if self.index is None:
            return None
        near = _abs(self.index, self.file)
        if isinstance(expr, ast.Name) and expr.id[:1].isupper() and expr.id not in self.known_models:
            return self.index.instance_const(expr.id, near=near)
        if isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name) \
                and expr.value.id not in ("self", "cls") and expr.attr[:1].isupper():
            return self.index.instance_const(expr.attr, near=near)     # `push_queue.SPEC_FRESH`
        if isinstance(expr, ast.Call):
            b = _ctor_binding(self.index, expr, lambda e: self.var_types.get(_receiver_key(e) or ""))
            return b if b and b[1] else None      # a plain `Helper(req)` is already in instance_types
        return None

    def _attr_model(self, key):
        """Model behind a dotted `.objects` receiver: a bound attribute (`self.model`, `spec.model`), or a
        module-qualified class (`models.Job`, `serializers.MarketingCampaign`) — else None."""
        if key in self.var_types:
            return self.var_types[key]
        base, _, attr = key.rpartition(".")
        if base in self.inst_fields:
            return self.inst_fields[base][1].get(attr)
        if base not in ("self", "cls") and attr in self.known_models:
            return attr
        return None

    def _value_model(self, expr):
        """Model an assigned / iterated / saved expression evaluates to: `_expr_model`, else return-type
        inference on the repo call at the root of a same-model chain (`get_rows(...).first()`)."""
        m = _expr_model(expr, self.var_types)
        if m:
            return self.model_aliases.get(m, m)
        if isinstance(expr, ast.Attribute):                    # `user.profile` / `channel.project` / `self.owner_profile`
            m = self._receiver_model(expr)
            if m:
                return m
        if isinstance(expr, ast.Name) and expr.id in ("self", "cls") and self.self_type \
                and self.index is not None and _is_model(self.index, self.self_type):
            return self.self_type                              # `self.save()` in a MODEL method (not a service class)
        root = _chain_root(expr)
        return self._call_return_model(root) if isinstance(root, ast.Call) else None

    def _call_return_model(self, call):
        """Model returned by the repo function/method `call` invokes (return-type inference), else None.
        Only while walking a followed frame (an `index` is attached), and within RET_DEPTH hops."""
        if self.index is None or self._ret_depth >= RET_DEPTH:
            return None
        fn, ffile, owner = self._resolve_callee(call.func)
        return _return_model(self.index, fn, ffile, owner, self._ret_depth) if fn is not None else None

    def _resolve_callee(self, f):
        """(def, file, owner class) for a call target we can pin to a repo def — `helper(...)`,
        `self.m(...)` / `cls.m(...)`, `Cls.m(...)`, `obj.m(...)` with `obj = Cls(...)` — else (None,)*3."""
        idx = self.index
        if isinstance(f, ast.Name):
            if f.id in self.local_names or f.id[:1].isupper():   # a closure/param, or a class being built
                return None, None, None
            fn, ffile = idx.find_func(f.id, near=os.path.join(idx.root, self.file), toplevel_only=True)
            return fn, ffile, None
        if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name):
            recv = f.value.id
            owner = self.self_type if recv in ("self", "cls") else self.instance_types.get(recv, recv)
            if owner and owner[:1].isupper():
                meth, mfile = _find_method(idx, owner, f.attr)
                if meth is not None:
                    return meth, mfile, owner
        return None, None, None

    @staticmethod
    def _model_of(value):
        # `list(qs)` / `tuple(qs)` / `sorted(qs)` / `reversed(qs)` keep the element type — common when a
        # queryset must be forced inside an atomic block (`list(M.objects.select_for_update()…)`). Not
        # `set()`: `set.update()` is a real method and would turn into a false write.
        while isinstance(value, ast.Call) and isinstance(value.func, ast.Name) \
                and value.func.id in {"list", "tuple", "sorted", "reversed"} and len(value.args) == 1:
            value = value.args[0]
        if not isinstance(value, ast.Call):
            return None
        f = value.func
        if isinstance(f, ast.Name) and f.id[:1].isupper() and f.id not in _NON_ORM_CLASSES:          # Model(...)
            return f.id
        m, _ = _orm_model_method(f)                                 # Model.objects.<method>(...)
        if m and m[:1].isupper():
            return m                # skip a lowercase receiver (`table_class.objects.get()`): it's a
                                    # runtime-chosen model, not a class — don't propagate it as a type
                                    # that a later `.save()` would then write to a table named `table_class`
        if isinstance(f, ast.Name) and f.id in {"get_object_or_404", "get_list_or_404"} \
                and value.args and isinstance(value.args[0], ast.Name) \
                and value.args[0].id[:1].isupper():                 # get_object_or_404(Model, …)
            return value.args[0].id
        return None


def _orm_model_method(f, dotted=False):
    """Match Model.objects.method — return (Model, method). `dotted=True` also matches an attribute
    receiver and returns it dotted (`self.model.objects.x` → "self.model") for the caller to resolve."""
    # f is Attribute like  <...>.method ; walk down looking for `.objects`
    if not isinstance(f, ast.Attribute):
        return None, None
    method = f.attr
    cur = f.value
    while isinstance(cur, ast.Call):
        cur = cur.func.value if isinstance(cur.func, ast.Attribute) else None
    # cur should be Attribute `<Model>.objects` or Name via manager
    if isinstance(cur, ast.Attribute) and cur.attr == "objects" and isinstance(cur.value, ast.Name):
        return cur.value.id, method
    if dotted and isinstance(cur, ast.Attribute) and cur.attr == "objects" \
            and isinstance(cur.value, ast.Attribute) and _root_name(cur.value) is not None:
        return _dotted(cur.value), method          # a pure name chain only (not `x().model.objects`)
    return None, None


def _subscript_objects(f):
    """`MAP[k].objects.<method>` → (the subscript, method); else (None, None). Like
    `_orm_model_method`, walking down through chained calls to the `.objects` receiver."""
    if not isinstance(f, ast.Attribute):
        return None, None
    cur = f.value
    while isinstance(cur, ast.Call):
        cur = cur.func.value if isinstance(cur.func, ast.Attribute) else None
    if isinstance(cur, ast.Attribute) and cur.attr == "objects" and isinstance(cur.value, ast.Subscript):
        return cur.value, f.attr
    return None, None


# ---- return-type inference ------------------------------------------------------------
# Methods that hand back the SAME model as their receiver (a queryset of it, or an instance), so
# `qs.filter(...).order_by(...).first()` on a typed `qs` is still that model. Deliberately NOT values()/
# values_list() (dicts/tuples), count()/exists() (scalars), update()/delete() (row counts).
_SAME_MODEL_METHODS = {"filter", "exclude", "all", "order_by", "distinct", "select_related",
                       "prefetch_related", "using", "select_for_update", "only", "defer", "annotate",
                       "reverse", "none", "first", "last", "get", "latest", "earliest", "create"}
_INSTANCE_METHODS = {"get", "first", "last", "latest", "earliest", "create"}   # hand back one row
_VALIDATION_ENTRY = {"is_valid", "full_clean", "validate"}      # entry points of Django forms / DRF serializers
_CTOR_IMPLICIT = ("__init__", "__getitem__", "__iter__")       # what runs once a repo container is built and used
_FORM_BASES = {"Form", "ModelForm", "BaseForm", "BaseModelForm"}  # Django forms: __init__ sets field querysets
_VALIDATORS = {"clean", "validate"}
_VALIDATOR_PREFIXES = ("clean_", "validate_")
_AGG_FUNCS = {"Count", "Sum", "Avg", "Min", "Max"}
RET_DEPTH = 3                     # helper → helper hops followed to resolve a returned value
_NON_MODEL_RETURN_SUFFIXES = NON_MODEL_SUFFIXES + ("Response", "Exception", "Error")
_MODEL_BASES = {"AbstractUser", "AbstractBaseUser"}


def _chain_root(expr):
    """Strip same-model queryset methods: `qs.filter(...).order_by(...).first()` → `qs`."""
    while isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute) \
            and expr.func.attr in _SAME_MODEL_METHODS:
        expr = expr.func.value
    return expr


def _expr_model(expr, var_types):
    """The model an expression evaluates to (an instance, or a queryset of it), else None: an ORM chain /
    model ctor / get_object_or_404 (`_model_of`), or a typed variable — bare (`return group`), indexed
    (`qs[0]`), or through same-model queryset methods (`qs.filter(...).order_by(...).first()`)."""
    m = FactCollector._model_of(expr)
    if m:
        return m
    if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name) \
            and expr.func.id in {"get_object_or_404", "get_list_or_404"} and expr.args:
        return _expr_model(expr.args[0], var_types)        # `get_object_or_404(q, ...)` with a typed queryset
    cur = _chain_root(expr)
    if isinstance(cur, ast.Subscript):
        cur = cur.value
    key = _receiver_key(cur)
    return var_types.get(key) if key else None


# Models that ship with Django or a common app, so no repo class defines them. {name: SQL table}
# shortcut: fixed list of documented Django / allauth / guardian models; a project's own class of the same name wins.
EXTERNAL_MODELS = {
    "User": "auth_user", "Group": "auth_group", "Permission": "auth_permission",
    "ContentType": "django_content_type", "Session": "django_session", "LogEntry": "django_admin_log",
    "Site": "django_site", "Migration": "django_migrations",
    "SocialAccount": "socialaccount_socialaccount", "SocialApp": "socialaccount_socialapp",
    "SocialToken": "socialaccount_socialtoken", "EmailAddress": "account_emailaddress",
    "UserObjectPermission": "guardian_userobjectpermission", "GroupObjectPermission": "guardian_groupobjectpermission",
}
_EXTERNAL_MODEL_MODULES = ("django.contrib", "allauth", "guardian")
# `session: Session` is far more often a DB session (SQLAlchemy/SQLModel) than django's session row: never a type
_NOT_A_TYPE = {"Session"}


def _is_external_model(index, name, file=None):
    """A Django/allauth model no repo class shadows. With `file`, it must also be imported from one of those packages
    (an annotation `user: User` could be anything); without it (`X.objects`, `model = X`) the usage already proves it."""
    if name not in EXTERNAL_MODELS or index.find_class(name)[0] is not None:
        return False
    if file is None:
        return True
    if name in _NOT_A_TYPE:
        return False
    return any(m.startswith(_EXTERNAL_MODEL_MODULES) for (m, _o, _l) in index.from_imports.get(file, {}).get(name, ()))


def _annotated_aliases(index):
    """{alias: first type} for module-level `CurrentUser = Annotated[User, Depends(get_current_user)]`."""
    m = index.__dict__.get("_annotated_alias_map")
    if m is None:
        m = {}
        for path in index._iter_py():
            try:
                src = index.source(path)
            except Exception:
                continue
            if "Annotated" not in src:
                continue
            for a, t in re.findall(r"^(\w+)\s*(?::[^=\n]+)?=\s*Annotated\[\s*([A-Za-z_][\w.]*)", src, re.M):
                m.setdefault(a, t.split(".")[-1])
        index._annotated_alias_map = m
    return m


_SA_STMTS = {"select": "read", "insert": "write", "update": "write", "delete": "write"}
_SA_CONSUMERS = {"execute", "scalars", "scalar", "paginate", "first_or_404", "one_or_404"}


def _sa_stmt(node, known=None):
    """(Model, read|write) of a SQLAlchemy statement: `select(User)`, `sa.select(User.id).where(...)`,
    `sa.update(Post).values(...)`, `select(func.count()).select_from(Post)`, or a chain on a variable that holds
    one (`known`: name -> statement). None for anything else."""
    model = None
    while isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr not in _SA_STMTS:
        if node.func.attr == "select_from" and node.args and isinstance(node.args[0], ast.Name):
            model = model or node.args[0].id
        node = node.func.value                             # down the chain to the select(...) it starts from
    if isinstance(node, ast.Name):
        return (known or {}).get(node.id)
    if not isinstance(node, ast.Call):
        return None
    f = node.func
    name = f.id if isinstance(f, ast.Name) else (f.attr if isinstance(f, ast.Attribute) else "")
    if name not in _SA_STMTS:
        return None
    arg = node.args[0] if node.args else None
    if isinstance(arg, ast.Attribute):                     # select(User.id) reads User
        arg = arg.value
    if isinstance(arg, ast.Name) and _class_like(arg.id):
        model = arg.id
    return (model, _SA_STMTS[name]) if model and _class_like(model) else None


def _class_like(name):
    """`User`, not `CART_SESSION_ID`: Django's `request.session.get(KEY)` is a session read, not a model."""
    return name[:1].isupper() and not name.isupper()


def _ctor_name(expr):
    """`X(...)` / `mod.X(...)` → "X" (a Capitalized call: a class being instantiated), else None."""
    if not isinstance(expr, ast.Call):
        return None
    f = expr.func
    n = f.id if isinstance(f, ast.Name) else (f.attr if isinstance(f, ast.Attribute) else "")
    return n if n[:1].isupper() else None


def _is_model(index, name, _stack=()):
    """True if `name` is a repo class that is (or inherits from) a Django model. Bases from outside the
    repo count when they look like one (`models.Model`, `TimeStampedModel`, `AbstractUser`). Memoized."""
    memo = index.__dict__.setdefault("_is_model_memo", {})
    if name in memo:
        return memo[name]
    cls, _ = index.find_class(name)
    ok = False
    if cls is not None and name not in _stack:
        for b in cls.bases:
            bn = b.id if isinstance(b, ast.Name) else getattr(b, "attr", "")
            if bn.endswith("Model") or bn in _MODEL_BASES or (bn and _is_model(index, bn, _stack + (name,))):
                ok = True
                break
    memo[name] = ok
    return ok


def _get_model_name(index, expr):
    """The repo model `apps.get_model("<app_label>", "<ModelName>")` loads, else None.
    shortcut: two string literals only (not `"shop.Order"`), and the app label is not read, so two models with one
    name are not told apart."""
    if index is None or not isinstance(expr, ast.Call) or len(expr.args) != 2 \
            or not isinstance(expr.func, ast.Attribute) or expr.func.attr != "get_model" \
            or _dotted(expr.func.value).split(".")[-1] != "apps" or _const_str(expr.args[0]) is None:
        return None
    name = _const_str(expr.args[1])
    return name if name and _is_model(index, name) else None


def _find_method(index, cls_name, meth, _stack=()):
    """(def, file) of `meth` on repo class `cls_name`, searching up its bases; else (None, None)."""
    cls, cfile = index.find_class(cls_name)
    if cls is None or cls_name in _stack:
        return None, None
    for m in cls.body:
        if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef)) and m.name == meth:
            return m, cfile
    for b in cls.bases:
        bn = b.id if isinstance(b, ast.Name) else getattr(b, "attr", "")
        if bn:
            hit = _find_method(index, bn, meth, _stack + (cls_name,))
            if hit[0] is not None:
                return hit
    return None, None


# ---- injected models ------------------------------------------------------------------
# A model can reach `.objects` through an attribute instead of its name: a class attribute (`class
# JobList(View): model = Job` → `self.model.objects`), or a config object built with it (`SPEC = QueueSpec(
# model=M)`, `svc = Service(Article)` whose `__init__` stores `self.Article = article_model`). A binding is
# `"self.model" → "Job"` or `"self.spec" → ("QueueSpec", {"model": "M"})`, made ONLY on a static chain to a
# repo model — anything else stays an honest `<instance>` (a wrong table is worse than a miss).

def _name_of(expr):
    """`X` / `mod.X` → "X", else None."""
    if isinstance(expr, ast.Name):
        return expr.id
    return expr.attr if isinstance(expr, ast.Attribute) else None


def _plain_dataclass_fields(index, cls, cfile):
    """Positional fields of an ordinary dataclass, or none if its layout is not statically clear."""
    # shortcut: inherited fields, special annotations, custom defaults/decorators and nonstandard
    # init options need a fuller dataclass model; leave those positional bindings unresolved.
    if cls.bases or len(cls.decorator_list) != 1:
        return []
    decorator = cls.decorator_list[0]
    target = decorator.func if isinstance(decorator, ast.Call) else decorator
    aliases = index.import_aliases.get(cfile, {})
    if isinstance(target, ast.Name):
        imports = index.from_imports.get(cfile, {}).get(target.id, [])
        if not imports or any(imp != ("dataclasses", "dataclass", 0) for imp in imports):
            return []
    elif not (isinstance(target, ast.Attribute) and target.attr == "dataclass"
              and isinstance(target.value, ast.Name) and target.value.id == "dataclasses"):
        return []
    if isinstance(decorator, ast.Call) and (decorator.args or any(
            kw.arg is None or
            kw.arg == "init" and not (isinstance(kw.value, ast.Constant) and kw.value.value is True) or
            kw.arg == "kw_only" and not (isinstance(kw.value, ast.Constant) and kw.value.value is False)
            for kw in decorator.keywords)):
        return []
    fields = []
    for st in cls.body:
        if not isinstance(st, ast.AnnAssign):
            continue
        if not isinstance(st.target, ast.Name) or not st.simple:
            return []
        annotation = st.annotation
        if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
            try:
                annotation = ast.parse(annotation.value, mode="eval")
            except SyntaxError:
                return []
        if any(aliases.get(_name_of(n), _name_of(n)) in {"ClassVar", "InitVar", "KW_ONLY"}
               for n in ast.walk(annotation)):
            return []
        if st.value is not None and not isinstance(st.value, ast.Constant):
            return []
        fields.append(st.target.id)
    return fields


def _ctor_binding(index, call, arg_model=None):
    """`Cls(...)` on a repo class → (Cls, {field: model}) for the args that are repo models: by kwarg name
    or positional field order for a plain dataclass without `__init__`, else through `__init__`'s `self.<field> = <param>`.
    `arg_model(expr)` resolves a caller-local variable to a model. None when Cls isn't a repo class."""
    cls = _ctor_name(call)
    if not cls:
        return None
    cls_node, cfile = index.find_class(cls)
    if cls_node is None:
        return None

    def model_of(e):
        n = _name_of(e)
        if n and _is_model(index, n):
            return n
        return arg_model(e) if arg_model else None
    init, _ = _find_method(index, cls, "__init__")
    fields = {}
    if init is None:
        for name, arg in zip(_plain_dataclass_fields(index, cls_node, cfile), call.args):
            if isinstance(arg, ast.Starred):
                break
            m = model_of(arg)
            if m:
                fields[name] = m
        for kw in call.keywords:
            m = model_of(kw.value) if kw.arg else None
            if m:
                fields[kw.arg] = m
    else:
        params = [a.arg for a in init.args.posonlyargs + init.args.args][1:]
        bound = {p: model_of(a) for p, a in zip(params, call.args)}
        bound.update({kw.arg: model_of(kw.value) for kw in call.keywords if kw.arg})
        for st in ast.walk(init):
            if isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Attribute) \
                    and isinstance(st.targets[0].value, ast.Name) and st.targets[0].value.id == "self":
                v = st.value
                m = bound.get(v.id) if isinstance(v, ast.Name) and v.id in bound else model_of(v)
                if m:
                    fields[st.targets[0].attr] = m
    return cls, fields


def _class_bindings(index, cls, cfile, _stack=()):
    """`self.<attr>` / `cls.<attr>` bindings a class body declares, its repo bases' first (nearest wins):
    `model = Job`, `spec = SPEC_X` (a config const), `spec = Cfg(model=M)`."""
    memo = index.__dict__.setdefault("_class_bindings_memo", {})
    if not _stack and id(cls) in memo:
        return memo[id(cls)]
    out = {}
    if cls.name in _stack:
        return out
    for b in cls.bases:
        bn = _name_of(b)
        bcls, bfile = index.find_class(bn, near=cfile) if bn else (None, None)
        if bcls is not None and bcls is not cls:
            out.update(_class_bindings(index, bcls, bfile, _stack + (cls.name,)))
    for st in cls.body:
        if isinstance(st, ast.Assign) and len(st.targets) == 1:
            tgt, v = st.targets[0], st.value
        elif isinstance(st, ast.AnnAssign) and st.value is not None:
            tgt, v = st.target, st.value
        else:
            continue
        if not isinstance(tgt, ast.Name):
            continue
        n = _name_of(v)
        if n and _is_model(index, n):
            b = n
        elif n:
            b = index.instance_const(n, near=cfile)
        else:
            b = _ctor_binding(index, v) if isinstance(v, ast.Call) else None
        if b:
            out[f"self.{tgt.id}"] = out[f"cls.{tgt.id}"] = b
    if not _stack:
        memo[id(cls)] = out
    return out


def _bind_sig(bindings):
    """Stable text form of a binding set — part of a follow key, so one helper reached with two
    different config objects is analyzed for each."""
    if not bindings:
        return ""
    return "|" + repr(sorted((k, v if isinstance(v, str) else (v[0], sorted(v[1].items())))
                             for k, v in bindings.items()))


def _own_returns(fn):
    """`return` statements of `fn` itself — not of closures / lambdas / classes nested inside it."""
    stack = list(fn.body)
    while stack:
        n = stack.pop()
        if isinstance(n, ast.Return):
            yield n
        if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            stack.extend(ast.iter_child_nodes(n))


def _class_union(index, expr, file):
    """Sorted tuple of repo models `expr` evaluates to *as a class* — `A`, `A if x else B`, or a
    dict-of-models subscript; `()` when it isn't one of those or either branch is unknown."""
    if isinstance(expr, ast.Name) and _is_model(index, expr.id):
        return (expr.id,)
    if isinstance(expr, ast.IfExp):
        a = _class_union(index, expr.body, file)
        b = _class_union(index, expr.orelse, file)
        if not a or not b:
            return ()
        return tuple(sorted(set(a) | set(b)))
    if isinstance(expr, ast.Subscript) and isinstance(expr.value, ast.Name):
        return index.model_map(expr.value.id, near=file)
    return ()


def _return_classes(index, fn, ffile):
    """Sorted tuple of repo models `fn` returns as classes across every return; `()` if any return
    isn't a class union (so a mixed helper stays unknown). Memoized, with recursion guard."""
    memo = index.__dict__.setdefault("_ret_cls_memo", {})
    if id(fn) in memo:
        return memo[id(fn)]
    memo[id(fn)] = ()
    out = set()
    for r in _own_returns(fn):
        if r.value is None:
            continue
        u = _class_union(index, r.value, ffile)
        if not u:
            memo[id(fn)] = ()
            return ()
        out.update(u)
    memo[id(fn)] = tuple(sorted(out))
    return memo[id(fn)]


def _return_model(index, fn, ffile, owner, depth):
    """Return-type inference: the ONE model a repo function hands back across its `return`s, else None.
    Error-path returns (`Response(status=404)`, None, a dict) don't count, so
    `try: return Campaign.objects.get(pk=pk)` / `except …: return Response(404)` is a Campaign. Two
    different models → None (ambiguous — stay conservative). The body is walked with a fresh collector
    so a local `qs = M.objects…; return qs.first()` resolves through `qs`. Memoized per def; depth-capped."""
    memo = index.__dict__.setdefault("_ret_memo", {})
    if id(fn) in memo:
        return memo[id(fn)]
    memo[id(fn)] = None                                         # recursion guard
    declared = _anno_model(getattr(fn, "returns", None))        # `-> Check` / `-> Check | None` is exact
    if declared and _is_model(index, declared):
        memo[id(fn)] = declared
        return declared
    known = index.__dict__.get("_known_models")
    if known is None:
        known = index.__dict__["_known_models"] = set(index.classes)
    c = FactCollector(_rel(index, ffile), consts=index.consts_for(ffile), class_models=index.class_models,
                      self_type=owner, known_models=known, index=index, ret_depth=depth + 1)
    c.visit(fn)
    models = set()
    for r in _own_returns(fn):
        if r.value is None:
            continue
        ctor = _ctor_name(r.value)
        if ctor:                                                # a bare `X(...)`: only a repo MODEL counts
            m = ctor if _is_model(index, ctor) else None
        else:
            m = c._value_model(r.value)
            if m and (m.endswith(_NON_MODEL_RETURN_SUFFIXES)
                      or (index.find_class(m)[0] is not None and not _is_model(index, m))):
                m = None                                        # a typed Helper / Response var, not a table
        if m:
            models.add(m)
    memo[id(fn)] = models.pop() if len(models) == 1 else None
    return memo[id(fn)]


def _return_tuple(index, fn, ffile, owner, depth):
    """Per-position models of a function that returns a tuple (`-> tuple[Check, bool]`, or `return check, rw`
    in every return): a list like [Check, None], else None. Positions that disagree between returns stay None."""
    memo = index.__dict__.setdefault("_ret_tuple_memo", {})
    if id(fn) in memo:
        return memo[id(fn)]
    memo[id(fn)] = None
    ann = getattr(fn, "returns", None)
    if isinstance(ann, ast.Subscript) and _dotted(ann.value).split(".")[-1] in {"tuple", "Tuple"}:
        cols = [m if m and _is_model(index, m) else None for m in map(_anno_model, _anno_args(ann))]
        memo[id(fn)] = cols if any(cols) else None
        return memo[id(fn)]
    known = index.__dict__.get("_known_models")
    if known is None:
        known = index.__dict__["_known_models"] = set(index.classes)
    c = FactCollector(_rel(index, ffile), consts=index.consts_for(ffile), class_models=index.class_models,
                      self_type=owner, known_models=known, index=index, ret_depth=depth + 1)
    c.visit(fn)
    cols = None
    for r in _own_returns(fn):
        if not isinstance(r.value, ast.Tuple):
            continue
        row = []
        for e in r.value.elts:
            m = c._value_model(e)
            row.append(m if m and not m.endswith(_NON_MODEL_RETURN_SUFFIXES) and _is_model(index, m) else None)
        if cols is None:
            cols = row
        elif len(cols) == len(row):
            cols = [a if a == b else None for a, b in zip(cols, row)]
        else:
            cols = None
            break
    memo[id(fn)] = cols if cols and any(cols) else None
    return memo[id(fn)]


# ---- raw SQL --------------------------------------------------------------------------
# Table extraction for DB access that bypasses the ORM (a `cursor.execute(sql)` or `.raw(sql)`).
_SQL_COMMENT_RE = re.compile(r"--[^\n]*|/\*.*?\*/", re.S)          # strip -- line and /* */ comments
_SQL_WRITE_RE = re.compile(r'\b(?:insert\s+into|update|delete\s+from)\s+[`"\[]?([\w.]+)', re.I)
_SQL_READ_RE = re.compile(r'\b(?:from|join)\s+[`"\[]?([\w.]+)', re.I)
# CTE names: `WITH x AS (…), y AS (…)`. A later `FROM x`/`JOIN x` references the CTE, NOT a table —
# excluding these stops the query-local alias being hallucinated as a real table.
_SQL_CTE_RE = re.compile(r'(?:\bwith\s+|,\s*)([`"\[]?\w+[`"\]]?)\s+as\s*\(', re.I)
_SQL_STOPWORDS = {"select", "dual", "lateral", "only", "where", "values", "set"}

# High-confidence PII column names to scan for inside raw SQL (a `SELECT u.email …` reads PII the ORM
# lens would otherwise miss). Curated to avoid collisions (`address`/`pan`/`card` are too ambiguous as
# bare SQL tokens); `\b` bounds each so `email` in `email_verified` / `user.email` behaves correctly.
_SQL_PII_COLS = ("user_email", "billing_email", "email", "phone_number", "mobile_number",
                 "phone", "mobile", "password", "ssn", "aadhaar", "aadhar",
                 "date_of_birth", "dob", "card_number", "pan_number", "passport")
_SQL_PII_RE = re.compile(r"\b(" + "|".join(_SQL_PII_COLS) + r")\b", re.I)


def _extract_sql(arg, str_vars):
    """The SQL string behind an execute()/raw() first arg: a literal, an f-string, a module constant
    (`_SQL`, seeded into str_vars), or a `text("…")` wrapper. None when nothing static resolves."""
    if isinstance(arg, ast.Call) and isinstance(arg.func, ast.Name) \
            and arg.func.id == "text" and arg.args:
        arg = arg.args[0]                                 # SQLAlchemy text("…")
    return _fold_str(arg, str_vars)


def _clean_table(tok):
    """Normalise a captured table token: strip quotes/backticks/brackets and any schema prefix. None
    for a `{placeholder}`, a non-identifier, or a SQL keyword that slipped past the clause match."""
    tok = tok.strip().strip('`"[]').split(".")[-1]        # "schema"."table" → table
    if not tok or "{" in tok or not re.match(r"^\w+$", tok):
        return None
    if tok.lower() in _SQL_STOPWORDS:
        return None
    return tok


def _sql_tables(sql):
    """(table, kind) pairs from a raw SQL string — writes from INSERT/UPDATE/DELETE, reads from
    FROM/JOIN. Comment-stripped and subquery-aware (a `FROM (subquery)` opener has no identifier to
    capture, so it's skipped). Conservative: only fires when the string actually looks like SQL, and
    a token it can't pin to a bare identifier is dropped, never guessed. A table that is both written
    and read is reported once, as a write."""
    if not sql:
        return []
    if not any(k in sql.lower() for k in ("select", "insert", "update", "delete")):
        return []
    sql = _SQL_COMMENT_RE.sub(" ", sql)
    ctes = {_clean_table(m.group(1)) for m in _SQL_CTE_RE.finditer(sql)}   # query-local, not tables
    ctes.discard(None)
    out, seen = [], set()
    for m in _SQL_WRITE_RE.finditer(sql):
        t = _clean_table(m.group(1))
        if t and t not in ctes and t not in seen:
            seen.add(t)
            out.append((t, "write"))
    for m in _SQL_READ_RE.finditer(sql):
        t = _clean_table(m.group(1))
        if t and t not in ctes and t not in seen:
            seen.add(t)
            out.append((t, "read"))
    return out


def _is_session_receiver(node) -> bool:
    """A SQLAlchemy Session-like receiver: `session`, `db.session`, `async_session`, `*_session`.
    Used to tell `session.add(obj)` (a DB write) apart from Django's m2m `related.add(obj)`."""
    if isinstance(node, ast.Name):
        return node.id == "session" or node.id.endswith("_session")
    if isinstance(node, ast.Attribute):
        return node.attr == "session" or node.attr.endswith("_session")
    return False


def _is_non_orm_receiver(node) -> bool:
    """True for `.save()/.delete()` receivers that are NOT the ORM: `cache`, `request.session`,
    `caches['default']`, storage — so we don't record them as DB writes."""
    if isinstance(node, ast.Name):
        return node.id in NON_ORM_RECEIVERS
    if isinstance(node, ast.Attribute):
        return node.attr in NON_ORM_RECEIVERS        # request.session, self.cache
    if isinstance(node, ast.Subscript):
        return _is_non_orm_receiver(node.value)       # caches['default']
    return False


def _is_cache_receiver(node) -> bool:
    """True for a Django cache receiver: `cache`, `caches['default']`, or `self.cache`."""
    if isinstance(node, ast.Name):
        return node.id in {"cache", "caches"}
    if isinstance(node, ast.Attribute):
        return node.attr in {"cache", "caches"}
    if isinstance(node, ast.Subscript):
        return _is_cache_receiver(node.value)
    return False


def _cache_key(node: ast.Call, str_vars: dict) -> str:
    """The cache key (first arg) folded to a string, `{var}` if it's a variable, or '' if none."""
    if not node.args:
        return ""
    return _fold_str(node.args[0], str_vars) or _placeholder(node.args[0])


# bare mail helpers (django.core.mail); an object built from one of these ctors sends mail with `.send()`
_MAIL_FUNCS = {"send_mail", "send_mass_mail", "mail_admins", "mail_managers"}
_MAIL_CTORS = {"EmailMessage": {"send"}, "EmailMultiAlternatives": {"send"}, "Mail": {"send", "send_message"}}


# what builds an outside client (not what a call returns: `r = requests.post(..)` is a RESPONSE, `r.json()` no egress)
_CLIENT_FACTORIES = {"client", "resource", "Session", "Client", "AsyncClient", "ClientSession", "SMTP", "SMTP_SSL",
                     "LMTP", "StripeClient", "SendGridAPIClient", "SendGridClient", "WebClient", "AsyncWebClient"}


# Kafka producers: library -> (class, the methods that publish; the topic is their first argument)
_KAFKA_PRODUCERS = {"kafka": ("KafkaProducer", {"send"}), "confluent_kafka": ("Producer", {"produce"})}


_CLIENT_SETUP = {"close", "aclose", "mount", "quit", "set_debuglevel", "attach", "attach_alternative", "headers",
                 "cookies", "auth", "verify", "set_cookie", "get_credentials"}      # configuring or closing a client sends nothing


_HTTP_CLIENT_BASES = {"requests": {"Session"}, "requests.sessions": {"Session"}, "httpx": {"Client", "AsyncClient"},
                      "aiohttp": {"ClientSession"}, "aiohttp.client": {"ClientSession"},
                      "urllib3": {"PoolManager", "HTTPConnectionPool", "HTTPSConnectionPool"},
                      "urllib3.poolmanager": {"PoolManager"},
                      "urllib3.connectionpool": {"HTTPConnectionPool", "HTTPSConnectionPool"}}
# Elasticsearch / OpenSearch calls, recognised by their shape: the clients hide behind cached factories
# (`get_es_client()`, `Registry.get_client()`) that no type flows out of
_ES_LIBS = {"elasticsearch", "elasticsearch7", "elasticsearch8", "elasticsearch_dsl", "opensearchpy", "opensearch_dsl"}
_ES_QUERY = {"search", "count", "msearch", "delete_by_query", "update_by_query", "search_template", "field_caps"}
_ES_SCROLL = {"scroll", "clear_scroll"}
_ES_DOC = {"get", "update", "delete", "exists", "create", "termvectors", "explain"}
# what a repo-built client sends with; anything else on it (merge_environment_settings, mount) is local work
_HTTP_VERBS = {"get", "post", "put", "patch", "delete", "head", "options", "request", "send", "urlopen", "stream"}


def _http_lib(index, name, file, _stack=()):
    """The HTTP library ("requests", "httpx", "aiohttp", "urllib3") whose client class `name` is, seen from `file`:
    imported from that library, or a repo class subclassing one at any depth (sentry's SafeSession → Session →
    requests.Session). A name imported from any other library (sqlalchemy's Session) is not one."""
    for module, orig, level in index.from_imports.get(file, {}).get(name, ()):
        # the library itself first: sentry has slack/requests/ and discord/requests/ packages, so a repo dir
        # named `requests` must not hide `from requests import Session`
        if not level and orig in _HTTP_CLIENT_BASES.get(module, ()):
            return module.split(".")[0]
        if not level and not index.is_repo_module(module):
            return None
    memo = index.__dict__.setdefault("_http_lib_memo", {})
    if (name, file) in memo:
        return memo[(name, file)]
    memo[(name, file)] = None                       # a cycle through the bases finds nothing
    cls, cfile = index.find_class(name, near=file)
    if cls is not None and cfile != file and not index.from_imports.get(file, {}).get(name):
        cls = None              # neither defined nor imported in `file`: a same-named class elsewhere is a guess
    lib = None
    if cls is not None and name not in _stack:
        for b in cls.bases:
            if isinstance(b, ast.Attribute) and isinstance(b.value, ast.Name):           # requests.Session
                lib = b.value.id if b.attr in _HTTP_CLIENT_BASES.get(b.value.id, ()) else None
            elif isinstance(b, ast.Name):
                lib = _http_lib(index, b.id, cfile, _stack + (name,))
            if lib:
                break
    memo[(name, file)] = lib
    return lib


def _anno_http(index, ann, file):
    """The HTTP library behind a type annotation: `session: SafeSession`, `s: requests.Session`, `-> "SafeSession"`.
    Optional and union members may carry the same client type."""
    if isinstance(ann, ast.Subscript):
        wrapper = _dotted(ann.value)
        if wrapper in ("Optional", "typing.Optional"):
            return _anno_http(index, ann.slice, file)
        if wrapper in ("Union", "typing.Union") and isinstance(ann.slice, ast.Tuple):
            for member in ann.slice.elts:
                lib = _anno_http(index, member, file)
                if lib:
                    return lib
    if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
        return _anno_http(index, ann.left, file) or _anno_http(index, ann.right, file)
    if isinstance(ann, ast.Constant) and isinstance(ann.value, str) and ann.value.isidentifier():
        return _http_lib(index, ann.value, file)
    if isinstance(ann, ast.Attribute) and isinstance(ann.value, ast.Name):
        return ann.value.id if ann.attr in _HTTP_CLIENT_BASES.get(ann.value.id, ()) else None
    return _http_lib(index, ann.id, file) if isinstance(ann, ast.Name) else None


def _client_of(call, index=None, file=None):
    """(label root, only these methods | None) when `call` builds an object that talks to the outside:
    `boto3.client(..)`, `requests.Session()`, `smtplib.SMTP(..)`, `EmailMessage(..)`. Else None."""
    if not isinstance(call, ast.Call):
        return None
    f = call.func
    if isinstance(f, ast.Attribute):
        root = _root_name(f.value)
        if root in EXTERNAL_ROOTS and f.attr in _CLIENT_FACTORIES:
            return root, None
    name = f.id if isinstance(f, ast.Name) else getattr(f, "attr", "")
    if isinstance(f, ast.Name) and index is not None:
        for module, original, level in index.from_imports.get(file, {}).get(name, ()):
            if not level and module in ('twilio.rest',) and original in ('Client',):
                return "twilio", None
            if not level and module in ('slack_sdk', 'slack_sdk.web', 'slack_sdk.web.client', 'slack_sdk.web.async_client') and original in ('WebClient', 'AsyncWebClient'):
                return "slack_sdk", None
    if name in _MAIL_CTORS and (index is None or index.find_class(name)[0] is None):
        return "mail", _MAIL_CTORS[name]
    return None


def _receiver_key(node):
    """var_types lookup key for a `.save()/.delete()` receiver: a bare name, or a dotted `self.x`."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return _dotted(node)                          # self.instance -> "self.instance"
    return None


def _is_none(node):
    return isinstance(node, ast.Constant) and node.value is None


def _anno_args(ann):
    """The type arguments of a subscripted annotation (`tuple[A, B]` → [A, B]), tolerating ast.Index."""
    sl = ann.slice
    if sl.__class__.__name__ == "Index":                    # Python <3.9
        sl = sl.value
    return list(sl.elts) if isinstance(sl, ast.Tuple) else [sl]


def _anno_model(ann):
    """A model name from a type annotation (`obj: EntityLock`, `models.Foo`, or a `"Foo"` forward
    ref), or None. Uppercase-first heuristic — a builtin like `str`/`int` is ignored. Looks through
    `Optional[X]`, `X | None`, `Union[X, None]` and `QuerySet[X]` (a queryset of X is typed as X)."""
    if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
        sides = [x for x in (ann.left, ann.right) if not _is_none(x)]
        return _anno_model(sides[0]) if len(sides) == 1 else None
    if isinstance(ann, ast.Subscript):
        if _dotted(ann.value).split(".")[-1] in {"Optional", "QuerySet", "Union"}:
            args = [x for x in _anno_args(ann) if not _is_none(x)]
            return _anno_model(args[0]) if len(args) == 1 else None
        return None
    if isinstance(ann, ast.Name) and ann.id[:1].isupper():
        return ann.id
    if isinstance(ann, ast.Attribute) and ann.attr[:1].isupper():
        return ann.attr
    if isinstance(ann, ast.Constant) and isinstance(ann.value, str):
        try:                                          # a forward ref is an expression in a string:
            inner = ast.parse(ann.value.strip(), mode="eval").body       # "Foo" / "Optional[Foo]" / "QuerySet[Foo]"
        except SyntaxError:
            return None
        return _anno_model(inner)
    return None


def _root_name(node):
    while isinstance(node, ast.Attribute):
        node = node.value
    return node.id if isinstance(node, ast.Name) else None


def _subscript_key(node: ast.Subscript):
    """The constant string key of `x['key']`, tolerating the pre-3.9 ast.Index wrapper."""
    s = node.slice
    if s.__class__.__name__ == "Index":     # Python <3.9 compatibility
        s = s.value
    return _const_str(s)


def _sink_label(f):
    """If a call's callee `f` is a known egress sink, its label — else None.
    Sinks: an external client call, a Celery dispatch, a logging call, or an HTTP Response()."""
    if isinstance(f, ast.Attribute):
        root = _root_name(f.value)
        if _is_egress_root(root, f.attr):               # any call on a network/SDK root is egress
            return f"{root}.{f.attr}"
        if f.attr in {"delay", "apply_async"}:
            return f"celery.{f.attr}"
        if f.attr == "send_task":
            return "celery.send_task"
        if f.attr in LOG_METHODS and root in LOG_ROOTS:
            return f"log.{f.attr}"
    if isinstance(f, ast.Name):
        if f.id == "send_task":
            return "celery.send_task"
        if f.id == "print":
            return "log.print"
        if f.id in RESPONSE_CALLS:
            return "response"
    return None


def _fold_str(node, str_vars: dict) -> Optional[str]:
    """Best-effort static value of a string expression: literals, local vars (from `str_vars`),
    `a + b` concatenation, and f-strings. Parts we can't pin down (a `settings.X`, an unknown name)
    become a readable `{NAME}` placeholder — honest, not a guess. Returns None when nothing at all
    is resolvable, so callers can fall back to `?`."""
    if node is None:
        return None
    s = _const_str(node)
    if s is not None:
        return s
    if isinstance(node, ast.Name):
        return str_vars.get(node.id)
    if isinstance(node, ast.Attribute):               # settings.SESSION_DOMAIN_NAME → {SESSION_DOMAIN_NAME}
        return "{" + node.attr + "}"
    if isinstance(node, ast.JoinedStr):               # f'{prefix}/send'
        out = []
        for part in node.values:
            if isinstance(part, ast.Constant):
                out.append(str(part.value))
            elif isinstance(part, ast.FormattedValue):
                out.append(_fold_str(part.value, str_vars) or _placeholder(part.value))
            else:
                out.append("{?}")
        return "".join(out)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _fold_str(node.left, str_vars)
        right = _fold_str(node.right, str_vars)
        if left is None and right is None:            # no literal/known anchor → stay honest "?"
            return None
        return (left or _placeholder(node.left)) + (right or _placeholder(node.right))
    if isinstance(node, ast.Call):
        f = node.func
        if isinstance(f, ast.Name) and f.id in {"str", "int"} and node.args:
            return _fold_str(node.args[0], str_vars) or _placeholder(node.args[0])   # str(pk) → {pk}
        if isinstance(f, ast.Attribute) and f.attr in {"format", "strip", "rstrip", "lstrip",
                                                        "lower", "upper"}:
            return _fold_str(f.value, str_vars)       # URL.format(pk=pk) → keep the "…/{pk}/…" template
        # os.getenv("X") / os.environ.get("X") / getenv("X") → {X} (the env var name, a readable host)
        is_env = (isinstance(f, ast.Attribute) and f.attr == "getenv") \
            or (isinstance(f, ast.Name) and f.id == "getenv") \
            or (isinstance(f, ast.Attribute) and f.attr == "get"
                and isinstance(f.value, ast.Attribute) and f.value.attr == "environ")
        if is_env and node.args:
            name = _const_str(node.args[0])
            if name:
                return "{" + name + "}"
    return None


def allows_anyone(item):
    """Does this auth item let anyone in? DRF ANDs a permission list: `[IsAuthenticated, AllowAnyOrReadScope]` still
    needs a login, so a list is open only when every class in it is an AllowAny (or it is empty)."""
    if item == "@login_not_required":
        return True
    key, _, rest = item.partition("=")
    if key in ("permission_classes", "DEFAULT_PERMISSION_CLASSES") and rest.startswith("[") and "]" in rest:
        try:                                                    # "[...] (inherited from Base)": the list only
            classes = ast.literal_eval(rest[:rest.index("]") + 1])
        except (ValueError, SyntaxError):
            return "AllowAny" in rest
        return all("AllowAny" in c for c in classes)            # [] is open too
    return "AllowAny" in item and not rest


def _perm_list_of(node):
    """`[Perm1, Perm2]` / `(Perm1,)` → ['Perm1', 'Perm2']; None if not a list/tuple of names."""
    if isinstance(node, (ast.List, ast.Tuple)):
        return [e.id if isinstance(e, ast.Name) else _dotted(e) for e in node.elts]
    return None


def _perm_expr(node, index):
    """A permission list: a literal `[Perm, …]`, `SOME_CONSTANT`, the settings default
    (`api_settings.DEFAULT_PERMISSION_CLASSES`) and `a + b` of those (label-studio); None if any part can't be read."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        a, b = _perm_expr(node.left, index), _perm_expr(node.right, index)
        return a + b if a is not None and b is not None else None
    lst = _perm_list_of(node)                                    # a literal [Perm, …]
    if lst is None and index is not None:
        if isinstance(node, ast.Name):
            lst = index.perm_consts.get(node.id)                 # resolve `= SOME_CONSTANT`
        elif isinstance(node, ast.Attribute) and node.attr == "DEFAULT_PERMISSION_CLASSES" \
                and index.default_permissions is not None and not index.drf_unreadable:
            lst = list(index.default_permissions)
    return lst


def _module_perm_consts(tree):
    """Module-level `NAME = [ ... ]` list constants, so `permission_classes = SOME_CONSTANT`
    resolves to the real classes instead of showing empty."""
    out = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                and isinstance(node.targets[0], ast.Name):
            lst = _perm_list_of(node.value)
            if lst is not None:
                out[node.targets[0].id] = lst
    return out


def _class_meta_model(classdef):
    """The `model = X` inside a class's inner `class Meta:` — the table a ModelSerializer/ModelForm
    actually writes to. Returns the model name or None."""
    for n in classdef.body:
        if isinstance(n, ast.ClassDef) and n.name == "Meta":
            for s in n.body:
                if isinstance(s, ast.Assign) and any(
                        isinstance(t, ast.Name) and t.id == "model" for t in s.targets):
                    if isinstance(s.value, ast.Name):
                        return s.value.id
                    if isinstance(s.value, ast.Attribute):
                        return s.value.attr
    return None


def _class_db_table(classdef):
    """The explicit `db_table = '...'` inside a model's inner `class Meta:` — the real SQL table
    name. Returns the table string or None (then callers fall back to Django's app_label_model)."""
    for n in classdef.body:
        if isinstance(n, ast.ClassDef) and n.name == "Meta":
            for s in n.body:
                if isinstance(s, ast.Assign) and any(
                        isinstance(t, ast.Name) and t.id == "db_table" for t in s.targets):
                    return _const_str(s.value)
    return None


def _class_tablename(classdef):
    """SQLAlchemy's `__tablename__ = '...'` class attribute — the real SQL table name for a
    declarative model (Flask-SQLAlchemy / SQLAlchemy). Returns the string or None."""
    for s in classdef.body:
        if isinstance(s, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "__tablename__" for t in s.targets):
            return _const_str(s.value)
    return None


def _class_manager(classdef):
    """The custom Manager class from a model's `objects = XManager()` — so `Model.objects.<custom>()`
    can be followed into that Manager's body. Returns the class name or None. Only a direct `objects =
    <Name>()` counts (the default manager); the default `models.Manager` gives no extra methods to
    follow, so a `models.Manager()` value (an Attribute call) is intentionally ignored."""
    for s in classdef.body:
        if isinstance(s, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "objects" for t in s.targets) \
                and isinstance(s.value, ast.Call) and isinstance(s.value.func, ast.Name):
            return s.value.func.id
    return None


# django-taggit / modelcluster: `tags = TaggableManager()` manages a tag table, never the model it sits on
_TAG_MANAGERS = {"TaggableManager", "ClusterTaggableManager"}


def _class_named_managers(classdef):
    """Names other than `objects` a model assigns a manager to: `active = ActiveManager()`, `objects2 =
    models.Manager()`, `published = PublishedQuerySet.as_manager()`, `live = Base.from_queryset(LiveQuerySet)()`."""
    names = set()
    for s in classdef.body:
        if not (isinstance(s, ast.Assign) and isinstance(s.value, ast.Call)):
            continue
        fn = s.value.func
        called = _dotted(fn.func if isinstance(fn, ast.Call) else fn)
        if called.endswith(("Manager", ".as_manager", ".from_queryset")) \
                and called.split(".")[-1] not in _TAG_MANAGERS:
            names |= {t.id for t in s.targets if isinstance(t, ast.Name) and t.id != "objects"}
    return names


def _class_ref(node):
    """`Check` / `models.Check` / "Check" / "api.Check" → "Check"; anything else → None."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value.split(".")[-1]
    return None


def _app_label(path):
    """Django app label from a file path: the segment right under an `apps/` directory, else the folder
    holding the models file (or its `models/` package) when that folder is a Django app (has apps.py)."""
    parts = path.replace("\\", "/").split("/")
    if "apps" in parts:
        i = parts.index("apps")
        if i + 1 < len(parts):
            return parts[i + 1]
    d = os.path.dirname(path)
    if os.path.basename(d) == "models":
        d = os.path.dirname(d)
    return os.path.basename(d) if os.path.isfile(os.path.join(d, "apps.py")) else None


def _module_str_consts(tree, base=None):
    """Top-level `NAME = <string>` constants in a module, folded to their static value (with
    {placeholder} for parts like settings.X). Accumulates so `B = A + '/x'` resolves via `A`, and
    seeds from `base` (the repo-wide table) so a constant built from an imported one resolves too."""
    consts = dict(base or {})
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                and isinstance(node.targets[0], ast.Name):
            val = _fold_str(node.value, consts)
            if val is not None:
                consts[node.targets[0].id] = val
    return consts


def _placeholder(node) -> str:
    """A readable `{name}` stand-in for an expression part we can't fold to a literal."""
    if isinstance(node, ast.Name):
        return "{" + node.id + "}"
    if isinstance(node, ast.Attribute):
        return "{" + node.attr + "}"
    return "{?}"


# a secret in a URL literal (`?key=AIza…`) must not be copied into reports and PR comments
# any query key that ends in a secret word (accessKey, secretKey, refresh_token, client_secret, x-signature); a
# `{placeholder}` value is code, not a secret, so it stays
_SECRET_PARAM = re.compile(r"([?&][A-Za-z0-9_.\-]*(?:key|token|secret|password|passwd|pwd|sig|signature|credential)=)"
                           r"[^&#{\s]+", re.I)
_SECRET_TOKEN = re.compile(r"AIza[0-9A-Za-z_-]{20,}|sk_live_[0-9A-Za-z]{10,}|gh[po]_[0-9A-Za-z]{20,}|xox[bpa]-[0-9A-Za-z-]{10,}")


def _dest_of(node: ast.Call, str_vars: dict = None) -> str:
    return _SECRET_TOKEN.sub("<redacted>", _SECRET_PARAM.sub(r"\1<redacted>", _raw_dest(node, str_vars)))


def _raw_dest(node: ast.Call, str_vars: dict = None) -> str:
    if node.args:
        a = node.args[0]
        if isinstance(a, ast.Attribute):          # settings.PAYMENT_STATUS_URL
            return _dotted(a)
        s = _const_str(a)
        if s:
            return s
        folded = _fold_str(a, str_vars or {})     # variable / 'x'+settings.Y / f-string
        if folded:
            return folded
    return _kw(node, "url") or _kw(node, "topic") or "?"


def _dotted(node) -> str:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return ".".join(reversed(parts))


def _kw(call: ast.Call, name: str):
    for k in call.keywords:
        if k.arg == name:
            if isinstance(k.value, ast.Name):
                return k.value.id
            if isinstance(k.value, ast.Attribute):
                return _dotted(k.value)
            s = _const_str(k.value)
            if s:
                return s
    return None


def _first_const(call: ast.Call):
    return _const_str(call.args[0]) if call.args else None


def _is_threading_thread(f):
    return (isinstance(f, ast.Attribute) and f.attr == "Thread") or \
           (isinstance(f, ast.Name) and f.id == "Thread")


# Django view-auth decorators and CBV mixins (name-based; a custom wrapper falls through to the default)
DJANGO_AUTH_DECORATORS = {"login_required", "permission_required", "user_passes_test",
                          "staff_member_required", "superuser_required"}
DJANGO_AUTH_MIXINS = {"LoginRequiredMixin", "PermissionRequiredMixin", "UserPassesTestMixin"}
def _is_auth_mixin(name):
    """Django's own, or a project's (`EventPermissionRequiredMixin`, `ConditionalLoginRequiredMixin`): a Mixin
    whose name says login / permission and "required". shortcut: name-based, the mixin's body is not read."""
    if name in DJANGO_AUTH_MIXINS:
        return True
    toks = {t.lower() for t in re.findall(r"[A-Z][a-z0-9]+|[a-z0-9]+", name)}
    return name.endswith("Mixin") and "required" in toks and bool(
        toks & {"login", "permission", "permissions", "auth", "authenticated", "authentication", "staff", "superuser"})


_DENY = re.compile(r"PermissionDenied|Forbidden|Unauthori[sz]ed|NotAuthenticated|redirect_to_login")


def _is_auth_gate(fn, index=None, file=None, _seen=()):
    """A repo-defined decorator that reads the requesting user AND has a deny path (`raise
    PermissionDenied`, `HttpResponseForbidden`, `redirect_to_login`, or wraps a Django auth decorator).
    Both are required: calling an open view authed would hide a real hole.
    shortcut: follow at most three direct returns of a local or explicitly imported decorator."""
    user = deny = False
    for n in ast.walk(fn):
        if isinstance(n, ast.Call) and _dotted(n.func).split(".")[-1] in DJANGO_AUTH_DECORATORS:
            return True                 # `return user_passes_test(is_staff)(view)`: Django's own gate does the check
        if isinstance(n, ast.Attribute) and (n.attr.endswith("user") or n.attr in ("is_authenticated", "has_perm")):
            user = True
        nm = n.id if isinstance(n, ast.Name) else n.attr if isinstance(n, ast.Attribute) else ""
        if nm and (_DENY.search(nm) or nm in DJANGO_AUTH_DECORATORS):
            deny = True
    if user and deny:
        return True
    if index is None or len(_seen) >= 3 or fn in _seen:
        return False

    # Only an unconditional `return gate(view)` (possibly wrapping the view) delegates the check.
    body = fn.body[1:] if ast.get_docstring(fn) is not None else fn.body
    call = body[0].value if len(body) == 1 and isinstance(body[0], ast.Return) else None
    if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.args):
        return False
    params = fn.args.posonlyargs + fn.args.args
    view, _ = _unwrap_view(call.args[0])
    if not params or not isinstance(view, ast.Name) or view.id != params[0].arg:
        return False
    name = call.func.id
    if any(isinstance(a, ast.arg) and a.arg == name for a in ast.iter_child_nodes(fn.args)):
        return False
    if name in index.from_imports.get(file, {}):
        gate, owner = index.find_func_imported(name, file)
    else:
        gate, owner = index.find_func(name, near=file, toplevel_only=True)
        if owner != file:
            return False
    if gate is None or _config_auth(index, gate.name) == "app-key":
        return False
    return _is_auth_gate(gate, index, owner, _seen + (fn,))


_LOGIN_MIDDLEWARE = "django.contrib.auth.middleware.LoginRequiredMiddleware"   # only Django's own: never a namesake


def _adds_login_middleware(node):
    """A statement that puts Django's LoginRequiredMiddleware into MIDDLEWARE."""
    ns = list(ast.walk(node))
    return any(isinstance(n, ast.Constant) and n.value == _LOGIN_MIDDLEWARE for n in ns) and \
        any(isinstance(n, ast.Name) and n.id == "MIDDLEWARE" for n in ns)


def _marks_public(decos):
    """`@login_not_required` or `@method_decorator(login_not_required, …)`: public even under LoginRequiredMiddleware."""
    for d in decos:
        call = d if isinstance(d, ast.Call) else None
        name = _dotted(call.func if call else d).split(".")[-1]
        if name == "login_not_required":
            return True
        if name == "method_decorator" and call and call.args:
            a = call.args[0]
            if _marks_public(a.elts if isinstance(a, (ast.List, ast.Tuple)) else [a]):
                return True
    return False


def _class_marks_public(index, cls, cfile, _seen=()):
    """On the class, its dispatch(), or a repo base class (a decorated base's dispatch() is inherited)."""
    if _marks_public(cls.decorator_list) or any(
            _marks_public(m.decorator_list) for m in cls.body if isinstance(m, ast.FunctionDef) and m.name == "dispatch"):
        return True
    for b in cls.bases:
        bn = _base_id(b)
        if bn and bn not in _seen:
            bcls, bfile = index.find_class(bn, near=cfile)
            if bcls is not None and _class_marks_public(index, bcls, bfile, _seen + (cls.name,)):
                return True
    return False


def _plain_view_auth(index, public):
    """A plain Django view with no auth marker: `@login_not_required` says public; LoginRequiredMiddleware that
    settings always add makes login the default; one added only under a condition leaves it unknown."""
    if public:
        return Edge(VERIFIED, ["@login_not_required"], note="explicitly public")
    if index.login_middleware == "always":
        return Edge(VERIFIED, ["LoginRequiredMiddleware"], note="login by default: settings add LoginRequiredMiddleware")
    return Edge(UNKNOWN, note=f"login only {index.login_middleware}: settings add LoginRequiredMiddleware under that "
                              "condition — verify")


def _deco_auth(decos, index=None):
    """Auth from view decorators: `@login_required(...)`, `@method_decorator(login_required, …)` or
    `([…])`, DRF's function-view `@permission_classes([...])`, and repo-defined auth gates."""
    out = []
    for d in decos:
        call = d if isinstance(d, ast.Call) else None
        name = _dotted(call.func if call else d).split(".")[-1]
        if name == "method_decorator" and call and call.args:
            a = call.args[0]
            out += _deco_auth(a.elts if isinstance(a, (ast.List, ast.Tuple)) else [a], index)
        elif name == "permission_classes" and call and call.args:
            lst = _perm_list_of(call.args[0])
            if lst is not None:
                out.append(f"permission_classes={lst}")
        elif _config_auth(index, name) == "login":
            out.append(f"@{name} (your config)")
        elif _config_auth(index, name) == "app-key":
            continue                    # an app key is no login (D23): the endpoint's login stays to be found
        elif name in DJANGO_AUTH_DECORATORS:
            out.append(f"@{name}")
        elif name and index is not None:
            fn, file = index.find_func(name, toplevel_only=True)
            if fn is not None and _is_auth_gate(fn, index, file):
                out.append(f"@{name} (custom)")
    return out


def _check_permissions_gate(fn):
    """DRF `check_permissions()` overridden to reject anonymous callers before any branch on the method:
    `if not request.user.is_authenticated: raise PermissionDenied()` (awx). One that denies only on POST is not a
    login (D9: which method runs can't be read).
    shortcut: only the effective repo override is read, not a check delegated to super()."""
    for st in fn.body if fn is not None else ():
        if not isinstance(st, ast.If) or st.orelse or any(
                isinstance(n, ast.Attribute) and n.attr == "method" for n in ast.walk(st.test)):
            continue
        t = st.test
        anon = (isinstance(t, ast.UnaryOp) and isinstance(t.op, ast.Not) and isinstance(t.operand, ast.Attribute)
                and t.operand.attr == "is_authenticated") or (isinstance(t, ast.Attribute) and t.attr == "is_anonymous")
        denies = any(isinstance(n, ast.Raise) and n.exc is not None and _DENY.search(_dotted(getattr(n.exc, "func", n.exc)))
                     or isinstance(n, ast.Call) and _dotted(n.func) == "self.permission_denied"
                     for b in st.body for n in ast.walk(b))
        if anon and denies:
            return True
    return False


def _auth_of(cls: ast.ClassDef, index=None, _seen=None, file=None, check_permissions=None):
    """Permission/authentication class names on the class or an inherited base; None if none."""
    found = None
    authn_gate = False
    # Django CBV: `@method_decorator(login_required, name='dispatch')` on the class, a decorated
    # `dispatch`, or an auth mixin base
    hits = _deco_auth(cls.decorator_list, index) + [
        b for b in map(_dotted, cls.bases) if _is_auth_mixin(b.split(".")[-1])]
    for n in cls.body:
        if isinstance(n, ast.FunctionDef) and n.name == "dispatch":
            hits += _deco_auth(n.decorator_list, index)
        # `permission_classes = [...]`, or annotated: `permission_classes: ClassVar[list] = [IsAdminUser]`
        targets = n.targets if isinstance(n, ast.Assign) else [n.target] if isinstance(n, ast.AnnAssign) and n.value else []
        if targets:
            for t in targets:
                if isinstance(t, ast.Name) and t.id in {"permission_classes", "authentication_classes"}:
                    lst = _perm_expr(n.value, index)
                    if lst is not None:                                # resolved (possibly to empty)
                        found = (found or []) + [f"{t.id}={lst}"]
                        if t.id == "authentication_classes" and index is not None:
                            authn_gate = authn_gate or any(_authenticator_raises(index, nm, file) for nm in lst)
                    else:                                              # a constant/expr we can't read
                        ref = n.value.id if isinstance(n.value, ast.Name) else "?"
                        found = (found or []) + [f"{t.id}=<{ref}> unresolved"]
    if hits:
        found = (found or []) + hits
    # Pass the resolved override only on the view: a base must not restore a check the view replaced.
    if _check_permissions_gate(check_permissions):
        found = [f for f in found or [] if not allows_anyone(f)] + ["check_permissions() rejects anonymous (custom)"]
    # `authentication_classes` only says WHO the caller is, it does not require one: a class that sets nothing but that
    # is not shown as protected. A base's permission_classes (or the DRF default) decides.
    # Two exceptions keep it as found: a repo authenticator that RAISES when there is no caller is a real gate (an
    # `APIAuthentication` that raises), and one we could not read stays unknown rather than falling to the default.
    only_authn = found is not None and not authn_gate and all(
        f.startswith("authentication_classes") and "unresolved" not in f for f in found)
    if (found is not None and not only_authn) or index is None:
        return found
    # walk base classes defined in the repo (custom base views may set permissions)
    _seen = _seen or set()
    for base in cls.bases:
        bname = base.id if isinstance(base, ast.Name) else getattr(base, "attr", None)
        bname = index.import_aliases.get(file, {}).get(bname, bname)
        if not bname or bname in _seen:
            continue
        _seen.add(bname)
        bcls, bfile = index.find_class(bname)
        if bcls is not None:
            inherited = _auth_of(bcls, index, _seen, bfile)
            if inherited is not None:
                return [f"{x} (inherited from {bname})" for x in inherited]
    return None


def _authenticator_raises(index, name, file=None):
    """True when repo class `name` (an authentication class) has an `authenticate()` that raises: the request is
    refused before permissions run, so it is a login gate. A built-in like SessionAuthentication returns None for
    an anonymous caller instead. shortcut: any `raise` in authenticate(), the condition is not read."""
    cls, cfile = index.find_class(name, near=file or "")
    if cls is None:
        return False
    for m in cls.body:
        if isinstance(m, ast.FunctionDef) and m.name == "authenticate":
            return any(isinstance(n, ast.Raise) for n in ast.walk(m))
    for b in cls.bases:
        bn = b.id if isinstance(b, ast.Name) else getattr(b, "attr", "")
        if bn and bn != name and _authenticator_raises(index, bn, cfile):
            return True
    return False


_CREDENTIAL = ("META", "headers", "GET", "query_params", "COOKIES")      # where a request carries a key


def _key_check(index, name, file=None, _seen=()):
    """True when repo permission class `name` only checks a key the request carries: its `has_permission()` (or a
    repo base's) reads a header / query / cookie and never the user. An app key ships with the client, so it is no
    login (D23). A `super()` call or anything that reads the user keeps it a login.
    shortcut: follows one level of self./module helpers; a key check hidden deeper still reads as a login."""
    if _config_auth(index, name):
        return _config_auth(index, name) == "app-key"
    memo = index.__dict__.setdefault("_key_check_memo", {})
    if name not in memo:
        memo[name] = _reads_only_a_key(index, name, file, _seen)
    return memo[name]


def _reads_only_a_key(index, name, file, _seen):
    cls, cfile = index.find_class(name, near=file or "")
    if cls is None or name in _seen:
        return False
    fn = next((m for m in cls.body if isinstance(m, ast.FunctionDef) and m.name == "has_permission"), None)
    if fn is None:
        return any(_key_check(index, bn, cfile, _seen + (name,))
                   for bn in (_base_id(b) for b in cls.bases) if bn)
    bodies = [fn]
    for n in ast.walk(fn):
        if isinstance(n, ast.Call):
            f = n.func
            callee = f.attr if isinstance(f, ast.Attribute) and _dotted(f.value) == "self" else \
                f.id if isinstance(f, ast.Name) else None
            if callee:
                bodies += [m for m in cls.body if isinstance(m, ast.FunctionDef) and m.name == callee] or \
                    [index.find_func(callee, near=cfile, toplevel_only=True)[0]]
    nodes = [n for b in bodies if b is not None for n in ast.walk(b)]
    if any(isinstance(n, ast.Attribute) and (n.attr.endswith("user") or n.attr in ("is_authenticated", "has_perm", "auth"))
           for n in nodes) or any(isinstance(n, ast.Call) and _dotted(n.func).split(".")[-1] == "super" for n in nodes):
        return False
    return any(isinstance(n, ast.Attribute) and n.attr in _CREDENTIAL for n in nodes)


def _key_only(index, auth, also=()):
    """The app-key permission classes when they are all that guards the endpoint (D23), else []: every permission
    list holds only key checks (or AllowAny), and nothing else (a login decorator, a mixin, check_permissions) is
    there. `authentication_classes` only say who the caller is, so they don't count either way."""
    keys = []
    for item in auth or []:
        k, _, rest = item.partition("=")
        if k == "authentication_classes":
            continue
        if k not in ("permission_classes", "DEFAULT_PERMISSION_CLASSES") or not rest.startswith("[") or "]" not in rest:
            return []
        try:
            classes = ast.literal_eval(rest[:rest.index("]") + 1])
        except (ValueError, SyntaxError):
            return []
        for c in classes:
            c = c.split(".")[-1]
            if "AllowAny" in c:
                continue
            if not (_key_check(index, c) or c in also):
                return []
            keys.append(c)
    return sorted(set(keys))


def _auth_names(item):
    """The class or decorator names in one auth item: a permission list's classes, or `@name …`'s name."""
    _k, _, rest = item.partition("=")
    if rest.startswith("[") and "]" in rest:
        try:
            return [str(c).split(".")[-1] for c in ast.literal_eval(rest[:rest.index("]") + 1])]
        except (ValueError, SyntaxError):
            return []
    return [item.split()[0].lstrip("@")] if item.startswith("@") else []


def _config_logins(index, auth):
    """The config "login" names an endpoint's login rests on: read as app keys, nothing in `auth` would be a login.
    [] when the code alone shows one, so the note never blames the config for a login the code has."""
    names = sorted({n for item in auth or [] for n in _auth_names(item) if _config_auth(index, n) == "login"})
    if not names:
        return []
    for item in auth:
        k = item.partition("=")[0]
        if k == "authentication_classes" or "(your config)" in item:
            continue
        if k in ("permission_classes", "DEFAULT_PERMISSION_CLASSES") and _key_only(index, [item], also=names):
            continue
        return []                       # a login the code shows on its own (the lists and decorators are ANDed)
    return names


def _key_edge(auth, keys):
    return Edge(UNKNOWN, auth, note=f"only an app key ({', '.join(keys)}): a key the client carries is no login — "
                                    "verify who holds it")


def _is_drf_class(index, cls, cfile, _stack=()):
    """Is this view class a DRF view? True / False, or None when a base comes from a package we cannot
    classify (then the caller keeps the old behaviour). shortcut: name- and import-based, no real MRO."""
    imports = index.from_imports.get(cfile, {})
    unknown = False
    for b in cls.bases:
        root = b.value if isinstance(b, ast.Subscript) else b
        while isinstance(root, ast.Attribute):
            root = root.value
        rname = root.id if isinstance(root, ast.Name) else ""
        bname = _base_id(b)
        mods = [m for (m, _o, _l) in imports.get(rname, ())]
        if any(m.startswith(("rest_framework", "drf_")) for m in mods):
            return True
        sub, sfile = index.find_class(bname, near=cfile)
        if sub is not None and bname not in _stack:
            r = _is_drf_class(index, sub, sfile, _stack + (bname,))
            if r is True:
                return True
            unknown = unknown or r is None
        elif sub is None and mods and not any(m.startswith("django") for m in mods):
            unknown = True              # a third-party base (oauth2_provider, …): could be DRF-based
        elif sub is None and not mods and bname not in ("object", "View"):
            unknown = unknown or bname.endswith(("APIView", "ViewSet"))
            if bname.endswith(("APIView", "ViewSet")):
                return True
    return None if unknown else False


VIEWSET_ACTIONS = {"list": "GET", "create": "POST", "retrieve": "GET", "update": "PUT",
                   "partial_update": "PATCH", "destroy": "DELETE"}
_DRF_BASE_ACTIONS = {"ModelViewSet": tuple(VIEWSET_ACTIONS), "ReadOnlyModelViewSet": ("list", "retrieve"),
                     "ListModelMixin": ("list",), "CreateModelMixin": ("create",),
                     "RetrieveModelMixin": ("retrieve",), "UpdateModelMixin": ("update", "partial_update"),
                     "DestroyModelMixin": ("destroy",)}


def router_registrations(index):
    """[(prefix, viewset class name, file)] from DRF-style `router.register("prefix", ViewSet)` calls."""
    out = []
    for path in index._iter_py():
        try:
            src = index.source(path)
            if ".register(" not in src:
                continue
            tree = index.tree(path)
        except Exception:
            continue
        routers = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call) and len(n.targets) == 1:
                if _dotted(n.value.func).split(".")[-1].endswith("Router"):
                    routers.add(_dotted(n.targets[0]))
        consts = index.consts_for(path)
        for n in ast.walk(tree):
            if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "register"):
                continue
            recv = _dotted(n.func.value)
            if recv not in routers and not recv.split(".")[-1].lower().endswith("router"):
                continue
            kw = {k.arg: k.value for k in n.keywords}
            prefix = n.args[0] if n.args else kw.get("prefix")
            vs = n.args[1] if len(n.args) > 1 else kw.get("viewset")
            vname = vs.id if isinstance(vs, ast.Name) else (vs.attr if isinstance(vs, ast.Attribute) else None)
            if vname and prefix is not None:
                out.append((_strip_anchors(_resolve_route(prefix, consts)), vname, path))
    return out


def _base_id(b):
    """Class name a base expression refers to: `Base`, `mod.Base`, or the generic `Base[T]`."""
    if isinstance(b, ast.Subscript):
        b = b.value
    return b.id if isinstance(b, ast.Name) else getattr(b, "attr", "")


def _base_names(index, cls_name, near, _seen=()):
    names = set()
    cls, cfile = index.find_class(cls_name, near=near)
    if cls is None or cls_name in _seen:
        return names
    for b in cls.bases:
        bn = _base_id(b)
        if bn:
            names.add(bn)
            names |= _base_names(index, bn, cfile, _seen + (cls_name,))
    return names


# what a framework-provided viewset action does to the view's model (only used when the repo does not define it)
_ACTION_DB = {"list": ("read",), "retrieve": ("read",), "create": ("write",), "update": ("read", "write"),
              "partial_update": ("read", "write"), "destroy": ("read", "write")}
_R, _W, _RW = ("read",), ("write",), ("read", "write")
# HTTP verbs a DRF generic / Django generic view serves without the repo writing a method, and their DB effect
_GENERIC_BASES = {
    "ListAPIView": [("GET", _R)], "RetrieveAPIView": [("GET", _R)], "CreateAPIView": [("POST", _W)],
    "DestroyAPIView": [("DELETE", _RW)], "UpdateAPIView": [("PUT", _RW), ("PATCH", _RW)],
    "ListCreateAPIView": [("GET", _R), ("POST", _W)],
    "RetrieveUpdateAPIView": [("GET", _R), ("PUT", _RW), ("PATCH", _RW)],
    "RetrieveDestroyAPIView": [("GET", _R), ("DELETE", _RW)],
    "RetrieveUpdateDestroyAPIView": [("GET", _R), ("PUT", _RW), ("PATCH", _RW), ("DELETE", _RW)],
    "ListView": [("GET", _R)], "DetailView": [("GET", _R)], "CreateView": [("GET", ()), ("POST", _W)],
    "UpdateView": [("GET", _R), ("POST", _RW)], "DeleteView": [("GET", _R), ("POST", _RW)],
}


# the method a generic view runs for a writing verb: the repo replacing it replaces the generic save
_GENERIC_ACTIONS = {"POST": ("create", "form_valid"), "PUT": ("update",), "PATCH": ("partial_update", "update"),
                    "DELETE": ("destroy", "form_valid")}


_SAVE_HOOKS = {"save", "delete", "perform_create", "perform_update", "perform_destroy"}


def _calls_super(fn):
    """`super().<fn's name>(...)` (or `super(Cls, self)...`) inside `fn`: the inherited version still runs."""
    return any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == fn.name
               and isinstance(n.func.value, ast.Call) and getattr(n.func.value.func, "id", "") == "super"
               for n in ast.walk(fn))


def _repo_defs(index, cls_name, mname, near="", _stack=()):
    """Every repo def of `mname` in class `cls_name` and its repo bases: the chain a `super().mname()` call walks."""
    cls, cfile = index.find_class(cls_name, near=near)
    if cls is None or cls_name in _stack:
        return []
    aliases = index.import_aliases.get(cfile, {})
    out = [m for m in cls.body if isinstance(m, ast.FunctionDef) and m.name == mname]
    for b in cls.bases:
        bn = _base_id(b)
        if bn:
            out += _repo_defs(index, aliases.get(bn, bn), mname, near=cfile, _stack=_stack + (cls_name,))
    return out


def _self_attr_types(index, cls_name, near=""):
    """{attr: repo class} of the service objects a class keeps on `self`: `self.dao = OrderDao()` or
    `self.svc = SERVICE` (a module-level instance) in `__init__`, or a class-level `dao = OrderDao()`. Repo
    bases first, nearest wins. Models are left out: calls on them are ORM facts, not services.
    shortcut: classes are found by name (nearest file), like every other class lookup here."""
    memo = index.__dict__.setdefault("_self_attr_memo", {})
    if (cls_name, near) in memo:
        return memo[(cls_name, near)]
    memo[(cls_name, near)] = {}                     # a cycle through the bases finds nothing
    cls, cfile = index.find_class(cls_name, near=near)
    out = {}
    if cls is not None:
        aliases = index.import_aliases.get(cfile, {})
        for b in reversed(cls.bases):
            bn = _base_id(b)
            if bn:
                out.update(_self_attr_types(index, aliases.get(bn, bn), near=cfile))
        init = next((m for m in cls.body if isinstance(m, ast.FunctionDef) and m.name == "__init__"), None)
        sets = [(st.targets[0].id, st.value) for st in cls.body if isinstance(st, ast.Assign)
                and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name)]
        sets += [(st.targets[0].attr, st.value) for st in (ast.walk(init) if init else ())
                 if isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Attribute)
                 and isinstance(st.targets[0].value, ast.Name) and st.targets[0].value.id == "self"]
        for attr, v in sets:
            c = _ctor_name(v)
            if c is None and isinstance(v, ast.Name) and v.id[:1].isupper():           # `self.svc = SERVICE`
                c = _ctor_name(_pick(index.instance_consts.get(v.id), cfile)[0])
            if c and not _is_model(index, c) and index.find_class(c, near=cfile)[0] is not None:
                out[attr] = c
    memo[(cls_name, near)] = out
    return out


def _keeps_save(fn):
    """`fn` still saves the view's object: it calls `super().create(...)`, or saves itself (`form.save()`,
    `serializer.save()`, `self.perform_create(...)`, `self.object.delete()`)."""
    return _calls_super(fn) or any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                                   and n.func.attr in _SAVE_HOOKS for n in ast.walk(fn))


def _view_model(index, cls_name, near, _seen=()):
    """(model, file, line) a generic view / viewset works on: `model = X`, `queryset = X.objects…`, else the
    `Meta.model` of its `serializer_class` / `form_class`. Searches repo bases too. Only a repo Django model counts."""
    cls, cfile = index.find_class(cls_name, near=near)
    if cls is None or cls_name in _seen:
        return None
    found = {}
    for st in cls.body:
        if not (isinstance(st, (ast.Assign, ast.AnnAssign))):
            continue
        targets = st.targets if isinstance(st, ast.Assign) else [st.target]
        for t in targets:
            if not isinstance(t, ast.Name) or st.value is None:
                continue
            v, m = st.value, None
            if t.id == "model" and isinstance(v, (ast.Name, ast.Attribute)):
                m = _base_id(v)                                     # `model = X` / `model = models.X`
            elif t.id == "queryset":
                n = v
                while isinstance(n, (ast.Call, ast.Attribute)):
                    if isinstance(n, ast.Attribute) and isinstance(n.value, (ast.Name, ast.Attribute)) \
                            and index.is_manager(_base_id(n.value), n.attr):
                        m = _base_id(n.value)                       # `X.objects` / `models.X.objects` / `X.active`
                        break
                    n = n.func if isinstance(n, ast.Call) else n.value
            elif t.id in ("serializer_class", "form_class") and isinstance(v, (ast.Name, ast.Attribute)):
                m = index.class_models.get(_base_id(v))
            if m and (_is_model(index, m) or _is_external_model(index, m)):
                found.setdefault(t.id, (m, cfile, st.lineno))
    for k in ("model", "queryset", "serializer_class", "form_class"):
        if k in found:
            return found[k]
    for b in cls.bases:
        bn = _base_id(b)
        r = _view_model(index, bn, cfile, _seen + (cls_name,)) if bn else None
        if r:
            return r
    return None


def _action_info(fn):
    """(detail, [HTTP verbs], url_path) of a `@action(...)`-decorated viewset method, else None."""
    for d in fn.decorator_list:
        if isinstance(d, ast.Call) and _dotted(d.func).split(".")[-1] == "action":
            kw = {k.arg: k.value for k in d.keywords}
            det = isinstance(kw.get("detail"), ast.Constant) and bool(kw["detail"].value)
            ms = [e.value.upper() for e in getattr(kw.get("methods"), "elts", []) if isinstance(e, ast.Constant)]
            url = _const_str(kw.get("url_path")) if kw.get("url_path") is not None else fn.name
            return det, ms or ["GET"], url or fn.name
    return None


def viewset_endpoints(index, prefix, name, near):
    """The endpoints one `router.register(prefix, ViewSet)` creates: the collection route, the detail route
    and one per @action. Which actions exist comes from the class, its repo bases and DRF's own bases."""
    cls, cfile = index.find_class(name, near=near)
    if cls is None:
        return []
    cm = _inherited_methods(index, name, near=cfile, resolve=True)
    acts = {a for a in VIEWSET_ACTIONS if a in cm}
    for b in _base_names(index, name, near):
        acts |= set(_DRF_BASE_ACTIONS.get(b, ()))
    root = prefix.strip("/") + "/" if prefix.strip("/") else ""
    eps = []

    def make(route, names, verbs):
        ep = analyze_handler(name, index, near=near, viewset_actions=set(names))
        ep.route, ep.methods = route, sorted(verbs)
        eps.append(ep)
    coll = [a for a in ("list", "create") if a in acts]
    det = [a for a in ("retrieve", "update", "partial_update", "destroy") if a in acts]
    if coll:
        make(root, coll, {VIEWSET_ACTIONS[a] for a in coll})
    if det:
        make(root + "{pk}/", det, {VIEWSET_ACTIONS[a] for a in det})
    for m in cm.values():
        info = _action_info(m)
        if info:
            make(root + ("{pk}/" if info[0] else "") + info[2].strip("/") + "/", [m.name], set(info[1]))
    return eps


def _reuse_or(index, key, compute):
    """In record mode with a loaded snapshot, a still-valid endpoint is rebuilt from it; else it is analyzed.
    Either way the result is kept for the next snapshot."""
    if not index.record:
        return compute()
    from lenscheck.engine import incremental
    k = json.dumps(key, sort_keys=True, default=str)
    entry = (index.reuse or {}).get(k)
    ep = None
    if entry is not None and incremental.valid(index, entry):
        try:
            ep = Endpoint.from_dict(entry["ep"])
        except (TypeError, ValueError, KeyError, AttributeError):
            ep = None                       # a record that does not rebuild is analyzed again, never dropped
    if ep is not None:
        ep.lc_deps = sorted(entry["deps"])
        ep.lc_reused = True
        index.reused += 1
        index.reuse_out[k] = entry
    else:
        ep = compute()
        deps = incremental.hashes(index, ep.lc_deps)
        # External views and unavailable files cannot be validated. Rebuild just those
        # entries on the next scan instead of writing an unusable snapshot for the repo.
        if deps and all(deps.values()):
            index.reuse_out[k] = {"ep": to_dict(ep), "deps": deps}
    return ep


def analyze_handler(name: str, index: RepoIndex, near: str = "", viewset_actions=None, url_decos=()) -> Endpoint:
    key = ["h", name, _rel(index, near) if near and os.path.isabs(near) else near,
           sorted(viewset_actions) if viewset_actions is not None else None,
           [ast.dump(d) for d in url_decos]]

    def compute():
        outer = index.begin(near, *index.url_files)
        ep = None
        try:
            ep = _analyze_handler(name, index, near=near, viewset_actions=viewset_actions, url_decos=url_decos)
            return ep
        finally:
            if outer:
                if ep is not None:
                    index.end(ep)
                else:
                    index._frame = None
    return _reuse_or(index, key, compute)


def _analyze_handler(name: str, index: RepoIndex, near: str = "", viewset_actions=None, url_decos=()) -> Endpoint:
    """`viewset_actions`: a router-registered viewset serves these action methods (list, create, …) instead
    of get()/post(). It is a new kind of endpoint, so it has no older output to stay compatible with.
    `url_decos`: wrappers the URLconf puts around the view (`login_required(view)`), read like its decorators."""
    url_auth = [f"{a} (urls)" for a in _deco_auth(url_decos, index)]
    ep = Endpoint(route="", handler=name)
    implicit_db = []
    library = near == LIBRARY_VIEW
    cls, cfile = (None, None) if library else index.find_class(name, near=near)
    if cls is None:
        # a URL routes to a module-level view (`views.ping`), never to a same-named model/class method
        # (`Check.ping`); `near` (the view's module, else the urls file) picks among same-named defs
        fn, ffile = (None, None) if library else index.find_func(name, near=near, toplevel_only=True)
        if fn is None and not library:
            fn, ffile = index.find_func(name, near=near)
        if fn is None:
            skipped = (_rel(index, near) if os.path.isabs(near) else near).replace(os.sep, "/") if near else ""
            ep.e1_route_handler = Edge(UNKNOWN, note="a library's view, not in the repo" if library
                                       else CONFIG_SKIPPED + skipped if skipped in index.ignored
                                       else "handler not found in repo")
            for a in ("e2_auth", "e3_db_tables", "e4_external", "e5_async", "e6_pii", "e7_cache"):
                setattr(ep, a, Edge(UNKNOWN))
            if url_auth:                                # a package's view guarded in the URLconf
                ep.e2_auth = Edge(VERIFIED, url_auth)
            elif _marks_public(url_decos):
                ep.e2_auth = _plain_view_auth(index, True)
            return ep
        ep.file, ep.line, ep.methods = _rel(index, ffile), fn.lineno, ["<func>"]
        methods = [fn]
        auth = _deco_auth(fn.decorator_list, index) + url_auth or None
        drf = any(_dotted(d.func if isinstance(d, ast.Call) else d).split(".")[-1] == "api_view"
                  for d in fn.decorator_list)
        public = _marks_public(fn.decorator_list) or _marks_public(url_decos)
        owner_file = ffile
    else:
        ep.file, ep.line = _rel(index, cfile), cls.lineno
        own = {m.name: m for m in cls.body if isinstance(m, ast.FunctionDef)}
        own_methods = [m for m in cls.body if isinstance(m, ast.FunctionDef) and m.name in HTTP_METHODS]
        # a thin subclass (`PublicX(X): permission_classes = [AllowAny]`) serves its base's get()/post()
        class_methods = _inherited_methods(index, name, near=cfile, resolve=True)
        methods = [m for n, m in class_methods.items() if n in HTTP_METHODS]
        if viewset_actions is not None:
            methods = [m for n, m in class_methods.items() if n in viewset_actions]
            own_methods, own = methods, class_methods
        ep.methods = [m.name.upper() for m in methods]
        # what the framework does for actions the repo does not write (DRF ModelViewSet / generics, Django CBVs)
        vm = _view_model(index, name, cfile)
        if vm:
            vmodel, vfile, vline = vm
            vrel = _rel(index, vfile)
            if viewset_actions is not None:
                for a in sorted(viewset_actions):
                    if a not in class_methods and a in _ACTION_DB:
                        implicit_db += [(vmodel, k, vrel, vline) for k in _ACTION_DB[a]]
            else:
                bases = _base_names(index, name, cfile)
                for b in sorted(bases & set(_GENERIC_BASES)):
                    for verb, kinds in _GENERIC_BASES[b]:
                        # a post() of the repo replaces the generic one, unless every repo post() on the way up
                        # calls super().post() (awx's attach/detach post() hands super() to another repo post())
                        if verb.lower() in class_methods and not all(
                                _calls_super(m) for m in _repo_defs(index, name, verb.lower(), near=cfile)
                                or [class_methods[verb.lower()]]):
                            continue
                        over = next((class_methods[a] for a in _GENERIC_ACTIONS.get(verb, ()) if a in class_methods), None)
                        if over is not None:                    # create() / form_valid() of the repo: its body runs
                            if over not in methods:
                                methods.append(over)
                            if own.get(over.name) is over and over not in own_methods:
                                own_methods.append(over)
                            if not _keeps_save(over):           # replaced, and saves nothing itself
                                if verb not in ep.methods:
                                    ep.methods.append(verb)
                                continue
                        implicit_db += [(vmodel, k, vrel, vline) for k in kinds]
                        if verb not in ep.methods:
                            ep.methods.append(verb)
        auth = _auth_of(cls, index, file=cfile, check_permissions=class_methods.get("check_permissions"))
        if url_auth:
            auth = (auth or []) + url_auth
        drf = _is_drf_class(index, cls, cfile)
        public = _class_marks_public(index, cls, cfile) or _marks_public(url_decos)
        owner_file = cfile

    inherited = [m for m in (methods if cls is not None else []) if getattr(m, "lc_cls", name) != name]
    ep.e1_route_handler = Edge(VERIFIED, [f"{name} @ {ep.file}:{ep.line}"] + [
        f"{m.name}() inherited from {m.lc_cls} @ {_rel(index, m.lc_file)}:{m.lineno}" for m in inherited])

    # E2 auth — explicit on class/base, else the resolved DRF default, else unknown
    if auth is not None:
        unresolved = any("unresolved" in a for a in auth)
        open_empty = any(a.startswith("permission_classes=[]") for a in auth)   # no perms → open
        allow_all = any(allows_anyone(a) for a in auth)
        keys = [] if unresolved or allow_all else _key_only(index, auth)
        if unresolved:
            ep.e2_auth = Edge(UNKNOWN, auth, note="permission_classes set to an unresolved constant — verify")
        elif keys:
            ep.e2_auth = _key_edge(auth, keys)
        else:
            cfg = [] if open_empty or allow_all else _config_logins(index, auth)
            ep.e2_auth = Edge(VERIFIED, auth, note="open — no permission classes" if open_empty
                              else ("explicitly open" if allow_all
                                    else f"{CONFIG_LOGIN}: {', '.join(cfg)}" if cfg else ""))
    elif drf is False and (public or index.login_middleware):
        ep.e2_auth = _plain_view_auth(index, public)      # DRF views keep their permissions: these only lift the middleware
    elif drf is False and index.default_permissions is not None:
        # DRF's DEFAULT_PERMISSION_CLASSES only guards DRF views. A plain Django view (View, TemplateView,
        # a function) is not covered by it, so claiming "login" from it would be false.
        ep.e2_auth = Edge(UNKNOWN, note="plain Django view: no login decorator or mixin found, and the DRF "
                                        "default permission does not apply to it — verify")
    elif index.default_permissions is not None:
        dp = index.default_permissions
        item = f"DEFAULT_PERMISSION_CLASSES={dp}"
        keys, cfg = _key_only(index, [item]), _config_logins(index, [item])
        ep.e2_auth = _key_edge([item], keys) if keys else Edge(
            VERIFIED, [item], note=f"{CONFIG_LOGIN}: {', '.join(cfg)}" if cfg
            else "DRF settings default" + (" — open" if allows_anyone(item) else ""))
    elif index.drf_present:
        # DRF with no DEFAULT_PERMISSION_CLASSES → framework default is AllowAny (open)
        ep.e2_auth = Edge(VERIFIED, ["AllowAny"],
                          note="DRF default (no DEFAULT_PERMISSION_CLASSES set → permits all)")
    elif drf is not False and index.drf_unreadable:
        ep.e2_auth = Edge(UNKNOWN, note="the REST_FRAMEWORK settings are built at runtime, so DRF's default permission "
                                        "could not be read — verify")
    else:
        ep.e2_auth = Edge(UNKNOWN, note="no permission_classes and no DRF default resolvable")

    # walk methods with 1-level follow into self-methods (own and inherited) and module funcs
    build_edges(ep, own_methods if cls is not None else methods, index, owner_file,
                self_type=(name if cls is not None else None),
                class_methods=own if cls is not None else {},
                bindings=_class_bindings(index, cls, cfile) if cls is not None else None,
                ext_roots=(methods, class_methods) if cls is not None else None, implicit_db=implicit_db,
                per_method_file=viewset_actions is not None)
    return ep


def build_edges(ep, method_nodes, index, owner_file, self_type=None, class_methods=None, bindings=None,
                ext_roots=None, http=True, implicit_db=None, per_method_file=False):
    """Fill an Endpoint's behaviour edges (E3–E7 + resolved tables) by walking the handler's
    function bodies, following 1–2 levels into helpers. Framework-agnostic — Django resolves a
    class/func handler upstream and passes its methods here; Flask/FastAPI pass the single
    decorated function. The FactCollector + scorers below are pure Python analysis.
    `ext_roots` = (methods, class_methods) for the extended walk only (a view's inherited get())."""
    global _EXT, _ext_seen
    ext_methods, ext_class_methods = ext_roots or (method_nodes, class_methods)
    # same roots and the older walk met nothing the extended one handles → it would add nothing
    _ext_seen = list(ext_methods) != list(method_nodes) or (ext_class_methods or {}) != (class_methods or {}) \
        or any(getattr(m, "lc_file", owner_file) != owner_file for m in ext_methods)
    ep.lc_walk = {"method_nodes": ext_methods, "owner_file": owner_file, "self_type": self_type,
                  "class_methods": ext_class_methods or {}, "bindings": bindings}
    agg = FactCollector(_rel(index, owner_file), known_models=set(index.classes))
    stops = []
    for ext in (False, True):     # older engine first: scorers keep each fact's first location
        if ext and not _ext_seen:
            break
        followed = set()
        seen = set()                                    # every fact key found ANYWHERE in this endpoint
        stop = {"reason": "dried_out", "depth": 0, "first_fact": None}   # adaptive-follow outcome
        roots, cmethods = (ext_methods, ext_class_methods) if ext else (method_nodes, class_methods)
        _EXT = ext
        try:
            for m in roots:                             # an inherited method reports from (and imports of) its own file
                _walk_follow(m, agg, index, getattr(m, "lc_file", owner_file) if (ext or per_method_file) else owner_file,
                             cmethods or {}, followed, depth=0, self_type=self_type, seen=seen, dry_streak=0,
                             stop=stop, bindings=bindings)
        finally:
            _EXT = True
        stops.append(stop)
    ep.follow_depth = max(s["depth"] for s in stops)    # deepest fact-bearing hop reached (observability)
    # 'dried_out' complete, else possibly-incomplete (either walk hitting a cap may have missed facts)
    ep.follow_stop = next((s["reason"] for s in stops if s["reason"] != "dried_out"), "dried_out")
    agg.db += implicit_db or []       # after the walks, so every walked fact keeps its first location
    if not http:          # a command/task/signal has no HTTP response: a returned value goes nowhere public
        agg.leaks = [lk for lk in agg.leaks if lk[1] != "response"]
    ep.e3_db_tables = _score_db(agg)
    ep.e4_external = _score_external(agg)
    ep.e5_async = _score_async(agg)
    ep.e6_pii = _score_pii(agg)
    ep.e7_cache = _score_cache(agg)
    ep.writes_cols = [{"model": m, "cols": (sorted(c) if c is not None else None), "loc": f"{f}:{ln}"}
                      for (m, f, ln), c in sorted(agg.write_cols.items())]
    # resolve each touched model to its real SQL table (declared db_table/__tablename__, else convention)
    for model in sorted({m for m, _k, _f, _l in agg.db if m and m != "<instance>"}):   # a set's order varies per process
        tbl, explicit = index.table_for(model)
        if not tbl and _is_external_model(index, model):
            tbl, explicit = EXTERNAL_MODELS[model], True
        if tbl:
            ep.tables[model] = {"table": tbl, "explicit": explicit}
    return ep


# --- adaptive follow depth (was a flat MAX_FOLLOW_DEPTH=3) --------------------------------------
# Depth is no longer a magic constant. A branch deepens while it keeps revealing NEW facts and stops
# once it "dries out" — DRY_STREAK_K consecutive fact-bearing hops that add nothing new. This adapts
# to the repo, the endpoint, and its abstraction depth automatically: measured recall saturates at
# depth 4 on one service and 5 on another (measured on real Django repos), and a
# findings-driven stop reproduces each without per-repo tuning. Deeper follow is ~free — wall time is
# flat across depth because `followed` + pass-through-free already bound the work — so the ceiling is
# a loose safety net, not the primary limit.
DEPTH_CEILING = 8      # hard safety cap on fact-bearing hops; rarely the actual stop (dry-streak is)
DRY_STREAK_K = 3       # stop a branch after K fact-bearing hops that reveal NO new fact (the adaptive
                       # stop). K=3 makes the walk a provable recall-superset of the old flat depth-3.
FOLLOW_BUDGET = 250    # unchanged global backstop on total functions followed per endpoint. The
                       # `followed` set prevents re-visiting, so this only caps pathological fan-out.
# Extended follow (inherited view methods, built containers, function aliases, param defaults, keyword
# bindings). build_edges walks once with it off — exactly the older engine — then once with it on, and
# keeps both: the new edges can only ADD facts, never push an old one out of the budget or re-locate it.
_EXT = True
_ext_seen = False   # the older walk met something the extended walk handles; if not, that walk is skipped


def _ext_would_fire():
    global _ext_seen
    _ext_seen = True


def _fact_keys(local):
    """Content identity of a frame's facts — the marginal-yield signal ("did this frame teach us
    anything new?"). Excludes the volatile line number (keeps the file, for cross-file distinctness)
    and the cosmetic '*'/'(via call)' tags — computed on the RAW frame before `_tag_indirect` runs —
    so the new-vs-seen decision is a pure, hash-seed-independent function of the source."""
    keys = set()
    for (m, k, f, _ln) in local.db:        keys.add(("db", m, k.rstrip("*"), f))
    for (r, d, f, _ln) in local.external:  keys.add(("ext", r, d, f))
    for (me, t, f, _ln) in local.async_:   keys.add(("async", me, t, f))
    for (k, d, f, _ln) in local.cache:     keys.add(("cache", k.rstrip("*"), d, f))
    for (a, f, _ln) in local.pii:          keys.add(("pii", a, f))
    for (fld, snk, f, _ln) in local.leaks: keys.add(("leak", fld, snk, f))
    return keys


def _manager_followable(index, model, method):
    """True if `model.objects.<method>()` is a custom Manager method we can actually follow (the
    Manager class is in the repo and defines the method) — so the call needs no fallback read."""
    mgr = index.model_managers.get(model)
    if not mgr:
        return False
    cls, _ = index.find_class(mgr)
    return cls is not None and any(
        isinstance(m, ast.FunctionDef) and m.name == method for m in cls.body)


def _positional_params(fn):
    """The params a call's positional args land in: a leading self/cls is skipped so methods align too."""
    params = [a.arg for a in (fn.args.posonlyargs + fn.args.args)]
    return params[1:] if params and params[0] in ("self", "cls") else params


def _seed_from_args(callee, arg_models):
    """Map a callee's params to the concrete models passed at the call site: `fetch_all(Product)` +
    `def fetch_all(model)` → {model: Product}."""
    if not arg_models or not isinstance(callee, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return {}
    params = _positional_params(callee)
    return {params[i]: arg_models[i]
            for i in range(min(len(params), len(arg_models))) if arg_models[i]}


def _arg_bindings(fn, sets):
    """{param: config object} per distinct call site that passes one; `[{}]` when none does."""
    out = []
    for s in sets or []:
        pos, kw = s if isinstance(s, tuple) else (s, {})       # (positional, {keyword: binding}) per call site
        params = {a.arg for a in fn.args.posonlyargs + fn.args.args + fn.args.kwonlyargs} \
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) else set()
        b = {**_seed_from_args(fn, pos), **{k: v for k, v in kw.items() if k in params}}
        if b not in out:
            out.append(b)
    return out or [{}]


def _duck_alternatives(index, cls_name):
    """Other repo classes that define one of `cls_name`'s public methods: objects a caller could pass in its
    place (`NonUserSink` for a `LeadSink` default). shortcut: matched by method name, so a common name
    (`run`, `get`) counts as an alternative too, which only makes the default assumption rarer."""
    impl = getattr(index, "_impl_memo", None)
    if impl is None:
        impl = {}
        for cn, defs in index.classes.items():
            for cnode, _p in defs:
                for m in cnode.body:
                    if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef)) and not m.name.startswith("_"):
                        impl.setdefault(m.name, set()).add(cn)
        index._impl_memo = impl
    cls, _ = index.find_class(cls_name)
    own = [m.name for m in (cls.body if cls is not None else [])
           if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef)) and not m.name.startswith("_")]
    return sorted(set().union(*(impl.get(n, set()) for n in own)) - {cls_name}) if own else []


def _assumed_flags(fn, passed_unknown, arg_b):
    """`{"?sink": "?"}` for each param the caller passed (by name or position) with an unknown type
    that has a module-singleton default (`sink=sinks.DEFAULT_SINK`), so the callee can flag the default it
    then assumes. Only those params get a flag, so the follow key changes for very few calls."""
    if not passed_unknown or not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return {}
    pos = fn.args.posonlyargs + fn.args.args
    defaults = dict(zip([a.arg for a in pos[len(pos) - len(fn.args.defaults):]], fn.args.defaults))
    defaults.update({a.arg: d for a, d in zip(fn.args.kwonlyargs, fn.args.kw_defaults) if d is not None})
    params = _positional_params(fn)
    names = {params[s] if isinstance(s, int) else s for s in passed_unknown
             if not isinstance(s, int) or s < len(params)}
    return {f"?{p}": "?" for p in sorted(names)
            if p not in (arg_b or {}) and isinstance(defaults.get(p), (ast.Name, ast.Attribute))}


_Target = namedtuple("_Target", "key fn file classmethods self_type seed_types bindings manager_model")
_BUILTINS = frozenset(dir(builtins))


def _is_outside_call(index, name, owner_file):
    """A bare call that runs code outside the repo, so a same-named repo def elsewhere is not what runs: a builtin
    (`list(x)`, `set()`, `Exception(...)`) the module neither defines nor imports, or a name imported only from a
    library (`from django.shortcuts import redirect`, while kitsune has a `redirect` view)."""
    if any(c[1] == owner_file for c in [*index.funcs.get(name, ()), *index.classes.get(name, ())]):
        return False
    imps = index.from_imports.get(owner_file, {}).get(name)
    if imps:
        return all(not level and module and not index.is_repo_module(module) for module, _o, level in imps)
    return name in _BUILTINS and name not in index.import_aliases.get(owner_file, {})


def _frame_collector(index, owner_file, self_type=None, seed_types=None, bindings=None,
                     manager_model=None, cls=None):
    """Build a fact collector for one followed frame, seeded exactly as `_walk_follow` always did."""
    owner_rel = _rel(index, owner_file)
    local = (cls or FactCollector)(owner_rel, consts=index.consts_for(owner_file),
                                   class_models=index.class_models, self_type=self_type,
                                   known_models=set(index.classes), manager_model=manager_model, index=index)
    if seed_types:
        local.var_types.update(seed_types)     # bind params to the models passed at the call site
    for k, b in (bindings or {}).items():      # injected models: class attrs / a config object's fields
        if isinstance(b, str):
            local.var_types[k] = b
        else:
            local.inst_fields[k] = b
            if "." not in k:
                local.instance_types[k] = b[0]
    return local


def _callee_targets(local, index, owner_file, classmethods, bindings, only=None):
    """Yield every resolvable callee of `local` in follow order. `only` filters to a set of call keys:
    ("self", mname), ("func", fname), ("typed", cname, mname) or ("manager", cname, mname)."""
    def wanted(*key):
        return only is None or key in only

    owner_rel = _rel(index, owner_file)
    self_b = {k: v for k, v in (bindings or {}).items() if k.startswith(("self.", "cls."))}
    for mname in sorted(set(local.self_calls)):
        if not wanted("self", mname):
            continue
        meth = classmethods.get(mname)
        if meth is None:
            continue
        for arg_b in _arg_bindings(meth, local.call_arg_insts.get(f"self.{mname}")):
            sub = {**self_b, **arg_b}            # same instance → its bindings carry to siblings
            key = f"self:{owner_rel}:{mname}" + _bind_sig(sub)
            yield _Target(key, meth, getattr(meth, "lc_file", owner_file), classmethods,
                          self_type=local.self_type,
                          seed_types=_seed_from_args(meth, local.call_arg_models.get(f"self.{mname}")),
                          bindings=sub, manager_model=None)

    for fname in sorted(set(local.func_calls) - local.local_names):
        if not wanted("func", fname):
            continue
        aliases = local.func_aliases.get(fname)
        if aliases and not _EXT:
            _ext_would_fire()
        for real in (aliases if _EXT else None) or [fname]:   # `handler(log)` → each function it may hold
            if _is_outside_call(index, real, owner_file):
                continue
            node, ffile = index.find_func(real, near=owner_file, toplevel_only=True)
            kfile = ""
            if node is not None:
                inode, ifile = index.find_func_imported(real, owner_file)     # the import beats directory distance
                if inode is not None and inode is not node:
                    if _EXT:
                        node, ffile, kfile = inode, ifile, "@" + _rel(index, ifile)   # own key: not the nearer namesake's
                    else:
                        _ext_would_fire()
            if node is None:
                # a built repo container (`return CampaignList(qs)`): its __init__ runs now, and whoever slices
                # or iterates it later (Django's Paginator) runs __getitem__/__iter__. A built form runs its
                # __init__, which sets field querysets (`self.fields["x"].queryset = Topic.objects…`) the form
                # reads when it renders or validates. Only these: following every constructed class (serializers,
                # exceptions) spends the follow budget elsewhere.
                # shortcut: assumes a constructed container gets iterated/sliced, upgrade to flow-typed tracking
                # if it over-credits
                ccls, cfile = index.find_class(real, near=owner_file)
                if ccls is not None and real not in _NON_ORM_CLASSES and not _is_model(index, real):
                    inh = _inherited_methods(index, real, near=cfile, resolve=True)
                    form = "__init__" in inh and bool(_base_names(index, real, cfile) & _FORM_BASES)
                    if not form and "__getitem__" not in inh and "__iter__" not in inh:
                        continue
                    if not _EXT:
                        _ext_would_fire()
                        continue
                    for mname in ("__init__",) if form else _CTOR_IMPLICIT:
                        if mname in inh:
                            m = inh[mname]
                            yield _Target(f"ctor:{real}.{mname}", m, getattr(m, "lc_file", cfile), inh,
                                          self_type=real, seed_types=None, bindings=None, manager_model=None)
                continue
            for arg_b in _arg_bindings(node, local.call_arg_insts.get(fname)):
                arg_b = {**arg_b, **_assumed_flags(node, local.call_unknown_args.get(fname), arg_b)}
                key = f"func:{real}{kfile}" + _bind_sig(arg_b)
                yield _Target(key, node, ffile, {}, self_type=None,
                              seed_types=_seed_from_args(node, local.call_arg_models.get(fname)),
                              bindings=arg_b, manager_model=None)

    mod_imports = index.imports_for(owner_file)
    for cname, mname in sorted(set(local.typed_calls)):
        if not wanted("typed", cname, mname):
            continue
        # resolve an instance variable to the class it holds: `profile_helper.validate()` where
        # `profile_helper = cus_api_helper.UpdateProfileFlow(req)` → follow UpdateProfileFlow.validate.
        target_cls = local.instance_types.get(cname) or local.var_types.get(cname) or cname
        key = f"{target_cls}.{mname}"
        cls, cfile = index.find_class(target_cls, near=owner_file)
        if cls is not None:
            method = next((m for m in cls.body if isinstance(m, ast.FunctionDef) and m.name == mname), None)
            if method is None:
                if mname in _VALIDATION_ENTRY:           # `form.is_valid()` runs clean() / clean_<field>()
                    inh = _inherited_methods(index, target_cls)
                    for vname, vm in sorted(inh.items()):
                        if vname not in _VALIDATORS and not vname.startswith(_VALIDATOR_PREFIXES):
                            continue
                        vkey = f"{target_cls}.{vname}"
                        yield _Target(vkey, vm, getattr(vm, "lc_file", cfile), inh,
                                      self_type=target_cls, seed_types=None, bindings=None,
                                      manager_model=None)
                continue
            # the receiver's bindings: its class attrs, under the fields of the config object it holds
            inst = local.inst_fields.get(cname)
            recv_b = {**_class_bindings(index, cls, cfile),
                      **({f"self.{k}": v for k, v in inst[1].items()} if inst else {})}
            cls_methods = {m.name: m for m in cls.body if isinstance(m, ast.FunctionDef)}
            for arg_b in _arg_bindings(method, local.call_arg_insts.get(f"{cname}.{mname}")):
                sub = {**recv_b, **arg_b}
                bkey = key + _bind_sig(sub)
                yield _Target(bkey, method, cfile, cls_methods, self_type=target_cls,
                              seed_types=_seed_from_args(method, local.call_arg_models.get(f"{cname}.{mname}")),
                              bindings=sub, manager_model=None)
        elif cname in mod_imports or cname in index.far_imports.get(owner_file, {}):
            # `cname` is a repo module (`from . import cname` / `from pkg import cname`); a module-level call
            mod_file = mod_imports.get(cname)
            if mod_file is None:                  # found by dotted suffix: the extended walk's alone
                if not _EXT:
                    _ext_would_fire()
                    continue
                mod_file = index.far_imports[owner_file][cname]
            node, ffile = index.find_func(mname, near=mod_file, toplevel_only=True)
            if node is None:
                continue
            for arg_b in _arg_bindings(node, local.call_arg_insts.get(key)):
                arg_b = {**arg_b, **_assumed_flags(node, local.call_unknown_args.get(key), arg_b)}
                bkey = key + _bind_sig(arg_b)
                yield _Target(bkey, node, ffile, {}, self_type=None,
                              seed_types=_seed_from_args(node, local.call_arg_models.get(key)),
                              bindings=arg_b, manager_model=None)

    for cname, mname in sorted(set(local.manager_calls)):
        if not wanted("manager", cname, mname):
            continue
        key = f"manager:{cname}.{mname}"
        mgr = index.model_managers.get(cname)
        if not mgr:
            continue
        mcls, mfile = index.find_class(mgr, near=owner_file)
        if mcls is None:
            continue
        method = next((m for m in mcls.body if isinstance(m, ast.FunctionDef) and m.name == mname), None)
        if method is None:
            continue
        mcls_methods = {m.name: m for m in mcls.body if isinstance(m, ast.FunctionDef)}
        yield _Target(key, method, mfile, mcls_methods, self_type=mgr, seed_types=None,
                      bindings=None, manager_model=cname)


def _walk_follow(fn, agg, index, owner_file, classmethods, followed, depth, self_type=None,
                 seen=None, dry_streak=0, stop=None, seed_types=None, manager_model=None, bindings=None):
    """Collect facts in `fn`; recurse into the functions it calls with an ADAPTIVE, findings-driven
    depth (see the constants above). A branch keeps descending while it reveals NEW facts and brakes
    once it dries out — so deep service/repository stacks get chased and thin handlers stop early,
    with no magic depth number.

    Facts in the handler itself (depth 0) are direct; anything reached through a call (depth ≥ 1) is
    tagged "(via call)" so the report stays honest about indirection. `self_type` is the class `fn`
    belongs to, so a `self.objects.x()` inside it resolves to that class's table.

    `seen` (per-endpoint, shared) is every fact key discovered so far; `dry_streak` (per-branch, by
    value) counts consecutive fact-bearing hops that revealed nothing new; `stop` (shared) records
    the deepest hop reached and why the walk ended — for the published-blindspot report.
    """
    if seen is None:
        seen = set()
    if stop is None:
        stop = {"reason": "dried_out", "depth": 0, "first_fact": None}
    local = _frame_collector(index, owner_file, self_type, seed_types, bindings, manager_model)
    local.visit(fn)
    agg.assumed_defaults += [a for a in local.assumed_defaults if a not in agg.assumed_defaults]
    agg.unfollowed_params += [a for a in local.unfollowed_params if a not in agg.unfollowed_params]
    # A custom-manager call (`Order.objects.import_batch()`) records NO fact at the call site — the
    # Manager is followed below and its body supplies the real reads/writes. If the Manager can't be
    # resolved (not in the repo), keep a fallback READ so the table isn't lost entirely.
    for m_model, m_method, m_fl, m_ln in local.manager_fallback:
        if not _manager_followable(index, m_model, m_method):
            tag = "" if depth == 0 else "*"
            agg.db.append((m_model, "read" + tag, local.file, m_ln))
    if depth == 0:
        agg.db += local.db
        _merge_write_cols(agg, local)
        agg.external += local.external
        agg.async_ += local.async_
        agg.cache += local.cache
        agg.pii += local.pii
        agg.leaks += local.leaks
    else:
        _tag_indirect(agg, local)      # reached via a call → mark it

    # marginal-yield signal: what did THIS frame teach us that we didn't already know? Computed on the
    # raw frame (line- and tag-independent) so it's deterministic and stable across runs.
    keys = _fact_keys(local)
    new_keys = keys - seen
    # path-local novelty: children inherit this frame's + its ANCESTORS' facts, never a SIBLING's. A
    # single shared `seen` let an earlier sibling's finds count as "already seen" for a later branch,
    # advancing that branch's dry-streak on facts it never itself saw — silently dropping the branch's
    # own unique deep reads while still labelling the endpoint 'dried_out' (complete). Forking a fresh
    # set per frame keeps each branch's dry-out decision its own, restoring the equals-unbounded recall.
    child_seen = seen | keys
    contributed = bool(keys)                       # same "has any facts" test as before
    if new_keys and depth > stop["depth"]:
        stop["depth"] = depth                      # deepest hop that actually YIELDED a new fact
    if new_keys and stop["first_fact"] is None:
        stop["first_fact"] = depth

    # Depth AND the dry-streak both treat a pass-through frame — a facade/delegator carrying no facts
    # of its own, just forwarding — as FREE: plumbing layers never spend depth or advance the streak,
    # so we reach the real data logic through any amount of indirection. A fact-bearing frame advances
    # depth; it resets the streak if it revealed something new, else it extends the dry run.
    if depth == 0:
        child_depth, child_streak = depth + 1, 0
    elif contributed:
        child_depth = depth + 1
        child_streak = 0 if new_keys else dry_streak + 1
    else:
        child_depth, child_streak = depth, dry_streak

    # dry-out is the natural, COMPLETE stop — return with no reason so the label stays 'dried_out'.
    if child_streak >= DRY_STREAK_K:
        return

    def _capped():
        """Record a possibly-incomplete stop ONLY at the point a resolvable, not-yet-followed child is
        about to be skipped for a cap — so 'ceiling'/'budget' never fires on a leaf (or an all-already-
        followed frame) that merely touched the boundary while actually being complete."""
        if child_depth > DEPTH_CEILING:
            stop["reason"] = "ceiling"
            return True
        if len(followed) >= FOLLOW_BUDGET:
            stop["reason"] = "budget"
            return True
        return False

    for t in _callee_targets(local, index, owner_file, classmethods, bindings):
        if t.key in followed: continue
        if _capped(): return
        followed.add(t.key)
        _walk_follow(t.fn, agg, index, t.file, t.classmethods, followed, child_depth, self_type=t.self_type,
                     seen=child_seen, dry_streak=child_streak, stop=stop, seed_types=t.seed_types,
                     bindings=t.bindings, manager_model=t.manager_model)


def _merge_write_cols(agg, sub):
    for k, v in sub.write_cols.items():
        if k in agg.write_cols:
            cur = agg.write_cols[k]
            agg.write_cols[k] = None if (cur is None or v is None) else (cur | v)
        else:
            agg.write_cols[k] = v


def _tag_indirect(agg, sub):
    # facts discovered one level down are still real, but flagged as inter-procedural
    agg.db += [(m, k + "*", f, ln) for (m, k, f, ln) in sub.db]
    _merge_write_cols(agg, sub)
    agg.external += [(r, d + " (via call)", f, ln) for (r, d, f, ln) in sub.external]
    agg.async_ += [(mech + " (via call)", t, f, ln) for (mech, t, f, ln) in sub.async_]
    agg.cache += [(k + "*", d, f, ln) for (k, d, f, ln) in sub.cache]
    agg.pii += sub.pii
    agg.leaks += sub.leaks     # a leak fully inside a helper is still an intra-procedural leak


def _first_loc(seen, key, f, ln):
    """Keep the first source location seen for a fact key."""
    if key not in seen:
        seen[key] = f"{f}:{ln}"


def _score_db(agg) -> Edge:
    unfollowed = getattr(agg, "unfollowed_params", [])
    if not agg.db and not unfollowed:
        return Edge(NA)
    seen, indirect, unknown = {}, False, False
    for model, kind, f, ln in agg.db:
        ind = kind.endswith("*")
        indirect = indirect or ind
        unknown = unknown or model == "<instance>"
        _first_loc(seen, f"{model}:{kind.rstrip('*')}{' (via call)' if ind else ''}", f, ln)
    items = [f"{fact} @ {loc}" for fact, loc in seen.items()]
    assumed = getattr(agg, "assumed_defaults", [])
    status = POTENTIAL if (indirect or unknown or assumed or unfollowed) else VERIFIED
    notes = (["write hidden in manager/service"] if indirect else []) + (
        [f"assumed param default {', '.join(assumed)} (the caller passes its own object of unknown type)"]
        if assumed else []) + (
        [f"not followed: {'; '.join(unfollowed)} (the caller passes an object of unknown type)"]
        if unfollowed else [])
    return Edge(status, items, note="; ".join(notes))


def _score_external(agg) -> Edge:
    if not agg.external:
        return Edge(NA)
    seen = {}
    via = cfg = partial = unk = False
    for r, d, f, ln in agg.external:
        via = via or "via call" in d
        clean = d.replace(" (via call)", "")
        cfg = cfg or clean.startswith("settings.")
        unk = unk or clean == "?"           # nothing at all resolved → blunt ?
        partial = partial or "{" in clean   # host/path with a runtime {placeholder} → known-but-partial
        _first_loc(seen, f"{r} -> {d}", f, ln)
    items = [f"{fact} @ {loc}" for fact, loc in seen.items()]
    # never a clean ✓ when the destination isn't fully pinned down: verify by hand.
    status = POTENTIAL if (via or cfg or partial or unk) else VERIFIED
    note = "; ".join(x for x in ["indirect" if via else "", "host in settings" if cfg else "",
                                 "dest partially resolved" if partial else "",
                                 "dest unresolved" if unk else ""] if x)
    return Edge(status, items, note=note)


def _score_async(agg) -> Edge:
    if not agg.async_:
        return Edge(NA)
    seen = {}
    for mech, t, f, ln in agg.async_:
        _first_loc(seen, f"{mech} -> {t}", f, ln)
    items = [f"{fact} @ {loc}" for fact, loc in seen.items()]
    return Edge(POTENTIAL, items, note="pattern-detected; not in a Celery-only view")


def _score_cache(agg) -> Edge:
    if not agg.cache:
        return Edge(NA)
    seen, indirect, unk = {}, False, False
    for kind, detail, f, ln in agg.cache:
        ind = kind.endswith("*")
        indirect = indirect or ind
        unk = unk or "{" in detail or detail.endswith(" ?")   # key not fully pinned down
        _first_loc(seen, f"{kind.rstrip('*')} {detail}{' (via call)' if ind else ''}", f, ln)
    items = [f"{fact} @ {loc}" for fact, loc in seen.items()]
    status = POTENTIAL if (indirect or unk) else VERIFIED
    return Edge(status, items, note="via helper" if indirect else "")


PERSON_MODELS = {"User", "Profile", "UserProfile", "Student", "Customer", "Account",
                 "Applicant", "Lead", "Contact", "Address"}


def _score_pii(agg) -> Edge:
    seen = {}
    for attr, f, ln in agg.pii:
        _first_loc(seen, attr, f, ln)
    for model, kind, f, ln in agg.db:
        if model in PERSON_MODELS and kind.rstrip("*").startswith("read"):
            _first_loc(seen, f"reads {model}", f, ln)
    # Split traced leaks by WHERE the PII goes. A sensitive field reaching a THIRD PARTY — an external
    # API, a log, a task queue — is the real egress concern (✓). The same field merely returned to the
    # CLIENT in the response is worth surfacing but is a weaker signal (⚠): ~85% of "traced leaks"
    # across the repos we measured are just an endpoint handing a caller back its own data, and lumping those
    # in with third-party egress buried the ~3-per-1000 that actually matter.
    offplatform, client = {}, {}
    for field, sink, f, ln in agg.leaks:
        _first_loc(client if sink == "response" else offplatform, f"{field} → {sink}", f, ln)
    egress = bool(agg.external or agg.async_)
    if not seen and not offplatform and not client:
        return Edge(NA)
    src_items = [f"{fact} @ {loc}" for fact, loc in seen.items()]
    off_items = [f"{fact} @ {loc}" for fact, loc in offplatform.items()]
    cli_items = [f"{fact} @ {loc}" for fact, loc in client.items()]
    if offplatform:
        # a sensitive field flows OFF-PLATFORM (external call / log / queue) — the real leak.
        return Edge(VERIFIED, off_items + cli_items + src_items,
                    note="traced: a sensitive field flows off-platform (external / log / task queue)")
    if client:
        # PII flows back to the client in the response — real, but not a third-party leak.
        return Edge(POTENTIAL, cli_items + src_items,
                    note="a sensitive field is returned to the client — verify the caller is authorised")
    if egress:
        # source and an egress path co-occur but no flow was traced between them → honestly potential
        return Edge(POTENTIAL, src_items,
                    note="PII source co-occurs with an egress path — object-level taint not traced")
    return Edge(UNKNOWN, src_items, note="PII source read; downstream egress not proven")


def _rel(index, path):
    return os.path.relpath(path, index.root).replace(os.sep, "/") if path else ""


def _abs(index, rel):
    """The native path of a `_rel` path, so it matches the index's keys on Windows too."""
    return os.path.join(index.root, *rel.split("/"))


# ---- top-level -----------------------------------------------------------------------

# ---- non-HTTP entrypoints ---------------------------------------------------------------
# Celery tasks, management commands and signal receivers write the same tables as HTTP views but route
# discovery can't see them. Each becomes an entrypoint analyzed by the SAME handler analyzer; its `kind`
# tells consumers it isn't network-reachable, so auth is n/a — never an "unauthenticated" finding.
_TASK_DECOS = {"shared_task", "task", "periodic_task", "app_task"}      # celery @shared_task / @app.task
_SIGNAL_DECOS = {"receiver"}                                           # django @receiver(post_save, …)
# what Celery itself fires: app hooks (`@app.on_after_finalize.connect`) and celery.signals (`@beat_init.connect`)
_CELERY_SIGNALS = {"on_configure", "on_after_configure", "on_after_finalize", "on_after_fork",
                   "beat_init", "beat_embedded_init", "celeryd_init", "celeryd_after_setup", "import_modules",
                   "worker_init", "worker_before_create_process", "worker_ready", "worker_process_init",
                   "worker_process_shutdown", "worker_shutting_down", "worker_shutdown", "heartbeat_sent",
                   "before_task_publish", "after_task_publish", "task_received", "task_prerun", "task_postrun",
                   "task_success", "task_failure", "task_retry", "task_revoked", "task_rejected", "task_unknown",
                   "task_internal_error", "setup_logging", "after_setup_logger", "after_setup_task_logger"}
DJANGO_SIGNALS = {"pre_save", "post_save", "pre_delete", "post_delete", "m2m_changed", "pre_init",
                  "post_init", "pre_migrate", "post_migrate", "request_started", "request_finished",
                  "got_request_exception", "user_logged_in", "user_logged_out", "user_login_failed"}


def _signal_connect(node):
    """`post_save.connect(handler, sender=Order)` → ("handler", "post_save", "Order"), else None. Only
    Django's built-in signals, so `ssh.connect(host)` / `conn.connect()` are never taken for wiring."""
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "connect"
            and node.args and isinstance(node.args[0], ast.Name)):
        return None
    sig = _dotted(node.func.value).split(".")[-1]
    if sig not in DJANGO_SIGNALS:
        return None
    sender = next((_dotted(k.value).split(".")[-1] for k in node.keywords if k.arg == "sender"), "")
    return node.args[0].id, sig, sender


def _deco_names(node):
    names = set()
    for d in getattr(node, "decorator_list", []):
        f = d.func if isinstance(d, ast.Call) else d
        names.add(f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", ""))
    return names


def _celery_hook(node):
    """`@app.on_after_finalize.connect` → "on_after_finalize", `@beat_init.connect` → "beat_init": the Celery
    signal that runs the function."""
    for d in node.decorator_list:
        parts = _dotted(d.func if isinstance(d, ast.Call) else d).split(".")
        if len(parts) > 1 and parts[-1] == "connect" and parts[-2] in _CELERY_SIGNALS:
            return parts[-2]
    return ""


def _receiver_trigger(node):
    """`@receiver(post_save, sender=Order)` → "post_save:Order" — what fires the handler."""
    for d in node.decorator_list:
        if isinstance(d, ast.Call) and _dotted(d.func).split(".")[-1] == "receiver" and d.args:
            sig = _dotted(d.args[0]).split(".")[-1] or "signal"
            sender = next((_dotted(k.value).split(".")[-1] for k in d.keywords if k.arg == "sender"), "")
            return f"{sig}:{sender}" if sender else sig
    return "signal"


def _job_ep(index, kind, route, name, method_nodes, path, trigger, self_type=None, class_methods=None,
            line=None, owner_file=None, via="", bindings=None):
    """`path`/`line` is where the entrypoint is declared; `owner_file` is where its code lives, when
    that differs (a command whose handle() is inherited from a base in another module)."""
    key = ["j", kind, route, name, _rel(index, path), trigger, self_type, line,
           _rel(index, owner_file) if owner_file else None, via,
           [m.name for m in method_nodes], sorted(class_methods or {}), repr(bindings)]

    def compute():
        outer = index.begin(path)
        ep = Endpoint(route=route, handler=name, kind=kind)
        try:
            ep.file, ep.line, ep.methods = _rel(index, path), line or method_nodes[0].lineno, [trigger]
            ep.e1_route_handler = Edge(VERIFIED, [f"{name} @ {ep.file}:{ep.line}"] + ([via] if via else []))
            ep.e2_auth = Edge(NA, note=f"not reachable over HTTP — runs as a {kind}")
            build_edges(ep, method_nodes, index, owner_file or path, self_type=self_type,
                        class_methods=class_methods or {}, bindings=bindings, http=False)
            return ep
        finally:
            if outer:
                index.end(ep)
    return _reuse_or(index, key, compute)


def _inherited_methods(index, cls_name, _stack=(), near="", resolve=False):
    """{name: def} of repo class `cls_name` plus what it inherits from repo bases — nearest class wins.
    Each def is tagged with its own module (`lc_file`) and class (`lc_cls`), so a followed self.x()
    resolves and reports there. With `resolve`, bases resolve from the subclass's file, through
    `import X as Y` aliases (older callers keep the plain repo-wide name lookup).
    shortcut: name-based base lookup, not C3 MRO (a diamond or a repo mixin after an external base can
    pick the wrong method), upgrade if a real case shows up."""
    cls, cfile = index.find_class(cls_name, near=near if resolve else "")
    if cls is None or cls_name in _stack:
        return {}
    out = {}
    aliases = index.import_aliases.get(cfile, {}) if resolve else {}
    for b in reversed(cls.bases):
        bn = _base_id(b) if resolve else (b.id if isinstance(b, ast.Name) else getattr(b, "attr", ""))
        bn = aliases.get(bn, bn)
        if bn:
            out.update(_inherited_methods(index, bn, _stack + (cls_name,), near=cfile, resolve=resolve))
    for m in cls.body:
        if isinstance(m, ast.FunctionDef):
            m.lc_file = cfile
            m.lc_cls = cls_name
            out[m.name] = m
    return out


def job_entrypoints(index, only=None):
    """Celery tasks, management-command handle() methods, signal receivers (`@receiver` and
    `post_save.connect(h, sender=M)`) and Celery signal handlers, each analyzed like an endpoint. Best-effort: one bad def never
    sinks the run. `methods` carries the trigger (celery / manage.py / post_save:Order)."""
    out, seen = [], {}

    def add(kind, route, name, nodes, path, trigger, **kw):
        if only is not None and route != only:
            return
        if (route, path) in seen:                  # one receiver wired to several senders (or decorated AND
            ep = seen[(route, path)]               # connected) → one entrypoint that lists every trigger
            if trigger not in ep.methods:
                ep.methods.append(trigger)
            return
        try:
            ep = _job_ep(index, kind, route, name, nodes, path, trigger, **kw)
        except Exception:
            return
        seen[(route, path)] = ep
        out.append(ep)

    for name, defs in index.funcs.items():                 # tasks + decorated receivers are functions
        for node, path, _toplevel in defs:
            decos = _deco_names(node)
            if decos & _TASK_DECOS:
                add("task", f"task:{name}", name, [node], path, "celery")
            elif decos & _SIGNAL_DECOS:
                add("signal", f"signal:{name}", name, [node], path, _receiver_trigger(node))
            elif "connect" in decos:                        # a Celery signal: runs when the worker or beat fires it
                hook = _celery_hook(node)
                if hook:
                    add("signal", f"signal:{name}", name, [node], path, f"celery:{hook}")
    for handler, sig, sender in index.signal_connects:
        node, path = index.find_func(handler, toplevel_only=True)
        if node is not None:
            add("signal", f"signal:{handler}", handler, [node], path, f"{sig}:{sender}" if sender else sig)
    for cname, defs in index.classes.items():              # management commands → their handle()
        for node, path in defs:
            if "management" + os.sep + "commands" not in path:
                continue
            if not any(_dotted(b).split(".")[-1].endswith("Command") for b in node.bases):
                continue
            methods = {m.name: m for m in node.body if isinstance(m, ast.FunctionDef)}
            handle = methods.get("handle") or methods.get("handle_noargs")
            kw = {}
            if handle is None:              # a thin subclass whose handle() comes from a shared base command
                for b in node.bases:
                    bn = _dotted(b).split(".")[-1]
                    handle, hfile = _find_method(index, bn, "handle")
                    if handle is not None:
                        for m in methods.values():
                            m.lc_file = path
                        methods = {**_inherited_methods(index, bn), **methods}   # subclass overrides win
                        kw = dict(line=node.lineno, owner_file=hfile,
                                  via=f"handle() inherited from {bn} @ {_rel(index, hfile)}:{handle.lineno}")
                        break
            if handle is None:
                continue
            cmd = os.path.splitext(os.path.basename(path))[0]      # Django: command name == file stem
            add("command", f"command:{cmd}", cname, [handle], path, "manage.py", self_type=cname,
                class_methods=methods, bindings=_class_bindings(index, node, path), **kw)
    return out


def analyze_repo(root: str, index=None):
    index = index or RepoIndex(root)
    results = []
    # Django / DRF — routes come from urls.py, handlers resolved by name
    for route, handler, urls_file, wraps in parse_endpoints(index):
        ep = analyze_handler(handler, index, near=urls_file, url_decos=wraps)
        ep.route = route
        results.append(ep)
    # DRF routers — `router.register("prefix", ViewSet)` anywhere in the repo
    try:
        for prefix, vs, rfile in router_registrations(index):
            results.extend(viewset_endpoints(index, prefix, vs, rfile))
    except Exception:
        pass                                    # additive; never break the URLconf path
    # Flask / FastAPI — routes come from decorators on the handler function itself
    try:
        from . import frameworks
        results.extend(frameworks.discover(index))
    except Exception:
        pass                                    # decorator frameworks are additive; never break Django
    results.extend(job_entrypoints(index))      # celery tasks / management commands / signal receivers
    # dedupe by (route, handler, file) — a repo could mix frameworks
    seen, out = set(), []
    for ep in results:
        key = (ep.route, ep.handler, ep.file)
        if key not in seen:
            seen.add(key)
            out.append(ep)
    _link_task_writes(out)
    for ep in out:
        text = (ep.route if ep.kind == "http" else ep.route + ep.handler).lower()
        ep.money_word = next((w for w in index.config.get("money_words", ()) if w in text), "")
    return out


def enqueued_task(item):
    """The task a `celery.…` async fact enqueues (`celery.delay -> process_csv_chunk @ f:12` → process_csv_chunk), else
    None."""
    if not item.startswith("celery.") or " -> " not in item:
        return None
    t = item.split(" -> ", 1)[1].rsplit(" @ ", 1)[0].replace(" (via call)", "").strip().strip("'\"")
    return t.split(".")[-1]


def _link_task_writes(eps):
    """Each endpoint's `task_writes`, from the facts of the repo tasks it enqueues.
    shortcut: one hop (a task that enqueues another is not followed), and a same-named task takes the first one."""
    writes = {}
    for ep in eps:
        if ep.kind == "task" and ep.e3_db_tables:
            w = sorted({i.split(" @ ")[0].replace(" (via call)", "").split(":")[0]
                        for i in ep.e3_db_tables.items or [] if ":write" in i and not i.startswith("<instance>")})
            if w:
                writes.setdefault(ep.handler, w)
    for ep in eps:
        if ep.kind == "http" and ep.e5_async:
            for t in filter(None, map(enqueued_task, ep.e5_async.items or [])):
                ep.task_writes += [f"{m}:write via task {t}" for m in writes.get(t, ()) if
                                   f"{m}:write via task {t}" not in ep.task_writes]


def to_dict(ep: Endpoint) -> dict:
    d = asdict(ep)
    return d
