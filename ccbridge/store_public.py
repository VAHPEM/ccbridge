# -*- coding: utf-8 -*-
"""`~/.ccbridge/public/*.json` (docs/design/STORE.md 3.1; step 5b): what a worker's `task list` / `task show` print in the box, where
neither the store nor its client is. Written by the trusted side with config `store` on (`write`; the board server calls it, step 4).

- `tasks.json`: {"format", "written", "tasks": [{"id", "final", "line"}]}, a line as `task list` prints it.
- `task-<id>.json`: {"format", "written", "id", "head", "spec", "decisions", "progress", "end"}: what `task show` prints, in its parts; "rev" (`rev`):
  which state of the rows it was made from, so the next board server finds the files that are behind.
- `merge.json` (step 6b): {"format", "written", "queues": [{"name", "repo", "text"}]}: what `merge status` prints, without its log.
- `resources.json` (step 6c): {"format", "written", "text"}: what `resources` prints.

All are made by the commands' own functions (`cli_tasks.list_line`, `show_parts`, `orch_merge.status_of`, `resources.report`), so nothing is in them that the command would not say:
no field of the document beside those, no message between orchestrators. Only the tasks on the lists of the person who writes: none that is
hidden, none of another person's private repository; the file of one that left the lists goes."""
import hashlib
import os
import sys
import time

from . import box, config, jobs

FORMAT = 1
TEXTS = ("spec", "decisions", "progress")
MOST = 400                      # last lines kept of the decisions and the progress; the spec has no such limit: its Round notes stand at the end
LONGEST = 100_000               # characters of one text
CUT = 2                         # how `write` cuts the texts; one more at a change: the next board server then writes every file again (`rev`)
NOTHING = " (in the box: the board server has written no public/tasks.json yet)"


def in_box():
    """Whether this process runs in a box (`box.popen`)."""
    return os.path.exists(box.SEAL_IN)


def nothing():
    """What an empty list says more in the box. Store off: nothing, `box.worker` shows no `public/` there."""
    return NOTHING if in_box() and _at("").is_dir() else ""


def _at(name):
    return config.home() / "public" / name


# --- the trusted side ----------------------------------------------------------------------------------------------------
def rev(revision):
    """`store_board.revisions`' value of a task as its file has it, with the way its texts were cut (`CUT`)."""
    return hashlib.sha256(repr((CUT, revision)).encode("utf-8")).hexdigest()[:16]


def behind(revs):
    """The ids of `revs` whose file is missing, unreadable, or made from another state of the rows."""
    out = set()
    for i, v in revs.items():
        doc = jobs.read_json(_at(f"task-{i}.json"))
        if not isinstance(doc, dict) or doc.get("rev") != rev(v):
            out.add(i)
    return out


def write(changed=None, also=(), revs=None):
    """Write the list, and the files of the tasks whose ids are in `changed`; None: of every open task, of an ended one that has none, and of
    those in `also`. `revs`: `store_board.revisions()`, read before.
    Files of tasks that are on no list any more go first. Only with the store on; a worker is refused."""
    from . import cli_tasks, mergeq, orch_base, orch_merge, resources, tasks, watch_round
    if not tasks.on():
        return
    from . import store_board
    orch_base.refuse_inside_worker()
    cfg, top = config.load(), config.home() / "public"
    top.mkdir(parents=True, exist_ok=True, mode=0o700)
    with watch_round.one():
        ts = tasks.all_tasks()
        keep = {f"task-{t.id}.json" for t in ts}
        rows = [{"id": t.id, "final": t.status() in tasks.FINAL, "line": cli_tasks.list_line(t)} for t in ts]
        for p in top.glob("task-*.json"):
            if p.name not in keep:
                p.unlink(missing_ok=True)
        _put("tasks.json", tasks=rows)
        on_lists = {t.id for t in ts}
        queues = [(n, dict(st, **{k: [e for e in st[k] if e["task"] in on_lists] for k in ("queue", "results")})) for n, st in mergeq.states()]
        _put("merge.json", queues=[{"name": n, "repo": st.get("repo"), "text": orch_merge.status_of(n, st)} for n, st in queues])
        _put("resources.json", text=resources.report())
        due = [t for t, r in zip(ts, rows) if (t.id in changed if changed is not None else
                                               not r["final"] or t.id in also or not _at(f"task-{t.id}.json").exists())]
        texts = store_board.texts([t.id for t in due])
        for t in due:
            text = dict(texts.get(t.id) or {}, decisions=t.read("decisions.md"))
            _put(f"task-{t.id}.json", id=t.id, **cli_tasks.show_parts(cfg, t), **({"rev": rev(revs[t.id])} if t.id in (revs or ()) else {}),
                 spec=_spec(text.get("spec", "")),
                 **{k: "\n".join(text.get(k, "").splitlines()[-MOST:])[-LONGEST:] for k in TEXTS[1:]})


