# -*- coding: utf-8 -*-
"""A repo's Claude pane (1-6) does not fall asleep over its own open work: with no `ccbridge watch` of its own running,
nothing wakes it (25 Dec 2026: a watch ended in the middle of a turn that Ve began; seven tasks waited up to 78 min).

- **At a turn's end** (`unwatched`, called by `termhook`, which loads this file by its path, so nothing of ccbridge is
  imported at the top): a Stop is refused once with `REASON` when the pane owns open work and `termscan.armed` says that
  no watch runs. Never when Claude goes on because of a Stop hook (`stop_hook_active`), for StopFailure, in another kind
  of pane, in a pause or Stop all, nor in doubt: every failure, and a look that takes longer than `LOOK_S`, is "".
  What it owns comes from `<home>/term/open_work.json` {"at", "panes": {pane dir's name: {"open": [task ids],
  "asks": [question ids], "watch": the watch's arguments}}}, which the board server writes at each round of `termrestart` (`sample`, every 15 s,
  later while a round restarts panes) and which counts for `SAMPLE_MAX` seconds: work begun after the sample is not
  seen, a task closed since is (looked at again before a refusal; with the store on only at the next sample).
  A pane that owns nothing costs the read of that file; one with its watch costs one look at the processes and no token.
- **Asleep in spite of that** (`slept`, for `termrestart.check_pane`): the tasks `termwait.no_watch` names for the pane
  (ended or waiting, no watch for `NO_WATCH_S`), unless a question is open or nothing may start now. `termrestart` then
  restarts it under its own guards. Once per episode: `note` keeps in intended.json what each task waited with
  (`woken`: {task id: [events, `termwait.waiting_events`]}), and only a task that waits with none of those any more starts
  it again: an event that comes on top of one it was started for is the same episode. `termrecord.save_watch` forgets
  what no longer waits (`marked`, `still`), not in a pause, which hides what waits. A verification whose hand-in graph.json
  does not name (its list of events is limited) counts as the one the pane was started for.
Standard library only; macOS untested."""
import json
import os
import re
import select
import signal
import sys
import time

SAMPLE = "open_work.json"
SAMPLE_MAX = 90.0           # seconds a sample counts: a round every 15 s, and what a restart in it takes
LOOK_S = 0.22               # seconds the look may take in the hook, imports included
_ID = r"[A-Za-z0-9][\w.-]{0,119}"
_ARGS = re.compile(rf"(?: --(?:plan|task) {_ID})*")     # `termrecord.watch_args`, checked again: it goes into a prompt
REASON = ("You own open work and no `ccbridge watch` of this pane runs: nothing would wake you when it needs you. Run "
          "`ccbridge tick --wait 0`, handle what waits for you, start one `ccbridge watch --once%s` in the background "
          "(Bash run_in_background), then end the turn.")


def _json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


# --- in the Stop hook ----------------------------------------------------------------------------------------------
def unwatched(d, payload):
    """The reason to refuse this Stop of the pane in dir `d` with (module docstring), else "". Never raises."""
    try:
        if payload.get("hook_event_name") != "Stop" or payload.get("stop_hook_active"):
            return ""
        ids, asks, args = _sampled(d)
        return REASON % args if (ids or asks) and _look(d, ids, asks) else ""
    except Exception:  # noqa: BLE001 - in doubt the turn ends
        return ""


def _sampled(d):
    """([open task ids], [ids of its questions for Ve that wait, or whose answer it did not take], watch arguments) of the pane in dir `d`
    as last sampled; ([], [], "") when none, too old, or no 1-6."""
    pane = _json(os.path.join(d, "started.json")).get("pane")
    if type(pane) is not int or not 1 <= pane <= 6:
        return [], [], ""
    d = os.path.abspath(d)
    doc = _json(os.path.join(os.path.dirname(d), SAMPLE))
    if not -5 <= time.time() - doc["at"] <= SAMPLE_MAX:
        return [], [], ""
    mine = doc["panes"].get(os.path.basename(d)) or {}
    ids, asks = ([i for i in mine.get(k) or [] if isinstance(i, str) and re.fullmatch(_ID, i)] for k in ("open", "asks"))
    args = mine.get("watch")
    return ids, asks, args if isinstance(args, str) and _ARGS.fullmatch(args) else ""


