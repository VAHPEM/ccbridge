# -*- coding: utf-8 -*-
"""ccbridge on Linux with real processes (`tests/run_linux.sh tests -k linux_real`): real kill tags and parents from
/proc, a real job runner, a real pane host. Skipped off Linux. The rules themselves, on faked tables:
tests/test_linux_port.py, tests/test_linux_background_top.py, tests/test_linux_sweep_spares.py."""
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import unquote_to_bytes

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from term_helpers import PATH, ROOT, TermBase, key_of, sh, wait_until  # noqa: E402
from test_ccbridge import Base  # noqa: E402
from test_repo_forget import ForgetBase  # noqa: E402

from ccbridge import jobs, procenv, proctree, stopall_bg, termdelete, termforget, termsess  # noqa: E402

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="needs a Linux kernel")
LIMIT = 60

# What a process is to ccbridge, as one JSON line appended to argv[2]: may it run the orchestrator's commands, and who
# is it (argv[3]: a name it claims). Without HOME, ccbridge's home would be the user's real one (the password file's).
PROBE = r"""
import json, os, sys
os.environ.setdefault("HOME", os.path.dirname(sys.argv[2]))
sys.path.insert(0, sys.argv[1])
from ccbridge import orch_base, orch_ident
try:
    orch_base.refuse_inside_worker(); said = "allowed"
except orch_base.OrchestratorError:
    said = "refused"
if len(sys.argv) > 3:
    orch_ident.set_as(sys.argv[3])
me = orch_ident.whoami()
with open(sys.argv[2], "a") as fh:
    fh.write(json.dumps([said, me[0], me[2]]) + "\n")
"""


def stat_fields(pid):
    """/proc/<pid>/stat after the name: [state, ppid, pgrp, session, ...]."""
    return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()


def running(pid):
    try:
        return stat_fields(pid)[0] != "Z"
    except (FileNotFoundError, ProcessLookupError):
        return False


def started(pid, program):
    """Wait until `pid` runs `program` (the path it was started with), no longer: from here on its environment is its
    own, or empty for a moment yet. `Popen` can return earlier (vfork): until then the child is its parent's program,
    with the parent's environment. An emulator (linux/amd64 on ARM) is the `exe` of all its programs: there the command
    line tells. -> pid"""
    name, end = os.fsencode(program) + b"\0", time.monotonic() + LIMIT
    while True:
        try:
            if os.path.samefile(f"/proc/{pid}/exe", program):
                return pid
            if Path(f"/proc/{pid}/cmdline").read_bytes().startswith(name):
                return pid
        except OSError:
            pass
        if time.monotonic() > end:
            raise AssertionError(f"pid {pid} never ran {program}")


def probe_file(tmp):
    f = tmp / "probe.py"
    f.write_text(PROBE)
    return f


def orphan(env, cwd="/"):
    """The pid of a `sleep` in a session and process group of its own whose parent has ended."""
    code = ("import subprocess; p = subprocess.Popen(['/bin/sleep', '600'], start_new_session=True, stdin=-3,"
            " stdout=-3, stderr=-3); print(p.pid)")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, cwd=cwd, timeout=LIMIT,
                       check=True)
    return started(int(r.stdout), "/bin/sleep")


def kill(*pids):
    for pid in pids:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