def _spec(text):
    """The spec as the file keeps it: whole, or its first `LONGEST` characters and a last line that says so."""
    if len(text) <= LONGEST:
        return text
    return text[:LONGEST] + f"\n… (cut at {LONGEST} characters: the rest is not in the box; ask the orchestrator for it)"


def _put(name, **doc):
    jobs.write_json(_at(name), dict(format=FORMAT, written=time.time(), **doc))


def keep(done, every=5.0, whole=30.0):
    """The core has an account of its own and cannot write in a person's home: their program (`person_runner`) keeps these files, by the door, until
    `done` is set. Each `every` s it asks what changed; each `whole` s the lists are written anyway."""
    from . import corehome, store_board
    seen, last, away = None, 0.0, False
    while not done.wait(every):
        if not corehome.is_person():
            continue
        try:
            revs = store_board.revisions()
            due = time.monotonic() - last >= whole
            if revs != seen or due:
                write(None if due else {i for i, v in revs.items() if (seen or {}).get(i) != v}, behind(revs) if due else (), revs)
                seen, last = revs, time.monotonic() if due else last
            away = False
        except (Exception, SystemExit) as e:  # noqa: BLE001 - the thread goes on: the core may be away
            if not away:
                print(f"public/*.json: {type(e).__name__}: {' '.join(str(e).split())[:300]}", file=sys.stderr, flush=True)
            away = True


# --- in the box ------------------------------------------------------------------------------------------------------------
def _read(name):
    """The document, None when there is no such file. LookupError for one this ccbridge cannot read."""
    if not _at(name).exists():
        return None
    doc = jobs.read_json(_at(name))
    if not isinstance(doc, dict) or doc.get("format") != FORMAT or not isinstance(doc.get("written"), (int, float)):
        raise LookupError(f"public/{name} is not in this ccbridge's format: the board server runs another version")
    return doc


def listed():
    return _read("tasks.json")


def shown(ref=None):
    """The document of the task `ref` names, as `tasks.resolve` finds it. None when the board server has written nothing yet."""
    from . import tasks
    doc = listed()
    if doc is None:
        return None
    tid = tasks.resolve(ref, [tasks.Task(config.tasks_dir() / r["id"]) for r in doc["tasks"]]).id
    got = _read(f"task-{tid}.json")
    if got is None:
        raise LookupError(f"{tid} is on the list, its own file is not written yet")
    return got


def merges(repo=None, log=False):
    """What `merge status` prints in the box, None when it is to look itself (the store is off: the files are there)."""
    if not in_box() or not _at("").is_dir():
        return None
    doc = _read("merge.json")
    if doc is None:
        return "no merge queue has been used yet" + NOTHING.replace("tasks.json", "merge.json")
    name = os.path.basename(str(repo).rstrip("/")) if repo else None
    got = [q for q in doc["queues"] if name in (None, q["name"], os.path.basename(str(q["repo"])))]
    return "\n".join([age(doc)] + ([q["text"] for q in got] or ["no merge queue has been used yet"])
                     + (["(its log is not in the copy)"] if log and got else []))


def held():
    """What `resources` prints in the box, None when it is to look itself (`merges`)."""
    if not in_box() or not _at("").is_dir():
        return None
    doc = _read("resources.json")
    return "which resources are held is not known" + NOTHING.replace("tasks.json", "resources.json") if doc is None else f"{age(doc)}\n{doc['text']}"


def age(doc):
    """The line above a copy: when it was written."""
    s = max(0, int(time.time() - doc["written"]))
    ago = f"{s} s" if s < 120 else f"{s // 60} min" if s < 7200 else f"{s // 3600} h"
    return f"(a copy the board server wrote {ago} ago, {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(doc['written']))})"
