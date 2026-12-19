# -*- coding: utf-8 -*-
"""After a `repo rename`: Claude Code's project data (`~/.claude/projects/<key>/`: session transcripts, which a resume
looks up under the cwd's key, and auto memory `memory/`) follows the repo to its new path's key.

`follow` runs once the repo itself is renamed, under the rename's locks and before its panes start again. It never
raises, an interrupt included: every outcome is a line in `rename.log`, a failure leaves the rename as done. Per key
folder of the repo:
- the new key is free: the folder is renamed (atomic), the whole of it;
- the new key exists: what it lacks is copied (`_copy_missing`), nothing is overwritten but a transcript the old folder
  has a longer copy of (`_outdated`), nothing written through a link. With every file there, the old folder leaves its
  key in one rename (renaming the repo back must not find the old state) and then goes to the Trash; it stays set aside
  when that fails or when it holds another version of a file (`_put_away`). It stays in place when something could not
  be copied;
- another repo has the same key (`my.app` / `my_app`: the key is lossy): only the transcripts that are provably this
  repo's go along (`_own_items`); the rest, `memory/` too, stays with the folder.
A folder belongs to the path its name encodes, whatever `cwd` its transcripts record: after an earlier rename they
still name the older path. Only the exact key is looked up: a worktree's or a prefix-sharing repo's never matches.

Key encoding: every character but ASCII letters and digits becomes `-` (measured on the existing folders: 573 of 575
match, the other two were renamed repos), per UTF-16 unit as Claude Code is JavaScript. Keys above 200 characters get
a suffix ccbridge does not know: those are left and reported."""
import filecmp
import json
import os
import re
import shutil
import stat
import tempfile
import time
import unicodedata

from . import termdelete, termguard, termrepos as tr

KEY_MAX = 200
NAMES_SHOWN = 5
LOCKS = stat.UF_IMMUTABLE | stat.UF_APPEND                # Finder's "Locked" (uchg), append-only (uappnd)


def key(path):
    """Claude Code's folder name for the working directory `path`."""
    return re.sub(r"[^a-zA-Z0-9]", lambda m: "--" if ord(m.group()) > 0xFFFF else "-", path)


def _key_pairs(aliases, dest):
    """[(old key, new key)], the repo's real path first. An accented parent folder has another key per Unicode form:
    old and new are paired in the same form, so the new key is spelled as the existing folder is."""
    out = []
    for a in aliases:
        pairs = [(key(a), key(dest))]
        pairs += [(key(unicodedata.normalize(f, a)), key(unicodedata.normalize(f, dest))) for f in ("NFC", "NFD")]
        out += [p for i, p in enumerate(pairs) if p not in out and p not in pairs[:i]]
    return out


def transcript_cwd(path, lines=40):
    """The working directory a Claude Code transcript records (its first `cwd`), or None."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for _, line in zip(range(lines), f):
                try:
                    doc = json.loads(line)
                except ValueError:
                    continue
                if isinstance(doc, dict) and isinstance(doc.get("cwd"), str) and doc["cwd"]:
                    return doc["cwd"]
    except OSError:
        pass
    return None


def _ours(cwd, aliases):
    return any(cwd == a or cwd.startswith(a.rstrip(os.sep) + os.sep) for a in aliases)


def _shared(src, aliases, others):
    """Another repo uses the key folder `src` too: a known one (by identity: APFS ignores case), or a folder ccbridge
    does not know that a transcript in `src` was started in. Only an existing folder counts: a finished task keeps the
    path it was made with, which may be this repo's own older name."""
    proj = src.parent
    if any(os.path.isdir(p) and termguard.same(proj / key(p), src) for p in others):
        return True
    for f in src.glob("*.jsonl"):
        cwd = transcript_cwd(f)
        if cwd and not _ours(cwd, aliases) and os.path.isdir(cwd) and termguard.same(proj / key(cwd), src):
            return True
    return False


def _own_items(src, aliases, dest):
    """Names in a shared `src` that are this repo's: transcripts `sessions.json` maps to it or that were started in it,
    each with its side folder (subagents, tool results)."""
    mine, theirs = set(), set()
    for k, sid in tr._sessions().items():
        path = k.rpartition("#")[0]
        (mine if path in aliases or os.path.realpath(path) == dest else theirs).add(sid)
    out = []
    for f in sorted(src.glob("*.jsonl")):
        cwd = None if f.stem in mine or f.stem in theirs else transcript_cwd(f)
        if f.stem in mine or (cwd and _ours(cwd, aliases)):
            out += [f.name] + ([f.stem] if (src / f.stem).is_dir() else [])
    return out


