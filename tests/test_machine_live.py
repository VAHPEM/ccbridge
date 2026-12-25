# -*- coding: utf-8 -*-
"""The machine's numbers of the last second: `machine_live` (GET /api/machine-live.json), web/machine_live.js and what
Home, Machine and the Terminal's line make of it. /proc, hwmon and nvidia-smi are fakes here: no card is asked."""
import contextlib
import io
import json
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from term_helpers import ServerBase  # noqa: E402
from test_web_board import NODE, WEB, code_only, read, run_node  # noqa: E402
from test_web_machine import PAGE  # noqa: E402

from ccbridge import machine_live, machine_local  # noqa: E402

API = "/api/machine-live.json"
REPO = Path(__file__).resolve().parent.parent
GB = 2 ** 30
STAT = "cpu  {busy} 0 0 {idle} 0 0 0 0 0 0\ncpu0 1 1 1 1 1 1 1 1 0 0\n"
NET = ("Inter-|   Receive\n face |bytes\n    lo: 999999 1 0 0 0 0 0 0 1 1\n"
       "  eth0: {n} 1 0 0 0 0 0 0 1 1\ndocker0: 777777 1 0 0 0 0 0 0 1 1\n")
SMI = """#!%s
import os, sys, time
open(os.environ["SMI_PIDS"], "a").write("%%d\\n" %% os.getpid())
n = 0
while True:
    n += 1
    print("0, NVIDIA GeForce RTX 5070 Ti, %%d, 16384, 5, 20.5, 300.00, 40" %% (1024 + n), flush=True)
    print("1, NVIDIA RTX PRO 4500 Blackwell, 2048, 32768, [N/A], 30.0, 200.00, 50", flush=True)
    time.sleep(0.1)
""" % sys.executable


def until(test, what, sec=10):
    end = time.monotonic() + sec
    while time.monotonic() < end:
        got = what()
        if got:
            return got
        time.sleep(0.02)
    test.fail("not within %s s" % sec)


def runs(pid):
    """Is the process there and not only waiting to be reaped?"""
    try:
        return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0] != "Z"
    except OSError:
        return False


class Fakes:
    """A /proc, a hwmon and an nvidia-smi of our own; a fresh reader."""

    def fakes(self, tmp, smi=True):
        self.proc, self.hwmon, bin_ = tmp / "proc", tmp / "hwmon", tmp / "bin"
        for d in (self.proc / "self", self.proc / "net", self.hwmon / "hwmon0", self.hwmon / "hwmon1", bin_):
            d.mkdir(parents=True)
        self.set(0, 0, 0)
        (self.proc / "meminfo").write_text("MemTotal: 1000 kB\nMemFree: 1 kB\nMemAvailable: 400 kB\n")
        for i, name, temp in ((0, "nvme", "90000"), (1, "k10temp", "55500")):
            (self.hwmon / f"hwmon{i}" / "name").write_text(name + "\n")
            (self.hwmon / f"hwmon{i}" / "temp1_input").write_text(temp + "\n")
        self.pids = tmp / "pids"
        self.pids.write_text("")
        if smi:
            (bin_ / "nvidia-smi").write_text(SMI)
            (bin_ / "nvidia-smi").chmod(0o755)
        self.reader = machine_live.Reader()
        self.env = {"PATH": str(bin_), "SMI_PIDS": str(self.pids)}
        for p in (mock.patch.object(machine_local, "PROC", str(self.proc)), mock.patch.object(machine_live, "HWMON", str(self.hwmon)),
                  mock.patch.object(machine_live, "READER", self.reader), mock.patch.object(machine_live, "EVERY", 0.1),
                  mock.patch.object(machine_live, "FIRST", 0.05), mock.patch.object(machine_live, "IDLE", 0.6),
                  mock.patch.dict(os.environ, self.env)):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.ended)                        # before the patches go: no reader outlives its test

    def set(self, busy, idle, net):
        for name, text in (("stat", STAT.format(busy=1000 + busy, idle=5000 + idle)), ("net/dev", NET.format(n=1000 + net))):
            new = self.proc / "new"
            new.write_text(text)
            new.replace(self.proc / name)

    def ended(self):
        until(self, lambda: self.reader.thread is None and not any(t.name == "machine-live" for t in threading.enumerate()))

    def started(self):
        return [int(x) for x in self.pids.read_text().split()]


