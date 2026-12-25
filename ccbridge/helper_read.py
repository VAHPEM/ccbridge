# -*- coding: utf-8 -*-
"""The short of a long output (`ccbridge read`, cli_read.py; docs/design/HELPERS.md section 5): plain code, no model.

`facts(text)` finds counts, failed tests and error lines; `answer` / `short` write what a worker sees; `report` is the
command's answer (an output of at most WHOLE lines is shown as it is). `forms=False`: only the patterns the trial
measured (tests/tools/helpers_test/plain.py uses them, so its numbers stay); True adds the forms it missed.
Lines are numbered from 1; the text of a line is only cut, and freed of terminal colours.

`Keep`: the file of one output, at most `2 * HALF` bytes: the first half as it came, then a ring for the newest bytes,
put in order by `finish`. `new_file(folder)`: the next number there, 0600, the newest KEEP_FILES stay."""
import fcntl
import os
import re
import stat

CUT = 200
WHOLE = 60                      # at most that many lines: shown whole
HALF = 25 * 1000 * 1000
KEEP_FILES = 50
LONG = 4000                     # of a longer line only the start is looked at
COLOUR = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
# pytest pads a long name with one underscore only: the name itself must look like a test then.
HEAD = re.compile(r"^(?:_+ (?P<py>(?:ERROR (?:at \w+ of|collecting) )?[\w./:-]*(?:\[.*\])?(?: \(.*\))?(?: \[.*\])?) _+|(?:FAIL|ERROR): (?P<un>\S+ \(.+\)))\s*$")
SUMMARY_NAME = re.compile(r"^(?:FAILED|ERROR) (?P<name>\S+(?:::|\.py)\S*.*)$")
E_LINE = re.compile(r"^E\s{1,}\S")
RAISED = re.compile(r"^(?:[\w.]+(?:Error|Exception|Failure|Exit|Interrupt|Expired|Warning)|AssertionError)\b.*")
COUNTS = re.compile(r"^(?:=+ )?.*\b\d+ (?:passed|failed|errors?|skipped)\b.*(?: in |$)|^Ran \d+ tests? in|^(?:FAILED|OK)(?: \(.*\))?$")
# Lines that say "error" in a build, a container's log or a script's output (not in quoted code: anchored or with a level mark).
BAD = re.compile(
    r"^\S+:\d+(?::\d+)?: (?:fatal )?error\b|^(?:error|ERROR|fatal|FATAL|panic|npm ERR!)(?:\[\w+\])?:? |^(?:#\d+ [\d.]+ )?(?:ERROR|error|fatal)\b[:\[ ]"
    r"|\blevel=(?:error|fatal|critical)\b|\"level\":\s*\"(?:error|fatal)\"|\blvl=eror\b|\] (?:ERROR|FATAL|PANIC):|\b(?:ERROR|CRITICAL|FATAL)\b[ (]"
    r"|^make(?:\[\d+\])?: \*\*\*|^Traceback \(most recent call last\)|exit code:? [1-9]|command not found$|No such file or directory$")
# The forms the trial missed (HELPERS.md section 3).
RUNNER = re.compile(r"^=+ (?:ERROR|FAIL(?:ED|URE)?): (?P<name>\S*::\S.*?)(?: =+)?\s*$")
MORE = re.compile(
    r"\b(?:running|starting|started|active|activating|healthy|ready|online|pending|idle)[\"']?\s*(?:->|=>|\u2192)\s*[\"']?"      # a unit's change of state
    r"(?:error|errored|failed|failure|fatal|crashed|unhealthy)\b(?!\s+(?:handl|path|page|messag|count|test))"
    r"|^(?!.*\b0 (?:verification|validation))\W*(?:\S+ ){0,4}(?:verification|validation) failed\b(?!\s*[:=]?\s*0\b)"
    r"|^\s*(?:\w+:\w+ )hook (?:error|blocked|denied)\b|^\s*hook (?:error|blocked|denied):"                       # Claude Code's
    r"|\b(?:pre|post)-[a-z-]+ hook (?:declined|refused|rejected|denied|blocked|failed)\b|^error: hook \w+"          # git's
    r"|\bhook exited with (?:code|status) [1-9]", re.I)
# A line that reports a pass: a test's name may hold any of the words above.
GREEN = re.compile(r"\b(?:ok|OK)\s*$|\bPASS(?:ED)?\b|^\s*(?:ok \d+\b|[\u2713\u2714])")
NOTHING = "the exit code is not 0, but no failed test and no error line was found: read the last lines, then the whole"


