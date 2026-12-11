# -*- coding: utf-8 -*-
"""T1: a stopped pane's last screen is drawn at the size the pane had (no scattered text, no column split).

Cause: Claude Code draws cursor-addressed frames for its PTY's size; the stopped view wrote them into a page
terminal fitted to the card (another width), so rows wrapped and moves landed in the wrong cells. Now the host
records the size with the ring (`termframe.Sizes`, state.json "sizes"), `webterm.bridge` sends size text frames
between the replay's parts (`termframe.view_parts`) and the page resizes before writing on (`term_conn.view`).
Synthetic streams only: never a real pane, never ~/.ccbridge/term; no process is signalled (signal_pid, kill_tree
faked)."""
import base64
import json
import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ccbridge import proctree, ptyhost, termframe, termsess, webterm  # noqa: E402
from test_stopped_frame import EXIT, FakeWS, H  # noqa: E402
from test_web_terminal import run_node  # noqa: E402

E = b"\x1b"
ENTER = E + b"[?1049h"


def claude_frame(cols, rows, n):
    """A Claude-like full redraw for a `cols` x `rows` terminal: a box drawn by absolute cursor moves, right-aligned
    text, a status line at the bottom row (shape of Claude Code's UI, synthetic text)."""
    out = ["\x1b[?2026h\x1b[H", "\x1b[1;1H\u256d" + "\u2500" * (cols - 2) + "\u256e"]
    for r in range(2, rows - 2):
        out.append("\x1b[%d;1H\u2502 frame %d row %d\x1b[K\x1b[%d;%dH\u2502" % (r, n, r, r, cols))
    out.append("\x1b[%d;1H\u2570" % (rows - 2) + "\u2500" * (cols - 2) + "\u256f")
    out.append("\x1b[%d;1H  auto mode on\x1b[K\x1b[%d;%dHctx 42%%\x1b[?2026l" % (rows, rows, cols - 7))
    return "".join(out).encode()


def expected_screen(cols, rows, n):
    lines = ["╭" + "─" * (cols - 2) + "╮"]
    for r in range(2, rows - 2):
        head = "│ frame %d row %d" % (n, r)
        lines.append(head + " " * (cols - 1 - len(head)) + "│")
    lines.append("╰" + "─" * (cols - 2) + "╯")
    lines.append("")
    lines.append("  auto mode on" + " " * (cols - 8 - len("  auto mode on")) + "ctx 42%")
    return lines


class FakeChild:
    pid, returncode = 999999, 0


def host_run(spec, steps):
    """A Host driven by `steps` ("o", bytes) / ("r", cols, rows) without a child: a real PTY pair for the resize
    ioctl, nothing signalled; -> state.json after its finish."""
    d = tempfile.mkdtemp(prefix="ccb-size-")
    master, slave = os.openpty()
    h = ptyhost.Host(d, dict(spec, sock=os.path.join(d, "s")))
    h.master, h.pid, h.child, h.tag, h.state = master, FakeChild.pid, FakeChild(), "t", {}
    h.lsock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        with mock.patch.object(proctree, "signal_pid") as sig, mock.patch.object(proctree, "kill_tree"):
            for st in steps:
                if st[0] == "o":
                    h.output(st[1])
                else:
                    h.resize(json.dumps({"cols": st[1], "rows": st[2]}).encode())
            with self_raises(SystemExit):
                h.finish("stopped")
        assert sig.call_count <= len(steps)
        return json.loads(Path(d, "state.json").read_text()), Path(d, "replay.bin").read_bytes()
    finally:
        os.close(slave)
        for n in os.listdir(d):
            os.unlink(os.path.join(d, n))
        os.rmdir(d)


class self_raises:
    def __init__(self, exc):
        self.exc = exc

    def __enter__(self):
        return self

    def __exit__(self, t, v, tb):
        if t is None:
            raise AssertionError(f"{self.exc.__name__} not raised")
        return issubclass(t, self.exc)


def bridge_parts(replay, state):
    ws = FakeWS()
    with mock.patch.object(termsess, "attach", return_value=None), \
            mock.patch.object(termsess, "replay", return_value=replay), \
            mock.patch.object(termsess, "pane_path", return_value=Path("/nonexistent-ccb")), \
            mock.patch.object(termsess, "read_state", return_value=state), \
            mock.patch.object(termsess, "status", return_value={"state": "stopped", "exit_code": 0}):
        webterm.bridge(H(), ws, "k", 2)
    return ws


