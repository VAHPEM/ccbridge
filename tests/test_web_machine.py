# -*- coding: utf-8 -*-
"""The Machine page: `webmachine` (GET /api/machine.json), `machine_local`, `webterm_machine` (POST /api/term/machine) and
web/machine.js. Prometheus and the model server are small fakes here; no card, no real monitoring, no model."""
import contextlib
import http.server
import json
import os
import re
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ports import closed_port  # noqa: E402
from term_helpers import ServerBase  # noqa: E402
from test_web_board import NODE, WEB, run_node  # noqa: E402

from ccbridge import config, machine_local, webmachine, webterm_machine  # noqa: E402

GB = 2 ** 30
API = "/api/machine.json"
OP = "/api/term/machine"
CARD = {"uuid": "GPU-a", "name": "NVIDIA GeForce RTX 5070 Ti", "used": 4 * GB, "total": 16 * GB, "load": 5.0, "power": 20.0,
        "power_limit": 300.0, "temp": 30.0, "programs": [{"name": "Support model", "ram": 3 * GB}]}


class Quiet(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, status, body):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        with contextlib.suppress(OSError):
            self.wfile.write(data)


def serve(test, handler):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, args=(0.02,), daemon=True).start()
    test.addCleanup(lambda: (srv.shutdown(), srv.server_close()))
    return f"http://127.0.0.1:{srv.server_address[1]}"


class FakeProm:
    """Answers the module's own queries by their text; `slow` queries hang, `cards` is the number of cards it knows.
    `split`: a label of the cards changed in the middle of the range, as the driver version does."""

    def __init__(self, test):
        self.asked, self.slow, self.cards, self.now, self.split = [], None, 2, {}, False
        self.go = threading.Event()
        test.addCleanup(self.go.set)
        fake = self

        class H(Quiet):
            def do_GET(self):
                u = urlsplit(self.path)
                args = {k: v[0] for k, v in parse_qs(u.query).items()}
                fake.asked.append((u.path, args))
                if fake.slow and fake.slow(args["query"]):
                    fake.go.wait(60)
                self.reply(200, {"status": "success", "data": {"result": fake.result(u.path, args)}})
        self.url = serve(test, H)

    def result(self, path, a):
        q = a["query"]
        gpu = "DCGM" in q
        rows = [{"gpu": str(i), "UUID": f"GPU-{'ab'[i]}", "modelName": "NVIDIA RTX PRO 4500 Blackwell",
                 "Hostname": "secret-host", "instance": "10.9.8.7:9400"} for i in range(self.cards)] if gpu else \
            [{"instance": "10.9.8.7:9100"}]
        if path.endswith("query_range"):
            s, e, step = (int(float(a[k])) for k in ("start", "end", "step"))
            values = [[t, "NaN" if t == s else "2.5"] for t in range(s, e + 1, step)]
            if gpu and "by (gpu)" in q:                                        # joined, and only this label is left
                rows = [{"gpu": m["gpu"]} for m in rows]
            elif gpu and self.split:
                half = len(values) // 2
                return [{"metric": dict(m, DCGM_FI_SYSTEM_DRIVER_VERSION=v), "values": part} for m in rows
                        for v, part in (("1", values[:half]), ("2", values[half:]))]
            return [{"metric": m, "values": values} for m in rows]
        name = next(k for k, v in webmachine.NOW.items() if v == q)
        if name == "backup_unit":
            return [{"metric": {"state": "inactive"}, "value": [0, "1"]}]
        if name == "up":
            return [{"metric": {}, "value": [0, "1"]}, {"metric": {}, "value": [0, "0"]}]
        v = self.now.get(name, {"ram_total": 64 * GB, "ram_free": 40 * GB, "disk_total": 1000 * GB,
                                "disk_free": 900 * GB}.get(name, 7))
        return [{"metric": m, "value": [0, str(v)]} for m in rows]


class FakeModel:
    """A vLLM server: `sleeping` None = started without sleep mode."""

    def __init__(self, test, sleeping=False):
        self.sleeping, self.running, self.stuck, self.posts, self.status = sleeping, 0, False, [], 200
        self.metrics = None                                                    # (status, body) instead of the usual
        fake = self

        class H(Quiet):
            def do_GET(self):
                if self.path == "/v1/models":
                    self.reply(200, {"data": [{"id": "lab/Tiny-Model"}]})
                elif self.path == "/is_sleeping" and fake.sleeping is not None:
                    self.reply(200, {"is_sleeping": fake.sleeping})
                elif self.path == "/metrics" and fake.metrics:
                    self.reply(*fake.metrics)
                elif self.path == "/metrics":
                    self.reply(200, (f'vllm:request_success_total{{finished_reason="stop"}} 2.0\n'
                                     f'vllm:request_success_total{{finished_reason="length"}} 1.0\n'
                                     f"vllm:num_requests_running {fake.running}\nprocess_start_time_seconds 1.7e9\n").encode())
                else:
                    self.reply(404, {"detail": "Not Found"})

            def do_POST(self):
                fake.posts.append(self.path)
                if fake.status == 200 and not fake.stuck:
                    fake.sleeping = self.path.startswith("/sleep")
                self.reply(fake.status, b"")
        self.url = serve(test, H)


