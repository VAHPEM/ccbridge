# -*- coding: utf-8 -*-
"""`ccbridge repo restore MANIFEST`: takes a `repo forget` / `repo delete` back. The folders go from the Trash to where they were; with config
`store` on the rows of the dossiers are on the lists again (docs/design/STORE.md 2, the row `repo forget`).

A manifest is a file that somebody could have edited, so nothing in it is believed:

- it is `manifest.json` in a folder `ccbridge history ...` right in this user's Trash, and not a link;
- a dossier, run, job or worktree goes only to its own name right under the folder where ccbridge keeps those now, and comes only from its place
  beside the manifest; a run and a worktree belong to a dossier of the manifest, a job's meta names one;
- the repository's folder goes only where `delete.log` says this very folder came from, and where `repo delete` would have taken it;
- the pane state only from its folder under `term/deleted`, to places `termdelete` takes such things from.

Every check comes before the first move, under the locks of a delete. Refused (ValueError, nothing moved): any of these, a target that exists,
a store that is away, a private repository of somebody else, a manifest of the other setting of `store`. A move that fails takes the moves
before it back. The rows come last, in one transaction: a run that died before is finished by the same command (what is in its place already is
left there). Nothing is ever removed but the Trash's own `.trashinfo` of a folder that left it."""
import json
import os
import stat
from pathlib import Path

from . import config, jobs, proctree, repoid, resources, store, store_people, tasks, termdelete, termforget, termguard as guard, termrepos as tr

HISTORY = "ccbridge history "


def _refuse(why):
    raise ValueError(f"restore refused: {why} (nothing was changed)")


def _folder(p):
    """`p` is a folder and no link."""
    try:
        return stat.S_ISDIR(os.lstat(p).st_mode)
    except (OSError, ValueError):
        return False


def _trash():
    return os.path.join(guard.linux_trash_dir(), "files") if proctree._linux() else os.path.join(os.path.expanduser("~"), ".Trash")


def _read(manifest):
    """-> (the history folder's real path, the document)."""
    p = os.path.abspath(os.path.expanduser(manifest))
    if _folder(p):
        p = os.path.join(p, "manifest.json")
    d = os.path.dirname(p)
    if os.path.basename(p) != "manifest.json" or not os.path.basename(d).startswith(HISTORY) or not _folder(d) \
            or os.path.realpath(os.path.dirname(d)) != os.path.realpath(_trash()):
        _refuse(f"{p} is no manifest of `repo forget` / `repo delete` in the Trash ({_trash()})")
    if not os.path.lexists(p) and os.path.lexists(os.path.join(d, "manifest.restored.json")):
        _refuse(f"{d} was restored before")
    try:
        fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, encoding="utf-8") as f:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
                _refuse(f"{p} is not a file of yours")
            doc = json.load(f)
    except (OSError, ValueError) as e:
        if str(e).startswith("restore refused"):
            raise
        _refuse(f"{p} cannot be read: {type(e).__name__}: {e}")
    if not isinstance(doc, dict) or not isinstance(doc.get("repo"), str) or not os.path.isabs(doc["repo"]) or "\0" in doc["repo"]:
        _refuse(f"{p} names no repository")
    return os.path.realpath(d), doc


def _pair(m):
    """(from, to) of an entry."""
    if not isinstance(m, dict) or not all(isinstance(m.get(k), str) and os.path.isabs(m[k]) and "\0" not in m[k] for k in ("from", "to")):
        _refuse(f"an entry of the manifest is no move: {str(m)[:120]}")
    return m["from"], m["to"]


