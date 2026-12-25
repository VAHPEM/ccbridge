# -*- coding: utf-8 -*-
"""`plan handoff --mine PLAN...`: a live owner (or Ve in a plain shell) hands plans of one repo to ONE new pane.

Built on the orphan handoff (`orch_handoff`: slot, start, first message by argv, task.json `handoff`) and on `plan adopt`
(`orch_adopt.move`: whole or not at all; its not-owner guard afterwards).
1. `mine`: every check, then the pane starts, then the offer goes into each plan's `handoff`: {repo, key, pane, by, ts,
   from (as the orphan handoff's), to, host, plans [[id, its owner]], note; `done` once moved}. No plan has moved yet. A
   pane that does not come up (`termsess.start`'s wait) leaves everything as it was.
2. The pane runs `plan adopt` on any of the plans: `offered` / `accept` move all of them, their open tasks and reviews,
   the collision threads that wait for an answer, and the old owner's unread messages about them (`move_mail`). Events
   (questions, candidates, merge results) are read from the board by every watch: only what an earlier watch in that slot
   had printed about them is forgotten, so that the new one says it again. Jobs and the merge queue know no owner.
   A move that is killed halfway, one task written is enough, is ended by the next adopt, handoff or give-back
   (`orch_adopt.finish`).
3. `back` (`--back`, Ve's plain shell): the plans go to the owner before, at once, by the same move.
`adopt.lock` is held from the checks to the offer, so a pane that is quick to adopt waits for it.
With `store=on` the move is one transaction (`orch_adopt.move`)."""
import contextlib
import os
import re
import time

from . import jobs, orch_adopt, orch_comm, orch_handoff, orch_ident, orch_owner, orch_person, tasks
from .orch_base import OperationFailed, OrchestratorError, refuse_inside_worker

NOTE_MAX = 4000
TASKS_SHOWN = 40                # open tasks named per plan in the first message (`plan show` lists all)
VE = "Ve"
BACK = "given back by Ve"
PROMPT = "if it runs but does not adopt, it may wait on Claude Code's folder trust prompt: ask Ve to answer it in the board's Terminal tab"


# --- checks -------------------------------------------------------------------------------------------------------
def clean_note(text):
    """The owner's note: control and bidi characters stripped, line breaks kept; empty or too long: refused."""
    lines = (text or "").replace("\r\n", "\n").split("\n")
    text = "\n".join(orch_adopt._CTRL.sub(lambda m: " " if m.group() == "\t" else "", ln).rstrip() for ln in lines).strip()
    if not text:
        raise OrchestratorError("refused: the note is empty")
    if len(text) > NOTE_MAX:
        raise OrchestratorError(f"refused: the note has {len(text)} characters, at most {NOTE_MAX}")
    return text


def _caller():
    """-> the caller's identity, or for a plain shell the person's: `VE`, another one's id (`_shell`). A worker, or a Claude Code nobody knows: refused."""
    refuse_inside_worker()
    me, _repo, src = orch_ident.whoami()
    if src == "worker" or (me == orch_ident.UNKNOWN and orch_ident._workerish()):
        raise OrchestratorError(f"refused: only the plan's owner or Ve hands a plan over; {orch_ident.HOW}")
    if me != orch_ident.UNKNOWN:
        return me
    return VE if orch_ident.person() == orch_ident.FIRST else orch_ident.person()


def _shell(who):
    """Is `_caller()`'s answer a person in a plain shell?"""
    return who == VE or orch_ident.valid_person(who)


def _owner(p):
    return orch_owner.derived_owner(p)[0]


def _title(p, n=80):
    return orch_handoff._clean(p.data.get("title") or "", n)


