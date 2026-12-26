# -*- coding: utf-8 -*-
"""ext.py: the plugin loader (absent / broken / wrong API_VERSION / missing hook / good fake plugin), `call`'s
never-raise (tokaudit) and propagate (mast) rules, `require_mast` (fail closed), doctor's rows and the `plugins`
config key. Hermetic: CCBRIDGE_HOME and the plugin dirs are tmp dirs."""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from ccbridge import cli_admin, config, ext, orchestrator  # noqa: E402

MAST_HOOKS = ext.HOOKS["mast"]
TOK_HOOKS = ext.HOOKS["tokaudit"]


def plugin_source(hooks, version=1, body=""):
    lines = [f"API_VERSION = {version!r}", "CALLS = []"]
    for h in hooks:
        lines.append(f"def {h}(*a, **kw):\n    CALLS.append(({h!r}, a, kw))\n    return ({h!r}, a, kw)")
    return "\n".join(lines) + "\n" + body


class ExtBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ccb-ext-"))
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.env = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.home), "HOME": str(self.tmp / "uhome")})
        self.env.start()
        for v in [k for k in os.environ if k.startswith("CCBRIDGE_") and k != "CCBRIDGE_HOME"]:
            os.environ.pop(v, None)
        (self.tmp / "uhome").mkdir()
        # ext's own plugin_dir (the suite points the default at the plugin checkouts: tests/plugin_checkouts.py), so
        # the default `~/ccbridge-<name>` is in the tmp HOME: "absent" unless a test makes it
        self.repo = mock.patch.object(ext, "plugin_dir", getattr(ext.plugin_dir, "real", ext.plugin_dir))
        self.repo.start()
        ext.reset()
        self.saved = {k: m for k, m in sys.modules.items()      # a plugin's submodules too: other tests hold them
                      if k.split(".")[0] in ("ccbridge_mast", "ccbridge_tokaudit")}
        for k in self.saved:        # an earlier test may have loaded the in-tree adapter: each test starts without
            sys.modules.pop(k, None)

    def tearDown(self):
        ext.reset()
        for k in [k for k in sys.modules if k.split(".")[0] in ("ccbridge_mast", "ccbridge_tokaudit")]:
            sys.modules.pop(k, None)
        sys.modules.update(self.saved)
        self.repo.stop()
        self.env.stop()

    def write_config(self, plugins):
        (self.home / "config.json").write_text(json.dumps({"plugins": plugins}))

    def make_plugin(self, name, source, where="plugdir"):
        d = self.tmp / where / ("ccbridge_" + name)
        d.mkdir(parents=True, exist_ok=True)
        (d / "__init__.py").write_text(source)
        return str(self.tmp / where)

    def install(self, name, source, where="plugdir"):
        base = self.make_plugin(name, source, where)
        self.write_config({name: base})
        return base


