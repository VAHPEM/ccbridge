# -*- coding: utf-8 -*-
"""bootinfo: boot time, boot.json, DNS, suite detection, guards G1 (loop_guard) and G2 (memory_ok).

Hermetic: a scratch CCBRIDGE_HOME; `bootinfo._run` / `_listdir` / clocks are faked, so no real sysctl / last / ps
runs for an assertion (the missing / timing-out sysctl cases run a fake program by path). Fixtures are the outputs
measured on Ve's Mac on 10 Dec 2026, read in its time zone (Asia/Ho_Chi_Minh)."""
import os
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from mac_only import mac_branch, mac_only

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ccbridge import bootinfo, jobs  # noqa: E402

BOOTTIME = "{ sec = 1796740710, usec = 858686 } Tue Dec  8 21:38:30 2026\n"
SWAP = "vm.swapusage: total = 12288.00M  used = 11291.06M  free = 996.94M  (encrypted)\n"
LAST = ("reboot time                                Tue Dec  8 21:38\n"
        "reboot time                                Tue Dec  8 18:04\n"
        "reboot time                                Mon Dec  7 12:46\n"
        "shutdown time                              Mon Dec  7 12:46\n"
        "reboot time                                Sun Dec  6 21:28\n"
        "\nwtmp begins Tue Nov 25 09:50:39 +07 2025\n")
DIAG = ["ResetCounter-2026-12-08-180448.diag", "ResetCounter-2026-12-08-213845.diag",
        "forceReset-full-2026-12-05-201855.0002.diag", "Analytics-2026-12-09-070028.core_analytics",
        "Autoupdate_2026-12-08-205108_MacBook-Pro.diag"]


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
        self.names = []
        self.now_wall = ts("2026-12-10 11:00:00")
        p = [mock.patch.object(bootinfo, "_run", self.fake_run),
             mock.patch.object(bootinfo, "_sysctl_boottime", lambda: None),     # drive the `sysctl` fallback
             mock.patch.object(bootinfo, "_listdir", lambda d: list(self.names)),
             mock.patch.object(bootinfo, "_now", lambda: self.now_wall)]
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
        self.out[(bootinfo.SYSCTL, "-n", "kern.boottime")] = "{ sec = %d, usec = 0 } x\n" % sec
        return float(sec)

    def set_last(self, text):
        self.out[(bootinfo.LAST, "reboot", "shutdown")] = text


@mac_branch(bootinfo)
class TestBootTs(Base):
    def test_bootinfo_parses_measured_boottime(self):
        self.out[(bootinfo.SYSCTL, "-n", "kern.boottime")] = BOOTTIME
        self.assertAlmostEqual(bootinfo.boot_ts(), 1796740710.858686, places=5)

    def test_bootinfo_boot_ts_cached_60_s(self):
        self.out[(bootinfo.SYSCTL, "-n", "kern.boottime")] = BOOTTIME
        clock = [100.0]
        with mock.patch.object(bootinfo, "_clock", lambda: clock[0]):
            bootinfo.boot_ts()
            clock[0] += 59
            bootinfo.boot_ts()
            self.assertEqual(len(self.calls), 1)
            clock[0] += 2
            bootinfo.boot_ts()
            self.assertEqual(len(self.calls), 2)

    def test_bootinfo_boot_ts_failure_none_and_not_cached(self):
        self.assertIsNone(bootinfo.boot_ts())
        self.out[(bootinfo.SYSCTL, "-n", "kern.boottime")] = "garbage"
        self.assertIsNone(bootinfo.boot_ts())
        self.assertEqual(len(self.calls), 2)


class TestBootTsInProcess(unittest.TestCase):
    """`kern.boottime` via sysctlbyname (ctypes): read-only, no subprocess, the fallback not run."""
    def setUp(self):
        bootinfo._cache.update(ts=None, at=None)
        self.addCleanup(bootinfo._cache.update, ts=None, at=None)

    @mac_only("sysctl kern.boottime")
    def test_bootinfo_boot_ts_in_process_no_subprocess(self):
        calls = []
        real = subprocess.Popen._execute_child

        def counted(popen, args, *a, **k):
            calls.append(args)
            return real(popen, args, *a, **k)
        with mock.patch.object(subprocess.Popen, "_execute_child", counted), \
                mock.patch.object(bootinfo, "_run", lambda *a, **k: calls.append(a) or None):
            ts = bootinfo.boot_ts()
        self.assertEqual(calls, [])
        self.assertIsInstance(ts, float)
        self.assertLess(ts, time.time())
        self.assertGreater(ts, time.time() - 400 * 86400)

    @mac_branch(bootinfo)
    def test_bootinfo_boot_ts_ctypes_failure_falls_back_to_sysctl(self):
        with mock.patch.object(bootinfo, "_sysctl_boottime", lambda: None), \
                mock.patch.object(bootinfo, "_run", lambda argv, timeout=None: BOOTTIME):
            self.assertAlmostEqual(bootinfo.boot_ts(), 1796740710.858686, places=5)

    def test_bootinfo_ctypes_reader_never_raises(self):
        with mock.patch("ctypes.CDLL", side_effect=OSError("no libc")):
            self.assertIsNone(bootinfo._ctypes_boottime())


