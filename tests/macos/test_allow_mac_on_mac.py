# -*- coding: utf-8 -*-
"""`--allow-mac` where it is allowed, on a Mac: the flag reaches beacon's setup-project, the task holds `mac-desktop`, doctor /
board / task show. What Linux runs too (no flag, a directory wired before): tests/test_allow_mac.py."""
import json
import os
import unittest

import test_allow_mac as shared
from ccbridge import jobs, orch_base, orch_board, resources, tasks
from mac_only import mac_only
from test_allow_mac import MAC, MCP
from test_resources import no_mast


class TestAllowMacFlagMac(shared.MacBase):
    @mac_only("labhand-mac")
    def test_allow_mac_task_new_stores_and_passes_on_start(self):
        t, p = self.task("--allow-mac")
        self.assertIn("Mac access (labhand-mac)", p.stdout)
        self.assertIs(t.data["allow_mac"], True)
        self.assertFalse(t.data["allow_labhand"])
        [argv] = self.setups()
        self.assertIn("--allow-mac", argv)
        self.assertNotIn("--allow-labhand", argv)
        self.assertIn("labhand-mac", self.servers(t.data["workdir"]))    # the fake beacon wired the server
        self.wait_job(t)

    @mac_only("labhand-mac")
    def test_allow_mac_independent_of_allow_labhand(self):
        for more, lab, mac in (((), False, False), (("--allow-labhand",), True, False), (("--allow-mac",), False, True),
                               (("--allow-labhand", "--allow-mac"), True, True)):
            n = len(self.setups())
            t, _ = self.task(*more)
            argv = self.setups()[n]
            self.assertEqual("--allow-labhand" in argv, lab, more)
            self.assertEqual("--allow-mac" in argv, mac, more)
            self.assertEqual((bool(t.data["allow_labhand"]), t.data["allow_mac"]), (lab, mac), more)
            self.assertEqual(t.data["holds"], [MAC] if mac else [], more)
            self.wait_job(t)
        # the step itself, every combination
        base = ["py", "-m", "beacon", "setup-project", "/p", "--python", "py", "--mcp-python", "py"]
        self.assertEqual(orch_base.setup_step("py", "/p", False), base)
        self.assertEqual(orch_base.setup_step("py", "/p", False, False), base)
        self.assertEqual(orch_base.setup_step("py", "/p", True, False), base + ["--allow-labhand"])
        self.assertEqual(orch_base.setup_step("py", "/p", False, True), base + ["--allow-mac"])
        self.assertEqual(orch_base.setup_step("py", "/p", True, True), base + ["--allow-labhand", "--allow-mac"])

    @mac_only("labhand-mac")
    def test_allow_mac_passed_on_continue_after_a_refused_start(self):
        t, p = self.task("--allow-mac", env={"FAKE_BEACON_SETUP_FAIL": "1"}, check=False)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("--allow-mac", self.setups()[0])
        self.assertFalse(t.data.get("wired"))
        self.cc("task", "continue", t.id)                        # the flag comes from task.json, not the command
        self.assertEqual(len(self.setups()), 2)
        self.assertIn("--allow-mac", self.setups()[1])
        self.assertIn("labhand-mac", self.servers(t.data["workdir"]))
        self.wait_job(t)
        self.assertEqual(t.last_job.meta["holds"], [MAC])

    @mac_only("labhand-mac")
    def test_allow_mac_queued_task_gets_the_flag_when_tick_starts_it(self):
        a, _ = self.task("--allow-mac", env={"FAKE_BEACON_WAIT_FILE": self.go("a")})
        self.assertEqual(a.status(), "running")
        b, p = self.task("--allow-mac")
        self.assertEqual(b.status(), "queued")
        self.assertIn(f"waiting for {MAC} (held by {a.id}, job {a.last_job.id})", p.stdout)
        self.assertEqual(len(self.setups()), 1)
        self.release("a")
        self.wait_job(a)
        self.assertIn(f"started queued task {b.id}", self.tick().stdout)
        self.assertIn("--allow-mac", self.setups()[1])
        self.assertIn(os.path.realpath(b.data["workdir"]), [os.path.realpath(x[1]) for x in self.setups()])
        self.wait_job(b)

    @mac_only("labhand-mac")
    def test_allow_mac_prewired_project_warns(self):
        d = self.dir()
        (d / MCP).write_text('{"mcpServers": {"beacon": {}}}')    # wired before the task: setup is skipped
        p = self.cc("task", "new", "--repo", str(d), "--spec", str(self.spec), "--checklist", str(self.ck),
                    "--allow-mac")
        self.assertIn("WARNING: --allow-mac not applied", p.stdout)
        self.assertEqual(self.setups(), [])
        t = tasks.resolve()
        self.wait_job(t)
        (d / MCP).write_text('{"mcpServers": {"beacon": {}, "labhand-mac": {}}}')
        self.assertNotIn("WARNING", self.cc("task", "continue", t.id, check=False).stdout)