def _package():
    """The package `ccbridge` this file is in, importable also under `python3 -I` (no folder is put on `sys.path`)."""
    if "ccbridge" not in sys.modules:
        import importlib.util
        here = os.path.dirname(os.path.abspath(__file__))
        spec = importlib.util.spec_from_file_location("ccbridge", os.path.join(here, "__init__.py"),
                                                      submodule_search_locations=[here])
        sys.modules["ccbridge"] = mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)


def _look(d, ids, asks=()):
    """`_bare(d, ids, asks)`, answered by a forked child within `LOOK_S`, else False: the child is killed then. (A timer's
    exception in this process may land in a callback that swallows it: measured, one look in 700.)"""
    r, w = os.pipe()
    pid = os.fork()
    if not pid:
        try:
            if _bare(d, ids, asks):
                os.write(w, b"1")
        except BaseException:  # noqa: BLE001 - in doubt no answer; nothing may print or return twice
            pass
        finally:
            os._exit(0)
    os.close(w)
    try:
        return bool(select.select([r], [], [], LOOK_S)[0]) and os.read(r, 1) == b"1"
    finally:
        os.close(r)
        os.kill(pid, signal.SIGKILL)               # not reaped yet: surely the child
        os.waitpid(pid, 0)


def _processes(d):
    """`termscan._processes` from Linux's /proc, the command lines only of what is under the pane in dir `d`: a quarter of
    `ps`'s time. None: another system or nothing read, `ps` answers."""
    from ccbridge import proctree, termsess
    kids, cmd, todo = {}, {}, [termsess.read_state(d).get("child_pid")]
    if not sys.platform.startswith("linux") or not isinstance(todo[0], int):
        return None
    for name in os.listdir(proctree.PROC):
        if name.isdigit():
            try:
                with open(f"{proctree.PROC}/{name}/stat", "rb") as fh:
                    ppid = int(fh.read().rpartition(b")")[2].split()[1])       # "PID (any name) STATE PPID ..."
            except (OSError, ValueError, IndexError):                          # gone meanwhile
                continue
            kids.setdefault(ppid, []).append(int(name))
    while todo:
        pid = todo.pop()
        if pid in cmd:
            continue
        try:
            with open(f"{proctree.PROC}/{pid}/cmdline", "rb") as fh:
                cmd[pid] = fh.read().rstrip(b"\0").replace(b"\0", b" ").decode("utf-8", "replace")
        except OSError:
            cmd[pid] = ""
        todo += kids.get(pid, [])
    return (kids, cmd) if kids else None


def _bare(d, ids, asks=()):
    """Is one of the tasks `ids` still open or one of the questions `asks` still waiting, nothing paused or stopped, and surely no watch under the pane? May raise."""
    _package()
    from ccbridge import config, pause, stopall, termscan
    if stopall.stopped() or pause.read()["paused"]:
        return False
    with termscan.one_table(_processes(d)):
        if termscan.armed(d) is not False:
            return False
    from ccbridge import askq_file
    if any((askq_file.read(askq_file.path_of(config.home(), q)) or {}).get("state") in (askq_file.OPEN, askq_file.ANSWERED) for q in asks):
        return True
    if not ids:
        return False
    from ccbridge import tasks                      # only before a refusal: its import costs a pane with a watch nothing
    root = config.tasks_dir()
    return tasks.on() or any(tasks.Task(root / i).data.get("status") not in tasks.FINAL for i in ids)


# --- in the board server -------------------------------------------------------------------------------------------
def _halted(cfg):
    from . import pause, stopall
    return bool(stopall.stopped() or pause.peek(cfg))