def _plans(refs, who):
    """The open plans `refs` (each once), all of one repo and all the caller's (a plain shell: that person's). -> (plans, repo)."""
    plans = {p.id: p for p in map(orch_adopt.plan_of, refs)}
    repos = set()
    for p in plans.values():
        if p.status() in tasks.FINAL:
            raise OrchestratorError(f"refused: plan {p.id} is closed ({p.status()})")
        repo = p.data.get("repo") or p.data.get("workdir")
        if not repo:
            raise OrchestratorError(f"refused: plan {p.id} names no repo")
        repos.add(os.path.realpath(repo))
        orch_person.refuse(p)
        if not _shell(who) and who != _owner(p):
            from . import config
            how = orch_owner.orphaned(p, time.time(), orch_owner.boot_ts(), config.load())[1]
            raise OrchestratorError(f"refused: {p.id} is owned by {_owner(p)} ({how})")
    if len(repos) > 1:
        raise OrchestratorError("refused: these plans belong to different repositories (" + ", ".join(sorted(repos))
                                + "): one handoff per repository")
    return list(plans.values()), repos.pop()


def _offer_of(p):
    """The offer of `--mine` that plan `p` carries, moved or not (None: none, or an orphan handoff's record)."""
    h = p.data.get("handoff")
    return h if isinstance(h, dict) and isinstance(h.get("plans"), list) and isinstance(h.get("to"), str) else None


def _waits(p):
    """The identity `p` is offered to that has not adopted it, else None."""
    h = _offer_of(p)
    return h["to"] if h and not h.get("done") and [p.id, _owner(p)] in h["plans"] else None


def _host(key, pane):
    """[pid, start] of the pane's host as its state.json names it, None: not known."""
    from . import termsess
    got = termsess._host(termsess.read_state(termsess.pane_path(key, pane)))
    return list(got) if got else None


def same_host(h):
    """Does the pane the offer `h` names still have the host it was made to? Another one (a restarted pane, a reboot,
    another conversation in that slot) cannot adopt: the offer is void."""
    return not h.get("host") or _host(h["key"], h["pane"]) == h["host"]


def void(p, me):
    """For `plan adopt`'s refusal: why the offer made to `me` does not count any more ("": there is none)."""
    return ("; its offer to this pane ended when the pane was started again: the owner can hand it over again"
            if _waits(p) == me and not same_host(_offer_of(p)) else "")


# --- 1. the offer -------------------------------------------------------------------------------------------------
def first_message(plans, by, note, left=()):
    """`left`: the lines on what the pane's name owns already (`orch_handoff.left_lines`)."""
    ids = ", ".join(p.id for p in plans)
    many = f"{len(plans)} plans" if len(plans) > 1 else "a plan"
    out = [f"[ccbridge] {by} hands you {many} of this repository: {ids}. First run `ccbridge plan adopt {plans[0].id} --why "
           f"\"handed over by {by}\"`: it moves all of it to you at once, with the open tasks and the waiting messages; until "
           f"then {'they are' if len(plans) > 1 else 'it is'} not yours. Then read `ccbridge orch inbox`, run "
           "`ccbridge tick --wait 0`, arm your watch, read each plan (`ccbridge plan show <plan>`, "
           "`ccbridge task show <plan>`) and run it to its end under its rules. Jobs that run go on: do not start them again. Ask Ve only at a plan's stop conditions."]
    for p in plans:
        out.append(f'Plan {p.id} "{_title(p, orch_handoff.TITLE_MAX)}"; ' + orch_adopt.next_line(p.data))
        members = orch_adopt.plan_members(p)
        out += [f'- open task {t.id} ({t.status()}) "{_title(t)}"' for t in members[:TASKS_SHOWN]] or ["- no open tasks"]
        if len(members) > TASKS_SHOWN:
            out.append(f"- and {len(members) - TASKS_SHOWN} more: `ccbridge plan show {p.id}`")
    out += left
    if note:
        out += [f"A note, text from {by}:"] + _quoted(note)
    return "\n".join(out)


def _quoted(note):
    return ["> " + ln for ln in note.split("\n")]


