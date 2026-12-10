# -*- coding: utf-8 -*-
"""Heads-ups between orchestrators (README "Orchestrators talk"): ccbridge tells the orchestrators concerned, by a
system message (`orch_comm.post`), when their work collides. Information, never instructions: the arbiter
(`resources.arbiter_order`) still decides every order.

- hold waits: a queued task of owner A waits for a hold R a live job of owner B (B != A) holds -> one message to A
  (R, B's task and job, since when, B's status line, A's place among R's waiters, when aging lifts it); one to B when
  A's task is first of R's waiters and its level is above the holder task's. Once per (waiting task, R, holder job).
- job slots: a task waiting for a free slot longer than `heads_up_slot_wait_min` -> one message to A (who runs the
  slots: owner, count, status line); one to each other owner running >= HEAVY slots (at most once per HEAVY_EVERY).
- file overlap: open tasks of different owners on one repo whose changed files intersect -> one message to both
  (the tasks, the shared files, which one the merge queue's arbiter would take first); again only when the shared
  set grows. Computed at most every `heads_up_overlap_min` minutes, `git diff --name-only` + untracked per task.

Runs from the tick step (`orch_board._tick_items`, so `tick` and `watch`) after the queued starts, outside the start
lock; never raises (one Log line instead). Dedupe state: `<orch dir>/headsup.json` (`write_json` under
`headsup.lock`, taken non-blocking: a second process skips the round); ended waits and closed tasks are pruned.
Tasks without an `owner` cannot be addressed: skipped as recipients, named `?` as the other side."""
import fcntl
import os
import subprocess
import time

from . import config, harness, jobs, mergeq, orch_comm, orch_ident, resources, review_need, tasks

STATE = "headsup.json"
HEAVY = 3                       # an owner running this many slots hears about a long slot wait
HEAVY_EVERY = 3600.0            # ... at most once per this many seconds
FILES_MAX = 10                  # shared files named in an overlap message, then "+N"
GIT_TIMEOUT = 20
CLOSED = tasks.FINAL + ("lost", "failed_to_start")
NOTE = "Information only: the arbiter decides the order."


def check_config(cfg):
    """config.validate: `heads_up` true / false, the two `heads_up_*_min` whole minutes >= 1."""
    if not isinstance(cfg.get("heads_up"), bool):
        raise SystemExit("ccbridge: heads_up must be true or false")
    for key in ("heads_up_slot_wait_min", "heads_up_overlap_min"):
        v = cfg.get(key)
        if isinstance(v, bool) or not isinstance(v, int) or v < 1:
            raise SystemExit(f"ccbridge: {key} must be a whole number of minutes >= 1")


def _log(text):
    try:
        from . import logs
        logs.write(text[:logs.MSG_CHARS], level="warn", source="headsup")
    except Exception:  # noqa: BLE001 - the Log tab full or refused: heads-ups stay silent, tick carries on
        pass


def step(cfg, now=None):
    """The tick step's hook: every heads-up due now. Never raises, never blocks (a busy lock: skipped)."""
    try:
        if not cfg.get("heads_up", True):
            return 0
        return _locked_round(cfg, time.time() if now is None else now)
    except Exception as e:  # noqa: BLE001 - a heads-up never fails tick / watch
        _log(f"Heads-ups between orchestrators skipped a round after an error: {type(e).__name__}: {e}")
        return 0