class TestJob(Base):
    def start(self, prompt, **env):
        self.cc("run", "--cwd", str(self.project), "--prompt", prompt, extra_env=env)
        return jobs.resolve()

    def test_linux_real_job_stop_kills_a_tagged_helper_outside_its_group(self):
        self.start("long SLEEP60")
        self.assertTrue(wait_until(lambda: jobs.resolve().child_pid, LIMIT))
        job = jobs.resolve()
        bare = {"PATH": PATH}
        helper = orphan(proctree.tagged_env(bare, job.meta["kill_tag"]))
        other = orphan(proctree.tagged_env(bare, proctree.new_tag()))
        self.addCleanup(kill, helper, other)
        groups = {stat_fields(p)[2] for p in (job.child_pid, job.runner_pid)}
        self.assertNotIn(stat_fields(helper)[2], groups)
        self.cc("stop", job.id)
        self.assertTrue(wait_until(lambda: not running(helper), LIMIT))
        self.assertTrue(running(other), "another job's process")
        self.assertIn(f"killed pid {helper} ", job.p("runner.log").read_text())

    def test_linux_real_process_inside_a_job_is_a_worker(self):
        out, probe = self.tmp / "said.jsonl", probe_file(self.tmp)
        run = [sys.executable, str(probe), str(ROOT), str(out)]
        fake = self.tmp / "claude-probe"         # the job's claude: a child as it is, one without environment
        fake.write_text(f"#!{sys.executable}\nimport os, subprocess, sys\nrun = {run!r}\n"
                        "subprocess.run(run)\nsubprocess.run(['/usr/bin/env', '-i'] + run + ['app:probe'])\n"
                        f"os.execv({str(self.fake)!r}, [{str(self.fake)!r}] + sys.argv[1:])\n")
        fake.chmod(0o755)
        job = self.start("quick", CCBRIDGE_CLAUDE=str(fake))
        self.assertTrue(wait_until(lambda: job.status() not in jobs.ACTIVE, LIMIT))
        said = [json.loads(x) for x in out.read_text().splitlines()]
        self.assertEqual([x[0] for x in said], ["refused", "refused"])
        self.assertEqual([x[1] for x in said], ["unknown", "unknown"])
        self.assertEqual(said[1][2], "worker", "the name it claims is not taken")


class TestPane(TermBase):
    def test_linux_real_pane_shell_passes_and_has_its_identity(self):
        out, probe = self.tmp / "said.jsonl", probe_file(self.tmp)
        argv = f"'{sys.executable}' '{probe}' '{ROOT}' '{out}'"
        tag = f"{proctree.TAG_VAR}={proctree.new_tag()}"
        go = self.tmp / "go"
        # the shell, once its host's state is there; then a process of a job started from this pane
        cmd = sh(f"export CCBRIDGE_HOME='{self.home}'; until [ -e '{go}' ]; do sleep 0.1; done; {argv}; {tag} {argv}; "
                 "exec /bin/cat")
        termsess.start(key_of(self.repo), str(self.repo), 1, command=cmd)
        go.touch()
        self.assertTrue(wait_until(lambda: out.exists() and len(out.read_text().splitlines()) == 2, LIMIT))
        said = [json.loads(x) for x in out.read_text().splitlines()]
        self.assertEqual(said[0], ["allowed", "repo/p1", "pane"])
        self.assertEqual(said[1][:2], ["refused", "unknown"])

    def lost_host(self):
        """A pane whose host was killed without recording its end; its command ignores the hang-up. -> (dir, state)"""
        ready = self.tmp / "ready"
        termsess.start("k", str(self.repo), 0,
                       command=sh(f"trap '' HUP; touch '{ready}'; while :; do sleep 1; done"))
        self.assertTrue(wait_until(ready.exists, LIMIT))
        d = termsess.pane_dir("k", 0)
        st = termsess.read_state(d)
        self.addCleanup(kill, st["child_pid"])
        kill(st["host_pid"])
        self.assertTrue(wait_until(lambda: not running(st["host_pid"]), LIMIT))
        self.assertEqual(termsess.read_state(d)["state"], "running", "nobody recorded the end")
        self.assertTrue(running(st["child_pid"]))
        return d, st

    def starts_again(self, d, old):
        self.assertEqual(termsess.start("k", str(self.repo), 0), "running")
        new = termsess.read_state(d)
        self.assertNotEqual(new["child_pid"], old["child_pid"])
        self.assertTrue(running(new["host_pid"]))
        self.assertTrue(wait_until(lambda: not running(old["child_pid"]), LIMIT), "what the dead host left")

    def test_linux_real_pane_with_a_killed_host_starts_again(self):
        d, st = self.lost_host()
        self.assertIs(termsess.host_alive(st, d), False)
        self.starts_again(d, st)

    def test_linux_real_pane_whose_old_host_number_is_now_a_thread_starts_again(self):
        d, st = self.lost_host()
        tid, up, stop = [], threading.Event(), threading.Event()

        def run():
            tid.append(threading.get_native_id())
            up.set()
            stop.wait(LIMIT)
        th = threading.Thread(target=run)
        th.start()
        self.addCleanup(lambda: (stop.set(), th.join()))
        self.assertTrue(up.wait(LIMIT))
        os.kill(tid[0], 0)                                   # the trap: the kernel answers for a thread
        st["host_pid"] = tid[0]
        (d / "state.json").write_text(json.dumps(st))
        self.assertFalse(jobs.pid_alive(tid[0]))
        self.assertIs(termsess.host_alive(st, d), False)
        self.starts_again(d, st)


