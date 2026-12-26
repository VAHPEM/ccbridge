# -*- coding: utf-8 -*-
"""Terminal: which Claude panes wait for Ve's answer (the repo list's marker, the pane header, the tab title, and
`termnotify`'s macOS notification).

A pane waits when its `activity.json` (written by `termhook`) has an `ask`: "question" (an AskUserQuestion dialog
is open), "permission" (a permission prompt), "elicitation" (an MCP input dialog) or "asked" (the turn ended with
a question to Ve in its last paragraph), its host still runs (`alive`: `state.json` alone outlives a reboot), and Ve
has not answered since (`ANSWERS`: which keys in `input.json`, newer than `ask_at`, end which kind; moving the
selection or typing answers nothing, and an open question ends only by its hooks). Panes started before these hooks
have no `ask`: they show nothing. Reads a few small files per pane, never Claude's text; one `ps` a minute for a pane
that waits (none with `ps=False`: runs.json starts no process).

`no_watch`: the Claude panes (1-6) whose own task has ended or waits for them (`waiting_work`: the board's own list of what
waits for an orchestrator) while no `ccbridge watch` of theirs runs, for more than `NO_WATCH_S`: nothing wakes such a
pane. Since when: `termrecord.save_watch`'s samples (intended.json `unwatched`, every 2 min in the board server), or
later: the pane's start, the last line its watch printed (`watch_cursor`). Standard library only."""
import json
import os
import re
import sys
import time

from . import config, eureka_ids, proctree, ptyhost, termsess, watch_round

ANSWERS = {"question": (), "permission": ("sent", "esc", "digit"), "elicitation": ("sent", "esc"), "asked": ("sent",)}
EUREKA_OWN = ("question", "asked")      # a Eureka pane's kinds that are its orchestrator's (`req ask`), never Ve's
VERIFIED = 60.0                 # seconds a host's checked identity (pid + start time) is trusted while the pid lives
NO_WATCH_S = 300.0              # seconds a pane's ended or waiting task may go unwatched before it is said
_rec = {}                       # {(inode, size, mtime) of intended.json: its content}: the page's poll opens no file
_ids = {}                       # (pid, host_start) -> (same process?, when checked)


