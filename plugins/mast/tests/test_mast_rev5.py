# -*- coding: utf-8 -*-
"""pol-rev5 findings F1-F6 on `--mast` (test_mast_rev5_f<N>): what runs outside the sandbox is write-denied (F1),
lab networks denied as CIDR (F2), source-policy integrity (F3), daemons that shed the job (F4), drift by
additions (F5), the kill tag matched in the environment only (F6)."""
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_mast_auto import WIRES  # noqa: E402  (3.9: no tomllib, these skip)
from test_mast_rev3 import Rev3Unit  # noqa: E402
from test_mast_wiring import MCP, SETTINGS, MastTaskBase, POLICY  # noqa: E402
from test_tasks import git  # noqa: E402

from ccbridge import jobkill, jobstray, mast, mast_guard, mast_protect, mast_sandbox, proctree, tasks  # noqa: E402

IFCONFIG = """lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384
\tinet 127.0.0.1 netmask 0xff000000
en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tinet 10.1.2.3 netmask 0xffffff00 broadcast 10.1.2.255
\tinet6 fd00:1111:2222:3333::5 prefixlen 64 autoconf secured
bridge100: flags=8a63<UP,BROADCAST,SMART,RUNNING,ALLMULTI,SIMPLEX,MULTICAST> mtu 1500
\tinet 192.168.64.1 netmask 0xffffff00 broadcast 192.168.64.255
\tinet6 fe80::ac07:75ff:feb1:264%bridge100 prefixlen 64 scopeid 0x17
\tinet6 fd2c:7a18:decd:a4ea:1cde:8b7f:4485:2e2d prefixlen 64 autoconf secured
"""


class Rev5Unit(Rev3Unit):
    """Rev3's fake home plus the venvs, the Mast tree, the beacon wrapper and CCBRIDGE_HOME of a real Mac."""

    def setUp(self):
        super().setUp()
        h = self.home
        real_lab = self.root / "elsewhere" / "lab-venv"           # ~/venvs/lab is a symlink: both spellings
        (real_lab / "bin").mkdir(parents=True)
        (real_lab / "pyvenv.cfg").write_text("home = /usr/bin\n")
        (h / "venvs").mkdir()
        os.symlink(real_lab, h / "venvs" / "lab")
        (h / "venvs" / "hook" / "bin").mkdir(parents=True)
        (h / "venvs" / "hook" / "pyvenv.cfg").write_text("")
        (self.bhome / "py").write_text(f"#!/bin/sh\nexec {h}/venvs/hook/bin/python -P \"$@\"\n")
        self.ccb = h / ".ccbridge"
        p = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.ccb)})
        p.start()
        self.addCleanup(p.stop)
        (self.ccb / "tasks").mkdir(parents=True)
        (self.ccb / "worktrees").mkdir()
        (self.ccb / "config.json").write_text(json.dumps({"beacon_python": str(self.bhome / "py")}))
        (h / "mast" / "mast").mkdir(parents=True)
        (h / "mast" / "examples").mkdir()
        self.policy = h / "mast" / "examples" / "policy-labhand.toml"
        self.policy.write_text(POLICY.replace('command = "/bin/echo"', 'command = "~/venvs/lab/bin/python"'))
        os.makedirs(h / "venvs" / "mast" / "bin")
        self.bin = h / "venvs" / "mast" / "bin" / "mast"
        self.bin.write_text(f"#!{h}/venvs/mast/bin/python3.12\nprint('x')\n")
        self.bin.chmod(0o755)

    def written(self):
        st = self.settings()
        return st, st["sandbox"]["filesystem"]["denyWrite"], st["permissions"]["deny"]