def sample(cfg):
    """Write what each running pane 1-6 owns open, for the hook. A plan alone is no work, nor a task held without a
    start: neither has an event to wait for. A question for Ve that waits, or an answer not taken, is work (`askq_wait`). A failure writes nothing: the last sample gets too old. Never raises."""
    try:
        from . import askq_wait, eureka_ids, orch_ident, ptyhost, tasks, termrecord, termsess
        who, panes = {}, {}
        for e in ({} if _halted(cfg) else termrecord.read_record()).values():
            d = termsess.pane_path(e["key"], e["pane"])
            if eureka_ids.kind(e["pane"]) == "claude" and termsess.read_state(d).get("state") == "running":
                hit = orch_ident.pane_of_dir(d)
                if hit and not orch_ident.is_unknown(hit[0]):
                    who.setdefault(hit[0], []).append(d)    # two repos of one folder name: both
        own, asks = (termrecord.open_of(who), askq_wait.waiting(who)) if who else ({}, {})
        for ident in who:
            work, found = own.get(ident, []), asks.get(ident, [])
            ids = [t.id for t in work if t.data.get("mode") != "plan" and t.status() != tasks.HELD]
            for d in who[ident] if ids or found else ():
                panes[d.name] = {"open": ids, "asks": [e["id"] for e in found],
                                 "watch": termrecord.args_of(work, askq_wait.plans_of(d, found))}
        if termsess.term_dir().is_dir():
            ptyhost.write_json(str(termsess.term_dir() / SAMPLE), {"at": time.time(), "panes": panes})
    except Exception as e:  # noqa: BLE001 - the round goes on
        print(f"termasleep: sample: {type(e).__name__}: {e}", file=sys.stderr)


def slept(d, key, pane, cfg, now):
    """{task id: [events]} the pane in dir `d` sleeps over and was not yet started again for (all it sleeps over, when
    one task's are new), else {}. Never raises: unknown is {}."""
    from . import askq_wait, termrecord, termwait
    try:
        work = next((w["events"] for w in termwait.no_watch(key, now) if w["pane"] == pane), {})
        work = {i: e for i, e in work.items() if not e[0].startswith(askq_wait.ASKED)}      # Ve has not answered: nothing to start for
        told = (termrecord.read_record().get(termrecord.rid(key, pane)) or {}).get("woken") if work else None
        if len(still(told, work)) == len(work) or termwait.open_ask(str(d))[0] or _halted(cfg):
            return {}
        return work
    except Exception as e:  # noqa: BLE001 - one pane's look
        print(f"termasleep: {type(e).__name__}: {e}", file=sys.stderr)
        return {}


def _same(a, b):
    """Are these names of `termwait._events` one event? A verification without its time is any of that node."""
    if a == b:
        return True
    a, b = str(a).split(" "), str(b).split(" ")
    return a[0] == "verify" and a[:2] == b[:2] and len(a) != len(b)


def still(told, work):
    """What of `told` (a record's `woken`) still waits in `work` ({task id: [events]} or None): the tasks with an event left."""
    left = {i: [x for x in was if any(_same(x, y) for y in (work or {}).get(i, ()))]
            for i, was in (told or {}).items() if isinstance(was, list)}
    return {i: events for i, events in left.items() if events}


def note(key, pane, work):
    """The pane was started again (or stopped for it) while it slept over `work` (`slept`): not again for that. Never
    raises."""
    from . import termrecord

    def edit(r):
        e = r.get(termrecord.rid(key, pane))
        if e is not None:
            e["woken"] = dict(e.get("woken") or {}, **work)
    try:
        if work:
            termrecord._edit(edit)
    except Exception as e:  # noqa: BLE001 - never a restart's failure
        print(f"termasleep: note: {type(e).__name__}: {e}", file=sys.stderr)


def forget(key, pane):
    """The start the pane was marked for reached nobody (the usage limit cut its first turn, `termlimit`): no mark."""
    from . import termrecord
    try:
        rid = termrecord.rid(key, pane) if type(pane) is int else None       # an owner's Eureka has no record
        if (termrecord.read_record().get(rid) or {}).get("woken"):
            termrecord._edit(lambda r: r.get(rid, {}).pop("woken", None))
    except Exception as e:  # noqa: BLE001 - one pane's look
        print(f"termasleep: forget: {type(e).__name__}: {e}", file=sys.stderr)


def marked(rec):
    """{record id: pane dir} of the entries of `rec` with a mark (`note`), {} in a pause or Stop all. May raise."""
    from . import config, termsess
    got = {k: termsess.pane_path(e["key"], e["pane"]) for k, e in rec.items() if e.get("woken")}
    return {} if got and _halted(config.load()) else got


def words(rules, hit):
    """(the first message's reason, the log's trigger, the handoff's reason) of a restart: rules, context or this one."""
    if rules:
        return "rules updated", "context" if hit else "rules", "its rules changed"
    if hit:
        return "its context reached its restart threshold", "context", "its context grew too large"
    return ("it was idle with no watch while its own work waited for it", "asleep",
            "it was idle with no watch while its own work waited for it")
