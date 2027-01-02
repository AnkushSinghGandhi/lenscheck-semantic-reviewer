import pytest

from lenscheck.engine import source_roots
from lenscheck.engine.analyzer import RepoIndex


@pytest.mark.parametrize("text, expected", [
    ('[tool.setuptools.packages.find]\nwhere = "lib" # comment\n', ["lib"]),
    ('''[tool.setuptools.packages.find]
where = [
    "lib", # comment
    'code#1',
    "comma,dir",
]
[tool.setuptools]
package-dir = {"" = "pkg", 'foo' = 'foo/src'}
''', ["lib", "code#1", "comma,dir", "pkg", "foo/src"]),
    ('''[tool.setuptools.package-dir]
"" = "lib"
foo = 'pkg'
''', ["lib", "pkg"]),
    ('[tool.setuptools]\npackages.find.where = ["lib"]\npackage-dir = "src"\n', ["lib", "src"]),
    ('tool.setuptools.packages.find.where = { a = "lib", b = "other" }\n', ["lib", "other"]),
    ('''[project]
description = """
[tool.setuptools.packages.find]
where = ["not-a-root"]
"""
[tool.setuptools]
package-dir = { "" = "real" }
''', ["real"]),
    ('[tool.not-setuptools.packages.find]\nwhere = ["unrelated"]\n', []),
])
def test_setuptools_root_reader_matches_fallback(monkeypatch, text, expected):
    assert source_roots.setuptools_source_dirs(text) == expected
    monkeypatch.setattr(source_roots, "tomllib", None)
    assert source_roots.setuptools_source_dirs(text) == expected


def test_fallback_does_not_follow_outside_source_roots(tmp_path, monkeypatch):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "pkg").mkdir()
    (outside / "pkg" / "leak.py").write_text("def boom(): pass\n")
    root = tmp_path / "repo"
    root.mkdir()
    (root / "src").symlink_to(outside, target_is_directory=True)
    (root / "linked").symlink_to(outside, target_is_directory=True)
    (root / "lib").mkdir()
    (root / "lib" / "pkg").symlink_to(outside / "pkg", target_is_directory=True)
    (root / "lib" / "views.py").write_text("from pkg import leak\n")
    (root / "pyproject.toml").write_text(
        '[tool.setuptools]\npackage-dir = {"" = "lib", bad = "linked", other = "../outside"}\n')
    monkeypatch.setattr(source_roots, "tomllib", None)
    idx = RepoIndex(str(root))
    assert idx.source_roots == [str(root), str(root / "lib")]
    assert "leak" not in idx.imports_for(str(root / "lib" / "views.py"))
