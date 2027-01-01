# -*- coding: utf-8 -*-
"""Which version of the page's files the board serves (`webapi`): a hash of their names and contents, so a restart with the
same files, or a file written again with the same bytes, is the same version. `index.html` carries the one it was served with
(`stamp`), every runs.json / runs-delta.json answer the one of now (header `HEADER`, on a 304 too); the page compares them
(web/newversion.js). A file is read again only when its stat changed, so a poll costs a stat per file. Standard library only."""
import hashlib
import os
import stat

HEADER = "X-Ccbridge-Web"

_seen = {}                               # real path -> (its stat key, its digest)


def _digest(folder, name):
    """The digest of `folder`/`name` when the board serves it (a file that lies in `folder`), else None."""
    path = os.path.join(folder, name)
    try:
        st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode):                     # as `webapi.web_file`: only a target in the same folder
            path = os.path.realpath(path)
            if os.path.dirname(path) != folder:
                return None
            st = os.stat(path)
        if not stat.S_ISREG(st.st_mode):
            return None
        key = (st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_ino)
        held = _seen.get(path)
        if not held or held[0] != key:
            with open(path, "rb") as fh:
                held = _seen[path] = (key, hashlib.sha256(fh.read()).hexdigest())
        return held[1]
    except OSError:
        return None


def of(web_dir, served, vendor):
    """-> the version of the files in `web_dir` whose name `served(name)` accepts, and of `vendor` in vendor/xterm/;
    "" when the folder cannot be listed."""
    top = os.path.realpath(web_dir)
    try:
        names = [n for n in os.listdir(top) if served(n)]
    except OSError:
        return ""
    deep = os.path.realpath(os.path.join(top, "vendor", "xterm"))
    if not deep.startswith(top + os.sep):
        vendor = ()
    whole = hashlib.sha256()
    for shown, folder, name in [(n, top, n) for n in sorted(names)] + [("vendor/" + n, deep, n) for n in sorted(vendor)]:
        got = _digest(folder, name)
        if got:
            whole.update(f"{shown}\0{got}\n".encode("utf-8"))
    return whole.hexdigest()[:16]


def stamp(page, version):
    """index.html with the version of the files it was served with, for the page to compare with."""
    if not version:
        return page
    return page.replace(b"</head>", b'<meta name="ccb-version" content="%s">\n</head>' % version.encode("ascii"), 1)