def _preview(plans):
    """What would move, one line each (`--dry-run`)."""
    out, going = [], {p.id for p in plans}
    members = {p.id: orch_adopt.plan_members(p) for p in plans}
    for p in plans:
        out.append(f'  plan {p.id} "{_title(p)}" (owner {_owner(p)}); {orch_adopt.next_line(p.data)}')
        out += [f"    task {t.id} ({t.status()})" for t in members[p.id]] or ["    no open tasks"]
    for old in sorted({_owner(p) for p in plans}):
        ids = {x.id for p in plans if _owner(p) == old for x in [p] + members[p.id]}
        out.append(f"  waiting messages of {old} about them: {len(waiting(old, ids, going))}")
    return out


def mine(refs, *, note=None, dry_run=False):
    """-> lines. A refusal (OrchestratorError) or failure (OperationFailed) leaves everything as it was."""
    who = _caller()
    note = None if note is None else clean_note(note)
    d0 = orch_comm._dir()
    with jobs.locked(d0 / "handoff.lock"), jobs.locked(d0 / "adopt.lock"):
        if not dry_run:
            finish()
        plans, repo = _plans(refs, who)
        for p in plans:
            h = _offer_of(p)
            if _waits(p) and same_host(h) and orch_handoff.pane_running(h["key"], repo, h["pane"]):
                raise OrchestratorError(f"refused: plan {p.id} was offered to {h['to']} at {h.get('ts')}, and that pane still runs: it has not adopted it yet")
        stop = orch_handoff.stopped_why()
        if stop:
            raise OrchestratorError(stop)
        try:
            key = orch_handoff.terminal_repos().get(repo)       # an open plan's own repo is always listed
        except Exception as e:  # noqa: BLE001 - the Terminal tab's list unreadable: no start
            raise OrchestratorError(f"refused: the Terminal tab's repos could not be read ({type(e).__name__}: {e})"[:300])
        if not key:
            raise OrchestratorError(f"refused: {repo} is not a repo of the Terminal tab")
        name = os.path.basename(repo) or repo               # as `orch_ident.pane_of_dir`: who the pane will be
        owners = {_owner(p) for p in plans}
        rows = orch_handoff.slots(key, repo, name)
        row = orch_handoff.new_pane(rows, owners)
        if row is None:
            raise OperationFailed(orch_handoff.all_taken(rows, repo))
        pane, about = row["pane"], orch_handoff.slot_lines(row)
        to, n = row["who"], f"{len(plans)} plan{'s' if len(plans) > 1 else ''}"
        known = orch_handoff.trust(repo)                    # before the start: the pane itself may write that file
        asks = orch_handoff.trust_lines(known, to)
        if dry_run:
            return [f"would start {to} for {n} (dry run: nothing started, nothing changed)"] + asks + about + _preview(plans)
        msg = first_message(plans, who, note, orch_handoff.left_lines(row))
        try:
            got = orch_handoff.start_pane(key, repo, pane, msg)
        except Exception as e:  # noqa: BLE001 - TermError, OSError: it did not come up
            got = f"{type(e).__name__}: {e}"
        if got != "running":
            raise OperationFailed(f"pane {to} did not start: {got}"[:300] + "; nothing was changed, the plans stay where they are")
        if not orch_handoff.started_ours(key, pane, msg):
            raise OperationFailed(f"not handed over: pane {to} was started by someone else meanwhile; nothing was changed, run it again")
        _offer(plans, {"repo": repo, "key": key, "pane": pane, "by": who, "ts": jobs.now_iso(), "to": to,
                       "host": _host(key, pane), "note": note, "plans": [[p.id, _owner(p)] for p in plans]})
    for p in plans:
        with contextlib.suppress(OSError, OperationFailed):     # the plan holds the record; the store may be down
            p.log_decision("handoff", p.id, f"offered to {to} by {who}: it owns the plan once it has adopted it", "", attr=False)
    orch_handoff._log(f"{who} hands {n} of {name} to a new orchestrator in pane {pane}.", repo)
    asks += orch_handoff.log_trust(known, name, pane, repo)
    if known is None:
        asks = [f"  not known whether Claude Code trusts this folder: {PROMPT}"]
    return [f"started {to} for {n}: " + ", ".join(p.id for p in plans), *asks, *about,
            f"  the owner stays {', '.join(sorted(owners))} until {to} has adopted; then `ccbridge board` says so"]


