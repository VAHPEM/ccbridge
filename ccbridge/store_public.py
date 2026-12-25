# -*- coding: utf-8 -*-
"""`~/.ccbridge/public/*.json` (docs/design/STORE.md 3.1; step 5b): what a worker's `task list` / `task show` print in the box, where
neither the store nor its client is. Written by the trusted side with config `store` on (`write`; the board server calls it, step 4).

- `tasks.json`: {"format", "written", "tasks": [{"id", "final", "line"}]}, a line as `task list` prints it.
- `task-<id>.json`: {"format", "written", "id", "head", "spec", "decisions", "progress", "end"}: what `task show` prints, in its parts.

Both are made by the commands' own functions (`cli_tasks.list_line`, `show_parts`), so nothing is in them that the command would not say:
no field of the document beside those, no message between orchestrators. Only the tasks on the lists of the person who writes: none that is
hidden, none of another person's private repository; the file of one that left the lists goes."""
import os
import time

from . import box, config, jobs

FORMAT = 1
TEXTS = ("spec", "decisions", "progress")
MOST = 400                      # lines kept of each text: the spec's first, the others' last
LONGEST = 100_000               # characters of one text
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
def write(changed=None):
    """Write the list, and the files of the tasks whose ids are in `changed`; None: of every open task and of an ended one that has none.
    Files of tasks that are on no list any more go first. Only with the store on; a worker is refused."""
    from . import cli_tasks, orch_base, tasks, watch_round
    if not tasks.on():
        return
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
        for t, r in zip(ts, rows):
            if t.id in changed if changed is not None else not r["final"] or not _at(f"task-{t.id}.json").exists():
                _put(f"task-{t.id}.json", id=t.id, **cli_tasks.show_parts(cfg, t),
                     spec="\n".join(t.read("spec.md").splitlines()[:MOST])[:LONGEST],
                     **{k: "\n".join(t.read(k + ".md").splitlines()[-MOST:])[-LONGEST:] for k in TEXTS[1:]})


def _put(name, **doc):
    jobs.write_json(_at(name), dict(format=FORMAT, written=time.time(), **doc))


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


def age(doc):
    """The line above a copy: when it was written."""
    s = max(0, int(time.time() - doc["written"]))
    ago = f"{s} s" if s < 120 else f"{s // 60} min" if s < 7200 else f"{s // 3600} h"
    return f"(a copy the board server wrote {ago} ago, {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(doc['written']))})"
