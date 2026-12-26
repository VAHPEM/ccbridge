# -*- coding: utf-8 -*-
"""Reading the message files of `orch_comm` (its contract says what a line holds): which there are, and their lines from a byte offset on.
Only with config `store` "off"; with "on" the messages are rows (`store_messages`)."""
import json
import os

from . import config

MSG = "messages.jsonl"


def files():
    """Every messages*.jsonl, oldest first (rotated ones by name, the active one last)."""
    d = config.orch_dir()

    def order(p):                       # messages-<day>.jsonl, then -1, -2, ...: the order they were rotated in
        day, _, n = p.name[len("messages-"):-len(".jsonl")].partition("-")
        return day, int(n) if n.isdigit() else 0, p.name
    try:
        rotated = sorted(d.glob("messages-*.jsonl"), key=order)
    except OSError:
        rotated = []
    return rotated + ([d / MSG] if (d / MSG).exists() else [])


def parse(raw, stats=None):
    """One line (bytes) -> a message dict, or None (malformed: counted in stats["bad"])."""
    try:
        m = json.loads(raw)
    except ValueError:
        m = None
    if not (isinstance(m, dict) and isinstance(m.get("to"), list) and all(isinstance(m.get(k), str) for k in ("id", "text", "from"))):
        if stats is not None:
            stats["bad"] = stats.get("bad", 0) + 1
        return None
    return m


def _read_from(path, off, keep=None, stats=None):
    """Messages of `path` from byte `off` on (only whole lines) -> (messages, offset after the last whole line).
    `keep(raw bytes)`: a cheap byte test before json.loads (False: skipped unparsed)."""
    try:
        with open(path, "rb") as fh:
            return _read_fh(fh, off, keep, stats)
    except OSError:
        return [], off


def _read_fh(fh, off, keep=None, stats=None):
    fh.seek(off)
    data = fh.read()
    end = data.rfind(b"\n") + 1
    out = []
    for raw in data[:end].split(b"\n"):
        if raw.strip() and (keep is None or keep(raw)):
            m = parse(raw, stats)
            if m is not None:
                out.append(m)
    return out, off + end


def _ino(p):
    try:
        return os.stat(p).st_ino
    except OSError:
        return None