def _offer(plans, rec):
    """The offer into every plan's `handoff`, or into none (then the pane just started is stopped again)."""
    was = [(p, p.data.get("handoff")) for p in plans]
    back = list(was)                                        # store on: one transaction, nothing to put back
    try:
        with tasks.together(plans, back):
            for p, _h in was:
                p.update(handoff=dict(rec, **{"from": _owner(p)}))
    except BaseException as e:
        for p, h in back:
            with contextlib.suppress(Exception):
                p.update(lambda d, h=h: d.pop("handoff", None) if h is None else d.update(handoff=h))
        why = ""
        try:
            from . import termsess
            termsess.stop(rec["key"], rec["pane"])
        except Exception as e2:  # noqa: BLE001 - it owns nothing and its adopt is refused
            why = f" (pane {rec['to']} could not be stopped: {type(e2).__name__}: {e2})"
        if isinstance(e, Exception):
            raise OperationFailed(f"not handed over: {type(e).__name__}: {e}; the plans stay where they are{why}")
        raise


# --- 2. the pane adopts -------------------------------------------------------------------------------------------
def offered(p, me):
    """Under adopt.lock: [(plan, old, `me`)] still to move of the offer `p` carries for the pane `me` as it was started
    for it; None: no such offer, or a plan of it has another owner by now (`plan adopt`'s own checks go on)."""
    h = _offer_of(p)
    if not h or h["to"] != me or not same_host(h):
        return None
    rows = []
    for pid, old in h["plans"]:
        t = tasks.Task(p.dir.parent / pid)
        o = _offer_of(t) or {}
        if t.status() in tasks.FINAL or (o.get("ts") == h["ts"] and o.get("done")):
            continue                                    # closed meanwhile / moved before a kill
        if o.get("ts") != h["ts"] or _owner(t) != old:
            return None
        rows.append((t, old, me))
    return rows or None


def accept(rows, me, why):
    """`plan adopt` by the offered pane (under adopt.lock). -> lines."""
    return adopted(_moved(rows, why), me)


def adopted(sets, me):
    orch_comm._update_status(me, last_seen=time.time())
    lines = []
    for p, old, _new, members in sets:
        lines.append(f"plan {p.id} adopted: owner {old} -> {me} (handed over)")
        lines += [f"  task {t.id} ({t.status()}): owner -> {me}" for t in members] or ["  no open tasks"]
        lines += orch_adopt.show_tail(p)
    return lines


def _moved(rows, why):
    return _records(orch_adopt.move(rows, why, orch_owner.boot_ts(), last=move_mail)[1], why)


def finish():
    """Under adopt.lock: end a move that was killed halfway, with its records. -> (its sets, its why)."""
    sets, why = orch_adopt.finish(move_mail)
    return (_records(sets, why) if sets else []), why


def _records(sets, why):
    """After the move: decisions.md, a message to both owners, the Log line."""
    for p, old, new, members in sets:
        text = f"owner {old} -> {new} (handed over)\ntasks: " + (", ".join(t.id for t in members) or "none")
        with contextlib.suppress(Exception):            # views: task.json holds the record
            p.log_decision("adopt", p.id, text, why)
    for old, new in sorted({(o, n) for _p, o, n, _m in sets}):
        ids = ", ".join(p.id for p, o, n, _m in sets if (o, n) == (old, new))
        for to in (old, new):
            with contextlib.suppress(Exception):
                if orch_ident.valid(to):
                    orch_comm.post(to, f"handed over from {old} to {new}: {ids}"[:orch_comm.TEXT_MAX])
    p, old, new = sets[0][:3]
    orch_handoff._log(f"{new} took over {len(sets)} plan{'s' if len(sets) > 1 else ''} from {old}.", p.data.get("repo"))
    return sets


