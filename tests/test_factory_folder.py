# -*- coding: utf-8 -*-
"""The repositories may lie in any folder, beside each other (`ccbridge/siblings.py`). A real git checkout of this
tree's `ccbridge/` in `<tmp>/factory/ccbridge`, a task worktree of it, plain folders beside it and an empty HOME; the
code runs in children WITHOUT the suite's shim (`python -s`), which hides the siblings from every other test."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPOS = ("labhand", "mast", "agent-usage-coach", "ccbridge-mast", "ccbridge-tokaudit")
SHOW = """import json
from ccbridge import config, ext
c = config.load()
print(json.dumps({"frozen": c["frozen_source"], "coach": c["coach_root"], "policy": c["mast_policy"],
                  "plugins": c["plugins"], "dirs": dict(ext.plugin_dirs()), "coach_used": config.coach(c)["root"]}))"""


def run(argv, **kw):
    return subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=120,
                          stdin=subprocess.DEVNULL, **kw)


class FactoryBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.top = Path(os.path.realpath(tempfile.mkdtemp(prefix="ccb-factory-")))
        cls.addClassCleanup(shutil.rmtree, str(cls.top), True)
        cls.main = cls.top / "seed" / "ccbridge"
        shutil.copytree(str(ROOT / "ccbridge"), str(cls.main / "ccbridge"), ignore=shutil.ignore_patterns("__pycache__", "vendor"))
        shutil.copytree(str(ROOT / "bin"), str(cls.main / "bin"))
        (cls.main / "tests").mkdir()
        for f in ("run_suite.sh", "sibling.sh"):
            shutil.copy2(str(ROOT / "tests" / f), str(cls.main / "tests" / f))
        for a in (["init", "-q", "-b", "main"], ["add", "-A"],
                  ["-c", "user.name=T", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "x"]):
            subprocess.run(["git", *a], cwd=str(cls.main), check=True, stdin=subprocess.DEVNULL)

    def setUp(self):
        tmp = Path(tempfile.mkdtemp(prefix="t-", dir=str(self.top)))
        self.factory, self.home = tmp / "factory", tmp / "home"
        self.home.mkdir()
        self.factory.mkdir()
        self.main = self.factory / "ccbridge"
        shutil.copytree(str(type(self).main), str(self.main))
        self.wt = self.home / ".ccbridge" / "worktrees" / "t1"
        self.wt.parent.mkdir(parents=True)
        subprocess.run(["git", "worktree", "add", "-q", "-b", "t1", str(self.wt)], cwd=str(self.main), check=True,
                       stdin=subprocess.DEVNULL)
        self.assertTrue((self.wt / ".git").is_file())

    def siblings(self, where=None, names=REPOS):
        for n in names:
            ((where or self.factory) / n).mkdir()

    def env(self, **more):
        e = {k: v for k, v in os.environ.items() if not k.startswith("CCBRIDGE_") and k not in ("PYTHONUSERBASE", "PYTHONPATH")}
        e.update(HOME=str(self.home), PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1")
        e.update(more)
        return e

    def py(self, code, tree=None, **more):
        p = run([sys.executable, "-s", "-c", code], cwd=str(tree or self.main), env=self.env(**more))
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout.strip()

    def show(self, tree=None):
        return json.loads(self.py(SHOW, tree))

    def config(self, **keys):
        (self.home / ".ccbridge" / "config.json").write_text(json.dumps(keys))

    def beside(self, got, where=None):
        w = str(where or self.factory)
        plugins = {"mast": w + "/ccbridge-mast", "tokaudit": w + "/ccbridge-tokaudit"}
        self.assertEqual(got, {"frozen": w + "/labhand", "coach": w + "/agent-usage-coach", "plugins": plugins,
                               "policy": w + "/mast/examples/policy-labhand.toml", "dirs": plugins,
                               "coach_used": w + "/agent-usage-coach"})


class TestDefaults(FactoryBase):
    def test_factory_folder_defaults_main_checkout(self):
        self.siblings()
        self.siblings(self.home)                        # both exist: the one beside the checkout
        self.beside(self.show())

    def test_factory_folder_defaults_task_worktree(self):
        self.siblings()
        self.siblings(self.wt.parent, ("labhand",))     # beside the worktree: never used
        self.beside(self.show(self.wt))

    def test_factory_folder_defaults_no_git_started_and_read_once(self):
        self.siblings()
        out = self.py("import subprocess, os\n"
                      "def no(*a, **k): raise SystemExit('a process was started')\n"
                      "subprocess.Popen = os.system = no\n"
                      "from ccbridge import config, siblings\n"
                      "config.load(); config.load(); config.load()\n"
                      "print(siblings._main.cache_info().misses, siblings.main_checkout())", self.wt)
        self.assertEqual(out, f"1 {self.main}")

    def test_factory_folder_defaults_config_wins(self):
        self.siblings()
        self.config(frozen_source="/x/lab", coach_root="/x/coach", mast_policy="/x/p.toml", plugins={"mast": "/x/m"})
        got = self.show()
        self.assertEqual((got["frozen"], got["coach"], got["policy"]), ("/x/lab", "/x/coach", "/x/p.toml"))
        self.assertEqual(got["dirs"], {"mast": "/x/m", "tokaudit": str(self.factory / "ccbridge-tokaudit")})
        # a path inside a home repo that is not the default's own text is the user's choice too, up to its use
        for part in ("beacon", "labhand"):
            (self.home / "labhand" / "stable" / part).mkdir(parents=True)
        (self.home / "beacon-frozen").mkdir()
        self.config(frozen_source="~/labhand/stable", coach_root="~/agent-usage-coach/", mast_policy="~/mast/my.toml",
                    plugins={"mast": "~/ccbridge-mast/v2"})
        got = self.show()
        self.assertEqual((got["frozen"], got["coach"], got["policy"], got["dirs"]["mast"]),
                         ("~/labhand/stable", "~/agent-usage-coach/", "~/mast/my.toml", str(self.home / "ccbridge-mast/v2")))
        self.assertEqual(os.path.normpath(got["coach_used"]), str(self.home / "agent-usage-coach"))
        out = self.py("from ccbridge import cli_frozen, config\nprint(cli_frozen._paths(config.load())[0])")
        self.assertEqual(out, str(self.home / "labhand" / "stable"))

    def test_factory_folder_defaults_written_out_are_still_defaults(self):
        """`ccbridge config K=V` writes every default into config.json: that must not pin the home paths."""
        self.siblings()
        self.py("from ccbridge import config; config.save({'max_parallel': 2})")
        saved = json.loads((self.home / ".ccbridge" / "config.json").read_text())
        self.assertEqual((saved["frozen_source"], saved["max_parallel"]), ("~/labhand", 2))
        self.beside(self.show())

    def test_factory_folder_defaults_fallback_home(self):
        for tree in (self.main, self.wt):
            got = self.show(tree)
            self.assertEqual((got["frozen"], got["coach"], got["policy"], got["plugins"]),
                             ("~/labhand", "~/agent-usage-coach", "~/mast/examples/policy-labhand.toml",
                              {"mast": "~/ccbridge-mast", "tokaudit": "~/ccbridge-tokaudit"}))
            self.assertEqual(got["dirs"]["mast"], str(self.home / "ccbridge-mast"))
        self.siblings(names=("labhand",))               # each on its own: only labhand is there
        got = self.show()
        self.assertEqual((got["frozen"], got["coach"]), (str(self.factory / "labhand"), "~/agent-usage-coach"))

    def test_factory_folder_defaults_unknown_main_checkout(self):
        self.siblings()
        self.siblings(self.wt.parent, ("labhand",))
        (self.wt / ".git").write_text("gitdir: /nowhere/x\n")
        self.assertEqual(self.show(self.wt)["frozen"], "~/labhand")


class TestUsers(FactoryBase):
    def test_factory_folder_users_delete_guard(self):
        self.siblings()
        self.config(frozen_source="/x/lab")             # another source: the real labhand stays protected
        code = ("import json, sys\nfrom ccbridge import termguard\n"
                "print(json.dumps([bool(termguard.path_refusal(p)) for p in json.loads(sys.stdin.readline() or '[]')]))")
        paths = [str(self.factory / n) for n in ("labhand", "ccbridge-mast", "ccbridge-tokaudit", "ccbridge")]
        paths += [str(self.factory / "labhand" / "beacon"), str(self.factory), str(self.factory / "other")]
        code = code.replace("sys.stdin.readline() or '[]'", repr(json.dumps(paths)))
        for tree in (self.main, self.wt):
            self.assertEqual(json.loads(self.py(code, tree)), [True] * 6 + [False], tree)
        (self.home / ".ccbridge" / "config.json").write_text("{broken")         # never weakens the checks
        self.assertEqual(json.loads(self.py(code)), [True] * 6 + [False])

    def test_factory_folder_users_refresh_frozen(self):
        self.siblings()
        for part in ("beacon", "labhand"):
            (self.factory / "labhand" / part).mkdir()
        dst = self.home / "beacon-frozen"
        dst.mkdir()
        out = self.py("from ccbridge import cli_frozen, config\nprint(*cli_frozen._paths(config.load()))")
        self.assertEqual(out, f"{self.factory / 'labhand'} {dst}")

    def test_factory_folder_users_restore_command(self):
        code = "from ccbridge import termrestore; print(termrestore.CCB)"
        want = f"{self.main}/bin/ccbridge term restore"
        self.assertEqual([self.py(code), self.py(code, self.wt)], [want, want])
        self.assertEqual(self.py(code, HOME=str(self.factory.parent)), "~/factory/ccbridge/bin/ccbridge term restore")

    def suite(self, tree):
        """The checkouts tests/run_suite.sh passes on (a fake python3 on PATH prints them; no pytest runs)."""
        fake = self.home / "bin"
        fake.mkdir(exist_ok=True)
        (fake / "python3").write_text('#!/bin/sh\necho "SRC $CCBRIDGE_MAST_SRC $CCBRIDGE_TOKAUDIT_SRC"\n')
        (fake / "python3").chmod(0o755)
        p = run(["tests/run_suite.sh", "--", "tests/test_x.py"], cwd=str(tree),
                env=self.env(PATH=f"{fake}{os.pathsep}{os.environ['PATH']}"))
        self.assertEqual(p.returncode, 0, p.stderr)
        return [ln.split()[1:] for ln in p.stdout.splitlines() if ln.startswith("SRC ")]

    def test_factory_folder_users_suite_script(self):
        names = ("ccbridge-mast", "ccbridge-tokaudit")
        for tree in (self.main, self.wt):
            self.assertEqual(self.suite(tree), [[str(self.home / n) for n in names]])
        self.siblings()
        for tree in (self.main, self.wt):
            self.assertEqual(self.suite(tree), [[str(self.factory / n) for n in names]])

    def test_factory_folder_users_linux_script(self):
        """run_linux.sh takes both defaults from the same helper (test_run_linux_script.py runs the script itself)."""
        text = (ROOT / "tests" / "run_linux.sh").read_text()
        for n in ("ccbridge-mast", "ccbridge-tokaudit"):
            self.assertIn(f'$(sibling "$TREE" {n})', text)
        self.siblings()
        p = run(["bash", "-c", '. "$1/tests/sibling.sh"; sibling "$1" ccbridge-mast', "x", str(self.wt)], cwd="/", env=self.env())
        self.assertEqual(p.stdout.strip(), str(self.factory / "ccbridge-mast"), p.stderr)

    def test_factory_folder_users_the_suite_hides_the_siblings(self):
        """In this process and in the children tests start, no real repository beside this checkout is found."""
        from ccbridge import siblings
        self.assertIsNone(siblings.main_checkout())
        self.assertEqual(siblings.locate("~/labhand"), "~/labhand")
        p = run([sys.executable, "-c", "from ccbridge import siblings; print(siblings.main_checkout())"], cwd=str(ROOT))
        self.assertEqual(p.stdout.strip(), "None", p.stderr)


if __name__ == "__main__":
    unittest.main()