class _Result:
    def __init__(self):
        self.done, self.kept, self.failed = 0, [], []
        self.blocked, self.locked = [], []                   # not copied: its place is taken; copied with its lock
        self.differ, self.updated = [], []                   # kept and not the same; a longer transcript took its place


def _flags(st):
    return getattr(st, "st_flags", 0)                        # Linux's stat has none: nothing there is locked so


def _unlock(path):
    """Clear `path`'s lock flags (a locked file can be neither linked nor removed). -> its flags when it had any."""
    flags = _flags(os.lstat(path))
    if flags & LOCKS:
        os.chflags(path, flags & ~LOCKS)
        return flags
    return 0


def _stamp(p):
    st = os.lstat(p)
    return st.st_ino, st.st_mode, st.st_size, st.st_mtime_ns


def _prefix(b, a):
    """Is the file `b` the beginning of the longer file `a`?"""
    if os.path.getsize(b) >= os.path.getsize(a):
        return False
    with open(b, "rb") as f, open(a, "rb") as g:
        while True:
            part = f.read(1 << 20)
            if not part:
                return True
            if part != g.read(len(part)):
                return False


def _whole_lines(p):
    """Does the (not empty) file `p` end with a line end? A line cut short would swallow the next one appended."""
    with open(p, "rb") as f:
        f.seek(-1, os.SEEK_END)
        return f.read(1) == b"\n"


def _outdated(a, b, rel):
    """Is `b` an earlier state of the transcript `a`? Claude Code only appends to a transcript (memory is edited); a
    locked `b` is left alone."""
    if not rel.endswith(".jsonl") or rel.split(os.sep)[0] == "memory":
        return False
    try:
        sa, sb = os.lstat(a), os.lstat(b)
        return stat.S_ISREG(sa.st_mode) and stat.S_ISREG(sb.st_mode) and not _flags(sb) & LOCKS and _prefix(b, a)
    except OSError:                                          # unreadable: kept, and not known to be equal
        return False


def _copy_file(a, b, over=False):
    """Copy `a` to the free name `b`: complete or not at all, never over a file made meanwhile (FileExistsError).
    `over`: replace the transcript `b`, if it still is the beginning of `a`'s copy and that ends with a whole line
    (else FileExistsError).
    -> True when `a` is locked (its copy then is too)."""
    if os.path.islink(a):
        os.symlink(os.readlink(a), b)
        return False
    fd, tmp = tempfile.mkstemp(prefix=".ccbridge-", dir=os.path.dirname(b))
    try:
        os.close(fd)
        shutil.copy2(a, tmp)                                 # copies the lock flags too
        flags = _unlock(tmp)
        if over:
            was = _stamp(b)
            if not _prefix(b, tmp) or not _whole_lines(tmp) or _stamp(b) != was:
                raise FileExistsError(b)
            os.replace(tmp, b)
        else:
            os.link(tmp, b)
    finally:
        if os.path.lexists(tmp):
            _unlock(tmp)
            os.unlink(tmp)
    if flags:
        os.chflags(b, flags)
    return bool(flags)


def _real_dir(p):
    return os.path.isdir(p) and not os.path.islink(p)


def _equal(a, b):
    """The same bytes, or two links with the same target. What cannot be read is not known to be equal."""
    try:
        if os.path.islink(a) or os.path.islink(b):
            return os.path.islink(a) and os.path.islink(b) and os.readlink(a) == os.readlink(b)
        filecmp.clear_cache()                                # it trusts size and mtime
        return filecmp.cmp(a, b, shallow=False)
    except OSError:
        return False


def _taken(a, b, res, rel):
    """`b` exists: a file there counts as present (kept), as does a link for a link; else `a`'s content is missing."""
    present = not _real_dir(a) and (os.path.isfile(b) or (os.path.islink(a) and os.path.islink(b)))
    (res.kept if present else res.blocked).append(rel)
    if present and not _equal(a, b):
        res.differ.append(rel)