class TestAllowMacHold(shared.MacBase):
    @mac_only("labhand-mac")
    def test_allow_mac_well_known_and_implied_hold(self):
        self.assertIn(MAC, resources.WELL_KNOWN)
        self.assertEqual(resources.WELL_KNOWN[MAC], "the Mac's own desktop: mouse, keyboard, screen (labhand-mac tools)")
        t, p = self.task("--allow-mac", "--hold", "kali", env={"FAKE_BEACON_WAIT_FILE": self.go("t")})
        self.assertEqual(t.data["holds"], ["kali", MAC])                # merged with --hold
        self.assertIn(f"holds kali, {MAC}", p.stdout)
        self.assertEqual(t.last_job.meta["holds"], ["kali", MAC])
        self.assertEqual(jobs.holds_now(t.last_job), ["kali", MAC])
        rep = self.cc("resources").stdout
        self.assertIn(f"{MAC}  (the Mac's own desktop", rep)
        self.assertIn(f"held by {t.id}", rep)
        u, _ = self.task("--hold", MAC)                                 # a plain --hold mac-desktop waits too
        self.assertEqual(u.status(), "queued")
        t2, _ = self.task("--allow-mac", "--hold", MAC)                 # no duplicate
        self.assertEqual(t2.data["holds"], [MAC])
        self.release("t")

    @mac_only("labhand-mac")
    def test_allow_mac_hold_clear_keeps_mac_desktop(self):
        t, _ = self.task("--allow-mac", "--hold", "kali")
        self.wait_job(t)
        out = self.cc("task", "hold", t.id, "--clear").stdout
        self.assertIn(f"task {t.id} holds {MAC} (was kali, {MAC})", out)
        self.assertIn(f"{MAC} kept: the task was created with --allow-mac", out)
        self.assertEqual(t.data["holds"], [MAC])
        out = self.cc("task", "hold", t.id, "utm").stdout                # a replacement keeps it as well
        self.assertIn(f"holds {MAC}, utm", out)
        self.assertIn("kept", out)
        self.assertEqual(t.data["holds"], [MAC, "utm"])
        out = self.cc("task", "hold", t.id, MAC, "kali").stdout          # named: nothing to keep, nothing said
        self.assertNotIn("kept", out)
        self.assertEqual(t.data["holds"], ["kali", MAC])
        self.assertIn(f"holds: {MAC} (was kali, {MAC})", t.read("decisions.md"))     # the --clear, as kept
        plain, _ = self.task("--hold", "kali")                          # without --allow-mac: --clear clears
        self.wait_job(plain)
        self.assertNotIn("kept", self.cc("task", "hold", plain.id, "--clear").stdout)
        self.assertEqual(plain.data["holds"], [])


