# -*- coding: utf-8 -*-
"""`plan adopt` (an orphan plan to an orchestrator of the same repo), `plan next` (the plan's next action), `plan
show`, and the not-owner guard: after an adopt, the old owner's writes on the plan and its tasks are refused.
Lock order: `~/.ccbridge/orch/adopt.lock`, then one task's flock at a time (`Task.update`)."""
import contextlib
import os
import re
import time

from . import config, jobs, orch_comm, orch_ident, repoid, store_freeze, tasks
from .orch_base import OperationFailed, OrchestratorError, refuse_inside_worker
from . import askq_phase

NEXT_MAX = 300
HIST_MAX = 5
MOVING = "moving.json"          # a handoff's move while it is under way (`move`, `finish`)
# C0, DEL, C1; bidi marks / embeddings / overrides / isolates, zero-width and BOM (they reorder or hide text);
# line / paragraph separators (a space); lone surrogates (would break the UTF-8 write)
_CTRL = re.compile("[\x00-\x1f\x7f-\x9f\u061c\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff\ud800-\udfff]")
_TOP = ("answer", "verify", "accept", "reject", "pick", "reopen", "lead")
_TASK = ("continue", "finish", "abandon", "hold", "note", "round", "ask-ve")
_PLAN_FREE = ("new", "show", "decisions", "adopt", "next", "orphans", "handoff", "give", "take", "refuse", "keep")  # read-only / own checks


def _own():
    from . import orch_owner
    return orch_owner


def _strip(text):
    """One line: control characters stripped (a line break / tab: a space), spaces collapsed."""
    text = _CTRL.sub(lambda m: " " if m.group() in "\n\r\t\u2028\u2029" else "", text if isinstance(text, str) else "")
    return " ".join(text.split())


def clean_text(text):
    """As shown (always as data): `_strip`, the cap applied again on read."""
    return _strip(text)[:NEXT_MAX]


def plan_of(ref):
    try:
        p = tasks.resolve(ref)
    except LookupError as e:
        raise OrchestratorError(f"refused: {e}")
    if p.data.get("mode") != "plan":
        raise OrchestratorError(f"refused: {p.id} is a task, not a plan")
    return p


def plan_members(p):
    """Open tasks / reviews of plan `p` (task.json `plan`, a review: its implementer's plan), not FINAL."""
    out = []
    for t in tasks.all_tasks():
        d = t.data
        if d.get("mode") != "plan" and _own().plan_id_of(d) == p.id and t.status() not in tasks.FINAL:
            out.append(t)
    return out


def model_lines(plan_ref):
    """`plan show <plan> --models`: `<task label> · <model> · <reason>` of every task of the plan, ended and reviews too."""
    from . import model_table, names
    p = plan_of(plan_ref)
    mine = [t for t in tasks.all_tasks() if t.data.get("mode") != "plan" and _own().plan_id_of(t.data) == p.id]
    return [" · ".join((clean_text(names.label(t.id)), *model_table.columns(t.data))) for t in sorted(mine, key=lambda t: t.id)] \
        or ["no tasks"]


# --- the guard ----------------------------------------------------------------------------------------------------
def refuse_not_owner(t, me=None):
    """After an adopt (`adopted` on the governing plan): a write op by anyone but the plan's owner is refused, one
    line. One's own shell (`unknown`) is never refused. Before any adopt: no enforcement. Another person's plan or task:
    always refused, in a shell too (`orch_person.refuse`)."""
    from . import orch_person
    orch_person.refuse(t, None if me in (None, orch_ident.UNKNOWN) else orch_ident.person_of(me))
    p = _own().plan_task(t) or t
    pd = p.data
    a = pd.get("adopted")
    if not isinstance(a, dict):
        return
    me = orch_ident.identity() if me is None else me
    if me == orch_ident.UNKNOWN or me == pd.get("owner"):
        return
    raise OrchestratorError(f"refused: plan {p.id} adopted by {a.get('by')} at {a.get('ts')} "
                            f"(ccbridge plan show {p.id})")


