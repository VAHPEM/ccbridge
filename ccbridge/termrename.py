# -*- coding: utf-8 -*-
"""`repo rename` (Contract C, split from `termrepos`, which holds the registry and the checks `_refusal`).

Order (review R2 B04, N2): under the start lock `resources.lock()` then the registry flock (lock order: start lock
first) check everything and record the repo as "renaming" (`termrepos.put_status`: `termsess.start` refuses its panes
meanwhile); stop every pane 0..7 (`termsess.PANES`, both key forms, R2 B01) outside the locks; then under both locks
again re-check (a task or job may have started meanwhile), move the folder and migrate what is keyed by its path (in
every spelling of the folder, by identity: `spellings_of`) or name: the registry, `sessions.json`, the pane
directories, the per-name override / notes / reports (R2 B03: copied, not moved, when another known repo shares the
file, by identity: `namesake_of`, delete's rule too, as APFS ignores case; a target that exists is kept and reported).
Each step has an undo; a failing step undoes the ones before it: "rolled back" only when every undo worked, else "partially rolled
back" naming what stayed. Then, still under the locks, Claude Code's project data (conversations, auto memory) follows
to the new path's key: `termproject.follow`, which never fails the rename.
Every outcome goes to `rename.log` and the repo's status (renamed | failed | partial, with the reason). Panes are not
restarted by a failed rename (startable: no "renaming" mark left); a done one starts again those that ran, in the new
path, resuming their conversations (`termrestart.after_rename`)."""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import config, eureka_ids, ext, repoid, resources, store_people, termalias, termguard, termproject, termrepos as tr


def spellings_of(real):
    """`real` first, then every other stored spelling (registry, task repos, `sessions.json`) of the same folder, by
    identity (APFS ignores case). Call while the folder exists: after a move only `real` is left."""
    paths = ([r["path"] for r in tr._read_registry()] + tr._task_repos()
             + [k.rpartition("#")[0] for k in tr._sessions()])
    return [real] + sorted({p for p in paths if isinstance(p, str) and os.path.isabs(p) and p != real
                            and termguard.same(p, real)})


def _stop_panes(*paths):
    """Stop every pane of the repo under every key form of every path. -> [(key, pane)] that were running. A pane
    whose watch was armed is noted first (its dir moves with the repo): `termrestart.after_rename`, or Ve's Start after
    a failed rename, has it armed again."""
    from . import termrestart, termsess
    was = []
    for key in [k for p in paths for k in tr.pane_keys(p)]:
        for pane in eureka_ids.pids_of(key):                # 0..7 and every owner's Eureka `e:<owner>`
            if termsess.pane_path(key, pane).is_dir():
                if termsess.status(key, pane).get("state") == "running":
                    was.append((key, pane))
                    if termsess.kind(pane) != "shell":
                        termrestart.note_watch(termsess.pane_path(key, pane), pane)
                termsess.stop(key, pane)
    return was


def _edit_sessions(edit):
    """Run `edit(data)` on `sessions.json` under its flock, writing it when changed. -> {key: value before (None:
    absent)} of the keys that changed."""
    from . import termlaunch
    d = tr.term_dir()
    with termlaunch.sessions_lock(d):
        data = tr._sessions()
        before = dict(data)
        edit(data)
        if data != before:
            termlaunch.write_sessions(d, data)
    return {k: before.get(k) for k in set(before) | set(data) if before.get(k) != data.get(k)}


def _restore_sessions(changed):
    def edit(data):
        for k, v in changed.items():
            if v is None:
                data.pop(k, None)
            else:
                data[k] = v
    _edit_sessions(edit)


def _set_sessions(olds, new, undos):
    """Re-key the conversations of the paths `olds` (the first wins a pane) to `new`. The undo puts back exactly what
    each changed key held (an overwritten stale `new#N` too). -> kept: the keys left because their pane was taken."""
    kept = []

    def edit(data):
        taken = set()
        for old in olds:
            for k in list(data):
                path, pane = eureka_ids.session_split(k)    # an owner's Eureka: `<path>#e:<owner>`
                if path != old:
                    continue
                if pane in taken:
                    kept.append(f"sessions.json {k} left as is (pane {pane} has another conversation)")
                    continue
                taken.add(pane)
                data[f"{new}#{pane}"] = data.pop(k)
    changed = _edit_sessions(edit)
    if changed:
        undos.append(lambda: _restore_sessions(changed))
    return kept


