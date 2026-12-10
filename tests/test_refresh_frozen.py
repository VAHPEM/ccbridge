# -*- coding: utf-8 -*-
"""C2: `ccbridge refresh-frozen [--dry-run] [--source DIR]` copies <source>/beacon/ and <source>/labhand/ into
beacon_home (rsync -a --exclude __pycache__, no --delete) and writes <beacon_home>/FROZEN.json; refused inside a
worker and while any ccbridge job is live (starting included); holds resources.lock() (the lock every job start
holds until its meta is written) from the check through the copy. Scratch dirs only, never ~/beacon-frozen."""
import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ccbridge import ROOT, Base  # noqa: E402

from ccbridge import cli_frozen, jobs  # noqa: E402
DETACH = [sys.executable, "-S", os.path.join(os.path.dirname(os.path.abspath(__file__)), "detach.py")]  # P12


def git(*args, cwd):
    return subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.invalid", *args], cwd=str(cwd),
                          capture_output=True, text=True, check=True).stdout


class FrozenBase(Base):
    def setUp(self):
        super().setUp()
        self.src = self.tmp / "labhand"
        for part, f in (("beacon", "__init__.py"), ("labhand", "mcp_server.py")):
            (self.src / part / "__pycache__").mkdir(parents=True)
            (self.src / part / f).write_text(f"# {part} v2\n")
            (self.src / part / "__pycache__" / "x.cpython-312.pyc").write_text("junk")
        git("init", "-q", "-b", "main", cwd=self.src)
        (self.src / ".gitignore").write_text("__pycache__/\n")
        git("add", "-A", cwd=self.src)
        git("commit", "-q", "-m", "v2", cwd=self.src)
        self.head = git("rev-parse", "HEAD", cwd=self.src).strip()
        self.dst = self.tmp / "frozen"
        (self.dst / "beacon").mkdir(parents=True)
        (self.dst / "beacon" / "__init__.py").write_text("# beacon v1\n")
        (self.dst / "beacon" / "only_in_frozen.py").write_text("kept: no --delete\n")
        os.utime(self.dst / "beacon" / "__init__.py", (time.time() - 3600, time.time() - 3600))   # an older copy
        self.env.update(CCBRIDGE_BEACON_HOME=str(self.dst))
        self.assertNotIn("beacon-frozen", str(self.dst))

    def refresh(self, *more, check=False, extra_env=None):
        return self.cc("refresh-frozen", "--source", str(self.src), *more, check=check, extra_env=extra_env)

    def assert_untouched(self):
        self.assertEqual((self.dst / "beacon" / "__init__.py").read_text(), "# beacon v1\n")
        self.assertFalse((self.dst / "labhand").exists())
        self.assertFalse((self.dst / "FROZEN.json").exists())

    def fake_rsync(self, body):
        d = self.tmp / "bin"
        d.mkdir(exist_ok=True)
        f = d / "rsync"
        f.write_text(f"#!{sys.executable}\n{body}\n")
        f.chmod(0o755)
        return {"PATH": f"{d}{os.pathsep}{os.environ['PATH']}"}


