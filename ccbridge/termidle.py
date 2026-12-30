# -*- coding: utf-8 -*-
"""Terminal: a repo that has gone **quiet** (done, waiting for Ve, or stopped with open work): one macOS
notification per episode, and each repo's state for the Terminal tab's poll (`termpoll`: `states()`), and what **runs**
per repo (`running()`).

- **Running**: counts only: `turns` (panes whose turn runs), `background` (panes with a subagent / background command,
  no turn), `jobs` (running), `queued` (tasks), `reqs` (working). Also for a repo without a pane: the counts are kept
  by folder identity and matched to the repo list when asked. A pane that is unknown (a failed `ps`) counts as
  nothing, so do the REQs when they cannot be read. A job's liveness is the quiet check's own (`jobs.Job.status`: a
  reused pid is not the job), asked once per look.

- **Quiet**: for `QUIET_FOR` s on end the repo has a running Claude pane (1-6, any Eureka), each of them ended its turn
  or has a dialog open for Ve (`_dialog`; a permission he gave, whose turn goes on, is activity), in both cases with no
  subagent and no background command (`termrestart`'s own checks: its `_turn` and `_background`; what Ve typed or left
  unsent is no activity), no task of the repo has a running or queued job, no task-less job runs in its folder, and
  none of its REQs is `working`. A pane without a hook record, or
  a process list that could not be read, is unknown: not quiet.
- **Kind**: "waiting" with an open task (plans are none: `tasks.open_tasks_on`), an open REQ (`eureka_store.OPEN`) or
  an unanswered question of a pane ("done" would be wrong then), else "done". Only a question (`asks`) waits for Ve;
  open tasks and REQs wait for the orchestrator, so `words` then says it has not continued and what Ve can do.
- **Episode**: a repo is *armed* by activity seen (something runs, or a turn / a job started since the last round);
  its next quiet spell posts one notification and disarms it. So a pane that restarts, a failed `ps`, or a repo first
  seen quiet (the board server's start, a pane just opened) posts nothing. The turn a session begins with when ccbridge
  restarted it (`own_turn`, `_own`: catch up, arm the watch again) does not arm, unless it left something running or
  changed a task, a job or a REQ. Config `term_notify` or `term_notify_idle`
  false: disarmed, the states go on. At most one per repo per `termnotify.PER_REPO` s (held back, not lost).
- **Repo identity** is its folder's (st_dev, st_ino): a rename keeps the episode, a folder that is gone has none. A repo
  without a running pane for `FORGET` s was stopped, not restarted or renamed: its episode is over, said or not. One
  whose folder is away (a disk unmounted) while a pane still names it is kept.
- **Clocks**: durations are monotonic (a wall clock set forward ends no wait); a turn is new when its time was not seen
  before, whatever the clock says (only the first look compares it with the board server's start); `since` is wall time,
  for the page.

`termnotify`'s thread calls `Watcher.round()` every few seconds; it works every `EVERY` s: the task and job files are
read once per look (`webread`'s cache: unchanged ones are only `stat`ed), and a pane whose background is clear is not
asked again (`ps`) until its hook record changes (only a turn starts background work). The text is built ONLY from the
folder's name, the kind and counts, never from Claude's output. State in memory only. Standard library only."""
import os
import shlex
import sys
import time

from . import (config, eureka_ids, eureka_store, jobfind, jobs, repoid_now, tasks, termagents, termlimit, termnotify, termrestart,
               termsess, termsilent, termwait, webread, webruns)

QUIET_FOR = 120.0               # seconds without any activity before a repo counts as quiet
EVERY = 15.0                    # seconds between two looks
STUCK_AFTER = 300.0             # s a pane sits idle after a turn an API error cut before it is an attention item
FORGET = 120.0                  # a repo without a running pane for this long is forgotten (a restart, a rename: not)
WAIT_KEYS = termwait.ANSWERS["permission"]
ACTIVE, UNKNOWN, QUIET = "active", "unknown", "quiet"
COUNTS = ("turns", "background", "jobs", "queued", "reqs")
_states = {}                    # what `states()` answers: replaced whole by each look
_running = {}                   # folder identity -> {a COUNTS key: n > 0, ...}: replaced whole by each look


