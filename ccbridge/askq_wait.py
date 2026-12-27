# -*- coding: utf-8 -*-
"""How Ve's answer reaches the pane that owns the question (docs/ARCHITECTURE.md "Questions during a run"). Printed is not received: an answer
is shown until its owner ran `ccbridge ask take` (`askq.take`), and never after it.

- `ccbridge watch` of the owner: one line, once per conversation (`entries`, the cursor's keys `a`), and it does not end while a question
  of what it watches waits (`keeps`). `tick`, `board` (`lines`) and the first message after a restart (`first`): each time.
- An open question or an answer not taken is open work of its owner: `termasleep.sample`, `termrecord.owns_open`, `termwait` (`events`).
- `askq_hook` prints the answers whole (`whole`) at a turn that begins, and after a compaction.
One rule for "waits for Ve": `askq.holds`. Reads only; ccbridge types into no pane. Standard library only."""
import sys
from pathlib import Path

from . import askq, orch_ident, store
from .askq_file import ANSWERED, OPEN

LINE_MAX = 240                         # = cli_watch.LINE_MAX: a line cut there would lose the end of an answer
TOLD, ASKED = "answer ", "asked "      # `events`: an answer to read; a question Ve has not answered


def waiting(owners):
    """{owner: [its questions without an answer and its answers not taken]} of `owners`: one read of the queue. One that cannot be read says
    so and gives {}: the panes' other work still wakes them. Raises only what the store does."""
    out = {}
    try:
        every = askq.every()
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(_unread(e), file=sys.stderr)
        every = []
    for e in every:
        if e["state"] in (OPEN, ANSWERED):
            who = askq.owner_of(e)
            if who in owners:
                out.setdefault(who, []).append(e)
    return out


def _known(me):
    return bool(me) and not orch_ident.is_unknown(me)


def line(e):
    """The one line about the answered question `e`: the answer only when it fits whole."""
    take = f"`ccbridge ask take {e['id']}`"
    said = askq.short({"text": "; ".join([*(e.get("choice") or []), *([e["words"]] if e.get("words") else [])])}, LINE_MAX + 1)
    full = f"{e['id']}: Ve answered: {said} -> {take} marks it received"
    return full if len(full) <= LINE_MAX else f"{e['id']}: Ve answered; the answer is longer than this line: {take} prints it whole"


def entries(me):
    """What a round of `me`'s watch tells its cursor (`watch_cursor`). The key names the plan: `watch_cursor.forget` drops it at a hand-over.
    A queue that cannot be read is said once too."""
    try:
        found = askq.untaken(me) if _known(me) else ()
    except store.Down:
        raise
    except Exception as e:  # noqa: BLE001 - an answer may be in it
        return [("a\t\tunreadable", "msg", _unread(e))]
    return [(f"a\t{e.get('plan') or e.get('task') or ''}\t{e['id']}", "msg", line(e)) for e in found]


def _unread(e):
    return f"Ve's answers: could not read the queue ({type(e).__name__}: {e})"[:LINE_MAX]


def keeps(me, task_ids, plan_ids, plan_of):
    """Does a watch of `me` over these tasks and plans go on although they are finished? One of their questions, or one without a plan,
    waits. A queue that cannot be read: yes."""
    if not _known(me) or not (task_ids or plan_ids):
        return False
    plans = set(plan_ids) | {plan_of(t) for t in task_ids}
    try:
        return any(not e.get("plan") or e["plan"] in plans or e.get("task") in task_ids for e in askq.holds(me))
    except Exception:  # noqa: BLE001 - `orch_nextplan.Unreadable`: an answer may be in it
        return True


def lines(me):
    """`tick` and `board`: a line for each answer `me` has not taken. Never raises."""
    try:
        return [line(e) for e in (askq.untaken(me) if _known(me) else ())]
    except Exception as e:  # noqa: BLE001 - the board itself is right
        return [_unread(e)]


# --- by pane --------------------------------------------------------------------------------------------------------
def _of_pane(d, states=(OPEN, ANSWERED)):
    hit = orch_ident.pane_of_dir(Path(d)) if d else None
    return [e for e in askq.holds(hit[0]) if e["state"] in states] if hit and _known(hit[0]) else []


def pane_waits(d):
    """Does a question of the pane in dir `d` wait, or an answer it did not take? False when it cannot tell."""
    try:
        return bool(_of_pane(d))
    except Exception:  # noqa: BLE001 - as `termrecord.open_work`
        return False


def plans_of(d, found=None):
    """The plans of the waiting questions of the pane in dir `d` (`found`: these), for its watch. Never raises."""
    try:
        return {e["plan"] for e in (_of_pane(d) if found is None else found) if askq._plan(e)}
    except Exception:  # noqa: BLE001 - as `pane_waits`
        return set()


def events(found):
    """{question id: [its event]} of the questions `found`, as `termwait.waiting_events` names a task's."""
    return {e["id"]: [(TOLD if e["state"] == ANSWERED else ASKED) + e["id"]] for e in found}


def told(d):
    """`events` of the answers that a first message of the pane in dir `d` names now: `termasleep.note` marks the pane as started for them."""
    try:
        return events(_of_pane(d, (ANSWERED,)))
    except Exception:  # noqa: BLE001 - no mark: at worst one more start
        return {}


def first(d):
    """The part of a first message (`termrecord.go_on`) about answers not taken, else "". Ids only: no text of anybody's."""
    ids = list(told(d))
    if not ids:
        return ""
    return (f"Ve has answered {', '.join(ids)}: first read each answer whole with " +
            ", ".join(f"`ccbridge ask take {q}`" for q in ids) + ", and act on it. ")


def whole(d, most):
    """The questions and answers the pane in dir `d` has not taken, for a turn that begins: those that fit into `most` characters whole."""
    found = _of_pane(d, (ANSWERED,))
    if not found:
        return ""
    out = ["[ccbridge] Ve has answered. Act on it, and run the named command now: until then an answer counts as not received."]
    for e in found:
        take = f"Received? Run `ccbridge ask take {e['id']}`."
        text = "\n".join([*askq.lines_of(e), *askq.answer_lines(e), take])
        out.append(text if len(text) + sum(len(x) + 2 for x in out) <= most else f"{e['id']}: too long for here; `ccbridge ask take {e['id']}` prints it whole.")
    return "\n\n".join(out)
