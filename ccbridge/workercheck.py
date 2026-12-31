# -*- coding: utf-8 -*-
"""A checklist line `check: worker`: the worker proposes the command that proves the outcome, the orchestrator decides.

    checklist      `check: worker` under an item without `verify:`. `split` turns it into a note that tells the worker how; the problem's
                   id goes into task.json `worker_checks`
    worker         `ask(kind="need_info", node_id="P<n>", question="CHECK: <command>")` in the ledger. It changes nothing by that
    orchestrator   `problem set-verify TASK P<n> QID --proposed --why ...` takes the command of exactly that question (a question never
                   changes, so what was read is what is set); `problem set-verify TASK P<n> CMD --why ...` sets another one

Until then the problem has no check: a candidate for it waits for the orchestrator. Never by `--proposed`: a problem that has a check (the
orchestrator's stays), one the checklist did not leave to the worker, untrusted or lab work (its text is never run: write your own)."""
import re
import unicodedata

from . import jobsays, model_table, orch_problems
from .orch_base import OrchestratorError, refuse_inside_worker
from .orch_decisions import _INNER, _ITEM

CHARS = 1000
WORD = "CHECK:"
_CHECK = re.compile(r"^\s+check\s*:\s*(\S*)\s*$", re.I)      # one word: a longer line is a note, as before
NOTE = ('no check yet: you propose the one command that proves this outcome and fails on the unchanged code, early, with '
        'ask(kind="need_info", node_id="{pid}", question="CHECK: <command>"). It counts once the orchestrator has accepted or changed it: '
        'work on, propose_done after its answer')


def split(text):
    """A checklist -> (the text beacon gets, the ids of the problems whose check the worker proposes)."""
    out, ids, n, verify, done = [], [], 0, set(), False
    for raw in text.splitlines(keepends=True):
        line = raw.rstrip()
        if m := _ITEM.match(line):
            n, done = n + 1, (m.group(1) or " ") in "xX"
        elif n and (m := _INNER.match(line)) and m.group(1).lower() == "verify" and m.group(2).strip():
            verify.add(f"P{n}")
        elif n and (m := _CHECK.match(line)):
            pid = f"P{n}"
            if m.group(1).lower() != "worker":
                raise OrchestratorError(f"{pid}: `check: {m.group(1)}`: only `check: worker` (the worker proposes the command); your own is `verify: CMD`")
            if pid in ids:
                raise OrchestratorError(f"{pid} has two `check: worker` lines")
            if done:
                continue
            ids.append(pid)
            raw = line[:len(line) - len(line.lstrip())] + "note: " + NOTE.format(pid=pid) + "\n"
        out.append(raw)
    if both := [p for p in ids if p in verify]:
        raise OrchestratorError(f"{both[0]} has `verify:` and `check: worker`: a check you wrote is not the worker's to propose")
    return "".join(out), ids


def of_question(q):
    """The command a question proposes, or None when it proposes none. OrchestratorError: one that is not plain, or too long."""
    text = (q.get("question") or "").strip()
    if not text.startswith(WORD):
        return None
    cmd = text[len(WORD):].strip()
    if not cmd or len(cmd) > CHARS or any(unicodedata.category(c) in jobsays.DROP for c in cmd):
        raise OrchestratorError(f"question #{q['id']}: its command is empty, over {CHARS} characters or has line breaks, control or hidden characters; "
                                "write the command yourself")
    return cmd


def proposed(cfg, t, pid, qid):
    """`QID --proposed` -> the command to set, once everything that forbids it was looked at."""
    refuse_inside_worker()
    no = f"set-verify --proposed refused: {pid} of {t.id}"
    if pid not in (t.data.get("worker_checks") or ()):
        raise OrchestratorError(f"{no}: the checklist did not leave its check to the worker (`check: worker`)")
    if what := model_table.restricted(t.data):
        raise OrchestratorError(f"{no}: {what}: a text from it is never run; write the command yourself")
    s = orch_problems._state(cfg, t)
    if any(p["id"] == pid and p.get("verify_cmd") for p in s["problems"]):
        raise OrchestratorError(f"{no}: it has a check already, a worker cannot replace it; give your own command to change it")
    q = next((q for q in s["questions"] if q["id"] == qid), None)
    if q is None or q.get("node_id") != pid:
        raise OrchestratorError(f"{no}: no open question #{qid} on {pid}")
    if (cmd := of_question(q)) is None:
        raise OrchestratorError(f"{no}: question #{qid} proposes no command (`{WORD} <command>`)")
    return cmd


def waiting(cfg, t):
    """Lines for `task show`: the problems whose check still waits, for the worker's command or for the orchestrator's yes."""
    ids = t.data.get("worker_checks") or ()
    if not ids:
        return []
    s, out = orch_problems._state(cfg, t), []
    for p in s["problems"]:
        if p["id"] not in ids or p.get("verify_cmd") or p["status"] in ("done", "abandoned"):
            continue
        qs = [q["id"] for q in s["questions"] if q.get("node_id") == p["id"] and (q.get("question") or "").strip().startswith(WORD)]
        out.append(f"  {p['id']} has no check yet: " + (
            f"the worker proposes one in question #{qs[-1]}: read it, then `ccbridge problem set-verify {t.id} {p['id']} {qs[-1]} --proposed --why ...` "
            "or your own command in its place" if qs else "the worker has not proposed one"))
    return out