def _migrate_pane_dirs(old, new, undos=None, rid=None):
    """Move the pane dirs to the new path's keys and repoint their records; those under the repo's id (`rid`) lie right
    already. Each undo goes to `undos` as its step is made. -> undos."""
    from . import termsess
    undos = [] if undos is None else undos
    keys = tr.pane_keys(new)
    for ok, nk in zip(tr.pane_keys(old), [rid or keys[0], keys[1]]):
        for pane in eureka_ids.pids_of(ok):                 # an owner's Eureka moves too, its owner kept
            src, dst = termsess.pane_path(ok, pane), termsess.pane_path(nk, pane)
            if not src.is_dir() or (dst.exists() and src != dst):
                continue
            try:
                os.unlink(src / "s")                       # a stopped host's stale socket
            except OSError:
                pass
            if src != dst:
                os.rename(src, dst)
                undos.append(lambda s=src, d=dst: os.rename(d, s))
            for fname in ("state.json", "spec.json", "role.json"):   # role.json: the Eureka pane's role record
                _rewrite_repo(dst / fname, old, new, undos)
    return undos


def _rewrite_repo(p, old, new, undos):
    """Point `p`'s "repo" at `new` when it names `old`, keeping its mtime (role.json's mtime is the Eureka pane's
    launch time, which `eureka_pane.reap` reads). The undo added to `undos` restores the old text under the pane's
    new dir name: the dir undo runs after it (undos are run in reverse)."""
    try:
        text = p.read_text()
        doc = json.loads(text)
        st = os.stat(p)
    except (OSError, ValueError):
        return
    if not isinstance(doc, dict) or doc.get("repo") != old:
        return
    from . import ptyhost

    def undo():
        ptyhost.write_json(str(p), doc)
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))
    ptyhost.write_json(str(p), dict(doc, repo=new))        # atomic: when it raises there is nothing to undo
    undos.append(undo)
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))


def per_name_paths(name):
    """What is keyed by a repo's name (`repoid.label`): override, reports, Claude and Eureka pane notes (rename and delete)."""
    from . import eureka_launch, termlaunch
    return [termlaunch.override_path(name), termlaunch.reports_dir(name), eureka_launch.notes_dir(name)] + [
        termlaunch.notes_path(name, p) for p in termlaunch.CLAUDE_PANES]


def other_folders(others, real):
    """`others` without the other spellings of the folder `real`: they are that repo, not another one."""
    return [p for p in others if not termguard.same(p, real)]


def namesake_of(others, real):
    """The rule rename and delete share for "same name" -> owner(f): the name of a repo in `others` whose per-name
    files include the existing path `f`, or None. By identity, not by name string: APFS ignores case (Foo = foo).
    `others` may hold spellings of `real`, the folder renamed / deleted (`other_folders`): call it while it exists."""
    theirs = [(os.path.basename(p), g) for p in other_folders(others, real)
              for g in per_name_paths(repoid.label(p)) if g.exists()]

    def same_file(a, b):
        try:
            return os.path.samefile(a, b)
        except OSError:
            return False
    return lambda f: next((name for name, g in theirs if same_file(f, g)), None)


def _remove_copy(b):
    """Undo a per-name copy, whole or partial (`b` did not exist before it)."""
    if os.path.isdir(b):
        shutil.rmtree(b)
    elif os.path.lexists(b):
        os.unlink(b)


def _per_name_files(old_name, new_name, owner=None, undos=None):
    """Move the override / notes / reports of `old_name` to `new_name`; copy those another known repo shares (R2 B03;
    `owner`: `namesake_of`'s result, None: no other repo). Each undo goes to `undos` as its step is made, so a later
    failure loses none. -> (undos, kept: what was left as is)."""
    undos, kept = [] if undos is None else undos, []
    for a, b in zip(per_name_paths(old_name), per_name_paths(new_name)):
        if a == b or not a.exists():                       # the same name: a repository that keeps it (`repoid.label`)
            continue
        if os.path.lexists(b):                             # a dangling link too: never written through or removed
            kept.append(f"{b} exists ({a} left as is)")
            continue
        b.parent.mkdir(parents=True, exist_ok=True)
        theirs = owner(a) if owner else None
        if theirs is None:
            os.rename(a, b)
            undos.append(lambda a=a, b=b: os.rename(b, a))
        else:
            undos.append(lambda b=b: _remove_copy(b))      # before the copy: it may fail half done
            (shutil.copytree if a.is_dir() else shutil.copy2)(a, b)
            kept.append(f"{a} copied (another repo is named {theirs!r})")
    return undos, kept