class TestExtLoader(ExtBase):
    def test_ext_absent_path_status_false(self):
        self.write_config({"mast": str(self.tmp / "nowhere"), "tokaudit": ""})
        for name in ("mast", "tokaudit"):
            ok, why = ext.status(name)
            self.assertFalse(ok)
            self.assertIn("absent", why)
            self.assertTrue(ext.absent(name))
        self.assertIsNone(ext.mast())
        self.assertIsNone(ext.tokaudit())
        self.assertEqual(ext.call("tokaudit", "items", default=[]), [])
        self.assertEqual(ext.call("mast", "check", default="dflt"), "dflt")

    def test_ext_absent_no_config_file_uses_the_default_repo(self):
        base, configured = ext.plugin_dir("mast")
        self.assertFalse(configured)
        self.assertEqual(base, str(self.tmp / "uhome" / "ccbridge-mast"))
        self.assertEqual(ext.plugin_dir("tokaudit"), (str(self.tmp / "uhome" / "ccbridge-tokaudit"), False))
        self.assertIn("absent", ext.status("mast")[1])
        self.assertIn(str(self.tmp / "uhome" / "ccbridge-mast"), ext.status("mast")[1])

    def test_ext_default_repo_good_plugin(self):
        self.make_plugin("tokaudit", plugin_source(TOK_HOOKS), where="uhome/ccbridge-tokaudit")
        self.assertTrue(ext.status("tokaudit")[0], ext.status("tokaudit")[1])

    def test_ext_empty_or_default_value_is_the_default_not_configured(self):
        for raw in ("", "  ", "~/ccbridge-mast"):
            self.write_config({"mast": raw})
            self.assertEqual(ext.plugin_dir("mast"), (str(self.tmp / "uhome" / "ccbridge-mast"), False), raw)
        self.write_config({"tokaudit": "/elsewhere"})           # mast missing from the object: its default
        self.assertEqual(ext.plugin_dir("mast"), (str(self.tmp / "uhome" / "ccbridge-mast"), False))
        self.assertEqual(ext.plugin_dir("tokaudit"), ("/elsewhere", True))

    def test_ext_no_in_tree_fallback(self):
        repo = Path(config.repo_root())
        for name in ("mast", "tokaudit"):
            self.assertFalse((repo / "plugins" / name).exists())
            self.assertNotIn(str(repo), ext.plugin_dir(name)[0])

    def test_ext_broken_import_status_false_and_cached(self):
        self.install("mast", "raise RuntimeError('boom at import')\n")
        ok, why = ext.status("mast")
        self.assertFalse(ok)
        self.assertIn("boom at import", why)
        self.assertIn("RuntimeError", why)
        self.assertFalse(ext.absent("mast"))
        self.assertNotIn("ccbridge_mast", sys.modules)      # a failed load leaves no half module behind
        # the error is cached: fixing the file does not change this process's answer until reset()
        self.make_plugin("mast", plugin_source(MAST_HOOKS))
        self.assertFalse(ext.status("mast")[0])
        ext.reset()
        self.assertTrue(ext.status("mast")[0])

    def test_ext_broken_import_systemexit_and_syntax_error(self):
        self.install("tokaudit", "import sys\nsys.exit(3)\n")
        self.assertIn("SystemExit", ext.status("tokaudit")[1])
        ext.reset()
        self.install("tokaudit", "def (:\n")
        self.assertIn("SyntaxError", ext.status("tokaudit")[1])

    def test_ext_wrong_api_version_broken(self):
        self.install("mast", plugin_source(MAST_HOOKS, version=2))
        ok, why = ext.status("mast")
        self.assertFalse(ok)
        self.assertIn("API_VERSION is 2", why)
        ext.reset()
        self.install("mast", plugin_source(MAST_HOOKS).replace("API_VERSION = 1\n", ""))
        self.assertIn("API_VERSION is None", ext.status("mast")[1])
        for bad in ("True", "1.0"):
            ext.reset()
            self.install("mast", plugin_source(MAST_HOOKS).replace("API_VERSION = 1\n", f"API_VERSION = {bad}\n"))
            self.assertFalse(ext.status("mast")[0], bad)

    def test_ext_missing_hook_broken_names_it(self):
        self.install("mast", plugin_source([h for h in MAST_HOOKS if h != "protect_targets"]))
        ok, why = ext.status("mast")
        self.assertFalse(ok)
        self.assertIn("protect_targets", why)
        self.assertIsNone(ext.mast())
        ext.reset()
        self.install("tokaudit", plugin_source([h for h in TOK_HOOKS if h not in ("follow", "add_parser")])
                     + "follow = 3\n")                       # not callable counts as missing
        why = ext.status("tokaudit")[1]
        self.assertIn("follow", why)
        self.assertIn("add_parser", why)

    def test_ext_good_fake_plugin_loaded_and_hooks_callable(self):
        base = self.make_plugin("mast", plugin_source(MAST_HOOKS))
        self.make_plugin("tokaudit", plugin_source(TOK_HOOKS))
        self.write_config({"mast": base, "tokaudit": base, "future": "ignored"})   # unknown key ignored
        self.assertEqual(ext.status("mast"), (True, ""))
        self.assertEqual(ext.status("tokaudit"), (True, ""))
        m = ext.mast()
        self.assertIsNotNone(m)
        self.assertIs(m, ext.mast())                        # loaded once per process
        self.assertEqual(m.__file__, os.path.join(base, "ccbridge_mast", "__init__.py"))
        for h in MAST_HOOKS:
            self.assertEqual(ext.call("mast", h, 1, k=2), (h, (1,), {"k": 2}))
        for h in TOK_HOOKS:
            self.assertEqual(ext.call("tokaudit", h, "x"), (h, ("x",), {}))
        self.assertEqual(len(ext.tokaudit().CALLS), len(TOK_HOOKS))

    def test_ext_good_plugin_relative_import(self):
        base = self.install("mast", plugin_source(MAST_HOOKS, body="from .helper import VALUE\n"))
        (Path(base) / "ccbridge_mast" / "helper.py").write_text("VALUE = 42\n")
        self.assertEqual(ext.mast().VALUE, 42)

    def test_ext_good_plugin_tilde_path_expanded(self):
        self.make_plugin("mast", plugin_source(MAST_HOOKS), where="uhome/plugs")
        self.write_config({"mast": "~/plugs"})
        self.assertEqual(ext.plugin_dir("mast")[0], str(self.tmp / "uhome" / "plugs"))
        self.assertTrue(ext.status("mast")[0], ext.status("mast")[1])

    def test_ext_broken_path_inside_task_worktree_refused(self):
        wt = self.tmp / "wts"
        self.make_plugin("mast", plugin_source(MAST_HOOKS), where="wts/t1/plugs")
        (self.home / "config.json").write_text(json.dumps({"worktrees_dir": str(wt),
                                                           "plugins": {"mast": str(wt / "t1" / "plugs")}}))
        ok, why = ext.status("mast")
        self.assertFalse(ok)
        self.assertIn("worktree", why)

    def test_ext_broken_symlinked_package_inside_task_worktree_refused(self):
        wt = self.tmp / "wts"
        self.make_plugin("mast", plugin_source(MAST_HOOKS), where="wts/t1")
        (self.tmp / "plugdir").mkdir()
        os.symlink(str(wt / "t1" / "ccbridge_mast"), str(self.tmp / "plugdir" / "ccbridge_mast"))
        (self.home / "config.json").write_text(json.dumps({"worktrees_dir": str(wt),
                                                           "plugins": {"mast": str(self.tmp / "plugdir")}}))
        ok, why = ext.status("mast")
        self.assertFalse(ok)
        self.assertIn("worktree", why)
        self.assertIsNone(ext.mast())

    def test_ext_broken_getattr_raises_reports_broken(self):
        sys.modules.pop("ccbridge_mast", None)
        src = ("API_VERSION = 1\n"
               "def __getattr__(n):\n"
               "    raise ModuleNotFoundError('no lazy ' + n)\n")
        self.install("mast", src)
        ok, why = ext.status("mast")
        self.assertFalse(ok)
        self.assertIn("ModuleNotFoundError", why)
        self.assertIsNone(ext.mast())
        self.assertNotIn("ccbridge_mast", sys.modules)
        self.assertEqual(ext.call("mast", "check", default="d"), "d")
        with self.assertRaises(ext.MastUnavailable):
            ext.require_mast("lab")

    def test_ext_absent_env_var_never_sets_plugin_path(self):
        base = self.make_plugin("mast", plugin_source(MAST_HOOKS))
        for var in ("CCBRIDGE_PLUGINS", "CCBRIDGE_PLUGINS_MAST", "CCBRIDGE_MAST_PLUGIN", "CCBRIDGE_PLUGIN_MAST"):
            os.environ[var] = base
        self.assertFalse(ext.status("mast")[0])

    def test_ext_cache_thread_safe_one_load(self):
        self.install("tokaudit", plugin_source(TOK_HOOKS) + "import time\ntime.sleep(0.2)\n")
        got = []
        ts = [threading.Thread(target=lambda: got.append(ext.tokaudit())) for _ in range(6)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(len(got), 6)
        self.assertEqual(len({id(m) for m in got}), 1)
        self.assertIsNotNone(got[0])


class TestExtRules(ExtBase):
    def test_ext_tokaudit_never_raises(self):
        self.install("tokaudit", plugin_source(TOK_HOOKS, body="def items(*a, **kw):\n    raise ValueError('x')\n"
                                                    "def follow(*a, **kw):\n    raise SystemExit(2)\n"))
        self.assertEqual(ext.call("tokaudit", "items", default="d"), "d")
        self.assertEqual(ext.call("tokaudit", "follow", default="d"), "d")
        self.assertEqual(ext.call("tokaudit", "no_such_hook", default="d"), "d")
        with mock.patch.object(ext, "_load", side_effect=RuntimeError("loader bug")):
            ext.reset()
            self.assertEqual(ext.call("tokaudit", "items", default=5), 5)

    def test_ext_tokaudit_never_raises_broken_plugin(self):
        self.install("tokaudit", "raise ImportError('nope')\n")
        self.assertIsNone(ext.call("tokaudit", "tick_step"))

    def test_ext_mast_hook_exception_propagates(self):
        self.install("mast", plugin_source(MAST_HOOKS, body="def check(*a, **kw):\n    raise PermissionError('denied')\n"))
        with self.assertRaises(PermissionError):
            ext.call("mast", "check")
        with self.assertRaises(ValueError):
            ext.call("mast", "chek")                        # a hook name typo is loud for Mast

    def test_ext_require_mast_fail_closed_message(self):
        self.write_config({"mast": str(self.tmp / "nowhere")})
        with self.assertRaises(ext.MastUnavailable) as cm:
            ext.require_mast(["--untrusted", "hold lab-vm"])
        _, why = ext.status("mast")
        self.assertEqual(str(cm.exception),
                         "Mast is required (--untrusted, hold lab-vm) but the ccbridge-mast plugin is not available "
                         f"({why}): install or fix it, or pass --no-mast --why '<reason>' if the work is trusted.")
        self.assertEqual(cm.exception.why, why)

    def test_ext_require_mast_fail_closed_broken_and_good(self):
        self.install("mast", plugin_source(MAST_HOOKS, version="1"))
        with self.assertRaises(ext.MastUnavailable) as cm:
            ext.require_mast("--untrusted")
        self.assertIn("Mast is required (--untrusted)", str(cm.exception))
        self.assertIn("API_VERSION", str(cm.exception))
        ext.reset()
        self.install("mast", plugin_source(MAST_HOOKS))
        self.assertIs(ext.require_mast("--untrusted"), ext.mast())


class TestExtDoctor(ExtBase):
    def rows(self):
        got = []
        ext.doctor_rows(lambda level, what, detail="": got.append((level, what, detail)))
        return got

    def test_ext_default_dir_inside_worktrees_refused(self):
        """Review F2: the default `~/ccbridge-mast` (empty value, or the default written out) resolving into a task
        worktree is refused like a configured path: its code never runs."""
        wt = self.tmp / "wts"
        mark = self.tmp / "mark"
        self.make_plugin("mast", plugin_source(MAST_HOOKS, body=f"open({str(mark)!r}, 'w').write('x')\n"),
                         where="wts/t1")
        os.symlink(str(wt / "t1"), str(self.tmp / "uhome" / "ccbridge-mast"))
        for value in ("", "~/ccbridge-mast"):
            with self.subTest(value=value):
                ext.reset()
                (self.home / "config.json").write_text(json.dumps({"worktrees_dir": str(wt),
                                                                   "plugins": {"mast": value}}))
                ok, why = ext.status("mast")
                self.assertFalse(ok)
                self.assertIn("inside the task worktrees", why)
                self.assertIsNone(ext.mast())
                self.assertFalse(mark.exists())

    def test_ext_doctor_rows_fail_info_when_absent(self):
        rows = self.rows()
        self.assertEqual([(r[0], r[1]) for r in rows], [("FAIL", "mast plugin"), ("INFO", "token audit plugin")])
        self.assertIn("absent", rows[0][2])

    def test_ext_doctor_rows_fail_info_when_broken(self):
        base = self.make_plugin("mast", "raise RuntimeError('bad mast')\n")
        self.make_plugin("tokaudit", plugin_source(TOK_HOOKS, version=0))
        self.write_config({"mast": base, "tokaudit": base})
        rows = self.rows()
        self.assertEqual([r[0] for r in rows], ["FAIL", "INFO"])
        self.assertIn("bad mast", rows[0][2])
        self.assertIn("API_VERSION", rows[1][2])

    def test_ext_doctor_rows_ok_when_good(self):
        base = self.make_plugin("mast", plugin_source(MAST_HOOKS))
        self.make_plugin("tokaudit", plugin_source(TOK_HOOKS))
        self.write_config({"mast": base, "tokaudit": base})
        self.assertEqual(self.rows(), [("OK", "mast plugin", f"from {base}"), ("OK", "token audit plugin", f"from {base}")])

    def own_row(self, body):
        """The Mast row with `body` in the stand-in plugin; (level, detail, "from <dir>")."""
        base = self.make_plugin("mast", plugin_source(MAST_HOOKS, body=body))
        shutil.rmtree(os.path.join(base, "ccbridge_mast", "__pycache__"), ignore_errors=True)   # same size, same second
        self.write_config({"mast": base})
        ext.reset()
        level, what, detail = self.rows()[0]
        self.assertEqual(what, "mast plugin")
        return level, detail, f"from {base}"

    def test_ext_plugin_doctor_row_ok_keeps_the_row_and_appends_a_detail(self):
        for value in ("('OK', '')", "('OK', None)"):
            level, detail, where = self.own_row(f"def doctor_row():\n    return {value}\n")
            self.assertEqual((level, detail), ("OK", where))
        level, detail, where = self.own_row("def doctor_row():\n    return 'OK', 'policy complete'\n")
        self.assertEqual((level, detail), ("OK", f"{where}: policy complete"))

    def test_ext_plugin_doctor_row_warn_and_fail_show_level_and_detail(self):
        for want in ("WARN", "FAIL"):
            level, detail, where = self.own_row(f"def doctor_row():\n    return {want!r}, 'policy names\\na missing key'\n")
            self.assertEqual((level, detail), (want, f"policy names a missing key ({where})"))
        level, detail, where = self.own_row("def doctor_row():\n    return 'WARN', ''\n")
        self.assertEqual((level, detail), ("WARN", where))

    def test_ext_plugin_doctor_row_exception_or_wrong_shape_is_warn(self):
        for body, why in (("    raise ValueError('secret text')", "ValueError"), ("    raise SystemExit(3)", "SystemExit"),
                          ("    return None", "did not return"), ("    return 'OK'", "did not return"),
                          ("    return 'GREAT', 'x'", "did not return"), ("    return 'OK', 5", "did not return"),
                          ("    return ['OK'], 'x'", "did not return"), ("    return 'OK', 'x', 'y'", "did not return")):
            with self.subTest(body=body):
                level, detail, where = self.own_row(f"def doctor_row():\n{body}\n")
                self.assertEqual(level, "WARN")
                self.assertIn(why, detail)
                self.assertIn(where, detail)
                self.assertNotIn("secret", detail)
        level, detail, _ = self.own_row("doctor_row = 7\n")
        self.assertEqual((level, "TypeError" in detail), ("WARN", True))

    def test_ext_plugin_doctor_row_is_asked_of_token_audit_too(self):
        base = self.make_plugin("tokaudit", plugin_source(TOK_HOOKS, body="def doctor_row():\n    return 'WARN', 'no data'\n"))
        self.write_config({"tokaudit": base})
        self.assertEqual(self.rows()[1], ("WARN", "token audit plugin", f"no data (from {base})"))

    def test_ext_doctor_rows_name_the_default_dir_when_absent(self):
        rows = self.rows()
        self.assertTrue(rows[0][2].endswith(f"(from {self.tmp / 'uhome' / 'ccbridge-mast'})"), rows)
        self.assertTrue(rows[1][2].endswith(f"(from {self.tmp / 'uhome' / 'ccbridge-tokaudit'})"), rows)

    def test_ext_doctor_command_prints_rows_and_fails_without_mast(self):
        base = self.make_plugin("tokaudit", plugin_source(TOK_HOOKS))
        self.write_config({"tokaudit": base})
        with contextlib.ExitStack() as st:
            st.enter_context(mock.patch.object(cli_admin, "find_claude", lambda cfg: str(self.tmp / "no-claude")))
            st.enter_context(mock.patch.object(orchestrator, "beacon_paths",
                                               side_effect=orchestrator.OrchestratorError("no beacon")))
            st.enter_context(mock.patch.object(cli_admin, "_mac_row", lambda row: None))
            st.enter_context(mock.patch.object(cli_admin, "_coach_row", lambda cfg, row: None))
            st.enter_context(mock.patch("ccbridge.boardserver.service_row", lambda cfg: ("INFO", "x")))
            st.enter_context(mock.patch("ccbridge.cli_stray.stray_rows", lambda row: None))
            st.enter_context(mock.patch("ccbridge.cli_frozen.frozen_row", lambda cfg: "x"))
            st.enter_context(mock.patch.object(orchestrator, "usage_waits", lambda cfg: []))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = cli_admin.cmd_doctor(None)
        lines = out.getvalue().splitlines()
        mast = [ln for ln in lines if "mast plugin" in ln]
        tok = [ln for ln in lines if "token audit plugin" in ln]
        self.assertEqual(len(mast), 1, lines)
        self.assertTrue(mast[0].startswith("FAIL") and "absent" in mast[0], mast)
        self.assertTrue(tok[0].startswith("OK"), tok)
        self.assertEqual(code, 1)


class TestExtConfig(ExtBase):
    def test_ext_config_plugins_key_default(self):
        want = {"mast": "~/ccbridge-mast", "tokaudit": "~/ccbridge-tokaudit"}
        self.assertEqual(config.DEFAULTS["plugins"], want)
        self.assertEqual(config.load()["plugins"], want)

    def test_ext_config_plugins_key_unknown_subkey_ignored(self):
        self.write_config({"mast": "/x", "other": 3})
        self.assertEqual(config.load()["plugins"]["mast"], "/x")
        self.assertEqual(ext.plugin_dir("tokaudit")[1], False)

    def test_ext_config_plugins_key_bad_type_refused(self):
        msg = "ccbridge: plugins must be an object: mast / tokaudit -> a path (a string)"
        self.write_config({"mast": 5})
        with self.assertRaises(SystemExit) as cm:
            config.load()
        self.assertEqual(str(cm.exception), msg)
        (self.home / "config.json").write_text(json.dumps({"plugins": "/x"}))
        with self.assertRaises(SystemExit) as cm:
            config.load()
        self.assertEqual(str(cm.exception), msg)
        ok, why = ext.status("mast")                        # a bad config: broken, never a crash
        self.assertFalse(ok)
        self.assertIn("config", why)

    def test_ext_validate_plugins_direct(self):
        msg = "ccbridge: plugins must be an object: mast / tokaudit -> a path (a string)"
        for bad in ({"plugins": ["/x"]}, {"plugins": {"tokaudit": None}}, {"plugins": {"mast": 1, "tokaudit": ""}}):
            with self.assertRaises(SystemExit) as cm:
                ext.validate_plugins(bad)
            self.assertEqual(str(cm.exception), msg)
        ext.validate_plugins({"plugins": {"mast": "~/m", "other": 3}})     # unknown key ignored, no raise
        ext.validate_plugins({"plugins": {}})

    def test_ext_config_plugins_key_saved(self):
        config.save({"plugins": {"mast": "~/m", "tokaudit": ""}})
        self.assertEqual(json.loads((self.home / "config.json").read_text())["plugins"]["mast"], "~/m")


if __name__ == "__main__":
    unittest.main()