def _locked_round(cfg, now):
    d = config.orch_dir()
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(str(d / "headsup.lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0                    # another tick / watch is sending this round
        st = load()
        sent = Round(cfg, now, st).run()
        jobs.write_json(d / STATE, st)
        return sent
    finally:
        os.close(fd)


def load():
    st = jobs.read_json(config.orch_dir() / STATE, {})
    st = st if isinstance(st, dict) else {}
    for k in ("hold", "slot", "heavy", "pairs"):
        if not isinstance(st.get(k), dict):
            st[k] = {}
    return st


def addressable(owner):
    return owner if isinstance(owner, str) and orch_ident.valid(owner) else None


def hhmm(ts):
    try:
        return time.strftime("%H:%M", time.localtime(float(ts))) if ts else "?"
    except (TypeError, ValueError, OverflowError):
        return "?"


class Round:
    """One pass over the current state: reads tasks, jobs and holds once, posts what is due, updates `st`."""

    def __init__(self, cfg, now, st):
        self.cfg, self.now, self.st, self.sent = cfg, now, st, 0
        self.ts = tasks.all_tasks()
        self.data = {t.id: t.data for t in self.ts}
        self.status = {t.id: t.status() for t in self.ts}
        self.cache = dict(self.data)
        self.queued, self.info = resources.queued_view(self.ts, self.status, cfg, now)
        self._statuses = None

    def run(self):
        self.holds()
        self.slots()
        self.overlap()
        return self.sent

    # --- helpers ---
    def owner(self, tid):
        """The task's owner, `?` when it has none that can be addressed (none, `unknown`)."""
        return addressable((self.data.get(tid) or {}).get("owner")) or "?"

    def status_line(self, owner):
        if self._statuses is None:
            self._statuses = orch_comm.statuses()
        text = (self._statuses.get(owner) or {}).get("text") if owner != "?" else None
        return f'status "{text}"' if text else "no status line"

    def level(self, tid):
        """Effective level name: the arbiter's (with aging) for a queued task, else its plan priority."""
        w = self.info.get(tid)
        return w["level"] if w and w.get("level") else resources.task_priority(self.data.get(tid) or {}, self.cache)

    def aging(self, tid):
        lf = resources.lift(self.info[tid], self.now, self.cfg) if tid in self.info else None
        return f"; aging lifts it {lf[0]} -> {lf[1]} in {lf[2]} min" if lf else ""

    def post(self, to, text):
        to = [o for o in dict.fromkeys(to) if addressable(o)]
        if not to:
            return False
        if len(text) > orch_comm.TEXT_MAX:
            text = text[:orch_comm.TEXT_MAX - 3] + "..."
        orch_comm.post(to, text)
        self.sent += 1
        return True

    # --- 1. hold waits ---
    def holds(self):
        want = any(resources.task_holds(t) for t in self.queued)
        held, seen, sent = resources.holders() if want else {}, set(), self.st["hold"]
        for t in self.queued:
            mine = resources.task_holds(t)
            a = self.owner(t.id)
            for r in mine:
                waiters = [q.id for q in self.queued if r in resources.task_holds(q)]
                place = waiters.index(t.id) + 1
                for j, htid in held.get(r, []):
                    if htid == t.id:
                        continue
                    b = self.owner(htid)
                    if b == a and a != "?":
                        continue            # never about an owner's own tasks
                    key = f"{t.id}|{r}|{j.id}"
                    seen.update((f"w|{key}", f"h|{key}"))
                    self._hold_pair(t.id, a, r, j, htid, b, key, place, len(waiters), sent)
        for k in [k for k in sent if k not in seen]:
            del sent[k]

    def _hold_pair(self, tid, a, r, j, htid, b, key, place, n, sent):
        m = j.meta
        since = hhmm(m.get("started_ts") or m.get("created_ts"))
        lv = self.level(tid)
        if f"w|{key}" not in sent and addressable(a):
            talk = f" To talk: ccbridge orch msg {b} \"...\"" if addressable(b) else ""
            text = (f"heads-up: your task {tid} waits for {r}, held by {b}'s task {htid or '?'} (job {j.id}) since "
                    f"{since}; {b}: {self.status_line(b)}. Your place: {place} of {n} waiting for {r}, level {lv}"
                    f"{self.aging(tid)}. {NOTE}{talk}")
            if self.post([a], text):
                sent[f"w|{key}"] = self.now
        hl = resources.task_priority(self.data.get(htid) or {}, self.cache)
        if (f"h|{key}" not in sent and place == 1 and addressable(b)
                and resources.LEVELS.index(lv) > resources.LEVELS.index(hl)):
            text = (f"heads-up: {a}'s {lv} task {tid} waits for {r} you hold since {since} (your {hl} task "
                    f"{htid}, job {j.id}); it is first in line for {r}. {NOTE}")
            if self.post([b], text):
                sent[f"h|{key}"] = self.now

    # --- 2. job slots ---
    def slots(self):
        sent, heavy = self.st["slot"], self.st["heavy"]
        wait = self.cfg.get("heads_up_slot_wait_min", 20) * 60
        live = {f"{t.id}|{self.data[t.id].get('queued_ts')}" for t in self.queued}
        for k in [k for k in sent if k not in live]:
            del sent[k]
        for o in [o for o, at in heavy.items() if not isinstance(at, (int, float)) or self.now - at >= HEAVY_EVERY]:
            del heavy[o]
        # waits for a hold, not a slot: decided from live holders (a stored waiting_for goes stale once the hold is
        # freed, since tick stops trying starts while every slot is busy)
        held = resources.holders() if any(resources.task_holds(t) for t in self.queued) else {}
        due = [t for t in self.queued if not resources.blockers(t.id, resources.task_holds(t), held, self.queued)
               and f"{t.id}|{self.data[t.id].get('queued_ts')}" not in sent
               and self.now - float(self.data[t.id].get("queued_ts") or self.now) >= wait]
        if not due:
            return
        running = jobs.active_jobs()
        if len(running) < self.cfg["max_parallel"]:
            return                      # a slot is free: the wait is not for a slot
        runs = {}
        for j in running:
            o = self.owner(j.meta.get("task"))
            runs[o] = runs.get(o, 0) + 1
        who = ", ".join(f"{o}: {c} ({self.status_line(o)})" for o, c in sorted(runs.items(), key=lambda x: -x[1]))
        order = [t.id for t in self.queued]
        for t in due:
            a, lv = self.owner(t.id), self.level(t.id)
            mins = int((self.now - float(self.data[t.id].get("queued_ts"))) // 60)
            if addressable(a):
                self.post([a], f"heads-up: your task {t.id} ({lv}) has waited {mins} min for a job slot; all "
                               f"{len(running)} run: {who}. Your place: {order.index(t.id) + 1} of {len(order)} "
                               f"queued{self.aging(t.id)}. {NOTE}")
            sent[f"{t.id}|{self.data[t.id].get('queued_ts')}"] = self.now
            for o, c in runs.items():
                if c >= HEAVY and o != a and addressable(o) and o not in heavy:
                    if self.post([o], f"heads-up: {a}'s {lv} task {t.id} has waited {mins} min for a job slot; you "
                                      f"run {c} of the {len(running)} slots. {NOTE}"):
                        heavy[o] = self.now

    # --- 3. file overlap ---
    def overlap(self):
        every = self.cfg.get("heads_up_overlap_min", 5) * 60
        at = self.st.get("overlap_at")
        if isinstance(at, (int, float)) and 0 <= self.now - at < every:
            return
        self.st["overlap_at"] = self.now
        open_ = [t for t in self.ts if self.data[t.id].get("mode") != "plan" and self.status[t.id] not in CLOSED
                 and os.path.isdir(self.data[t.id].get("workdir") or "")]
        ids = {t.id for t in open_}
        pairs = self.st["pairs"]
        for k in [k for k in pairs if not set(k.split("|")) <= ids]:
            del pairs[k]
        by_repo = {}
        for t in open_:
            by_repo.setdefault(os.path.realpath(self.data[t.id].get("repo") or ""), []).append(t.id)
        files, last = {}, None
        for repo, tids in sorted(by_repo.items()):
            if len({self.owner(x) for x in tids}) < 2:
                continue
            for i, x in enumerate(tids):
                for y in tids[i + 1:]:
                    ox, oy = self.owner(x), self.owner(y)
                    if ox == oy or not (addressable(ox) or addressable(oy)):
                        continue
                    for z in (x, y):
                        if z not in files:
                            files[z] = changed_files(self.data[z], self.cfg)
                    shared = files[x] & files[y]
                    key = "|".join(sorted((x, y)))
                    old = set(pairs.get(key) or ())
                    if not shared or shared <= old:
                        continue
                    if last is None:
                        last = resources.owner_last_starts(self.data)
                    first = self.merge_first(repo, x, y, last)
                    if self.post([ox, oy], overlap_text(repo, x, ox, y, oy, shared, first)):
                        pairs[key] = sorted(old | shared)

    def merge_first(self, repo, x, y, last):
        """The task of x, y the merge queue's arbiter would take first (since: its enqueue time, else now)."""
        try:
            q = mergeq.read(mergeq.name_of(repo)).get("queue") or []
        except (ValueError, OSError):
            q = []
        enq = {e.get("task"): e.get("enqueued_ts") for e in q if isinstance(e, dict)}
        ws = [dict(resources.waiter(self.data[z], enq.get(z) or self.now, self.cache, last), task=z) for z in (x, y)]
        return resources.arbiter_order(ws, self.now, self.cfg)[0]["task"]


def overlap_text(repo, x, ox, y, oy, shared, first):
    names = sorted(shared)
    shown = ", ".join(names[:FILES_MAX]) + (f" +{len(names) - FILES_MAX}" if len(names) > FILES_MAX else "")
    return (f"heads-up: on repo {mergeq.name_of(repo)}, task {x} ({ox}) and task {y} ({oy}) both change "
            f"{len(names)} file(s): {shown}. The merge queue would take {first} first. {NOTE}")


def _git(wd, args):
    try:
        r = subprocess.run(["git", "-C", wd] + args, capture_output=True, timeout=GIT_TIMEOUT,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


def _wiring(path, cfg):
    if harness.left_out(path):
        return True
    for w in review_need.WIRING:
        if path == w or path.startswith(w + "/"):
            return True
    for x in cfg.get("finish_exclude") or ():
        if isinstance(x, str) and x and (path == x or (x.endswith("/") and path.startswith(x))):
            return True
    return False


def _rules_only(wd, base):
    """True when CLAUDE.md differs from `base` only by beacon's worker-rules block (the wiring, not the task's)."""
    old = _git(wd, ["show", f"{base}:{harness.RULES_FILE}"])
    try:
        with open(os.path.join(wd, harness.RULES_FILE), "rb") as fh:
            new = fh.read()
    except OSError:
        return False
    return old is not None and harness.BLOCK.sub(b"", new) == harness.BLOCK.sub(b"", old)


def changed_files(d, cfg):
    """The task's changed paths: its worktree vs its base commit (a checkout-mode task: vs HEAD) plus untracked
    files, the harness's wiring and `finish_exclude` left out. A git failure: none (never a whole-tree scan)."""
    wd = d.get("workdir") or ""
    base = (d.get("base_commit") if d.get("worktree") else None) or "HEAD"
    diff = _git(wd, ["-c", "core.quotepath=off", "diff", "--name-only", "-z", base, "--"])
    if diff is None:
        return set()
    extra = _git(wd, ["ls-files", "--others", "--exclude-standard", "-z"]) or b""
    out = set()
    for raw in (diff + b"\0" + extra).split(b"\0"):
        p = raw.decode("utf-8", "surrogateescape")
        if p and not _wiring(p, cfg):
            out.add(p)
    if harness.RULES_FILE in out and _rules_only(wd, base):
        out.discard(harness.RULES_FILE)
    return out
