# -*- coding: utf-8 -*-
"""`repo forget` / `repo delete`'s history: the task history of a repo path moves to the macOS Trash (never `rm`).

History of a repo = every dossier under `config.tasks_dir()` whose task.json `repo` is that path (tasks, plans,
reviews; normalised absolute path, by identity when both folders exist: APFS ignores case), with, per dossier: its
beacon run dir (only directly under the configured beacon runs root and named by the task id), its job dirs (only
under `config.jobs_dir()`) and a leftover worktree `<worktrees_dir>/<task id>` (only that exact path).

`forget(path, confirm_name=)`: for a folder that is gone (or the home folder, `termguard.listable` false); refused
(ValueError, nothing moved) when the path is not absolute, still listable ("delete the repo instead"), a dossier is
open (not done / abandoned), a job is live, nothing is found or the confirm is not the folder's name. Checks and
moves run under the start lock `resources.lock()`. Everything is moved with `os.rename` (never over an existing name;
an item that cannot be renamed is reported, never copied and removed) into ONE new folder
`~/.Trash/ccbridge history <name> <yyyy-mm-dd HH.MM.SS>[-N]` with a `manifest.json` (original -> moved path, so a
restore is a move back); the repo's registry rows are dropped; every move goes to `~/.ccbridge/term/delete.log`.
-> {"name", "path", "trashed_to", "moved": N}. `preview(path)` writes nothing.
`delete` (termdelete) uses `find` before the folder moves and `move_history` after it."""
import errno
import json
import os
import time
from pathlib import Path
from urllib.parse import quote

from . import config, jobs, proctree, resources, tasks, termguard as guard, termrecord, termrepos as tr


def _norm(p):
    return os.path.normpath(os.path.abspath(os.path.expanduser(p)))


def same_repo(a, b):
    """True when two repo paths name one repo: equal after normalising, equal real paths, or one folder (identity)."""
    if not isinstance(a, str) or not isinstance(b, str) or not a or not b:
        return False
    if _norm(a) == _norm(b) or os.path.realpath(a) == os.path.realpath(b):
        return True
    return os.path.isdir(a) and os.path.isdir(b) and guard.same(a, b)


def find(path):
    """The dossiers (tasks.Task) whose repo is `path`, oldest first."""
    return [t for t in tasks.all_tasks() if same_repo(t.data.get("repo"), path)]


def counts(items):
    return {"tasks": len(items), "open": sum(1 for t in items if t.status() not in tasks.FINAL)}


def _plain(name):
    """True for a plain single path component (not empty, not `.` / `..`, no separator, no NUL)."""
    return isinstance(name, str) and name not in ("", ".", "..") and "/" not in name and os.sep not in name \
        and "\0" not in name


def _job_dir(jid, task_id):
    """-> (job dir or None, reason it was skipped or None): a plain name directly under the jobs root, not a
    symlink, whose meta.json names `task_id`."""
    if not _plain(jid):
        return None, f"job entry {jid!r} is not a plain job name"
    root = os.path.normpath(str(config.jobs_dir()))
    d = os.path.join(root, jid)
    if os.path.dirname(os.path.normpath(d)) != root:
        return None, f"job entry {jid!r} is not directly under the jobs root"
    if not os.path.lexists(d):
        return None, None
    if os.path.islink(d) or not os.path.isdir(d):
        return None, f"job {jid!r} is not a plain directory"
    try:
        with open(os.path.join(d, "meta.json"), encoding="utf-8") as f:
            meta = json.load(f)
        owner = meta.get("task") if isinstance(meta, dict) else None
    except (OSError, ValueError):
        return None, f"job {jid!r} skipped: meta.json missing or unreadable"
    if owner != task_id:
        return None, f"job {jid!r} skipped: its meta names task {owner!r}, not {task_id!r}"
    return d, None


def _parts(t, skipped=None):
    """[(kind, source path)] of the existing things of dossier `t` that move with it (`skipped`: reasons appended)."""
    cfg = config.load()
    out = [("tasks", str(t.dir))]
    if not _plain(t.id):
        return out
    run = t.data.get("beacon_run")
    root = _norm(cfg["beacon_runs"])
    if isinstance(run, str) and run and _norm(run) == os.path.join(root, t.id) and os.path.lexists(_norm(run)):
        out.append(("runs", _norm(run)))
    jl = t.data.get("jobs")
    for jid in jl if isinstance(jl, list) else []:
        d, why = _job_dir(jid, t.id)
        if d:
            out.append(("jobs", d))
        elif why and skipped is not None:
            skipped.append(why)
    wt = os.path.join(_norm(cfg["worktrees_dir"]), t.id)
    if os.path.lexists(wt):
        out.append(("worktrees", wt))
    return out


