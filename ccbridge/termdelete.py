# -*- coding: utf-8 -*-
"""`repo delete` / the Terminal tab's delete control: move a repo's folder to the macOS Trash (never `rm`).

`delete(path, confirm_name=)`: `confirm_name` must equal the folder's name. Refused (ValueError) when the path is not
an existing directory or not a known repo; by `termguard.path_refusal` (`/`, `$HOME` and its ancestors, volume roots, the macOS
folders, ccbridge's own checkout / state / frozen source, beacon_home, `~/.claude`; by identity, so another letter case is
caught: review R3 F2, F6; a git repo strictly inside `~/.ccbridge/scratch/` with its own `.git` passes it, not `scratch` itself,
`scratch/orchestrator`, `scratch/eureka` or the rest of ccbridge's home: `termguard.scratch_repo`); while a live rename / delete
owns it (per-call token: F9); from the CLI inside one of the repo's own panes; when an open task or a live job is in or around
it (`termrepos.in_use`: F3); when it contains another known repo (F3) or has other git worktrees (F4).

Order (like `termrename`): under the start lock `resources.lock()` then the registry flock check and mark the repo
"deleting" (pid, start time, token, the folder's dev/ino; `termsess.start` refuses its panes); stop every pane 0..6
outside the locks; under both locks re-check, stop the panes again, check the folder is still the one checked (F1),
set the pane state aside (pane dirs and `sessions.json` entries under every spelling of the folder, by identity:
`termrename.spellings_of`, rename's rule, kept in the record for `finish_stale`; per-name override / notes (Eureka's
too) / reports unless another known repo shares the file, `termrename.namesake_of`; to `~/.ccbridge/term/deleted/<stamp>-<name>-XXXX/`
with a manifest: F5), move the folder to the Trash (Finder via `osascript`, so "Put Back" works; only when Finder automation is refused,
`~/.Trash/<name>[ <time>[-N]]`, never overwriting; a Finder timeout moves nothing: F10), drop the rows and the record. A failed move puts the pane state back; a delete whose process died is finished or undone by `finish_stale` on the next listing / create / delete.
Every outcome goes to `~/.ccbridge/term/delete.log`. -> {"name", "path", "trashed_to", "history_trashed_to", "history_error"}: after the
folder, the repo's task history moves too (`termforget`; its failure never undoes the folder move). Store on: their rows are hidden first
(`termforget.hide`) and shown again when the folder did not move (by the next listing, when the store went away meanwhile); a delete that
died is finished by the same command."""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import repoid, resources, store_people, tasks, termguard as guard, termrecord, termrepos as tr

FINDER_TIMEOUT = 60
DIRTY_TIMEOUT = 5
TIMEOUT_MSG = "Finder did not answer, nothing was moved; check the Trash, then retry"
NOT_ALLOWED = ("-1743", "-10004", "not authorized", "not allowed", "not permitted")
FINDER_SCRIPT = ('on run argv\n tell application "Finder"\n  set t to delete (POSIX file (item 1 of argv) as alias)\n'
                 '  return POSIX path of (t as alias)\n end tell\nend run')


class FinderRefused(OSError):
    """osascript failed fast because Finder automation is not allowed: the `~/.Trash` fallback runs."""


class FinderFailed(OSError):
    """Finder did not move the folder for another reason: no fallback."""


class FinderTimeout(OSError):
    """Finder did not answer within FINDER_TIMEOUT: it may still act, so no fallback (review R3 F10)."""


# --- checks -------------------------------------------------------------------------------------
def _real(p):
    return os.path.realpath(os.path.expanduser(str(p)))


protected = guard.protected                               # kept here for callers / tests of the first round


def own_pane(real, environ=None, cwd=None):
    """True when the caller runs in one of this repo's panes (its working directory inside it, or a pane of a repo
    with the same name: `CCBRIDGE_TERM_PANE` = "name:pane")."""
    env = os.environ if environ is None else environ
    try:
        here = os.getcwd() if cwd is None else cwd
    except OSError:
        here = ""
    name = (env.get(tr.PANE_VAR) or "").rpartition(":")[0]
    return tr._inside(here, real) or (bool(name) and name == os.path.basename(real))


