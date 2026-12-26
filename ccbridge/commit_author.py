# -*- coding: utf-8 -*-
"""Who the author of a task's commit is: the person whose task it is, when that person has a git name and address on record.

On record: with config `store` on the columns `git_name` and `git_mail` of the person's row in `people` (`store_people.authors`); without
it config `people` {person: {"name", "email"}}. `ccbridge person ID --name N --email E` sets both. The committer stays what it was
(config `git_name` / `git_email`, else git's own), and without a record the author does too. An address is never guessed, never
part of a command line (`worktree.author_env`), an event or a message."""
from . import orch_ident
from .orch_base import OrchestratorError, identity as committer, refuse_inside_worker

FIELDS = ("name", "email")


def why_bad(name, email):
    """None, or what git would not take as it is given (it drops such characters without a word)."""
    for what, v in (("name", name), ("address", email)):
        if not isinstance(v, str) or v != v.strip() or not any(c.isalnum() for c in v) or not v.isprintable() or set(v) & set("<>"):
            return f"the {what} must be one line of text without < and >"
    if v.count("@") != 1 or " " in v or v[0] == "@" or v[-1] == "@":
        return "the address must look like name@example.com"
    return None


def check_config(cfg):
    """`config.validate`."""
    p = cfg["people"]
    if not isinstance(p, dict) or not all(orch_ident.valid_person(k) and isinstance(v, dict) and set(v) == set(FIELDS) and
                                          not why_bad(v["name"], v["email"]) for k, v in p.items()):
        raise SystemExit("ccbridge: people must be an object: person's id -> {\"name\", \"email\"} for their commits (`ccbridge person`)")


def masked(cfg):
    """The configuration for `ccbridge config` to print."""
    return dict(cfg, people={k: dict(v, email="(on record)") for k, v in cfg["people"].items()})


def _all():
    """{person: {"name", "email"}} as it is on record now."""
    from . import tasks
    if tasks.on():
        from . import store, store_people
        with store.reader() as r:
            return store_people.authors(r)
    from . import config
    return config.load()["people"]


def of(t):
    """The author of `t`'s commits, or None: nobody can be named, or nothing usable is on record. A record that is missing or cannot be
    read never stops a commit. Only a store that is away (or a row held) is raised: that passes, and who asks waits or changed nothing yet."""
    from . import orch_person, store           # late: `config.validate` imports this module
    try:
        pid = orch_person.known(t)
        a = _all().get(pid) if pid else None
        return a if a and not why_bad(a["name"], a["email"]) else None
    except (store.Down, store.Held):
        raise
    except (Exception, SystemExit):                 # SystemExit: a config.json that does not load
        return None


def identity(cfg, t):
    """`orch_base.identity`, for a commit of the task `t`."""
    author = of(t)
    return dict(committer(cfg), **({"author": author} if author else {}))


def batch(cfg, entries):
    """`orch_base.identity` for a batch of the merge queue (`mergeq_patch.build`), with `authors` {task id: author}. The tasks by their
    whole id: `tasks.resolve` would take another task for one whose record is gone."""
    from . import config, tasks
    return dict(committer(cfg), authors={e["task"]: a for e in entries if (a := of(tasks.Task(config.tasks_dir() / e["task"])))})


# --- ccbridge person ------------------------------------------------------------------------------------------------------
def put(pid, name, email):
    """Write one person's record; None and None clear it."""
    from . import tasks
    refuse_inside_worker()
    if not orch_ident.valid_person(pid) or pid in (orch_ident.OVERVIEW, orch_ident.UNKNOWN, orch_ident.SYSTEM):
        raise OrchestratorError(f"refused: {pid!r} is no person's id (like ana)")
    if (name, email) != (None, None) and (bad := why_bad(name, email)):
        raise OrchestratorError(f"refused: {bad}; nothing was changed")
    if tasks.on():
        from . import store_people
        w, me = store_people.writer("people")
        with w.transaction() as tx:
            store_people.set_author(tx, pid, name, email, me)
        return
    from . import config
    row = {pid: {"name": name, "email": email}} if name else {}
    config.save(lambda cfg: {"people": {**{k: v for k, v in cfg["people"].items() if k != pid}, **row}})


def lines(pid=None):
    """What is on record, the addresses left out."""
    got = _all()
    names = [pid] if pid else sorted(got)
    return [f"{p}: commits as {got[p]['name']}, address on record" if p in got else
            f"{p}: no git name and address on record, commits as git is set up" for p in names] or \
        ["nobody has a git name and address on record: every commit is made as git is set up"]