class Base(ServerBase):
    def setUp(self):
        super().setUp()
        webmachine.forget()
        self.addCleanup(webmachine.forget)
        for p in (mock.patch.object(machine_local, "cards", machine_local.Kept(lambda: None, 10)),
                  mock.patch.object(machine_local, "next_backup", machine_local.Kept(lambda: "03:17", 300)),
                  mock.patch.object(machine_local, "watch_backup", lambda: None)):
            p.start()
            self.addCleanup(p.stop)

    def config(self, **kw):
        (self.home / "config.json").write_text(json.dumps(kw))
        webmachine.forget()

    def machine(self, query=""):
        st, h, b = self.req(API + query)
        return st, json.loads(b)


def dead_url(test):
    return f"http://127.0.0.1:{closed_port(test.addCleanup)}"


class Api(Base):
    def setUp(self):
        super().setUp()
        self.prom = FakeProm(self)
        self.config(prometheus_url=self.prom.url)

    def test_web_machine_api_shape(self):
        st, d = self.machine()
        self.assertEqual((st, d["ok"], d["error"], d["step"]), (200, True, None, 30))
        now = d["now"]
        for k in ("ram_used", "ram_total", "cpu", "cpu_temp", "disk_used", "disk_total", "backup_at", "net_in"):
            self.assertIsInstance(now[k], (int, float), k)
        self.assertEqual((now["ram_used"], now["ram_total"], now["disk_used"]), (24 * GB, 64 * GB, 100 * GB))
        self.assertEqual([g["name"] for g in now["gpus"]], ["RTX PRO 4500"] * 2)
        for k in ("used", "total", "load", "power", "power_limit", "temp"):
            self.assertIn(k, now["gpus"][0])
        self.assertEqual({k for s in now["services"] for k in ("name", "state", "note") if k in s}, {"name", "state", "note"})
        self.assertEqual({tuple(sorted(p)) for p in now["programs"]} - {("name", "ram")}, set())
        self.assertEqual(set(d["series"]), {"ram", "cpu", "cpu_temp", "net_in"} | {
            f"gpu{i}_{k}" for i in (0, 1) for k in ("mem", "load", "power")})
        t, v = d["series"]["gpu1_power"][0]
        self.assertEqual((t, v), (d["start"] + 30, 2.5))                       # the NaN point is left out

    def test_web_machine_api_only_fixed_queries_and_four_ranges(self):
        for q in ("?range=1y", "?range=", "?range=2h&range=5m", "?range=2h%22"):
            self.assertEqual(self.machine(q)[0], 400, q)
        self.assertEqual(self.prom.asked, [])
        self.assertEqual(self.machine("?range=30m&query=up%7Bx%7D&step=1&time=5")[0], 200)
        ranged = [a["query"] for p, a in self.prom.asked if p.endswith("query_range")]
        plain = [a["query"] for p, a in self.prom.asked if p.endswith("/query")]
        self.assertEqual(sorted(plain), sorted(webmachine.NOW.values()))
        self.assertEqual(sorted(ranged), sorted(q % {"w": 45, "r": 60} for q in
                                                {**webmachine.SERIES, **webmachine.GPU_SERIES}.values()))

    def test_web_machine_api_points_are_bounded(self):
        day = time.mktime((2026, 12, 24, 0, 0, 0, 0, 0, -1))
        for name in webmachine.RANGES:
            for now in (day + 1, day + 3600, day + 86399):
                start, end, step = webmachine.span(name, now)
                self.assertLessEqual((end - start) // step + 1, 301, (name, now))
                self.assertGreaterEqual(step, 15)
                self.assertLessEqual(end, now)
        for name in webmachine.RANGES:
            d = self.machine("?range=" + name)[1]
            self.assertLessEqual(max(map(len, d["series"].values())), 301)

    def test_web_machine_api_answer_is_kept_for_a_few_seconds(self):
        self.machine()
        n = len(self.prom.asked)
        threads = [threading.Thread(target=self.machine) for _ in range(4)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(len(self.prom.asked), n)
        with mock.patch.object(webmachine, "KEEP", 0):
            self.machine()
        self.assertEqual(len(self.prom.asked), 2 * n)

    def test_web_machine_api_prometheus_away_one_sentence(self):
        self.config(prometheus_url=dead_url(self))
        st, d = self.machine()
        self.assertEqual((st, d["ok"], d["error"]), (200, False, webmachine.AWAY))
        self.assertEqual(set(map(len, d["series"].values())), {0})
        self.assertGreater(d["now"]["disk_total"], 0)                         # the machine's own numbers stay
        self.assertGreater(d["now"]["ram_total"], 0)
        self.assertEqual(next(s for s in d["now"]["services"] if s["name"] == "Monitoring")["state"], "down")
        self.config(prometheus_url="")
        self.assertEqual(self.machine()[1]["error"], webmachine.OFF)

    def test_web_machine_api_time_limit(self):
        with mock.patch.object(webmachine, "LIMIT", 5):                         # the good readings have time on a loaded machine too
            self.prom.slow = lambda q: "smartctl" in q                         # two of the readings hang, for 60 s
            t = time.monotonic()
            d = self.machine()[1]
            self.assertLess(time.monotonic() - t, 30)
            self.assertEqual((d["ok"], d["error"], d["now"]["nvme_temp"]), (True, webmachine.PARTLY, None))
            self.assertEqual(d["now"]["ram_total"], 64 * GB)
        with mock.patch.object(webmachine, "LIMIT", 0.5):
            webmachine.forget()
            self.prom.slow = lambda q: True
            t = time.monotonic()
            d = self.machine()[1]
            self.assertLess(time.monotonic() - t, 30)
            self.assertEqual((d["ok"], d["error"]), (False, webmachine.AWAY))
        self.assertEqual(webmachine.LIMIT, 2.0)

    def test_web_machine_api_time_limit_is_one_for_all_readings(self):
        """On a held clock: a query that begins late gets only what is left, nothing begins after the end, and the page waits `LIMIT` s."""
        clock, given, waits, ran = [100.0], [], [], []
        held = mock.patch.object(webmachine, "time", SimpleNamespace(monotonic=lambda: clock[0], time=time.time))

        def late(jobs, limit):
            self.assertEqual(limit, webmachine.LIMIT)
            clock[0] += limit - 0.1
            [fn() for (group, _), fn in jobs.items() if group != "own"]
            return {}
        with held, mock.patch.object(webmachine, "in_time", late), \
                mock.patch.object(webmachine, "query", lambda base, path, args, timeout: given.append(round(timeout, 6))):
            webmachine.build("30m")
        self.assertEqual((set(given), len(given) > len(webmachine.NOW)), ({0.1}, True))

        class Event:
            set = staticmethod(lambda: None)
            wait = staticmethod(lambda limit=None: waits.append(limit))

        def slow():
            clock[0] += 2.0
            return 1
        at_once = SimpleNamespace(Lock=threading.Lock, Event=Event, Thread=lambda target, daemon: SimpleNamespace(start=target))
        with held, mock.patch.object(webmachine, "threading", at_once):
            self.assertEqual(webmachine.in_time({"slow": slow, "next": lambda: ran.append(1)}, 2.0), {"slow": 1})
        self.assertEqual((ran, waits), ([], [2.0]))

    def test_web_machine_api_no_cards_and_nvidia_smi_only(self):
        self.prom.cards = 0
        d = self.machine()[1]
        self.assertEqual((d["ok"], d["now"]["gpus"]), (True, []))
        self.assertEqual(set(d["series"]), {"ram", "cpu", "cpu_temp", "net_in"})
        webmachine.forget()
        with mock.patch.object(machine_local, "cards", machine_local.Kept(lambda: [dict(CARD)], 10)):
            g = self.machine()[1]["now"]["gpus"]
        self.assertEqual((len(g), g[0]["name"], g[0]["used"]), (1, "RTX 5070 Ti", 4 * GB))
        self.assertNotIn("uuid", g[0])

    def test_web_machine_api_nothing_private(self):
        with mock.patch.object(machine_local, "cards", machine_local.Kept(lambda: [dict(CARD)], 10)):
            raw = self.req(API)[2].decode()
        for word in ("secret-host", "10.9.8.7", "GPU-a", str(self.home), "127.0.0.1", socket.gethostname()):
            self.assertNotIn(word, raw)

    def test_web_machine_api_programs_grouped_names_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.mkdir(os.path.join(tmp, "self"))
            for pid, name, kb in ((1, "chrome", 100), (2, "chrome", 50), (3, "VLLM::Worker", 500), (4, "mytool --key=abc /home/x", 9),
                                  (5, "kworker/0:1", 0)):
                os.mkdir(os.path.join(tmp, str(pid)))
                Path(tmp, str(pid), "status").write_text(f"Name:\t{name}\nVmRSS:\t999999 kB\nRssAnon:\t{kb} kB\n")
            with mock.patch.object(machine_local, "PROC", tmp):
                rows = machine_local.programs()
        self.assertEqual(rows, [{"name": "Support model", "ram": 500 * 1024}, {"name": "Chrome", "ram": 150 * 1024},
                                {"name": "mytool", "ram": 9 * 1024}])

    def test_web_machine_api_backup_states(self):
        now = time.time()
        row = lambda at, unit=("inactive",), away=False: webmachine.backup_row(at, set(unit), None, now, away)  # noqa: E731
        self.assertEqual([row(now - 60)["state"], row(now - 200_000)["state"], row(None)["state"], row(None, ())["state"],
                          row(now, ("failed",))["state"], row(now, ("activating",))["state"]],
                         ["ok", "warn", "warn", "unknown", "down", "busy"])

    def check_api_late_backup_reading_is_unknown(self):
        self.prom.slow = lambda q: q == webmachine.NOW["backup_at"]
        with mock.patch.object(webmachine, "LIMIT", 0.5):
            d = self.machine()[1]
        row = next(s for s in d["now"]["services"] if s["name"] == "Backup")
        self.assertEqual((d["error"], d["now"]["backup_at"], row["state"]), (webmachine.PARTLY, None, "unknown"))
        self.assertEqual(row["note"], "the time of the last good one did not arrive, the next is at 03:17")
        late = lambda *unit: webmachine.backup_row(None, set(unit), None, time.time(), False, late=True)  # noqa: E731
        self.assertEqual([late(*u)["state"] for u in ((), ("inactive",), ("failed",), ("activating",))],
                         ["unknown", "unknown", "down", "busy"])
        for u in ((), ("inactive",), ("failed",), ("activating",)):
            self.assertIn("did not arrive", late(*u)["note"])

    def check_api_old_card_readings_are_not_now(self):
        self.config(prometheus_url="")
        go, temps = threading.Event(), [90.0, 20.0, 30.0]
        go.set()
        self.addCleanup(go.set)

        def make():
            go.wait(5)
            return [dict(CARD, temp=temps.pop(0))]
        kept = machine_local.Kept(make, 10, wait=0.3)

        def temp():
            webmachine.forget()
            return [g["temp"] for g in self.machine()[1]["now"]["gpus"]]
        with mock.patch.object(machine_local, "cards", kept):
            self.assertEqual(temp(), [90.0])
            kept.at -= 3 * 3600                                                # the page was closed for hours
            self.assertEqual(temp(), [20.0])
            go.clear()
            kept.at -= 15                                                      # a little old: served, renewed behind it
            self.assertEqual(temp(), [20.0])
            kept.at -= 3600                                                    # too old, and the new one is late
            self.assertEqual(temp(), [])
            go.set()
            self.assertTrue(kept.done.wait(5))
            self.assertEqual(temp(), [30.0])

    def check_api_prometheus_switched_off_is_not_down(self):
        self.config(prometheus_url="")
        with mock.patch.object(webmachine.shutil, "which", lambda name: "/usr/bin/" + name):
            d = self.machine()[1]
        row = {s["name"]: s for s in d["now"]["services"]}
        self.assertEqual(row["Monitoring"], {"name": "Monitoring", "state": "unknown",
                                             "note": "Prometheus is switched off in the settings"})
        self.assertEqual((row["Backup"]["state"], row["Backup"]["note"]), ("unknown", "not known without Prometheus"))

    def check_api_card_history_survives_a_label_change(self):
        self.prom.split = True
        d = self.machine("?range=7d")[1]
        self.assertIsNone(d["error"])
        want = list(range(d["start"] + d["step"], d["end"] + 1, d["step"]))    # the first reading is no number
        for card in range(2):
            for k in webmachine.GPU_SERIES:
                self.assertEqual([t for t, _ in d["series"][f"gpu{card}_{k}"]], want, (card, k))

    def test_web_machine_api_config_keys_checked(self):
        for bad in ("ftp://x", "http://u:p@h", "http://h/path", "http://h?q=1", "http://h:99999", 5, None, "127.0.0.1:9090", "http://h h"):
            for key in ("prometheus_url", "support_model_url"):
                with self.assertRaises(SystemExit, msg=repr(bad)):
                    webmachine.check_config(dict(config.DEFAULTS, **{key: bad}))
        webmachine.check_config(dict(config.DEFAULTS, prometheus_url="", support_model_url="https://box:8443/"))
        self.assertEqual(config.DEFAULTS["prometheus_url"], "http://127.0.0.1:9090")


class Sleep(Base):
    def setUp(self):
        super().setUp()
        self.model = FakeModel(self)
        self.config(prometheus_url="", support_model_url=self.model.url)

    def row(self):
        webmachine.forget()
        return next(s for s in self.machine()[1]["now"]["services"] if s["name"] == "Support model")

    def test_web_machine_sleep_and_wake(self):
        r = self.row()
        self.assertEqual((r["state"], r["sleep"]), ("ok", "awake"))
        self.assertIn("Tiny-Model has answered 3 requests since ", r["note"])
        self.assertEqual(self.post(OP, {"op": "sleep"}), (200, {"sleep": "asleep"}))
        self.assertEqual((self.row()["state"], self.row()["sleep"]), ("asleep", "asleep"))
        self.assertEqual(self.post(OP, {"op": "sleep"}), (200, {"sleep": "asleep"}))          # already there: no request
        self.assertEqual(self.post(OP, {"op": "wake"}), (200, {"sleep": "awake"}))
        self.assertEqual(self.model.posts, ["/sleep?level=1", "/wake_up"])
        self.assertEqual(self.row()["sleep"], "awake")

    def test_web_machine_sleep_needs_the_boards_checks(self):
        body = {"op": "sleep"}
        self.locked_out(OP, "POST", body)
        self.assertEqual(self.req(OP, "GET", headers=self.auth())[0], 405)
        for b in ({}, {"op": "restart"}, {"op": ["sleep"]}, {"op": "sleep", "url": "http://x"}, {"op": "sleep", "level": 2}):
            self.assertEqual(self.post(OP, b)[0], 400, b)
        self.assertEqual(self.model.posts, [])

    def test_web_machine_sleep_not_offered(self):
        self.model.sleeping = None                                           # started without sleep mode
        r = self.row()
        self.assertEqual((r["state"], r["sleep"]), ("ok", None))
        st, d = self.post(OP, {"op": "sleep"})
        self.assertEqual((st, d["error"]), (409, "the support model was started without sleep mode"))
        self.assertEqual(self.model.posts, [])
        self.config(prometheus_url="")                                       # no model set up: no row, no action
        self.assertNotIn("Support model", [s["name"] for s in self.machine()[1]["now"]["services"]])
        self.assertEqual(self.post(OP, {"op": "sleep"})[0], 409)

    def test_web_machine_sleep_refusals(self):
        self.model.running = 2
        st, d = self.post(OP, {"op": "sleep"})
        self.assertEqual((st, self.model.posts), (409, []))
        self.assertIn("answering 2 requests", d["error"])
        self.model.running, self.model.stuck = 0, True
        self.assertIn("did not change", self.post(OP, {"op": "sleep"})[1]["error"])
        self.model.status = 500
        self.assertIn("HTTP 500", self.post(OP, {"op": "sleep"})[1]["error"])
        with webterm_machine._busy:
            self.assertEqual(self.post(OP, {"op": "sleep"})[0], 409)
        self.config(prometheus_url="", support_model_url=dead_url(self))
        self.assertEqual(self.post(OP, {"op": "wake"}), (502, {"error": "the support model does not answer"}))
        r = self.row()
        self.assertEqual((r["state"], r["sleep"]), ("down", None))
        self.assertEqual(webterm_machine._doing, [""])

    def check_sleep_refused_when_requests_unknown(self):
        for answer in ((500, b"vllm:num_requests_running 0\n"), (200, b""), (200, b"process_start_time_seconds 1.7e9\n"),
                       (200, b"vllm:num_requests_running NaN\n"), (200, b"vllm:num_requests_waiting 0\n")):
            self.model.metrics = answer
            st, d = self.post(OP, {"op": "sleep"})
            self.assertEqual((st, d["error"]), (409, "cannot tell whether the support model is answering"), answer)
        self.assertEqual(self.model.posts, [])
        self.model.metrics = (200, b"vllm:num_requests_running 0\n")
        self.assertEqual(self.post(OP, {"op": "sleep"})[0], 200)
        self.model.metrics = (500, b"")
        self.assertEqual(self.post(OP, {"op": "wake"})[0], 200)               # waking cuts nothing off

    def check_sleep_reading_begun_before_the_end_is_not_kept(self):
        real, begun, go, n = webmachine.build, threading.Event(), threading.Event(), []
        self.addCleanup(go.set)

        def build(name):
            doc = real(name)
            n.append(name)
            if len(n) == 1:                                                    # the first reading ends after the change
                begun.set()
                go.wait(5)
            return doc
        out = []
        with mock.patch.object(webmachine, "build", build):
            webterm_machine._doing[0] = "sleep"
            self.addCleanup(webterm_machine._doing.__setitem__, 0, "")
            t = threading.Thread(target=lambda: out.append(self.machine()[1]))
            t.start()
            self.assertTrue(begun.wait(5))
            self.model.sleeping, webterm_machine._doing[0] = True, ""
            webmachine.forget()
            go.set()
            t.join(5)
            out.append(self.machine()[1])
        self.assertEqual([d["now"]["services"][0]["state"] for d in out], ["asleep", "asleep"])
        self.assertEqual(len(n), 2)                                            # read again once, then kept
        with mock.patch.object(webmachine, "build", lambda name: webmachine.forget() or {}):
            webmachine.forget()
            self.assertEqual(webmachine.body("range=2h"), (200, b"{}"))        # always forgotten: an end, nothing kept
        self.assertEqual(webmachine._kept, {})


DOC = {"at": 1_800_007_200, "ok": True, "error": None, "step": 30, "start": 1_800_000_000, "end": 1_800_007_200,
       "alerts": webmachine.ALERTS,
       "now": {"ram_used": 20 * GB, "ram_total": 64 * GB, "cpu": 12.0, "cpu_temp": 95.0, "disk_used": 100 * GB, "disk_total": 1000 * GB,
               "disk_avail": 850 * GB, "backup_disk_used": GB, "backup_disk_total": 900 * GB, "nvme_temp": 40.0, "nvme_temp_max": 85.0,
               "backup_at": 1_800_000_000, "net_in": 1e6,
               "gpus": [{"name": "RTX <b>A</b>", "used": 12 * GB, "total": 16 * GB, "load": 50.0, "power": 100.0, "power_limit": 300.0,
                         "temp": 60.0, "programs": [{"name": "Support model", "ram": 10 * GB}, {"name": "Chrome", "ram": GB}]}],
               "services": [{"name": "Support model", "state": "ok", "note": "<img src=x>", "sleep": "awake"},
                            {"name": "Backup", "state": "ok", "note": "went well", "command": "sudo x", "command_label": "Back up now"}],
               "programs": [{"name": "Chrome", "ram": 2 * GB}]},
       "series": dict({k: [[1_800_000_000 + 30 * i, 10 + i] for i in range(5)] for k in ("cpu", "cpu_temp", "gpu0_load", "gpu0_power")},
                      ram=[[1_800_000_000, 20 * GB]], net_in=[], gpu0_mem=[[1_800_000_000, 12 * GB], [1_800_000_030, 11 * GB]])}

PAGE = """
const M = require(%s);
// what the harness' DOM lacks and this page uses
H.El.prototype.setAttribute = function (k, v) { this.attrs[k] = String(v); this._m(); };
H.El.prototype.remove = function () { if (this.parentNode) this.parentNode.removeChild(this); };
H.El.prototype.getBoundingClientRect = () => ({ left: 100, width: 720, top: 0, height: 100 });
const DOC = %s;
const clone = (o) => JSON.parse(JSON.stringify(o));
async function page(d, extra) {
  const doc = H.makeDoc(), host = doc.createElement("div"), timers = H.makeTimers(), calls = [], posts = [], copied = [];
  doc.body.append(host);
  doc.removeEventListener = (t, fn) => { doc.listeners[t] = (doc.listeners[t] || []).filter((f) => f !== fn); };
  doc.createElementNS = (ns, t) => doc.createElement(t);
  const srv = { doc: d === undefined ? clone(DOC) : d, fail: false };
  const p = M.create(Object.assign({ document: doc, setTimeout: timers.setTimeout, clearTimeout: timers.clearTimeout,
    fetch: async (u) => { calls.push(u); if (srv.fail) throw new Error("net"); return { ok: true, status: 200, json: async () => clone(srv.doc) }; },
    clipboard: () => ({ writeText: async (t) => { copied.push(t); } }),
    makeApi: () => async (m, u, b) => { posts.push([m, u, b]); return {}; } }, extra || {}));
  p.mount(host);
  await H.settle();
  const buttons = () => host.findAll((e) => e.tagName === "BUTTON" && !e.hidden);
  return { p, doc, host, timers, calls, posts, copied, srv, buttons, btn: (t) => buttons().find((b) => b.textContent === t),
    texts: (c) => host.byClass(c).filter((e) => !e.hidden).map((e) => e.textContent), visibility: async (h) => { doc.hidden = h; doc.dispatch("visibilitychange"); await H.settle(); } };
}
""" % (json.dumps(str(Path(WEB) / "machine.js")), json.dumps(DOC))


@unittest.skipIf(NODE is None, "node not installed")
class Page(unittest.TestCase):
    def js(self, body):
        return run_node(PAGE + body)

    def test_web_machine_page_shows_the_blocks(self):
        r = self.js("""const t = await page();
          return { h: t.host.findAll((e) => /^H[12]$/.test(e.tagName)).map((e) => e.textContent), big: t.texts("mach-big"), rows: t.texts("mach-row"),
            sub: t.texts("mach-sub"), over: t.texts("mach-over"), limits: t.texts("mach-limtext"), parts: t.texts("mach-keys"), svc: t.texts("mach-s") };""")
        self.assertEqual(r["h"], ["Machine", "RTX <b>A</b>", "RAM", "CPU", "CPU temperature", "Network in", "Memory by program",
                                  "Disks and backup", "How close to an alert", "Services"])
        self.assertEqual(r["big"], ["12.0of 16.0 GB memory in use"])
        self.assertEqual(r["sub"], ["Last 2 hours, one reading every 30 seconds."])
        self.assertEqual(r["parts"], ["Support model 10.0 GBChrome and other 2.0 GBfree 4.0 GB"])
        self.assertEqual(r["over"], ["CPU, alert above 93 °C95 °C, over the limit"])          # words, not only red
        self.assertEqual(r["limits"], ["alert 93 °C"])
        self.assertEqual(len(r["rows"]), 1 + 4 + 5)
        self.assertIn("running", r["svc"][0])
        self.assertIn("up to date", r["svc"][1])

    def test_web_machine_page_escapes(self):
        r = self.js("""const t = await page();
          return [t.host.findAll((e) => ["IMG", "B"].includes(e.tagName) && /src/.test(JSON.stringify(e.attrs))).length, t.texts("mach-snote")[0]];""")
        self.assertEqual(r, [0, "<img src=x>"])
        self.assertNotRegex(Path(WEB, "machine.js").read_text(), r"innerHTML|insertAdjacentHTML|outerHTML|document\.write")

    def test_web_machine_page_reads_only_while_open_and_visible(self):
        r = self.js("""const t = await page(); const out = [t.calls.length, t.timers.delays()];
          await t.timers.fire(); out.push(t.calls.length);
          await t.visibility(true); out.push(t.timers.delays()); await t.timers.fire(); out.push(t.calls.length);
          await t.visibility(false); out.push(t.calls.length, t.timers.delays());
          t.p.unmount(); await t.timers.fire(); await t.visibility(false);
          out.push(t.calls.length, t.timers.delays(), t.host.childNodes.length); return out;""")
        self.assertEqual(r, [1, [5000], 2, [], 2, 3, [5000], 3, [], 0])

    def test_web_machine_page_late_answer_after_unmount_is_dropped(self):
        r = self.js("""let go; const t = await page(undefined, { fetch: () => new Promise((ok) => { go = ok; }) });
          t.p.unmount(); go({ ok: true, status: 200, json: async () => DOC }); await H.settle();
          return [t.host.childNodes.length, t.timers.delays()];""")
        self.assertEqual(r, [0, []])

    def test_web_machine_page_ranges(self):
        r = self.js("""const t = await page(); t.btn("7 days").click(); await H.settle();
          return [t.calls, t.buttons().slice(0, 4).map((b) => b.getAttribute("aria-pressed")), t.timers.delays().length];""")
        self.assertEqual(r, [[f"{API}?range=2h", f"{API}?range=7d"], ["false", "false", "false", "true"], 1])

    def test_web_machine_page_without_cards_prometheus_or_board(self):
        r = self.js("""const d = clone(DOC); d.ok = false; d.error = "Prometheus does not answer, so the charts are empty.";
          d.now.gpus = []; for (const k of ["cpu", "cpu_temp", "net_in", "nvme_temp", "backup_at", "backup_disk_total"]) d.now[k] = null;
          d.series = { ram: [], cpu: [], cpu_temp: [], net_in: [] };
          const t = await page(d); const out = { err: t.texts("mach-err"), none: t.texts("mach-none").length, gpus: t.host.byClass("mach-gpus")[0].hidden, rows: t.texts("mach-row") };
          d.ok = true; d.error = null; t.srv.doc = d; await t.timers.fire();
          out.cards = t.host.byClass("mach-host")[0].childNodes.filter((c) => !c.hidden).length; out.err2 = t.texts("mach-err");
          t.srv.fail = true; await t.timers.fire(); out.err3 = t.texts("mach-err"); out.again = t.timers.delays(); return out;""")
        self.assertEqual((r["err"], r["none"], r["gpus"]), (["Prometheus does not answer, so the charts are empty."], 4, True))
        self.assertTrue(any("System and work" in x for x in r["rows"]))
        self.assertFalse(any("null" in x or "NaN" in x for x in r["rows"]))
        self.assertEqual((r["cards"], r["err2"], r["again"]), (1, [], [5000]))               # only RAM is known here
        self.assertRegex(r["err3"][0], r"^The board does not answer; these are the readings from \d\d:\d\d\.$")

    def test_web_machine_page_crosshair_mouse_and_keys(self):
        r = self.js("""const t = await page(), plot = t.host.byClass("mach-plot")[1], tip = plot.byClass("mach-tip")[0], out = [tip.hidden];
          plot.dispatch("pointermove", { clientX: 100 + 720 * 60 / 7200 }); out.push(tip.textContent, tip.hidden);
          await t.timers.fire(); out.push(tip.hidden);
          plot.dispatch("pointerleave"); out.push(tip.hidden);
          for (const key of ["ArrowLeft", "ArrowLeft", "Home", "ArrowLeft", "End"]) { plot.dispatch("keydown", { key }); out.push(tip.textContent.split("  ")[1]); }
          plot.dispatch("keydown", { key: "Escape" }); out.push(tip.hidden, plot.getAttribute("tabindex")); return out;""")
        self.assertEqual(r, [True, "08:01  12 %", False, False, True, "14 %", "13 %", "10 %", "10 %", "14 %", True, "0"])

    def test_web_machine_page_line_breaks_at_a_hole(self):
        r = self.js("""return [M.linePath([[0, 0], [10, 5], [50, 10]], 0, 100, 10, 10), M.linePath([], 0, 1, 1, 1), M.niceMax(17), M.niceMax(0)];""")
        self.assertEqual(r, ["M0.0 100.0L58.0 50.0M290.0 0.0h0.1", "", 20, 1])

    def test_web_machine_page_sleep_button_and_copy(self):
        r = self.js("""const t = await page(); const out = {};
          t.btn("Put to sleep").click(); out.during = t.texts("mach-act")[0]; await H.settle(); out.posts = t.posts;
          t.srv.doc.now.services[0].sleep = "asleep"; await t.timers.fire(); out.wake = !!t.btn("Wake up");
          t.srv.doc.now.services[0].sleep = null; await t.timers.fire(); out.none = t.buttons().slice(4).map((b) => b.textContent);
          t.btn("Copy command").click(); await H.settle(); out.copied = t.copied; return out;""")
        self.assertEqual(r["posts"], [["POST", OP, {"op": "sleep"}]])
        self.assertIn("Going to sleep", r["during"])
        self.assertEqual((r["wake"], r["none"], r["copied"]), (True, ["Copy command"], ["sudo x"]))

    def test_web_machine_page_css(self):
        css = re.sub(r"/\*.*?\*/", "", Path(WEB, "machine.css").read_text(), flags=re.S)
        self.assertNotRegex(css, r"@import|url\(|https?:")
        moving = css.split("@media (prefers-reduced-motion:no-preference)")
        self.assertEqual(len(moving), 2)
        self.assertNotRegex(moving[0], r"transition|animation")
        self.assertNotRegex(css, r"\.mach\{[^}]*(?<!min-)(?<!max-)width:\d")


def run_case(cls, name):
    """Runs one method of a class above, with its fixtures, for a test that is called by its bare name."""
    suite, result = unittest.TestSuite([cls(name)]), unittest.TestResult()
    suite.run(result)                                      # a suite: setUpClass too
    assert result.testsRun == 1 and not result.skipped
    assert result.wasSuccessful(), "\n".join(text for _, text in result.errors + result.failures)


def test_web_machine_api_late_backup_reading_is_unknown():
    run_case(Api, "check_api_late_backup_reading_is_unknown")


def test_web_machine_sleep_refused_when_requests_unknown():
    run_case(Sleep, "check_sleep_refused_when_requests_unknown")


def test_web_machine_sleep_reading_begun_before_the_end_is_not_kept():
    run_case(Sleep, "check_sleep_reading_begun_before_the_end_is_not_kept")


def test_web_machine_api_old_card_readings_are_not_now():
    run_case(Api, "check_api_old_card_readings_are_not_now")


def test_web_machine_api_prometheus_switched_off_is_not_down():
    run_case(Api, "check_api_prometheus_switched_off_is_not_down")


def test_web_machine_api_card_history_survives_a_label_change():
    run_case(Api, "check_api_card_history_survives_a_label_change")


if __name__ == "__main__":
    unittest.main()