class TestAllowMacBeaconJob(shared.MacBase):
    def beacon_job(self, *more, env=None, check=True):
        return self.cc("beacon", "--cwd", str(self.dir()), "--checklist", str(self.ck), "--no-window", *more,
                       *no_mast(more), extra_env=env, check=check)

    @mac_only("labhand-mac")
    def test_allow_mac_beacon_job_passes_flag_and_holds(self):
        self.beacon_job("--allow-mac", env={"FAKE_BEACON_WAIT_FILE": self.go("j")})
        j = jobs.resolve()
        [argv] = self.setups()
        self.assertIn("--allow-mac", argv)
        self.assertNotIn("--allow-labhand", argv)
        self.assertIs(j.meta["allow_mac"], True)
        self.assertEqual(jobs.holds_now(j), [MAC])
        p = self.beacon_job("--allow-mac", "--allow-labhand", check=False)   # mac-desktop is taken: refused
        self.assertEqual(p.returncode, 2)
        self.assertIn(f"--allow-mac: waiting for {MAC} (held by no task, job {j.id})", p.stderr)
        self.assertEqual(len(self.setups()), 1)
        t, out = self.task("--allow-mac")                                  # a task waits for the single job
        self.assertEqual(t.status(), "queued")
        self.assertIn(f"held by no task, job {j.id}", out.stdout)
        self.beacon_job("--allow-labhand")                                 # no --allow-mac: holds nothing
        k = jobs.resolve()
        self.assertNotIn("--allow-mac", self.setups()[-1])
        self.assertIn("--allow-labhand", self.setups()[-1])
        self.assertEqual(k.meta.get("holds"), None)
        self.release("j")


