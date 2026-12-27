# -*- coding: utf-8 -*-
"""Which tasks a plan's steps have: the plan's task.json `links`, {step: task id, or a list of them}.

One task is kept as text, as every plan before had it; from the second on it is a list. So old plans need no migration, a board or runner
of an older ccbridge that is still up goes on with every step that has one task, and with the store on or off the links stay one field of the
plan's own document: one write under the plan's lock says all, where a list kept on the tasks would be as many writes as tasks.
Every reader goes through this module; it reads nothing itself and never raises on a garbled field."""


def _dict(links):
    return links if isinstance(links, dict) else {}


def of(links, step):
    """The task ids of `step`, in the order they were tied, each once."""
    v = _dict(links).get(step) if isinstance(step, str) else None
    out = []
    for i in [v] if isinstance(v, str) else v if isinstance(v, list) else ():
        if isinstance(i, str) and i and i not in out:
            out.append(i)
    return out


def steps(links):
    return [s for s in _dict(links) if of(links, s)]


def ids(links):
    """Every tied task id, each once."""
    return list(dict.fromkeys(i for s in steps(links) for i in of(links, s)))


def by_name(step):
    """Sorts P2 before P10."""
    return len(step), step


def steps_of(links, tid):
    return sorted((s for s in steps(links) if tid in of(links, s)), key=by_name)


def changed(links, step, tids):
    """A copy of `links` in which `step` has the tasks `tids` (none: the step is not in it)."""
    out = {k: v for k, v in _dict(links).items() if k != step}
    if tids:
        out[step] = tids[0] if len(tids) == 1 else list(tids)
    return out


def clean(links):
    """`links` without what is no step or no id, in the same form."""
    out = {}
    for s in steps(links):
        out = changed(out, s, of(links, s))
    return out


def text(links):
    """`P1 -> a + b, P2 -> c`"""
    return ", ".join(f"{s} -> {' + '.join(of(links, s))}" for s in sorted(steps(links), key=by_name))