@mac_branch(bootinfo)
class TestRunReal(unittest.TestCase):
    """The real `_run` with a fake sysctl by path (never the real one)."""
    def setUp(self):
        bootinfo._cache.update(ts=None, at=None)
        self.addCleanup(bootinfo._cache.update, ts=None, at=None)
        p = mock.patch.object(bootinfo, "_sysctl_boottime", lambda: None)     # the fallback by path
        p.start()
        self.addCleanup(p.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def script(self, body):
        p = Path(self.tmp.name) / "sysctl"
        p.write_text("#!/bin/sh\n" + body + "\n")
        p.chmod(p.stat().st_mode | stat.S_IXUSR)
        return str(p)

    def test_bootinfo_sysctl_missing_none(self):
        with mock.patch.object(bootinfo, "SYSCTL", str(Path(self.tmp.name) / "nope")):
            self.assertIsNone(bootinfo.boot_ts())

    def test_bootinfo_sysctl_timeout_none(self):
        with mock.patch.object(bootinfo, "SYSCTL", self.script("exec /bin/sleep 30")), \
                mock.patch.object(bootinfo, "RUN_TIMEOUT", 0.3):
            t0 = time.monotonic()
            self.assertIsNone(bootinfo.boot_ts())
            self.assertLess(time.monotonic() - t0, 20)

    def test_bootinfo_sysctl_fake_program_parsed(self):
        with mock.patch.object(bootinfo, "SYSCTL", self.script("echo '%s'" % BOOTTIME.strip())):
            self.assertEqual(int(bootinfo.boot_ts()), 1796740710)

    def test_bootinfo_sysctl_nonzero_exit_none(self):
        with mock.patch.object(bootinfo, "SYSCTL", self.script("echo '%s'; exit 1" % BOOTTIME.strip())):
            self.assertIsNone(bootinfo.boot_ts())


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
        self.ps("/sbin/launchd\n/usr/bin/python3 -m pytest tests plugins -q\n")
        self.assertIs(bootinfo.suite_running(), True)
        self.ps("python3 /Users/x/ccbridge/tests/run_parallel.py\n")
        self.assertIs(bootinfo.suite_running(), True)
        self.ps("/opt/bin/pytest -q tests/\n")
        self.assertIs(bootinfo.suite_running(), True)

    def test_bootinfo_suite_running_not_found(self):
        self.ps("/sbin/launchd\npython3 -m pytest -q tests/test_bootinfo.py\nvim tests\n")
        self.assertIs(bootinfo.suite_running(), False)

    def test_bootinfo_suite_running_ps_fails_none(self):
        self.assertIsNone(bootinfo.suite_running())


@mac_branch(bootinfo)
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

    def test_loop_guard_last_without_shutdown_unclean(self):
        self.set_boot(ts("2026-12-08 21:38:30"))
        self.set_last(LAST)
        loop, why = bootinfo.loop_guard({})
        self.assertTrue(loop)
        self.assertIn("no shutdown", why)

    def test_loop_guard_last_with_shutdown_clean(self):
        self.set_boot(ts("2026-12-07 12:46:20"))
        self.set_last(LAST)
        self.assertEqual(bootinfo.last_unclean(ts("2026-12-07 12:46:20"))[0], False)
        self.assertFalse(bootinfo.loop_guard({})[0])

    def test_loop_guard_last_unparsable_is_no_information(self):
        now = self.set_boot(ts("2026-12-08 21:38:30"))
        self.set_last("garbage\n")
        self.assertIsNone(bootinfo.last_unclean(now)[0])
        self.set_last("reboot time                                Tue Dec  8 21:38\n")   # no earlier reboot
        self.assertIsNone(bootinfo.last_unclean(now)[0])
        del self.out[(bootinfo.LAST, "reboot", "shutdown")]                                     # last failed
        self.assertIsNone(bootinfo.last_unclean(now)[0])
        loop, why = bootinfo.loop_guard({})
        self.assertFalse(loop)
        self.assertIn("last: failed", why)

    def test_loop_guard_reset_counter_in_listing(self):
        now = self.set_boot(ts("2026-12-08 21:38:30"))
        bootinfo.record_boot(ts("2026-12-08 18:04:30"), None)
        self.names = list(DIAG)
        loop, why = bootinfo.loop_guard({})
        self.assertTrue(loop)
        self.assertIn("ResetCounter-2026-12-08-213845.diag", why)
        self.assertEqual(bootinfo.reset_reports(now - 4 * 86400, now - 86400, DIAG),
                         ["forceReset-full-2026-12-05-201855.0002.diag"])

    def test_loop_guard_stale_boot_json_uses_newer_last_reboot(self):
        # boot.json knows only 6 Dec; the 8 Dec resets went unrecorded; a clean shutdown, then this boot (review F1)
        self.set_boot(ts("2026-12-10 16:21:06"))
        bootinfo.record_boot(ts("2026-12-06 21:28:10"), True)
        self.set_last("reboot time                                Thu Dec 10 16:21\n"
                      "shutdown time                              Thu Dec 10 16:20\n" + LAST)
        self.names = list(DIAG)
        loop, why = bootinfo.loop_guard({})
        self.assertFalse(loop, why)
        # the 8 Dec reset loop itself is still caught, through `last` and the report window
        bootinfo._cache.update(ts=None, at=None)
        self.set_boot(ts("2026-12-08 21:38:30"))
        self.assertTrue(bootinfo.loop_guard({})[0])

    def test_loop_guard_panic_and_unknown_names(self):
        now = self.set_boot(ts("2026-12-08 21:38:30"))
        self.assertEqual(bootinfo.reset_reports(now - 3600, now, ["Kernel-2026-12-08-210000.panic",
                                                                  "Foo-2026-12-08-210000.diag",
                                                                  "ResetCounter-nodate.diag"]),
                         ["Kernel-2026-12-08-210000.panic"])
        self.names = ["Foo-2026-12-08-213845.diag"]
        self.assertFalse(bootinfo.loop_guard({})[0])

    def test_loop_guard_clean_stop_of_previous_boot_and_2h_gap_normal(self):
        now = self.set_boot(ts("2026-12-07 12:46:20"))
        prev = ts("2026-12-07 10:40:00")
        bootinfo.record_boot(prev, True)
        jobs.write_json(bootinfo.clean_stop_path(), {"boot_ts": prev, "ts": now - 60})
        self.set_last(LAST)
        self.names = list(DIAG)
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


@mac_branch(bootinfo)
class TestMemoryOk(Base):
    """G2 (design.md `### Guards`)."""
    def sysctl(self, swap, level):
        self.out[(bootinfo.SYSCTL, "vm.swapusage")] = swap
        self.out[(bootinfo.SYSCTL, "-n", "kern.memorystatus_level")] = level

    def test_memory_ok_swap_900_level_14_waits(self):
        self.sysctl(SWAP.replace("996.94M", "900.00M"), "14\n")
        ok, why = bootinfo.memory_ok({})
        self.assertIs(ok, False)
        self.assertIn("900 MB", why)

    def test_memory_ok_measured_fixture_waits(self):
        self.sysctl(SWAP, "14\n")
        self.assertIs(bootinfo.memory_ok({})[0], False)

    def test_memory_ok_swap_900_level_40_starts(self):
        self.sysctl(SWAP.replace("996.94M", "900.00M"), "40\n")
        self.assertIs(bootinfo.memory_ok({})[0], True)

    def test_memory_ok_plenty_of_swap_starts(self):
        self.sysctl(SWAP.replace("996.94M", "4.00G"), "5\n")
        self.assertIs(bootinfo.memory_ok({})[0], True)

    def test_memory_ok_config_keys(self):
        self.sysctl(SWAP.replace("996.94M", "900.00M"), "14\n")
        self.assertIs(bootinfo.memory_ok({"boot_swap_free_min_mb": 512})[0], True)
        self.assertIs(bootinfo.memory_ok({"boot_mem_free_min_pct": 10})[0], True)

    def test_memory_ok_sysctl_fails_none(self):
        self.assertIsNone(bootinfo.memory_ok({})[0])
        self.sysctl(SWAP, None)
        self.assertIsNone(bootinfo.memory_ok({})[0])
        self.sysctl("vm.swapusage: total = 0.00M\n", "40\n")
        self.assertIsNone(bootinfo.memory_ok({})[0])


if __name__ == "__main__":
    unittest.main()
