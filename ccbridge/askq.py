# -*- coding: utf-8 -*-
"""The queue of questions for Ve that arise while a plan runs (`ccbridge ask`; docs/ARCHITECTURE.md "Questions during a run").
The files, the states' names and the hook's part are `askq_file`'s; the phase is `askq_phase`'s.

- **Ask, note, withdraw, take**: the orchestrator that owns the question (`owner_of`): its plan's owner, so it moves with the
  plan; without a plan the one who asked. A worker job, a Eureka pane, the Overview and a caller without a name are refused.
- **Answer**: only the person whose question it is, in a plain shell: `orch_give._caller` as for `plan handoff --back`, then a
  confirmation typed on the controlling terminal. `answer` takes no name from its caller. The board calls `board_answer` with the
  person of the connection it checked (`webask`), which works in the running board alone; `record_answer` refuses under a pane, a job
  or a Claude Code session.
- **States**: open -> answered -> taken, open -> withdrawn. `_change` alone changes one, under the queue's lock and only from
  the state it expects. Nothing answers by itself: no time limit, no default.
Known limit: all of this is one account; who edits the files or leaves its ancestors behind is not stopped here."""
import contextlib
import os
import re
import time

from . import askq_file, config, orch_give, orch_ident, orch_owner, orch_person, store_freeze, tasks
from .askq_file import ANSWERED, OPEN, TAKEN, WITHDRAWN, now_iso
from .orch_base import OrchestratorError, refuse_inside_worker

WORDS_MAX = 8000
_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069\ud800-\udfff]")


def _home():
    return config.refuse_forbidden_home("the question queue")


def short(e, n=100):
    text = " ".join(_CTRL.sub(" ", str(e.get("text") or "")).split())
    return text if len(text) <= n else text[:n - 1] + "…"


# --- reading --------------------------------------------------------------------------------------------------------
def get(qid):
    qid = str(qid or "").strip().upper()
    try:
        e = askq_file.read(askq_file.path_of(config.home(), qid))
    except ValueError as err:
        raise OrchestratorError(f"refused: {err}") from None
    if e is None:
        raise OrchestratorError(f"refused: there is no question {qid}")
    return e


def every():
    return askq_file.entries(config.home())


def _plan(e):
    """The question's plan dossier, None without one or when it is gone."""
    d = config.tasks_dir() / e["plan"] if e.get("plan") else None
    return tasks.Task(d) if d is not None and orch_owner.data_of(e["plan"]) else None


def owner_of(e):
    p = _plan(e)
    return (orch_owner.effective_owner(p) if p else None) or e.get("asked_by") or orch_ident.UNKNOWN


def person_of(e):
    p = _plan(e)
    return orch_person.of(p) if p else orch_ident.person_of(e.get("asked_by"))


def open_for(person):
    """The open questions of `person`, the oldest first."""
    return [e for e in every() if e["state"] == OPEN and person_of(e) == person]


def untaken(owner):
    """The answers the orchestrator `owner` has not taken yet, the oldest question first."""
    return [e for e in every() if e["state"] == ANSWERED and owner_of(e) == owner]


def holds(owner):
    """What keeps the pane `owner` from being free for the next plan (`orch_take`, `termnext`): its questions without an answer
    and its answers not taken yet. Raises `orch_nextplan.Unreadable` when the queue cannot be read."""
    from . import orch_nextplan
    try:
        return [e for e in every() if e["state"] in (OPEN, ANSWERED) and owner_of(e) == owner]
    except (OSError, ValueError, KeyError, TypeError) as err:
        raise orch_nextplan.Unreadable(f"the queue of questions for Ve ({type(err).__name__})") from None


# --- the one way a question changes ---------------------------------------------------------------------------------
def _follow(*found):
    """The queue changed: the marks of the tasks and the store follow (`askq_mark`), outside the queue's lock."""
    from . import askq_mark
    askq_mark.after(*found)


def _change(qid, expected, change):
    """`change(entry)` -> new fields, under the lock, when its state is one of `expected`. -> the entry as written."""
    was, e = _changed(qid, expected, change)
    if e != was:
        _follow(was, e)
    return e


def _changed(qid, expected, change):
    home = _home()
    with store_freeze.write(askq_file.root(home)), askq_file.locked(home):
        e = get(qid)
        if e["state"] not in expected:
            raise OrchestratorError(f"refused: {e['id']} is {e['state']}" + (f" (since {e['answered_at']})" if e.get("answered_at")
                                    else "") + f", not {' or '.join(expected)}; nothing was changed")
        was, e = e, dict(e, **change(e))
        askq_file.write(askq_file.path_of(home, e["id"]), e)
        if e["state"] == ANSWERED and was["state"] == OPEN:
            _leaves_round(home, e)
        return was, e


