"""Terminal: a stopped pane shows the last screen its program drew, not the empty main screen it left.

Claude Code draws its whole UI on the alternate screen; on a clean exit (SIGTERM at a system shutdown, /exit) it leaves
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
(`term_conn.js`), so a resumed pane draws from a clean state.

Size (T1, 12 Dec 2026): Claude Code draws cursor-addressed frames for the pane's own terminal size; written into a page
terminal of another width those moves land in the wrong cells (text scattered, a two-column split). So the host
records the size with the ring (`Sizes`, as asciinema records cols / rows and "r" resize events): state.json "sizes"
= [[offset in replay.bin, cols, rows], ...], the first at offset 0 (the size in effect at the ring's first byte).
`stopped_view` hands the page the replay cut at those offsets, each part after a text frame
{"type": "size", "cols", "rows"}: the page resizes its terminal to that size before writing on (`term_conn.view`).
A ring that overflowed starts mid-stream: when its frame ends on the alternate screen it starts at that screen's last
enter (which clears it: what is shown is the same, minus the half redraw before it). A main-screen stream is left as
it is: its last screen is drawn by its own last redraws, and cutting at a clear would drop the scrollback the page
shows. Standard library only."""
import json
import re
import time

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


def _alts(data):
    """(last alternate-screen enter, last leave) offsets, -1 when none."""
    enter = leave = -1
    for m in _DECSET.finditer(data):
        if _alt(m.group(1)):
            if m.group(2) == b"h":
                enter = m.start()
            else:
                leave = m.start()
    return enter, leave


def _cut(data):
    """-> (frame, end): `last_frame(data)` and how many of `data`'s bytes it keeps."""
    try:
        enter, leave = _alts(data)
        if leave < 0 or leave < enter or not _CONTROL.match(data, leave):
            return data, len(data)
        return bytes(data[:leave]) + INPUT_OFF, leave
    except (TypeError, ValueError, RecursionError):
        return data, len(data or b"")


def last_frame(data):
    """`data` (a stopped pane's replay, bytes) ending on its last alternate-screen frame when it ends by leaving
    it; else `data` itself, unchanged."""
    return _cut(data)[0]


def _clamp(v, default):
    try:
        return max(2, min(int(v), 1000))                   # = ptyhost.winsize's bounds
    except (TypeError, ValueError, OverflowError):
        return default


class Sizes:
    """The pane's terminal size over its output stream (the host's `ptymodes.Modes.total` counts the bytes):
    [offset, cols, rows] rows, only those the ring still needs, at most MAX_SIZES."""
    MAX_SIZES = 1000

    def __init__(self, cols, rows):
        self.log = [[0, _clamp(cols, 80), _clamp(rows, 24)]]

    def prelude(self, data, ring, sizes):
        """A restart's prelude (the old session's replay + a separator) seeds the stream: its last `ring` bytes are
        returned to be fed first; the old host's sizes (spec.json "prelude_sizes", its state.json "sizes": offsets in
        `data`) are kept for them, shifted by the cut, and the spawn size takes over where the new output begins."""
        kept = data[-ring:] if ring else b""
        cut, rows = len(data) - len(kept), sizes_of({"sizes": sizes})
        if kept and rows:
            log = [[max(0, o - cut), c, r] for o, c, r in rows if o - cut < len(kept)]
            while len(log) > 1 and log[1][0] == 0:         # rows before the cut: the last one is in effect at 0
                del log[0]
            spawn = self.log[-1][1:]
            self.log = log + ([[len(kept)] + spawn] if log[-1][1:] != spawn else [])
            del self.log[:-self.MAX_SIZES]
        return kept

    def resize(self, total, ring_len, cols, rows):
        row = [total, _clamp(cols, self.log[-1][1]), _clamp(rows, self.log[-1][2])]
        if self.log[-1][0] >= total:                       # nothing drawn at the size before: replaced
            self.log.pop()
        self.log.append(row)
        start = total - ring_len                           # the ring's first byte; the size in effect there stays
        while len(self.log) > 1 and self.log[1][0] <= start:
            del self.log[0]
        del self.log[:-self.MAX_SIZES]

    def message(self):
        """The size in force as ptyhost's b"s" payload (G-16 J: every viewer of the pane draws at it)."""
        return size_message(self.log[-1][1], self.log[-1][2])

    def window(self, total, ring_len):
        """-> [[offset in the ring, cols, rows], ...] for state.json, the first at 0."""
        start = total - ring_len
        out = [[max(0, o - start), c, r] for o, c, r in self.log]
        out[0][0] = 0
        return out