# --- waiting messages ---------------------------------------------------------------------------------------------
def _names(ids, kept):
    """A pattern for text that names one of the dossiers `ids`: by id, or by short name (P3, P3.T2, P3 · T2), unless a
    plan the old owner keeps has that number too (another repo's P3)."""
    from . import names
    words, kept = set(ids), {names.ref(k) for k in kept}
    for i in ids:
        short = names.ref(i)
        if short.partition(".")[0] not in kept:
            words |= {short, short.replace(".", " · ", 1)}
    return re.compile(r"(?<![\w.-])(?:" + "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))
                      + r")(?![\w-])")


def waiting(old, ids, going):
    """`old`'s unread messages (sent to it by name) that go along: those that name one of the dossiers `ids`, or answer one
    that does. The rest, and messages to a repo or all, stay."""
    if not orch_ident.valid(old):
        return []
    msgs = [m for m in orch_comm.unread(old)[0] if old in m["to"]]
    kept = set(orch_owner.open_plans_of(old, limit=None)) - set(going) if msgs else ()
    pat, by_id = _names(ids, kept), {m["id"]: m for m in orch_comm.read_all()}

    def about(m):
        seen = set()
        while m and m["id"] not in seen:
            if pat.search(f"{m.get('subject') or ''}\n{m['text']}"):
                return True
            seen.add(m["id"])
            m = by_id.get(m.get("re"))
        return False
    return [m for m in msgs if about(m)]


def move_mail(sets, undo):
    """The last step of the move: the events told before, the collision threads, then the unread messages as copies to
    the new owner in one write (`moved`: the old one's id, which its old reader then skips: a repeat copies none twice)."""
    from . import watch_cursor
    for p, _old, new, members in sets:
        with contextlib.suppress(Exception):            # at worst a line is told twice or shown on the board only
            watch_cursor.forget(new, {p.id} | {t.id for t in members})
    copies, going = [], {p.id for p, _o, _n, _m in sets}
    for old, new in sorted({(o, n) for _p, o, n, _m in sets}):
        ids = {x.id for p, o, n, members in sets if (o, n) == (old, new) for x in [p] + members}
        _threads(old, new, ids, undo)
        for m in waiting(old, ids, going):
            copy = dict(m, id=orch_comm.new_id(), to=[new], re=m["id"], moved=m["id"], moved_from=old)
            if m.get("needs_reply"):
                copy["needs_reply"] = [new if x == old else x for x in m["needs_reply"]]
            copies.append(copy)
    if copies:
        orch_comm.store(copies)


def _threads(old, new, ids, undo):
    """headsup.json: `new` stands for `old` in the collision threads of the tasks `ids`: it owes the answers `old` owed,
    and what `old` had answered (also since the last scan) is answered."""
    from . import orch_aware, orch_headsup
    path = orch_comm.root() / orch_headsup.STATE

    def swap(a, b, only):
        done = []
        with jobs.locked(orch_comm.root() / "headsup.lock"):
            st = jobs.read_json(path, {})
            threads = st.get("threads") if isinstance(st, dict) else None
            threads = {k: t for k, t in (threads if isinstance(threads, dict) else {}).items() if isinstance(t, dict)}
            if threads and isinstance(st.get("scan"), dict):
                msgs, st["scan"] = orch_aware._Answers().since(st["scan"])
                orch_aware._apply(threads, msgs)
            for k, t in threads.items():
                if only(k, t) and a in (t.get("owners") or ()) and b not in t["owners"]:
                    for f in ("owners", "answered"):
                        t[f] = [b if x == a else x for x in t.get(f) or ()]
                    done.append(k)
            if done:
                jobs.write_json(path, st)
        return done
    if path.exists():
        done = swap(old, new, lambda _k, t: set(t.get("tasks") or ()) & ids)
        if done:
            undo.append(lambda: swap(new, old, lambda k, _t: k in done))


