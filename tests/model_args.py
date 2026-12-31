# -*- coding: utf-8 -*-
"""Tests only: the model and the reason every hand-out must name (`ccbridge/model_table.py`), for the shared CLI helpers
(`cc`, `run_cli`). A test about the options themselves calls the CLI without a helper, or gives both itself."""
import re

NEW = (("run",), ("beacon",), ("task", "new"), ("review", "new"))
MORE = (("resume",), ("task", "continue"))              # keep their model; another one needs a reason
MODEL, WHY = ("--model", "opus"), ("--model-why", "a test that needs a job")
GIVEN = MODEL + WHY
KIND = ("--kind", "build")          # `task new` alone takes it (`ccbridge/task_kinds.py`)


def named(argv):
    """`argv` with what it does not say itself, right after the command's words: a new hand-out gets GIVEN, a named model its
    reason."""
    argv = list(argv)
    has = {str(a).split("=")[0] for a in argv}
    n = next((len(c) for c in NEW + MORE if tuple(argv[:len(c)]) == c), 0)
    if tuple(argv[:n]) == ("task", "new") and not has & {"--kind", "--small", "--req"}:
        argv[n:n] = KIND
    if not n or "--model-why" in has or "--small" in has:
        return argv
    more = WHY if "--model" in has else GIVEN if tuple(argv[:n]) in NEW else ()
    return argv[:n] + list(more) + argv[n:]


def job_of(p):
    """The job this CLI call started, by the id it printed. `jobs.resolve()` takes the last id, and two ids of one second
    sort by their titles: beside another job it can be the other one."""
    from ccbridge import jobs
    return jobs.resolve(re.search(r"^job (\S+) started", p.stdout, re.M).group(1))
