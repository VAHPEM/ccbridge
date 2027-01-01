# -*- coding: utf-8 -*-
"""REQ-21 G5: the Mast plugin (the `~/ccbridge-mast` checkout, `CCBRIDGE_MAST_SRC`) and `ccbridge/ext.py` are standard library only and Python 3.12
code. An AST scan fails on an import that is neither the standard library nor ccbridge's
own (`ccbridge`, `ccbridge_mast`, relative, the test helpers), on `mcp`, on the PyPI package `mast` (Ve's Mast is
reached through its CLI; the one import of it is `mast.gateway.gate` in the two gates, repo-test and free lab mode,
inside `check`, run by Mast's own gateway from the copy in `<run>/mast/plugin/`), and on syntax newer than 3.12. Then the plugin and
ext load on `/usr/bin/python3` itself."""
import ast
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import plugin_checkouts  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PLUGIN_DIR = Path(plugin_checkouts.PATHS["mast"])
SYSTEM_PY = "/usr/bin/python3"
OWN = ("ccbridge", "ccbridge_mast")
TEST_ONLY = ("pytest",)              # the test runner, in the tests only
FORBIDDEN = ("mcp", "mast")
# Mast's own gateway runs these, never ccbridge: the import stands inside a function, so ccbridge can load the file
GATE_IMPORTS = (("mast_repotest.py", "mast.gateway.gate"), ("mast_labfree.py", "mast.gateway.gate"))


def is_stdlib(name):
    return name.split(".")[0] in sys.stdlib_module_names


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
    """What Python 3.12's grammar refuses (`feature_version`)."""
    try:
        ast.parse(path.read_text(encoding="utf-8"), feature_version=(3, 12))
    except SyntaxError as e:
        return [f"{path.name}:{e.lineno}: not Python 3.12 syntax: {e.msg}"]
    return []


class TestStdlibOnly(unittest.TestCase):
    def test_stdlib_only_plugin_and_ext_imports(self):
        bad = [x for p in files() for x in import_problems(p)]
        self.assertEqual(bad, [])

    def test_stdlib_only_python312_syntax(self):
        bad = [x for p in files() for x in syntax_problems(p)]
        self.assertEqual(bad, [])

    def test_stdlib_only_scan_catches_what_it_must(self):
        """The scan itself: a PyPI import, `mcp`, `mast` and syntax newer than 3.12 are each caught."""
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "probe.py"
            p.write_text("import requests\nimport mcp.server\nfrom mast import policy\nimport json\n")
            imports = import_problems(p)
            self.assertEqual(len(imports), 3, imports)
            self.assertTrue(any("requests" in x for x in imports))
            self.assertTrue(any("(forbidden)" in x and "mcp" in x for x in imports))
            self.assertTrue(any("(forbidden)" in x and "mast" in x for x in imports))
            self.assertEqual(syntax_problems(p), [])
            for gate, name in GATE_IMPORTS:      # allowed in that file and inside a function only
                g = Path(d) / gate
                g.write_text(f"def check():\n    from {name} import Decision\n")
                self.assertEqual(import_problems(g), [])
                g.write_text(f"from {name} import Decision\n")
                self.assertEqual(len(import_problems(g)), 1)
            p.write_text("def f[T = int](x: T):\n    pass\n")           # 3.13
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