def _json(path):
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _history(d, doc):
    """[(where it lies, where it goes)] of the manifest's own folders, each checked; and the ids of its dossiers."""
    cfg = config.load()
    roots = {"tasks": termforget._norm(str(config.tasks_dir())), "runs": termforget._norm(cfg["beacon_runs"]),
             "jobs": termforget._norm(str(config.jobs_dir())), "worktrees": termforget._norm(cfg["worktrees_dir"])}
    out, entries = [], doc.get("moves", doc.get("moved"))                 # one from before `moves`: what was moved by its end
    for m in entries if isinstance(entries, list) else _refuse("the manifest lists no moves"):
        src, to = _pair(m)
        name, kind = os.path.basename(to), os.path.basename(os.path.dirname(to))
        if kind not in roots or not termforget._plain(name) or os.path.realpath(os.path.dirname(os.path.dirname(to))) != d:
            _refuse(f"{to} is not in the manifest's own folder")
        if src != os.path.join(roots[kind], name):
            _refuse(f"{src} is not where ccbridge keeps its {kind} ({roots[kind]})")
        out.append((kind, name, os.path.join(d, kind, name), src))
    listed = doc.get("tasks", [n for k, n, _a, _b in out if k == "tasks"])
    if not isinstance(listed, list) or not all(termforget._plain(i) for i in listed) or {n for k, n, _a, _b in out if k == "tasks"} - set(listed):
        _refuse("the manifest's list of tasks does not fit its moves")
    if len({b for *_x, b in out}) != len(out):
        _refuse("the manifest names a folder twice")
    for kind, name, at, src in out:
        if _folder(os.path.join(d, kind)) is False and os.path.lexists(os.path.join(d, kind)):
            _refuse(f"{os.path.join(d, kind)} is not a plain folder")
        if not os.path.lexists(at):
            continue
        whose = name if kind != "jobs" else (jobs.Job(src).meta if tasks.on() else _json(os.path.join(at, "meta.json"))).get("task")
        if whose not in listed or not _folder(at):
            _refuse(f"{at} is not a folder of a task of this manifest")
        if kind == "tasks" and not doc.get("store") and not termforget.same_repo(_json(os.path.join(at, "task.json")).get("repo"), doc["repo"]):
            _refuse(f"{name} is not a task of {doc['repo']}")
    return [(at, src) for _k, _n, at, src in out], listed


def _logged(real, to):
    """`delete.log` says `repo delete` moved `real` to `to`."""
    want = f" ok {real} -> {to} (pane state: ".encode("utf-8", "backslashreplace")
    try:
        with open(tr.term_dir() / "delete.log", "rb") as f:
            return any(line[19:].startswith(want) for line in f)          # after its time
    except OSError:
        return False


def _repo_folder(doc):
    """[(where the repository's folder lies, where it goes)], or [] when the manifest has none."""
    if doc.get("folder") is None:
        return []
    real, to = _pair(doc["folder"])
    if real != doc["repo"] or not _logged(real, to):
        _refuse(f"no `repo delete` moved {real} to {to}")
    up = os.path.dirname(real)
    if os.path.realpath(up) != up or not os.path.isdir(up):
        _refuse(f"{up} is not a folder any more")
    if os.path.lexists(to):
        ident = guard.folder_ident(to)
        if not _folder(to) or list(ident or ()) != doc["folder"].get("ident"):
            _refuse(f"{to} is not the folder that was deleted")
        why = guard.path_refusal(real, lies=to)
        if why:
            _refuse(why)
    return [(to, real)]


def _rows(ids, doc):
    """Store on: the dossiers `ids` have rows of this repository that were hidden by a forget (or are shown already)."""
    have = tasks.store_plans().forgotten(ids)
    for i in ids:
        if i not in have:
            _refuse(f"the store has no task {i}")
        repo, why = have[i]
        if not termforget.same_repo(repo, doc["repo"]) or why not in ("forgotten", None):
            _refuse(f"{i} is no forgotten task of {doc['repo']}")


def _panes(doc):
    """The pane state a delete set aside, checked, as a Path; None when there is none (any more)."""
    if doc.get("panes") is None:
        return None
    root = tr.term_dir() / "deleted"
    keep = Path(str(doc["panes"]))
    if keep != root / keep.name or not termforget._plain(keep.name):
        _refuse(f"{keep} is no pane state of a delete")
    if not _folder(keep) or not (keep / "manifest.json").exists():
        return None
    from . import termrename
    rec, places = _json(keep / "manifest.json"), {str(p) for n in repoid.labels_left(doc["repo"]) for p in termrename.per_name_paths(n)}
    moves = rec.get("moves")
    if rec.get("path") != doc["repo"] or not isinstance(moves, list):
        _refuse(f"{keep} is not the pane state of {doc['repo']}")
    for m in moves:
        ok = isinstance(m, list) and len(m) == 2 and all(isinstance(x, str) for x in m)
        src, dst = (Path(m[0]), Path(m[1])) if ok else (None, None)
        if not ok or dst != keep / dst.name or not termforget._plain(dst.name) or os.path.islink(dst) \
                or not (m[0] in places or (src == tr.term_dir() / dst.name and len(dst.name) == 16)):
            _refuse(f"{keep} holds a move that is none of a delete")
    return keep


