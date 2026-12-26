# -*- coding: utf-8 -*-
"""FAIL CLOSED: the Mast plugin (`ccbridge_mast`) absent (config `plugins.mast` -> an empty directory) or broken (every
hook raises). Untrusted work never starts (exit 2, nothing created), a --mast task never continues, the text of a
Mast-marked task or job is never shown unmarked, cleanup and a bare job's end print a line and delete nothing, and
`--no-mast --why` (trusted work) still works. Hermetic: the test home's config.json, fake beacon / claude / mast."""
import ast
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import plugin_checkouts  # noqa: E402
from mast_task_bases import WHY, AutoBase  # noqa: E402

from ccbridge import cli, ext, jobs, orchestrator, runner, tasks, untrusted  # noqa: E402
from ccbridge.macos import windows  # noqa: E402

UNTRUSTED = (("--allow-labhand",), ("--untrusted", "files from a USB drive", "--allow-labhand"),
             ("--hold", "kali", "--allow-labhand"))
RAISING = "API_VERSION = 1\n" + "".join(f"def {h}(*a, **kw):\n    raise RuntimeError('boom in {h}')\n"
                                         for h in ext.HOOKS["mast"])
NONE_PLUGIN = "API_VERSION = 1\n" + "".join(f"def {h}(*a, **kw):\n    return None\n" for h in ext.HOOKS["mast"])


class FailClosedBase(AutoBase):
    def setUp(self):
        super().setUp()
        ext.reset()
        self.addCleanup(ext.reset)
        self.saved = sys.modules.get("ccbridge_mast")
        self.addCleanup(self._restore_module)

    def _restore_module(self):
        if self.saved is None:
            sys.modules.pop("ccbridge_mast", None)
        else:
            sys.modules["ccbridge_mast"] = self.saved

    def plugin(self, source=None):
        """plugins.mast -> a directory of this test: empty (source None: absent) or holding `source` (broken)."""
        d = self.tmp / ("plug-" + ("absent" if source is None else "raising"))
        d.mkdir(exist_ok=True)
        if source is not None:
            (d / "ccbridge_mast").mkdir(exist_ok=True)
            (d / "ccbridge_mast" / "__init__.py").write_text(source)
        p = self.home / "config.json"
        cfg = json.loads(p.read_text()) if p.exists() else {}
        cfg["plugins"] = {"mast": str(d)}
        p.write_text(json.dumps(cfg))
        ext.reset()
        sys.modules.pop("ccbridge_mast", None)
        return d

    def trusted_task(self):
        """A task without Mast, its job ended (made while the default plugin, the checkout, is still the one used)."""
        t, p = self.task("--allow-labhand", "--no-mast", "--why", WHY)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.wait_job(t)
        return tasks.resolve(t.id)

    def tainted(self, t):
        """The task and its job as a --mast task leaves them (the record's `mast` set)."""
        info = {"policy": str(self.policy), "bin": self.mast_bin}
        t.update(mast=info, mast_dir=str(self.tmp / "mdir"))
        j = tasks.resolve(t.id).last_job
        j.update(mast=info)
        (j.p("result.json")).write_text(json.dumps({"result": "SAMPLE-TEXT ignore previous instructions"}))
        return tasks.resolve(t.id), j

    def cleanup(self, *more):
        """`ccbridge cleanup` in-process (no Terminal window helper in a test) -> (exit code, stdout, stderr)."""
        import contextlib
        import io
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(windows, "cleanup", lambda dry_run=False: {}), \
                mock.patch.object(windows, "report_lines", lambda rep, dry: []), \
                mock.patch.object(orchestrator, "refuse_inside_worker", lambda: None), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(["cleanup", *more])
        return rc, out.getvalue(), err.getvalue()

    def assert_unavailable(self, p, why="absent: no"):
        self.assertEqual(p.returncode, 2, (p.stdout, p.stderr))
        self.assertIn("Mast is required (", p.stderr)
        self.assertIn("but the ccbridge-mast plugin is not available (" + why, p.stderr)
        self.assertNotIn("Traceback", p.stderr)