def _target(args):
    """The task / plan ref a CLI write op acts on (None: not one the guard covers)."""
    c, g = getattr(args, "command", ""), lambda n: getattr(args, n, None)
    if c in _TOP or (c == "problem" and g("problem_cmd") in ("add", "set-verify")):
        return g("task")
    if c == "task":
        return g("task") if g("task_cmd") in _TASK else (g("plan") if g("task_cmd") == "new" else None)
    if (c == "merge" and g("merge_cmd") == "enqueue") or (c == "review" and g("review_cmd") in ("new", "apply", "skip")):
        return g("task")            # enqueue = finish with the merge queue on; a review's IMPL task
    if c == "plan" and g("plan_cmd") not in _PLAN_FREE:
        return g("plan") or g("task")
    return None


def guard(args):
    """`cli.main`, before the handler: refuse the old owner's write op on an adopted plan or its tasks, and anybody's on
    another person's."""
    from . import orch_person
    orch_person.guard(args)
    ref = _target(args)
    if not isinstance(ref, str) or not ref:
        return
    try:
        t = tasks.resolve(ref)
    except LookupError:
        return                      # the handler reports the unknown id
    refuse_not_owner(t)


def after(args):
    """`cli.main`, after a handler succeeded: a plan op (or `task new --plan`) writes an older plan's owner once."""
    try:
        c = getattr(args, "command", "")
        if c == "plan" or (c == "task" and getattr(args, "task_cmd", "") == "new"):
            ref = _target(args)
            p = _own().plan_task(tasks.resolve(ref)) if isinstance(ref, str) and ref else None
            if p is not None:
                _own().claim(p)
    except Exception:  # noqa: BLE001 - the owner is bookkeeping: never fails the command that succeeded
        pass


# --- adopt --------------------------------------------------------------------------------------------------------
def _unlink(path):
    try:
        with store_freeze.write(path):
            os.unlink(path)
    except OSError:
        pass                            # `finish` finds nothing left to do


def moving():
    """The handoff's move that was cut off (or is under way): {ts, why, boot, rows [[plan id, old, new, offer ts]]}."""
    j = jobs.read_json(orch_comm.root() / MOVING, None)
    return j if isinstance(j, dict) else None


def _moved_by(d, new, ts):
    """Does the dossier `d` carry the record of the move to `new` at `ts`?"""
    return d.get("owner") == new and (d.get("adopted") or {}).get("ts") == ts


def finish(last):
    """Under adopt.lock, before anything else moves: end a handoff's move that a kill cut off. Anything written, a plan
    or one of its tasks (closed by now too), makes it begun: from then on it goes forward, messages included; with
    nothing written the note is dropped. A plan that is not taken any more (offer replaced, another owner, closed) gets
    its written tasks back after the other plans are written (until then they show that the move had begun) and before
    the messages, which have no undo. -> (sets as `move`, its why)."""
    j = moving()
    if j is None:
        return [], ""
    rows, back, begun, every = [], [], False, tasks.all_tasks()
    for pid, old, new, offer in j["rows"]:
        p = tasks.Task(config.tasks_dir() / pid)
        d = p.data
        if not d:
            continue
        is_new = _moved_by(d, new, j["ts"])
        wrote = [t for t in every if _own().plan_id_of(t.data) == pid and _moved_by(t.data, new, j["ts"])]
        begun = begun or is_new or bool(wrote)
        if p.status() not in tasks.FINAL and (is_new or (_own().derived_owner(p)[0] == old
                                                         and (d.get("handoff") or {}).get("ts") == offer)):
            rows.append((p, old, new))
        elif not is_new:
            back += [(t, p) for t in wrote]

    def give_back(undo):
        for t, p in back:
            was = {k: t.data.get(k) for k in ("owner", "adopted")}
            undo.append(lambda t=t, was=was: t.update(**was))       # a later failure: they show the move again
            t.update(owner=_own().derived_owner(p)[0], adopted=p.data.get("adopted"))
    if not (begun and rows):
        give_back([])
        _unlink(orch_comm.root() / MOVING)
        return [], ""
    sets = move(rows, j["why"], j["boot"], lambda s, undo: (give_back(undo), last(s, undo)), resume=j["ts"], extra=j.get("extra"))[1]
    return sets, j["why"]