class TestRefreshFrozen(FrozenBase):
    def test_refresh_frozen_copies_and_writes_frozen_json(self):
        p = self.refresh()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual((self.dst / "beacon" / "__init__.py").read_text(), "# beacon v2\n")
        self.assertEqual((self.dst / "labhand" / "mcp_server.py").read_text(), "# labhand v2\n")
        self.assertFalse((self.dst / "beacon" / "__pycache__").exists())          # --exclude __pycache__
        self.assertTrue((self.dst / "beacon" / "only_in_frozen.py").exists())      # no --delete
        rec = json.loads((self.dst / "FROZEN.json").read_text())
        self.assertEqual(rec["source"], os.path.realpath(self.src))
        self.assertEqual(rec["commit"], self.head)
        self.assertIs(rec["dirty"], False)
        self.assertTrue(rec["time"])
        self.assertIn(self.head, p.stdout)                                         # printed
        (self.src / "labhand" / "mcp_server.py").write_text("# labhand v3, uncommitted\n")
        self.refresh(check=True)
        self.assertIs(json.loads((self.dst / "FROZEN.json").read_text())["dirty"], True)
        self.assertIn("(dirty)", cli_frozen.frozen_row({"beacon_home": str(self.dst)}))

    def test_refresh_frozen_dry_run_changes_nothing(self):
        p = self.refresh("--dry-run")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("dry run: would copy", p.stdout)
        self.assertIn("__init__.py", p.stdout)
        self.assertIn("mcp_server.py", p.stdout)
        self.assertNotIn("x.cpython-312.pyc", p.stdout)
        self.assert_untouched()

    def test_refresh_frozen_refused_inside_worker(self):
        p = self.refresh(extra_env={"CLAUDECODE": "1"})
        self.assertEqual(p.returncode, 2, p.stderr)
        self.assertIn("refused", p.stderr)
        self.assertIn("refused", self.refresh("--dry-run", extra_env={"CLAUDECODE": "1"}).stderr)
        self.assert_untouched()

    def test_refresh_frozen_refused_with_live_job(self):
        self.cc("run", "--cwd", str(self.project), "--prompt", "long SLEEP30")
        job = jobs.resolve()
        p = self.refresh()
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn(job.id, p.stderr)
        self.assertIn("Nothing was copied", p.stderr)
        self.assert_untouched()
        self.assertIn("would be refused now", self.refresh("--dry-run").stdout)
        jobs.stop(job, grace_int=2, grace_term=2)
        self.assertEqual(self.refresh().returncode, 0)

    def test_refresh_frozen_refused_with_starting_job(self):
        # a start that wrote its meta (under the lock) before refresh-frozen took the lock: still starting
        job = jobs.new_job("starting", "beacon", cwd=str(self.project), starter_pid=os.getpid())
        self.assertEqual(job.status(), "starting")
        p = self.refresh()
        self.assertEqual(p.returncode, 2, p.stderr)
        self.assertIn(job.id, p.stderr)
        self.assert_untouched()

    def test_refresh_frozen_waits_for_a_start_holding_the_lock(self):
        release = self.tmp / "release"
        holder = subprocess.Popen([sys.executable, "-c", (
            "import os, sys, time\nfrom ccbridge import resources\n"
            "with resources.lock():\n    print('held', flush=True)\n"
            f"    while not os.path.exists({str(release)!r}): time.sleep(0.05)\n")],
            env=dict(self.env), stdout=subprocess.PIPE, text=True, cwd=str(ROOT))
        self.assertEqual(holder.stdout.readline().strip(), "held")
        r = subprocess.Popen([*DETACH, sys.executable, "-m", "ccbridge", "refresh-frozen", "--source", str(self.src)],
                             env=dict(self.env), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                             cwd=str(self.tmp))
        time.sleep(1.0)
        self.assertIsNone(r.poll())                  # blocked on the flock: no copy while a start holds it
        self.assert_untouched()
        release.write_text("")
        out, err = r.communicate(timeout=60)
        holder.wait(timeout=10)
        self.assertEqual(r.returncode, 0, out + err)
        self.assertTrue((self.dst / "FROZEN.json").exists())

    def test_refresh_frozen_holds_the_lock_during_the_copy(self):
        seen = self.tmp / "seen"
        env = self.fake_rsync(
            "import fcntl, os, sys\n"
            "fd = os.open(os.path.join(os.environ['CCBRIDGE_HOME'], 'resources.lock'), os.O_RDWR)\n"
            "try:\n    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB); state = 'free'\n"
            "except BlockingIOError:\n    state = 'held'\n"
            f"open({str(seen)!r}, 'a').write(state + '\\n')\n"
            "os.execv('/usr/bin/rsync', ['rsync'] + sys.argv[1:])")
        p = self.refresh(extra_env=env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        states = seen.read_text().split()      # beacon/ and labhand/ (and rsync's own server child) all under it
        self.assertGreaterEqual(len(states), 2)
        self.assertEqual(set(states), {"held"})
        self.assertTrue((self.dst / "FROZEN.json").exists())

    def test_refresh_frozen_rsync_failure_exit_1_no_frozen_json(self):
        p = self.refresh(extra_env=self.fake_rsync("import sys\nprint('disk full', file=sys.stderr)\nsys.exit(23)"))
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("rsync beacon/ exited 23: disk full", p.stderr)
        self.assertFalse((self.dst / "FROZEN.json").exists())
        # the lock was released on the failure path: a second run is not blocked
        self.assertEqual(self.refresh().returncode, 0)

    def test_refresh_frozen_bad_source_and_overlap_are_usage_errors(self):
        p = self.cc("refresh-frozen", "--source", str(self.tmp / "nope"), check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn("has no beacon/, labhand/", p.stderr)
        p = self.cc("refresh-frozen", "--source", str(self.src), check=False,
                    extra_env={"CCBRIDGE_BEACON_HOME": str(self.src / "beacon")})
        self.assertEqual(p.returncode, 2)
        self.assertIn("overlap", p.stderr)

    def test_refresh_frozen_source_from_config_and_doctor_row(self):
        self.cc("config", f"frozen_source={self.src}")
        self.assertEqual(self.cc("refresh-frozen", check=False).returncode, 0)
        self.assertIn(self.head[:10], cli_frozen.frozen_row({"beacon_home": str(self.dst)}))
        self.assertIn("never refreshed", cli_frozen.frozen_row({"beacon_home": str(self.tmp)}))


if __name__ == "__main__":
    unittest.main()