class Redraw:
    """Makes a full-screen program draw its whole screen for a viewer whose replay no longer holds it. Such a program
    (Claude Code's fullscreen renderer) sends only what changed, so after `ptyhost.RING` bytes a page opened again shows
    those few cells on an empty screen; at an unchanged size a SIGWINCH draws nothing (recorded, 2.1.358: 0 bytes; one row
    less and back at once: 0 bytes; back after 100 ms: all). So that viewer's first size goes to the PTY one row short,
    and whole after WAIT. The viewers are told the whole size only: the short screen fits in it."""
    WAIT = 0.25

    def __init__(self):
        self.stale, self.back = False, None                # back: (when, the size's payload) still to be set

    def joined(self, modes, ring_len):
        """A viewer connected; `modes` = the pane's `ptymodes.Modes`."""
        start = modes.total - ring_len
        self.stale = self.stale or any(v in modes.on and modes.on[v] < start for v in (1049, 1047, 47))

    def rows(self, payload, rows):
        """The rows to set now for a viewer's size `payload` (one `ptyhost.winsize` takes) that asks for `rows`."""
        if rows < 3:                                       # no row to spare; the newest size, so no older one follows
            self.back, self.stale = None, self.stale or bool(self.back)      # but the whole redraw is still owed
            return rows
        if not (self.stale or self.back):
            return rows
        self.back = (self.back[0] if self.back else time.monotonic() + self.WAIT, payload)
        self.stale = False
        return rows - 1

    def due(self):
        """The size to set now (once), or None."""
        if not self.back or time.monotonic() < self.back[0]:
            return None
        payload, self.back = self.back[1], None
        return payload


def size_message(cols, rows):
    return json.dumps({"type": "pty_size", "cols": cols, "rows": rows}).encode()


def replay_parts(prefix, ring, window, chunk=65536):
    """A running pane's ring for a new viewer (ptyhost.accept, G-16 K) -> [(b"s" | b"o", payload), ...]: each part
    of the ring after the size it was drawn at (`window` = `Sizes.window`), the last one the size in force. Written
    into the viewer's grid at another width, a redraw's relative moves ("erase the N lines drawn last") hit the wrong
    rows: old frames stay, the new ones drawn over them. `prefix` (the modes the ring's tail lost) goes first."""
    out, size, data = [], None, prefix + ring
    cuts = [[o + len(prefix) if i else 0, c, r] for i, (o, c, r) in enumerate(window)] or [[0, 80, 24]]
    for i, (o, c, r) in enumerate(cuts):
        if (c, r) != size:
            size = (c, r)
            out.append((b"s", size_message(c, r)))
        part = data[o:cuts[i + 1][0] if i + 1 < len(cuts) else len(data)]
        out += [(b"o", part[j:j + chunk]) for j in range(0, len(part), chunk)]
    return out


def sizes_of(doc):
    """state.json's "sizes" checked (it is read back from disk): -> [[offset, cols, rows], ...] or [] when absent
    or malformed."""
    rows = doc.get("sizes") if isinstance(doc, dict) else None
    if not isinstance(rows, list) or not rows or len(rows) > Sizes.MAX_SIZES:
        return []
    last = 0
    for r in rows:
        if not (isinstance(r, list) and len(r) == 3 and all(type(v) is int for v in r)) or r[0] < last \
                or not all(2 <= v <= 1000 for v in r[1:]):
            return []
        last = r[0]
    return rows


def view_parts(data, sizes, cut_ring=False):
    """A stopped pane's replay `data` with its `sizes` -> [str (a size text frame) | bytes, ...]: `last_frame`, from
    the last alternate-screen enter when `cut_ring` (the ring overflowed) and the frame ends on that screen."""
    frame, end = _cut(data)
    start = 0
    if cut_ring:
        enter, leave = _alts(frame[:end])
        start = enter if enter > leave else 0
    if not sizes:
        return [frame[start:]] if frame[start:] else []
    cuts = [[0, sizes[0][1], sizes[0][2]]]
    for o, c, r in sizes[1:]:
        if o >= end:                                       # a resize after the frame was drawn: not part of it
            break
        if o <= start:
            cuts = [[0, c, r]]
        else:
            cuts.append([o - start, c, r])
    body, out = frame[start:], []
    for i, (o, c, r) in enumerate(cuts):
        stop = cuts[i + 1][0] if i + 1 < len(cuts) else len(body)
        out.append(json.dumps({"type": "size", "cols": c, "rows": r}))
        if body[o:stop]:
            out.append(body[o:stop])
    return out


def stopped_view(key, pane):
    """The parts `webterm.bridge` sends for a pane that is not running (`view_parts` of its stored replay)."""
    from . import ptyhost, termsess
    data = termsess.replay(key, pane)
    try:
        st = termsess.read_state(termsess.pane_path(key, pane))
    except Exception:  # noqa: BLE001 - the size is an extra: without it the replay is sent as before
        st = {}
    return view_parts(data, sizes_of(st), len(data) >= ptyhost.RING)
