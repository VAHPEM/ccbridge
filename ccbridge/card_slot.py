# -*- coding: utf-8 -*-
"""A card's time slot (docs/design/STORE.md 2.2 "A time slot"; config `card_models`, empty by default; store on): the model of a card stops for one
job that needs more than the room beside it, and comes back by itself.

    the claim (`store_holds.claim`): the whole card, and the note that the model is owed back
    `enter`   the job's runner, before its child: stop the model, see that it has stopped
    `leave`   the same runner, once the job has its end and its result: start it, see that it answers, strike the note
    `tick`    each round of the Factory, also in a pause and after Stop all, and `recover`: the same for a note whose job is gone

- **The note decides, not the container's restart policy** (`store_slots`): it is there before the stop and until the model answers, and as long as
  it is there the card is nobody's. So whatever is killed when, the model runs or somebody still sees that it is owed.
- **One step at a time** (`step`), the same for all who bring it back. Each says in the note what it is about to do and until when nobody else does
  anything (`next`, longer than the program it runs may take): two at once start a model once, and no late stop meets a started one.
- **A model that runs is never stopped again**, also when it does not answer yet: a big one loads for minutes. One that ended is started again,
  later each time. The board says it once (`items`).
- **Two roads**: `docker` for a container by its name, `ccb-helper model` where the account may not reach Docker. Fixed argument lists, no shell.
  The container wants the restart policy `unless-stopped`: with `always` Docker starts it again when its daemon restarts under the job."""
import subprocess
import sys
import threading
import time

from . import config, corehome, holdroom, jobs, localmodel, tasks

DOCKER, HELPER = "docker", "ccb-helper"     # found on PATH
STOP_S = 60                                 # a container's time to end by itself
CALL_S = {"container": 120, "helper": 370}  # for one program; the helper gives its own 300 s and may have another caller first
GAPS = (300, 600, 1200, 2400, 3600)         # s from one start to the next; each is more than the program of `CALL_S` and a margin where it counts
MARGIN = 30
LATE_S = 900                                # not back so long after its first start: the board says it
LOOK_S = 3.0                                # between two looks of a runner
ROUND_S = 60.0                              # between two looks of a person's own program
STAY_S = 1800                               # a runner stays so long for the model; then the rounds have it
_now, _sleep = time.time, time.sleep


class NoSlot(RuntimeError):
    """The model did not make room: the job does not start."""


# --- what is asked for ----------------------------------------------------------------------------------------------------
def slots_of(names, given):
    """Those of the holds `names` with an amount in `given` that are a time slot, as `name=amount`; [] with the store off."""
    if not given or not tasks.on() or not (cards := holdroom.slots(cfg := config.load())):
        return []
    have = holdroom.table(cfg)
    return [f"{n}={given[n]}" for n in names if holdroom.slot_on(n, given.get(n), have, cards)]


def said(names, given):
    """The line for who asks for one."""
    slot = slots_of(names, given)
    return [f"hold {', '.join(slot)}: a time slot. No card has that much beside its model, so the job waits for a card that nobody uses; its model "
            "stops for this job and comes back by itself"] if slot else []


def marked(d):
    """The holds of a task (its data) as the board says them."""
    slot = {s.partition("=")[0]: f"{s} (time slot)" for s in slots_of(d.get("holds") or (), d.get("hold_amounts"))}
    return [slot.get(n, n) for n in d.get("holds") or ()]


def uncounted(cards, seen, rows, live):
    """`rows` (`resources.holders`) with the jobs on the local model that began before the config said that it can step aside; `live` gets them."""
    if not any(c["local"] for c in cards.values()):
        return rows
    has = {r["job_id"] for r in rows if r["resource"] == holdroom.MODEL}
    old = [(j, m) for j, m in seen if localmodel.is_local(m) and j.id not in has and jobs.lives_here(j, m)]
    live.update({j.id: j for j, _ in old})
    return [*rows, *({"resource": holdroom.MODEL, "job_id": j.id, "task_id": m.get("task"), "amount": 1, "away": False} for j, m in old)]


# --- the model ------------------------------------------------------------------------------------------------------------
def _road(cfg, card):
    """("container" | "helper", its name), or (None, None): the config does not name this card's model any more."""
    row = (cfg.get("card_models") or {}).get(card) or {}
    return next(((k, row[k]) for k in ("container", "helper") if k in row), (None, None))


def command(road, op, name):
    if road == "helper":
        return [HELPER, "model", op, name]
    return {"stop": [DOCKER, "stop", "-t", str(STOP_S), name], "start": [DOCKER, "start", name],
            "state": [DOCKER, "inspect", "--type", "container", "--format",
                      "{{.State.Status}}{{if .State.Health}} {{.State.Health.Status}}{{end}}", name]}[op]