def aside_rec(active, last=0.0):
    return {"active": active, "until": float(int(max(time.time(), last)) + 1)}       # `updated` has whole seconds


def aside(p, active):
    """What was written on plan `p` up to now (a keep, a refusal, its move) is no work on it: its last activity stays `active`
    until something newer is written (`orch_nextplan._Look.changed`). The last write of such a command."""
    p.update(idle=aside_rec(active, _own().plan_activity(p)))


def noted_active():
    """Before `finish`: {plan id: its last activity} of each `plan refuse` that was cut off (only its note has `idle`): with the plan
    given back already, what was done on it since counts. A plan whose records cannot be read is absent: `given_back` leaves it."""
    from . import orch_nextplan
    j, out = moving() or {}, {}
    for pid, _old, new, _offer in j.get("rows") or ():
        idle = ((j.get("extra") or {}).get(pid) or {}).get("idle")
        if isinstance(idle, dict):
            with contextlib.suppress(Exception):
                p = tasks.Task(config.tasks_dir() / pid)
                out[pid] = orch_nextplan.activity(config.load(), new, p) if _moved_by(p.data, new, j["ts"]) else idle["active"]
    return out


def given_back(sets, active):
    """`finish` has ended and logged the move of `sets`: that is no work on the plans in `active` (`noted_active`). -> sets."""
    for p, *_rest in sets:
        if p.id in active:
            with contextlib.suppress(Exception):        # a view, as the rest of the records
                aside(p, active[p.id])
    return sets


def move(rows, why, boot=None, last=None, resume=None, extra=None):
    """The one ownership move, under adopt.lock: `rows` [(plan, old owner, new owner)], each plan with its open tasks /
    reviews, whole or not at all: any error puts every dossier back, then is raised. A plan's tasks are written before
    the plan: after a kill in between it is still its old owner's, and `finish` moves the rest. `last(sets, undo)`:
    a handoff's messages, the final step; such a move is noted in `MOVING` until it is whole, and `finish` (`resume`: its
    ts) ends one that was killed. `extra` {plan id: more fields}: written with the plan's new owner, noted too. -> (ts, sets [(plan, old, new, its members)])."""
    extra = extra or {}
    ts, undo, note = resume or jobs.now_iso(), [], orch_comm._dir() / MOVING
    sets = [(p, old, new, plan_members(p)) for p, old, new in rows]
    if last and not resume:
        jobs.write_json(note, {"ts": ts, "why": why, "boot": boot, "extra": extra, "rows": [
            [p.id, old, new, (p.data.get("handoff") or {}).get("ts")] for p, old, new in rows]})

    def put(t, **fields):               # one task lock at a time
        was = t.data

        def back(d):
            for k in fields:
                d.pop(k, None)
                if k in was:
                    d[k] = was[k]
        undo.append(lambda: t.update(back))
        t.update(**fields)
    try:
        with tasks.together([x for p, _o, _n, members in sets for x in (p, *members)], undo):     # store on: all or nothing by itself
            for p, old, new, members in sets:
                if resume and p.data.get("owner") == new:
                    continue                # written before the kill
                rec = {"by": new, "from": old, "ts": ts, "why": why, "boot": boot}
                for t in members:
                    put(t, owner=new, adopted=rec)
                more, h = {k: None for k in ("idle", "took") if p.data.get(k)}, p.data.get("handoff")      # theirs ends with an ownership
                if last:                    # a handoff: who gave it to whom (`board`), and its offer is used up
                    more["handed"] = (list(p.data.get("handed") or ()) + [{"from": old, "to": new, "ts": ts}])[-HIST_MAX:]
                    more.update({"handoff": dict(h, done=ts)} if isinstance(h, dict) else {})
                more.update(extra.get(p.id, {}))
                if isinstance(more.get("idle"), dict):      # its `until` is this write, however long the tasks before it took
                    more["idle"] = aside_rec(more["idle"]["active"])
                put(p, owner=new, owner_source="adopt", adopted=rec, owner_prev=old, **more)
        if last:
            last(sets, undo)
    except BaseException as e:          # Ctrl-C too
        left = 0
        for u in reversed(undo):
            try:
                u()
            except Exception:  # noqa: BLE001 - put back what can be
                left += 1
        if left:
            raise OperationFailed(f"the move failed ({type(e).__name__}: {e}) and {left} file(s) could not be put back: "
                                  "run the same command again, it moves the rest")
        if last and not resume:
            _unlink(note)
        raise
    if last:
        _unlink(note)
    askq_phase.refresh()            # whose plan it is decides whose questions go into the queue
    return ts, sets


