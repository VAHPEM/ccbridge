# -*- coding: utf-8 -*-
"""bootinfo: boot time, boot.json, DNS, suite detection, guards G1 (loop_guard) and G2 (memory_ok).

Hermetic: a scratch CCBRIDGE_HOME; `bootinfo._run` and /proc are faked, so no real ps runs for an assertion."""
import os
import socket
import stat
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock


sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ccbridge import bootinfo, jobs  # noqa: E402


def ts(text):
    return time.mktime(time.strptime(text, "%Y-%m-%d %H:%M:%S"))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "ccb"
        self.old_tz = os.environ.get("TZ")
        self.env = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.home), "TZ": "Asia/Ho_Chi_Minh"})
        self.env.start()
        time.tzset()
        bootinfo._cache.update(ts=None, at=None)
        self.out = {}          # argv tuple -> stdout (None = the command failed)
        self.calls = []
        self.proc = Path(self.tmp.name) / "proc"
        self.proc.mkdir()
        p = [mock.patch.object(bootinfo, "_run", self.fake_run),
             mock.patch.object(bootinfo, "PROC", str(self.proc))]
        for x in p:
            x.start()
            self.addCleanup(x.stop)

    def tearDown(self):
        self.env.stop()
        time.tzset()
        bootinfo._cache.update(ts=None, at=None)
        self.tmp.cleanup()

    def fake_run(self, argv, timeout=None):
        self.calls.append(tuple(argv))
        return self.out.get(tuple(argv))

    def set_boot(self, when):
        sec = int(when)
        (self.proc / "stat").write_text(f"btime {sec}\n")
        return float(sec)




class TestBootTs(Base):
    """The value itself (`first_btime`, a stepped clock): tests/test_linux_port.py."""
    def test_bootinfo_boot_ts_cached_60_s(self):
        self.set_boot(1796740710)
        clock, reads, real = [100.0], [], bootinfo.btime
        with mock.patch.object(bootinfo, "_clock", lambda: clock[0]), \
                mock.patch.object(bootinfo, "btime", lambda: reads.append(1) or real()):
            self.assertEqual(bootinfo.boot_ts(), 1796740710)
            for step, n in ((59, 1), (2, 2)):
                clock[0] += step
                bootinfo.boot_ts()
                self.assertEqual(len(reads), n)

    def test_bootinfo_boot_ts_failure_none_and_not_cached(self):
        self.assertIsNone(bootinfo.boot_ts())
        (self.proc / "stat").write_text("garbage")
        self.assertIsNone(bootinfo.boot_ts())
        self.set_boot(1796740710)
        self.assertEqual(bootinfo.boot_ts(), 1796740710)