def _migrate(real, dest, new_name, others, asked=None):
    """Move the folder and everything keyed by its path / name. -> (undos, kept); on failure the exception
    carries the undos done so far as `.undos`."""
    undo, old_name = [], repoid.label(real)                 # before the move
    try:
        # all before the move, by identity: this folder's other spellings, and the repos that are not it
        aliases, owner = spellings_of(real), namesake_of(others, real)
        if os.path.lexists(dest):                          # re-checked right before the move (R2 B04)
            raise FileExistsError(f"destination exists: {dest}")
        first = repoid.main(real) == real
        rid = repoid.move(real, dest, undo)
        os.rename(real, dest)
        undo.append(lambda: os.rename(dest, real))
        rows = tr._read_registry()
        mine = [r for r in rows if r["path"] in aliases or os.path.realpath(r["path"]) == real]
        keep = [r for r in rows if r not in mine and os.path.realpath(r["path"]) != dest]
        aliases = set(aliases) | {os.path.abspath(r["path"]) for r in mine}
        created = [r["created_ts"] for r in mine if r.get("created_ts")]
        tr._write_registry(keep + [dict({"name": new_name, "path": dest}, **({"created_ts": created[0]}
                                                                               if created else {}))])
        undo.append(lambda: tr._write_registry(rows))
        ordered = [real] + sorted(aliases - {real})
        left = _set_sessions(ordered, dest, undo)
        for a in ordered:
            _migrate_pane_dirs(a, dest, undo, rid if first else None)
        kept = _per_name_files(old_name, repoid.label_after(real, dest), owner, undo)[1]
        store_people.renamed(real, dest, undo, asked)
        return undo, left + kept
    except BaseException as e:
        e.undos = undo
        raise


def _undo_all(undos):
    failed = []
    for u in reversed(undos):
        try:
            u()
        except Exception as ue:  # noqa: BLE001 - keep undoing; the error names what stayed
            failed.append(f"{type(ue).__name__}: {ue}")
    return failed


def _do_rename(real, new_name, asked=None):
    """Check, mark, stop the panes, re-check, move, migrate (all or nothing). -> result dict; ValueError. `asked`: who runs the command
    (`store_people.asks`), for the detached helper."""
    dest = os.path.join(os.path.dirname(real), new_name)
    rec = {"old_path": real, "path": dest, "name": new_name}
    with resources.lock(), tr._locked():
        st = tr.rename_status(real) or {}                   # a dead owner (pid + start time) reads as not busy
        busy = (st.get("state") in ("renaming", "deleting") and termguard.owner_alive(st)
                and st.get("pid") != os.getpid())           # the detached helper's own record (rename() wrote it)
        why = tr._refusal(real, new_name) or (busy and f"another {st['state'][:-3]}e (pid {st.get('pid')}) is running")
        if why:
            raise ValueError(f"rename refused: {why}")
        if store_people.asks():                             # the store is on: an earlier rename that died goes first
            try:
                termalias.follow(asked, locked=True)
            except store_people.store.StoreError as e:
                raise ValueError(f"rename refused: {e}") from e
        known = termalias.settle()                          # the status overwritten next may be a rename's only record
        tr.put_status(real, state="renaming", **termguard.owner_fields(), **rec)
    state, reason = "failed", ""
    try:
        aliases = spellings_of(real)
        stopped = _stop_panes(*aliases)
        note = f"; {len(stopped)} pane(s) were stopped: start them again" if stopped else ""
        with resources.lock(), tr._locked():
            why = tr._refusal(real, new_name)
            if why:
                reason = f"rename refused after stopping the panes: {why}{note}"
                raise ValueError(reason)
            others = tr.known_paths() - {real}
            spellings, theirs = spellings_of(real), other_folders(others, real)   # by identity: before the move
            rec["aliases"] = termalias.spellings(real, spellings)[1:]
            # the run board's record if this process is killed after the move (`termalias._died_moved`)
            tr.put_status(real, state="renaming", inode=os.stat(real).st_ino, **termguard.owner_fields(),
                          **dict(rec, at=time.time()))
            try:
                undos, kept = _migrate(real, dest, new_name, others, asked)
            except BaseException as e:
                failed = _undo_all(getattr(e, "undos", []))
                if failed:
                    state = "partial"
                    reason = (f"rename failed, partially rolled back ({type(e).__name__}: {e}); undo failed: "
                              f"{'; '.join(failed)}")
                else:
                    reason = f"rename failed, rolled back: {type(e).__name__}: {e}{note}"
                raise ValueError(reason) from e
            state = "moved"                                 # done: whatever happens below, never recorded as failed
            rec["at"] = time.time()                         # in the status too: the run board's record if the next fails
            unrecorded = termalias.record(real, dest, rec["aliases"], rec["at"], known)             # never raises
            kept = kept + ([unrecorded] if unrecorded else [])
            kept = kept + termproject.follow(spellings, dest, theirs)             # never raises
            tr.put_status(dest, state="renamed", reason="; ".join(kept), **rec)
            state = "renamed"
    except BaseException as e:
        reason = reason or f"rename failed before the move: {type(e).__name__}: {e}"
        raise
    finally:
        if state == "moved":                                # a second interrupt, or the record could not be written
            tr.set_status(dest, state="renamed", reason="; ".join(kept), **rec)
        elif state != "renamed":
            for where in ([real, dest] if state == "partial" else [real]):   # partial: the repo may be at either
                tr.set_status(where, state=state, reason=reason, **rec)
    out = {"name": new_name, "path": dest, "old_path": real}
    from . import termrecord, termrestart
    termrecord.move(aliases, dest)                          # the restore's record follows the repo
    again = termrestart.after_rename(stopped, aliases, dest)
    if again:
        out["restarted"] = [list(x) for x in again]
    ext.call("tokaudit", "follow")                          # never raises; outside the start lock (a tick's order)
    if kept:
        out["kept"] = kept
    return out