def _copy_missing(a, b, res, rel):
    """Copy what `b` lacks of `a` (a file or a folder, recursively); one failing entry does not stop the others. A link
    at `b` is never followed: it may lead out of the projects folder, or into another repo's memory."""
    try:
        if _real_dir(a):
            made = not os.path.lexists(b)
            if made:
                os.mkdir(b)
            elif not _real_dir(b):
                _taken(a, b, res, rel)
                return
            for name in sorted(os.listdir(a)):
                _copy_missing(os.path.join(a, name), os.path.join(b, name), res, os.path.join(rel, name))
            if made:
                shutil.copystat(a, b)
        elif not os.path.lexists(b):
            if _copy_file(a, b):
                res.locked.append(rel)
            res.done += 1
        elif _outdated(a, b, rel):
            if _copy_file(a, b, over=True):
                res.locked.append(rel)
            res.updated.append(rel)
        else:
            _taken(a, b, res, rel)
    except FileExistsError:                                  # made meanwhile
        _taken(a, b, res, rel)
    except Exception as e:  # noqa: BLE001 - reported; the other entries still follow
        res.failed.append(f"{rel}: {type(e).__name__}: {e}")


def _snapshot(d):
    """{relative path: inode, mode, size, mtime} of everything but the folders under `d`."""
    out = {}
    for root, dirs, files in os.walk(d):
        for p in [os.path.join(root, n) for n in dirs + files]:
            if not _real_dir(p):
                try:
                    out[os.path.relpath(p, d)] = _stamp(p)
                except OSError:                              # gone meanwhile
                    pass
    return out


def _away_path(src):
    """A free place for the old key folder, where no path's key leads (keys hold no `.`): `.renamed-<time>/<old key>`,
    so that it keeps its name in the Trash. A link stays beside its old name: its target may be relative."""
    for d in src.parent.glob(".renamed-*"):                  # emptied since: Finder moved the folder late
        _rmdir(d)
    link, stamp = os.path.islink(src), f".renamed-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}"
    base = f"{src}{stamp}" if link else str(src.parent / stamp)
    cand, n = base, 1
    while os.path.lexists(cand):
        n += 1
        cand = f"{base}-{n}"
    if link:
        return cand
    os.mkdir(cand, 0o700)
    return os.path.join(cand, src.name)


def _rmdir(d):
    try:
        os.rmdir(d)
    except OSError:                                          # not empty, or gone
        pass


def _catch_up(away, dst, seen, res):
    """The old folder is off its key: copy what was written to it since `seen`, the state before the copy (a session
    outside ccbridge's panes may still run). -> why it must not go to the Trash, or None"""
    now = _snapshot(away)
    if now != seen:
        late = _Result()
        for name in sorted(os.listdir(away)):
            _copy_missing(os.path.join(away, name), str(dst / name), late, name)
        res.done += late.done
        res.kept = [n for n in res.kept if n not in late.updated]      # what the text says of a name: its last state
        res.kept += [n for n in late.differ if n not in res.kept]
        res.updated = [n for n in res.updated if n not in late.differ]
        res.locked += [n for n in late.locked if n not in res.locked]
        res.updated += [n for n in late.updated if n not in res.updated]
        res.differ, res.failed, res.blocked = late.differ, late.failed, late.blocked
        if _snapshot(away) != now:
            return "it is still being written to"
    if res.failed or res.blocked:
        return "what was written to it meanwhile could not be copied"
    if res.differ:
        return f"it has another version of {_names(sorted(res.differ))}"
    return "it is a link" if os.path.islink(away) else None   # Finder may take the folder a link leads to


def _put_away(src, dst, seen, res):
    """Take the old key folder, all of it now under the new key, off its key in one rename, and only then ask for the
    Trash (`termdelete.trash`; Finder may take a minute, or act after its timeout): whatever happens meanwhile, the
    folder is not under its key and the request names no live one. -> what happened."""
    away, asked = None, False
    try:
        away = _away_path(src)
        os.rename(src, away)
        try:                                                 # first: after a kill only this line names the place
            _log(f"{src} is now {away}, next the Trash (no line after this one: look there, then in the Trash)")
        except Exception:  # noqa: BLE001 - a log that fails stops nothing
            pass
        why = _catch_up(away, dst, seen, res)
        if not why:
            asked = True
            return f"the old folder is in the Trash: {termdelete.trash(away)}"
    except BaseException as e:  # noqa: BLE001 - Ctrl-C too: the text must say where the folder is
        why = "Finder did not answer" if isinstance(e, termdelete.FinderTimeout) else f"{type(e).__name__}: {e}"
        if asked and (isinstance(e, termdelete.FinderTimeout) or not isinstance(e, Exception)):
            why += "; Finder may still move it: if it is not there, check the Trash"
    finally:
        if away and os.path.dirname(away) != str(src.parent):
            _rmdir(os.path.dirname(away))                    # only when the folder is not in it (any more)
    if away and os.path.lexists(away):
        return f"the old folder is now {away} (not moved to the Trash: {why})"
    if not asked and os.path.lexists(src):
        return f"the old folder stays: renaming it aside FAILED: {why}"
    return f"the old folder was moved, look in the Trash for {src.name} ({why})"