class Recorded(unittest.TestCase):
    def test_stopped_view_size_recorded_and_resized(self):
        st, ring = host_run({"cols": 120, "rows": 40}, [
            ("o", b"a" * 1000), ("r", 100, 30), ("o", b"b" * 500),
            ("r", 90, 20), ("r", 95, 25),                      # two resizes, nothing drawn between: the last counts
            ("o", b"c" * 10), ("r", 95, 25), ("o", b"d")])
        self.assertEqual(st["state"], "stopped")
        self.assertEqual(st["sizes"], [[0, 120, 40], [1000, 100, 30], [1500, 95, 25], [1510, 95, 25]])
        self.assertEqual(len(ring), 1511)
        self.assertEqual(termframe.sizes_of(st), st["sizes"])

    def test_stopped_view_size_ring_overflow_keeps_size_at_its_start(self):
        st, ring = host_run({"cols": 120, "rows": 40}, [
            ("o", b"a" * 1000), ("r", 100, 30), ("o", b"b" * ptyhost.RING), ("r", 80, 24), ("o", b"c" * 100)])
        self.assertEqual(len(ring), ptyhost.RING)
        self.assertEqual(st["sizes"], [[0, 100, 30], [ptyhost.RING - 100, 80, 24]])

    def test_stopped_view_size_bad_resize_not_recorded(self):
        st, _ = host_run({"cols": 120, "rows": 40}, [("o", b"x"), ("r", "wide", 3), ("r", True, 3), ("o", b"y"),
                                                     ("r", 5000, 1), ("o", b"z")])
        self.assertEqual(st["sizes"], [[0, 120, 40], [2, 1000, 2]])   # clamped as the PTY got it (winsize)

    def test_stopped_view_size_sizes_of_rejects_malformed(self):
        for bad in (None, [], "x", [[0, 80]], [[0, 80, 1]], [[5, 80, 24], [1, 80, 24]], [[0, True, 24]],
                    [[0, 80.0, 24]], [[0, 80, 24]] * (termframe.Sizes.MAX_SIZES + 1)):
            self.assertEqual(termframe.sizes_of({"sizes": bad}), [], bad)
        self.assertEqual(termframe.sizes_of([]), [])


class Sent(unittest.TestCase):
    def test_stopped_view_size_bridge_sends_size_before_bytes(self):
        f1, f2 = claude_frame(120, 40, 1), claude_frame(100, 30, 2)
        data = b"$ claude\r\n" + ENTER + f1 + f2 + EXIT
        sizes = [[0, 120, 40], [len(data) - len(EXIT) - len(f2), 100, 30], [len(data) - 3, 80, 24]]
        ws = bridge_parts(data, {"state": "stopped", "sizes": sizes})
        self.assertEqual(b"".join(ws.out), termframe.last_frame(data))   # the same bytes as before, cut
        texts = [json.loads(t) for t in ws.text]
        self.assertEqual(texts[:2], [{"type": "size", "cols": 120, "rows": 40},
                                     {"type": "size", "cols": 100, "rows": 30}])
        self.assertEqual(texts[2]["type"], "exit")                       # the resize after the frame: not sent
        self.assertTrue(ws.out[0].endswith(f1) and ws.out[1].startswith(f2))

    def test_stopped_view_size_without_record_unchanged(self):
        data = ENTER + claude_frame(120, 40, 1) + EXIT
        for st in ({}, {"sizes": "junk"}):
            ws = bridge_parts(data, st)
            self.assertEqual(b"".join(ws.out), termframe.last_frame(data))
            self.assertEqual([json.loads(t)["type"] for t in ws.text], ["exit"])

    def test_stopped_view_size_cut_ring_starts_at_last_enter(self):
        f1, f2 = claude_frame(120, 40, 1), claude_frame(100, 30, 2)
        head = b"junk" + E + b"[12;"                                   # the ring cut mid redraw
        rest = (b"x" * (ptyhost.RING - len(head) - 2 * len(ENTER) - len(f1) - len(f2) - len(EXIT)))
        data = head + rest + ENTER + f1 + ENTER + f2 + EXIT
        self.assertEqual(len(data), ptyhost.RING)
        at = data.rindex(ENTER)
        parts = termframe.view_parts(data, [[0, 120, 40], [at + len(ENTER), 100, 30]], cut_ring=True)
        self.assertEqual(parts[0], json.dumps({"type": "size", "cols": 120, "rows": 40}))
        self.assertEqual(parts[1], ENTER)                              # from the last enter, nothing before
        self.assertEqual(json.loads(parts[2])["cols"], 100)
        self.assertEqual(b"".join(p for p in parts if isinstance(p, bytes)), termframe.last_frame(data)[at:])
        # not cut (the whole session is in the ring): all of it, as before
        short = b"$ claude\r\n" + ENTER + f2 + EXIT
        self.assertEqual(termframe.view_parts(short, [], cut_ring=False), [termframe.last_frame(short)])


