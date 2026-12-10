# -*- coding: utf-8 -*-
"""The Terminal tab's banner for this boot's pane restore: GET / POST /api/term/restore (`webterm_restore`, on a board
server on a thread: tests/term_helpers.py's ServerBase) and the banner (`web/term_restore.js`, in the fake-DOM harness
of tests/test_web_terminal.py). Hermetic: a scratch CCBRIDGE_HOME, a fake bootinfo, no pane is ever started."""
import json
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from term_helpers import ServerBase  # noqa: E402

from ccbridge import termrestore, webterm  # noqa: E402

URL = "/api/term/restore"
BOOT = 1_765_000_000.0


class FakeBoot:
    """bootinfo's read / update / boot_ts on a scratch boot.json (the restore logic itself is termrestore's)."""

    def __init__(self, home):
        self.p = Path(home) / "boot.json"

    def boot_ts(self):
        return BOOT

    def read(self):
        try:
            return json.loads(self.p.read_text())
        except (OSError, ValueError):
            return {}

    def update(self, fn):
        d = self.read()
        out = fn(d)
        d = d if out is None else out
        self.p.write_text(json.dumps(d))
        return d


class RestoreApi(ServerBase):
    def setUp(self):
        super().setUp()
        self.boot = FakeBoot(self.home)
        self.boot.update(lambda d: d.update(hold_until=BOOT + 220, panes={
            "boot_ts": BOOT, "waiting": "hold window until 10:03",
            "queue": [{"key": "k1", "repo": "ccbridge", "pane": 1, "state": "pending", "why": "", "at": None},
                      {"key": "k1", "repo": "ccbridge", "pane": 0, "state": "started", "why": "", "at": BOOT + 9}]}))
        for p in (mock.patch.object(termrestore, "bootinfo", self.boot),
                  mock.patch.object(termrestore, "_now", lambda: BOOT + 100)):
            p.start()
            self.addCleanup(p.stop)

    def get(self, **headers):
        st, h, b = self.req(URL, "GET", headers=self.auth(**headers))
        return st, h, json.loads(b) if b else None

    def test_restore_banner_api_get_shape(self):
        st, h, doc = self.get()
        self.assertEqual(st, 200, doc)
        self.assertEqual(doc, termrestore.status())
        self.assertEqual(set(doc), {"boot_ts", "hold_until", "held", "waiting", "queue", "started"})
        self.assertEqual(doc["queue"][0], {"repo": "ccbridge", "pane": 1, "state": "pending", "why": ""})
        self.assertEqual((doc["hold_until"], doc["started"], doc["held"]), (BOOT + 220, 1, None))
        self.assertEqual(h["cache-control"], "no-store")

    def test_restore_banner_api_get_reads_status_only(self):
        with mock.patch.object(termrestore, "status", return_value={"queue": []}) as s, \
                mock.patch.object(termrestore, "hold") as hd, mock.patch.object(termrestore, "go") as g:
            st, _, doc = self.get()
        self.assertEqual((st, doc), (200, {"queue": []}))
        s.assert_called_once_with()
        hd.assert_not_called()
        g.assert_not_called()

    def test_restore_banner_api_post_hold_and_go_call_them(self):
        for act, name in (("hold", "hold"), ("go", "go")):
            with self.subTest(act=act), mock.patch.object(termrestore, name, return_value={"x": act}) as fn:
                st, doc = self.post(URL, {"action": act})
                self.assertEqual((st, doc), (200, {"x": act}))
                fn.assert_called_once_with("board")

    def test_restore_banner_api_post_hold_then_go_real(self):
        st, doc = self.post(URL, {"action": "hold"})
        self.assertEqual(st, 200, doc)
        self.assertEqual(doc["held"]["by"], "board")
        self.assertEqual(self.boot.read()["held"]["by"], "board")
        st, doc = self.post(URL, {"action": "go"})
        self.assertEqual(st, 200, doc)
        self.assertIsNone(doc["held"])
        self.assertEqual(self.boot.read()["go"]["by"], "board")
        self.assertEqual(doc["hold_until"], BOOT + 100)                # the hold window ended now

    def assert_nothing(self, before, hd, g):
        hd.assert_not_called()
        g.assert_not_called()
        self.assertEqual(self.boot.p.read_text(), before)

    def test_restore_banner_api_refusals_write_nothing(self):
        before = self.boot.p.read_text()
        cases = [({"X-CCB-Token": "wrong"}, {"action": "hold"}), ({"Origin": "http://evil.example"}, {"action": "go"}),
                 ({"Cookie": "x=forged"}, {"action": "go"}), ({}, {"action": "stop"}), ({}, {"action": ["go"]}),
                 ({}, {}), ({}, ["go"]), ({}, {"action": "go", "pad": "x" * (webterm.BODY_MAX + 10)})]
        for headers, body in cases:
            with self.subTest(headers=headers, body=str(body)[:40]), \
                    mock.patch.object(termrestore, "hold") as hd, mock.patch.object(termrestore, "go") as g:
                st, doc = self.post(URL, body, **headers)
                self.assertIn(st, (400, 401, 403, 413), doc)
                self.assert_nothing(before, hd, g)
        with mock.patch.object(termrestore, "hold") as hd, mock.patch.object(termrestore, "go") as g:
            st, _, _ = self.req(URL, "POST", body={"action": "go"}, headers={"Origin": self.origin, "X-CCB-Token": self.token})
            self.assertEqual(st, 401)                                  # no cookie
            st, _, _ = self.req(URL, "POST", body={"action": "go"}, headers={"Origin": self.origin, "Cookie": self.cookie})
            self.assertEqual(st, 403)                                  # no token
            st, _, _ = self.req(URL, "POST", body={"action": "go"}, host="evil.example", headers=self.auth())
            self.assertNotEqual(st, 200)                               # a foreign Host
            st, _, _ = self.req(URL, "POST", body=b"{not json", headers=self.auth())
            self.assertEqual(st, 400)
            self.assert_nothing(before, hd, g)

    def test_restore_banner_api_get_refusals(self):
        for headers in ({"X-CCB-Token": "wrong"}, {"Origin": "http://evil.example"}, {"Cookie": "x=forged"}):
            with self.subTest(headers=headers):
                st, _, doc = self.get(**headers)
                self.assertIn(st, (401, 403))
                self.assertNotIn("queue", doc)
        st, _, _ = self.req(URL, "GET", headers={"Origin": self.origin, "Cookie": self.cookie})
        self.assertEqual(st, 403)                                      # no token
        st, h, _ = self.req(URL, "PUT", headers=self.auth())
        self.assertIn(st, (405, 501))

    def test_restore_banner_api_status_raises_500(self):
        with mock.patch.object(termrestore, "status", side_effect=OSError("disk")):
            st, _, doc = self.get()
        self.assertEqual((st, doc), (500, {"error": "pane restore: OSError"}))
        with mock.patch.object(termrestore, "go", side_effect=ValueError("x")):
            st, doc = self.post(URL, {"action": "go"})
        self.assertEqual(st, 500)
        self.assertNotIn("Traceback", json.dumps(doc))