def _names(items):
    more = len(items) - NAMES_SHOWN
    return ", ".join(items[:NAMES_SHOWN]) + (f" and {more} more" if more > 0 else "")


def _follow_one(src, dst, aliases, dest, others):
    """Move or copy one key folder. -> (what happened, worth reporting beyond the log?)"""
    shared = _shared(src, aliases, others)
    if not shared and not os.path.lexists(dst):
        os.rename(src, dst)
        return f"moved {src} -> {dst}", False
    if os.path.lexists(dst) and not _real_dir(dst):
        return f"not copied: {dst} is a link or a file, never written through; {src} stays", True
    seen = {} if shared else _snapshot(src)                  # before the copy: what is written later shows
    names = _own_items(src, aliases, dest) if shared else sorted(os.listdir(src))
    rest = "another repo has the same key, the rest (memory too) stays with it"
    if not names:
        return f"nothing to carry from {src} ({rest if shared else 'empty'})", shared
    res, move = _Result(), not os.path.lexists(dst)
    if move:
        os.mkdir(dst)
    for name in names:
        if move:
            try:
                os.rename(src / name, dst / name)
                res.done += 1
            except OSError as e:
                res.failed.append(f"{name}: {type(e).__name__}: {e}")
        else:
            _copy_missing(str(src / name), str(dst / name), res, name)
    if not shared:
        rest = "the old folder stays" if res.failed or res.blocked else _put_away(src, dst, seen, res)
    text = f"{'moved' if move else 'copied'} {res.done} item(s) {src} -> {dst} ({rest})"
    for what, items in (("replaced by the old folder's longer copy", res.updated),
                        ("not overwritten", sorted(res.kept, key=lambda n: not n.startswith("memory"))),
                        ("not copied, a link or another kind of file is in its place", res.blocked),
                        ("locked, the copy too", res.locked), ("FAILED", res.failed)):
        if items:
            text += f"; {what}: {_names(items)}"
    return text, True


def _log(text):
    tr._log("claude project data: " + text.encode("utf-8", "backslashreplace").decode("utf-8"))


def follow(aliases, dest, others):
    """Carry the project data of the repo just renamed to `dest`. `aliases`: its old path, then that folder's other
    spellings; `others`: the other known repos' paths. Never raises. -> notes for the repo's status (a plain move
    makes none)."""
    notes, found, proj = [], False, tr.claude_projects()

    def say(text, note):
        if note:
            notes.append(f"claude project data: {text}")
        _log(text)
    try:
        for old, new in _key_pairs(aliases, dest):
            if max(len(old), len(new)) > KEY_MAX:
                found = True
                say(f"left as is: the path's key is longer than {KEY_MAX} characters ({old[:40]}...)", True)
                continue
            src, dst = proj / old, proj / new
            if not src.is_dir():
                continue
            found = True
            if termguard.same(src, dst):
                say(f"{src} stays: the new path has the same key", False)
                continue
            try:
                text, note = _follow_one(src, dst, aliases, dest, others)
            except Exception as e:  # noqa: BLE001 - the repo is renamed; its other keys still follow
                text, note = f"FAILED {src} -> {dst}: {type(e).__name__}: {e}", True
            say(text, note)
        if not found:
            say(f"none under {proj / key(aliases[0])}", False)
    except BaseException as e:  # noqa: BLE001 - never fails the rename: Ctrl-C ends the copying, the rename is done
        text = f"FAILED: {type(e).__name__}: {e}"
        if not isinstance(e, Exception):
            text = f"INTERRUPTED ({type(e).__name__}): what did not follow yet is still under {proj / key(aliases[0])}"
        notes.append(f"claude project data: {text}")
        try:
            _log(text)
        except Exception:  # noqa: BLE001 - the note still says it
            pass
    return notes