class TestAllowMacShowMac(shared.MacBase):
    @mac_only("labhand-mac")
    def test_allow_mac_board_and_show_marker(self):
        t, _ = self.task("--allow-mac")
        lab, _ = self.task("--allow-labhand")
        self.wait_job(t)
        self.wait_job(lab)
        board = self.cc("board").stdout
        [line] = [ln for ln in board.splitlines() if ln.strip().startswith(orch_board.named(t.id) + " ")]
        self.assertIn(" · mac · holds mac-desktop", line)
        [line] = [ln for ln in board.splitlines() if ln.strip().startswith(orch_board.named(lab.id) + " ")]
        self.assertNotIn(" · mac", line)
        show = self.cc("task", "show", t.id).stdout
        self.assertIn("access mac: labhand-mac (this Mac's mouse, keyboard, screen)", show)
        self.assertIn(f"holds {MAC}", show)
        show = self.cc("task", "show", lab.id).stdout
        self.assertIn("access labhand (the lab VMs)", show)
        self.assertNotIn("labhand-mac", show.split("SPEC")[0])

    @mac_only("labhand-mac")
    def test_allow_mac_doctor_default_present(self):
        home = self.tmp / "fakehome"
        self.engine(home / ".local/bin/cua-driver")
        rc, line = self.doctor_mac(home=home)
        self.assertTrue(line.startswith("OK   labhand-mac"), line)
        self.assertIn(f"{home}/.local/bin/cua-driver mcp", line)
        self.assertIn("default", line)
        self.assertIn("cua-driver 0.9.1", line)
        rc_missing, _ = self.doctor_mac(home=self.tmp / "emptyhome")
        self.assertEqual(rc, rc_missing)                                # never changes doctor's exit status

    @mac_only("labhand-mac")
    def test_allow_mac_doctor_default_missing(self):
        rc, line = self.doctor_mac(home=self.tmp / "emptyhome")
        self.assertTrue(line.startswith("INFO labhand-mac"), line)
        self.assertIn(f"{self.tmp}/emptyhome/.local/bin/cua-driver", line)
        self.assertIn("not found", line)
        self.assertIn("get no Mac tools", line)

    @mac_only("labhand-mac")
    def test_allow_mac_doctor_default_not_executable(self):
        home = self.tmp / "fakehome"
        self.engine(home / ".local/bin/cua-driver", mode=0o644)
        rc, line = self.doctor_mac(home=home)
        self.assertTrue(line.startswith("INFO labhand-mac"), line)
        self.assertIn("not an executable file", line)
        (home / ".local/bin/cua-driver").unlink()
        (home / ".local/bin/cua-driver").mkdir()                        # a directory is no program either
        _, line = self.doctor_mac(home=home)
        self.assertTrue(line.startswith("INFO labhand-mac"), line)
        self.assertIn("not an executable file", line)
        rc_ok, _ = self.doctor_mac(json.dumps([str(self.engine(self.tmp / "eng"))]))
        self.assertEqual(rc, rc_ok)

    @mac_only("labhand-mac")
    def test_allow_mac_doctor_version_answer(self):
        eng = self.engine(self.tmp / "e" / "eng", body='[ "$1" = --version ] && echo "eng 2.0" || exit 9')
        _, line = self.doctor_mac(json.dumps([str(eng), "serve"]))
        self.assertTrue(line.startswith("OK   labhand-mac"), line)
        self.assertIn(f"{eng} serve ($LABHAND_MAC_MCP_COMMAND) · eng 2.0", line)
        bad = self.engine(self.tmp / "e" / "bad", body="echo oops >&2; exit 3")
        _, line = self.doctor_mac(json.dumps([str(bad), "mcp"]))
        self.assertTrue(line.startswith("OK   labhand-mac"), line)       # exists and is executable
        self.assertIn("--version exited 3 (oops)", line)

    @mac_only("labhand-mac")
    def test_allow_mac_doctor_override_valid(self):
        eng = self.engine(self.tmp / "opt" / "engine")
        rc, line = self.doctor_mac(json.dumps([str(eng), "mcp", "--stdio"]))
        self.assertTrue(line.startswith("OK   labhand-mac"), line)
        self.assertIn(f"{eng} mcp --stdio ($LABHAND_MAC_MCP_COMMAND)", line)
        _, line = self.doctor_mac(json.dumps(["~/bin/eng", "mcp", "~/arg"]), home=self.tmp / "h2")
        self.assertIn(f"{self.tmp}/h2/bin/eng mcp ~/arg", line)        # ~ expanded in the program, args as given
        self.assertIn("not found", line)
        _, line = self.doctor_mac("   ", home=self.tmp / "h3")         # blank counts as unset
        self.assertIn(f"{self.tmp}/h3/.local/bin/cua-driver mcp", line)
        _, line = self.doctor_mac(json.dumps(["no-such-engine-xyz", "mcp"]))
        self.assertTrue(line.startswith("INFO labhand-mac"), line)       # a bare name: a PATH lookup
        self.assertIn("no-such-engine-xyz not found", line)
        _, line = self.doctor_mac(json.dumps(["sh", "-c", "true"]))
        self.assertTrue(line.startswith("OK   labhand-mac"), line)
        self.assertIn("sh -c true ($LABHAND_MAC_MCP_COMMAND)", line)

    @mac_only("labhand-mac")
    def test_allow_mac_doctor_override_malformed(self):
        rcs = set()
        for value in ("not json", '{"a": 1}', "[]", '[""]', '["  "]', "[1, 2]", '["/x", 3]', '"/x/eng"', "null",
                      "[" * 100000):                                    # too deep for json: RecursionError
            rc, line = self.doctor_mac(value)
            rcs.add(rc)
            self.assertTrue(line.startswith("INFO labhand-mac"), (value, line))
            self.assertIn("$LABHAND_MAC_MCP_COMMAND is malformed", line)
        _, ok = self.doctor_mac(json.dumps([str(self.engine(self.tmp / "eng"))]))
        rcs.add(_)
        self.assertEqual(len(rcs), 1, rcs)                              # never changes doctor's exit status

    @mac_only("labhand-mac")
    def test_allow_mac_doctor_override_relative_path(self):
        from ccbridge import cli_admin
        from unittest import mock
        eng = self.engine(self.tmp / "rel" / "eng")                    # doctor runs in self.tmp (cc's cwd)
        _, line = self.doctor_mac(json.dumps(["./rel/eng", "mcp"]))
        self.assertTrue(line.startswith("OK   labhand-mac"), line)
        # made absolute against doctor's cwd (getcwd may name /tmp by its real path /private/tmp)
        self.assertTrue(any(f"{d}/rel/eng mcp ($LABHAND" in line for d in (self.tmp, os.path.realpath(self.tmp))), line)
        self.assertNotIn("./rel", line)
        with mock.patch.dict(os.environ, {"LABHAND_MAC_MCP_COMMAND": json.dumps(["a/../b/eng", "x"])}):
            argv, bad = cli_admin.mac_command()
        self.assertIsNone(bad)
        self.assertEqual(argv, [os.path.join(os.getcwd(), "b", "eng"), "x"])
        self.assertTrue(eng.exists())


