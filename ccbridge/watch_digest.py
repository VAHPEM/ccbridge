# -*- coding: utf-8 -*-
"""The INFORM lines (`watch_sort`) of a pane's `ccbridge watch`: kept on disk, shown once, in one digest.

`<home>/watch/<sha of identity>.held.json` {"v": 1, "held": [{"key", "act", "line", "at", "had"}], "first": {key: at}} beside the pane's
cursor (`watch_cursor.File` / `Row`); each change under `<same>.held.lock`. The digest comes with the next ACT line, or once the
oldest line has waited `WAIT_S`; it belongs to the pane, not to a watch or a conversation, so a stopped watch, a restarted
pane or a compaction loses nothing. Order against a kill at any point: a line is written here first, then its key goes into the
cursor; the digest is printed first, then taken out here. A kill in between may show a line again, never lose it. A file
that cannot be written keeps nothing back: the line is printed at once, as an ACT line.
A caller without a cursor on disk (an app chat, no pane) has no digest: every line is printed at once, as before.

`<home>/watch/wakes.jsonl`: one line per round that printed or kept something, {"at", "me", "act": lines printed, "kept": lines
newly kept, "shown": lines of the digest}. `act` or `shown` > 0 is a wake; before the digest every line was one
(`tests/tools/pane_wakes.py` counts both per merged task)."""
import json
import os
import time

from . import jobs, store_freeze, watch_cursor, watch_sort

WAIT_S = 1800.0
FIRST_KEEP_S = 7 * 86400.0
LOG_MAX = 4_000_000     # bytes of wakes.jsonl, then it becomes wakes.old.jsonl


def of(cursor, me=""):
    """The held lines beside `cursor`, or None: a caller without a cursor on disk."""
    return Held(cursor, me) if isinstance(cursor, watch_cursor.File) else None


def _printed(h, known):
    """The keys in `known` under which the kept line `h` was printed as an ACT line: a state line has one per closed review."""
    return sorted(k for k in known if watch_sort.quiet_key(k) == h["key"])


class Held:
    def __init__(self, cursor, me=""):
        self.cursor, self.me = cursor, me or ""
        self.path = cursor.path.with_name(cursor.path.stem + ".held.json")
        self.lock = cursor.path.with_name(cursor.path.stem + ".held.lock")
        self.done = set()               # shown by this process: not again when the file could not be written after it
        self.new = 0                    # kept since the last `count`

    def _doc(self):
        doc = jobs.read_json(self.path, None)
        doc = doc if isinstance(doc, dict) and doc.get("v") == 1 else {}
        held = [h for h in doc.get("held") or () if isinstance(h, dict) and isinstance(h.get("key"), str) and isinstance(h.get("line"), str)]
        first = doc.get("first")
        return held, dict(first) if isinstance(first, dict) else {}

    def _write(self, held, first, now):
        first = {k: at for k, at in first.items() if now - watch_cursor._num(at) < FIRST_KEEP_S}
        jobs.write_json(self.path, {"v": 1, "held": held, "first": first})

    def first(self, key):
        """When the line `key` was first kept, or None (also when the file cannot be read)."""
        try:
            at = self._doc()[1].get(key)
        except OSError:
            return None
        return watch_cursor._num(at) if at is not None else None

    def keep(self, entries, now=None):
        """`entries`: [(cursor key as an ACT line, class, the line or a callable giving it)] of this round's INFORM lines. -> the
        entries for the cursor: the kept ones without a line, those that could not be kept as ACT lines."""
        now, quiet = time.time() if now is None else now, watch_sort.quiet_key
        entries = [e for e in entries if quiet(e[0]) not in self.cursor.keys and e[0] not in self.cursor.keys]
        if not entries:
            return []
        try:
            known = self.cursor.known()
            lines = [(k, line() if callable(line) else line) for k, _c, line in entries if quiet(k) not in known and k not in known]   # before the flock
            lines = [(k, line) for k, line in lines if line]
            if lines:
                with jobs.locked(self.lock):
                    known = self.cursor.known()         # another watch of this pane may have shown it meanwhile
                    held, first = self._doc()
                    have = {h["key"] for h in held}
                    add = [{"key": quiet(k), "act": k, "line": line, "at": now} for k, line in lines
                           if quiet(k) not in known and quiet(k) not in have]
                    for h in add:
                        h["had"] = _printed(h, known)
                        first.setdefault(h["key"], now)
                    if add:
                        self._write(held + add, first, now)
                        self.new += len(add)
        except Exception:  # noqa: BLE001 - what cannot be kept is printed
            return list(entries)
        return [(quiet(k), "hist", None) for k, _c, _line in entries if k not in known]

    def due(self, now=None):
        now = time.time() if now is None else now
        try:
            held = [h for h in self._doc()[0] if h["key"] not in self.done]
        except OSError:                 # it stays kept
            return False
        return bool(held) and not 0 <= now - min(watch_cursor._num(h.get("at")) for h in held) < WAIT_S

    def show(self, out, now=None):
        """The digest given to `out`, once. A line whose ACT line was printed since it was kept is left out. -> how many lines."""
        now = time.time() if now is None else now
        try:
            if not self._doc()[0]:
                return 0
            with jobs.locked(self.lock):
                held, first = self._doc()
                known = self.cursor.known()
                lines = [h["line"] for h in held if h["key"] not in self.done and not set(_printed(h, known)) - set(h.get("had") or ())]
                if lines:
                    out("\n".join([f"digest, nothing to do ({len(lines)}):", *(f"  - {x}" for x in lines)]))
                self.done.update(h["key"] for h in held)
                self._write([], first, now)
        except BrokenPipeError:
            raise
        except Exception:  # noqa: BLE001 - it stays kept: the next round or the next watch shows it
            return 0
        return len(lines)

    def count(self, act, shown, now=None):
        """One line into wakes.jsonl for this round. Never raises."""
        kept, self.new = self.new, 0
        if not (act or shown or kept):
            return
        rec = {"at": round(time.time() if now is None else now, 1), "me": self.me, "act": act, "kept": kept, "shown": shown}
        path = self.path.with_name("wakes.jsonl")
        try:
            with store_freeze.write(path):
                if path.exists() and path.stat().st_size > LOG_MAX:
                    os.replace(path, path.with_name("wakes.old.jsonl"))
                with open(path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(rec) + "\n")
        except Exception:  # noqa: BLE001 - a measure only: a full disk or a frozen state costs one line of it
            pass
