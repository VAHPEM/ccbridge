"""Terminal: a stopped pane shows the last screen its program drew, not the empty main screen it left.

Claude Code draws its whole UI on the alternate screen; on a clean exit (SIGTERM at a Mac shutdown, /exit) it leaves
it (`ESC[?1049l`, restoring the empty main screen) and turns its input modes off. Replayed faithfully, the page of a
stopped pane then ends on that empty screen. `last_frame(data)` is applied only where a stopped pane's stored replay
is sent to a page (`webterm.bridge`); the replay itself, a running pane's stream and the prelude a restart hands to the
new host stay untouched. The stream is untrusted: matched as bytes, never parsed as numbers; it never raises.

The trim applies only when the stream's last "leave alternate screen" (1049 / 1047 / 47, also inside a combined
`ESC[?a;b;l` sequence) comes after its last "enter" (or the stream holds no enter: a long session's enter fell out of
the 262144-byte ring, stored without `ptymodes`' prefix), and what follows the leave is control only (escape sequences,
C0 controls, blanks, an unfinished sequence at the very end: an exit sequence). A program that printed text after
leaving (a shell prompt after `vim`, the restart separator) keeps its stream as is. Then the stream is cut right before
the leave and `INPUT_OFF` is appended: mouse tracking, bracketed paste, focus events and kitty keyboard off, cursor
visible, so the page never reports a click or key to a dead pane. The page resets its terminal on every new connection
(`term_conn.js`), so a resumed pane draws from a clean state. Standard library only."""
import re

ALT = (b"1049", b"1047", b"47")
_DECSET = re.compile(rb"\x1b\[\?([0-9;]*)([hl])")
# an escape sequence (CSI, OSC / DCS / APC / PM / SOS string, or two-byte), a C0 control or a blank
_CONTROL = re.compile(rb"(?:\x1b\[[0-?]*[ -/]*[@-~]|\x1b[\]P_^X][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[ -/]*[0-~]"
                      rb"|[\x00-\x1a\x1c-\x20\x7f])*"
                      rb"(?:\x1b(?:\[[0-?]*[ -/]*|[\]P_^X][^\x07\x1b]*)?)?\Z")      # + one cut at the very end
INPUT_OFF = (b"\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1005l\x1b[?1006l\x1b[?1015l\x1b[?1016l\x1b[?1004l"
             b"\x1b[?2004l\x1b[<99u\x1b[=0;1u\x1b[0m\x1b[?25h")


def _alt(params):
    return any(p.lstrip(b"0") in ALT for p in params.split(b";"))


def last_frame(data):
    """`data` (a stopped pane's replay, bytes) ending on its last alternate-screen frame when it ends by leaving
    it; else `data` itself, unchanged."""
    try:
        enter = leave = -1
        for m in _DECSET.finditer(data):
            if _alt(m.group(1)):
                if m.group(2) == b"h":
                    enter = m.start()
                else:
                    leave = m.start()
        if leave < 0 or leave < enter or not _CONTROL.match(data, leave):
            return data
        return bytes(data[:leave]) + INPUT_OFF
    except (TypeError, ValueError, RecursionError):
        return data
