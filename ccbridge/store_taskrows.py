# -*- coding: utf-8 -*-
"""The questions `store_tasks` keeps answers of in a round (`data`, `ids`, `_seen`). By themselves here, so that behind the door (`store_door`)
a round keeps them at the caller and asks the core only for what changed. And the draft of a new task (`new_task`), whose folder is the caller's."""
from . import config, store_door_client, store_people, store_tasks


def versions():
    """[{"id", "version", "hidden"}] of every row, for a round."""
    return store_tasks.rows(f"SELECT id, version, NOT ({store_tasks.SHOWN}) AS hidden FROM tasks ORDER BY id COLLATE \"C\"", {"person": store_people.viewer()})


def documents(ids_):
    return store_tasks.rows("SELECT id, version, (doc - 'review_need')::text AS doc FROM tasks WHERE id = ANY(%(ids)s)", {"ids": ids_})


def document(tid, version):
    """[{"version", "doc"}], `doc` None when it is still `version`; []: no such row."""
    return store_tasks.rows("SELECT version, CASE WHEN version = %(v)s THEN NULL ELSE (doc - 'review_need')::text END AS doc FROM tasks WHERE id = %(id)s",
                {"id": tid, "v": version})


def shown_ids():
    """Those that are not hidden and not in a private repository of somebody else, by id."""
    return [r["id"] for r in store_tasks.rows(f"SELECT id FROM tasks WHERE {store_tasks.SHOWN} ORDER BY id COLLATE \"C\"", {"person": store_people.viewer()})]


def new_task(make, title, base, exact, doc, heads):
    """The draft of a task or plan (`make`: `tasks.Task`); its folder claims the id, as with files. FileExistsError when `exact` is taken.
    The store is asked first: down, or this account nobody's in it, and there is not even a folder."""
    store_tasks._writer()
    store_people.whose()
    root = config.tasks_dir()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    for i in range(1 if exact else 100):
        tid = base if i == 0 else f"{base}-{i}"
        try:
            if store_tasks.exists(tid):
                raise FileExistsError(f"task {tid} exists")
            (root / tid).mkdir(mode=0o700)
        except FileExistsError:
            if exact:
                raise
            continue
        t = make(root / tid)
        t.draft = {"doc": dict(doc, id=tid, title=title), "texts": {}, "marks": {}, "notes": [(n, f"{h} ({tid})\n") for n, h in heads]}
        return t
    raise RuntimeError("could not allocate a task directory")


store_door_client.wrap(globals())