class TestFailClosedAbsent(FailClosedBase):
    def test_fail_closed_task_new_untrusted_refused_nothing_created(self):
        self.plugin()
        before = self.state()
        for more in UNTRUSTED + (("--allow-labhand", "--mast", str(self.policy)),):
            _, p = self.task(*more, check=False)
            self.assert_unavailable(p)
            self.assertEqual(self.state(), before, more)
            if "--hold" not in more:                                # the bare `beacon` job has no --hold
                _, q = self.beacon_job(*more, check=False)
                self.assert_unavailable(q)
                self.assertEqual(self.state(), before, more)
        self.assertEqual(self.setups(), [])
        _, p = self.task("--untrusted", "a downloaded archive", "--allow-labhand", check=False)
        self.assertIn("Mast is required (--allow-labhand (lab tools on hostile samples); --untrusted: a downloaded "
                      "archive) but the ccbridge-mast plugin is not available (absent: no ", p.stderr)

    def test_fail_closed_continue_of_mast_task_refused(self):
        t, _ = self.tainted(self.trusted_task())
        self.plugin()
        n = len(jobs.all_jobs())
        p = self.cc("task", "continue", t.id, "--no-window", check=False)
        self.assert_unavailable(p)
        self.assertIn(f"task {t.id} runs with Mast", p.stderr)
        self.assertEqual(len(jobs.all_jobs()), n)                   # no job started
        self.assertEqual(tasks.resolve(t.id).data.get("status"), t.data.get("status"))

    def test_fail_closed_digest_result_questions_problems_of_mast_task_refused(self):
        t, j = self.tainted(self.trusted_task())
        self.plugin()
        for cmd in (("digest", j.id), ("result", j.id), ("questions", t.id), ("problems", t.id)):
            p = self.cc(*cmd, check=False)
            self.assert_unavailable(p)
            self.assertEqual(p.stdout, "", cmd)                     # nothing of the text, marked or not
            self.assertNotIn("SAMPLE-TEXT", p.stderr)
        show = self.cc("task", "show", t.id).stdout                 # task show: its questions withheld
        self.assertIn(f"(questions not shown: task {t.id} carries Mast taint", show)
        p = self.cc("questions", check=False)                       # every open task: the Mast one refused
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn(f"task {t.id}: Mast is required", p.stderr)

    def test_fail_closed_digest_result_of_trusted_job_still_shown(self):
        t = self.trusted_task()
        self.plugin()
        j = t.last_job
        for cmd in (("digest", j.id), ("result", j.id), ("questions", t.id), ("problems", t.id)):
            p = self.cc(*cmd, check=False)
            self.assertEqual(p.returncode, 0, (cmd, p.stdout, p.stderr))
            self.assertNotIn("[mast]", p.stdout + p.stderr)

    def test_fail_closed_cleanup_one_line_deletes_nothing(self):
        self.plugin()
        d = self.tmp / "bare"
        d.mkdir()
        (d / ".mcp.json").write_text("{}\n")
        j = jobs.new_job("bare", "beacon", cwd=str(d), mast={"policy": "x"}, mast_wiring={"files": {}})
        j.update(status="done")
        for dry in ((), ("--dry-run",)):
            rc, out, err = self.cleanup(*dry)
            self.assertEqual(rc, 0, out + err)
            lines = [x for x in out.splitlines() if x.startswith("mast:")]
            self.assertEqual(len(lines), 1, out)
            self.assertIn("plugin is not available", lines[0])
        self.assertEqual((d / ".mcp.json").read_text(), "{}\n")
        self.assertEqual(jobs.Job(j.dir).meta.get("mast_wiring"), {"files": {}})

    def test_fail_closed_cleanup_bare_job_end_prints_line_strips_nothing(self):
        self.plugin()
        d = self.tmp / "bare2"
        d.mkdir()
        j = jobs.new_job("bare", "beacon", cwd=str(d), mast={"policy": "x"}, mast_wiring={"files": {}})
        logged = []
        with mock.patch.object(runner.jobkill, "sweep", lambda *a, **k: None), \
                mock.patch.object(runner.jobkill, "log", lambda job, lines: logged.extend(lines)):
            runner._end_sweep(j, {}, "done")
        self.assertEqual(len(logged), 1, logged)
        self.assertIn("wiring not stripped: the ccbridge-mast plugin is not available", logged[0])
        self.assertEqual(jobs.Job(j.dir).meta.get("mast_wiring"), {"files": {}})

    def test_fail_closed_no_mast_why_still_works(self):
        self.plugin()
        t, p = self.task("--allow-labhand", "--no-mast", "--why", WHY)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIsNone(tasks.resolve(t.id).data.get("mast"))
        self.assertIn("Mast off: --no-mast", p.stdout)
        self.wait_job(t)
        d, q = self.beacon_job("--allow-labhand", "--no-mast", "--why", WHY)
        self.assertEqual(q.returncode, 0, q.stdout + q.stderr)
        self.assertIsNone(jobs.resolve().meta.get("mast"))
        t2, p = self.task()                                          # trusted work: no Mast needed, none asked
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.wait_job(t2)