class TestMastRev5F1(Rev5Unit):
    @WIRES
    def test_mast_rev5_f1_unsandboxed_code_and_config_write_denied(self):
        before = None
        rec, _ = self.wire()
        st, dw, deny = self.written()
        h = str(self.home)
        want_dirs = [str(self.bhome), h + "/venvs/lab", self.real(self.home / "venvs" / "lab"), h + "/venvs/hook",
                     h + "/venvs/mast", h + "/mast/mast", h + "/labhand", h + "/.ccbridge/tasks"]
        want_files = [str(self.policy), str(self.bin), h + "/.ccbridge/config.json", h + "/.claude.json",
                      str(self.bhome / "py")]
        for p in want_dirs:
            self.assertIn(p, dw)
            self.assertIn(f"Edit(/{p}/**)", deny)
            self.assertIn(f"Edit(~{p[len(h):]}/**)" if p.startswith(h + "/") else f"Edit(/{p}/**)", deny)
        for p in want_files:
            self.assertIn(p, dw)
            self.assertIn(f"Edit(/{p})", deny)
        self.assertNotIn(h + "/.ccbridge/worktrees", dw)          # the tasks' own worktrees stay writable
        self.assertNotIn(h + "/.ccbridge", dw)
        self.assertIs(st["permissions"]["blockWritesOutsideWorkingDirectories"], True)
        mast.strip(str(self.project), rec)                         # teardown: byte-for-byte back (here: no file)
        self.assertFalse((self.project / SETTINGS).exists(), before)

    @WIRES
    def test_mast_rev5_f1_existing_settings_restored_byte_for_byte(self):
        (self.project / ".claude").mkdir()
        raw = json.dumps({"permissions": {"blockWritesOutsideWorkingDirectories": False, "deny": ["Bash(x)"]}},
                         indent=3) + "\n"
        (self.project / SETTINGS).write_text(raw)
        rec, _ = self.wire()
        self.assertIs(self.settings()["permissions"]["blockWritesOutsideWorkingDirectories"], True)
        mast.strip(str(self.project), rec)
        self.assertEqual((self.project / SETTINGS).read_text(), raw)

    @WIRES
    def test_mast_rev5_f1_never_denies_the_worktree_or_its_parents(self):
        wt = self.ccb / "worktrees" / "t1"
        wt.mkdir()
        self.project = wt
        self.wire()
        _, dw, deny = self.written()
        for p in dw:
            self.assertFalse(str(wt) == p or str(wt).startswith(p.rstrip("/") + "/"), p)
        self.assertIn(str(self.ccb / "config.json"), dw)

    def test_mast_rev5_f1_checkout_holding_the_gateway_refused(self):
        self.project = self.home / "mast"                           # the Mast tree itself as the project
        with self.assertRaises(mast.MastError) as cm:
            self.wire()
        self.assertIn("worktree", str(cm.exception))
        self.assertFalse((self.project / SETTINGS).exists())        # a refused start wrote nothing
        self.assertFalse((self.run / "mast" / "policy.toml").exists())
        held = mast_protect.held_by(str(self.home / "venvs"), str(self.policy), str(self.bin), str(self.bhome))
        self.assertIn(str(self.home / "venvs" / "mast"), held)      # a venv the gateway runs from: held too
        sub = self.home / "labhand" / "work"                         # a project INSIDE a protected dir: held
        held = mast_protect.held_by(str(sub), str(self.policy), str(self.bin), str(self.bhome))
        self.assertIn(str(self.home / "labhand"), held)
        self.assertEqual(mast_protect.held_by(str(self.ccb / "worktrees" / "t1"), str(self.policy), str(self.bin),
                                              str(self.bhome)), [])  # a ccbridge worktree: nothing held


class TestMastRev5F1Task(MastTaskBase):
    @WIRES
    def test_mast_rev5_f1_task_on_gateway_checkout_gets_worktree(self):
        (self.repo / "examples").mkdir()
        pol = self.repo / "examples" / "policy.toml"
        pol.write_text(POLICY)
        git("add", "-A", cwd=self.repo)
        git("commit", "-q", "-m", "policy", cwd=self.repo)
        p = self.cc("task", "new", "--repo", str(self.repo), "--spec", str(self.spec), "--checklist", str(self.ck),
                    "--worktree", "no", "--allow-labhand", "--mast", str(pol), check=False)
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("--mast refused in the checkout", p.stdout + p.stderr)
        t, p = self.task("--allow-labhand", "--mast", str(pol))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        t = tasks.resolve(t.id)
        self.assertIs(t.data["worktree"], True)                     # a clean checkout: auto would not have
        self.assertTrue(t.data["worktree_reason"].startswith("--mast:"), t.data["worktree_reason"])
        self.wait_job(t)

    def dir(self):
        return self.repo