def _places(names, repo):
    """{a per-name file under one of `names`: the same file under the name the repository has now}: another one may have taken the name."""
    from .termrename import per_name_paths
    now = per_name_paths(repoid.label(repo))
    return {str(a): str(b) for n in names for a, b in zip(per_name_paths(n), now)}


def _move(pairs):
    """Every pair, or none: a failure takes back what this call moved."""
    done = []
    try:
        for at, to in pairs:
            os.makedirs(os.path.dirname(to), mode=0o700, exist_ok=True)
            termdelete._rename_excl(at, to)
            done.append((at, to))
            tr._log_to("delete.log", f"restore: {at} -> {to}")
    except BaseException as e:
        stuck = []
        for at, to in reversed(done):
            try:
                termdelete._rename_excl(to, at)
                tr._log_to("delete.log", f"restore: taken back, {to} -> {at}")
            except OSError:
                stuck.append(to)
        if not isinstance(e, OSError):
            raise
        raise ValueError(f"restore failed: {type(e).__name__}: {e}; " + (f"in their places already: {', '.join(stuck)}" if stuck else
                         "nothing was changed")) from e


def restore(manifest):
    """See the module docstring. -> {"name", "path", "moved": how many folders, "shown": how many dossiers, "notes": [...]}."""
    if not isinstance(manifest, str) or not manifest or "\0" in manifest:
        _refuse("no manifest given")
    d, doc = _read(manifest)
    repo, on = doc["repo"], tasks.on()
    if bool(doc.get("store")) != on:
        _refuse(f"it was written with config store={'on' if doc.get('store') else 'off'}, which is {'on' if on else 'off'} now: its tasks are kept "
                "in the other place")
    notes, shown = [], []
    with resources.lock():
        with tr._locked():
            why = store_people.rename_refusal(repo, repo) or termdelete.busy(repo)
            if why:
                _refuse(why)
            history, ids = _history(d, doc)
            folder, panes, called = _repo_folder(doc), _panes(doc), repoid.labels_left(repo)
            if on:
                _rows(ids, doc)
            todo = [(at, to) for at, to in folder + history if os.path.lexists(at)]
            there = [to for _at, to in todo if os.path.lexists(to)]
            if there:
                _refuse(f"{there[0]} exists")
            notes += [f"{at} is not in the Trash any more" for at, to in folder + history if not os.path.lexists(at) and not os.path.lexists(to)]
            _move(todo)
            for at, _to in folder if folder and folder[0] in todo and proctree._linux() else []:
                if os.path.dirname(at) == os.path.join(guard.linux_trash_dir(), "files"):       # the Trash's own note about a folder that left it
                    Path(guard.linux_trash_dir(), "info", os.path.basename(at) + ".trashinfo").unlink(missing_ok=True)
            back = [tasks.Task(config.tasks_dir() / i) for i in ids if _folder(config.tasks_dir() / i)]
            if on:
                try:
                    shown = tasks.store_plans().unforget(back)
                except store.StoreError as e:
                    raise ValueError(f"the folders of {repo} are where they were, its tasks are still hidden: {e}; run the same command again") from e
            if folder and list(guard.folder_ident(repo) or ()) == doc["folder"]["ident"]:
                repoid.back(repo)                              # its row is there again, with the id and the name it had
            if panes is not None and (not folder or os.path.isdir(repo)):
                try:
                    termdelete._restore(panes, _places(called, repo))
                except (OSError, ValueError) as e:
                    notes.append(f"its panes' notes stay in {panes}: {e}")
            os.rename(os.path.join(d, "manifest.json"), os.path.join(d, "manifest.restored.json"))
        if doc.get("registered") is True and os.path.isdir(repo):
            tr.register(repo)
        elif os.path.isdir(repo):
            repoid.meet(repo)
    tr._log_to("delete.log", f"restored {repo} from {d}")
    return {"name": os.path.basename(repo), "path": repo, "moved": len(todo), "shown": len(shown) if on else len(back), "notes": notes}