def _belongs(me, my_repo, repo):
    """Does `me` orchestrate `repo` (a realpath)? A pane: its repo. An app: `orch status --repo` declared it, or it
    owns an open dossier there. -> how, or None."""
    if my_repo:
        return "its pane's repo" if repoid.same(my_repo, repo) else None
    rec = orch_comm.statuses().get(me) or {}
    if isinstance(rec.get("repo"), str) and rec["repo"] and repoid.same(rec["repo"], repo):
        return "declared by `orch status --repo`"
    for t in tasks.all_tasks():
        d = t.data
        if d.get("owner") == me and repoid.same(d.get("repo"), repo) and t.status() not in tasks.FINAL:
            return f"owns the open dossier {t.id}"
    return None


def adopt(plan_ref, why, now=None):
    """`plan adopt <plan> --why`: an orphan plan and its open tasks / reviews move to the caller, an orchestrator of
    the plan's repo. Every check runs (again) under adopt.lock before any write; a refusal writes nothing."""
    from .orch_problems import MIN_REASON
    refuse_inside_worker()
    why = " ".join((why or "").split())
    if len(why) < MIN_REASON:
        raise OrchestratorError(f"refused: --why needs at least {MIN_REASON} characters")
    me, my_repo, src = orch_ident.whoami()
    if src == "worker" or me == orch_ident.UNKNOWN:
        raise OrchestratorError(f"refused: an adopt needs an orchestrator identity; {orch_ident.HOW}")
    p = plan_of(plan_ref)
    before = p.data.get("adopted")
    from . import orch_give, orch_person
    orch_person.refuse(p)                   # another person's is no orphan of ours, whatever its owner does
    own, cfg = _own(), config.load()
    d0 = orch_comm._dir()
    with jobs.locked(d0 / "adopt.lock"):
        ended = [s for s in orch_give.finish()[0] if s[2] == me]
        if any(s[0].id == p.id for s in ended):
            return orch_give.adopted(ended, me)         # the rest of a handoff's move that was killed
        d = p.data
        a = d.get("adopted")
        if a != before and isinstance(a, dict):
            raise OrchestratorError(f"refused: {p.id} was adopted by {a.get('by')} at {a.get('ts')} "
                                    "(you lost the race)")
        rows = orch_give.offered(p, me)         # `plan handoff --mine` started this pane for it: all its plans, now
        if rows:
            return orch_give.accept(rows, me, why)
        t_now = time.time() if now is None else now
        boot = own.boot_ts()
        yes, how = own.orphaned(p, t_now, boot, cfg)
        old = own.derived_owner(p)[0]
        if old == me:
            raise OrchestratorError(f"refused: {p.id} is already yours ({me})")
        if not yes:
            if isinstance(a, dict) and a.get("by") == old:
                raise OrchestratorError(f"refused: {p.id} was adopted by {old} at {a.get('ts')} ({how})")
            raise OrchestratorError(f"refused: {p.id} is owned by {old} ({how})" + orch_give.void(p, me))
        repo = os.path.realpath(d.get("repo") or d.get("workdir") or "")
        by = _belongs(me, my_repo, repo)
        if not by:
            raise OrchestratorError(f"refused: {me} is no orchestrator of {repo}, the repo of plan {p.id} (a pane of "
                                    f"that repo, `ccbridge orch status --repo {repo}`, or an open task there)")
        ts, sets = move([(p, old, me)], why, boot)
        moved = [f"{t.id} ({t.status()})" for t in sets[0][3]]
        p.log_decision("adopt", p.id, f"owner {old} -> {me} ({by}; was: {how})\ntasks: "
                       + (", ".join(moved) or "none"), why)
        orch_comm._update_status(me, last_seen=time.time())
    text = f"your plan {p.id} was adopted by {me} at {ts}: {why}"
    from . import logs
    for fn in ((lambda: orch_comm.post(old, text)) if orch_ident.valid(old) else None,
               lambda: orch_comm.post(f"repo:{repoid.name(repo)}", text),
               lambda: logs.write(f"plan {p.id} adopted by {me} from {old}: {why}"[:400], repo=repo or None,
                                  source="orchestrator")):
        try:
            if fn:
                fn()
        except Exception:  # noqa: BLE001 - messages / Log are views: task.json and decisions.md hold the record
            pass
    lines = [f"plan {p.id} adopted: owner {old} -> {me} ({by})"]
    lines += [f"  task {m}: owner -> {me}" for m in moved] or ["  no open tasks"]
    lines += show_tail(p)
    return lines