def _run(cfg, card, op):
    """(did it work, what it said in one line)"""
    road, name = _road(cfg, card)
    if road is None:
        return False, f"config card_models has no model for {card}"
    try:
        p = subprocess.run(command(road, op, name), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                           encoding="utf-8", errors="replace", timeout=CALL_S[road])
    except (OSError, subprocess.SubprocessError) as e:
        return False, f"{DOCKER if road == 'container' else HELPER}: {type(e).__name__}"
    return p.returncode == 0, " ".join((p.stdout if p.returncode == 0 else p.stderr or p.stdout).split())[:200]


DOWN = {"container": {"exited", "created", "dead"}, "helper": {"inactive", "failed"}}
UP = {"container": {"running", "running healthy"}, "helper": {"active"}}


def state(cfg, card):
    """"up" | "down" | "between" (it starts, stops, loads) | "" (nobody can say)."""
    ok, word = _run(cfg, card, "state")
    road = _road(cfg, card)[0]
    return "" if not ok else "down" if word in DOWN[road] or word.partition(" ")[0] in DOWN[road] else "up" if word in UP[road] else "between"


def answers(cfg, card):
    """It runs, and as the model of `--model local` it gave an answer."""
    if state(cfg, card) != "up":
        return False
    return not cfg["card_models"][card].get("local", True) or not localmodel.why_not(cfg)


# --- before the job -------------------------------------------------------------------------------------------------------
def _writer(job):
    """What changes the note of this runner's own job (`store_slots.put`)."""
    from . import store_jobwriter
    w = store_jobwriter.RunnerWriter(job.id)
    return lambda card, note, new: w.slot(card, note["n"], new)


def enter(job, cfg, asked=lambda: False):
    """The runner, before its child: the model of each card of its slot has stopped when this returns; or a stop was `asked` for: then the job
    does not start, and `leave` brings back what stopped. NoSlot: it did not stop, or the slot is not this job's any more."""
    from . import store_slots
    for card in job.meta.get("slot") or ():
        note, put = store_slots.notes().get(card), _writer(job)
        if asked():
            return
        if note and note["job"] == job.id:
            note = put(card, note, {"step": "stopping", "next": _now() + CALL_S[_road(cfg, card)[0] or "helper"] + MARGIN})
        if not note or note["job"] != job.id:
            raise NoSlot(f"the time slot on {card} is not this job's any more: it did not start")
        why = _stopped(cfg, card)
        if why:
            put(card, note, {"next": 0, "why": why})
            raise NoSlot(f"the model of {card} did not stop for the job's time slot: {why}")
        if not put(card, note, {"step": "stopped", "next": 0}):
            raise NoSlot(f"the time slot on {card} was ended by somebody else: the job did not start")


def _stopped(cfg, card):
    """Stop it and see that it has stopped. -> "", or why not."""
    ok, text = _run(cfg, card, "stop")
    end, st = _now() + 20, state(cfg, card)
    while ok and st != "down" and _now() < end:
        _sleep(0.5)
        st = state(cfg, card)
    return "" if st == "down" else text if not ok else f"it is still there ({st or 'its state is not known'})"


# --- after it -------------------------------------------------------------------------------------------------------------
def step(cfg, card, note, put):
    """One step on the way back of a model whose job is over. `put(card, note, new)`: `store_slots.put`. -> the note then; {}: struck, the model
    answers and the card is free; None: somebody else was faster."""
    now = _now()
    wait = now < note["next"] <= now + 2 * GAPS[-1]                 # further off than any step says: the clock was set back meanwhile
    if wait and note["step"] != "starting":                         # whoever stops it is not done, or died and its program may still run
        return note
    since = {"since": note.get("since") or now}
    if note["step"] == "stopping":                                  # nobody saw the end of that stop: end it, then start
        note = put(card, note, {"next": now + CALL_S[_road(cfg, card)[0] or "helper"] + MARGIN, **since})
        if not note:
            return note
        why = _stopped(cfg, card)
        if why and answers(cfg, card):                              # it never stopped, and nothing stops it any more
            return put(card, note, None)
        return put(card, note, {"next": _now() + GAPS[0], "why": why} if why else {"step": "stopped", "next": 0, "why": ""})
    if answers(cfg, card):
        return put(card, note, None)
    if wait or (st := state(cfg, card)) in ("up", "between"):
        return note if note.get("since") else put(card, note, since)
    if not st:                                                      # Docker or the helper is away: a start would say no more
        return put(card, note, {"next": now + MARGIN, "why": "its state is not known", **since})
    tries = note["tries"] + 1
    note = put(card, note, {"step": "starting", "tries": tries, "next": now + max(GAPS[min(tries, len(GAPS)) - 1], CALL_S[_road(cfg, card)[0]] + MARGIN), **since})
    if not note:
        return note
    ok, text = _run(cfg, card, "start")
    return note if ok else put(card, note, {"why": text or "the start failed"})


