# -*- coding: utf-8 -*-
"""Tests only: the model and the reason every hand-out must name (`ccbridge/model_table.py`), for the shared CLI helpers
(`cc`, `run_cli`). A test about the options themselves calls the CLI without a helper, or gives both itself."""
NEW = (("run",), ("beacon",), ("task", "new"), ("review", "new"))
MORE = (("resume",), ("task", "continue"))              # keep their model; another one needs a reason
MODEL, WHY = ("--model", "opus"), ("--model-why", "a test that needs a job")
GIVEN = MODEL + WHY


def named(argv):
    """`argv` with what it does not say itself, right after the command's words: a new hand-out gets GIVEN, a named model its
    reason."""
    argv = list(argv)
    has = {str(a).split("=")[0] for a in argv}
    n = next((len(c) for c in NEW + MORE if tuple(argv[:len(c)]) == c), 0)
    if not n or "--model-why" in has or "--small" in has:
        return argv
    more = WHY if "--model" in has else GIVEN if tuple(argv[:n]) in NEW else ()
    return argv[:n] + list(more) + argv[n:]
