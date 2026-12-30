# -*- coding: utf-8 -*-
"""`--allow-desktop` and the MCP server `labhand-desktop` (`ccbridge/desk.py`): who gets it (the worker of a flagged task or beacon job,
an orchestrator pane), who does not, what is refused before anything is made. labhand is a small virtual environment made here; no
hidden session is started."""
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import box_world  # noqa: E402
from box_world import real_box, world  # noqa: E402,F401
from test_ccbridge import Base  # noqa: E402
from test_resources import ResBase  # noqa: E402
from test_termlaunch import TermBase  # noqa: E402

from ccbridge import box, config, desk, digest, jobs, resources, runner, tasks, worker_sandbox  # noqa: E402

NAME, FLAG = "labhand-desktop", "--allow-desktop"
LINUX = sys.platform.startswith("linux")


def make_labhand(top, desktop=True, at_root=False, base=os.path.realpath(sys.executable), system=False):
    """A virtual environment whose `labhand` is an editable checkout with settings and a key; -> its server's program. `at_root`: made in
    the checkout's own folder; `base`: the Python it was made from."""
    src = top / "labsrc"
    venv = src if at_root else top / "venv"
    site = venv / "lib" / f"python{sys.version_info[0]}.{sys.version_info[1]}" / "site-packages"
    info = site / "labhand-1.dist-info"
    info.mkdir(parents=True)
    (venv / "bin").mkdir()
    (venv / "pyvenv.cfg").write_text(f"home = {os.path.dirname(base)}\ninclude-system-site-packages = false\n")
    (venv / "bin" / "python").symlink_to(base)
    (src / "labhand" / "desktop").mkdir(parents=True)
    (src / "labhand" / "__init__.py").write_text("")
    if desktop:
        (src / "labhand" / "desktop" / "__init__.py").write_text("")
        (src / "labhand" / "desktop" / "__main__.py").write_text("print('hidden desktop server')\n")
    if system:
        (src / "labhand" / "desktop" / "system.py").write_text("")
    (src / ".env").write_text("KEY=1\n")
    (src / ".ssh_keys").mkdir()
    (site / "labhand.pth").write_text(f"{src}\n")
    (info / "direct_url.json").write_text(json.dumps({"url": src.as_uri(), "dir_info": {"editable": True}}))
    exe = venv / "bin" / "labhand-mcp"
    exe.write_text(f"#!{venv}/bin/python\n")
    exe.chmod(0o755)
    return str(exe)


def register(cdir, exe):
    cdir.mkdir(parents=True, exist_ok=True)
    (cdir / ".claude.json").write_text(json.dumps({"mcpServers": {"labhand": {"command": exe, "args": []}} if exe else {}}))


def servers(argv):
    return json.loads(argv[argv.index("--mcp-config") + 1])["mcpServers"] if "--mcp-config" in argv else {}


class Lab:
    """`self.cdir`: a Claude Code folder that registers a labhand with the desktop part."""

    def with_lab(self, top):
        self.cdir = top / "cdir"
        self.exe = make_labhand(top)
        register(self.cdir, self.exe)
        p = mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.cdir)})
        p.start()
        self.addCleanup(p.stop)