# ---------------------------------------------------------------------------------------------- the banner (fake DOM)
import os  # noqa: E402
import re  # noqa: E402
import unittest  # noqa: E402

from test_web_terminal import NODE, WEB, run_node  # noqa: E402

# the banner's state as a JSON-able value: null (no banner), else its texts and buttons
UI = """
const B = (t) => { const b = t.page().byClass("trestore")[0]; if (!b) return null;
  const one = (c) => { const e = b.byClass(c)[0]; return e ? e.textContent : null; };
  return {when: one("trwhen"), panes: one("trpanes"), why: one("trwhy"), err: one("tbad"),
          buttons: b.findAll((e) => e.tagName === "BUTTON").map((e) => e.textContent),
          grid: t.page().byClass("term")[0].className}; };
const click = async (t, label) => { t.page().byClass("trestore")[0].findAll((e) => e.tagName === "BUTTON" && e.textContent === label)[0].click(); await t.settle(); };
const now = Date.now() / 1000;
const tick4 = async (t) => { for (let i = 0; i < 4; i++) { await t.timers.fire(); await t.settle(); } };   // a quiet banner reads every 4th tick
const Q = (repo, pane, state, why) => ({repo, pane, state, why: why || ""});
const HM = (ts) => { const d = new Date(ts * 1000); return String(d.getHours()).padStart(2, "0") + ":" + String(d.getMinutes()).padStart(2, "0"); };
"""