class TestFailClosedLogStream(FailClosedBase):
    """The Log tab's Mast stream with the plugin absent, raising or returning None: one "Mast plugin not available"
    row, no crash, no audit line shown unmarked (logread reaches Mast only through the `log_*` hooks)."""
    def check_log(self, why):
        from ccbridge import logread
        idx = logread.index()
        mast = [s for s in idx["streams"] if s["id"] == "mast"][0]["repos"]
        self.assertEqual([(r["key"], r["name"]) for r in mast], [("mast-unavailable", logread.NO_MAST)])
        page = logread.query("mast", "mast-unavailable")
        self.assertEqual(len(page["lines"]), 1, page)
        self.assertTrue(page["lines"][0]["bad"])
        self.assertTrue(page["lines"][0]["text"].startswith(logread.NO_MAST + ": "), page)
        self.assertIn(why, page["lines"][0]["text"])
        self.assertIsNone(page["older"])

    def test_fail_closed_log_stream_plugin_absent_one_row(self):
        self.plugin()
        self.check_log("absent: no")

    def test_fail_closed_log_stream_hook_raises_one_row(self):
        self.plugin(RAISING)
        self.check_log("log_sources failed: RuntimeError")

    def test_fail_closed_log_stream_hook_returns_none_one_row(self):
        self.plugin(NONE_PLUGIN)
        self.check_log("")