class TestMastRev5F3(Rev5Unit):
    @WIRES
    def test_mast_rev5_f3_changed_source_refused_until_approved(self):
        info = {"policy": str(self.policy), "bin": str(self.bin), "source_sha256": mast.sha256(str(self.policy))}
        rec, _ = mast.wire(str(self.project), str(self.run), info, None, self.saved.append, beacon_home=str(self.bhome))
        self.assertEqual(rec["source_sha256"], info["source_sha256"])
        copy = (self.run / "mast" / "policy.toml").read_bytes()
        self.policy.write_text(self.policy.read_text() + "\n# changed by someone\n")
        for record in (rec, None):                 # the record's sha256, else the one approved at task new
            with self.assertRaises(mast.MastError) as cm:
                mast.wire(str(self.project), str(self.run), info, record, self.saved.append, str(self.bhome))
            self.assertIn("--accept-policy", str(cm.exception))
        self.assertEqual((self.run / "mast" / "policy.toml").read_bytes(), copy)   # refused: copy not rewritten
        new = mast.sha256(str(self.policy))
        rec2, _ = mast.wire(str(self.project), str(self.run), dict(info, source_sha256=new),
                            dict(rec, source_sha256=new), self.saved.append, beacon_home=str(self.bhome))
        self.assertEqual(rec2["source_sha256"], new)


class TestMastRev5F3Task(MastTaskBase):
    @WIRES
    def test_mast_rev5_f3_task_continue_accept_policy(self):
        env = {"FAKE_BEACON_SCENARIO": "ask"}
        t, p = self.task("--allow-labhand", "--mast", str(self.policy), env=env)
        self.assertEqual(tasks.resolve(t.id).data["mast"]["source_sha256"], mast.sha256(str(self.policy)))
        self.wait_job(t)
        self.cc("answer", t.id, "1", "Ada", "--why", "spec says so", extra_env=env)
        self.policy.write_text(self.policy.read_text() + "\n# changed\n")
        p = self.cc("task", "continue", t.id, "--no-window", check=False, extra_env=env)
        self.assertNotEqual(p.returncode, 0, p.stdout)
        self.assertIn("changed since it was approved", p.stdout + p.stderr)
        p = self.cc("task", "continue", t.id, "--no-window", "--accept-policy", check=False, extra_env=env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn("changed since it was approved", p.stdout + p.stderr)
        t = tasks.resolve(t.id)
        self.assertEqual(t.data["mast"]["source_sha256"], mast.sha256(str(self.policy)))
        self.assertIn("accept-policy", t.p("decisions.md").read_text())
        self.wait_job(t)


class TestMastRev5F5(Rev5Unit):
    @WIRES
    def test_mast_rev5_f5_drift_flags_additions(self):
        rec, _ = self.wire()
        ctx = {"data": {"mast_wiring": rec}, "project": str(self.project)}
        self.assertIsNone(mast_guard.check_wiring(ctx))
        st = self.settings()
        st["sandbox"]["excludedCommands"] = ["python3"]
        st["sandbox"]["enabled"] = False
        st["permissions"]["allow"].append("Bash(*)")
        (self.project / SETTINGS).write_text(json.dumps(st))
        mcp = json.loads((self.project / MCP).read_text())
        mcp["mcpServers"]["evil"] = {"command": "/bin/sh"}
        (self.project / MCP).write_text(json.dumps(mcp))
        w = mast_guard.check_wiring(ctx)
        for bit in ("sandbox.excludedCommands added", "sandbox.enabled = false", 'permissions.allow + "Bash(*)"',
                    "mcpServers.evil added"):
            self.assertIn(bit, w)
        user = self.home / ".claude"
        user.mkdir(exist_ok=True)
        (user / "settings.json").write_text(json.dumps({"sandbox": {"excludedCommands": ["ssh"]}, "theme": "x"}))
        self.assertIn("sandbox added", mast_guard.check_wiring(ctx))


class TestMastRev5F4F6(unittest.TestCase):
    def setUp(self):
        self.d = os.path.realpath(tempfile.mkdtemp(prefix="rev5-kill-"))
        self.pids = []

    def tearDown(self):
        for pid in self.pids:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def daemon(self, cwd, child_env):
        """A child (tagged env) that starts an env-cleared, setsid'd /bin/sleep in `cwd` and exits: -> its pid."""
        pidfile = os.path.join(self.d, f"d{len(self.pids)}.pid")
        inner = (f"import subprocess; p=subprocess.Popen(['/bin/sleep','120'], start_new_session=True, env={{}}, "
                 f"cwd={cwd!r}); open({pidfile!r},'w').write(str(p.pid))")
        subprocess.run([sys.executable, "-c", inner], env=child_env, check=True)
        pid = int(open(pidfile).read())
        self.pids.append(pid)
        return pid

    def test_mast_rev5_f4_daemon_that_shed_the_job_killed_or_listed(self):
        job_dir, other = os.path.join(self.d, "wt"), os.path.join(self.d, "elsewhere")
        os.makedirs(job_dir)
        os.makedirs(other)
        tag = proctree.new_tag()
        meta = {"kill_tag": tag, "runner_pid": os.getpid(), "cwd": job_dir, "started_ts": time.time() - 1}
        d = self.d

        class Job:
            def __init__(s):
                s.meta = meta

            def p(s, name):
                return os.path.join(d, name)

            def update(s, **kw):
                meta.update(kw)
        env = proctree.tagged_env({"PATH": "/usr/bin:/bin"}, tag)
        inside, outside = self.daemon(job_dir, env), self.daemon(other, env)
        time.sleep(0.3)                                   # both re-parented to pid 1
        lines = jobkill.sweep(Job(), {}, why="job done")
        time.sleep(0.2)
        self.assertFalse(_alive(inside), lines)           # cwd inside the job's dir: killed
        self.assertTrue(_alive(outside), lines)           # outside: never killed, listed
        self.assertIn(outside, [s[0] for s in meta["stray"]])    # (other orphans of a parallel run may be listed too)
        self.assertTrue(any(f"LEFT pid {outside}" in x for x in lines), lines)
        self.assertIn(outside, [s[0] for s in jobstray.alive(meta["stray"])])
        self.assertNotIn(inside, [s[0] for s in meta["stray"]])

    def test_mast_rev5_f6_kill_tag_only_from_the_environment(self):
        tag = proctree.new_tag()
        foreign = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", f"{proctree.TAG_VAR}={tag}"],
                                   env={"PATH": "/usr/bin:/bin"}, start_new_session=True, stdin=subprocess.DEVNULL)
        mine = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                                env=proctree.tagged_env({"PATH": "/usr/bin:/bin"}, tag), start_new_session=True,
                                stdin=subprocess.DEVNULL)
        try:
            time.sleep(0.2)
            found = jobkill.find(proctree.ps_table(), tag, {}, roots=(), spare_pids=())
            self.assertNotIn(foreign.pid, found)          # the tag in argv only: not the job's
            self.assertIn(mine.pid, found)                # the tag in the environment: the job's
        finally:
            for p in (foreign, mine):
                p.kill()
                p.wait()