def cut(s):
    return s if len(s) <= CUT else s[:CUT] + "..."


def _plain(line):
    line = line[:LONG] if len(line) > LONG else line
    if "\x1b" in line:
        line = COLOUR.sub("", line)
    return line[:-1] if line.endswith("\r") else line


def facts(text, forms=True):
    """{'lines': n, 'counts': [(n, line)], 'failed': [{'n', 'name', 'why': (n, line) or None}], 'bad': [(n, line)]}"""
    lines = text.split("\n")
    failed, named, bad, counts, cur, trace = [], [], [], [], None, False
    for n, line in enumerate(lines, 1):
        line = _plain(line)
        m = HEAD.match(line)
        name = (m.group("py") or m.group("un")) if m else None
        if not m and forms:
            m = RUNNER.match(line)
            name = m.group("name") if m else None
        if m:
            cur = {"n": n, "name": name, "why": None}
            failed.append(cur)
            trace = False
            continue
        m = SUMMARY_NAME.match(line)
        if m:
            named.append({"n": n, "name": m.group("name"), "why": (n, line)})
        if COUNTS.match(line) and len(line) < 300:
            counts.append((n, line))
        if cur and cur["why"] is None:
            trace = trace or line.startswith("Traceback (most recent call last)")
            if E_LINE.match(line) or (trace and RAISED.match(line)):
                cur["why"] = (n, line)
        if BAD.search(line) or (forms and MORE.search(line) and not GREEN.search(line)):
            bad.append((n, line))
    return {"lines": len(lines), "counts": counts, "failed": failed or named, "bad": bad}


def frame(text, exit_code=None, where="", forms=True, notes=()):
    """What code always adds, with or without a model."""
    f = facts(text, forms)
    out = ["exit code: %s" % ("not known" if exit_code is None else exit_code), "output: %d lines%s" % (f["lines"], ", whole: " + where if where else "")]
    out += list(notes)
    out += ["counts: %d: %s" % (n, cut(x.strip())) for n, x in f["counts"][-2:]]
    if f["failed"]:
        out.append("failed tests: %d" % len(f["failed"]))
    return out, f


def _errors(f, most, shown):
    """The first `most` kinds of error lines (numbers in a line do not make a kind) and how many kinds more."""
    seen, out = set(), []
    for n, line in f["bad"]:
        key = re.sub(r"\d+", "#", line)[:120]
        if n in shown or key in seen or (f["failed"] and line.startswith("Traceback ")):
            continue
        seen.add(key)
        if len(out) < most:
            out.append((n, line))
    return out, len(seen) - len(out)


def answer(text, exit_code=None, where="", names=20, whys=5, tail=30, forms=True, notes=()):
    """-> (the text a worker would see, the line numbers it shows)."""
    out, f = frame(text, exit_code, where, forms, notes)
    shown = [n for n, _ in f["counts"][-2:]]
    for i, x in enumerate(f["failed"][:names]):
        out.append("%d: %s" % (x["n"], cut(x["name"])))
        shown.append(x["n"])
        if x["why"] and i < whys and x["why"][0] != x["n"]:
            out.append("  %d: %s" % (x["why"][0], cut(x["why"][1])))
            shown.append(x["why"][0])
    if forms and len(f["failed"]) > names:
        out.append("... and %d failed tests more" % (len(f["failed"]) - names))
    if forms or not f["failed"]:
        bad, more = _errors(f, 3 if f["failed"] else 6, shown if forms else ())
        if bad and forms:
            out.append("other error lines:" if f["failed"] else "error lines:")
        out += ["%d: %s" % (n, cut(line)) for n, line in bad]
        shown += [n for n, _ in bad]
        if more and forms:
            out.append("... and %d kinds of error lines more" % more)
    if forms and exit_code not in (0, None) and not f["failed"] and not f["bad"]:
        out.append(NOTHING)
    lines = text.split("\n")
    if tail:
        out.append("last %d lines:" % min(tail, len(lines)) if forms else "last %d lines:" % tail)
    for n in range(max(1, len(lines) - tail + 1), len(lines) + 1):
        out.append(cut(_plain(lines[n - 1]) if forms else lines[n - 1]))
        shown.append(n)
    return "\n".join(out), sorted(set(shown))