def busy(real, token=None):
    """The reason a live rename / delete owns `real` (any process, this one included, unless the record carries this
    call's `token`: review R3 F9), or None."""
    st = tr._read_status().get(real) or {}
    if st.get("state") in ("renaming", "deleting") and (token is None or st.get("token") != token) \
            and guard.owner_alive(st):
        return f"a {st['state'][:-3]}e (pid {st.get('pid')}) is running on it"
    return None


def refusal(real, *, from_cli=False, token=None):
    """The reason `delete` refuses the repo at real path `real`, or None (no confirm check here)."""
    if not os.path.isdir(real):
        return f"not an existing directory: {real}"
    why = guard.path_refusal(real) or busy(real, token) or store_people.rename_refusal(real, real)
    if why:
        return why
    if from_cli and own_pane(real):
        return "run from inside one of this repo's own panes: delete it from another repo's pane or the page"
    why = tr.in_use(real)                                  # known, own code, open task / live job in or around it
    if why:
        return why
    inner = sorted(k for k in tr.known_paths() if k != real and os.path.isdir(k) and tr._inside(k, real)
                   and not guard.same(k, real))
    if inner:                                              # review R3 F3: never trash another known repo with it
        return f"it contains other known repo(s): {', '.join(inner[:3])} (delete or move those first)"
    return tr.worktree_refusal(real, "moving it to the Trash")


def check(path, confirm_name, *, from_cli=False):
    """-> (real, name, (dev, ino) of the folder checked); ValueError."""
    real = tr.resolve(path)
    name = os.path.basename(real)
    if not isinstance(confirm_name, str) or confirm_name != name:
        raise ValueError(f"delete refused: type the folder's name {name!r} to confirm (got {confirm_name!r})")
    with tr._locked():
        ident = guard.folder_ident(real)
        why = refusal(real, from_cli=from_cli) or (ident is None and f"not an existing directory: {real}")
    if why:
        raise ValueError(f"delete refused: {why}")
    return real, name, ident