# --- next action --------------------------------------------------------------------------------------------------
def plan_next(plan_ref, text):
    """`plan next <plan> "<text>"`: the plan's next action, `next {text, by, ts}` + `next_hist` (last 5), atomic
    under its flock. Longer than NEXT_MAX (after stripping control characters) or empty: refused, nothing written."""
    refuse_inside_worker()
    clean = _strip(text)
    if not clean:
        raise OrchestratorError("refused: the next action is empty")
    if len(clean) > NEXT_MAX:
        raise OrchestratorError(f"refused: the next action has {len(clean)} characters, at most {NEXT_MAX}")
    p = plan_of(plan_ref)
    refuse_not_owner(p)
    me = orch_ident.identity()
    own = _own()
    own.claim(p, me)
    rec = {"text": clean, "by": me, "ts": jobs.now_iso()}

    def change(d):
        hist = [h for h in d.get("next_hist") or () if isinstance(h, dict)]
        d["next_hist"] = (hist + [rec])[-HIST_MAX:]
        d["next"] = rec
    p.update(change)
    return [f"plan {p.id} next (by {me}): \"{clean}\""]


def next_line(d, now=None):
    n = d.get("next")
    if not isinstance(n, dict) or not clean_text(n.get("text")):
        return "next: none (set it: ccbridge plan next <plan> \"<text>\")"
    ts = _own().epoch(n.get("ts"))
    ago = _own().age((time.time() if now is None else now) - ts) + " ago" if ts else "?"
    return f"next (by {n.get('by')}, {ago}): \"{clean_text(n.get('text'))}\""


def show_tail(p):
    """The next action, the last 3 decisions.md headings, the pointer to `plan show`."""
    heads = [ln[3:] for ln in (p.read("decisions.md") or "").splitlines() if ln.startswith("## ")][-3:]
    return ([next_line(p.data)] + ["last decisions:"] + [f"  {h}" for h in heads]
            + [f"next: run ccbridge plan show {p.id}"])


def show_lines(plan_ref):
    """`plan show <plan>`: title, state, repo, owner (and how known), adopt, orphan state, next action, open tasks."""
    p = plan_of(plan_ref)
    d, own = p.data, _own()
    o, src = own.derived_owner(p)
    lines = [f"plan {p.id} \"{d.get('title') or ''}\" · {p.status()} · {d.get('repo') or '-'}",
             f"owner: {o} ({src})" + (f", was {d['owner_prev']}" if d.get("owner_prev") else "")]
    a = d.get("adopted")
    if isinstance(a, dict):
        lines.append(f"adopted by {a.get('by')} from {a.get('from')} at {a.get('ts')}: {a.get('why')}")
    yes, how = own.orphaned(p, time.time(), own.boot_ts(), config.load())
    lines.append(("ORPHAN: " if yes else "owner state: ") + how)
    from . import orch_give
    lines += orch_give.show_lines(p)
    lines.append(next_line(d))
    hist = [h for h in d.get("next_hist") or () if isinstance(h, dict)][:-1]
    lines += [f"  earlier ({h.get('by')}, {h.get('ts')}): \"{clean_text(h.get('text'))}\"" for h in hist[::-1]]
    members = plan_members(p)
    lines += [f"  task {t.id} ({t.status()})" for t in members] or ["  no open tasks"]
    return lines
