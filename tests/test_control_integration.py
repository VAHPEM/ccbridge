# -*- coding: utf-8 -*-
"""Stop all / Restart all end to end (plan stopall-1211 T4 item 1, 3): `/api/term/control` (T3, `webterm_control`)
through the real board handler (tests/term_helpers.py's ServerBase: login cookie, `X-CCB-Token`, own Origin) on the
real `stopall` (T1) and `orch_handoff` (T2). Keyword `control_integration`. Hermetic: scratch CCBRIDGE_HOME; only the
process layer is faked, where T1's tests fake it (`stopall_parts.live_*`, a fake utmctl, the memory guard, sleeps) and
below the real `termsess.start` (its Stop all check runs): the launcher's argv and the pane host's spawn and socket;
no real pane, job, suite or VM."""
import json
import os
import shutil
import stat
import subprocess
import sys
import time
import types
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from term_helpers import ServerBase  # noqa: E402

from ccbridge import (bootinfo, jobs, logs, orch_base, orch_comm, orch_handoff, orch_ident, orch_owner,  # noqa: E402
                      proctree, ptyhost, stopall, stopall_parts as sp, stopall_vms, tasks, termrecord, termrestore,
                      termsess)

URL = "/api/term/control"
H = 3600.0
DEAD = 4194000                                   # a pid no process has