def short(text, exit_code=None, where="", forms=True, notes=()):
    """The same without the last lines when it has found a failure (in the trial thought of after the measure was frozen: its own row, marked so)."""
    f = facts(text, forms)
    return answer(text, exit_code, where, tail=5 if f["failed"] or f["bad"] else 30, forms=forms, notes=notes)


def report(data, exit_code, where, notes=(), gap=False):
    """The answer of `ccbridge read` for the kept bytes `data`; `gap`: a part is missing, so never shown as the whole."""
    text = data.decode("utf-8", "replace")
    body = text[:-1] if text.endswith("\n") else text
    if body.count("\n") < WHOLE and not gap:
        out = ["exit code: %s" % ("not known" if exit_code is None else exit_code)] + list(notes)
        return "\n".join(out) + "\n" + text + ("\n" if text and not text.endswith("\n") else "")
    return short(body, exit_code, where, notes=notes)[0] + "\n"


# --- the file of an output ----------------------------------------------------------------------------------------
def own_folder(path):
    """`path` as a folder of this user that nobody else may enter (made when missing); OSError when it is not one."""
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    st = os.lstat(path)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise OSError("not a folder of this user: %s" % path)
    if st.st_mode & 0o077:
        os.chmod(path, 0o700)
    return path


def _numbered(folder):
    return sorted((int(m.group(1)), n) for n in os.listdir(folder) for m in [re.match(r"(\d+)\.txt$", n)] if m)


def new_file(folder):
    """-> (fd, path) of the next number, locked while it is written; the oldest beyond KEEP_FILES go, but none in use."""
    own_folder(folder)
    have = _numbered(folder)
    n = have[-1][0] if have else 0
    while True:
        n += 1
        path = os.path.join(folder, f"{n:04d}.txt")
        try:
            fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            break
        except FileExistsError:              # another call took it meanwhile
            continue
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:                          # a file system without locks: written all the same
        pass
    for _n, name in _numbered(folder)[:-KEEP_FILES]:
        _drop(os.path.join(folder, name))
    return fd, path


def _drop(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.unlink(path)
    except OSError:                          # still written by its command, or gone
        pass
    finally:
        os.close(fd)


class Keep:
    """What a command says, in the file `fd`. `write` raises OSError when the disk refuses; `unsaved` then holds the rest."""

    def __init__(self, fd, half=None):
        self.fd, self.half = fd, half or HALF
        self.head = self.ring = 0            # bytes written to the first half, and in all to the ring behind it
        self.unsaved, self.left, self.done = b"", 0, None

    def write(self, data):
        view = memoryview(data)
        try:
            while view:
                if self.head < self.half:
                    done = os.pwrite(self.fd, view[:self.half - self.head], self.head)
                    self.head += done
                else:
                    at = self.ring % self.half
                    done = os.pwrite(self.fd, view[:self.half - at], self.half + at)
                    self.ring += done
                view = view[done:]
        except OSError:
            self.unsaved = bytes(view)
            raise

    def _read(self, at, size):
        parts = []
        while size > 0:
            b = os.pread(self.fd, min(size, 1 << 20), at)
            if not b:
                break
            parts.append(b)
            at, size = at + len(b), size - len(b)
        return b"".join(parts)

    def _tail(self):
        """The ring's bytes in the order they came."""
        if self.ring <= self.half:
            return self._read(self.half, self.ring)
        at = self.ring % self.half
        return self._read(self.half + at, self.half - at) + self._read(self.half, at)

    def data(self):
        """All that is kept; with a gap, a line that says so stands in it."""
        if self.done is not None:
            return self.done
        tail = self._tail() if self.ring else b""
        if self.ring > self.half:
            tail = self._gap(tail)
        return self._read(0, self.head) + tail

    def _gap(self, tail):
        at = tail.find(b"\n", 100, 100 + (self.half >> 2)) + 1 or 100      # the line's own length comes off the tail
        self.left = self.ring - self.half + at
        return b"\n[ccbridge read: %d bytes left out here]\n" % self.left + tail[at:]

    def finish(self):
        """`data()`, and the file holds just that."""
        data = self.done = self.data()
        if self.left:
            view, at = memoryview(data)[self.head:], self.head
            while view:
                done = os.pwrite(self.fd, view, at)
                view, at = view[done:], at + done
            os.ftruncate(self.fd, len(data))
        return data