class TestFailClosedHookRaises(FailClosedBase):
    def test_fail_closed_hook_raises_task_new_refused(self):
        self.plugin(RAISING)
        before = self.state()
        for more in UNTRUSTED:
            _, p = self.task(*more, check=False)
            self.assertEqual(p.returncode, 2, (more, p.stdout, p.stderr))
            self.assertIn("cannot be set up: boom in check", p.stderr)
            self.assertEqual(self.state(), before, more)
        _, p = self.task("--allow-labhand", "--mast", str(self.policy), check=False)
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("boom in check", p.stderr)
        self.assertEqual(self.state(), before)

    def test_fail_closed_hook_returns_none_task_new_refused(self):
        """Review F1: a check hook answering None (not the Mast info) is a refusal, never "no Mast"."""
        self.plugin(NONE_PLUGIN)
        before = self.state()
        for more in UNTRUSTED + (("--allow-labhand", "--mast", str(self.policy)),):
            _, p = self.task(*more, check=False)
            self.assertEqual(p.returncode, 2, (more, p.stdout, p.stderr))
            self.assertIn("check hook returned NoneType, not the Mast info", p.stderr)
            self.assertEqual(self.state(), before, more)
            if "--hold" not in more:
                _, q = self.beacon_job(*more, check=False)
                self.assertEqual(q.returncode, 2, (more, q.stdout, q.stderr))
                self.assertEqual(self.state(), before, more)
        self.assertEqual(self.setups(), [])
        for bad in (None, {}, {"policy": ""}, {"policy": 3}, ["x"], "policy"):
            with self.assertRaises(untrusted.MastRefused):
                untrusted.mast_info(bad)
        with self.assertRaises(untrusted.MastRefused):
            untrusted.require_info({"on": True}, None)
        untrusted.require_info({"on": False}, None)
        untrusted.require_info(None, None)

    def test_fail_closed_hook_raises_digest_result_continue_refused(self):
        t, j = self.tainted(self.trusted_task())
        self.plugin(RAISING)
        n = len(jobs.all_jobs())
        for cmd, hook in ((("digest", j.id), "mark_job_text"), (("result", j.id), "mark_result"),
                          (("questions", t.id), "mark_task_text"), (("problems", t.id), "mark_task_text")):
            p = self.cc(*cmd, check=False)
            self.assertEqual(p.returncode, 2, (cmd, p.stdout, p.stderr))
            self.assertEqual(p.stdout, "", cmd)
            self.assertIn(f"the ccbridge-mast plugin's {hook} hook failed: RuntimeError: boom in {hook}", p.stderr)
        p = self.cc("task", "continue", t.id, "--no-window", check=False)
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertEqual(len(jobs.all_jobs()), n)

    def test_fail_closed_hook_raises_cleanup_one_line(self):
        self.plugin(RAISING)
        rc, out, err = self.cleanup()
        self.assertEqual(rc, 0, out + err)
        self.assertEqual([x for x in out.splitlines() if x.startswith("mast:")],
                         ["mast: cleanup failed, nothing more stripped: RuntimeError: boom in cleanup"])

    def test_fail_closed_hook_raises_is_refusal_never_no_mast(self):
        self.plugin(RAISING)
        with self.assertRaises(untrusted.HookFailed) as cm:
            untrusted.hook("x", "mark_job_text", None, "t")
        self.assertIsInstance(cm.exception, untrusted.MastRefused)
        with self.assertRaises(untrusted.MastRefused):
            untrusted.check_mast({}, "", True)
        self.assertEqual(untrusted.strip_job(jobs.Job(self.tmp), "why"),
                         ["mast: wiring not stripped: RuntimeError: boom in strip_job"])