def _leaves_round(home, e):
    """Under the queue's lock: `e` has its answer, so it no longer counts among the dialog questions of the pane that asked it."""
    text = " ".join(str(e.get("text")).split())
    for name in os.listdir(askq_file.root(home)):
        if name.startswith("pane-") and name.endswith(".json"):
            at = os.path.join(askq_file.root(home), name)
            with contextlib.suppress(OSError, ValueError):               # the answer is stored: it stands without this
                doc = askq_file.read(at) or {}
                left = doc.get("unanswered")
                if doc.get("me") == e.get("asked_by") and isinstance(left, list) and text in left:
                    askq_file.write(at, dict(doc, unanswered=[t for t in left if t != text]))


def name_task(home, e, tid):
    """Under the queue's lock: the waiting question `e` that names no task names `tid`. -> the entry."""
    if not e.get("task"):
        e = dict(e, task=tid)
        askq_file.write(askq_file.path_of(home, e["id"]), e)
    return e


def close(qid, why):
    """Withdraw an open question for `task ask-ve --clear` and `log --done`, whose commands check who calls. Never an answer."""
    return _change(qid, (OPEN,), lambda _e: {"state": WITHDRAWN, "why": why})


def _asker():
    """The orchestrator that asks: a repo's pane 1-6 or an app chat."""
    me = orch_ident.require()
    if orch_ident.is_overview(me) or not (orch_ident.is_app(me) or orch_ident.is_pane(me)) or orch_ident.bare(me).endswith("/eureka"):
        raise OrchestratorError("refused: only a plan's orchestrator asks Ve; a Eureka pane asks with `ccbridge req ask`")
    return me


def _own(e, me):
    owner = owner_of(e)
    if owner != me:
        raise OrchestratorError(f"refused: {e['id']} is {owner}'s, not {me}'s; nothing was changed")


# --- the orchestrator's side ----------------------------------------------------------------------------------------
def _my_plan(ref, me):
    p = orch_give.orch_adopt.plan_of(ref)
    if p.status() in tasks.FINAL:
        raise OrchestratorError(f"refused: plan {p.id} is {p.status()}")
    if orch_owner.effective_owner(p) != me:
        raise OrchestratorError(f"refused: plan {p.id} is {orch_owner.effective_owner(p)}'s, not {me}'s")
    return p


def _my_task(ref, me):
    """-> (task id, its plan's id or "")."""
    try:
        t = tasks.resolve(ref)
    except LookupError as e:
        raise OrchestratorError(f"task {ref}: {e}") from None
    if t.data.get("mode") == "plan" or orch_owner.effective_owner(t) != me:
        raise OrchestratorError(f"refused: {t.id} is no task of {me}")
    return t.id, orch_owner.plan_id_of(t.data) or ""


def _newest_plan(me, repo):
    """The open plan of `me` with the newest hand-out, as the hook picks it: a pane's only in its `repo`. "" without one."""
    from . import askq_phase
    return askq_file.phase({"plans": askq_phase._plans(), "goals": {}}, me, repo or "")[1]


def _pane_dir():
    """The dir of the pane this process runs in, None: no pane."""
    from . import orch_base
    tag = orch_base.pane_host_ancestor()
    dirs = [d for d, t, _s in orch_base._known_pane_hosts().values() if t == tag] if tag else []
    return dirs[0] if len(dirs) == 1 else None


def add(text, options=(), *, header="", multi=False, parks="", task=None, plan=None):
    """Store one question. `options`: [{"label", "description"}]. -> (entry, is it new)."""
    me = _asker()
    tid, pid = _my_task(task, me) if task else ("", "")
    if plan:
        given = _my_plan(plan, me).id
        if pid and pid != given:
            raise OrchestratorError(f"refused: task {tid} belongs to plan {pid}, not to {given}")
        pid = given
    repo, d = orch_ident.whoami()[1], _pane_dir()
    pid = pid or _newest_plan(me, repo)
    if not repo:
        repo = (_plan({"plan": pid}).data.get("repo") if pid else "") or ""
    try:
        q = askq_file.clean({"question": text, "header": header, "options": list(options), "multiSelect": bool(multi)})
    except ValueError as e:
        raise OrchestratorError(f"refused: {e}") from None
    pane = int(me[-1]) if orch_ident.is_pane(me) else None
    home = _home()
    with store_freeze.write(askq_file.root(home)), askq_file.locked(home):
        got, made = askq_file.store(home, [q], repo=repo, pane=pane, plan=pid, task=tid, asked_by=me, parks=_parks(parks))
        was, e = got[0], name_task(home, got[0], tid) if tid else got[0]      # it waited already, about no task
        if d:                                         # the Stop hook: this pane did what it was told
            at = askq_file.pane_file(home, d)
            askq_file.write(at, dict(askq_file._pane(home, d), new_at=time.time()))
    if made or e != was:
        _follow(e)
    return e, bool(made)


