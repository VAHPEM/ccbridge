# -*- coding: utf-8 -*-
"""Bounded reads of the Log tab's files (logread re-exports them): `read_back` reads lines backwards from an offset
within a byte budget, `count_lines` counts a tail's newlines; never through a symlink, regular files only."""
import os
import stat

LINE_MAX = 64 * 1024      # a longer line is never parsed (read_back gives None for it)


def _open(path):
    """A regular file, never through a symlink -> fd, or None."""
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        return None
    return fd


def read_back(path, end, budget, skip=False):
    """Lines of `path` before byte `end` (None: the file's end), newest first, reading at most `budget` bytes.
    -> (items, used, resume): items are (resume, raw), raw None for a line longer than LINE_MAX or the budget (shown
    once: `skip` then passes over the rest of it); an item's resume = (end, skip) for the lines older than it; the
    returned resume continues after the last item, None when the file's first line was reached."""
    fd = _open(path)
    if fd is None:
        return [], 0, None
    try:
        size = os.fstat(fd).st_size
        end = size if end is None else max(0, min(int(end), size))
        start = max(0, end - budget)
        data = os.pread(fd, end - start, start) if end > start else b""
    finally:
        os.close(fd)
    used = len(data)
    if skip:                                   # inside a long line already shown: back to the newline before it
        i = data.rfind(b"\n")
        if i < 0:
            return [], used, ((start, True) if start > 0 else None)
        return [], used, (start + i, False)
    segs = data.split(b"\n")
    if segs and segs[-1] == b"":
        segs.pop()
    resume, pos = None, start
    if start > 0:
        if len(segs) < 2:                      # no line starts inside the chunk: one longer than the budget
            return [((start, True), None)], used, (start, True)
        first = segs.pop(0)                    # maybe cut at `start`: read whole by the next call
        resume, pos = (start + len(first), False), start + len(first) + 1
    offs = []
    for seg in segs:
        offs.append(pos)
        pos += len(seg) + 1
    items = [((o, False), None if len(seg) > LINE_MAX else seg)
             for o, seg in zip(reversed(offs), reversed(segs)) if seg.strip()]
    return items, used, resume


def _size(path):
    try:
        st = os.stat(path, follow_symlinks=False)
    except OSError:
        return None
    return st.st_size if stat.S_ISREG(st.st_mode) else None


def count_lines(path, budget):
    """-> (newlines in the last `budget` bytes, whether the file is bigger, bytes read)."""
    fd = _open(path)
    if fd is None:
        return 0, False, 0
    try:
        size = os.fstat(fd).st_size
        n = min(size, max(0, budget))
        data = os.pread(fd, n, size - n) if n else b""
    finally:
        os.close(fd)
    return data.count(b"\n"), size > n, n