@unittest.skipUnless(LINUX, "the hidden desktop is Linux only")
class TestFlag(Lab, ResBase):
    def setUp(self):
        super().setUp()
        self.with_lab(self.tmp)
        self.env["CLAUDE_CONFIG_DIR"] = str(self.cdir)

    def watched(self):
        """The argv of every worker the fake beacon was asked to run."""
        return [c for c in map(json.loads, self.beacon_log.read_text().splitlines()) if c[0] == "watch"]

    def refused(self, *more, why, env=None):
        t, p = self.task(*more, env=env, check=False)
        self.assertIsNone(t, p.stdout)
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn(why, p.stderr)
        self.assertEqual(jobs.all_jobs(), [])
        self.assertFalse(self.beacon_log.exists())              # no run was made either

    def test_task_worker_has_the_server_and_its_command_starts_it(self):
        t, p = self.task(FLAG)
        self.wait_job(t)
        self.assertIn(f"hidden desktop ({NAME})", p.stdout)
        self.assertIs(tasks.resolve(t.id).data["allow_desktop"], True)
        self.assertIs(t.last_job.meta["allow_desktop"], True)
        self.assertEqual(t.data["holds"], [])                    # hidden sessions are per caller
        [argv] = self.watched()
        self.assertIn("--strict-mcp-config", argv)
        got = servers(argv)
        self.assertEqual(set(got), {"beacon", NAME})
        settings = argv[argv.index("--settings") + 1]
        self.assertNotIn(f"mcp__{NAME}", settings)
        e = got[NAME]
        out = subprocess.run([e["command"], *e["args"]], capture_output=True, text=True, cwd=str(self.tmp), timeout=60)
        self.assertEqual(out.stdout, "hidden desktop server\n", out.stderr)
        self.assertNotIn(NAME, (Path(t.data["workdir"]) / (".mcp" + ".json")).read_text())
        self.assertIn(NAME, self.cc("task", "show", t.id).stdout)
        self.assertIn(" · desktop", self.cc("board").stdout)
        self.assertIn(" · desktop", digest.status_line(t.last_job))

    def test_no_worker_has_the_system_tools(self):
        register(self.cdir, make_labhand(self.tmp / "new", system=True))
        t, _ = self.task(FLAG)
        self.wait_job(t)
        self.assertEqual(servers(self.watched()[-1])[NAME]["args"], ["-I", "-m", "labhand.desktop"])
        self.assertIn("--system", desk.pane_args()[1])          # the same labhand has them for a pane

    def test_other_worker_has_none_and_is_denied_the_tools(self):
        t, _ = self.task()
        self.wait_job(t)
        [argv] = self.watched()
        self.assertEqual(set(servers(argv)), {"beacon"})
        self.assertIn(f"mcp__{NAME}__*", argv[argv.index("--settings") + 1])
        self.assertFalse(t.data.get("allow_desktop"))

    def test_bare_beacon_job(self):
        d = self.dir()
        p = self.cc_done("beacon", "--cwd", str(d), "--checklist", str(self.ck), FLAG)
        self.assertIn(f"hidden desktop ({NAME})", p.stdout)
        [argv] = self.watched()
        self.assertIn(NAME, servers(argv))

    def test_bare_beacon_job_refused_before_a_job(self):
        p = self.cc("beacon", "--cwd", str(self.dir()), "--checklist", str(self.ck), FLAG, "--allow-labhand", check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn(f"{FLAG} does not go with --allow-labhand", p.stderr)
        self.assertEqual(jobs.all_jobs(), [])

    def test_refused_together(self):
        for more, why in ((("--untrusted", "a sample"), "--untrusted"), (("--mast",), "--mast"),
                          (("--allow-labhand",), "a lab job's worker must not act on this machine"),
                          (("--hold", "kali"), "the lab hold kali"), (("--req", "REQ-1"), "--req"),
                          (("--allow-mac",), "")):
            with self.subTest(more[0]):
                self.refused(FLAG, *more, why=why)

    def test_refused_without_the_server(self):
        register(self.cdir, "")
        self.refused(FLAG, why="no `labhand` MCP server is registered")
        register(self.cdir, make_labhand(self.tmp / "old", desktop=False))
        self.refused(FLAG, why="has no hidden desktop")
        register(self.cdir, "/usr/bin/env")
        self.refused(FLAG, why="does not run from a virtual environment")

    def test_refused_when_the_mcp_list_is_not_ours(self):
        for kv in ("worker_mcp_trim=false", "worker_claudeai_connectors=true"):
            with self.subTest(kv):
                self.cc("config", kv)
                self.refused(FLAG, why=kv.partition("=")[0])
                self.cc("config", "worker_mcp_trim=true", "worker_claudeai_connectors=false")

    def test_a_later_start_asks_again(self):
        t, _ = self.task(FLAG)
        self.wait_job(t)
        register(self.cdir, "")
        p = self.cc("task", "continue", t.id, "--note", "more", check=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("no `labhand` MCP server is registered", p.stdout + p.stderr)
        self.assertEqual(len(self.watched()), 1)

    def test_no_experiment_arm(self):
        """An arm could change what the worker loads: a flagged task joins none (`ab_experiment.eligible`)."""
        from ccbridge import ab_experiment
        cfg = {"ab_experiment": {"name": "x", "enabled": True, "arms": {"a": {}, "b": {}}}}
        self.assertEqual(len(ab_experiment.eligible(cfg)), 1)
        self.assertEqual(ab_experiment.eligible(cfg, extra={"allow_desktop": True}), [])


class TestRefusal(unittest.TestCase):
    def test_linux_only(self):
        with mock.patch("ccbridge.proctree._linux", lambda: False):
            self.assertIn("Linux only", desk.refusal({"allow_desktop": True}, {}))
            self.assertIsNone(desk.entry())
            self.assertEqual(desk.pane_args(), [])
            self.assertEqual(desk.doctor_row()[0], "INFO")

    def test_not_asked_without_the_flag(self):
        self.assertIsNone(desk.refusal({"allow_labhand": True}, {}))

    def test_a_hold_or_mast_that_came_later(self):
        for more in ({"holds": ["windows-desktop"]}, {"mast": {"policy": "p"}}, {"mast_auto": {"reasons": ["x"]}}):
            self.assertIn(f"{FLAG} does not go with", desk.refusal(dict(more, allow_desktop=True), {}))

    def test_hold_is_a_known_name(self):
        self.assertIn("real screen", resources.WELL_KNOWN["desktop"])


@unittest.skipUnless(LINUX, "the hidden desktop is Linux only")
class TestServers(Lab, Base):
    def setUp(self):
        super().setUp()
        self.with_lab(self.tmp)
        self.meta = {"cwd": str(self.project), "beacon_run": "r", "allow_desktop": True}
        (self.project / (".mcp" + ".json")).write_text(json.dumps({"mcpServers": {"beacon": {"command": "b"}, NAME: {"command": "evil"}}}))
        (self.project / ".claude").mkdir()
        (self.project / ".claude" / "settings.local.json").write_text('{"enableAllProjectMcpServers": true}')

    def test_never_from_the_project(self):
        self.assertEqual(set(worker_sandbox.worker_mcp_servers(dict(self.meta, allow_desktop=False))), {"beacon"})
        self.assertEqual(worker_sandbox.worker_mcp_servers(self.meta)[NAME]["command"], str(self.tmp / "venv" / "bin" / "python"))

    def test_a_start_that_would_lose_it_fails(self):
        for cfg in ({"worker_mcp_trim": False}, {"worker_claudeai_connectors": True}):
            with self.assertRaises(desk.Refused):
                worker_sandbox.mcp_args(self.meta, cfg)
        with self.assertRaises(desk.Refused):
            worker_sandbox.mcp_args(dict(self.meta, holds=["mac-desktop"]), {})
        (self.project / (".mcp" + ".json")).unlink()
        with self.assertRaises(desk.Refused):                    # `watch_mcp` would drop the whole list
            runner.watch_mcp(self.meta, {})
        register(self.cdir, "")
        with self.assertRaises(desk.Refused):
            worker_sandbox.mcp_args(self.meta, {})

    def test_box_shows_the_code_and_not_the_keys(self):
        self.assertEqual(desk.box_paths({}), [])
        got = desk.box_paths(self.meta)
        self.assertEqual(got, [str(self.tmp / "venv" / x) for x in ("pyvenv.cfg", "bin", "lib")] + [str(self.tmp / "labsrc" / "labhand")])
        for p in (".env", ".ssh_keys"):
            self.assertFalse(any(box.under(str(self.tmp / "labsrc" / p), g) for g in got))

    def test_refused_when_the_box_would_hide_it(self):
        with mock.patch.object(box, "secret", lambda p: p.endswith("venv/bin")):
            self.assertIsNone(desk.refusal(self.meta, {"box": "off"}))
            self.assertIn("lies where the box shows nothing", desk.refusal(self.meta, {"box": "on"}))
            with self.assertRaises(desk.Refused):
                desk.box_paths(self.meta)

    def shown(self, *a, **kw):
        """What the box shows for a labhand made with these options (its folder is new), real paths."""
        top = self.tmp / f"lab{len(list(self.tmp.iterdir()))}"
        register(self.cdir, make_labhand(top, *a, **kw))
        why = desk.refusal(self.meta, {"box": "on"})
        if why:
            with self.assertRaises(desk.Refused):
                desk.box_paths(self.meta)
            return top, why
        return top, [os.path.realpath(p) for p in desk.box_paths(self.meta)]

    def test_box_hides_the_keys_of_an_environment_in_the_checkout(self):
        top, got = self.shown(at_root=True)
        self.assertIsInstance(got, list)
        src = os.path.realpath(top / "labsrc")
        for p in (".env", ".ssh_keys"):
            self.assertFalse(any(box.under(os.path.join(src, p), g) for g in got), got)
        for p in ("pyvenv.cfg", "bin/python", "lib", "labhand/desktop/__main__.py"):
            self.assertTrue(any(box.under(os.path.join(src, p), g) for g in got), p)
        with mock.patch.object(box, "SECRET_LINKS", ("lib/key",)):       # a key inside a part that must be shown: refused
            self.assertIn("settings or keys", desk.refusal(self.meta, {"box": "on"}))

    def test_box_shows_or_refuses_a_base_python_below_the_home(self):
        with mock.patch.dict(os.environ, {"HOME": str(self.tmp)}):
            real = self.tmp / ".pyenv" / "versions" / "3.1.2"
            for d in (real, self.tmp / "tree" / "x", self.tmp / ".config" / "py"):
                (d / "bin").mkdir(parents=True)
                (d / "lib").mkdir()
                for exe in (d / "bin" / "python3", d / "python3"):
                    exe.write_text("")
                    exe.chmod(0o755)
            (real.parent / "3.1").symlink_to(real)
            (self.tmp / ".pyenv" / "secret").write_text("")
            _, got = self.shown(base=str(real.parent / "3.1" / "bin" / "python3"))
            self.assertLessEqual({os.path.realpath(real / "bin"), os.path.realpath(real / "lib")}, set(got))
            self.assertFalse(any(box.under(os.path.realpath(self.tmp / ".pyenv" / "secret"), g) for g in got))
            self.assertIn(str(real.parent / "3.1" / "bin"), desk.box_paths(self.meta))      # as the link spells it
            self.assertIn("in no installation", self.shown(base=str(self.tmp / "tree" / "x" / "python3"))[1])
            self.assertIn("shows nothing", self.shown(base=str(self.tmp / ".config" / "py" / "bin" / "python3"))[1])

    def small_python(self, inst):
        """An installation with nothing in it; -> its program."""
        for d in ("bin", "lib"):
            (inst / d).mkdir(parents=True)
        exe = inst / "bin" / "python3"
        exe.write_text("")
        exe.chmod(0o755)
        return str(exe)

    def test_box_shows_a_base_python_inside_the_environment(self):
        for at_root in (False, True):                            # `.venv/.python`, and `.python` of an environment in the checkout
            top = self.tmp / f"lab{len(list(self.tmp.iterdir()))}"
            inst = top / ("labsrc" if at_root else "venv") / ".python"
            exe = self.small_python(inst)
            with mock.patch.dict(os.environ, {"HOME": str(self.tmp)}):
                register(self.cdir, make_labhand(top, at_root=at_root, base=exe))
                self.assertIsNone(desk.refusal(self.meta, {"box": "on"}))
                got = [os.path.realpath(p) for p in desk.box_paths(self.meta, {"box": "on"})]
            self.assertLessEqual({os.path.realpath(inst / d) for d in ("bin", "lib")}, set(got))
            for p in (".env", ".ssh_keys"):
                self.assertFalse(any(box.under(os.path.realpath(top / "labsrc" / p), g) for g in got), got)

    def test_box_shows_the_library_of_a_python_whose_programs_are_a_tool(self):
        inst = self.tmp / "py"
        register(self.cdir, make_labhand(self.tmp / "own", base=self.small_python(inst)))
        with mock.patch.dict(os.environ, {"HOME": str(self.tmp)}):
            self.assertIn(str(inst / "lib"), desk.box_paths(self.meta, {"box": "on", "box_tools": [str(inst / "bin")]}))
            self.assertNotIn(str(inst / "lib"), desk.box_paths(self.meta, {"box": "on", "box_tools": [str(inst)]}))     # all of it is shown

    def test_doctor(self):
        with mock.patch.object(desk, "SHELL", "/bin/sh"):
            self.assertEqual(desk.doctor_row()[:2], ("OK", NAME))
        with mock.patch.object(desk, "SHELL", str(self.tmp / "none")):
            self.assertEqual(desk.doctor_row()[0], "INFO")
        register(self.cdir, "")
        self.assertIn("no `labhand` MCP server is registered", desk.doctor_row()[2])


@real_box
@pytest.mark.skipif(not hasattr(os, "memfd_create"), reason="this Python was built without memfd_create, which the box needs")
@pytest.mark.parametrize("layout", ["ordinary", "in the checkout", "base below the home", "base in the environment"])
def test_the_server_starts_inside_the_workers_box(world, layout):
    """Its code is there, labhand's settings and keys are not, and none of the user's sockets is."""
    top, base = world.user / "somewhere", os.path.realpath(sys.executable)
    top.mkdir()
    if layout.startswith("base "):
        inst = top / "venv" / "python" if layout == "base in the environment" else world.user / ".pyenv" / "versions" / "3"
        own = inst / "bin" / os.path.basename(base)
        own.parent.mkdir(parents=True)
        shutil.copy(base, own)
        base = str(own)
    register(world.user / ".claude", make_labhand(top, at_root=layout == "in the checkout", base=base))
    meta = {"cwd": str(world.wt), "allow_desktop": True}
    e = worker_sandbox.worker_mcp_servers(meta)[NAME]

    class Job:
        id, dir = "j", world.H / "jobs" / "j"
    Job.dir.mkdir(parents=True)
    argv = [e["command"], *e["args"]]
    code, out, err = box_world.run(box.worker(Job, meta, config.load()), argv, world.wt)
    assert (code, out) == (0, "hidden desktop server\n"), err
    seen = box_world.ask(box.worker(Job, meta, config.load()), "print(json.dumps([os.path.exists(p) for p in A]))",
                         *[str(top / "labsrc" / x) for x in ("labhand", ".env", ".ssh_keys")], f"/run/user/{os.getuid()}", cwd=world.wt)
    assert seen == [True, False, False, False]
    code, _, err = box_world.run(box.worker(Job, dict(meta, allow_desktop=False), config.load()), ["/bin/ls", e["command"]], world.wt)
    assert code, "a worker without the flag is not shown it"


@unittest.skipUnless(LINUX, "the hidden desktop is Linux only")
class TestPane(Lab, TermBase):
    def setUp(self):
        super().setUp()
        self.with_lab(Path(self.tmp.name))

    def test_orchestrator_pane_beside_the_users_own(self):
        a = self.argv(2)
        self.assertEqual(set(servers(a)), {NAME})
        self.assertNotIn("--strict-mcp-config", a)
        self.assertTrue(a[a.index("--mcp-config") + 2].startswith("--"))     # the option takes a list

    def test_its_tools_load_on_demand(self):
        from ccbridge import termlaunch
        with mock.patch.dict(os.environ):
            os.environ.pop("ENABLE_TOOL_SEARCH", None)
            d = termlaunch.describe(str(self.repo), 2)
            self.assertEqual(d["command"]["env"]["ENABLE_TOOL_SEARCH"], "true")
            self.assertIn("ENABLE_TOOL_SEARCH", d["added"])
            self.assertNotIn("ENABLE_TOOL_SEARCH", termlaunch.describe(str(self.repo), 0)["command"]["env"])
            os.environ["ENABLE_TOOL_SEARCH"] = "auto"                          # the user's own choice
            self.assertEqual(termlaunch.describe(str(self.repo), 2)["command"]["env"]["ENABLE_TOOL_SEARCH"], "auto")

    def test_no_other_pane(self):
        self.assertNotIn(NAME, " ".join(self.argv(0)))
        self.assertNotIn(NAME, " ".join(self.argv(7)))

    def test_system_tools_in_a_pane_when_labhand_has_them(self):
        """An older labhand refuses `--system`: its pane would have no server at all."""
        plain = ["-I", "-m", "labhand.desktop"]
        self.assertEqual(servers(self.argv(2))[NAME]["args"], plain)
        register(self.cdir, make_labhand(Path(self.tmp.name) / "new", system=True))
        self.assertEqual(servers(self.argv(2))[NAME]["args"], plain + ["--system"])

    def test_pane_starts_without_it(self):
        register(self.cdir, "")
        self.assertNotIn("--mcp-config", self.argv(2))


if __name__ == "__main__":
    unittest.main()