def _parks(text):
    return " ".join(_CTRL.sub(" ", str(text or "")).split())[:1000]


def note(qid, parks=None, task=None, plan=None):
    """Fill in what waits for the answer, and the task or plan it is about."""
    me = _asker()
    e = get(qid)
    _own(e, me)
    new = {} if parks is None else {"parks": _parks(parks)}
    if plan:
        new["plan"] = _my_plan(plan, me).id
        if e.get("task") and orch_owner.plan_id_of(orch_owner.data_of(e["task"]) or {}) != new["plan"]:
            new["task"] = ""
    if task:
        new["task"], pid = _my_task(task, me)
        if plan and pid != new["plan"]:
            raise OrchestratorError(f"refused: task {new['task']} belongs to {pid or 'no plan'}, not to {new['plan']}")
        new.update({"plan": pid} if pid else {})
    if not new:
        raise OrchestratorError("nothing to note: give --parks, --task or --plan")

    def change(now):
        _own(now, me)
        return new
    return _change(qid, (OPEN, ANSWERED), change)


def withdraw(qid, why):
    """The question no longer stands. An answered one stays answered."""
    me, why = _asker(), _parks(why)
    if not why:
        raise OrchestratorError("refused: a withdrawal needs its reason (--why)")

    def change(e):
        _own(e, me)
        return {"state": WITHDRAWN, "why": why}
    return _change(qid, (OPEN,), change)


def take(qid):
    """The owner has read the answer. -> (entry, was it taken before). A second time changes nothing."""
    me = _asker()
    e = get(qid)
    _own(e, me)
    if e["state"] == OPEN:
        raise OrchestratorError(f"refused: {e['id']} has no answer yet; go on with what does not need it")
    again = []

    def change(now):
        _own(now, me)
        again.append(now["state"] == TAKEN)
        return {} if again[0] else {"state": TAKEN, "taken_at": now_iso()}
    return _change(qid, (ANSWERED, TAKEN), change), again[0]


# --- the plan's side (`askq_phase`) ---------------------------------------------------------------------------------
def _each(fits, fields):
    home, out = _home(), []
    if not os.path.isdir(askq_file.root(home)):
        return out
    with store_freeze.write(askq_file.root(home)), askq_file.locked(home):
        for e in askq_file.entries(home):
            if fits(e):
                out.append(dict(e, **fields))
                askq_file.write(askq_file.path_of(home, e["id"]), out[-1])
    if out:
        _follow(*out)
    return out


def take_over(p, owner):
    """The questions `owner` asked in this repository before it had a plan are plan `p`'s now. -> ids."""
    repo = os.path.realpath(p.data.get("repo") or "")
    got = _each(lambda e: not e.get("plan") and e["state"] in (OPEN, ANSWERED) and e.get("asked_by") == owner
                and (not e.get("repo") or os.path.realpath(e["repo"]) == repo), {"plan": p.id})
    return [e["id"] for e in got]


def plan_closed(p):
    """Plan `p`, or a task without a plan, is closed: nobody waits for its open questions. -> those withdrawn."""
    what = "plan" if p.data.get("mode") == "plan" else "task"
    return _each(lambda e: e["state"] == OPEN and e.get(what) == p.id and (what == "plan" or not e.get("plan")),
                 {"state": WITHDRAWN, "why": f"its {what} is {p.status()}"})


# --- the answer -----------------------------------------------------------------------------------------------------
def _person():
    """The person at a plain shell, else refused: a pane, a worker, a Eureka pane, an app chat that says its name."""
    who = orch_give._caller()
    if not orch_give._shell(who):
        raise OrchestratorError(f"refused: only Ve answers a question, in the app or in a plain shell; this is {who}")
    return orch_ident.FIRST if who == orch_give.VE else who


def _nobodys_session():
    """Refuse under a pane's host, a job, a REQ background run or a Claude Code session, and an app chat that says its name."""
    refuse_inside_worker()
    if orch_ident._pane_caller() or orch_ident.worker_above():
        raise OrchestratorError("refused: this process runs under a pane or a worker job; only Ve answers a question")
    me = orch_ident.identity()
    if me != orch_ident.UNKNOWN:
        raise OrchestratorError(f"refused: only Ve answers a question; this process acts for {me}")


