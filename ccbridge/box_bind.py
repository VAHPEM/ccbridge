# -*- coding: utf-8 -*-
"""Where a bind of the box (`box.Box.argv`) lands when its path is reached through a link, and what bwrap said when it did not start.

A path is bound at its real place and at its other spelling: a link on the way is usually not in the box. When it is there (its folder was
bound before), bwrap cannot mount on it, and need not: the link leads to the real place. Standard library only, light: `box` imports it."""
import os

BINDS = ("--ro-bind", "--bind", "--dev-bind")
OTHERS = ("--tmpfs", "--dev", "--proc")     # what lies there is not the disk's
HOPS = 40                                   # links on one way, as the kernel's limit
ROOM = 300                                  # characters of a whole refusal
TAIL = 65536                                # bytes of the pipe that are kept


def under(p, top):
    return p == top or p.startswith(top.rstrip("/") + "/")


def _mounts(argv):
    """[(place inside, what of the disk is there or None)] of bwrap's arguments so far; a later one covers an earlier one."""
    out, i = [], 0
    while i < len(argv):
        a = argv[i]
        if a in BINDS:
            out.append((argv[i + 2], argv[i + 1]))
            i += 3
        elif a in OTHERS:
            out.append((argv[i + 1], None))
            i += 2
        elif a == "--tmp-overlay":              # `--overlay-src c --tmp-overlay c`: the disk's folder, changes thrown away
            out.append((argv[i + 1], argv[i - 1]))
            i += 2
        else:
            i += 1
    return out


def _disk(mounts, p):
    """The path on the disk of what the box shows at `p` (no link on the way to it); None: a place of the box's own."""
    for place, src in reversed(mounts):
        if under(p, place):
            return src and os.path.normpath(os.path.join(src, os.path.relpath(p, place)))
    return None


def _there(mounts, p):
    """Whether the box has something at `p`: from the disk, or a mount at or below it that no later one covers."""
    for place, src in reversed(mounts):
        if under(place, p):
            return True
        if under(p, place):
            return bool(src) and os.path.lexists(_disk(mounts, p))
    return False


def _way(mounts, p):
    """`p` with every link followed that the box shows on the way; None: a circle."""
    cur, left, hops = "/", p.split("/")[::-1], 0
    while left:
        part = left.pop()
        if part in ("", "."):
            continue
        if part == "..":
            cur = os.path.dirname(cur)
            continue
        disk = _disk(mounts, os.path.join(cur, part))
        try:
            to = os.readlink(disk) if disk else None
        except OSError:                         # no link, or nothing there
            to = None
        if to is None:
            cur = os.path.join(cur, part)
            continue
        hops += 1
        if hops > HOPS:
            return None
        cur = "/" if to.startswith("/") else cur
        left += to.split("/")[::-1]
    return cur


def _free(mounts, way, real):
    """Whether `real` may be bound at `way`: nothing is there, or `real` itself, or a folder bwrap made for mounts below it, and each of
    those shows the same after the bind (a part of `real` in its own place, or a link in `real` that leads to it)."""
    if not _there(mounts, way) or _disk(mounts, way) == real:
        return True
    if _disk(mounts, way) is not None:
        return False
    after = mounts + [(way, real)]
    for place, src in reversed(mounts):
        if under(place, way):
            end = _way(after, place)
            if not (src and end and _disk(after, end) == src):
                return False
        elif under(way, place):                 # it covers what was mounted before
            break
    return True


def places(argv, p):
    """Where `p` belongs in the box whose arguments so far are `argv`: its real place, and its other spelling unless a link the box shows
    leads from there to the real place. A link that ends at a name the box lacks (one more link, in a folder that is not there), or where
    earlier binds put the same folder or parts of it: that name. Anything else stays as spelled, so bwrap refuses it rather than cover
    what is there."""
    real, spelled = os.path.realpath(p), os.path.abspath(p)
    if spelled == real:
        return [real]
    mounts = _mounts(argv) + [(real, real)]     # the real place is mounted first
    way = _way(mounts, spelled)
    if way == real:
        return [real]
    return [real, way if way and _free(mounts, way, real) else spelled]


def suite_times():
    """[the folder where `tests/run_suite.sh` keeps how long each test file took, the same rule], made when it is missing: the one place besides
    its tree that a merge suite's box writes. []: it cannot be made, or it or `ccbridge` above it is a link (a job may have left it, and it
    must not open what it points at): the suite then runs without known times."""
    top = os.path.realpath(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"))
    p = os.path.join(top, "ccbridge", "suite-times")
    try:
        if os.path.realpath(p) != p:
            return []
        os.makedirs(p, exist_ok=True)
    except OSError:
        return []
    return [p]


def last_words(p):
    """The last line in the pipe of the ended process `p` (`Popen`): its stderr, else its stdout (both in one). "" without one. Never
    waits: somebody else may hold the pipe open."""
    for fh in (p.stderr, p.stdout):
        got = b""
        try:
            if not fh:
                continue
            os.set_blocking(fh.fileno(), False)
            for _ in range(64):                 # a pipe holds 64 KB; whoever still writes does not keep us
                part = os.read(fh.fileno(), TAIL)
                if not part:
                    break
                got = (got + part)[-TAIL:]
        except (OSError, ValueError):           # empty and still open; closed
            pass
        lines = [ln.strip() for ln in got.decode("utf-8", "replace").splitlines() if ln.strip()]
        if lines:
            return "".join(c if c.isprintable() else "?" for c in lines[-1])
    return ""


def refusal(code, words):
    """The whole text for a bwrap that ended with `code` before the box stood. Too long: the middle goes, the reason stands at the end."""
    text = f"the box did not start: bwrap ended (exit {code})" + (f": {words}" if words else "; its own words are in the error output")
    half = (ROOM - 5) // 2
    return text if len(text) <= ROOM else text[:half] + " ... " + text[-half:]