def _json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def _time(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def alive(st, ps=True):
    """Does the host that state.json `st` names still run: the same pid, started at `host_start`? `ps` false: the pid
    and the last check only (no process started)."""
    pid, start = st.get("host_pid"), st.get("host_start")
    if st.get("state") != "running" or not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1:
        return False
    try:
        proctree.probe(pid)
    except (OSError, OverflowError):                  # gone, or another user's process
        _ids.pop((pid, start), None)
        return False
    if not isinstance(start, str) or not start:
        return True
    same, when = _ids.get((pid, start), (True, 0.0))
    if ps and not 0 <= time.time() - when < VERIFIED:
        info = ptyhost.proc_info(pid)
        if info is not None:                          # None: ps failed, unknown: the pid lives
            same = info[0] == start
            if len(_ids) > 256:
                _ids.clear()
            _ids[(pid, start)] = (same, time.time())
    return same


def open_ask(d):
    """(kind, at) of the answer pane dir `d` last waited for and did not get, whether or not its host runs; else
    (None, None)."""
    act = _json(os.path.join(d, "activity.json"))
    kind, at = act.get("ask"), _time(act.get("ask_at"))
    if not isinstance(kind, str) or kind not in ANSWERS or at is None:
        return None, None
    typed = _json(os.path.join(d, "input.json"))
    if any((_time(typed.get(k)) or 0) > at for k in ANSWERS[kind]):
        return None, None
    return kind, at


def pane_ask(d, ps=True):
    """The kind of answer pane dir `d` waits for, with the time it began: (kind, at) or (None, None)."""
    kind, at = open_ask(d)
    if kind is None or not alive(_json(os.path.join(d, "state.json")), ps):
        return None, None
    return kind, at


def for_ve(pane, kind):
    """Does `kind` of pane id `pane` wait for Ve? A Eureka's question goes to its orchestrator; a permission / trust /
    MCP prompt of any pane is his (only he can answer it)."""
    return kind not in EUREKA_OWN or eureka_ids.kind(pane) != "eureka"


def repo_count():
    """How many repos wait for Ve (runs.json `terminal_waiting`: the tab title); starts no process, never raises."""
    return len(all_waiting(ps=False))


def all_waiting(names=False, ps=True):
    """{repo key: [{"pane": N, "kind": K, "at": T}, ...] (by pane)} of every pane that waits for Ve (`for_ve`:
    not a Eureka's question); N: an int, or a per-owner Eureka's "e:<owner>" (after the ints). `names`: + "name", the
    repo folder's name, for `termnotify`. Never raises."""
    out = {}
    try:
        subs = sorted(os.scandir(termsess.term_dir()), key=lambda e: e.name)
    except (OSError, termsess.TermError):
        return out
    for e in subs:
        try:
            if not e.is_dir():
                continue
        except OSError:
            continue
        rec = _json(os.path.join(e.path, "started.json"))
        key, pane = rec.get("key"), rec.get("pane")
        if not isinstance(key, str) or not (type(pane) is int or eureka_ids.is_owned(pane)):
            continue
        kind, at = pane_ask(e.path, ps)
        if kind and for_ve(pane, kind):
            w = {"pane": pane, "kind": kind, "at": at}
            if names:
                w["name"] = os.path.basename(str(rec.get("repo") or "").rstrip("/")) or key
            out.setdefault(key, []).append(w)
    for v in out.values():
        v.sort(key=lambda w: (type(w["pane"]) is not int, w["pane"]))
    return out


def waiting_work(dirs):
    """{pane dir: [task ids]} of `waiting_events`. May raise."""
    return {d: list(work) for d, work in waiting_events(dirs).items()}


def _handed_in(root, run, needs):
    """{problem: when its last candidate came} of `run` (its graph.json under `root`), read for a verification only."""
    from . import webread
    if not any(n["kind"] == "verify" for n in needs):
        return {}
    return {n["id"]: n.get("handed_in") for n in webread.problems(webread.read_graph(f"{root}/{run}/graph.json"))}


def _events(needs, jid, status, came):
    """[what a task waits for its orchestrator with] from its `needs` (runs.json), [] when nothing: each a name that stays
    the same while that event waits, and that a later event of the task does not have. A question and a proposal have a
    number of their own; a verification is told apart by when it was handed in (`came`: the task's next job may run while it
    waits), left out when unknown (`termasleep.still`); a finish and a job's end by the job `jid` they came with."""
    out = set()
    for n in needs:
        if n["who"] != "orchestrator" or n["kind"] == "audit_followup":
            continue
        kind, node = n["kind"], n.get("node") or ""
        asked = re.match(r"question #(\d+):", n.get("text") or "") if kind == "question" else None
        what = (asked[1],) if asked else (node,) if kind == "proposal" else \
            (node, came.get(node)) if kind == "verify" else \
            (node, jid, status if kind == "job_ended" else "")
        out.add(" ".join(str(x) for x in (kind, *what) if x))
    return sorted(out)


def waiting_events(dirs):
    """{pane dir: {task id: [events (`_events`)]}} of the panes in `dirs` that own (`orch_aware.owner_of`) a task that has
    ended or waits for its orchestrator, as the board lists them (runs.json `needs`; not what waits for Ve, a plan, a held
    follow-up, or a task in a merge queue). Panes of two repos with one folder name have one identity: each gets its
    tasks. May raise."""
    from . import boardfacts, orch_aware, orch_ident, tasks
    who = {}
    for d in dirs:
        hit = orch_ident.pane_of_dir(d)
        if hit and not orch_ident.is_unknown(hit[0]):
            who.setdefault(hit[0], []).append(d)
    if not who:
        return {}
    if tasks.on():
        with watch_round.one():         # one look at the jobs for all of them
            return _waiting_stored(who)
    facts, root, out = boardfacts.Facts(), boardfacts.board_root(), {}
    needs = {}
    for n in facts.doc["needs"]:
        needs.setdefault(n["run"], []).append(n)
    for tid, run in facts.of_task.items():
        mine = needs.get(run["id"], ())
        got = _events(mine, (run.get("job") or {}).get("id"), run.get("status"), _handed_in(root, run["id"], mine))
        if not got or run["kind"] == "plan" or tid in facts.batch or tid in facts.queue:
            continue
        for d in who.get(orch_aware.owner_of(tasks.Task(config.tasks_dir() / tid)), ()):
            out.setdefault(d, {})[tid] = got
    return {d: dict(sorted(work.items())) for d, work in out.items()}


def _waiting_stored(who):
    """`waiting_events` with the store on, {identity: [pane dirs]}: the same rule over the open tasks' rows. The board's own list
    reads files until its step of the store (docs/design/STORE.md 5, step 4)."""
    from . import boardfacts, jobfind, mergeq, orch_aware, pause, repoid_now, store_names, webparts, webread, webruns
    held, queued, renames, root, out = None, set(), repoid_now.rows(), boardfacts.board_root(), {}
    for _name, st in mergeq.states():
        batch, queue = boardfacts.queues(st)
        queued |= {*batch, *queue}
    for tid, d in store_names.open_docs().items():
        dirs = who.get(orch_aware.owner_of(webruns._T(tid, d))) if tid not in queued else None
        rec = webparts._record(d, tid, root, renames) if dirs else None
        if rec is None or rec["run"] is None:
            continue
        meta, jst = jobfind.state(rec["jid"]) if rec["jid"] else (None, None)
        run = dict(rec["run"], status=webparts.task_status(rec["d"], jst))
        held = held or pause.board_view()
        needs = webruns.needs_of(run, webread.read_graph(f"{root}/{run['id']}/graph.json"), dict(rec, meta=meta, jst=jst), held)
        got = _events(needs, rec["jid"], run["status"], _handed_in(root, run["id"], needs))
        for dir_ in dirs if got else ():
            out.setdefault(dir_, {})[tid] = got
    return {d: dict(sorted(work.items())) for d, work in out.items()}


def _record():
    """`termrecord.read_record()`, read again only when the file changed (each write is a new file)."""
    from . import termrecord
    try:
        st = os.stat(termrecord.record_path())
    except OSError:
        return {}
    sig = (str(termrecord.record_path()), st.st_ino, st.st_size, st.st_mtime_ns)
    got = _rec.get(sig)
    if got is None:
        got = termrecord.read_record()
        _rec.clear()
        _rec[sig] = got
    return got


def no_watch(key=None, now=None):
    """[{"key", "pane", "repo", "since", "tasks", "events" (`waiting_events`)}] of the panes (of the repo `key`
    only) that own ended or waiting work with no watch armed for more than `NO_WATCH_S`. Looks again now (`ps`, the board's list) at those the samples name only.
    Never raises: unknown says nothing."""
    from . import orch_ident, termscan, watch_cursor
    now, found = time.time() if now is None else now, {}
    try:
        for e in _record().values():
            since = _time(e.get("unwatched"))
            if since is None or key not in (None, e["key"]) or eureka_ids.kind(e["pane"]) != "claude":
                continue
            d = termsess.pane_path(e["key"], e["pane"])
            hit = orch_ident.pane_of_dir(d)
            since = max(since, _time(e.get("at")) or 0, watch_cursor.printed_at(hit[0]) if hit else 0)
            if now - since > NO_WATCH_S and alive(_json(os.path.join(d, "state.json"))) and termscan.armed(d) is False:
                found[d] = {"key": e["key"], "pane": e["pane"], "repo": e["repo"], "since": since}
        work = waiting_events(list(found)) if found else {}
    except Exception as e:  # noqa: BLE001 - one line of a view: never the board's or the poll's failure
        print(f"termwait: no_watch: {type(e).__name__}: {e}", file=sys.stderr)
        return []
    return [dict(w, tasks=list(work[d]), events=work[d]) for d, w in found.items() if work.get(d)]


def no_watch_lines(now=None):
    """`ccbridge board`: one line per such pane."""
    from . import orch_board, orch_ident
    now = time.time() if now is None else now
    return [f"{orch_ident.pane_name(os.path.basename(w['repo']), w['pane'])}: no watch armed for {int((now - w['since']) // 60)} min; ended or "
            "waiting: " + ", ".join(orch_board.named(t) for t in w["tasks"][:3])
            + (f" and {len(w['tasks']) - 3} more" if len(w["tasks"]) > 3 else "") for w in no_watch(now=now)]
