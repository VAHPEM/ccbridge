# -*- coding: utf-8 -*-
"""REQ-21 G5: the Mast plugin (the `~/ccbridge-mast` checkout, `CCBRIDGE_MAST_SRC`) and `ccbridge/ext.py` are standard library only and Python 3.9
code (macOS `/usr/bin/python3`). An AST scan fails on an import that is neither the standard library nor ccbridge's
own (`ccbridge`, `ccbridge_mast`, relative, the test helpers), on `mcp`, on the PyPI package `mast` (Ve's Mast is
reached through its CLI; the one import of it is `mast.gateway.gate` in the two gates, repo-test and free lab mode,
inside `check`, run by Mast's own gateway from the copy in `<run>/mast/plugin/`), and on 3.10+ syntax. Then the plugin and
ext load on `/usr/bin/python3` itself."""
import ast
import importlib.util
import json
import os
import subprocess
import sys
import sysconfig
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import plugin_checkouts  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PLUGIN_DIR = Path(plugin_checkouts.PATHS["mast"])
SYSTEM_PY = "/usr/bin/python3"
OWN = ("ccbridge", "ccbridge_mast")
NEWER_STDLIB = ("tomllib",)          # 3.11+: imported only under try / except ImportError
TEST_ONLY = ("pytest",)              # the test runner, in the tests only
FORBIDDEN = ("mcp", "mast")
# Mast's own gateway runs these, never ccbridge: the import stands inside a function, so ccbridge can load the file
GATE_IMPORTS = (("mast_repotest.py", "mast.gateway.gate"), ("mast_labfree.py", "mast.gateway.gate"))


def is_stdlib(name):
    top = name.split(".")[0]
    names = getattr(sys, "stdlib_module_names", None)          # 3.10+
    if names is not None:
        return top in names or top in NEWER_STDLIB
    if top in sys.builtin_module_names or top in NEWER_STDLIB:
        return True
    spec = importlib.util.find_spec(top)
    if spec is None or not spec.origin:
        return False
    if spec.origin in ("built-in", "frozen"):
        return True
    origin = os.path.realpath(spec.origin)
    libs = {os.path.realpath(sysconfig.get_paths()[k]) for k in ("stdlib", "platstdlib")}
    return any(origin.startswith(lib + os.sep) for lib in libs) and "site-packages" not in origin


def files():
    return [ROOT / "ccbridge" / "ext.py"] + sorted(PLUGIN_DIR.rglob("*.py"))


def local_names(path):
    """Modules importable from the file's own folder (test helpers), and the checkout's tests/ (conftest's path)."""
    out = {p.stem for p in path.parent.glob("*.py")}
    if "tests" in path.parts:
        out |= {p.stem for p in (ROOT / "tests").glob("*.py")}
    return out