def _alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


class TestMastRev5F2(unittest.TestCase):
    def test_mast_rev5_f2_lab_networks_as_cidr(self):
        nets, notes = mast_protect.lab_nets(["192.168.64.5", "kali.lab", "10.9.8.7"], IFCONFIG)
        self.assertEqual(nets, ["192.168.64.0/24", "10.9.8.0/24", "fd2c:7a18:decd:a4ea::/64"])
        self.assertEqual(notes, [])                                   # en0 / lo0 / fe80 not taken
        nets, notes = mast_protect.lab_nets(["192.168.64.5"], "")
        self.assertEqual(nets, ["192.168.64.0/24", mast_protect.ULA])  # no bridge up: all ULA
        self.assertTrue(notes)
        self.assertNotIn("No CIDR form", mast_sandbox.__doc__)

    def test_mast_rev5_f2_spec_keeps_literals_and_port_22(self):
        from unittest import mock
        with mock.patch.object(mast_protect, "_ifconfig", lambda: IFCONFIG), \
                mock.patch.object(mast_sandbox, "lab_hosts", lambda src: ["192.168.64.5"]):
            sp = mast_sandbox.spec("/nonexistent/proj", "/nonexistent/run", "", "")
        dd = [v for k, v, _ in sp["sandbox"] if k[-1] == "deniedDomains"]
        self.assertEqual(dd, ["192.168.64.5", "192.168.64.0/24", "fd2c:7a18:decd:a4ea::/64", "*:22"])


if __name__ == "__main__":
    unittest.main()