class ControlIntegration(ServerBase):
    def setUp(self):
        super().setUp()
        env = {"CCBRIDGE_BEACON_RUNS": str(self.runs)}      # the real `terminal_repos` reads the board's runs root
        drop = ("BEACON_RUN", "BEACON_WATCHDOG", "CLAUDECODE", proctree.TAG_VAR, orch_ident.ENV)
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        for v in drop:
            if v in os.environ:
                old = os.environ.pop(v)
                self.addCleanup(os.environ.__setitem__, v, old)
        utm = self.tmp / "utmctl"                            # lists no VM, exit 0
        utm.write_text("#!/bin/sh\nexit 0\n")
        utm.chmod(utm.stat().st_mode | stat.S_IEXEC)
        self.starts, self.stopped_jobs = [], []
        self.jobs = [{"job": "j1", "task": "t-a"}]

        # the real `termsess.start` runs (its Stop all check included); faked below it: the launcher's argv and the
        # pane host's spawn (`termsess.subprocess` only, never the global Popen) and its socket
        asked, up = [], set()

        def command(repo_path, pane, *, fresh=False, restart=None, **kw):
            asked.append(restart)
            return {"argv": ["claude", (restart or {}).get("handoff") or ""], "cwd": str(repo_path), "env": {}}

        class Host:
            def __init__(self, argv, **kw):
                d = Path(argv[-1])
                rec = json.loads((d / "started.json").read_text())
                self_.starts.append((rec["key"], rec["repo"], rec["pane"], asked.pop() if asked else None))
                up.add(str(d))

            def wait(self, timeout=None):
                return 0

            def kill(self):
                pass

        class Sock:
            def close(self):
                pass
        self_ = self
        fake_sp = types.SimpleNamespace(Popen=Host, TimeoutExpired=subprocess.TimeoutExpired, DEVNULL=subprocess.DEVNULL)
        for obj, name, val in (
                (sp, "live_jobs", lambda: [dict(j) for j in self.jobs if j not in self.stopped_jobs]),
                (sp, "stop_job", lambda x: self.stopped_jobs.append(x) or x),
                (sp, "live_panes", lambda: []), (sp, "live_merge", lambda: []),
                (stopall_vms, "utmctl", lambda cfg: str(utm)),
                (bootinfo, "memory_ok", lambda cfg: (True, "ok")),
                (stopall, "_sleep", lambda s: None), (stopall, "_log", lambda cfg, text, level="info": None),
                (logs, "write", lambda text, **kw: None),
                (orch_base, "_known_pane_hosts", lambda: {}),
                (orch_ident, "worker_above", lambda host_tag=None: False),
                (orch_owner, "pane_hosts", lambda: {}),
                (orch_owner, "boot_ts", lambda: time.time() - 10 * H),
                (orch_comm, "statuses", lambda: {"app:old": {"last_seen": time.time() - 2 * H}}),
                (termsess, "pane_command", command), (termsess, "subprocess", fake_sp),
                (termsess, "connect", lambda d, timeout=2.0: Sock() if str(d) in up else None)):
            q = mock.patch.object(obj, name, val)
            q.start()
            self.addCleanup(q.stop)
        orch_ident.forget()
        self.addCleanup(orch_ident.forget)

    # --- helpers ---------------------------------------------------------------------------------------------------
    def get(self, query=""):
        st, _, b = self.req(URL + query, "GET", headers=self.auth())
        return st, json.loads(b) if b else None

    def orphan(self, title="the stopped plan"):
        return tasks.new_task(title, mode="plan", repo=str(self.repo), workdir=str(self.repo), status="active",
                              owner="app:old")

    def state_file(self):
        p = Path(os.environ["CCBRIDGE_HOME"]) / "stopall.json"
        return p.read_bytes() if p.exists() else None

    # --- tests ------------------------------------------------------------------------------------------------------
    def test_control_integration_get_is_real_status_plus_orphans(self):
        import datetime
        p = self.orphan()
        before = time.time()
        st, doc = self.get()
        self.assertEqual(st, 200)
        real = stopall.status()
        for k in ("state", "stopped", "waiting"):
            self.assertEqual(doc[k], real[k], k)
        self.assertEqual(doc["state"], "running")
        self.assertEqual([o["plan"] for o in doc["orphans"]], [p.id])
        expected = orch_handoff.orphans()
        after = time.time()
        # The two looks take different moments: `last_seen` (and the age in `why`) of an owner whose
        # `last_seen` is stamped at the look moves with the clock. Compare everything else exactly,
        # and the clock-only parts only to within the time between the two looks.
        def clockless(entries):
            out = []
            for o in entries:
                o = dict(o)
                o.pop("last_seen")
                o["why"] = o.pop("why").rsplit(" ", 1)[0]  # drop the age, keep the rest of `why`
                out.append(o)
            return out
        self.assertEqual(clockless(doc["orphans"]), clockless(expected))
        for got, want in zip(doc["orphans"], expected):
            if got["last_seen"] is None or want["last_seen"] is None:
                self.assertEqual(got["last_seen"], want["last_seen"])
            else:
                gap = abs(datetime.datetime.fromisoformat(got["last_seen"]).timestamp()
                          - datetime.datetime.fromisoformat(want["last_seen"]).timestamp())
                self.assertLessEqual(gap, (after - before) + 1, (got, want))  # +1: iso seconds

    def test_control_integration_needs_login_token_origin(self):
        for headers in ({"X-CCB-Token": self.token, "Origin": self.origin},                 # no cookie
                        {"Cookie": self.cookie, "Origin": "http://evil.example"}):
            self.assertNotEqual(self.req(URL, "GET", headers=headers)[0], 200, headers)
        for headers in ({"Cookie": self.cookie, "Origin": self.origin},                     # POST without token
                        {"Cookie": self.cookie, "X-CCB-Token": self.token, "Origin": "http://evil.example"}):
            st, _, _ = self.req(URL, "POST", headers=headers, body={"action": "stop"})
            self.assertIn(st, (400, 401, 403), headers)
        self.assertFalse(stopall.stopped())
        self.assertEqual(self.stopped_jobs, [])

    def test_control_integration_previews_act_on_nothing(self):
        before = self.state_file()
        st, doc = self.get("?preview=stop")
        self.assertEqual(st, 200)
        self.assertEqual(doc["preview"]["stopped"]["jobs"], [{"job": "j1", "task": "t-a"}])
        self.assertEqual(self.stopped_jobs, [])
        self.assertFalse(stopall.stopped())
        st, doc = self.get("?preview=restart")
        self.assertEqual(st, 200)
        self.assertIn("started", doc["preview"])
        self.assertEqual(self.state_file(), before)
        self.assertEqual(self.starts, [])

    def test_control_integration_stop_locks_restart_unlocks(self):
        st, res = self.post(URL, {"action": "stop"})
        self.assertEqual(st, 200, res)
        self.assertEqual(self.stopped_jobs, [{"job": "j1", "task": "t-a"}])
        self.assertTrue(stopall.stopped())
        self.assertEqual(self.get()[1]["state"], "stopped")
        with self.assertRaises(Exception) as job:                         # a job start: the Stop all refusal
            jobs.new_job("hello", "claude", cwd=str(self.repo))
        self.assertIn("restart-all", str(job.exception))
        st, res = self.post("/api/term/start", {"repo": self.key, "pane": 1})   # a pane start through the board
        self.assertNotEqual(st, 200)
        self.assertIn("restart-all", json.dumps(res))
        self.assertEqual(self.starts, [])
        st, res = self.post(URL, {"action": "restart"})
        self.assertEqual(st, 200, res)
        self.assertFalse(stopall.stopped())
        self.assertEqual(self.get()[1]["state"], "running")

    def test_control_integration_restart_adopt_hands_off_listed_orphan(self):
        p = self.orphan()
        self.post(URL, {"action": "stop"})
        st, res = self.post(URL, {"action": "restart", "adopt": [p.id]})
        self.assertEqual(st, 200, res)
        self.assertFalse(stopall.stopped())
        self.assertEqual([(k, n) for k, _, n, _ in self.starts], [(self.key, 1)])
        self.assertIn(p.id, self.starts[0][3]["handoff"])              # first message via the launch argv
        h = tasks.Task(p.dir).data["handoff"]
        self.assertEqual((h["pane"], h["by"]), (1, "board"))
        self.assertIn(p.id, json.dumps(res))

    def test_control_integration_restart_adopt_unlisted_plan_400_changes_nothing(self):
        p = self.orphan()
        self.post(URL, {"action": "stop"})
        before = self.state_file()
        for bad in (["not-a-listed-plan"], [p.id, "not-a-listed-plan"]):
            st, res = self.post(URL, {"action": "restart", "adopt": bad})
            self.assertEqual(st, 400, (bad, res))
            self.assertTrue(stopall.stopped())                         # no restart either
            self.assertEqual(self.state_file(), before)
        self.assertEqual(self.starts, [])
        self.assertNotIn("handoff", tasks.Task(p.dir).data)

    def test_control_integration_restart_count_is_status_waiting(self):
        """The Restart button's count = status()["waiting"]: recorded panes not running (the real termrestore status
        under a fake boot record), never a running one."""
        boot = time.time() - 600
        for n in (1, 2, 3):
            termrecord.note("add", self.key, str(self.repo), n, "running")
            d = termsess.pane_dir(self.key, n)
            ptyhost.write_json(str(d / "state.json"), {"state": "exited", "host_pid": DEAD, "host_start": "x"})
        bootinfo.update(lambda d: d.update(panes={"boot_ts": boot, "waiting": "", "queue": [
            {"key": self.key, "repo": "repo", "pane": n, "state": "pending", "why": "", "at": None}
            for n in (1, 2, 3)]}))
        with mock.patch.object(sp, "pane_runs", lambda e, unknown=True: e["pane"] == 3):   # pane 3's host runs
            st, doc = self.get()
            real = stopall.status()["waiting"]
        self.assertEqual(st, 200)
        self.assertEqual(sorted(w["pane"] for w in doc["waiting"]), [1, 2])
        self.assertEqual(doc["waiting"], real)
        self.assertTrue(termrestore.status() is not None)

    def test_control_integration_restart_preview_names_merge_runner(self):
        """The restart preview's merge runner entry (a queue with work, no runner) reaches the page with its queue and
        count, and the dialog line names them (no empty "merge <repo>" with nothing on the runner)."""
        q = {"repo": str(self.repo), "queue": [{"task": "t1"}, {"task": "t2"}]}
        from ccbridge import mergeq
        with mock.patch.object(mergeq, "names", lambda: ["ccbridge"]), \
                mock.patch.object(mergeq, "read", lambda n: q), mock.patch.object(mergeq, "needs_runner", lambda s: True):
            st, doc = self.get("?preview=restart")
        self.assertEqual(st, 200)
        merge = doc["preview"]["started"]["merge"]
        self.assertEqual(merge, [{"repo": str(self.repo), "batch": None, "queue": "ccbridge", "queued": 2}])
        if not shutil.which("node"):
            self.skipTest("node not installed")
        js = Path(__file__).resolve().parent.parent / "ccbridge" / "web" / "control.js"
        out = subprocess.run(["node", "-e", "const c = require(process.argv[1]); console.log(JSON.stringify("
                              "c.itemLines({merge: JSON.parse(process.argv[2])}, {})))", str(js), json.dumps(merge)],
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout), [f"merge runner {self.repo.name} (queue ccbridge, 2 queued)"])