def refusal(path, items, *, standalone):
    """The reason the history of `path` cannot move now, or None (call under the start lock to be exact)."""
    if not isinstance(path, str) or not path or "\0" in path or not os.path.isabs(path):
        return "the repo path must be an absolute path as runs.json gives it"
    if standalone and guard.listable(path):
        return "the folder still exists: delete the repo instead"
    if not items:
        return "nothing to remove: no task history for this path"
    ids = {t.id for t in items}
    open_t = [t.id for t in items if t.status() not in tasks.FINAL]
    if open_t:
        return f"open task(s) use it: {', '.join(open_t[:5])} (finish or abandon them first)"
    listed = {x for t in items for x in (t.data.get("jobs") if isinstance(t.data.get("jobs"), list) else [])}
    live = [j.id for j in jobs.active_jobs() if j.id in listed or (j.meta.get("task") in ids)]
    if live:
        return f"live job(s): {', '.join(live[:5])}"
    return None


def preview(path):
    """{"name", "path", "unlisted", "history": {"tasks", "open"}, "refusal"} (a preview never writes)."""
    path = path if isinstance(path, str) else ""
    items = find(path) if path and "\0" not in path else []
    ok = guard.listable(path)
    return {"name": os.path.basename(os.path.normpath(path)) or path, "path": path,
            "unlisted": guard.unlisted_why(path, ok), "history": counts(items),
            "refusal": refusal(path, items, standalone=True)}