def states():
    """{repo key: None | {"kind": "done"|"waiting", "since": unix time, "open_tasks": n, "open_reqs": n,
    "asks": a question for Ve is open}} of the repos with a running Claude pane, as of the last look ({} without the
    board server's loop). A page from before `asks` reads `kind` and `open_tasks` only."""
    return dict(_states)


def running(listing):
    """{repo key: {every COUNTS key: n}} of the repos of `listing` ([{"key", "path"}]) where something runs or waits in
    the queue, as of the last look; starts no process."""
    now, out = _running, {}
    for r in listing if now else ():
        c = now.get(identity(r.get("path")))
        if c:
            out[r["key"]] = {k: c.get(k, 0) for k in COUNTS}
    return out


def quiet_count():
    """How many repos are quiet and have no question open (those count in `terminal_waiting`): runs.json
    `terminal_quiet`, the tab title; starts no process, never raises."""
    quiet = {key for key, st in states().items() if st}
    return len(quiet - set(termwait.all_waiting(ps=False))) if quiet else 0


def words(kind, open_tasks, open_reqs=0, asks=False):
    """What a quiet repo's state means for Ve: the notification's words, and the page's (`term_base.js` quietText)."""
    if kind == "done":
        return "done, nothing left running"
    counts = ((int(open_tasks), "task"), (int(open_reqs), "request"))
    what = ", ".join((["a question is open"] if asks else []) +
                     [f"{n} open {w}{'' if n == 1 else 's'}" for n, w in counts if n])
    if asks:
        return f"waiting for you ({what}, nothing running)"
    return ("nothing runs and the orchestrator has not continued" + (f" ({what})" if what else "") +
            ': type "tiếp tục" in its pane')


def text(name, kind, open_tasks, open_reqs=0, asks=False):
    return f"{termnotify.clean(name)}: {words(kind, open_tasks, open_reqs, asks)}"


def identity(path):
    """(st_dev, st_ino) of the folder `path`, None when it is gone."""
    try:
        st = os.stat(path)
    except (OSError, TypeError, ValueError):
        return None
    return st.st_dev, st.st_ino


def running_panes():
    """[(pane dir, started.json)] of every Claude pane (1-7, a per-owner Eureka) whose host runs."""
    out = []
    for e in sorted(os.scandir(termsess.term_dir()), key=lambda e: e.name):
        rec = termwait._json(os.path.join(e.path, "started.json"))
        key, repo, pane = rec.get("key"), rec.get("repo"), rec.get("pane")
        known = type(pane) is int and 1 <= pane <= termsess.EUREKA_PANE or eureka_ids.is_owned(pane)
        if known and isinstance(key, str) and isinstance(repo, str) and termwait.alive(termsess.read_state(e.path)):
            out.append((e.path, rec))
    return out