@unittest.skipIf(NODE is None, "node not installed")
class RestoreBannerUi(unittest.TestCase):
    def ui(self, body):
        return run_node(UI + body)

    def test_restore_banner_ui_hold_window_shows_when_panes_why_and_both_buttons(self):
        out = self.ui("""
          const t = await H.boot({hash: "#/terminal"});
          t.ts.restore = {boot_ts: now - 60, hold_until: now + 120, held: null, started: 0,
            waiting: "hold window until " + HM(now + 120), queue: [Q("ccbridge", 1, "pending"), Q("mast", 0, "starting")]};
          await tick4(t);
          return {b: B(t), hm: HM(now + 120)};
        """)
        self.assertEqual(out["b"], {"when": "Next start at " + out["hm"], "panes": "ccbridge pane 1, mast pane 0 (starting)",
                                    "why": "Waiting: hold window until " + out["hm"], "err": "",
                                    "buttons": ["Hold", "Start now"], "grid": "term trs"})

    def test_restore_banner_ui_hidden_without_news(self):
        out = self.ui("""
          const t = await H.boot({hash: "#/terminal/mast"});
          const seen = [B(t)];                                         // no restore route (an older server): 404
          t.ts.restore = {boot_ts: now - 9000, hold_until: now - 8000, held: null, waiting: null, started: 2,
            queue: [Q("ccbridge", 1, "started"), Q("mast", 0, "started")]};
          await t.go("#/"); await t.go("#/terminal/mast");               // long done: nothing to say
          seen.push(B(t));
          t.ts.restore = {boot_ts: now - 60, hold_until: null, held: {by: "cli", ts: now, why: "held by cli"}, waiting: null, queue: []};
          for (let i = 0; i < 4; i++) { await t.timers.fire(); await t.settle(); }
          seen.push(B(t));                                             // held, but no pane to restore
          t.ts.fail["/api/term/restore"] = "boom";
          for (let i = 0; i < 4; i++) { await t.timers.fire(); await t.settle(); }
          seen.push(B(t), t.page().byClass("term")[0].className);
          return seen;
        """)
        self.assertEqual(out, [None, None, None, None, "term"])

    def test_restore_banner_ui_buttons_per_state(self):
        out = self.ui("""
          const t = await H.boot({hash: "#/terminal"});
          const seen = [];
          const set = async (st) => { t.ts.restore = Object.assign({boot_ts: now - 60, hold_until: now - 5, held: null, waiting: null}, st);
            await tick4(t); seen.push(B(t)); };
          await set({waiting: "a whole test suite runs", queue: [Q("ccbridge", 2, "pending")]});
          await set({waiting: "memory: 1.2 GB free", queue: [Q("ccbridge", 2, "pending")]});
          await set({waiting: "boot loop (3 boots in 20 min); ~/ccbridge/bin/ccbridge term restore --go starts them", queue: [Q("ccbridge", 2, "pending")]});
          await set({held: {by: "board", ts: now, why: "held by board"}, queue: [Q("ccbridge", 2, "pending")]});
          await set({queue: [Q("ccbridge", 2, "held", "ps could not look for 30 min; ccbridge term restore --go starts it")]});
          await set({queue: [Q("ccbridge", 2, "pending")]});
          return seen.map((b) => [b.when, b.why, b.buttons]);
        """)
        self.assertEqual(out, [
            ["Next start when this clears", "Waiting: a whole test suite runs", ["Hold"]],
            ["Next start when this clears", "Waiting: memory: 1.2 GB free", ["Hold", "Start now"]],
            ["Next start when this clears", "Waiting: boot loop (3 boots in 20 min)", ["Hold", "Start now"]],
            ["Held: nothing starts until Start now", "Waiting: held by board", ["Start now"]],
            ["Held: 1 pane waits for Start now", "Waiting: ps could not look for 30 min", ["Start now"]],
            ["Starting now", "", ["Hold"]]])

    def test_restore_banner_ui_hold_and_start_now_post_then_show_the_answer(self):
        out = self.ui("""
          const t = await H.boot({hash: "#/terminal"});
          t.ts.restore = {boot_ts: now - 60, hold_until: now + 100, held: null, waiting: "hold window until 10:00", started: 0,
            queue: [Q("ccbridge", 1, "pending")]};
          await tick4(t);
          await click(t, "Hold");
          const held = B(t);
          await click(t, "Start now");
          const gone = B(t);
          const posts = t.ts.log.filter((l) => l.path === "/api/term/restore" && l.method === "POST").map((l) => [l.body, l.token === H.TOKEN]);
          t.ts.fail["/api/term/restore"] = "boom";
          t.ts.restore = Object.assign({}, t.ts.restore, {held: {by: "cli", ts: now, why: "held by cli"}});
          delete t.ts.fail["/api/term/restore"];
          await t.timers.fire(); await t.settle();
          t.ts.fail["/api/term/restore"] = "boom";
          await click(t, "Start now");
          return {held: held.buttons, gone: [gone.when, gone.buttons], posts, failed: B(t)};
        """)
        self.assertEqual(out["held"], ["Start now"])
        self.assertEqual(out["gone"], ["Starting now", ["Hold"]])                 # go: the window ends, Hold stays
        self.assertEqual(out["posts"], [[{"action": "hold"}, True], [{"action": "go"}, True]])
        self.assertEqual(out["failed"]["err"], "Start now failed: boom")
        self.assertEqual(out["failed"]["buttons"], ["Start now"])                 # still held: the button stays

    def test_restore_banner_ui_recent_starts_then_gone(self):
        out = self.ui("""
          const t = await H.boot({hash: "#/terminal"});
          t.ts.restore = {boot_ts: now - 60, hold_until: now - 30, held: null, waiting: null, queue: [Q("ccbridge", 1, "pending"), Q("mast", 0, "pending")]};
          await tick4(t);
          t.ts.restore = Object.assign({}, t.ts.restore, {started: 1, queue: [Q("ccbridge", 1, "started"), Q("mast", 0, "failed"), Q("labhand", 2, "skipped")]});
          await t.timers.fire(); await t.settle();
          const recent = B(t);
          const real = Date.now;
          Date.now = () => real() + 301 * 1000;
          for (let i = 0; i < 4; i++) { await t.timers.fire(); await t.settle(); }
          Date.now = real;
          return {recent, later: B(t)};
        """)
        self.assertEqual(out["recent"]["when"], "Restored: 1 pane started")
        self.assertEqual(out["recent"]["panes"], "ccbridge pane 1, mast pane 0 (failed)")
        self.assertEqual(out["recent"]["buttons"], [])
        self.assertIsNone(out["later"])

    def test_restore_banner_ui_text_set_as_text(self):
        out = self.ui("""
          const t = await H.boot({hash: "#/terminal"});
          const evil = "<img src=x onerror=alert(1)>";
          t.ts.restore = {boot_ts: now - 60, hold_until: null, held: {by: evil, ts: now, why: evil}, waiting: evil,
            queue: [Q(evil, 1, "pending", evil)]};
          await tick4(t);
          const b = t.page().byClass("trestore")[0];
          return {b: B(t), tags: b.findAll(() => true).map((e) => e.tagName).filter((x) => x).sort(), evil};
        """)
        self.assertEqual(out["b"]["panes"], out["evil"] + " pane 1")
        self.assertEqual(out["b"]["why"], "Waiting: " + out["evil"])
        self.assertNotIn("IMG", out["tags"])
        src = open(os.path.join(WEB, "term_restore.js"), encoding="utf-8").read()
        self.assertIsNone(re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write", src))

    def test_restore_banner_ui_rides_the_tab_poll(self):
        """No timer of its own: the reads come on the Terminal tab's 15 s poll; while quiet only every 4th tick."""
        out = self.ui("""
          const t = await H.boot({hash: "#/terminal"});
          const reads = () => t.ts.log.filter((l) => l.path === "/api/term/restore").length;
          const first = reads();
          const delays = t.timers.delays();
          t.ts.restore = {boot_ts: now - 60, hold_until: null, held: null, waiting: null, queue: []};
          const quiet = [];
          for (let i = 0; i < 8; i++) { await t.timers.fire(); await t.settle(); quiet.push(reads()); }
          t.ts.restore.queue = [Q("ccbridge", 1, "pending")];
          await tick4(t);
          const busy = reads();
          for (let i = 0; i < 3; i++) { await t.timers.fire(); await t.settle(); }
          return {first, delays, quiet, busy, after: reads() - busy, all: t.timers.delays()};
        """)
        self.assertEqual(out["first"], 1)                                     # at once when the tab shows
        self.assertEqual(sorted(out["all"]), sorted(out["delays"]))          # no timer added (the board's own + the tab's)
        self.assertEqual(out["quiet"], [1, 1, 1, 2, 2, 2, 2, 3])              # nothing to say: every 4th tick
        self.assertEqual(out["after"], 3)                                     # news: every tick