def import_problems(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    local, bad = local_names(path), []
    inside = {id(n) for f in ast.walk(tree) if isinstance(f, ast.FunctionDef) for n in ast.walk(f)}
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            mods = [a.name for a in n.names]
        elif isinstance(n, ast.ImportFrom) and n.level == 0:
            mods = [n.module or ""]
        else:
            continue
        for m in mods:
            top = m.split(".")[0]
            if (path.name, m) in GATE_IMPORTS and id(n) in inside:
                continue
            if top in FORBIDDEN:
                bad.append(f"{path.name}:{n.lineno}: imports {m} (forbidden)")
            elif top in OWN or top in local or (top in TEST_ONLY and "tests" in path.parts):
                continue
            elif not is_stdlib(m):
                bad.append(f"{path.name}:{n.lineno}: imports {m} (not the standard library)")
    return bad


def syntax_problems(path):
    """3.10+ syntax: what Python 3.9's grammar refuses (`feature_version`), `match`, `X | Y` annotations evaluated at
    runtime (no `from __future__ import annotations`), `zip(strict=...)`."""
    src = path.read_text(encoding="utf-8")
    bad = []
    try:
        ast.parse(src, feature_version=(3, 9))
    except SyntaxError as e:
        bad.append(f"{path.name}:{e.lineno}: not Python 3.9 syntax: {e.msg}")
    try:
        tree = ast.parse(src)
    except SyntaxError:               # this Python (3.9) cannot read it at all: already reported
        return bad or [f"{path.name}: does not parse"]
    future = any(isinstance(n, ast.ImportFrom) and n.module == "__future__" and
                 any(a.name == "annotations" for a in n.names) for n in tree.body)
    for n in ast.walk(tree):
        if type(n).__name__ == "Match":
            bad.append(f"{path.name}:{n.lineno}: match statement (3.10+)")
        anns = []
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            anns = [a.annotation for a in n.args.args + n.args.kwonlyargs + n.args.posonlyargs] + [n.returns]
        elif isinstance(n, ast.AnnAssign):
            anns = [n.annotation]
        if not future and any(isinstance(x, ast.BinOp) and isinstance(x.op, ast.BitOr)
                              for a in anns if a is not None for x in ast.walk(a)):
            bad.append(f"{path.name}:{n.lineno}: `X | Y` annotation (3.10+)")
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "zip" and \
                any(k.arg == "strict" for k in n.keywords):
            bad.append(f"{path.name}:{n.lineno}: zip(strict=) (3.10+)")
    return bad


class TestStdlibOnly(unittest.TestCase):
    def test_stdlib_only_plugin_and_ext_imports(self):
        bad = [x for p in files() for x in import_problems(p)]
        self.assertEqual(bad, [])

    def test_stdlib_only_python39_syntax(self):
        bad = [x for p in files() for x in syntax_problems(p)]
        self.assertEqual(bad, [])

    def test_stdlib_only_scan_catches_what_it_must(self):
        """The scan itself: a PyPI import, `mcp`, `mast`, a match statement and a `|` annotation are each caught."""
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "probe.py"
            p.write_text("import requests\nimport mcp.server\nfrom mast import policy\nimport json\n"
                         "def f(x: int | None):\n    return zip(x, x, strict=True)\n")
            imports = import_problems(p)
            self.assertEqual(len(imports), 3, imports)
            self.assertTrue(any("requests" in x for x in imports))
            self.assertTrue(any("(forbidden)" in x and "mcp" in x for x in imports))
            self.assertTrue(any("(forbidden)" in x and "mast" in x for x in imports))
            self.assertEqual(len(syntax_problems(p)), 2, syntax_problems(p))          # `|` annotation, zip(strict=)
            for gate, name in GATE_IMPORTS:      # allowed in that file and inside a function only
                g = Path(d) / gate
                g.write_text(f"def check():\n    from {name} import Decision\n")
                self.assertEqual(import_problems(g), [])
                g.write_text(f"from {name} import Decision\n")
                self.assertEqual(len(import_problems(g)), 1)
            p.write_text("def f(x):\n    match x:\n        case 1:\n            pass\n")
            self.assertTrue(syntax_problems(p))

    @unittest.skipUnless(os.access(SYSTEM_PY, os.X_OK), "no /usr/bin/python3")
    def test_stdlib_only_plugin_and_ext_load_on_system_python(self):
        import tempfile
        with tempfile.TemporaryDirectory() as home:
            env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "CCBRIDGE"))}
            env["CCBRIDGE_HOME"] = home
            with open(os.path.join(home, "config.json"), "w", encoding="utf-8") as fh:
                json.dump({"plugins": {"mast": str(PLUGIN_DIR)}}, fh)
            code = ("import sys; from ccbridge import ext; m = ext.mast(); assert m is not None, ext.status('mast'); "
                    "import ccbridge_mast.mast, ccbridge_mast.logmast, ccbridge_mast.orch_mast; "
                    "print(sys.version_info[:2], m.API_VERSION, ccbridge_mast.mast is m.mast)")
            p = subprocess.run([SYSTEM_PY, "-c", code], cwd=str(ROOT), env=env, capture_output=True, text=True,
                               timeout=60, stdin=subprocess.DEVNULL)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(p.stdout.strip().endswith("1 True"), p.stdout)


if __name__ == "__main__":
    unittest.main()