def dirty(real):
    """True when `git status --porcelain` lists changes, False when clean, None when unknown (no git, timeout)."""
    if not os.path.exists(os.path.join(real, ".git")):
        return None
    try:
        p = subprocess.run(["git", "status", "--porcelain", "--untracked-files=normal"], cwd=real,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=DIRTY_TIMEOUT,
                           env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")})
    except (OSError, subprocess.SubprocessError):
        return None
    return bool(p.stdout.strip()) if p.returncode == 0 else None


# --- the Trash ----------------------------------------------------------------------------------
def finder_trash(real):
    """Finder's "Move to Trash" (Put Back works). -> the path in the Trash. FinderRefused when osascript failed fast
    with a recognised "not allowed" error (the `~/.Trash` fallback may run); FinderTimeout when Finder did not answer
    (it may still act: no fallback, review R3 F10); FinderFailed for any other failure (no fallback either)."""
    try:
        p = subprocess.run(["osascript", "-e", FINDER_SCRIPT, real], stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, timeout=FINDER_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise FinderTimeout(TIMEOUT_MSG)
    except OSError as e:                                   # no osascript at all: nothing can have happened
        raise FinderRefused(f"osascript: {e}")
    out = p.stdout.strip().rstrip("/")
    if p.returncode == 0 and out and not os.path.lexists(real) and os.path.lexists(out):
        return out
    err = (p.stderr or p.stdout).strip()[-300:]
    if p.returncode and os.path.lexists(real) and any(m in err.lower() for m in NOT_ALLOWED):
        raise FinderRefused(f"Finder automation is not allowed (exit {p.returncode}): {err}")
    raise FinderFailed(f"Finder did not move it (exit {p.returncode}): {err}")


def _rename_excl(src, dst):
    """rename that never replaces an existing `dst` (macOS renamex_np RENAME_EXCL; elsewhere check + rename)."""
    if sys.platform == "darwin":
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.renamex_np(os.fsencode(src), os.fsencode(dst), 0x4) != 0:
            e = ctypes.get_errno()
            raise OSError(e, os.strerror(e), dst)
        return
    if os.path.lexists(dst):
        raise FileExistsError(dst)
    os.rename(src, dst)


def home_trash(real):
    """Move to `~/.Trash` under a free name: `<name>`, else `<name> <H.M.S>`, else `<name> <H.M.S>-N`."""
    trash = Path(os.path.expanduser("~")) / ".Trash"
    trash.mkdir(mode=0o700, exist_ok=True)
    base, stamp = os.path.basename(real), time.strftime("%H.%M.%S")
    for n in range(1000):
        cand = trash / (base if n == 0 else f"{base} {stamp}" if n == 1 else f"{base} {stamp}-{n}")
        try:
            _rename_excl(real, cand)
            return str(cand)
        except FileExistsError:
            continue
        except OSError as e:
            if e.errno in (17, 66):                        # EEXIST, ENOTEMPTY: taken, next name
                continue
            raise
    raise OSError(f"no free name for {base} in {trash}")


def trash(real):
    """Finder first; only when Finder automation is refused, `home_trash` (Linux: `termforget.linux_trash`). -> where
    it went."""
    from . import proctree, termforget
    if proctree._linux():
        return termforget.linux_trash(real)
    try:
        return finder_trash(real)
    except FinderRefused as e:
        if not os.path.lexists(real):                      # Finder moved it but did not say where
            raise
        tr._log_to("delete.log", f"Finder refused ({e}); moving {real} under ~/.Trash")
        return home_trash(real)


# --- cleanup ------------------------------------------------------------------------------------
def _stop_panes(*paths):
    from . import termrename
    return termrename._stop_panes(*paths)


def _spellings(real):
    """rename's rule: `real` and every other stored spelling of the folder, by identity. Only while it exists."""
    from . import termrename
    return termrename.spellings_of(real)


def _set_aside(real, name, others, aliases=None):
    """Move the pane directories, sessions.json entries and per-name files out of the way, before the move (so a
    delete killed after it leaves nothing a new repo at the path could inherit: review R3 F5). The planned moves go
    to `<keep>/manifest.json` first, so `_restore` can undo them. `aliases`: the folder's spellings (`_spellings`),
    needed from a caller whose folder is already gone. -> the folder used."""
    from . import eureka_ids, termlaunch, termrename, termsess
    (tr.term_dir() / "deleted").mkdir(mode=0o700, exist_ok=True)
    keep = Path(tempfile.mkdtemp(prefix=f"{time.strftime('%Y%m%d-%H%M%S')}-{name}-", dir=tr.term_dir() / "deleted"))
    aliases = aliases or _spellings(real)
    moves = [(termsess.pane_path(key, pane), keep / termsess.pane_path(key, pane).name)
             for a in aliases for key in tr.pane_keys(a) for pane in eureka_ids.pids_of(key)
             if termsess.pane_path(key, pane).is_dir()]
    owner = termrename.namesake_of(others, real)             # identities, not strings: APFS ignores case (Foo = foo)
    for i, f in enumerate(termrename.per_name_paths(repoid.label(real))):    # override, reports, Claude + Eureka pane notes
        if f.exists() and owner(f) is None:
            moves.append((f, keep / f"{i}-{f.name}"))
    termlaunch._write_json(keep / "manifest.json", {"path": real, "moves": [[str(a), str(b)] for a, b in moves]})
    try:
        for src, dst in moves:
            if src.is_dir() and src.parent == tr.term_dir():
                try:
                    os.unlink(src / "s")                   # a stopped host's stale socket
                except OSError:
                    pass
            os.rename(src, dst)
        with termlaunch.sessions_lock(tr.term_dir()):
            data = tr._sessions()
            gone = {k: v for k, v in data.items() for p in [eureka_ids.session_split(k)[0]]
                    if p is not None and (_real(p) == real or p in aliases)}
            if gone:
                termlaunch._write_json(keep / "sessions.json", gone)
                termlaunch.write_sessions(tr.term_dir(), {k: v for k, v in data.items() if k not in gone})
    except BaseException:
        _restore(keep)                                     # half set aside: put back what moved
        raise
    return keep


def _restore(keep, places=None):
    """Undo `_set_aside` (the move did not happen): moves back what is still in `keep` and not taken at its old place,
    sessions.json entries back unless the key has a newer one. Idempotent. `places`: {old place: the place it has now}."""
    from . import termlaunch
    keep, places = Path(keep), places or {}
    try:
        doc = json.loads((keep / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    for src, dst in reversed(doc.get("moves") or []):
        if os.path.lexists(dst) and not os.path.lexists(places.get(src, src)):
            os.rename(dst, places.get(src, src))
    try:
        gone = json.loads((keep / "sessions.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        gone = {}
    if isinstance(gone, dict) and gone:
        with termlaunch.sessions_lock(tr.term_dir()):
            data = tr._sessions()
            termlaunch.write_sessions(tr.term_dir(), dict(gone, **data))
        os.rename(keep / "sessions.json", keep / "sessions.restored.json")
    os.rename(keep / "manifest.json", keep / "manifest.restored.json")


def _drop_rows(real, aliases=()):
    gone = {real, *aliases}
    repoid.drop(real)
    tr._write_registry([r for r in tr._read_registry() if _real(r["path"]) != real
                        and r["path"] not in gone and os.path.abspath(r["path"]) not in gone])


def _own(real, token, **changes):
    """Update (changes) or drop (no changes) the status record of `real` only while it is this call's own."""
    doc = tr._read_status()
    if (doc.get(real) or {}).get("token") != token:
        return False
    if changes:
        doc[real] = dict(doc[real], **changes)
    else:
        doc.pop(real)
    _write_status(doc)
    return True


def _do_delete(real, name, ident, mover, items):
    from . import termforget
    owner = guard.owner_fields()
    token = owner["token"]
    with resources.lock(), tr._locked():
        why = refusal(real, token=token) or guard.same_folder(real, ident)
        if why:
            raise ValueError(f"delete refused: {why}")
        prev, hidden = tr._read_status().get(real), []     # hidden: what only a failed delete of this path hid
        if prev and prev.get("state") in ("renaming", "deleting"):
            prev, hidden = None, prev.get("hides") or []   # the record itself is never restored (review R3 F9)
        aliases = _spellings(real)
        tr.put_status(real, state="deleting", path=real, name=name, ident=list(ident), hides=hidden, **owner)
    moved, ok, trashed_to, kept = False, False, None, None
    try:
        _stop_panes(*aliases)
        with resources.lock(), tr._locked():
            why = refusal(real, token=token)
            if why:
                raise ValueError(f"delete refused after stopping the panes: {why}")
            others, aliases = tr.known_paths() - {real}, _spellings(real)
            _stop_panes(*aliases)                          # a pane start that raced the mark
            why = guard.same_folder(real, ident)           # right before the move (review R3 F1)
            if why:
                raise ValueError(f"delete refused: {why}")
            _own(real, token, aliases=aliases)             # for finish_stale: no identity once the folder is gone
            if tasks.on():                                 # the rows first, in one transaction (docs/design/STORE.md 2)
                hidden = termforget.own(items, hidden)     # before `hide`: it can fail with the rows hidden (the answer was lost)
                _own(real, token, hides=hidden)            # for finish_stale: shown again if the folder stays
                termforget.hide(items, "delete")
            kept = _set_aside(real, name, others, aliases)
            _own(real, token, kept=str(kept))
            try:
                trashed_to = mover(real)
                moved = True
            except BaseException:
                moved = not os.path.lexists(real)          # Finder moved it but did not say where
                if not moved:
                    _restore(kept)
                raise
            finally:
                if moved:
                    _drop_rows(real, aliases)
                    termrecord.drop_repo([real, *aliases])   # its panes are not restored after a reboot
            _own(real, token)
            ok = True
    finally:
        shown = ok or moved or termforget.unhide(hidden)
        if not ok:                                         # never leave this call's "deleting" mark behind
            with tr._locked():
                if not shown:                              # the store went away: nobody's mark, so the next listing shows them
                    _own(real, token, pid=None, prev=prev)
                elif _own(real, token) and prev and not moved:
                    doc = tr._read_status()
                    doc.setdefault(real, prev)
                    _write_status(doc)
    return trashed_to, kept


def finish_stale():
    """A "deleting" record whose process died (pid + start time): its folder gone or replaced -> finish the cleanup
    (registry rows, sessions.json entries, pane dirs, idempotent); the same folder still there -> undo the set-aside.
    The record is dropped either way (kept while the store is away). -> the paths handled. The caller holds no lock (review R3 F5)."""
    def stale(doc):
        return [p for p, r in doc.items() if r.get("state") == "deleting" and not guard.owner_alive(r)]
    if not stale(tr._read_status()):
        return []
    from . import termforget
    done = []
    with tr._locked():
        doc = tr._read_status()
        for p in stale(doc):
            rec, now = doc.pop(p), guard.folder_ident(p)
            if now is None or (rec.get("ident") and now != tuple(rec["ident"])):
                aliases = rec.get("aliases") or [p]
                _drop_rows(p, aliases)
                others = tr.known_paths() - {_real(a) for a in aliases}
                kept = _set_aside(p, rec.get("name") or os.path.basename(p), others, aliases)
                tr._log_to("delete.log", f"finished a dead delete (pid {rec.get('pid')}) of {p} (pane state: {kept})")
            else:
                if rec.get("kept"):
                    _restore(rec["kept"])
                if rec.get("hides") and not termforget.unhide(rec["hides"], quiet=True):
                    doc[p] = rec                           # the store is away: the next listing tries again
                    continue
                if rec.get("prev"):
                    doc[p] = rec["prev"]
                tr._log_to("delete.log", f"rolled back a dead delete (pid {rec.get('pid')}) of {p}: still there")
            done.append(p)
        _write_status(doc)
    return done


def _write_status(doc):
    tmp = f"{tr.status_path()}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=1)
    os.replace(tmp, tr.status_path())


def delete(path, *, confirm_name, mover=None, from_cli=False):
    """Move a known repo to the Trash (see the module doc). -> {"name", "path", "trashed_to"}; ValueError."""
    from . import termforget
    gone = None if any(r["name"] == path for r in tr.extra_repos()) else termforget.left_repo(path)   # the listing finishes stale deletes
    if gone:                                               # one that died after the folder went (store on): before ./NAME
        return termforget.finish_delete(gone, confirm_name)
    real, name, ident = check(path, confirm_name, from_cli=from_cli)
    items = termforget.find(real)                          # identity, while the folder exists; moved after it
    was = any(_real(r["path"]) == real for r in tr._read_registry())
    try:
        trashed_to, kept = _do_delete(real, name, ident, mover or trash, items)
    except ValueError as e:
        tr._log_to("delete.log", f"REFUSED {real}: {e}")
        raise
    except BaseException as e:                             # Ctrl-C too: logged, nothing left marked
        tr._log_to("delete.log", f"FAILED {real}: {type(e).__name__}: {e}")
        if not isinstance(e, Exception):
            raise
        if isinstance(e, FinderTimeout) and os.path.isdir(real):
            raise ValueError(f"delete failed: {e}") from e
        if os.path.isdir(real):
            raise ValueError(f"delete failed, the folder is still at {real}: {type(e).__name__}: {e}") from e
        raise ValueError(f"delete failed after the move ({type(e).__name__}: {e}): check the Trash") from e
    tr._log_to("delete.log", f"ok {real} -> {trashed_to} (pane state: {kept})")
    return {"name": name, "path": real, "trashed_to": trashed_to, **termforget.history_after_delete(
        real, items, {"folder": {"from": real, "to": trashed_to, "ident": list(ident)}, "registered": was, "panes": str(kept)})}


def preview(path):
    """What the page's dialog shows before a delete: {"name", "path", "dirty", "refusal"}."""
    real = tr.resolve(path)
    with tr._locked():
        why = refusal(real)
    from . import termforget
    return {"name": os.path.basename(real), "path": real, "dirty": dirty(real) if not why else None, "refusal": why,
            "history": termforget.counts(termforget.known_items(real))}


def web_delete(h, doc, rp):
    """POST /api/term/repos/delete {"repo": key, "confirm"?} (webterm checked cookie, Origin and token; `rp`: the
    listed repo's path or None -> 404). No "confirm": 200 `preview`. "confirm": 200 {"name", "path", "trashed_to"};
    a refusal 409, anything else 500, both {"error"}."""
    from .webterm import send_json
    confirm = doc.get("confirm")
    if not isinstance(doc.get("repo"), str) or not (confirm is None or isinstance(confirm, str)):
        send_json(h, 400, {"error": "repo (string) and confirm (string, optional) required"})
    elif rp is None:
        send_json(h, 404, {"error": "unknown repo"})
    else:
        try:
            send_json(h, 200, dict(preview(rp), preview=True) if confirm is None else
                      delete(rp, confirm_name=confirm))
        except ValueError as e:
            send_json(h, 409, {"error": str(e)[:600]})
        except Exception as e:  # noqa: BLE001 - never a traceback page
            send_json(h, 500, {"error": f"{type(e).__name__}: {e}"[:300]})
    return True