class TestAllowMacPrewiredMac(shared.MacBase):
    @mac_only("labhand-mac")
    def test_allow_mac_prewired_after_bare_job_refused(self):
        d = self.dir()
        self.cc("beacon", "--cwd", str(d), "--checklist", str(self.ck), "--no-window", "--allow-mac")
        self.cc("wait", jobs.resolve().id, "--timeout", "120", "--interval", "0.1", check=False)
        self.assertIn("labhand-mac", self.servers(d))              # a bare job is never torn down
        t, p = self.new_task(d)
        self.assert_refused(t, p, d)
        self.assertEqual(len(self.setups()), 1)

    @mac_only("labhand-mac")
    def test_allow_mac_prewired_with_flag_starts(self):
        d = self.dir()
        (d / MCP).write_text(self.MAC_WIRED)
        t, p = self.new_task(d, "--allow-mac")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn("WARNING", p.stdout)
        self.assertEqual(tasks.resolve(t.id).data["holds"], [MAC])
        self.wait_job(t)

    @mac_only("labhand-mac")
    def test_allow_mac_prewired_single_jobs_refused(self):
        d = self.dir()
        (d / MCP).write_text(self.MAC_WIRED)
        n = len(jobs.all_jobs())
        p = self.cc("beacon", "--cwd", str(d), "--checklist", str(self.ck), "--no-window", "--no-setup", check=False)
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("names the labhand-mac server", p.stderr)
        p = self.cc("run", "--cwd", str(d), "--prompt", "x", "--no-window", check=False)
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("names the labhand-mac server", p.stderr)
        self.assertEqual(len(jobs.all_jobs()), n)                  # refused before any job exists
        # with the flag, the bare beacon job starts (and holds mac-desktop)
        self.cc("beacon", "--cwd", str(d), "--checklist", str(self.ck), "--no-window", "--no-setup", "--allow-mac")
        j = jobs.resolve()
        self.assertEqual(j.meta["holds"], [MAC])
        self.cc("wait", j.id, "--timeout", "120", "--interval", "0.1", check=False)
        # a bare beacon job WITH setup on a directory whose setup keeps labhand-mac: refused after the setup
        e = self.dir()
        (e / MCP).write_text('{"mcpServers": {"labhand-mac": {}}}')
        p = self.cc("beacon", "--cwd", str(e), "--checklist", str(self.ck), "--no-window",
                    extra_env={"FAKE_SETUP_KEEP_MAC": "1"}, check=False)
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("names the labhand-mac server", p.stderr)
        self.assertEqual(jobs.resolve().status(), "failed")
        # resume of a claude job whose directory got labhand-mac since
        f = self.dir()
        self.cc_done("run", "--cwd", str(f), "--prompt", "x", "--no-window")
        parent = jobs.resolve()
        (f / MCP).write_text(self.MAC_WIRED)
        p = self.cc("resume", parent.id, "--prompt", "again", "--no-window", check=False)
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("names the labhand-mac server", p.stderr)