class Reading(Fakes, ServerBase):
    def setUp(self):
        super().setUp()
        self.fakes(self.tmp / "machine")

    def ask(self, query=""):
        st, h, b = self.req(API + query)
        self.assertEqual(st, 200, b)
        return json.loads(b)

    def full(self):
        return until(self, lambda: (lambda d: d["now"] and d["now"]["gpus"] and d)(self.ask()))

    def test_machine_live_numbers_come_from_the_machine_itself(self):
        d = self.full()
        n = d["now"]
        self.assertEqual((n["ram_used"], n["ram_total"], n["cpu_temp"]), (600 * 1024, 1000 * 1024, 55.5))      # not the disk's 90
        self.assertEqual([(g["card"], g["total"], g["load"], g["power"], g["power_limit"], g["temp"]) for g in n["gpus"]],
                         [(0, 16 * GB, 5.0, 20.5, 300.0, 40.0), (1, 32 * GB, None, 30.0, 200.0, 50.0)])
        self.assertLess(d["age"], 5)
        self.assertLess(abs(time.time() - d["at"]), 5)

    def test_machine_live_processor_and_network_are_rates_since_the_last_reading(self):
        cards = mock.Mock(read=lambda now: [])
        before, now = self.reader._read(cards, [], None)
        self.assertEqual((now["cpu"], now["net_in"], now["cpu_temp"]), (None, None, None))
        self.set(25, 75, 5000)
        time.sleep(0.05)
        t0 = before[0]
        after, now = self.reader._read(cards, [], before)
        self.assertEqual(now["cpu"], 25.0)
        self.assertAlmostEqual(now["net_in"], 5000 / (after[0] - t0), delta=1)                                  # eth0 alone
        self.set(25, 75, 0)                                                                                     # a counter began anew
        self.assertEqual(self.reader._read(cards, [], after)[1]["net_in"], 0)

    def test_machine_live_points_only_after_since(self):
        self.full()
        a = until(self, lambda: (lambda d: len(d["points"]) > 3 and d)(self.ask()))
        since = a["points"][-2]["t"]
        b = self.ask(f"?since={since}")
        self.assertTrue(b["points"])
        self.assertTrue(all(p["t"] > since for p in b["points"]))
        self.assertEqual(set(a["points"][-1]["cards"]), {"0", "1"})
        self.assertGreater(len(self.ask(f"?since={time.time() + 9999}")["points"]), 3)                          # another clock
        for bad in ("x", "nan", "inf", ""):
            self.assertEqual(self.req(API + "?since=" + bad)[0], 400, bad)

    def test_machine_live_all_pages_share_one_reader_that_ends_by_itself(self):
        def many():
            for _ in range(10):
                self.ask()
        ts = [threading.Thread(target=many) for _ in range(5)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.full()
        self.assertEqual(sum(t.name == "machine-live" for t in threading.enumerate()), 1)
        pid, = self.started()
        self.assertTrue(runs(pid))
        self.ended()                                                                                            # nobody asks any more
        until(self, lambda: not runs(pid))
        self.assertIsNone(self.ask()["at"])                                                                     # and begins again: no old "now"
        self.full()
        self.assertEqual(len(self.started()), 2)

    def test_machine_live_without_a_card_or_its_tool(self):
        (self.tmp / "machine" / "bin" / "nvidia-smi").unlink()
        d = until(self, lambda: (lambda d: d["now"] and d["now"]["cpu_temp"] and d)(self.ask()))
        self.assertEqual((d["now"]["gpus"], d["cards_at"]), ([], None))

    def test_machine_live_dead_nvidia_smi_is_replaced_and_its_numbers_go(self):
        with mock.patch.object(machine_live, "OLD", 0.4), mock.patch.object(machine_live, "HUNG", 1.0), \
                mock.patch.object(machine_live, "IDLE", 5):
            self.full()
            pid, = self.started()
            os.kill(pid, signal.SIGSTOP)                                                                       # it hangs
            until(self, lambda: self.ask()["now"]["gpus"] == [])
            self.assertIsNotNone(self.ask()["now"]["ram_used"])
            until(self, lambda: len(self.started()) == 2 and self.ask()["now"]["gpus"])
            until(self, lambda: not runs(pid))
        self.reader.asked = 0

    def test_machine_live_silent_cards_say_since_when_they_are_waited_for(self):
        smi, ask = self.tmp / "machine" / "bin" / "nvidia-smi", lambda: (lambda d: d["now"] and d)(self.ask())
        smi.write_text("#!%s\nimport time\ntime.sleep(20)\n" % sys.executable)
        t0 = time.time()
        a = until(self, ask)
        time.sleep(0.3)
        b = self.ask()
        self.assertIsNone(b["cards_at"])
        self.assertAlmostEqual(a["cards_since"], t0, delta=3)
        self.assertEqual(a["cards_since"], b["cards_since"])                                                    # it does not move along
        self.ended()
        smi.write_text("#!/bin/sh\necho No devices were found\nexit 6\n")
        until(self, lambda: (lambda d: d["now"] and d["cards_since"] is None)(self.ask()))                      # no card: nothing is missing
        with mock.patch.object(machine_live, "HUNG", 0.1):                                                      # nor when it is asked again
            for _ in range(10):
                self.assertIsNone(self.ask()["cards_since"])
                time.sleep(0.05)

    def test_machine_live_no_second_nvidia_smi_beside_one_that_cannot_be_killed(self):
        begun = []

        class Held:                                        # waits in the driver: no line, and SIGKILL does not end it
            def __init__(self, *a, **k):
                r, self.w = os.pipe()
                self.stdout, self.over = os.fdopen(r, "rb", 0), False
                begun.append(self)

            def poll(self):
                return -9 if self.over else None

            def kill(self):
                pass

            def wait(self, timeout=None):
                raise subprocess.TimeoutExpired("nvidia-smi", timeout)

        self.addCleanup(lambda: [os.close(p.w) for p in begun])
        with mock.patch.object(machine_live.subprocess, "Popen", Held), mock.patch.object(machine_live.Slot, "proc", None), \
                mock.patch.object(machine_live.Slot, "silent", None):
            a = machine_live.Cards()
            for now in range(1000, 1060):
                a.read(float(now))
            a.stop()
            b = machine_live.Cards()                       # the page was left and seen again: another reader
            for now in range(1100, 1160):
                b.read(float(now))
            self.assertEqual(len(begun), 1)
            self.assertEqual(b.since, a.since)             # silent for as long as the one that hangs
            begun[0].over = True                           # the driver let it go
            b.read(1160.0)
            self.assertEqual(len(begun), 2)
            b.stop()

    def test_machine_live_begins_again_after_a_failed_thread_start(self):
        with mock.patch.object(threading.Thread, "start", side_effect=RuntimeError("can't start new thread")):
            self.assertRaises(RuntimeError, self.reader.ask)
        self.assertIsNone(self.reader.thread)
        self.full()

    def test_machine_live_no_proc_says_not_live(self):
        with mock.patch.object(machine_local, "PROC", "/nowhere"):
            self.assertEqual(self.ask(), {"live": False})
        self.assertIsNone(self.reader.thread)

    def test_machine_live_the_boards_checks_hold(self):
        st, h, b = self.req(API)
        st2, h2, _ = self.req("/api/machine.json?range=nope")
        for k in ("content-security-policy", "x-content-type-options", "cache-control", "referrer-policy"):
            self.assertEqual(h.get(k), h2.get(k), k)
        self.assertEqual(h["content-type"], "application/json; charset=utf-8")
        self.assertEqual(self.req(API, host="evil.example")[0], 403)
        self.assertEqual(self.req(API, host="evil.example")[0], self.req("/api/machine.json", host="evil.example")[0])
        with mock.patch.object(machine_live, "body", side_effect=RuntimeError("secret /home/x")):
            st, _, b = self.req(API)
        self.assertEqual((st, b"secret" in b), (500, False))

    def test_machine_live_requests_fill_no_log(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.ask()
            self.ask("?since=1")
            self.assertEqual(self.req(API + "?since=x")[0], 400)
            self.req("/api/machine.json?range=nope")
        lines = err.getvalue().splitlines()
        self.assertEqual([" 400 " in x for x in lines], [True, True], lines)


@unittest.skipUnless(os.path.isdir("/proc/self"), "no /proc")
class Ends(Fakes, unittest.TestCase):
    def test_machine_live_no_process_stays_after_kill_9(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            self.fakes(tmp)
            code = textwrap.dedent("""
                import time
                from ccbridge import machine_live
                while True:
                    d = machine_live.READER.ask()
                    if d["now"] and d["now"]["gpus"]: print("ok", flush=True)
                    time.sleep(.05)""")
            p = subprocess.Popen([sys.executable, "-c", code], cwd=REPO, stdout=subprocess.PIPE,
                                 env=dict(os.environ, PYTHONPATH=str(REPO)))
            self.addCleanup(p.stdout.close)
            self.addCleanup(p.wait)
            self.addCleanup(p.kill)
            self.assertEqual(p.stdout.readline(), b"ok\n")
            pid, = self.started()
            self.assertTrue(runs(pid))
            p.send_signal(signal.SIGKILL)
            p.wait()
            until(self, lambda: not runs(pid), 5)


LIVE = """
const L = require(%s), HM = require(%s), G = 1073741824;
const T = 1800000000;
const reading = (t, o) => Object.assign({ live: true, at: t, age: 0.1, cards_at: t,
  now: { ram_used: 20 * G, ram_total: 64 * G, cpu: 33, cpu_temp: 60, net_in: 5, gpus: [{ card: 0, name: "A", used: 3 * G, total: 16 * G, load: 9, power: 50, power_limit: 300, temp: 41 }] },
  points: [{ t, ram: 20 * G, cpu: 33, cpu_temp: 60, net_in: 5, cards: { 0: [3 * G, 9, 50] } }] }, o || {});
/** The module on a clock of its own: run(ms) lets the time pass, timer by timer. */
function world() {
  const doc = H.makeDoc(), w = { t: T * 1000, calls: [], srv: () => ({ status: 200, body: reading(w.t / 1000) }), win: {} };
  const timers = new Map();
  let id = 1;
  const env = { document: doc, now: () => w.t, setTimeout: (f, ms) => { timers.set(id, { f, at: w.t + ms }); return id++; }, clearTimeout: (i) => timers.delete(i),
    window: { addEventListener: (k, f) => { w.win[k] = f; } },
    fetch: async (u) => { w.calls.push(u); const a = w.srv(u); if (!a) throw new Error("net"); if (a === "hang") return new Promise(() => {}); return { status: a.status, text: async () => JSON.stringify(a.body) }; } };
  w.doc = doc; w.timers = timers; w.live = L.create(env);
  w.run = async (ms) => {
    await H.settle();
    for (const end = w.t + ms; ;) {
      const next = [...timers.entries()].sort((a, b) => a[1].at - b[1].at)[0];
      if (!next || next[1].at > end) { w.t = end; return; }
      timers.delete(next[0]); w.t = Math.max(w.t, next[1].at); next[1].f(); await H.settle();
    }
  };
  w.see = async (hidden) => { doc.hidden = hidden; doc.dispatch("visibilitychange"); await H.settle(); };
  return w;
}
const prom = () => ({ at: T, ok: true, step: 30, start: T - 7200, end: T, now: { ram_used: 1, cpu: 1, disk_used: 7, gpus: [{ card: 0, name: "A", used: 1, total: 16 * G, programs: [{ name: "x", ram: 1 }] }] },
  series: { cpu: [[T - 90, 1], [T - 60, 2], [T - 30, 3], [T, 4]], ram: [], cpu_temp: [], net_in: [] } });
""" % (json.dumps(str(Path(WEB) / "machine_live.js")), json.dumps(str(Path(WEB) / "home_model.js")))


@unittest.skipIf(NODE is None, "node not installed")
class Page(unittest.TestCase):
    def js(self, body):
        return run_node(LIVE + body)

    def test_machine_live_page_asks_each_second_only_while_seen_and_watched(self):
        d = self.js("""
          const w = world(), out = {}, count = async (ms) => { const n = w.calls.length; await w.run(ms); return w.calls.length - n; };
          out.nobody = await count(5000);
          const a = w.live.watch(() => {}), b = w.live.watch(() => {});
          out.watched = await count(10000);
          await w.see(true); out.hidden = await count(10000);
          await w.see(false); out.atOnce = w.calls.length; out.back = await count(10000);
          a(); out.one = await count(5000); b(); out.none = await count(10000);
          out.timers = w.timers.size; out.url = w.calls[3];
          return out;""")
        self.assertEqual((d["nobody"], d["hidden"], d["none"], d["timers"]), (0, 0, 0, 0))
        self.assertIn(d["watched"], range(9, 13))
        self.assertIn(d["back"], range(9, 13))
        self.assertIn(d["one"], range(4, 7))
        self.assertRegex(d["url"], r"^/api/machine-live\.json\?since=\d")

    def test_machine_live_page_a_frozen_number_never_looks_alive(self):
        d = self.js("""
          const out = [], say = () => out.push([w.live.state().mode, m.el.textContent]);
          let w = world(), m = w.live.mark();
          w.live.watch(() => m.paint());
          await w.run(2000); say();
          w.srv = () => null; await w.run(4000); say(); await w.run(2000); say();              // no answer
          w.srv = () => ({ status: 200, body: reading(w.t / 1000) }); await w.run(1500); say();
          const at = w.t / 1000; w.srv = () => ({ status: 200, body: reading(at, { age: w.t / 1000 - at }) });
          await w.run(6500); say();                                                            // it answers, but the reader stands
          w.srv = () => "hang"; await w.run(7000); say();
          w = world(); m = w.live.mark(); w.srv = () => null; w.live.watch(() => m.paint()); await w.run(7000); say();
          return out;""")
        self.assertEqual([x[0] for x in d], ["live", "live", "late", "live", "late", "late", "late"])
        self.assertEqual(d[0][1], "live")
        self.assertRegex(d[2][1], r"^not live since \d\d:\d\d:\d\d$")
        self.assertEqual(d[6][1], "no live numbers")

    def test_machine_live_page_cards_alone_stopped(self):
        d = self.js("""
          const w = world(); w.live.watch(() => {});
          w.srv = () => ({ status: 200, body: reading(w.t / 1000, { cards_at: T - 20 }) });
          await w.run(1000); return w.live.state();""")
        self.assertEqual(d["mode"], "part")
        self.assertRegex(d["text"], r"graphics cards not since \d\d:\d\d:\d\d")

    def test_machine_live_page_cards_silent_from_the_start(self):
        d = self.js("""
          const out = [];
          for (const since of [T, null]) {                                                     // a silent tool; no tool or no card
            const w = world(), m = w.live.mark(); w.live.watch(() => m.paint());
            w.srv = () => { const r = reading(w.t / 1000, { cards_at: null, cards_since: since }); r.now.gpus = []; return { status: 200, body: r }; };
            await w.run(3000); out.push(m.el.textContent); await w.run(17000); out.push(m.el.textContent, w.live.state().mode);
          }
          return out;""")
        self.assertEqual(d, ["live", "live, graphics cards not", "part", "live", "live", "live"])

    def test_machine_live_page_range_name_waits_for_its_lines(self):
        d = run_node(PAGE + """
          let tick = null;
          const held = [], fixed = [];
          const live = { watch: (f) => { tick = f; return () => {}; }, merge: (d, f) => { fixed.push(f); return d; }, has: () => true,
            hold: (k, m) => { held.push(k); return m; }, returns: () => 0, state: () => ({ mode: "live", text: "live" }),
            mark: () => ({ el: H.makeDoc().createElement("span"), paint() {} }) };
          const t = await page(undefined, { live }), out = [], name = () => t.texts("mach-sub")[0].split(",")[0];
          const look = async () => { held.length = fixed.length = 0; tick(); await H.settle(); out.push([name(), held[0], fixed[0]]); };
          t.srv.fail = true; t.btn("Today").click(); await H.settle(); await look();
          t.srv.fail = false; await t.timers.fire(); await look();
          return out;""")
        self.assertEqual(d, [["Last 2 hours", "machine2hram", False], [d[1][0], "machinetodayram", True]])
        self.assertIn("oday", d[1][0])

    def test_machine_live_page_catches_up_at_once_when_seen_again(self):
        d = self.js("""
          const w = world(), m = w.live.mark(), out = []; w.live.watch(() => m.paint());
          await w.run(2000); await w.see(true); w.t += 600000;
          let n = w.calls.length; await w.see(false); out.push([w.calls.length - n, w.live.state().mode]);
          w.t += 60000; n = w.calls.length;                                                    // timers held back, no visibilitychange
          w.win.focus(); await H.settle(); out.push([w.calls.length - n, w.live.state().mode]);
          return out;""")
        self.assertEqual(d, [[1, "live"], [1, "live"]])

    def test_machine_live_page_asks_soon_while_the_reader_begins_and_not_for_ever(self):
        d = self.js("""
          const w = world(); w.srv = () => ({ status: 200, body: { live: true, at: null, age: null, now: null, points: [] } });
          w.live.watch(() => {}); await w.run(1000); const soon = w.calls.length; await w.run(1000);
          const n = w.calls.length; await w.run(10000); return [soon, w.calls.length - n, w.live.state().mode];""")
        self.assertGreaterEqual(d[0], 4)
        self.assertLessEqual(d[1], 11)
        self.assertEqual(d[2], "late")

    def test_machine_live_page_goes_on_after_the_server_was_replaced(self):
        d = self.js("""
          const w = world(), out = []; w.live.watch(() => {});
          await w.run(3000); w.srv = () => null; await w.run(8000); out.push(w.live.state().mode);
          let n = 0; w.srv = () => (n++ ? { status: 200, body: reading(w.t / 1000) } : { status: 200, body: { live: true, at: null, age: null, now: null, points: [] } });
          await w.run(2000); out.push(w.live.state().mode);
          w.srv = () => ({ status: 404, body: {} }); await w.run(1200); out.push(w.live.state().mode, w.live.merge(prom()).now.cpu);
          return out;""")
        self.assertEqual(d, ["late", "live", "off", 1])                                    # an older board: Prometheus' numbers

    def test_machine_live_page_home_keeps_its_lines_and_asks_at_once_when_the_board_is_back(self):
        d = self.js("""
          const w = world(), out = {};
          await (async () => { w.live.watch(() => {}); await w.run(2000); w.srv = () => null; await w.run(3000); out.away = w.live.returns();
            w.srv = () => ({ status: 200, body: reading(w.t / 1000) }); await w.run(3000); out.back = w.live.returns(); })();
          const m = HM.machine(prom(), "could not be read"); out.lines = m.series.cpu.length; out.now = m.now; out.ok = m.ok;
          return out;""")
        self.assertEqual(d, {"away": 0, "back": 1, "lines": 4, "now": {}, "ok": False})
        self.assertIn('if (S.runs[k].errors) again(k);', read("home.js"))

    def test_machine_live_page_newest_number_over_prometheus(self):
        d = self.js("""
          const w = world(); w.live.watch(() => {});
          const none = w.live.merge(prom()).now.cpu;
          w.srv = () => { const r = reading(w.t / 1000); r.now.cpu_temp = null; r.now.gpus[0].power = null; return { status: 200, body: r }; };
          await w.run(3000);
          const p = prom(); p.now.cpu_temp = 77; p.now.gpus[0].power = 88;
          const m = w.live.merge(p), late = prom(); late.at = T + 60; late.end = T + 60;
          return { none, now: m.now, later: w.live.merge(late).now.cpu, kept: p.now.cpu, alone: w.live.merge(null).now.cpu };""")
        n = d["now"]
        self.assertEqual((d["none"], n["cpu"], n["cpu_temp"], n["disk_used"]), (1, 33, 77, 7))
        self.assertEqual((n["gpus"][0]["used"], n["gpus"][0]["power"], n["gpus"][0]["programs"]), (3 * GB, 88, [{"name": "x", "ram": 1}]))
        self.assertEqual((d["later"], d["kept"], d["alone"]), (1, 1, 33))

    def test_machine_live_page_line_has_no_gap_and_no_jump_when_prometheus_arrives(self):
        d = self.js("""
          const w = world(); w.live.watch(() => {});
          await w.run(90000);
          const a = w.live.merge(prom()).series.cpu, p = prom(), e = T + 75;
          p.at = e; p.end = e; p.series.cpu.push([T + 30, 5], [T + 60, 6]);
          const b = w.live.merge(p), pts = b.series.cpu;
          const recent = (s) => s.filter((x) => x[0] > w.t / 1000 - 55);
          return { a, same: JSON.stringify(recent(a)) === JSON.stringify(recent(pts)), old: pts.filter((x) => x[0] <= T), one: pts.map((x) => x[0]),
            gap: Math.max(...pts.slice(1).map((x, i) => x[0] - pts[i][0])), end: b.end, last: pts[pts.length - 1][0], prom30: pts.some((x) => x[1] === 5 || x[1] === 6), step: b.step };""")
        self.assertTrue(d["same"])
        self.assertEqual(d["one"], sorted(set(d["one"])))
        self.assertLessEqual(d["gap"], d["step"] * 1.5)
        self.assertEqual(d["end"], d["last"])
        self.assertEqual([p[1] for p in d["a"]][:3], [1, 2, 3])

    def test_machine_live_page_number_changes_without_its_place(self):
        d = self.js("""
          const f = (cpu) => HM.tiles(Object.assign(HM.machine(Object.assign(prom(), { now: { ram_used: 9.9 * G, ram_total: 64 * G, cpu, gpus: [] } }), ""), {}), null, T).map((t) => [t.id, t.w]);
          return [f(5), f(100)];""")
        self.assertEqual(d[0], d[1])
        self.assertEqual(dict(d[0])["cpu"], 3)
        shell, term = read("shell.css"), read("term.css")
        self.assertRegex(shell, r"\.htv b\{[^}]*tabular-nums")
        self.assertRegex(shell, r"\.htv \.w4\{min-width")
        self.assertRegex(term, r"\.tmf b\{[^}]*tabular-nums;min-width")

    def test_machine_live_page_nothing_glides_with_reduced_motion(self):
        import re
        self.assertIn("@media (prefers-reduced-motion:reduce){*,*::before,*::after{animation:none!important;transition:none!important", read("shell.css"))
        js = code_only(read("machine_live.js"))
        self.assertIsNone(re.search(r"requestAnimationFrame|\.animate\(|setInterval|innerHTML|localStorage", js))


def by_name(case, name):
    """A test of a class under its bare name too: the review's checks call `file::test_name`."""
    def test():
        case(name).debug()                                 # setUp, the test, its cleanups; a failure is raised
    test.__name__ = test.__qualname__ = name
    return test


test_machine_live_page_cards_silent_from_the_start = by_name(Page, "test_machine_live_page_cards_silent_from_the_start")
test_machine_live_page_cards_alone_stopped = by_name(Page, "test_machine_live_page_cards_alone_stopped")
test_machine_live_page_range_name_waits_for_its_lines = by_name(Page, "test_machine_live_page_range_name_waits_for_its_lines")
test_machine_live_no_second_nvidia_smi_beside_one_that_cannot_be_killed = by_name(
    Reading, "test_machine_live_no_second_nvidia_smi_beside_one_that_cannot_be_killed")
test_machine_live_dead_nvidia_smi_is_replaced_and_its_numbers_go = by_name(
    Reading, "test_machine_live_dead_nvidia_smi_is_replaced_and_its_numbers_go")
test_machine_live_begins_again_after_a_failed_thread_start = by_name(
    Reading, "test_machine_live_begins_again_after_a_failed_thread_start")


if __name__ == "__main__":
    unittest.main()
