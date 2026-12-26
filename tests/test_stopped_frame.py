"""A stopped pane shows its last alternate-screen frame (termframe.last_frame via webterm.bridge), synthetic streams
only: never a real pane, never ~/.ccbridge/term."""
import json
import os
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ccbridge import ptyhost, termframe, termsess, webterm  # noqa: E402
from test_web_terminal import NODE, run_node  # noqa: E402

E = b"\x1b"
ENTER = E + b"[?1049h"
LEAVE = E + b"[?1049l"
FRAME1 = E + b"[H" + E + b"[2J> first frame\r\n" + E + b"[7m status " + E + b"[0m"
FRAME2 = E + b"[H" + E + b"[2J> last frame: the answer\r\n" + E + b"[2m esc to interrupt" + E + b"[0m"
START = (b"$ claude\r\n" + E + b"[?2004h" + ENTER + E + b"[?1000h" + E + b"[?1002h" + E + b"[?1003h"
         + E + b"[?1006h" + E + b"[?1004h" + E + b"[>1u" + E + b"[?25l")
# Claude Code's exit sequence (measured on 10 Dec 2026, synthetic copy of its shape)
EXIT = (E + b"[?1006l" + E + b"[?1003l" + E + b"[?1002l" + E + b"[?1000l" + E + b"[?25h" + E + b"[?1004l"
        + E + b"[<u" + LEAVE + E + b"[>4m" + E + b"[>4m" + E + b"[<u" + E + b"[?2031l" + E + b"[?2004l"
        + E + b"(B\x0f" + E + b"[0m" + E + b"[?1016l" + E + b"[?7h" + E + b"[?25h" + E + b"7" + E + b"[r" + E + b"8")
INPUT_MODES = (b"1000", b"1002", b"1003", b"1006", b"1004", b"2004")


def modes_after(data):
    """{mode: on} for the DEC private modes, kitty push depth and cursor visibility at the end of `data`."""
    import re
    on, kitty = {}, 0
    for m in re.finditer(rb"\x1b\[(\?|>|<|=)?([0-9;]*)([hlu])", data):
        pre, params, fin = m.groups()
        if fin == b"u":
            if pre == b">":
                kitty += 1
            elif pre == b"<":
                kitty = max(0, kitty - int(params or b"1"))
            elif pre == b"=":
                kitty = 0 if params.split(b";")[0] in (b"", b"0") else kitty
            continue
        if pre == b"?":
            for p in params.split(b";"):
                on[p] = fin == b"h"
    return on, kitty


def alt_on(data):
    on, _ = modes_after(data)
    return any(on.get(p) for p in (b"1049", b"1047", b"47"))


class FakeWS:
    def __init__(self):
        self.out, self.text, self.closed, self.ended = [], [], None, threading.Event()

    def send_binary(self, b):
        self.out.append(bytes(b))

    def send_text(self, t):
        self.text.append(t)
        self.ended.set()

    def recv(self):
        self.ended.wait(5)
        return None

    def close(self, code=1000, reason=""):
        self.closed = code


class Conn:
    def shutdown(self, how):
        pass


class H:
    connection = Conn()


def stopped_bridge(replay):
    ws = FakeWS()
    with mock.patch.object(termsess, "attach", return_value=None), \
            mock.patch.object(termsess, "replay", return_value=replay), \
            mock.patch.object(termsess, "status", return_value={"state": "stopped", "exit_code": 0}):
        webterm.bridge(H(), ws, "k", 2)
    return ws


