# -*- coding: utf-8 -*-
"""`ccbridge store import`, the steps "list", "copy" and "look again" (docs/design/STORE.md 4): what lies in a home, and its dated copy.

- `listing(root)`: every file with its fate (`store_fates`), the ones whose fate is `table` or `dropped` with their sha256. A folder that holds nobody's
  state (`TREES`: worktrees, panes, scratch, Claude accounts ...) is one entry and is not walked. What no row of the design names is in `unknown`; a folder at the top
  that `--leave` names is only in `left`, never looked into.
- `copy(...)`: the files with a sha256 into `H/before-store-<date>/`, folders 0500, files 0400, `MANIFEST.sha256` last: a copy without it is not whole.
  Files that stay where they are are not copied: some hold secrets, and one more place for those is one too many.
- An original is only ever opened for reading."""
import collections
import contextlib
import errno
import hashlib
import json
import os
import re
import stat
import time

from . import store_fates
from .store_load import Stop

File = collections.namedtuple("File", "path fate kind bytes mtime mode ino sha")
MANIFEST = "MANIFEST.sha256"
COPY = re.compile(r"before-store-\d{4}-\d\d-\d\d(-\d+)?")
TREES = re.compile(r"term|accounts|worktrees|scratch|reports|briefs|audits|mast-stage|mergeq/[^/]+/(wt|runs)|overview/home|app/web(-cache)?|vlint|testenv|"
                   r"window-requests|lab-quarantine|stopall-bg|jobs/[^/]+/downloads", re.S)
BLOCK = 1 << 20


class Listing:
    def __init__(self, root):
        self.root, self.files, self.unknown, self.odd, self.left, self.folders = root, {}, [], [], [], collections.Counter()

    def of(self, *fates):
        return {p: f for p, f in self.files.items() if f.fate in fates}


def show(path):
    """A name as it can be printed."""
    return path.encode("utf-8", "backslashreplace").decode("utf-8")


def digest(path):
    """(sha256, bytes) of a file."""
    h, n = hashlib.sha256(), 0
    with open(path, "rb") as fh:
        while True:
            b = fh.read(BLOCK)
            if not b:
                return h.hexdigest(), n
            h.update(b)
            n += len(b)


def leave(root, names):
    """The names of `--leave`, each once. Stop: one is no folder at the top of `root`, or a row of the design names it."""
    for n in names:
        if "/" in n:
            raise Stop(f"--leave {show(n)}: only the name of a folder at the top, without a `/`; nothing was changed")
        if store_fates.top(n):
            raise Stop(f"--leave {show(n)}: docs/design/STORE.md section 1 names it, so it cannot be left out; nothing was changed")
        if not _is_top(root, n):
            raise Stop(f"--leave {show(n)}: there is no such folder in {show(root)}; nothing was changed")
    return sorted(set(names))


def left_before(root, names):
    """What of the names an import that died had left out is still a folder nobody names."""
    return [n for n in names if _is_top(root, n) and not store_fates.top(n)]


def _is_top(root, name):
    return name in os.listdir(root) and stat.S_ISDIR(os.lstat(os.path.join(root, name)).st_mode)


def listing(root, left=()):
    """-> `Listing`, without the folders `left` at the top. A file that goes away while it is looked at is left out."""
    out = Listing(os.path.realpath(root))

    def add(rel, path, tree=False):
        fate = store_fates.fate(rel + "/x" if tree else rel)
        if fate is None:
            out.unknown.append(rel + "/" * tree)
            return
        if fate[0] == "own":
            return
        try:
            st = os.lstat(path)
            sha = None
            if fate[0] in ("table", "dropped") and not tree:
                if stat.S_ISREG(st.st_mode):
                    sha, size = digest(path)
                    st_size = size
                elif fate[0] == "table":
                    out.odd.append(rel)
                    return
            out.files[rel] = File(rel, fate[0], "tree" if tree else fate[1], st_size if sha else st.st_size, st.st_mtime, stat.S_IMODE(st.st_mode), st.st_ino, sha)
        except FileNotFoundError:
            return
        except OSError as e:
            out.odd.append(f"{rel} ({errno.errorcode.get(e.errno, 'error')})")

    def walk(folder, rel):
        try:
            with os.scandir(folder) as it:
                entries = sorted(it, key=lambda e: e.name)
        except FileNotFoundError:
            return
        except OSError as e:
            out.odd.append(f"{rel or '.'}/ ({errno.errorcode.get(e.errno, 'error')})")
            return
        for e in entries:
            p = f"{rel}/{e.name}" if rel else e.name
            if not e.is_dir(follow_symlinks=False):
                add(p, e.path)
            elif rel == "" and p in left:
                out.left.append(p)
            elif TREES.fullmatch(p):
                add(p, e.path, tree=True)
            elif not (rel == "" and (own := store_fates.fate(p + "/x")) and own[0] == "own"):
                if rel in ("tasks", "jobs", "eureka/goals", "eureka/reqs", "eureka/ideas"):
                    out.folders[rel] += 1
                walk(e.path, p)

    walk(out.root, "")
    return out