class TestBootJson(Base):
    def test_bootinfo_read_missing_or_malformed(self):
        self.assertEqual(bootinfo.read(), {})
        self.home.mkdir(parents=True)
        bootinfo.path().write_text("{not json")
        self.assertEqual(bootinfo.read(), {})
        bootinfo.path().write_text("[1, 2]")
        self.assertEqual(bootinfo.read(), {})

    def test_bootinfo_update_round_trip(self):
        d = bootinfo.update(lambda d: d.update(boot_ts=5.0, panes_done=False))
        self.assertEqual(d, {"boot_ts": 5.0, "panes_done": False})
        self.assertEqual(bootinfo.read(), d)
        self.assertEqual(bootinfo.update(lambda d: {"x": 1}), {"x": 1})
        self.assertEqual(bootinfo.read(), {"x": 1})
        self.assertTrue(str(bootinfo.path()).startswith(str(self.home)))

    def test_bootinfo_update_concurrent(self):
        def bump(d):
            n = d.get("n", 0)
            time.sleep(0.002)      # widen the read-modify-write window
            d["n"] = n + 1
        threads = [threading.Thread(target=lambda: [bootinfo.update(bump) for _ in range(5)]) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        self.assertEqual(bootinfo.read()["n"], 40)

    def test_bootinfo_record_boot_keeps_last_five(self):
        for i in range(7):
            bootinfo.record_boot(1000.0 + i * 100, True)
        bootinfo.record_boot(1600.0, False)       # already listed: updated, not added
        boots = bootinfo.read()["boots"]
        self.assertEqual([b["boot_ts"] for b in boots], [1200.0, 1300.0, 1400.0, 1500.0, 1600.0])
        self.assertIs(boots[-1]["clean"], False)


class TestNetAndSuite(Base):
    def test_bootinfo_net_ok_resolves(self):
        with mock.patch.object(socket, "getaddrinfo", return_value=[("x",)]) as g, mock.patch.dict(os.environ):
            os.environ.pop("CCBRIDGE_NET_HOST", None)           # the suite's stand-in for the real name
            self.assertTrue(bootinfo.net_ok())
        self.assertEqual(g.call_args[0], ("api.anthropic.com", 443))

    def test_bootinfo_net_ok_dns_error(self):
        with mock.patch.object(socket, "getaddrinfo", side_effect=socket.gaierror(8, "nodename")):
            self.assertFalse(bootinfo.net_ok())

    def test_bootinfo_net_ok_hang_times_out(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        with mock.patch.object(socket, "getaddrinfo", lambda *a: gate.wait(30)):
            self.assertFalse(bootinfo.net_ok(timeout=0.2))

    def ps(self, text):
        self.out[(bootinfo.PS, "-A", "-o", "command=")] = text

    def test_bootinfo_suite_running_found(self):
        self.ps("/sbin/init\n/usr/bin/python3 -m pytest tests plugins -q\n")
        self.assertIs(bootinfo.suite_running(), True)
        self.ps("python3 /Users/x/ccbridge/tests/run_parallel.py\n")
        self.assertIs(bootinfo.suite_running(), True)
        self.ps("/opt/bin/pytest -q tests/\n")
        self.assertIs(bootinfo.suite_running(), True)

    def test_bootinfo_suite_running_not_found(self):
        self.ps("/sbin/init\npython3 -m pytest -q tests/test_bootinfo.py\nvim tests\n")
        self.assertIs(bootinfo.suite_running(), False)

    def test_bootinfo_suite_running_ps_fails_none(self):
        self.assertIsNone(bootinfo.suite_running())


class TestLoopGuard(Base):
    """G1 (design.md `### Guards`)."""
    def test_loop_guard_boots_10_min_apart(self):
        now = self.set_boot(ts("2026-12-08 21:38:30"))
        bootinfo.record_boot(now - 600, True)
        loop, why = bootinfo.loop_guard({})
        self.assertTrue(loop)
        self.assertIn("10 min", why)

    def test_loop_guard_gap_from_config(self):
        now = self.set_boot(ts("2026-12-08 21:38:30"))
        bootinfo.record_boot(now - 600, True)
        self.assertFalse(bootinfo.loop_guard({"boot_min_gap_min": 5})[0])

    def test_loop_guard_clean_stop_of_previous_boot_and_2h_gap_normal(self):
        now = self.set_boot(ts("2026-12-07 12:46:20"))
        prev = ts("2026-12-07 10:40:00")
        bootinfo.record_boot(prev, True)
        jobs.write_json(bootinfo.clean_stop_path(), {"boot_ts": prev, "ts": now - 60})
        loop, why = bootinfo.loop_guard({})
        self.assertFalse(loop, why)
        self.assertIn("stopped cleanly", why)

    def test_loop_guard_clean_stop_of_older_boot_unclean(self):
        now = self.set_boot(ts("2026-12-07 12:46:20"))
        prev = now - 7200
        bootinfo.record_boot(prev, True)
        jobs.write_json(bootinfo.clean_stop_path(), {"boot_ts": prev - 86400, "ts": prev - 60})
        loop, why = bootinfo.loop_guard({})
        self.assertTrue(loop)
        self.assertIn("clean_stop", why)

    def test_loop_guard_clean_stop_absent_or_this_boot_no_information(self):
        now = self.set_boot(ts("2026-12-07 12:46:20"))
        bootinfo.record_boot(now - 7200, True)
        self.assertIsNone(bootinfo.clean_stop_unclean(now - 7200, now)[0])
        jobs.write_json(bootinfo.clean_stop_path(), {"boot_ts": now, "ts": now + 60})
        self.assertIsNone(bootinfo.clean_stop_unclean(now - 7200, now)[0])
        self.assertFalse(bootinfo.loop_guard({})[0])

    def test_loop_guard_boot_time_unknown_is_safe_side(self):
        loop, why = bootinfo.loop_guard({})
        self.assertTrue(loop)
        self.assertIn("unknown", why)


if __name__ == "__main__":
    unittest.main()