def _linux_slot(name, original):
    """A free place in the freedesktop.org home Trash -> (files/<name>, info/<name>.trashinfo). The info file, made with
    O_EXCL and naming the `original` path, is what reserves the name (the Trash specification)."""
    trash = Path(guard.linux_trash_dir())
    for d in (trash / "files", trash / "info"):
        d.mkdir(mode=0o700, parents=True, exist_ok=True)
    now = time.localtime()
    stamp = time.strftime("%H.%M.%S", now)
    for n in range(1000):
        cand = name if n == 0 else f"{name} {stamp}" if n == 1 else f"{name} {stamp}-{n}"
        info = trash / "info" / f"{cand}.trashinfo"
        try:
            fd = os.open(info, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue
        with os.fdopen(fd, "w", encoding="ascii") as f:
            f.write(f"[Trash Info]\nPath={quote(os.fsencode(original))}\n"
                    f"DeletionDate={time.strftime('%Y-%m-%dT%H:%M:%S', now)}\n")
        if not os.path.lexists(trash / "files" / cand):
            return trash / "files" / cand, info
        info.unlink()
    raise OSError(f"no free name for {name} in {trash}")


def linux_trash(real):
    """Move the folder to the home Trash, where a file manager can restore it. Never copied and removed: a folder on
    another file system is refused, nothing moved. -> where it went."""
    dest, info = _linux_slot(os.path.basename(real), real)
    try:
        os.rename(real, dest)
    except OSError as e:
        info.unlink()
        if e.errno == errno.EXDEV:
            raise OSError(e.errno, f"{real} is on another disk than the Trash ({dest.parent}); nothing was moved: move "
                                   "it to the Trash in the file manager") from None
        raise
    return str(dest)


def _folder(name):
    """Create a fresh `~/.Trash/ccbridge history <name> <stamp>[-N]` (Linux: in its Trash; never an existing one) ->
    Path."""
    if proctree._linux():
        label = f"ccbridge history {name} {time.strftime('%Y-%m-%d %H.%M.%S')}"
        d, info = _linux_slot(label, str(config.home() / label))     # Restore puts it, with its manifest, there
        try:
            d.mkdir(mode=0o700)
        except OSError:
            info.unlink()
            raise
        return d
    trash = Path(os.path.expanduser("~")) / ".Trash"
    trash.mkdir(mode=0o700, exist_ok=True)
    stamp = time.strftime("%Y-%m-%d %H.%M.%S")
    for n in range(1000):
        d = trash / (f"ccbridge history {name} {stamp}" + (f"-{n}" if n else ""))
        try:
            d.mkdir(mode=0o700)
            return d
        except FileExistsError:
            continue
    raise OSError(f"no free name for the history folder of {name} in {trash}")


def _write_manifest(dest, doc):
    # a name that is not UTF-8 (Linux): its bytes become JSON's own \udcXX escapes, which read back exactly
    with open(dest / "manifest.json", "w", encoding="utf-8", errors="backslashreplace") as f:
        json.dump(doc, f, indent=1, ensure_ascii=False)
        f.write("\n")


def _drop_rows(path):
    with tr._locked():
        rows = tr._read_registry()
        keep = [r for r in rows if not same_repo(r["path"], path)]
        if len(keep) != len(rows):
            tr._write_registry(keep)
            tr._log_to("delete.log", f"history: dropped {len(rows) - len(keep)} registry row(s) of {path}")


def move_history(path, items, *, standalone):
    """Refusals first (ValueError, nothing moved), then every part into one Trash folder, under the start lock.
    -> {"trashed_to", "moved", "failed": [{"from", "error"}]}."""
    from .termdelete import _rename_excl
    name = os.path.basename(os.path.normpath(path)) or "repo"
    with resources.lock():
        items = [t for t in items if t.dir.is_dir()]
        why = refusal(path, items, standalone=standalone)
        if why:
            raise ValueError(f"forget refused: {why}")
        skipped = []
        plan = [(k, s) for t in items for k, s in _parts(t, skipped)]
        dest = _folder(name)
        doc = {"repo": path, "created": time.strftime("%Y-%m-%d %H:%M:%S"), "moved": [], "failed": [],
               "skipped": skipped}
        _write_manifest(dest, doc)
        for kind, src in plan:
            (dest / kind).mkdir(exist_ok=True)
            to = str(dest / kind / os.path.basename(src))
            try:
                _rename_excl(src, to)
                doc["moved"].append({"from": src, "to": to})
                tr._log_to("delete.log", f"history: {src} -> {to}")
            except OSError as e:                          # reported, never copied and removed
                doc["failed"].append({"from": src, "error": f"{type(e).__name__}: {e}"})
                tr._log_to("delete.log", f"history: FAILED {src}: {type(e).__name__}: {e}")
        _write_manifest(dest, doc)
    _drop_rows(path)
    return {"trashed_to": str(dest), "moved": len(doc["moved"]), "failed": doc["failed"], "skipped": skipped}


def forget(path, *, confirm_name):
    """Move the history of a repo whose folder is gone (module doc). -> {"name", "path", "trashed_to", "moved"}."""
    if not isinstance(path, str):
        raise ValueError("forget refused: path (string) required")
    items = find(path) if path and "\0" not in path else []
    name = os.path.basename(os.path.normpath(path)) or path
    why = refusal(path, items, standalone=True)
    if why:
        raise ValueError(f"forget refused: {why}")
    if confirm_name != name:
        raise ValueError(f"forget refused: type the folder's name {name!r} to confirm (got {confirm_name!r})")
    r = move_history(path, items, standalone=True)
    termrecord.drop_repo([path])                 # its panes are not restored after a reboot
    if r["failed"]:
        raise ValueError(f"forget partly failed: moved {r['moved']} into {r['trashed_to']}; could not move "
                         f"{', '.join(f['from'] for f in r['failed'][:3])} ({r['failed'][0]['error']})")
    return {"name": name, "path": path, "trashed_to": r["trashed_to"], "moved": r["moved"]}


def history_after_delete(path, items):
    """After `repo delete` moved the folder: -> {"history_trashed_to", "history_error"} (never raises)."""
    if not items:
        return {"history_trashed_to": None, "history_error": None}
    try:
        r = move_history(path, items, standalone=False)
    except Exception as e:  # noqa: BLE001 - the folder move is not undone
        tr._log_to("delete.log", f"history after delete FAILED {path}: {type(e).__name__}: {e}")
        return {"history_trashed_to": None, "history_error": f"{type(e).__name__}: {e}"[:400]}
    err = (f"could not move {', '.join(f['from'] for f in r['failed'][:3])}: {r['failed'][0]['error']}"
           if r["failed"] else None)
    return {"history_trashed_to": r["trashed_to"], "history_error": err}


def web_forget(h, doc):
    """POST /api/term/repos/forget {"path", "confirm"?} (webterm checked cookie, Origin and token). No "confirm":
    200 `preview`. "confirm": 200 `forget`; a refusal 409, a malformed body 400, anything else 500, both {"error"}."""
    from .webterm import send_json
    confirm = doc.get("confirm")
    if not isinstance(doc.get("path"), str) or not (confirm is None or isinstance(confirm, str)):
        send_json(h, 400, {"error": "path (string) and confirm (string, optional) required"})
        return True
    try:
        if confirm is None:
            send_json(h, 200, dict(preview(doc["path"]), preview=True))
        else:
            send_json(h, 200, forget(doc["path"], confirm_name=confirm))
    except ValueError as e:
        send_json(h, 409, {"error": str(e)[:600]})
    except Exception as e:  # noqa: BLE001 - never a traceback page
        send_json(h, 500, {"error": f"{type(e).__name__}: {e}"[:300]})
    return True