class Prelude(unittest.TestCase):
    """Review F2: a restart hands the old session to the new host as its prelude; it keeps the size it was drawn at."""

    def host_start(self, spec):
        d = tempfile.mkdtemp(prefix="ccb-pre-")
        master, slave = os.openpty()
        h = ptyhost.Host(d, dict(spec, argv=["true"], cwd=d, env={}, sock=os.path.join(d, "s")))
        try:
            with mock.patch.object(ptyhost, "spawn", return_value=(FakeChild.pid, master)), \
                    mock.patch.object(ptyhost, "proc_info", return_value=None), \
                    mock.patch.object(proctree, "ps_table", return_value={}), \
                    mock.patch.object(proctree, "signal_pid"), mock.patch.object(proctree, "kill_tree"):
                h.start()
                h.output(b"new")
                with self_raises(SystemExit):
                    h.finish("stopped")
            return json.loads(Path(d, "state.json").read_text()), Path(d, "replay.bin").read_bytes()
        finally:
            os.close(slave)
            for n in os.listdir(d):
                os.unlink(os.path.join(d, n))
            os.rmdir(d)

    def test_stopped_view_size_prelude_keeps_its_size(self):
        old = b"$ claude\r\n" + ENTER + claude_frame(120, 40, 1)
        pre = base64.b64encode(old).decode()
        st, ring = self.host_start({"cols": 80, "rows": 24, "prelude": pre, "prelude_sizes": [[0, 120, 40]]})
        self.assertEqual(st["sizes"], [[0, 120, 40], [len(old), 80, 24]])
        self.assertEqual(ring, old + b"new")
        st, _ = self.host_start({"cols": 80, "rows": 24, "prelude": pre})          # an older caller: as spawned
        self.assertEqual(st["sizes"], [[0, 80, 24]])
        st, _ = self.host_start({"cols": 80, "rows": 24, "prelude": pre, "prelude_sizes": [[0, 1, 40]]})   # bad
        self.assertEqual(st["sizes"], [[0, 80, 24]])

    def test_stopped_view_size_prelude_cut_shifts_sizes(self):
        z = termframe.Sizes(80, 24)
        data = b"a" * 100 + b"b" * 100 + b"c" * 50
        kept = z.prelude(data, 120, [[0, 120, 40], [100, 100, 30], [200, 90, 20]])
        self.assertEqual(kept, data[-120:])
        self.assertEqual(z.log, [[0, 100, 30], [70, 90, 20], [120, 80, 24]])   # the size at the cut holds at 0
        z.resize(120, 120, 70, 20)                       # the page's first resize, before new output: replaces
        self.assertEqual(z.log, [[0, 100, 30], [70, 90, 20], [120, 70, 20]])
        z = termframe.Sizes(90, 20)
        z.prelude(data, 120, [[0, 120, 40], [130, 90, 20]])  # the cut falls on a resize; old last size = spawn size
        self.assertEqual(z.log, [[0, 90, 20]])
        self.assertEqual(termframe.Sizes(80, 24).prelude(b"", 120, [[0, 120, 40]]), b"")

    def test_stopped_view_size_start_passes_old_sizes(self):
        home = tempfile.mkdtemp(prefix="ccb-home-")
        seen = {}

        def popen(*a, **k):
            seen.update(json.loads((Path(k["cwd"]) / "spec.json").read_text()))
            raise RuntimeError("stop here")

        try:
            with mock.patch.dict(os.environ, {"CCBRIDGE_HOME": home}):
                d = termsess.pane_dir("k", 0)
                ptyhost.write_json(str(d / "state.json"), {"state": "stopped", "sizes": [[0, 120, 40], [9, 100, 30]]})
                with mock.patch.object(termsess.subprocess, "Popen", side_effect=popen), \
                        mock.patch.object(termsess, "pane_command",
                                          return_value={"argv": ["true"], "cwd": home, "env": {}}):
                    with self.assertRaises(RuntimeError):
                        termsess.start("k", home, 0, prelude=b"old screen")
                    self.assertEqual(seen["prelude_sizes"], [[0, 120, 40], [9, 100, 30]])
                    ptyhost.write_json(str(d / "state.json"), {"state": "stopped", "sizes": [[0, 120, 40]]})
                    with self.assertRaises(RuntimeError):
                        termsess.start("k", home, 0)                                # no prelude: no sizes
                    self.assertEqual(seen["prelude_sizes"], [])
        finally:
            import shutil
            shutil.rmtree(home, ignore_errors=True)


