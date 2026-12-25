"""deploy/products/watch/nightly.sh against a fake kubectl and systemctl, in throw-away folders."""
import fcntl
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

from ccbridge import machine_local, webmachine  # noqa: E402

WATCH = os.path.join(HERE, "deploy", "products", "watch")

KUBECTL = r"""#!/bin/sh
case "$*" in
  *"get secret"*) printf 'data: {}\n' ;;
  *pg_dump*) [ -z "${FAKE_FAIL:-}" ] || exit 7
    if [ -n "${FAKE_SLOW:-}" ]; then mkdir "$FAKE/busy" || exit 9; sleep 1; rmdir "$FAKE/busy"; fi
    echo dump ;;
  *"cat /var/lib/clickhouse/backups/now.zip"*) echo zip ;;
  *"create -f -"*) cat >/dev/null ;;
  *"rclone copy s3:langfuse /tmp/o"*) echo tar ;;
esac
"""
SYSTEMCTL = r"""#!/bin/sh
echo "$*" >> "$FAKE/calls"
case "$*" in
  *"is-failed"*) [ -n "${FAKE_UNIT_FAILED:-}" ] ;;
  *"show "*NextElapse*) echo "Sat 2026-12-26 02:40:00 UTC" ;;
esac
"""


def age(path, seconds):
    then = time.time() - seconds
    os.utime(path, (then, then))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="nightly-test-")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.fake = os.path.join(self.tmp, "fake")
        self.folder = os.path.join(self.tmp, "back up $x %h")
        self.data = os.path.join(self.tmp, "data")
        self.units = os.path.join(self.tmp, "config", "systemd", "user")
        os.makedirs(self.fake)
        for name, text in (("kubectl", KUBECTL), ("systemctl", SYSTEMCTL), ("loginctl", "#!/bin/sh\necho yes\n")):
            path = os.path.join(self.fake, name)
            with open(path, "w") as f:
                f.write(text)
            os.chmod(path, 0o755)

    def run_script(self, *args, script=None, **env):
        full = {"PATH": self.fake + ":/usr/bin:/bin", "FAKE": self.fake, "HOME": self.tmp, "TMPDIR": self.tmp,
                "XDG_DATA_HOME": self.data, "XDG_CONFIG_HOME": os.path.join(self.tmp, "config")}
        full.update(env)
        return subprocess.run(["sh", script or os.path.join(WATCH, "nightly.sh")] + list(args), env=full,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=60)

    def old_backup(self, name, sums=True, seconds=0):
        path = os.path.join(self.folder, name)
        os.makedirs(path)
        if sums:
            open(os.path.join(path, "SHA256SUMS"), "w").close()
            age(os.path.join(path, "SHA256SUMS"), seconds)
        return path


class Backup(Base):
    def fill(self):
        """16 old whole backups, two .part (old, new) and things that are not ours."""
        for day in range(1, 17):
            self.old_backup("202001%02d-024000" % day)
        age(self.old_backup("20190101-024000.part", sums=False), 90000)
        self.old_backup("20190102-024000.part", sums=False)
        age(self.old_backup("20180101-024000", sums=False), 90000)         # not whole: no SHA256SUMS
        age(self.old_backup("keep-me.part", sums=False), 90000)
        self.old_backup("20170101-024000-by-hand")
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(outside)
        open(os.path.join(outside, "SHA256SUMS"), "w").close()
        os.symlink(outside, os.path.join(self.folder, "20160101-024000"))
        open(os.path.join(self.folder, "notes.txt"), "w").close()

    def test_watch_nightly_keeps_the_newest_14_and_only_removes_its_own(self):
        self.fill()
        before = set(os.listdir(self.folder))
        r = self.run_script(self.folder)
        self.assertEqual(r.returncode, 0, r.stdout)
        after = set(os.listdir(self.folder))
        made = after - before
        self.assertEqual(len(made), 1, r.stdout)
        self.assertEqual(before - after, {"20200101-024000", "20200102-024000", "20200103-024000",
                                          "20190101-024000.part"})
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "outside", "SHA256SUMS")))
        for path in (self.folder, os.path.join(self.folder, made.pop())):
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o700, path)

    def test_watch_nightly_failed_backup_deletes_nothing(self):
        self.fill()
        before = set(os.listdir(self.folder))
        r = self.run_script(self.folder, FAKE_FAIL="1")
        self.assertEqual(r.returncode, 7, r.stdout)
        self.assertLessEqual(before, set(os.listdir(self.folder)))
        self.assertEqual([n for n in set(os.listdir(self.folder)) - before if not n.endswith(".part")], [])

    @unittest.skipUnless(shutil.which("flock"), "no flock")
    def test_watch_nightly_two_runs_do_not_overlap(self):
        by_hand = os.path.join(WATCH, "backup.sh")
        with ThreadPoolExecutor(2) as pool:                # FAKE_SLOW: the fake fails if two dump at once
            a = pool.submit(self.run_script, self.folder, FAKE_SLOW="1")
            b = pool.submit(self.run_script, os.path.join(self.tmp, "other"), script=by_hand, FAKE_SLOW="1")
        for r in (a.result(), b.result()):
            self.assertEqual(r.returncode, 0, r.stdout)
        for day in range(1, 15):                           # one more than is kept
            self.old_backup("202001%02d-024000" % day)
        before = set(os.listdir(self.folder))
        held = os.open(self.tmp, os.O_RDONLY)              # the lock is on HOME
        self.addCleanup(os.close, held)
        fcntl.flock(held, fcntl.LOCK_EX)
        for script in (None, by_hand):
            r = self.run_script(self.folder, script=script, WATCH_BACKUP_LOCK_WAIT="0")
            self.assertEqual(r.returncode, 75, r.stdout)
            self.assertEqual(set(os.listdir(self.folder)), before)

    def test_watch_nightly_wrong_arguments(self):
        for args in (["relative"], ["--nope"], ["/a", "/b"], ["--status", "x"]):
            self.assertEqual(self.run_script(*args).returncode, 2, args)