PYTEST_DIR = str(Path(pytest.__file__).resolve().parents[1])     # may be the user's own site, which another HOME hides


class TestSuite(unittest.TestCase):
    def test_linux_real_start_of_the_suite_leaves_the_users_home_alone(self):
        with tempfile.TemporaryDirectory() as home:
            env = {k: v for k, v in os.environ.items() if not k.startswith("CCBRIDGE_")}
            p = subprocess.run([sys.executable, "-c", "import conftest"], cwd=str(ROOT / "tests"), timeout=LIMIT,
                               env=dict(env, HOME=home, PYTHONPATH=os.pathsep.join((str(ROOT), PYTEST_DIR))),
                               capture_output=True, text=True)
            self.assertEqual((p.returncode, p.stderr), (0, ""))
            self.assertEqual(os.listdir(home), [])

    def test_linux_real_tests_without_a_home_of_their_own_leave_the_users_home_alone(self):
        """A `ps` records the boot in ~/.ccbridge, a delete moves the repo's history to ~/.local/share/Trash."""
        with tempfile.TemporaryDirectory() as home:
            env = {k: v for k, v in os.environ.items() if not k.startswith(("CCBRIDGE_", "XDG_", "PYTEST_"))}
            p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                                "tests/test_linux_port.py", "tests/test_linux_real.py", "tests/test_termalias_times.py", "-k",
                                "TestRealLinux or TestKernel or TestJob or reuse_deleted_repo_keeps"], cwd=str(ROOT),
                               timeout=4 * LIMIT, env=dict(env, HOME=home, PYTHONPATH=PYTEST_DIR), capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stdout[-3000:] + p.stderr[-1000:])
            self.assertEqual(os.listdir(home), [])


