# -*- coding: utf-8 -*-
"""The kind of a task (`task new --kind`, task.json `kind`): the one table (`KINDS`), what a new task must say (`asked`), and which kinds
belong to Eureka (`NEEDS_REQ`): refused before anything exists unless the task is a REQ's (`--req`; `--after` does not count), names why it
needs none (`--no-req`, the rule of a plan step's `decision: no-req`), or is for a plan step whose decision is `REQ-<n>` or `no-req`.
What ccbridge starts by itself gets its kind in code (`fields`). An older task has none: every reader takes `of(d)`, "" then."""
import re

KINDS = {"build": "make or change a feature",
         "fix": "repair what is wrong",
         "docs": "texts only",
         "measure": "find a number (time, tokens, rates); Eureka's work: needs --req or --no-req",
         "compare": "find which of several is better; Eureka's work: needs --req or --no-req",
         "probe": "a cheap look whether something works at all",
         "review": "check another task's work"}
NEEDS_REQ = ("measure", "compare")
HINTED = ("build", "fix", "docs")
MEASURE_WORDS = ("measure", "measures", "measured", "measuring", "measurement", "measurements", "compare", "compares",
                 "compared", "comparing", "comparison", "comparisons", "benchmark", "benchmarks", "benchmarking",
                 "bake-off", "bakeoff", "versus", "vs", "a/b", "trial", "evaluate", "evaluation", "đo", "so sánh")
MEASURE = re.compile(r"(?<![\w/-])(?:%s)(?![\w/-])" % "|".join(map(re.escape, MEASURE_WORDS)), re.IGNORECASE)


def add_args(p):
    p.add_argument("--kind", metavar="KIND", help="REQUIRED (not with --small or --req): " + ", ".join(KINDS))
    p.add_argument("--no-req", metavar="REASON", help="--kind measure or compare without a REQ: why it needs no Eureka")


def of(d):
    k = (d or {}).get("kind")
    return k if isinstance(k, str) else ""


def table():
    return "\n".join(f"  {k}: {what}" for k, what in KINDS.items())


def _settled(plan, steps):
    """Does the decision of one of these steps say `REQ-<n>` or `no-req`?"""
    from . import config, orch_decisions, tasks
    marks = orch_decisions.read(tasks.Task(config.tasks_dir() / plan)) if plan and steps else {}
    return any((marks.get(s) or {}).get("kind") in ("req", "no_req") for s in steps or ())


def asked(args, plan=None, steps=()):
    """`task new`, before anything exists -> {"kind", "no_req"} for `create_task`; OrchestratorError when refused."""
    from . import orch_decisions        # here, not above: `webparts` loads this module while `runner` and `orch_base` still load
    from .orch_base import OrchestratorError
    kind, why, req = (getattr(args, k, None) for k in ("kind", "no_req", "req"))
    if kind is None:
        kind = "fix" if getattr(args, "small", False) else "measure" if req else None
    if kind not in KINDS:
        raise OrchestratorError(("--kind is missing" if kind is None else f"--kind {kind}: there is no such kind")
                                + "; nothing was created. The kinds:\n" + table())
    if why is not None:
        if kind not in NEEDS_REQ or req:
            raise OrchestratorError("--no-req goes with --kind measure or compare, without --req; nothing was created")
        why = orch_decisions.check_reason(why, "--no-req")
    elif kind in NEEDS_REQ and not req and not _settled(plan, steps):
        raise OrchestratorError(
            f"refused: a task of kind {kind} is Eureka's work; nothing was created. File the question (`ccbridge req new`, a small one "
            "with --fast), or say why it needs none: --no-req \"<reason>\"; a plan step decided `REQ-<n>` or `no-req` settles it too")
    return {"kind": kind, "no_req": why}


def fields(kind=None, no_req=None, req=None, extra=None):
    """The task.json fields. Without `kind`: a task that ccbridge starts by itself."""
    x = extra or {}
    kind = kind or ("review" if x.get("review_of") else "docs" if x.get("token_audit") else "fix" if x.get("small") else
                    "measure" if req else "build")
    return dict({"kind": kind}, **({"no_req": no_req} if no_req else {}))


def hint(kind, title, checklist):
    """[one line] when the words speak of measuring and the kind does not; never a refusal."""
    if kind not in HINTED:
        return []
    words = sorted({m.group(0).lower() for m in MEASURE.finditer(f"{title}\n{checklist}")})
    return [f"note: kind {kind}, but its title or checklist says {', '.join(words)}: measuring and comparing is Eureka's work "
            "(--kind measure | compare, `ccbridge req new --fast`)"] if words else []


def shown(d):
    """`task show`'s line, or None."""
    return f"kind {of(d)}" + (f" · no REQ: {d['no_req']}" if d.get("no_req") else "") if of(d) else None