PRE = """
  const p = (s, c) => ({state: s, exit_code: c === undefined ? null : c});
  const PANES = {mast: [null, p("running"), p("stopped")]};
  const card = (t, n) => t.split().find((x) => x.k === "pane" + n).c;
  const sock = (t, n) => t.WS.all.filter((w) => w.url.endsWith("pane=" + n));
  const termOf = (t, n) => { const c = card(t, n); return t.xt().filter((x) => !x.disposed).find((x) => {
    let e = x.el; while (e && e !== c) e = e.parentNode; return e === c; }); };
  const wait = async (t) => { for (let i = 0; i < 20; i++) { await new Promise((r) => setTimeout(r, 5)); await t.settle(); } };
  const send = (w, parts) => { for (const x of parts) {
    if (x.t !== undefined) w.recv(x.t); else w.fire("message", {data: new Uint8Array(Buffer.from(x.b, "base64")).buffer}); } };
"""


def js_parts(parts):
    return json.dumps([{"t": x} if isinstance(x, str) else {"b": base64.b64encode(x).decode()} for x in parts])


class Page(unittest.TestCase):
    def test_stopped_view_size_page_resizes_before_writing(self):
        out = run_node(PRE + """
          const t = await H.boot({hash: "#/terminal/mast", panes: PANES});
          await t.openAll();
          const v2 = sock(t, 2)[0], x = termOf(t, 2);
          const fits = x.fits || 0;
          v2.recv('{"type":"size","cols":120,"rows":40}'); v2.bin("A");
          v2.recv('{"type":"size","cols":100,"rows":30}'); v2.bin("B");
          v2.recv('{"type":"size","cols":"x","rows":30}');       // malformed: ignored
          v2.recv('{"type":"exit","code":null}'); v2.drop();
          await wait(t);
          x.el._size = [70, 20];
          for (const ro of t.RO ? t.RO.all : []) ro.trigger();
          for (let i = 0; i < 3; i++) await t.timers.fire();      // the card resized: no fit reflows the replay
          const body = card(t, 2).byClass("tbody")[0];
          const fixed = [x.cols, x.rows, (x.fits || 0) - fits, body.getAttribute("data-fixed")], text = x.out.join("");
          t.btn(card(t, 2), "Start").click(); await t.settle(); await t.openAll();
          return {resizes: x.resizes, text, fixed, started: [x.cols, x.rows, body.getAttribute("data-fixed")],
                  sent: sock(t, 2)[1].sent.filter((m) => m.type === "resize")};
        """)
        self.assertEqual(out["resizes"], [[120, 40], [100, 30]])
        self.assertEqual(out["text"], "AB")
        self.assertEqual(out["fixed"], [100, 30, 0, "1"])              # the card scrolls (board.css)
        self.assertEqual(out["started"], [70, 20, ""])                 # a start fits the card again
        self.assertEqual(out["sent"], [{"type": "resize", "cols": 70, "rows": 20}])

    def test_stopped_view_size_claude_redraw_not_scattered(self):
        # a session drawn at 120 x 40, then the pane resized to 100 x 30 and redrawn; the page's card is 80 x 24
        f1, f2 = claude_frame(120, 40, 1), claude_frame(100, 30, 2)
        data = b"$ claude\r\n" + ENTER + f1 + f2 + EXIT
        sizes = [[0, 120, 40], [len(data) - len(EXIT) - len(f2), 100, 30]]
        sized = termframe.view_parts(data, sizes)
        plain = termframe.view_parts(data, [])                          # what main sent: no size
        out = run_node(PRE + """
          const res = {};
          for (const [name, parts] of [["sized", %s], ["plain", %s]]) {
            const t = await H.boot({hash: "#/terminal/mast", panes: PANES, realXterm: true});
            await t.openAll();
            const v2 = sock(t, 2)[0], x = termOf(t, 2);
            send(v2, parts); v2.recv('{"type":"exit","code":null}'); v2.drop();
            await wait(t);
            res[name] = {size: [x.real.cols, x.real.rows], screen: x.screen()};
          }
          return res;
        """ % (js_parts(sized), js_parts(plain)))
        self.assertEqual(out["sized"]["size"], [100, 30])
        self.check_screens(out)

    def test_stopped_view_size_eureka_card_same_replay(self):
        f1 = claude_frame(120, 40, 1)
        data = ENTER + f1 + EXIT
        parts = termframe.view_parts(data, [[0, 120, 40]])
        from test_web_eureka_tab import EJS
        out = run_node(EJS + PRE + """
          const t = await boot([row({pid: "e:mast/p2", owner: "mast/p2", label: "pane 2", state: "stopped"})], {realXterm: true});
          await t.go("#/eureka"); await t.openAll();
          const v = t.WS.all.filter((w) => w.url.endsWith("pane=" + encodeURIComponent("e:mast/p2")))[0];
          const x = t.liveX()[0];
          send(v, %s); v.recv('{"type":"exit","code":null}'); v.drop();
          await wait(t);
          return {size: [x.real.cols, x.real.rows], screen: x.screen().map((l) => l.trimEnd()), sent: v.sent.length};
        """ % js_parts(parts))
        self.assertEqual(out["size"], [120, 40])
        self.assertEqual(out["screen"], expected_screen(120, 40, 1))
        self.assertEqual(out["sent"], 0)

    def test_stopped_view_size_live_attach_finds_stopped(self):
        # review F1: pane 1 listed running, its host gone before the live socket reached the server (Stop all, a
        # reconnect after sleep): bridge's stopped branch answers with the sized replay; drawn at 120 x 40, not 80 x 24
        parts = termframe.view_parts(ENTER + claude_frame(120, 40, 1) + EXIT, [[0, 120, 40]])
        out = run_node(PRE + """
          const t = await H.boot({hash: "#/terminal/mast", panes: PANES, realXterm: true});
          await t.openAll();
          const w = sock(t, 1)[0], x = termOf(t, 1);
          const before = w.sent.length;
          send(w, %s); w.recv('{"type":"exit","code":null}'); w.drop();
          await wait(t);
          for (let i = 0; i < 3; i++) await t.timers.fire();      // a fit after the exit: the replay is not reflowed
          return {size: [x.real.cols, x.real.rows], screen: x.screen().map((l) => l.trimEnd()),
                  sent: w.sent.slice(before).filter((m) => m.type === "resize")};
        """ % js_parts(parts))
        self.assertEqual(out["size"], [120, 40])
        self.assertEqual(out["screen"], expected_screen(120, 40, 1))
        self.assertEqual(out["sent"], [])

    def check_screens(self, out):
        shown = {k: [line.rstrip() for line in v["screen"]] for k, v in out.items()}   # trailing blanks: not seen
        self.assertEqual(shown["sized"], expected_screen(100, 30, 2))   # every line in its place
        self.assertEqual(out["plain"]["size"], [80, 24])                 # what main showed: the card's size,
        self.assertNotEqual(shown["plain"][:3], expected_screen(100, 30, 2)[:3])   # the box split and scattered


if __name__ == "__main__":
    unittest.main()
