# -*- coding: utf-8 -*-
"""`ccbridge task round TASK --file F`: a `## Round <n>` note appended to the task's spec, which its worker and its reviewer read (with
config `store` on the spec is a row, so nobody may write the file). The number is `orch_review._round_no`'s; it is read and the note
appended in one step: files under `review.lock`, which `review apply` holds while it numbers its own round; the store in one transaction."""
import contextlib
import re

from . import contract, jobs, tasks
from .orch_base import OrchestratorError, refuse_inside_worker
from .orch_review import _round_no

OWN_HEADING = re.compile(r"\s*##[ \t]*Round\b", re.I)


def _check(t):
    d = t.data
    if d.get("status") in tasks.FINAL:
        raise OrchestratorError(f"refused: task {t.id} is already {d['status']}; nothing was changed")
    if d.get("mode") == "plan":
        raise OrchestratorError(f"refused: {t.id} is a plan, not a task; nothing was changed")


def task_round(t, text, title=""):
    """-> lines. Refusals change nothing."""
    refuse_inside_worker()
    text, title = (text or "").lstrip("\ufeff"), " ".join((title or "").split())
    if not text.strip():
        raise OrchestratorError("refused: the note is empty; nothing was changed")
    if OWN_HEADING.match(text):
        raise OrchestratorError("refused: the note begins with its own `## Round` heading, but ccbridge counts the number and writes the heading: "
                                "leave that line out (words behind the number: --title); nothing was changed")
    text = re.sub(r"\A(?:[ \t]*\r?\n)+", "", text).rstrip()
    _check(t)                                   # a refusal does not wait for a `review apply` under way
    with contextlib.nullcontext() if tasks.on() else jobs.locked(t.p("review.lock")), tasks.together([t]):
        _check(t)                               # it may have been finished meanwhile
        n = _round_no(t.read("spec.md"))
        t.append("spec.md", f"\n## Round {n}{title and ' ' + title}\n{text}\n")
        t.log_decision("round", t.id, f"Round {n} added to the spec" + (f": {title}" if title else ""), "")
    out = [f"## Round {n} appended to {t.where('spec.md')}"]
    spec = t.read("spec.md").strip()
    if contract.spec_text(spec) != spec:
        out.append("note: the spec is longer than what a worker's prompt holds, so the worker does not see its end: say the note in "
                   "`ccbridge task continue --note` too")
    return out