def leave(job, cfg):
    """The runner, when the job has its end: stays until the model answers, at most `STAY_S`; the rounds go on from there. Never raises."""
    from . import store_slots
    cards, end = set(job.meta.get("slot") or ()), _now() + STAY_S
    while cards and _now() < end:
        try:
            put, noted = _writer(job), store_slots.notes()
            for card in sorted(cards):
                note = noted.get(card)
                if not note or note["job"] != job.id or step(cfg, card, note, put) == {}:
                    cards.discard(card)
        except Exception:  # noqa: BLE001 - the note stays, and the store may answer again
            pass
        if cards:
            _sleep(LOOK_S)


def _sees(note):
    """Can this process read the processes of the job's person? No other account can, and the core has one of its own."""
    from . import orch_ident
    return not corehome.is_core() and orch_ident.person() == note["person"]


def judged(note):
    """Is the job of the note over? True; False: it lives, or another machine has to say; None: that cannot be told here, which counts as alive."""
    from . import jobkill, proctree, store, store_holds, store_slots
    if note["host"] != store.host():
        return False
    if store_slots.restarted(note):
        return True
    job = jobs.Job(config.jobs_dir() / note["job"])
    row, meta = next((r for r in store_holds.rows() if r["job_id"] == job.id), None), job.meta
    if row and (row["away"] or jobs.lives_here(job, meta)):
        return False
    if not _sees(note):                                             # a process that a killed runner left would look like none
        return None if meta.get("status", "lost") in (*jobs.ACTIVE, "queued", "lost") else True
    tag = meta.get("kill_tag")
    if not tag:
        return True
    table = proctree.ps_table()
    if table is None or isinstance(table, proctree.Tagless):        # the next round looks again
        return None
    return not jobkill.snapshot_tree(None, tag, table)


def over(note):
    """The job of the note is surely gone: no row holds for it with a live runner, and none of its processes is left on this machine."""
    return judged(note) is True


def tick(cfg):
    """One step for each note whose job is gone. -> lines. Never raises."""
    out = []
    if not cfg.get("card_models") or not tasks.on():
        return out
    from . import store_slots
    try:
        noted = store_slots.notes()
    except Exception as e:  # noqa: BLE001 - a round goes on
        return [f"time slot: the notes cannot be read: {e}"]
    for card, note in sorted(noted.items()):
        try:
            if over(note) and step(cfg, card, note, lambda c, n, new: store_slots.move(c, n["job"], n["n"], new)) == {}:
                out.append(f"time slot: the model of {card} is back, the card is free")
        except Exception as e:  # noqa: BLE001
            out.append(f"time slot: the model of {card} is still owed: {e}")
    return out


def wait(cfg):
    """After a restart of the machine: the one pass stays until every model that is owed is back, at most `STAY_S`."""
    from . import store_slots
    out, end = tick(cfg), _now() + STAY_S
    while cfg.get("card_models") and tasks.on() and _now() < end:
        try:
            if not any(over(n) for n in store_slots.notes().values()):
                break
        except Exception:  # noqa: BLE001 - the store starts too
            pass
        _sleep(LOOK_S)
        out += [ln for ln in tick(cfg) if ln not in out]
    return out


def start_loop(done):
    """The rounds of a person's own program (`person_runner`), until `done` is set: the core cannot see what a killed runner of theirs left."""
    def run():
        said = []
        while not done.wait(ROUND_S):
            try:
                lines = tick(config.load())
            except Exception as e:  # noqa: BLE001 - the loop goes on
                lines = [f"time slot: {type(e).__name__}: {e}"]
            for ln in lines:
                if ln not in said:
                    print(ln, file=sys.stderr, flush=True)
            said = lines
    threading.Thread(target=run, name="card_slot", daemon=True).start()


def items(cfg):
    """For the board's NEEDS YOU, once for each slot: a model that is not back in time, or whose job nobody here can judge."""
    if not cfg.get("card_models") or not tasks.on():
        return []
    from . import store_slots
    out = []
    for card, note in sorted(store_slots.notes().items()):
        sig = f"cardslot:{card}:{note['job']}"
        if note.get("since") and (note.get("why") or note["tries"] > 1 or _now() - note["since"] > LATE_S):
            line = (f"the model of {card} has not come back after a time slot{': ' + note['why'] if note.get('why') else ''}. ccbridge goes on trying; the card "
                    "stays closed until the model answers")
        elif not note.get("since") and not _sees(note) and judged(note) is None:
            sig += ":unseen"
            line = (f"the model of {card} waits: a job of {note['person']} was cut off in its time slot, and only {note['person']}'s own ccbridge can see whether a "
                    "process of it still runs. The card stays closed until that ccbridge has looked, or the machine was restarted")
        else:
            continue
        out.append({"id": f"cardslot:{card}", "kind": "recover", "task": note.get("task"), "status": "recover", "attention": line, "waits_for_finish": False,
                    "signals": [sig], "lines": {sig: line}})
    return out