def stuck(now=None):
    """Attention items of live panes (1-7, an owner's Eureka) whose last turn an API error cut (activity.json `failed`,
    `termhook`) and that have sat idle, no newer prompt, for STUCK_AFTER s (cut by the usage limit: at once): one per
    (pane, failed turn), signal `pane:stuck:...`. Nothing here restarts or types: the item names the next step
    (`_next`). The text holds the folder's name / path (printable), never the error text (the pane can write its own
    dir). `ps` only for such a pane; no term dir: none (none made). Then the panes that never began (`termsilent.items`)."""
    now, out = time.time() if now is None else now, []
    if not (config.home() / "term").is_dir():
        return out
    for e in sorted(os.scandir(termsess.term_dir()), key=lambda e: e.name):
        act = termwait._json(os.path.join(e.path, "activity.json"))
        at, turn = termwait._time(act.get("failed")), termwait._time(act.get("turn"))
        if at is None or not 0 < at < 4e9 or act.get("state") != "idle" or (turn or 0) > at:
            continue                                      # 0 < at < 4e9: NaN / inf / absurd (the pane's own file)
        rec = termwait._json(os.path.join(e.path, "started.json"))
        key, repo, pane = rec.get("key"), rec.get("repo"), rec.get("pane")
        if not (isinstance(key, str) and isinstance(repo, str) and repo.isprintable()
                and (type(pane) is int and 1 <= pane <= termsess.EUREKA_PANE or eureka_ids.is_owned(pane))
                and termwait.alive(termsess.read_state(e.path))):
            continue
        limited = termlimit.failed_at(e.path, act) is not None
        if not limited and now - at < STUCK_AFTER:
            continue
        name = f"Eureka of {eureka_ids.owner_of_pid(pane)} in" if eureka_ids.is_owned(pane) else f"pane {pane} of"
        by = "cut by the usage limit" if limited else "cut by an API error"
        sig = f"pane:stuck:{key}:{pane}:{at:.3f}"
        line = (f"{name} {os.path.basename(repo.rstrip('/'))}: last turn {by} at "
                f"{time.strftime('%H:%M', time.localtime(at))}, idle since; {_next(e.path, repo, pane, act, at, limited)}")
        out.append({"id": f"pane:{key}:{pane}", "kind": "pane", "status": "stuck", "repo": repo, "attention": line,
                    "waits_for_finish": False, "signals": [sig], "lines": {sig: line}})
    return out + termsilent.items(now)


def _next(d, repo, pane, act, at, limited):
    """What comes next for the pane in `d` whose turn was cut at `at`: a step the reader can follow, and for a pane at the
    usage limit whether it waits for usage and what of its own keeps ccbridge from starting it (`termlimit`)."""
    step = "Stop, then Start, in the Terminal tab"
    if pane == termsess.EUREKA_PANE or eureka_ids.is_owned(pane):
        owner = f" --owner {shlex.quote(eureka_ids.owner_of_pid(pane))}" if eureka_ids.is_owned(pane) else ""
        step = f"`ccbridge eureka restart --repo {shlex.quote(repo)}{owner}`"
    elif not limited:
        step = f"Ve types into it, or {step} (ccbridge never types)"
    if not limited:
        return f"next: {step}"
    cfg, doc = config.load(), termlimit.read()
    back = termlimit.is_back(doc, d, at)
    out = "usage is back" if back else termlimit.WAITS
    if not cfg["pane_auto_restart"]:
        return f"{out}; ccbridge does not start it again (pane_auto_restart is off); next, with usage: {step}"
    if termlimit.spent(doc, d, at):
        return f"{out}; it was started again once already; next, with usage: {step}"
    if not back and not cfg["pane_usage_probe"]:
        out += " (no probe asks for it: pane_usage_probe is off)"
    why = termrestart.busy(d) or ("a question for Ve is open" if termwait.open_ask(str(d))[0] else "")
    if why:
        out += f"; its start waits: {why}" + (" (never killed: it may be work)" if why == "background command running" else "")
    return f"{out}; ccbridge then starts it again by itself; to do it by hand, with usage: {step}"


def _own(rec, act):
    """Is the last turn of the pane (its started.json, activity.json) the one ccbridge's own first message began?"""
    return rec.get("own_turn") is True and act.get("turn") is not None and act["turn"] == act.get("first")


def _dialog(d, act):
    """Does the pane in `d` wait for an answer of Ve's: a question `termwait` knows, or a prompt that names no kind
    (`agent_needs_input`: `wait_at`), until he types a key that answers one?"""
    if termwait.pane_ask(d)[0] is not None:
        return True
    at = termwait._time(act.get("wait_at"))
    if act.get("state") != "waiting" or at is None:
        return False
    typed = termwait._json(os.path.join(d, "input.json"))
    return not any((termwait._time(typed.get(k)) or 0) > at for k in WAIT_KEYS)