def _choice(e, choice):
    """The labels `choice` (labels, or numbers from 1) names in `e`."""
    labels, out = [o["label"] for o in e.get("options") or []], []
    for c in [choice] if isinstance(choice, (str, int)) else list(choice or ()):
        c = str(c).strip()
        if c not in labels and c.isdigit() and 1 <= int(c) <= len(labels):
            c = labels[int(c) - 1]
        if c not in labels:
            raise OrchestratorError(f"refused: {e['id']} has no option {c!r}")
        out += [c] if c not in out else []
    if len(out) > 1 and not e.get("multi"):
        raise OrchestratorError(f"refused: {e['id']} takes one option")
    return out


def lines_of(e):
    """The whole question as text."""
    out = [f"{e['id']} ({e['state']}) · {e.get('asked_by')} · {e.get('asked_at')}"
           + (f" · plan {e['plan']}" if e.get("plan") else "") + (f" · task {e['task']}" if e.get("task") else "")]
    out += [f"[{e['header']}]"] if e.get("header") else []
    out += str(e.get("text") or "").split("\n")
    for i, o in enumerate(e.get("options") or [], 1):
        out.append(f"  {i}. {o['label']}" + (f": {o['description']}" if o.get("description") else ""))
    out += ["  (several may be chosen)"] if e.get("multi") else []
    out += [f"waits for the answer: {e['parks']}"] if e.get("parks") else []
    return [_CTRL.sub(" ", x) for x in out]


def answer_lines(e):
    out = [f"answered {e['answered_at']} by {e['answered_by']} ({e['channel']})"]
    out += [f"choice: {c}" for c in e.get("choice") or []]
    return out + (["words: " + str(e["words"])] if e.get("words") else [])


def _confirm(e, choice, words):
    """Show the question and the answer on the controlling terminal; the person types the id. No terminal: refused."""
    said = [f"  your choice: {c}" for c in choice] + (["  your words: " + _CTRL.sub(" ", words)] if words else [])
    try:
        with open("/dev/tty", "r+b", buffering=0) as tty:
            tty.write(("\n".join([*lines_of(e), *said, f"Type {e['id']} to send this answer: "])).encode("utf-8", "replace"))
            got = tty.readline(200)
    except OSError:
        raise OrchestratorError("refused: an answer is confirmed on a terminal, and there is none here") from None
    if got.decode("utf-8", "replace").strip().upper() != e["id"]:
        raise OrchestratorError("not confirmed: nothing was changed")


def answer(qid, choice=(), words=""):
    """Ve's answer from a plain shell. It asks who calls itself, and takes nobody's word for it."""
    person = _person()
    e = get(qid)
    if e["state"] == OPEN and person_of(e) == person:       # else `record_answer` says why not
        _confirm(e, _choice(e, choice), _words(words))
    return record_answer(qid, choice, words, person, "shell")


def _words(words):
    words = askq_file.whole(words).strip()
    if len(words) > WORDS_MAX:
        raise OrchestratorError(f"refused: at most {WORDS_MAX} characters")
    return words


def record_answer(qid, choice, words, person, channel):
    """Write the answer of `person`, whom the caller has checked."""
    _nobodys_session()
    return _record(qid, choice, words, person, channel)


def board_answer(qid, choice, words, person):
    """The answer of `person` from the app: `webask.route` checked the connection it came on. In the running board alone, whose own
    environment says who started it, not who answers; when the core has an account of its own, in the running terminal server of this home."""
    from . import boardsock, corehome
    if boardsock._record("term" if corehome.is_person() else "board").get("pid") != os.getpid():
        raise OrchestratorError("refused: only the running board takes an answer from the app")
    return _record(qid, choice, words, person, "app")


def _record(qid, choice, words, person, channel):
    words = _words(words)
    if not orch_ident.valid_person(person) or channel not in ("app", "shell"):
        raise OrchestratorError("refused: an answer needs its person and its channel")

    def change(e):
        if person_of(e) != person:
            raise OrchestratorError(f"refused: {e['id']} is {person_of(e)}'s to answer, not {person}'s")
        got = _choice(e, choice)
        if not got and not words:
            raise OrchestratorError("refused: an answer needs an option or words")
        return {"state": ANSWERED, "choice": got, "words": words, "answered_at": now_iso(), "answered_by": person,
                "channel": channel}
    return _change(qid, (OPEN,), change)
