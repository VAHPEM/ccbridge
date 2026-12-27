# -*- coding: utf-8 -*-
"""What Ve types in a pane, as the PTY host (`ptyhost`) records it: `input.json` {"at", "draft", "sent", "esc", "digit"}
(the last three: when a plain Enter, a bare Esc / Ctrl-C, a lone digit came last). "draft": something typed is not yet
sent (`_draft`): `termrestart` never restarts over it (F04)."""
import json
import os
import re
import time

DIGITS = tuple(b"%d" % i for i in range(1, 10))        # a permission dialog's shortcuts
# input that is no typing: what the terminal sends by itself. Focus in / out, mouse reports, and xterm's answers to
# queries in the output, sent again at every replay: device attributes (c), status / cursor position (n, R), DECRPM
# ($y), window size (t), keyboard flags (?u), OSC / DCS replies. It leaves the draft state as it was; so does a bare
# Esc (it interrupts a turn, never sends nor clears the input line)
NOISE = re.compile(rb"\x1b\[(?:I|O|<[0-9;]*[Mm])|\x1b\[M[\x20-\xff]{3}|\x1b\[[?>=]?[0-9;]*[cnR]"
                   rb"|\x1b\[\??[0-9;]*\$y|\x1b\[[0-9;]+t|\x1b\[\?[0-9]*u|\x1b[\]P][^\x07\x1b]*(?:\x07|\x1b\\)")
PASTE = re.compile(rb"\x1b\[200~.*?(?:\x1b\[201~|$)", re.S)     # a bracketed paste: text, its newlines send nothing


def _draft(rest, prev):
    """Is something typed still unsent after `rest` (`prev` = the last byte of the previous chunk)? Only a plain Enter
    (`\\r` after neither `\\` nor Esc) sends and Ctrl-C clears; Ctrl-J (`\\n`), `\\` + Enter and Option+Enter
    (`\\x1b\\r`) add a line to the draft (review round 3, F01)."""
    rest = PASTE.sub(b"x", rest)
    if rest[-1:] == b"\x03":
        return False
    if rest[-1:] != b"\r":
        return True
    before = rest[-2:-1] or prev
    return before in (b"\\", b"\x1b")


def _write(path, doc):
    tmp = f"{path}.tmp{os.getpid()}"
    with open(tmp, "w") as fh:
        json.dump(doc, fh)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def typed(path, payload, last, now=None):
    """Record typed `payload` in `path` (input.json); `last` = [time written, draft(, last byte, answer keys)] of the
    previous call (updated). Written when the draft state changes or a key that may answer a dialog came, else at most
    once a second. Never raises."""
    now = time.time() if now is None else now
    rest = NOISE.sub(b"", bytes(payload))
    if not rest:
        return
    last += [b"", {}][len(last) - 2:] if len(last) < 4 else []
    keys, at, draft = last[3], now, last[1]
    if rest == b"\x1b":                       # no typing ("at", "draft" stay), but it closes a dialog
        key, at = "esc", last[0]
    else:
        draft, last[2] = _draft(rest, last[2]), rest[-1:]
        key = ("esc" if rest[-1:] == b"\x03" else "sent") if not draft else "digit" if rest in DIGITS else None
    if key:
        keys[key] = now
    elif draft == last[1] and now - last[0] < 1:
        return
    try:
        _write(path, dict(keys, at=at, draft=draft))
        last[0], last[1] = at, draft
    except OSError:
        pass