# --- 3. back ------------------------------------------------------------------------------------------------------
def back(refs, *, dry_run=False):
    """`--back`: Ve gives plans back to the owner each had before, at once. -> lines."""
    who = _caller()
    if not _shell(who):
        raise OrchestratorError("refused: only Ve, in a plain shell, gives a plan back")
    with jobs.locked(orch_comm._dir() / "adopt.lock"):
        ended, why = ([], "") if dry_run else finish()
        ended = ended if why == BACK else []            # a give-back that was killed: not given on again
        plans, _repo = _plans(refs, who)
        rows, hosts = [], None
        for p in plans:
            if any(p.id == s[0].id for s in ended):
                continue
            now, prev = _owner(p), p.data.get("owner_prev")
            if not orch_ident.valid(prev) or prev == now:
                raise OrchestratorError(f"refused: plan {p.id} has no owner before {now} to go back to")
            if orch_ident.person_of(prev) != orch_ident.person():
                raise OrchestratorError(f"refused: {prev}, the owner of plan {p.id} before, is another person's: `ccbridge plan "
                                        f"give {p.id} {orch_ident.person_of(prev)}`")
            if orch_ident.is_pane(prev):
                hosts = orch_owner.pane_hosts() if hosts is None else hosts
                if not hosts.get(prev):
                    raise OrchestratorError(f"refused: {prev}, the owner of plan {p.id} before, does not run")
            rows.append((p, now, prev))
        if dry_run:
            return [f"would give plan {p.id} back from {o} to {n} (dry run: nothing changed)" for p, o, n in rows] \
                + _preview(plans)
        sets = ended + (_moved(rows, BACK) if rows else [])
    return [f"plan {p.id} given back: owner {o} -> {n}, {len(m)} open task(s)" for p, o, n, m in sets]


# --- views --------------------------------------------------------------------------------------------------------
def show_lines(p):
    """`plan show`: an offer that waits, and the note of the last `--mine` handoff."""
    h, to = _offer_of(p), _waits(p)
    if not h:
        return []
    out = [f"offered to {to} at {h.get('ts')}, not adopted yet" + (f"; {PROMPT}" if same_host(h) else "")] if to else []
    return out + ([f"note of the handoff at {h.get('ts')}, text from {h.get('by')}:"] + _quoted(h["note"])
                  if isinstance(h.get("note"), str) and h["note"] else [])


def board_lines(me):
    """`board`: where the plans went that `me` handed over, and its offers that wait. [] for everybody else."""
    if not orch_ident.valid(me):
        return []
    out, hosts, cut = [], None, orch_adopt.moving()
    for pid, old, new, _ts in (cut["rows"] if cut else ())[:1]:
        if me in (old, new):
            out.append(f"not finished: the move of {len(cut['rows'])} plan(s) from {old} to {new}; `ccbridge plan adopt "
                       f"{pid} --why \"finish the handover\"` by {new} ends it")
    for t in tasks.all_tasks():
        d = t.data
        if d.get("mode") != "plan" or not (d.get("handed") or d.get("handoff")) or t.status() in tasks.FINAL:
            continue
        name, owner, to = f'plan {t.id} "{_title(t, 60)}"', _owner(t), _waits(t)
        gave = any(isinstance(h, dict) and h.get("from") == me for h in d.get("handed") or ())
        if owner == me and to:
            hosts = orch_owner.pane_hosts() if hosts is None else hosts
            out.append(f"offered: {name} to {to}, " + (
                "whose pane ended without adopting it: it stays yours" if hosts.get(to, False) is False else
                f"which has not adopted it yet: still yours; {PROMPT}" if same_host(_offer_of(t)) else
                "whose pane was started again before it adopted: it stays yours, hand it over again"))
        elif gave and owner != me:
            out.append(f"handed over: {name} is {owner}'s now (since {(d.get('adopted') or {}).get('ts')})")
    return out