class Work:
    """The tasks, jobs and REQs of one look, read once: {repo identity: ...}; a repo renamed since is found under its
    folder of today (`webruns.repo_now`)."""

    def __init__(self):
        self.ids, self.tasks, self.jobs, self.reqs, self.live = {}, {}, {}, {}, {}
        renames, root = repoid_now.rows(), config.tasks_dir()
        on = tasks.on()             # no answer raises: whoever makes this look then knows nothing, which is never "quiet"
        for d in [t.data for t in tasks.all_tasks()] if on else [webread.read_json(str(root / name / "task.json"))
                                                                for name in (os.listdir(root) if root.is_dir() else ())]:
            if d:
                self.tasks.setdefault(self._id(webruns.repo_now(d, renames).get("repo")), []).append(d)
        root = config.jobs_dir()
        for name, m in [(j.id, m) for j, m in jobs.recorded_live()] if on else [
                (name, webread.read_json(str(root / name / "meta.json"))) for name in (os.listdir(root) if root.is_dir() else ())]:
            if m and not m.get("task"):
                for top in self._above(m.get("cwd")):
                    self.jobs.setdefault(top, []).append((name, m.get("status")))
        self.no_reqs = None                            # why the REQs could not be read: `of` is unknown then
        try:
            if eureka_store.here():
                for r in eureka_store.all_reqs(dirs_only=True):
                    self.reqs.setdefault(self._id(webruns.repo_now(r, renames).get("repo")), []).append(r)
        except Exception as e:  # noqa: BLE001 - the tasks' and jobs' counts go on
            self.no_reqs, self.reqs = f"REQs unreadable: {type(e).__name__}: {e}", {}
            print(f"termidle: {self.no_reqs}", file=sys.stderr)

    def _id(self, path):
        if not isinstance(path, str) or not path:
            return None
        if path not in self.ids:
            self.ids[path] = identity(path)
        return self.ids[path]

    def _above(self, cwd):
        """The identities of `cwd` and the folders above it (a job without a task may run in a repo's subfolder)."""
        out = set()
        while isinstance(cwd, str) and os.path.isabs(cwd):
            out.add(self._id(cwd))
            if os.path.dirname(cwd) == cwd:
                break
            cwd = os.path.dirname(cwd)
        return out - {None}

    def _runs(self, jid, status):
        """Does the job `jid`, recorded as `status`, still run? Asked once per look (it may cost a `ps`)."""
        if status not in jobs.ACTIVE:
            return False
        if jid not in self.live:
            self.live[jid] = jobs.Job(config.jobs_dir() / jid).status() in jobs.ACTIVE
        return self.live[jid]

    def _last_runs(self, js):
        meta, status = jobfind.state(js[-1]) if js else (None, None)
        return meta is not None and self._runs(js[-1], status)

    def repos(self):
        """The identities of every folder a task, a task-less job or a REQ names."""
        return (set(self.tasks) | set(self.jobs) | set(self.reqs)) - {None}

    def counts(self, who):
        """{"jobs": running, "queued": tasks, "reqs": working} of the repo `who`."""
        n = sum(self._runs(jid, status) for jid, status in self.jobs.get(who, ()))
        queued = 0
        for d in self.tasks.get(who, ()):
            if d.get("mode") == "plan" or d.get("status") in webruns.FINAL:
                continue
            if d.get("status") == "queued":
                queued += 1
                continue
            js = [j for j in d.get("jobs") or [] if isinstance(j, str)]
            n += self._last_runs(js)
        return {"jobs": n, "queued": queued, "reqs": sum(r.get("state") == "working" for r in self.reqs.get(who, ()))}

    def of(self, who):
        """(does something run or wait in the queue?, open tasks, open REQs, {ids of every job}, {(id, status) of every
        task and REQ}) of the repo `who`. Raises when the REQs could not be read: unknown, never quiet."""
        if self.no_reqs:
            raise OSError(self.no_reqs)
        reqs = [(str(r.get("id")), str(r.get("state"))) for r in self.reqs.get(who, ())]
        busy, n, ids, marks = any(st == "working" for _, st in reqs), 0, set(), set(reqs)
        for jid, status in self.jobs.get(who, ()):
            ids.add(jid)
            busy = busy or self._runs(jid, status)
        for d in self.tasks.get(who, ()):
            js = [j for j in d.get("jobs") or [] if isinstance(j, str)]
            ids.update(js)
            marks.add((str(d.get("id")), str(d.get("status"))))
            if d.get("mode") == "plan" or d.get("status") in webruns.FINAL:
                continue
            n += 1
            busy = busy or d.get("status") == "queued" or self._last_runs(js)
        return busy, n, sum(st in eureka_store.OPEN for _, st in reqs), ids, marks