class TestKernel(unittest.TestCase):
    def child(self, code, *args, env=None):
        """A python child that has run `code` and now sleeps."""
        p = subprocess.Popen([sys.executable, "-c", code + "; import time; print('done', flush=True); time.sleep(600)",
                              *args], stdout=subprocess.PIPE, env=env)
        self.addCleanup(lambda: (p.kill(), p.wait(), p.stdout.close()))
        self.assertEqual(p.stdout.readline(), b"done\n")
        return p

    def test_linux_real_lstart_is_btime_plus_start_ticks(self):
        kids = []
        self.addCleanup(lambda: [(p.kill(), p.wait()) for p in kids])
        for _ in range(8):                                   # starts spread over a second: rounding shows
            kids.append(subprocess.Popen(["/bin/sleep", "600"]))
            time.sleep(0.13)
        for _ in range(5):
            lines = Path("/proc/stat").read_text().splitlines()
            btime = int(next(x for x in lines if x.startswith("btime")).split()[1])
            rows = proctree._ps(proctree.PS_NOENV)
            for p in kids:
                want = btime + int(stat_fields(p.pid)[19]) // os.sysconf("SC_CLK_TCK")
                got = time.mktime(time.strptime(rows[p.pid][2], "%a %b %d %H:%M:%S %Y"))
                self.assertEqual(got, want)
            time.sleep(0.3)

    def test_linux_real_orphan_is_adopted_and_found_by_stop_all(self):
        tagged = orphan(proctree.tagged_env({"PATH": PATH}, proctree.new_tag()))
        bare = orphan({"PATH": PATH})
        self.addCleanup(kill, tagged, bare)
        plain = proctree._ps(proctree.PS_NOENV)
        adopt = procenv.adopters(plain)
        self.assertIn(plain[tagged][0], adopt, "its new parent")
        with mock.patch.object(stopall_bg, "osl", stopall_bg.OS()):          # conftest's stand-in sees nothing
            found = {x["pid"]: x for x in stopall_bg.find_procs(proctree._ps(proctree.PS_CMD), plain)}
        self.assertIn(tagged, found)
        self.assertNotIn(bare, found)
        self.assertFalse(adopt & set(found))
        self.assertEqual((found[tagged]["argv"], found[tagged]["cwd"]), (["/bin/sleep", "600"], "/"))

    def test_linux_real_overwritten_environment_gives_no_tag(self):
        """What a program that sets its title can leave in /proc/<pid>/environ: `whole` says "could not read" (never
        killed for its folder), and a tag still in its arguments is none."""
        tag = proctree.new_tag()
        code = ("import ctypes, sys; f = open('/proc/self/stat').read().rpartition(')')[2].split();"
                "a, b = int(f[47]), int(f[48]); ctypes.memset(a, 0, b - a)")       # env_start, env_end
        p = self.child(code, f"{proctree.TAG_VAR}={tag}", env=proctree.tagged_env({"PATH": PATH}, tag))
        self.assertIsNone(procenv.whole(p.pid))
        self.assertEqual(proctree.env_tags(p.pid), frozenset())
        self.assertNotIsInstance(proctree.ps_table(), proctree.Tagless)

    def test_linux_real_linux_mid_exec_no_tag_is_missed(self):
        """At the moment a process becomes its new program the environ file can still be empty."""
        tag = proctree.new_tag()
        env, missed = proctree.tagged_env({"PATH": PATH}, tag), 0
        for i in range(800):
            p = subprocess.Popen(["/bin/sleep", "60"], env=env)
            try:
                started(p.pid, "/bin/sleep")
                got = proctree.env_tags(p.pid) if i % 2 else proctree._var_tags(procenv.whole(p.pid) or ())
                missed += tag not in got
            finally:
                p.kill()
                p.wait()
        self.assertEqual(missed, 0)

    def test_linux_real_linux_mid_exec_really_empty_is_sure(self):
        p = subprocess.Popen(["/bin/sleep", "60"], env={})
        self.addCleanup(lambda: (p.kill(), p.wait()))
        started(p.pid, "/bin/sleep")
        self.assertEqual(procenv.whole(p.pid), [])
        self.assertEqual(procenv.environ(p.pid), [])

    def test_linux_real_hidden_environment_is_could_not_read_not_empty(self):
        p = self.child("import ctypes; ctypes.CDLL(None).prctl(4, 0, 0, 0, 0)")    # PR_SET_DUMPABLE, as ssh-agent does
        with self.assertRaises(PermissionError):
            Path(f"/proc/{p.pid}/environ").read_bytes()
        self.assertIsNone(procenv.whole(p.pid))
        self.assertEqual(procenv.environ(p.pid), [])
        self.assertNotIsInstance(proctree.ps_table(), proctree.Tagless, "one such process must not stop every look")


class TestTrash(ForgetBase):
    """A folder whose name is not UTF-8 (a disk of an old system, an unpacked archive): only Linux can have one."""

    def setUp(self):
        super().setUp()
        self.folder = os.path.join(os.path.realpath(str(self.t)), "w", os.fsdecode(b"caf\xe9 1"))
        self.name = os.path.basename(self.folder)

    def restore(self, dest):
        """By the info file alone, as a file manager does."""
        info = Path(dest).parent.parent / "info" / (os.path.basename(dest) + ".trashinfo")
        line = next(x for x in info.read_text(encoding="ascii").splitlines() if x.startswith("Path="))
        back = unquote_to_bytes(line[5:])
        os.rename(dest, back)
        return back

    def test_linux_real_delete_and_restore_a_folder_whose_name_is_not_utf8(self):
        os.makedirs(self.folder)
        (Path(self.folder) / "a.txt").write_text("a")
        self.dossier("t1", repo=self.folder)
        out = termdelete.delete(self.folder, confirm_name=self.name)
        self.assertFalse(os.path.exists(self.folder))
        self.assertEqual(os.path.basename(os.fsencode(out["trashed_to"])), b"caf\xe9 1")
        self.assertIsNone(out["history_error"])
        self.assertEqual(self.restore(out["trashed_to"]), os.fsencode(self.folder))
        self.assertEqual((Path(self.folder) / "a.txt").read_text(), "a")

    def test_linux_real_forget_a_folder_whose_name_is_not_utf8(self):
        self.dossier("t1", repo=self.folder)
        out = termforget.forget(self.folder, confirm_name=self.name)
        self.assertTrue(os.path.isdir(out["trashed_to"]))
        self.assertFalse((self.home / "tasks" / "t1").exists())
        self.assertEqual(json.loads((Path(out["trashed_to"]) / "manifest.json").read_text())["failed"], [])


if __name__ == "__main__":
    unittest.main()