class StoppedFrame(unittest.TestCase):
    def test_stopped_frame_clean_exit_ends_on_last_frame(self):
        data = START + FRAME1 + FRAME2 + EXIT
        ws = stopped_bridge(data)
        sent = b"".join(ws.out)
        self.assertTrue(sent.startswith(START + FRAME1 + FRAME2))
        self.assertNotIn(LEAVE, sent[len(START):])
        self.assertTrue(alt_on(sent))                       # still on the alternate screen: the last frame shows
        self.assertEqual(json.loads(ws.text[0]), {"type": "exit", "code": 0})
        self.assertEqual(ws.closed, 1000)

    def test_stopped_frame_input_modes_off_cursor_visible(self):
        sent = termframe.last_frame(START + FRAME2 + EXIT)
        on, kitty = modes_after(sent)
        for m in INPUT_MODES:
            self.assertFalse(on.get(m), m)
        self.assertEqual(kitty, 0)
        self.assertTrue(on.get(b"25"))
        self.assertTrue(sent.endswith(termframe.INPUT_OFF))

    def test_stopped_frame_kitty_pushed_several_times_is_off(self):
        sent = termframe.last_frame(START + E + b"[>1u" + E + b"[>3u" + FRAME2 + LEAVE)
        self.assertEqual(modes_after(sent)[1], 0)

    def test_stopped_frame_other_leaves(self):
        for enter, leave in ((b"1047h", b"1047l"), (b"47h", b"47l"), (b"1049;1000h", b"1000;1049l")):
            data = b"x" + E + b"[?" + enter + FRAME2 + E + b"[?" + leave + E + b"[?2004l"
            sent = termframe.last_frame(data)
            self.assertTrue(sent.startswith(b"x" + E + b"[?" + enter + FRAME2), leave)
            self.assertTrue(alt_on(sent), leave)
            self.assertFalse(modes_after(sent)[0].get(b"1000"), leave)

    def test_stopped_frame_leave_split_across_chunks(self):
        # the host stored two reads, the leave cut between them: replay.bin holds their concatenation
        data = START + FRAME2 + EXIT
        cut = data.index(LEAVE) + 3
        chunks = [data[:cut], data[cut:]]
        self.assertEqual(termframe.last_frame(b"".join(chunks)), termframe.last_frame(data))
        self.assertTrue(alt_on(termframe.last_frame(b"".join(chunks))))

    def test_stopped_frame_several_enter_leave_pairs(self):
        # a session that opened and left the alternate screen twice before, then exited from a third one
        data = (START + FRAME1 + EXIT + b"$ again\r\n" + START + FRAME1 + EXIT + b"$ third\r\n"
                + START + FRAME2 + EXIT)
        sent = termframe.last_frame(data)
        last = data.rindex(LEAVE)
        self.assertEqual(sent, data[:last] + termframe.INPUT_OFF)
        self.assertTrue(sent[:last].endswith(FRAME2 + EXIT[:EXIT.index(LEAVE)]))
        self.assertTrue(alt_on(sent))

    def test_stopped_frame_ring_cut_mid_sequence_at_start(self):
        # the 262144-byte cut fell inside an earlier sequence: only the stream's end matters
        data = b"049h junk" + START + FRAME2 + EXIT
        self.assertTrue(alt_on(termframe.last_frame(data)))

    # criterion 3: unchanged byte for byte
    def test_stopped_frame_killed_mid_turn_unchanged(self):
        data = START + FRAME1 + FRAME2[:20]                 # SIGKILL: no exit sequence, no leave
        self.assertIs(termframe.last_frame(data), data)
        self.assertEqual(b"".join(stopped_bridge(data).out), data)

    def test_stopped_frame_leave_then_enter_unchanged(self):
        data = START + FRAME1 + EXIT + START + FRAME2       # last enter after the last leave
        self.assertEqual(termframe.last_frame(data), data)

    def test_stopped_frame_plain_shell_unchanged(self):
        data = b"ve@mac ~ % ls\r\na b c\r\nve@mac ~ % exit\r\n" + E + b"[?2004l\r\n"
        self.assertEqual(termframe.last_frame(data), data)
        self.assertEqual(b"".join(stopped_bridge(data).out), data)

    def test_stopped_frame_text_after_leave_unchanged(self):
        # a shell that ran vim and printed a prompt afterwards; the restart separator (RESET then a line of text)
        vim = b"% vim f\r\n" + ENTER + FRAME2 + LEAVE + b"% exit\r\n"
        self.assertEqual(termframe.last_frame(vim), vim)
        from ccbridge import termrestart
        sep = START + FRAME2 + termrestart._sep("Restart", "same conversation")
        self.assertEqual(termframe.last_frame(sep), sep)

    def test_stopped_frame_long_session_ends_on_last_frame(self):
        ring = (FRAME1 + FRAME2) * 3000                      # the enter lay before the ring's first byte
        data = ring[-(262144 - len(EXIT)):] + EXIT
        self.assertNotIn(ENTER, data)
        self.assertEqual(termframe.last_frame(data), data[:-len(EXIT)] + EXIT[:EXIT.index(LEAVE)] + termframe.INPUT_OFF)
        shell = b"x" * 1000 + FRAME2 + LEAVE + b"% exit\r\n"  # a shell's vim enter fell out: prompt after the leave
        self.assertEqual(termframe.last_frame(shell), shell)

    def test_stopped_frame_empty_and_garbage(self):
        self.assertEqual(termframe.last_frame(b""), b"")
        self.assertEqual(b"".join(stopped_bridge(b"").out), b"")
        junk = bytes(range(256)) * 50 + ENTER + FRAME2 + LEAVE + E + b"[" * 3000   # printable "[" after the leave
        self.assertEqual(termframe.last_frame(junk), junk)
        for cut in (E, E + b"[?20", E + b"]0;title"):        # a sequence cut by the end of the stream
            data = START + FRAME2 + LEAVE + cut
            self.assertEqual(termframe.last_frame(data), START + FRAME2 + termframe.INPUT_OFF, cut)

    def test_stopped_frame_running_pane_unchanged(self):
        data = START + FRAME2 + EXIT                         # live output passes through as is
        host, conn = socket.socketpair()
        ws = FakeWS()
        try:
            host.sendall(ptyhost.frame(b"o", data) + ptyhost.frame(b"x", b'{"code": 0}'))
            host.shutdown(socket.SHUT_WR)
            with mock.patch.object(termsess, "attach", return_value=conn):
                webterm.bridge(H(), ws, "k", 2)
        finally:
            host.close()
        self.assertEqual(b"".join(ws.out), data)

    # criterion 4: a resumed pane draws from a clean state
    @unittest.skipIf(NODE is None, "node not installed")
    def test_stopped_frame_resume_gets_raw_replay_and_page_resets(self):
        data = START + FRAME2 + EXIT
        d = Path(tempfile.mkdtemp(prefix="ccb-stopped-frame-"))
        (d / "replay.bin").write_bytes(data)
        with mock.patch.object(termsess, "pane_dir", return_value=d):
            self.assertEqual(termsess.replay("k", 2), data)  # the restart prelude: the stored stream, untrimmed
        os.unlink(d / "replay.bin")
        os.rmdir(d)
        # the page's own files under node: every stream's opening empties a terminal that was written to, before its
        # first byte (bytes left from the old stream, or a reset after the new ones, would show in the texts)
        out = run_node("""
          const p = (s) => ({state: s, exit_code: null});
          const t = await H.boot({hash: "#/terminal/mast", panes: {mast: [null, p("running"), p("stopped")]}});
          const shown = () => [1, 2].map((n) => t.xOf(n).text());
          const xs = [1, 2].map((n) => t.xOf(n)), first = [1, 2].map((n) => t.wsOf(n)), steps = [];
          xs[1].write(new Uint8Array(Buffer.from("LEFT")));        // the stopped pane's terminal, before its replay opens
          await t.openAll(); steps.push(shown());
          first[0].bin("LIVE"); first[1].bin("FRAME"); steps.push(shown());
          first[0].drop(); await t.settle();                      // the running pane's stream breaks: a new one
          for (let i = 0; i < 5 && t.wsOf(1) === first[0]; i++) await t.timers.fire();
          t.btn(t.cards().find((c) => c.getAttribute("data-k") === "pane2"), "Start").click();      // the resume
          await t.settle(); steps.push(shown());
          const next = [1, 2].map((n) => t.wsOf(n));
          await t.openAll(); steps.push(shown());
          next[0].bin("AGAIN"); next[1].bin("RESUMED"); steps.push(shown());
          return {steps, fresh: next.map((w, i) => w !== first[i]), same: [1, 2].map((n, i) => t.xOf(n) === xs[i])};
        """)
        self.assertEqual(out["fresh"], [True, True])         # new streams,
        self.assertEqual(out["same"], [True, True])          # on the same terminals
        self.assertEqual(out["steps"], [["", ""], ["LIVE", "FRAME"], ["LIVE", "FRAME"], ["", ""], ["AGAIN", "RESUMED"]])
        # and nothing of the trim is left on: alternate screen aside, every input mode is off
        on, kitty = modes_after(termframe.last_frame(data))
        self.assertEqual([m for m in INPUT_MODES if on.get(m)], [])
        self.assertEqual(kitty, 0)


if __name__ == "__main__":
    unittest.main()