class _Repo:
    def __init__(self):
        self.armed, self.since, self.sent = False, None, float("-inf")   # since: (monotonic, wall) of the quiet's start
        self.jobs, self.marks, self.own = None, None, False     # as of the last look at the work; an own turn since?
        self.paths, self.seen = set(), 0.0                      # the folder's names in its panes' started.json
        self.live = {}                                          # the last look's {"turns": n, "background": n}


class Watcher:
    def __init__(self, run=None, clock=time.time, mono=time.monotonic, panes=running_panes, work=Work):
        self.run, self.clock, self.mono, self.panes, self.work = run or termnotify.osascript, clock, mono, panes, work
        self.started, self.next = clock(), float("-inf")
        self.repos, self.clear = {}, {}    # identity -> _Repo; pane dir -> the hook record its background was clear at
        self.turns = None                  # {(pane, turn's time): when last seen}; no repo key: a rename changes it

    def _new_turns(self, live, now):
        """{(pane, turn)} of `live` [(dir, started.json, activity.json, repo identity)] not seen before. A turn of a pane
        whose folder is away stays new until the folder is back."""
        turns = {(rec["pane"], act["turn"]): who for _, rec, act, who in live if termwait._time(act.get("turn")) is not None}
        if self.turns is None:             # first look: what began before the board server did is old
            wall = self.clock()
            self.turns = {t: now for t in turns if not self.started < t[1] <= wall}
        new = set(turns) - set(self.turns)
        self.turns.update((t, now) for t, who in turns.items() if who is not None or t not in new)
        self.turns = {t: at for t, at in self.turns.items() if now - at < FORGET}
        return new

    def _pane(self, d, act):
        """(ACTIVE | UNKNOWN | QUIET, does it wait for an answer?) of the running pane dir `d`."""
        if not act:
            return UNKNOWN, False
        asks = _dialog(d, act)
        # a dialog excuses only the turn that shows it, not what runs beside it
        agents = termagents.running(d, act)
        if agents or not asks and termrestart._turn(dict(act, agents=[]), d):
            return ACTIVE, asks
        mark = (termsess.read_state(d).get("host_start"), act.get("at"), act.get("event"))
        if self.clear.get(d) != mark:
            why = termrestart._background(d)
            if why:
                return (UNKNOWN if why == "process list unavailable" else ACTIVE), asks
            self.clear[d] = mark
        return QUIET, asks

    def _look(self, r, who, panes, work):
        """(ACTIVE | UNKNOWN | QUIET, does that arm the repo?, did a job start since the last look?, open tasks, open
        REQs, a question open?) of the repo `who`; `panes`: [(dir, started.json, activity.json)]."""
        got = [(self._pane(d, act), rec, act) for d, rec, act in panes]
        mine = [termwait.for_ve(rec["pane"], termwait.open_ask(d)[0]) for d, rec, _ in panes]  # not a Eureka's ask
        active = [(rec, act) for (st, _), rec, act in got if st == ACTIVE]
        turns = sum(st == ACTIVE and not asks and act.get("state") != "idle" for (st, asks), _, act in got)
        r.live = {"turns": turns, "background": len(active) - turns}
        if active:
            arms = any(act.get("agents") or act.get("state") == "idle" or not _own(rec, act) for rec, act in active)
            return ACTIVE, arms, False, 0, 0, False
        if any(g[0][0] == UNKNOWN for g in got):
            return UNKNOWN, False, False, 0, 0, False
        busy, n, reqs, ids, marks = work().of(who)
        began = r.jobs is not None and bool(ids - r.jobs)
        arms = busy or began or (r.own and r.marks is not None and marks != r.marks)
        r.jobs, r.marks, r.own = ids, marks, False
        return (ACTIVE if busy else QUIET), arms, began, n, reqs, any(g[0][1] and m for g, m in zip(got, mine))

    def _count(self, found, work):
        """{identity: counts} of the repos where something runs: the panes' of this look (`found`), `work()`'s for
        every repo it names. What cannot be read counts as nothing."""
        out, w = {}, None
        try:
            w = work()
        except Exception as e:  # noqa: BLE001 - the panes' counts go on
            print(f"termidle: {type(e).__name__}: {e}", file=sys.stderr)
        for who in set(found) | (w.repos() if w else set()):
            c = dict(self.repos[who].live) if who in found else {}
            try:
                c.update(w.counts(who) if w else {})
            except Exception as e:  # noqa: BLE001 - one repo's failure never stops the others
                print(f"termidle: {type(e).__name__}: {e}", file=sys.stderr)
            c = {k: v for k, v in c.items() if v}
            if c:
                out[who] = c
        return out

    def round(self):
        """One look, when it is due (`EVERY`); -> the texts posted."""
        global _states, _running
        now = self.mono()
        if now < self.next:
            return []
        self.next = now + EVERY
        on = termnotify.enabled("term_notify", "term_notify_idle")
        live = [(d, rec, termwait._json(os.path.join(d, "activity.json")), identity(rec["repo"]))
                for d, rec in self.panes()]
        new = self._new_turns(live, now)
        found, read = {}, []
        for d, rec, act, who in live:
            if who is not None:
                found.setdefault(who, []).append((d, rec, act))

        def work():
            if not read:
                read.append(self.work())
            return read[0]
        out, sent = {}, []
        for who, panes in found.items():
            r = self.repos.setdefault(who, _Repo())
            r.seen, r.paths = now, {rec["repo"] for _, rec, _ in panes}
            r.live = {}
            state, name = None, os.path.basename(panes[0][1]["repo"].rstrip("/"))
            turns = [_own(rec, act) for _, rec, act in panes if (rec["pane"], act.get("turn")) in new]
            r.own = r.own or any(turns)
            try:
                st, arms, began, n, reqs, asks = self._look(r, who, panes, work)
            except Exception as e:  # noqa: BLE001 - one repo's failure never stops the others
                print(f"termidle: {type(e).__name__}: {e}", file=sys.stderr)
                st, arms, began, n, reqs, asks = UNKNOWN, False, False, 0, 0, False
            r.armed = on and (r.armed or arms or not all(turns))
            if st != QUIET:
                r.since = None
            elif r.since is None or began or turns:
                r.since = (now, self.clock())
            if r.since and now - r.since[0] >= QUIET_FOR:
                state = {"kind": "waiting" if n or reqs or asks else "done", "since": r.since[1],
                         "open_tasks": n, "open_reqs": reqs, "asks": bool(asks)}
                if r.armed and now - r.sent >= termnotify.PER_REPO:
                    msg = text(name, state["kind"], n, reqs, asks)
                    r.armed, r.sent = False, now
                    termnotify.post(self.run, msg, termnotify.pane_route(panes[0][1].get("key"), None))
                    sent.append(msg)
            out.update((rec["key"], state) for _, rec, _ in panes)
        away = {rec["repo"] for _, rec, _, who in live if who is None}
        for who in set(self.repos) - set(found):
            r = self.repos[who]
            r.since = None                               # no running pane: not quiet, and no new episode either
            if r.paths & away:
                r.seen = now                             # its pane runs on, only the folder is away
            elif now - r.seen >= FORGET:
                del self.repos[who]
        dirs = {p[0] for p in live}
        self.clear = {d: m for d, m in self.clear.items() if d in dirs}
        _states, _running = out, self._count(found, work)
        return sent