def rename(path, new_name, *, detach=None):
    """Rename a registered / known repo to `new_name` (same parent). -> {"name", "path", "old_path"} (+ "detached":
    True when a helper does the work after this command has returned; its outcome goes to rename.log and to the
    repo's status, `termrepos.rename_status`)."""
    tr.check_name(new_name)
    tr._finish_stale()                                      # its record would be overwritten: the hidden tasks of a failed delete
    real = tr.resolve(path)
    with tr._locked():
        why = tr._refusal(real, new_name)
    if why:
        raise ValueError(f"rename refused: {why}")
    dest = os.path.join(os.path.dirname(real), new_name)
    if detach is None:
        detach = tr.from_pane(real)
    if not detach:
        try:
            out = _do_rename(real, new_name)
        except ValueError as e:
            tr._log(f"FAILED {real} -> {dest}: {e}")
            raise
        tr._log(f"ok {real} -> {dest}" + (f" (kept: {'; '.join(out['kept'])})" if out.get("kept") else ""))
        return out
    root, asked = str(Path(__file__).resolve().parent.parent), store_people.asks()
    with open(tr.term_dir() / "rename.log", "ab") as log:
        p = subprocess.Popen([sys.executable, "-m", "ccbridge.termrename", "--helper", str(os.getpid()), real,
                              new_name] + ([asked] if asked else []), cwd=root, env=tr.helper_env(), stdin=subprocess.DEVNULL, stdout=log,
                             stderr=log, start_new_session=True, close_fds=True)
    tr.set_status(real, state="renaming", pid=p.pid, pstart=termguard.pstart(p.pid), old_path=real, path=dest, name=new_name)
    tr._log(f"scheduled {real} -> {dest} (detached helper pid {p.pid}; the panes stop, then start again in the new path)")
    return {"name": new_name, "path": dest, "old_path": real, "detached": True}


def helper_main(caller, real, new_name, wait=tr.HELPER_WAIT, grace=tr.HELPER_GRACE, asked=None):
    deadline = time.time() + wait
    while caller > 1 and time.time() < deadline and tr._alive(caller):
        time.sleep(0.05)
    time.sleep(grace)
    dest = os.path.join(os.path.dirname(real), new_name)
    try:
        out = _do_rename(real, new_name, asked)
    except Exception as e:  # noqa: BLE001 - the log and the repo's status are the only readers
        tr._log(f"FAILED {real} -> {dest}: {e}")
        st = tr.rename_status(real) or {}
        if st.get("state") not in ("failed", "partial"):    # refused before it began: say so on the repo
            tr.set_status(real, state="failed", reason=str(e), old_path=real, path=dest, name=new_name)
        return 1
    tr._log(f"ok {real} -> {dest}" + (f" (kept: {'; '.join(out['kept'])})" if out.get("kept") else ""))
    return 0


if __name__ == "__main__":
    if len(sys.argv) in (5, 6) and sys.argv[1] == "--helper":
        sys.exit(helper_main(int(sys.argv[2]), sys.argv[3], sys.argv[4],
                             wait=float(os.environ.get("CCBRIDGE_RENAME_WAIT", tr.HELPER_WAIT)),
                             grace=float(os.environ.get("CCBRIDGE_RENAME_GRACE", tr.HELPER_GRACE)), asked=(sys.argv[5:] or [None])[0]))
    sys.exit("usage: python -m ccbridge.termrename --helper CALLER_PID PATH NEW_NAME [WHO_ASKED]")
