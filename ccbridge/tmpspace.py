# -*- coding: utf-8 -*-
"""Is the temp folder's file system nearly full? A row in `ccbridge doctor`, one line under NEEDS YOU of `board` and `tick`.

/tmp is often a tmpfs with a fixed number of inodes: many small files fill it long before its bytes do, and then every
program on the machine fails with "No space left on device". One statvfs, plain text, no notice; the line is no item, so
it wakes no watch. A file system that counts no inodes (btrfs reports 0) has no inode share. $CCBRIDGE_TMP_CHECK=off
(tests): not looked at."""
import os

LIMIT = 80          # percent; above it we warn
ADVICE = ("remove scratch folders of your own there that are no longer used (`du --inodes -d1 {dir} | sort -n | tail` "
          "shows the large ones) before programs fail with \"No space left on device\"")


def folder():
    """The temp folder. Not `tempfile.gettempdir`: that writes a file to try it, and on a full /tmp answers /var/tmp."""
    for var in ("TMPDIR", "TEMP", "TMP"):
        d = os.environ.get(var)
        if d and os.path.isdir(d):
            return os.path.abspath(d)
    return "/tmp"


def _share(total, free, avail):
    """Percent in use as `df` counts it: of what this user can use, rounded up. None: nothing is counted there."""
    used = total - free
    usable = used + avail
    return None if total <= 0 or usable <= 0 else -(-100 * used // usable)


def usage(path=None):
    """{"dir", "inodes", "bytes"}: percent in use, None when not counted. None: switched off or not readable."""
    if os.environ.get("CCBRIDGE_TMP_CHECK") == "off":
        return None
    path = path or folder()
    try:
        s = os.statvfs(path)
    except OSError:
        return None
    return {"dir": path, "inodes": _share(s.f_files, s.f_ffree, s.f_favail),
            "bytes": _share(s.f_blocks, s.f_bfree, s.f_bavail)}


def _shares(u):
    return ", ".join(f"{u[k]}% of its {k}" for k in ("inodes", "bytes") if u[k] is not None)


def warning(u=None):
    """The one line, or "" when there is room."""
    u = u or usage()
    if not u or max(u["inodes"] or 0, u["bytes"] or 0) <= LIMIT:
        return ""
    over = {k: v if k == "dir" or (v or 0) > LIMIT else None for k, v in u.items()}
    return f"{u['dir']} is nearly full: {_shares(over)} used; " + ADVICE.format(dir=u["dir"])


def board_lines():
    line = warning()
    return ["  " + line] if line else []


def doctor_row():
    u = usage()
    if u is None:
        return "INFO", "temp folder", f"{folder()}: not checked"
    line = warning(u)
    return ("WARN" if line else "OK"), "temp folder", line or f"{u['dir']}: {_shares(u) or 'nothing counted'} used"