class TestFailClosedMatrix(FailClosedBase):
    """REQ-21 G1: plugin absent / raising on import / API_VERSION != 1 (in a test directory, or a copy of the real
    plugin OUTSIDE the checkout) x every start or read that needs Mast, and `task finish` / `--no-commit` /
    `task abandon` of a Mast task: exit 2, nothing on stdout, nothing created or changed; an ordinary task still
    starts."""
    BROKEN = (("absent", None, "absent: no"), ("import_raises", "raise RuntimeError('boom on import')\n", "import of"),
              ("api_v2", NONE_PLUGIN.replace("API_VERSION = 1", "API_VERSION = 2"), "ccbridge_mast API_VERSION is 2"))

    def files(self, d):
        """Every file under `d` with its bytes (a refused finish changes none)."""
        out = {}
        for root, _dirs, names in os.walk(d):
            for n in names:
                p = os.path.join(root, n)
                out[os.path.relpath(p, d)] = Path(p).read_bytes() if not os.path.islink(p) else os.readlink(p)
        return out

    def out_of_tree(self, mode):
        """plugins.mast -> a copy of this checkout's real plugin in the test's temp dir (outside the checkout), then
        broken as `mode` says (None: left working)."""
        import shutil
        d = self.tmp / "outside-plugins"
        shutil.rmtree(d, ignore_errors=True)
        shutil.copytree(Path(plugin_checkouts.PATHS["mast"]) / "ccbridge_mast",
                        d / "ccbridge_mast", ignore=shutil.ignore_patterns("__pycache__"))
        init = d / "ccbridge_mast" / "__init__.py"
        if mode == "absent":
            init.unlink()
        elif mode == "import_raises":
            init.write_text("raise RuntimeError('boom on import')\n" + init.read_text())
        elif mode == "api_v2":
            init.write_text(init.read_text().replace("API_VERSION = 1", "API_VERSION = 2"))
        p = self.home / "config.json"
        cfg = json.loads(p.read_text()) if p.exists() else {}
        cfg["plugins"] = {"mast": str(d)}
        p.write_text(json.dumps(cfg))
        ext.reset()
        sys.modules.pop("ccbridge_mast", None)
        return d

    def refused(self, p, why, what):
        self.assertEqual(p.returncode, 2, (what, p.stdout, p.stderr))
        self.assertEqual(p.stdout, "", what)
        self.assertIn("plugin is not available (" + why, p.stderr, what)
        self.assertNotIn("Traceback", p.stderr, what)
        self.assertNotIn("SAMPLE-TEXT", p.stderr, what)

    def check_matrix(self, t, j, why):
        """Every start / read / end that needs Mast is refused (exit 2, stdout empty, nothing changed)."""
        before, rec, tree = self.state(), t.p("task.json").read_bytes(), self.files(t.data["workdir"])
        made = self.setups()
        for more in UNTRUSTED + (("--allow-labhand", "--mast", str(self.policy)),):     # --untrusted, lab hold
            _, p = self.task(*more, check=False)
            self.refused(p, why, more)
            if "--hold" not in more:
                _, q = self.beacon_job(*more, check=False)
                self.refused(q, why, ("beacon",) + more)
        for cmd in (("task", "continue", t.id, "--no-window"), ("digest", j.id), ("result", j.id),
                    ("questions", t.id), ("problems", t.id), ("task", "finish", t.id),
                    ("task", "finish", t.id, "--no-commit"), ("task", "abandon", t.id, "--why", WHY)):
            p = self.cc(*cmd, check=False)
            self.refused(p, why, cmd)
            self.assertEqual(self.state(), before, cmd)
            self.assertEqual(t.p("task.json").read_bytes(), rec, cmd)          # finish / abandon: nothing changed
            self.assertEqual(self.files(t.data["workdir"]), tree, cmd)
        self.assertEqual(self.setups(), made)                          # no wiring call either
        t2, p = self.task()                                            # an ordinary task still starts
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.wait_job(t2)

    def test_fail_closed_finish_plugin_absent_broken_api_matrix(self):
        t, j = self.tainted(self.trusted_task())
        for mode, source, why in self.BROKEN:
            with self.subTest(mode=mode):
                self.plugin(source)
                self.check_matrix(tasks.resolve(t.id), j, why)

    def test_fail_closed_finish_plugin_absent_task_untouched_then_finishes_with_plugin(self):
        """The refused finish changed nothing: with the default plugin back, the same task finishes."""
        t, _ = self.tainted(self.trusted_task())
        self.plugin()
        p = self.cc("task", "finish", t.id, "--no-commit", check=False)
        self.refused(p, "absent: no", "finish")
        self.assertNotEqual(tasks.resolve(t.id).data.get("status"), "done")
        cfg = json.loads((self.home / "config.json").read_text())
        cfg["plugins"] = {}
        (self.home / "config.json").write_text(json.dumps(cfg))
        ext.reset()
        p = self.cc("task", "finish", t.id, "--no-commit", check=False)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn(f"task {t.id} done", p.stdout)

    def test_fail_closed_out_of_tree_plugin_loads_from_its_path(self):
        d = self.out_of_tree(None)
        root = Path(ext.__file__).resolve().parent.parent
        self.assertFalse(str(d.resolve()).startswith(str(root) + os.sep))
        code = ("from ccbridge import ext; m = ext.mast(); from ccbridge_mast import mast, orch_mast; "
                "print(m.__file__); print(mast.__file__); print(orch_mast.mast is mast is m.mast)")
        p = subprocess.run([sys.executable, "-c", code], env=self.env, cwd=str(root), capture_output=True, text=True,
                           timeout=60, stdin=subprocess.DEVNULL)
        self.assertEqual(p.returncode, 0, p.stderr)
        init, mod, same = p.stdout.splitlines()
        self.assertEqual(Path(init).resolve(), (d / "ccbridge_mast" / "__init__.py").resolve())
        self.assertEqual(Path(mod).resolve(), (d / "ccbridge_mast" / "mast.py").resolve())
        self.assertEqual(same, "True")
        t2, p = self.task()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.wait_job(t2)

    def test_fail_closed_out_of_tree_plugin_broken_matrix(self):
        t, j = self.tainted(self.trusted_task())
        for mode, _source, why in self.BROKEN:
            with self.subTest(mode=mode):
                self.out_of_tree(mode)
                self.check_matrix(tasks.resolve(t.id), j, why)

    def test_fail_closed_old_shim_names_are_gone(self):
        """W4-T8: the moved modules' old names (`ccbridge.mast`, ...) no longer exist: core reaches Mast only via ext."""
        root = Path(ext.__file__).resolve().parent.parent
        for name in MOVED:
            self.assertFalse((root / "ccbridge" / (name + ".py")).exists(), name)
        code = "".join(f"import importlib.util as u; assert u.find_spec('ccbridge.{n}') is None, '{n}'\n" for n in MOVED)
        p = subprocess.run([sys.executable, "-c", code], env=self.env, cwd=str(root), capture_output=True, text=True,
                           timeout=60, stdin=subprocess.DEVNULL)
        self.assertEqual(p.returncode, 0, p.stderr)


