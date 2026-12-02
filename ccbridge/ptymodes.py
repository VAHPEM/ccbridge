"""Terminal: the DEC private modes a pane's output turned on, replayed before the ring on connect (P4).

Claude Code's fullscreen renderer sets the alternate screen (1049) and mouse tracking (1000 / 1002 / 1003 + 1006
SGR) once at its start. The PTY host replays only the last `ptyhost.RING` bytes, so once a session wrote more than
that, a fresh page (reload, new tab, board restart) got a tail without those modes and the wheel never reached
Claude. `Modes` folds every output chunk (DECSET / DECRST of `KEEP`; RIS clears all; a sequence split across chunks
is kept, up to `CUT` bytes) and `prefix(ring_len)` gives the bytes that set again the modes that are on and were set BEFORE the ring's
first byte (a mode set inside the ring is replayed by the ring itself, at its place). `RESET` turns them all off
(termrestart's separator between an old session's output and a new one). It is the only authority for a pane's modes:
the page adds none of its own (it cannot know what a program did while its repo was not open). The output is
untrusted: a parameter is looked up as bytes, never parsed as a number, and `feed` never raises. Standard library
only."""
import re

KEEP = (47, 1047, 1049, 1000, 1002, 1003, 1005, 1006, 1015, 1016, 1004, 2004)   # alternate screen first
_MODE = {b"%d" % v: v for v in KEEP}
CUT = 128                                 # longest unfinished sequence kept between two chunks
_SEQ = re.compile(rb"\x1b\[\?([0-9;]*)([hl])|\x1bc")
_PART = re.compile(rb"\x1b(\[(\?[0-9;]*)?)?\Z")          # a sequence cut at the end of a chunk
RESET = "\x1b[?1049l\x1b[?47l\x1b[?1047l" + "".join(f"\x1b[?{v}l" for v in KEEP if v not in (47, 1047, 1049))


class Modes:
    def __init__(self):
        self.on = {}            # mode -> output offset where the sequence that set it starts
        self.total = 0          # bytes fed so far
        self.tail = b""         # an unfinished escape sequence from the previous chunk

    def feed(self, data):
        """Fold one output chunk in; returns `data` (so the caller can append it in the same expression)."""
        if not data:
            return data
        base = self.total - len(self.tail)
        self.total += len(data)
        if not self.tail and b"\x1b" not in data:
            return data
        s = self.tail + bytes(data)
        for m in _SEQ.finditer(s):
            if m.group(2) is None:
                self.on.clear()
                continue
            for n in m.group(1).split(b";"):
                v = _MODE.get(n.lstrip(b"0"))
                if v is not None:
                    if m.group(2) == b"h":
                        self.on[v] = base + m.start()
                    else:
                        self.on.pop(v, None)
        cut = _PART.search(s[-CUT:])
        self.tail = cut.group(0) if cut else b""
        return data

    def prefix(self, ring_len):
        """Bytes that set the modes on now whose setting sequence lies before the last `ring_len` bytes."""
        start = self.total - ring_len
        return "".join(f"\x1b[?{v}h" for v in KEEP if v in self.on and self.on[v] < start).encode()