@unittest.skipUnless(sys.platform.startswith("linux"), "systemd and GNU stat")
class Timer(Base):
    def test_watch_nightly_install_runs_a_copy_and_uninstall_leaves_the_backups(self):
        r = self.run_script("--install", self.folder)
        self.assertEqual(r.returncode, 0, r.stdout)
        copy = os.path.join(self.data, "watch-backup")
        self.assertEqual(sorted(os.listdir(copy)), ["backup.sh", "folder", "nightly.sh", "objects.sh", "versions.env"])
        for path in (copy, self.folder):
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o700, path)
        with open(os.path.join(self.units, "watch-backup.service")) as f:
            service = f.read()
        escaped = self.folder.replace("%", "%%").replace("$", "$$")
        self.assertIn('ExecStart=/bin/sh "%s/nightly.sh" "%s"\n' % (copy, escaped), service)
        self.assertNotIn(HERE, service)
        with open(os.path.join(self.units, "watch-backup.timer")) as f:
            timer = f.read()
        self.assertIn("OnCalendar=*-*-* 02:40:00\nPersistent=true\n", timer)
        r = self.run_script(self.folder, script=os.path.join(copy, "nightly.sh"))
        self.assertEqual(r.returncode, 0, r.stdout)
        r = self.run_script("--status")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("next backup: Sat 2026-12-26 02:40:00", r.stdout)
        self.assertIn("0 hours old (1 kept)", r.stdout)
        r = self.run_script("--uninstall")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertFalse(os.path.exists(copy))
        self.assertEqual(os.listdir(self.units), [])
        self.assertEqual(len(os.listdir(self.folder)), 1)

    def test_watch_nightly_install_again_keeps_since_when(self):
        mark = os.path.join(self.data, "watch-backup", "folder")
        self.assertEqual(self.run_script("--install", self.folder).returncode, 0)
        age(mark, 40 * 3600)
        then = os.stat(mark).st_mtime
        self.assertEqual(self.run_script("--install", self.folder).returncode, 0)
        self.assertEqual(os.stat(mark).st_mtime, then)
        other = os.path.join(self.tmp, "other")
        self.assertEqual(self.run_script("--install", other).returncode, 0)
        with open(mark) as f:
            self.assertEqual(f.read(), other + "\n")
        self.assertGreater(os.stat(mark).st_mtime, then + 3600)

    def test_watch_nightly_status_says_failed_old_and_none(self):
        self.assertEqual(self.run_script("--install", self.folder).returncode, 0)
        r = self.run_script("--status")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("last backup: none", r.stdout)
        self.old_backup("20200101-024000", seconds=40 * 3600)
        r = self.run_script("--status", FAKE_UNIT_FAILED="1")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("FAILED", r.stdout)
        self.assertIn("OLDER than 36 hours", r.stdout)


class Board(Base):
    def found(self):
        with mock.patch.dict(os.environ, {"XDG_DATA_HOME": self.data}):
            return machine_local.watch_backup()

    def test_watch_nightly_board_reads_the_newest_whole_folder(self):
        self.assertIsNone(self.found())
        os.makedirs(os.path.join(self.data, "watch-backup"))
        with open(os.path.join(self.data, "watch-backup", "folder"), "w") as f:
            f.write(self.folder + "\n")
        self.assertIsNone(self.found()[0])
        self.old_backup("20200101-024000", seconds=100)
        self.old_backup("20200102-024000.part")
        self.old_backup("20200103-024000", sums=False)
        self.assertAlmostEqual(self.found()[0], time.time() - 100, delta=5)

    def test_watch_nightly_board_row_says_when_it_is_old(self):
        now = time.time()
        ok = webmachine.backup_row(now - 100, {"inactive"}, None, now, False)
        self.assertEqual(webmachine.watch_late(ok, None, now), ok)
        self.assertEqual(webmachine.watch_late(ok, (now - 3600, now), now), ok)
        self.assertEqual(webmachine.watch_late(ok, (None, now - 3600), now), ok)       # just installed
        late = webmachine.watch_late(ok, (now - 37 * 3600, now), now)
        self.assertEqual((late["state"], late["command"]), ("warn", "systemctl --user start watch-backup.service"))
        self.assertIn("watch backup older than 36 hours", late["note"])
        self.assertIn("none yet", webmachine.watch_late(ok, (None, now - 37 * 3600), now)["note"])
        down = webmachine.backup_row(now - 100, {"failed"}, None, now, False)
        late = webmachine.watch_late(down, (now - 37 * 3600, now), now)
        self.assertEqual((late["state"], late["command"]), ("down", down["command"]))


if __name__ == "__main__":
    unittest.main()