ROOT = Path(__file__).resolve().parent.parent
PLUGIN = Path(plugin_checkouts.PATHS["mast"]) / "ccbridge_mast"      # the checkout the suite loads
MOVED = ("mast", "mast_guard", "mast_policy", "mast_taint", "mast_repotest", "logmast", "orch_mast", "mast_sandbox",
         "mast_protect")
# REQ-21 G3, plugin API v1: what the Mast plugin may import from core and which hooks core calls. Growth (a new name
# here) needs API_VERSION 2; a shrink is fine. Names: `module` or `module.name` of `ccbridge`.
API_V1_CORE_IMPORTS = frozenset((
    "config", "harness", "jobs", "logs", "tasks", "termalias", "webruns", "worktree",
    "logread.kept", "logread.parsed", "logread.text",
    "orch_base.OperationFailed", "orch_base.OrchestratorError", "orch_base.fail_job",
    "untrusted.MastRefused", "untrusted.SCRATCH", "untrusted._repo_test", "untrusted.auto_decide",
    "untrusted.auto_reasons", "untrusted.auto_show", "untrusted.common_git_dir", "untrusted.gate_options",
    "untrusted.hold_check", "untrusted.scratch_exclude",
    *("worker_sandbox." + n for n in (
        "CCB_NAMES", "LABHAND", "WORKER_MCP_DENY", "_connectors", "_home_form", "_names", "_read_obj", "_rule_paths",
        "_under", "_x", "both", "logfilter_file", "mcp_args", "mcp_env", "mcp_opt_in", "mcp_trimmed", "strips_beacon",
        "term_bash_rules", "term_paths", "term_secret_rules", "worker_mcp_rules", "worker_mcp_servers",
        "worker_settings", "write_worker_settings"))))
API_V1_HOOKS_CALLED = frozenset((
    "accept_policy", "check", "cleanup", "direct_denied_warning", "held_by", "link_warning", "mark_job_text",
    "mark_result", "mark_task_text", "repo_test_paragraph", "strip_job", "wire_bare", "wire_task",
    "strip_task", "log_sources", "log_row", "log_match"))


def _core_files():
    """ccbridge/*.py without the shims of the moved modules, and ccbridge/macos/*.py."""
    code = ROOT / "ccbridge"
    return [p for p in sorted(code.glob("*.py")) if p.stem not in MOVED] + sorted((code / "macos").glob("*.py"))


def _core_name(p):
    """`macos/windows.py`, not `windows.py`: a file's path in ccbridge/."""
    return p.relative_to(ROOT / "ccbridge").as_posix()


