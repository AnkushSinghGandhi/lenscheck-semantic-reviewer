"""Read the two setuptools source-root settings without runtime dependencies."""
from __future__ import annotations

import ast
import re

try:
    import tomllib
except ImportError:  # Python 3.9/3.10
    tomllib = None

_WHERE = ("tool", "setuptools", "packages", "find", "where")
_PACKAGE_DIR = ("tool", "setuptools", "package-dir")
# Preserve quoted strings (including multiline strings in unrelated metadata), and
# strip comments only outside strings. Newlines delimit top-level TOML statements.
_TOKEN = re.compile(
    r'"""(?:\\[\s\S]|[^\\])*?"""'
    r"|'''[\s\S]*?'''"
    r'''|"(?:\\[^\n]|[^"\\\n])*"|'[^'\n]*'|#[^\n]*|\n|[\[\]{}=.,]|[^\s#\[\]{}=.,"']+|[^\s]'''
)


def _string(token):
    if token.startswith("\"\"\"") or token.startswith("'''"):
        raise ValueError("multiline source root")
    if token.startswith("'") and token.endswith("'"):
        return token[1:-1]  # TOML literal strings have no escape processing
    if token.startswith('"') and token.endswith('"'):
        # TOML basic one-line strings use a subset of Python's string escapes.
        if re.search(r'\\(?!["\\bfnrtuU])', token[1:-1].replace("\\\\", "")):
            raise ValueError("invalid basic string escape")
        value = ast.literal_eval(token)
        if isinstance(value, str):
            return value
    raise ValueError("not a string")


def _key(tokens):
    parts = []
    for i, token in enumerate(tokens):
        if i % 2:
            if token != ".":
                raise ValueError("not a dotted key")
        elif re.fullmatch(r"[A-Za-z0-9_-]+", token):
            parts.append(token)
        else:
            parts.append(_string(token))
    if not tokens or len(tokens) % 2 == 0:
        raise ValueError("not a dotted key")
    return tuple(parts)


def _strings(value):
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        value = list(value.values())
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def _value(tokens):
    """Shortcut: just strings, arrays of strings, or inline tables of strings."""
    if len(tokens) == 1:
        return [_string(tokens[0])]
    if not tokens or (tokens[0], tokens[-1]) not in (("[", "]"), ("{", "}")):
        return []
    table = tokens[0] == "{"
    items = tokens[1:-1]
    if not table and items and items[-1] == ",":
        items = items[:-1]
    values = []
    # A comma in a quoted string is already inside one token.
    item = []
    for token in items + [","]:
        if token != ",":
            item.append(token)
            continue
        if not item:
            if items:
                raise ValueError("empty array/table item")
            break
        if table:
            eq = item.index("=")
            _key(item[:eq])
            item = item[eq + 1:]
        if len(item) != 1:
            raise ValueError("not a string value")
        values.append(_string(item[0]))
        item = []
    return values


def _statements(text):
    statement, depth = [], 0
    for token in _TOKEN.findall(text):
        if token.startswith("#"):
            continue
        if token == "\n":
            if depth == 0 and statement:
                yield statement
                statement = []
            continue
        if token in ("[", "{"):
            depth += 1
        elif token in ("]", "}"):
            depth -= 1
        statement.append(token)
    if statement and depth == 0:
        yield statement


def _fallback_roots(text):
    """Shortcut: read the two keys in ordinary/dotted tables and dotted assignments.

    Supports single-line quoted strings and arrays or tables of such strings
    (including multiline arrays, comments and literal strings). Not a general TOML
    validator: nested inline ancestor tables and multiline source-root strings
    are not interpreted by this fallback. Unrelated metadata is ignored.
    """
    section = ()
    where, package_dir = [], []
    for statement in _statements(text):
        try:
            if statement[0] == "[":
                section = None  # never treat an array of tables as a setuptools table
                if statement[-1] == "]" and statement[1] != "[":
                    section = _key(statement[1:-1])
                continue
            if section is None or "=" not in statement:
                continue
            eq = statement.index("=")
            key = section + _key(statement[:eq])
            for wanted, values in ((_WHERE, where), (_PACKAGE_DIR, package_dir)):
                if key == wanted:
                    values.extend(_value(statement[eq + 1:]))
                elif key[:-1] == wanted:
                    values.extend(_value(statement[eq + 1:]))
        except (ValueError, SyntaxError):
            continue
    return where + package_dir


def setuptools_source_dirs(text):
    if tomllib is None:
        return _fallback_roots(text)
    try:
        st = tomllib.loads(text).get("tool", {}).get("setuptools", {})
        where = st.get("packages", {}).get("find", {}).get("where")
        return _strings(where) + _strings(st.get("package-dir"))
    except (ValueError, AttributeError):
        return []
