"""The package's dependency rule: the engine (facts) and the team rules sit below every feature and must
never import one, or the layers stop being layers."""
import os
import re

PKG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "lenscheck")
FORBIDDEN = {"engine": ("review", "rules", "repo", "server"), "rules": ("review", "repo", "server")}


def test_lower_layers_never_import_a_feature():
    bad = []
    for layer, above in FORBIDDEN.items():
        rx = re.compile(rf"^\s*(from|import)\s+lenscheck\.({'|'.join(above)})\b|^\s*from\s+\.\.({'|'.join(above)})\b", re.M)
        for dirpath, _dirs, files in os.walk(os.path.join(PKG, layer)):
            for f in files:
                if f.endswith(".py"):
                    path = os.path.join(dirpath, f)
                    bad += [f"{os.path.relpath(path, PKG)}: {m.group(0).strip()}"
                            for m in rx.finditer(open(path, encoding="utf-8").read())]
    assert not bad, bad


def test_the_shared_walk_reads_no_language():
    # Step 0: the walk and its IR see frames and facts only, never Python's ast or the repo index, so another
    # language's frontend plugs in at the same place
    bad = re.compile(r"^\s*(import\s+ast\b|from\s+ast\b|from\s+(lenscheck\.engine|)\.?(analyzer|frameworks|trace)\b)"
                     r"|\bRepoIndex\b", re.M)
    for f in ("walk.py", "ir.py"):
        src = open(os.path.join(PKG, "engine", f), encoding="utf-8").read()
        assert not bad.search(src), (f, bad.search(src).group(0))