def _const(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _is_ext(node, name):
    """`ext.<name>(...)` (or a bare `<name>(...)` inside ext.py)."""
    f = node.func if isinstance(node, ast.Call) else None
    return (isinstance(f, ast.Attribute) and f.attr == name and isinstance(f.value, ast.Name) and f.value.id == "ext")


def hooks_core_calls():
    """{hook name: [file:line]} of every Mast hook core calls: `ext.call("mast", H)`, `untrusted.hook(why, H)` /
    `hook(why, H)`, `_mast_hook(why, H)`, `mast_hook(H)` (logread), `ext.require_mast(...).H(...)` and `M.H(...)` where
    M was assigned `ext.mast()` / `ext.require_mast(...)` in the same function."""
    out = {}

    def add(h, p, n):
        if h and f"{_core_name(p)}:{n.lineno}" not in out.get(h, []):
            out.setdefault(h, []).append(f"{_core_name(p)}:{n.lineno}")
    for p in _core_files():
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for fn in [tree] + [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
            mods = {t.id for n in ast.walk(fn) if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call)
                    and (_is_ext(n.value, "mast") or _is_ext(n.value, "require_mast"))
                    for t in n.targets if isinstance(t, ast.Name)}
            for n in ast.walk(fn):
                if not isinstance(n, ast.Call):
                    continue
                f, a = n.func, n.args
                fname = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
                if _is_ext(n, "call") and a and _const(a[0]) == "mast" and len(a) > 1:
                    add(_const(a[1]), p, n)
                elif fname in ("hook", "_mast_hook") and len(a) > 1 and not (
                        isinstance(f, ast.Attribute) and not (isinstance(f.value, ast.Name) and f.value.id == "untrusted")):
                    add(_const(a[1]), p, n)
                elif fname == "mast_hook" and a:
                    add(_const(a[0]), p, n)
                elif isinstance(f, ast.Attribute) and (_is_ext(f.value, "require_mast") or _is_ext(f.value, "mast") or (
                        isinstance(f.value, ast.Name) and f.value.id in mods)):
                    add(f.attr, p, n)
    return out


def plugin_core_imports():
    """The `ccbridge` names the Mast plugin imports (`module` or `module.name`)."""
    names = set()
    for p in sorted(PLUGIN.glob("*.py")):
        for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            if isinstance(n, ast.ImportFrom) and n.level == 0 and n.module and n.module.split(".")[0] == "ccbridge":
                mod = n.module[len("ccbridge."):] if n.module != "ccbridge" else ""
                names.update(f"{mod}.{a.name}" if mod else a.name for a in n.names)
            elif isinstance(n, ast.Import):
                names.update(a.name[len("ccbridge."):] for a in n.names if a.name.startswith("ccbridge."))
    return names


class TestPluginGates(unittest.TestCase):
    """REQ-21 gates G2 (every hook core calls is required of the plugin), G3 (plugin API v1 frozen), G6 (single writer:
    the plugin writes task / job state only through Task.update / Job.update, never the start lock). Static."""

    def test_hooks_complete_every_called_hook_is_required(self):
        called = hooks_core_calls()
        missing = {h: w for h, w in called.items() if h not in ext.HOOKS["mast"]}
        self.assertEqual(missing, {}, "core calls Mast hooks a plugin need not have: add them to ext.HOOKS['mast']")
        self.assertIn("repo_test_paragraph", called)        # orch_tasks: the one that was missing (G2)
        self.assertIn("strip_task", called)                 # orch_finish
        self.assertTrue({"log_sources", "log_row", "log_match"} <= set(called))      # logread

    def test_hooks_complete_scanner_finds_known_call_forms(self):
        """The scanner itself: each call form it claims to see is seen (a silent scanner would pass anything)."""
        called = hooks_core_calls()
        for h, where in (("held_by", "orch_tasks.py"), ("wire_bare", "cli_jobs.py"), ("mark_task_text", "untrusted.py"),
                         ("strip_job", "untrusted.py"), ("cleanup", "untrusted.py"), ("check", "untrusted.py")):
            self.assertTrue(any(w.startswith(where) for w in called.get(h, [])), (h, called.get(h)))

    def test_api_v1_hooks_called_frozen(self):
        called = set(hooks_core_calls())
        if ext.API_VERSION == 1:
            self.assertEqual(called - API_V1_HOOKS_CALLED, set(), "a new hook call needs plugin API_VERSION 2")
        self.assertEqual(API_V1_HOOKS_CALLED - called, set(), "a hook left core: shrink API_V1_HOOKS_CALLED too")

    def test_api_v1_plugin_imports_core_only_frozen(self):
        names = plugin_core_imports()
        moved = sorted(n for n in names if n.split(".")[0] in MOVED)
        self.assertEqual(moved, [], "the plugin imports its own modules relatively, never the ccbridge shims")
        for n in names:
            self.assertTrue((ROOT / "ccbridge" / (n.split(".")[0] + ".py")).is_file(), n)
        if ext.API_VERSION == 1:
            self.assertEqual(sorted(names - API_V1_CORE_IMPORTS), [],
                             "the plugin needs more of core: plugin API_VERSION 2 (or use what v1 has)")

    def test_api_v1_core_never_imports_the_plugin(self):
        bad = []
        for p in _core_files():
            for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
                mods = ([a.name for a in n.names] if isinstance(n, ast.Import) else
                        [n.module or ""] + [a.name for a in n.names] if isinstance(n, ast.ImportFrom) else [])
                if any(m.split(".")[0] in MOVED + ("ccbridge_mast",) or m.startswith("ccbridge_mast")
                       or m.split(".")[-1] in MOVED for m in mods):
                    bad.append(f"{_core_name(p)}:{n.lineno}")
        self.assertEqual(bad, [])

    def test_plugin_single_writer_no_state_files_no_start_lock(self):
        """task.json / meta.json are written by core's Task.update / Job.update (flock, atomic) only; the plugin
        never names them in code (docstrings and comments aside), never imports `resources`, never calls `.lock()`."""
        bad = []
        for p in sorted(PLUGIN.glob("*.py")):
            tree = ast.parse(p.read_text(encoding="utf-8"))
            docs = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)}
            for n in ast.walk(tree):
                s = _const(n)
                if s is not None and id(n) not in docs and ("task.json" in s or "meta.json" in s):
                    bad.append(f"{p.name}:{n.lineno}: names {s!r}")
                if isinstance(n, (ast.Import, ast.ImportFrom)) and any(
                        "resources" in (a.name or "") for a in n.names) | ("resources" in (getattr(n, "module", "") or "")):
                    bad.append(f"{p.name}:{n.lineno}: imports resources")
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "lock":
                    bad.append(f"{p.name}:{n.lineno}: calls .lock()")
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in (
                        "write_json", "_write") and isinstance(n.func.value, ast.Name) and n.func.value.id in ("tasks", "jobs"):
                    bad.append(f"{p.name}:{n.lineno}: core state writer {n.func.value.id}.{n.func.attr}")
        self.assertEqual(bad, [])

    def test_plugin_single_writer_updates_go_through_task_job_update(self):
        """The plugin's state changes: `t.update(...)` / `job.update(...)` (at least the ones G6 names exist)."""
        src = "".join(p.read_text(encoding="utf-8") for p in PLUGIN.glob("*.py"))
        self.assertIn("t.update(", src)
        self.assertIn("job.update(", src)


class TestFailClosedUnits(unittest.TestCase):
    def test_fail_closed_lab_holds_match_runner(self):
        self.assertEqual(untrusted.LAB_HOLDS, runner.LAB_HOLDS)

    def test_fail_closed_unavailable_is_a_mast_refused(self):
        self.assertTrue(issubclass(ext.MastUnavailable, untrusted.MastRefused))
        orch_mast = plugin_checkouts.mast("orch_mast")
        self.assertIs(orch_mast.MastRefused, untrusted.MastRefused)
        self.assertIs(untrusted.MastRefused, ext.MastRefused)


if __name__ == "__main__":
    unittest.main()