def check(ls):
    """Stop when a file has no row, or cannot be taken in as it is. A folder at the top that no row names is one name with its number of files."""
    if ls.unknown:
        whole = collections.Counter(p.split("/")[0] for p in ls.unknown if "/" in p and not store_fates.top(p.split("/")[0]))
        single = [p for p in ls.unknown if p.split("/")[0] not in whole]
        said = [f"{show(d)}/ ({n} file{'s' if n > 1 else ''})" for d, n in sorted(whole.items())] + [show(p) for p in single[:20]]
        raise Stop(f"nothing was imported: {len(ls.unknown)} file{'s have' if len(ls.unknown) > 1 else ' has'} no row in docs/design/STORE.md section 1, so "
                   "nobody has said what becomes of them: " + ", ".join(said) + (f" and {len(single) - 20} more" if len(single) > 20 else "") +
                   ("; `--leave NAME` keeps a folder at the top that holds no state of ccbridge out of the import" if whole else ""))
    if ls.odd:
        raise Stop("nothing was imported, these are no plain files that can be read: " + ", ".join(show(p) for p in ls.odd[:20]))


def differ(a, b):
    """The paths of two listings of one folder that are new, gone or changed; a file that may change (`file`) only counts with its name, and one of
    those that go on during a freeze not at all."""
    from . import store_freeze
    out = []
    for p in sorted(set(a.files) | set(b.files) | set(b.unknown) | set(b.odd)):
        x, y = a.files.get(p), b.files.get(p)
        if (x is None or y is None or x.sha != y.sha) and p.split("/")[0] not in store_freeze.FREE:
            out.append(p)
    return out


def panes(root):
    """The folders the Terminal knows. Read here: `termrepos` sets the mode of `term/`, and a dry run changes nothing."""
    out = []
    for name in ("repos.json", "sessions.json"):
        with contextlib.suppress(OSError, ValueError, RecursionError), open(os.path.join(root, "term", name), encoding="utf-8") as fh:
            d = json.load(fh)
            if isinstance(d, dict):
                rows = d.get("repos") if name == "repos.json" else None
                out += [r.get("path") for r in rows or () if isinstance(r, dict)] if name == "repos.json" else [k.rpartition("#")[0] or k for k in d]
    return sorted({p for p in out if isinstance(p, str) and p.startswith("/")})


# --- the dated copy ----------------------------------------------------------------------------------------------------
def copy_name(home):
    """A name for today's copy that is not there yet."""
    base = "before-store-" + time.strftime("%Y-%m-%d")
    n, name = 1, base
    while os.path.lexists(os.path.join(home, name)):
        n += 1
        name = f"{base}-{n}"
    return name


def copy(ls, dest):
    """The files of `ls` that have a sha256 into the new folder `dest`. Stop: one is not any more what was listed."""
    os.mkdir(dest, 0o700)
    made, rows = {dest}, []
    for p, f in sorted(ls.files.items()):
        if f.sha is None:
            continue
        to = os.path.join(dest, p)
        if os.path.dirname(to) not in made:
            os.makedirs(os.path.dirname(to), mode=0o700, exist_ok=True)
            made.add(os.path.dirname(to))
        h = hashlib.sha256()
        try:
            with open(os.path.join(ls.root, p), "rb") as src, open(os.open(to, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
                while True:
                    b = src.read(BLOCK)
                    if not b:
                        break
                    h.update(b)
                    out.write(b)
        except FileNotFoundError:
            raise Stop(f"nothing was imported: {show(p)} went away while it was copied (old code that does not know the freeze?)") from None
        if h.hexdigest() != f.sha:
            raise Stop(f"nothing was imported: {show(p)} changed while it was copied (old code that does not know the freeze?)")
        os.utime(to, (f.mtime, f.mtime))
        os.chmod(to, 0o400)
        rows.append(f"{f.sha}  {show(p)}\n")
    os.sync()                                                   # the files before the list that says they are whole
    path = os.path.join(dest, MANIFEST)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("".join(rows))
        fh.flush()
        os.fsync(fh.fileno())
    os.chmod(path, 0o400)
    for folder, _dirs, _files in os.walk(dest, topdown=False):
        os.chmod(folder, 0o500)


def remove_copy(home, name):
    """The copy an import made that changed nothing. Only a folder of that name in this home."""
    import shutil
    path = os.path.join(home, name or "")
    if not name or not COPY.fullmatch(name) or os.path.islink(path) or not os.path.isdir(path):
        return
    for folder, _dirs, _files in os.walk(path):
        os.chmod(folder, 0o700)
    shutil.rmtree(path)


def reader(root, files, cached=None):
    """`read(path)` -> the file's bytes, which must be those that were listed. `cached`: a dict that keeps them (a dry run: nothing is frozen, so a
    file may change between two looks)."""
    def read(p):
        if cached is not None and p in cached:
            return cached[p]
        try:
            with open(os.path.join(root, p), "rb") as fh:
                b = fh.read()
        except FileNotFoundError:
            raise Stop(f"{show(p)} went away while it was read: run it again") from None
        if cached is not None:
            cached[p] = b
        elif hashlib.sha256(b).hexdigest() != files[p].sha:
            raise Stop(f"{show(p)} is not what was listed: nothing was imported")
        return b
    return read
