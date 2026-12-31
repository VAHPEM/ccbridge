# -*- coding: utf-8 -*-
"""Heads-ups between orchestrators (README "Orchestrators talk"): ccbridge tells the orchestrators concerned, by a
system message (`orch_comm.post`), when their work collides, in plain English with the tasks' names. The arbiter
(`resources.arbiter_order`) still decides every order unless the owners agree otherwise.

- One thread per collision (`st["threads"]`, key `<kind>|<task>|<task>`): its first heads-up is the root, with a
  `subject` and `needs_reply` (both owners: they must answer in the thread and agree an order, `orch_aware.replies`
  tracks the answers and posts the reminders); a later change posts ONE reply in it only when something new joins (new
  shared files, a new hold), naming only what is new; never the same text twice.
- hold waits (kind `hold`): a queued task of owner A waits for a hold R a live job of owner B (B != A) holds -> a root
  to both (R, the holder's task, since when, B's status line, the waiter's place among R's waiters, aging).
- job slots: a task waiting for a free slot longer than `heads_up_slot_wait_min` -> one message to A (who runs the
  slots); one to each other owner running >= HEAVY slots (at most once per HEAVY_EVERY). Information only, no reply
  needed; threaded per owner (`st["slot_root"]`).
- file overlap (kind `overlap`): open tasks of different owners on one repo whose own changes (`changed_files`: vs
  current main, never main's files) intersect -> a root to both. Never plans, review copies (`review_of`), closed
  tasks, tasks without a changed file, or two tasks of one owner. Computed at most every `heads_up_overlap_min`.

Runs from the tick step (`orch_board._tick_items`, so `tick` and `watch`) after the queued starts, outside the start
lock; never raises (one line on stderr instead). State: `<orch dir>/headsup.json` (`write_json` under `headsup.lock`, taken
non-blocking: a second process skips the round); store on: the document `orch.headsup`, saved with the round's messages in one
transaction at its end (`save`), the lock stays that file. A thread is dropped once one of its tasks is closed. Tasks without
an `owner` cannot be addressed: skipped as recipients, named `no owner` as the other side."""
import fcntl
import os
import subprocess
import sys
import time

from . import config, harness, holdroom, jobs, mergeq, names, orch_aware, orch_comm, orch_ident, repoid, resources, review_need, tasks, worktree

STATE = "headsup.json"
DOC = "orch.headsup"            # store on: its key in `kv`
HEAVY = 3                       # an owner running this many slots hears about a long slot wait
HEAVY_EVERY = 3600.0            # ... at most once per this many seconds
FILES_MAX = 5                   # files named in an overlap message, then "and N more files"
GIT_TIMEOUT = 20
CLOSED = tasks.FINAL + ("lost", "failed_to_start")
AGREE = {"overlap": "Both of you: reply in this thread and agree who merges first and who waits or brings main in "
                    "after.",
         "hold": "Both of you: reply in this thread and agree who goes first: when the holder frees it, or who "
                 "waits."}
INFO = "Information only, no reply needed."


def check_config(cfg):
    """config.validate: `heads_up` true / false, the `heads_up_*_min` keys whole minutes >= 1."""
    if not isinstance(cfg.get("heads_up"), bool):
        raise SystemExit("ccbridge: heads_up must be true or false")
    for key in ("heads_up_slot_wait_min", "heads_up_overlap_min", "heads_up_reply_min", "heads_up_reply_repeat_min"):
        v = cfg.get(key)
        if isinstance(v, bool) or not isinstance(v, int) or v < 1:
            raise SystemExit(f"ccbridge: {key} must be a whole number of minutes >= 1")


def _log(text):
    try:
        from . import logs
        logs.write(text[:logs.MSG_CHARS], level="warn", source="headsup")
    except Exception:  # noqa: BLE001 - refused: the line below says it, tick carries on
        pass
    print(f"heads-up: {text}", file=sys.stderr)         # with store=off the line above is not written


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
        r = Round(cfg, now, st)
        r.run()
        save(st, r.held or ())
        return r.sent
    finally:
        os.close(fd)


def raw():
    """The state as it is saved ({}: none), an object of the caller's own."""
    st = orch_comm._kv().read(DOC) if tasks.on() else jobs.read_json(config.orch_dir() / STATE, {})
    return st if isinstance(st, dict) else {}


def save(st, msgs=()):
    """Under `headsup.lock`. Store on: together with the messages the round wants to send, all or nothing."""
    if not tasks.on():
        return jobs.write_json(config.orch_dir() / STATE, st)
    with tasks.together():
        if msgs:
            orch_comm.store(msgs)
        orch_comm._kv().change(DOC, lambda _old: st)


def load():
    st = raw()
    for k in ("slot", "heavy", "threads", "slot_root"):
        if not isinstance(st.get(k), dict):
            st[k] = {}
    for k in ("hold", "pairs"):         # the state before threads: dropped (an open collision starts its thread)
        st.pop(k, None)
    return st


def addressable(owner):
    return owner if isinstance(owner, str) and orch_ident.valid(owner) else None


def hhmm(ts):
    try:
        return time.strftime("%H:%M", time.localtime(float(ts))) if ts else "?"
    except (TypeError, ValueError, OverflowError):
        return "?"


def plural(n, word):
    return f"{n} {word}" + ("" if n == 1 else "s")


def files_phrase(names):
    """`a`, `a and b`, `a, b, c, d, e and 3 more files`."""
    names = sorted(names)
    shown, more = names[:FILES_MAX], len(names) - FILES_MAX
    if more > 0:
        return ", ".join(shown) + f" and {plural(more, 'more file')}"
    return shown[0] if len(shown) == 1 else ", ".join(shown[:-1]) + " and " + shown[-1]


def who(owner):
    """An owner as a fixed label: `alpha · pane 3`, `app chat · name`, `Eureka · alpha` (never a plan title)."""
    if not addressable(owner):
        return "no owner"
    name = orch_ident.bare(owner)
    m = names.PANE.match(name)
    return orch_ident.shown(owner, f"app chat · {name[4:]}" if orch_ident.is_app(owner) else f"Eureka · {name[:-7]}"
                            if name.endswith("/eureka") else f"{m.group('repo')} · pane {m.group('n')}" if m else name)


class Round:
    """One pass over the current state: reads tasks, jobs and holds once, posts what is due, updates `st`."""

    def __init__(self, cfg, now, st):
        self.cfg, self.now, self.st, self.sent = cfg, now, st, 0
        self.held = [] if tasks.on() else None      # the round's messages, until `save`
        self.ts = tasks.all_tasks()
        self.data = {t.id: t.data for t in self.ts}
        self.status = {t.id: t.status() for t in self.ts}
        self.cache = dict(self.data)
        self.queued, self.info = resources.queued_view(self.ts, self.status, cfg, now)
        self._statuses = None
        self.others = self._others()

    def _others(self):
        """Store on: {id: state} of the tasks this state names that are not on this person's lists. The state is everybody's: a round of one
        person never drops what is about another's private repository."""
        ids = {x for t in self.st["threads"].values() if isinstance(t, dict) for x in t.get("tasks") or ()} | {k.split("|")[0] for k in self.st["slot"]}
        ids -= set(self.status)
        if self.held is None or not ids:
            return {}
        from . import store_plans
        return store_plans.elsewhere(ids)

    def run(self):
        threads, status = self.st["threads"], dict(self.others, **self.status)
        for k in [k for k, t in threads.items() if not isinstance(t, dict)
                  or any(status.get(x, "lost") in CLOSED for x in t.get("tasks") or ("?",))]:
            del threads[k]              # one of its tasks closed: the collision is over, no reply needed any more
        orch_aware.replies(self.st, self.now, self.cfg, self.post)     # answers seen, reminders due
        self.holds()
        self.slots()
        self.overlap()
        return self.sent

    # --- helpers ---
    def owner(self, tid):
        """The task's owner, `?` when it has none that can be addressed (none, `unknown`)."""
        return addressable((self.data.get(tid) or {}).get("owner")) or "?"

    def ref(self, tid):
        """A task's short name, `P5 · T3` (its id while not numbered)."""
        return names.label(tid, title=False) if tid else "?"

    def label(self, tid):
        """A task's name and title, `P5 · T3: eureka tab UI` (`<id>: <title>` while not numbered)."""
        if not tid:
            return "?"
        full, short = names.label(tid), names.label(tid, title=False)
        if full == short or not full.startswith(short + ": "):
            return full
        i = names.index()["info"].get(tid)
        raw = (i or {}).get("title") if i else names._title_of(tid)
        t = " ".join(str(raw or "").split()) or full[len(short) + 2:]
        if len(t) > 60:
            head = t[:61]
            t = (head.rsplit(" ", 1)[0] if " " in head else t[:59]).rstrip(" ,;:-…") + "…"
        return f"{short}: {t}"

    def repo_of(self, tid):
        return mergeq.name_of(os.path.realpath((self.data.get(tid) or {}).get("repo") or "")) or "?"

    def status_line(self, owner):
        if self._statuses is None:
            self._statuses = orch_comm.shown_statuses()
        text = (self._statuses.get(owner) or {}).get("text") if owner != "?" else None
        return f'status "{text}"' if text else "no status set"

    def level(self, tid):
        """Effective level name: the arbiter's (with aging) for a queued task, else its plan priority."""
        w = self.info.get(tid)
        return w["level"] if w and w.get("level") else resources.task_priority(self.data.get(tid) or {}, self.cache)

    def aging(self, tid):
        lf = resources.lift(self.info[tid], self.now, self.cfg) if tid in self.info else None
        return f"; it moves up from {lf[0]} to {lf[1]} in {lf[2]} min" if lf else ""

    def post(self, to, text, re=None, subject=None, needs=False):
        """-> the stored message, or None (nobody addressable). `needs`: every recipient must answer."""
        to = [o for o in dict.fromkeys(to) if addressable(o)]
        if not to:
            return None
        if len(text) > orch_comm.TEXT_MAX:
            text = text[:orch_comm.TEXT_MAX - 3] + "..."
        m = orch_comm.post(to, text, re=re, subject=subject, needs_reply=to if needs else None,
                           **({} if self.held is None else {"hold": self.held}))
        self.sent += 1
        return m

    def collide(self, kind, x, y, owners, subject, text, new, more):
        """The thread of (kind, x, y): its root when new, else one reply naming only what is new (`more(new)`)."""
        key = f"{kind}|" + "|".join(sorted((x, y)))
        th = self.st["threads"].get(key)
        if th is None:
            m = self.post(owners, f"{text} {AGREE[kind]}", subject=subject, needs=True)
            if m:
                self.st["threads"][key] = {"root": m["id"], "ids": [m["id"]], "kind": kind, "tasks": [x, y],
                                           "owners": m["to"], "answered": [], "subject": m.get("subject"),
                                           "ts": self.now, "items": sorted(new), "reminders": 0}
            return
        add = set(new) - set(th.get("items") or ())
        if add:
            m = self.post(th.get("owners") or owners, more(add), re=th["root"])
            if m:
                th["ids"].append(m["id"])
                th["items"] = sorted(set(th.get("items") or ()) | add)

    # --- 1. hold waits ---
    def holds(self):
        want = any(resources.task_holds(t) for t in self.queued)
        held = resources.holders() if want else {}
        for t in self.queued:
            mine, have = resources.sought(resources.task_holds(t)), getattr(held, "have", {})     # as `blockers` looks; set up (store on): held is not yet full
            mine = [b[0] for b in resources.blockers(t.id, resources.task_holds(t), held, self.queued)] if mine and have else mine
            a = self.owner(t.id)
            for r in mine:
                waiters = [q.id for q in self.queued if r in resources.sought(resources.task_holds(q))]
                place = waiters.index(t.id) + 1
                for j, htid in (x for m in holdroom.members(r, have) for x in held.get(m, [])):
                    b = self.owner(htid)
                    if (htid == t.id or not htid or self.status.get(htid, "lost") in CLOSED
                            or (b == a and a != "?") or not (addressable(a) or addressable(b))):
                        continue            # never about an owner's own tasks, nor a closed holder task
                    self._hold(t.id, a, r, j, htid, b, place, len(waiters))

    def _hold(self, w, a, r, j, h, b, place, n):
        m = j.meta
        since = hhmm(m.get("started_ts") or m.get("created_ts"))
        subject = f"{self.repo_of(w)} {self.ref(w)} waits for {self.ref(h)}: hold {r}"
        text = (f"{self.label(w)} ({who(a)}) waits for the hold {r}, which {self.label(h)} ({who(b)}) has held "
                f"since {since} ({self.status_line(b)}). {self.ref(w)} is {place} of {n} in line for {r}, level "
                f"{self.level(w)}{self.aging(w)}.")
        self.collide("hold", w, h, [a, b], subject, text, [r],
                     lambda add: f"{self.ref(w)} now also waits for the hold {', '.join(sorted(add))} that "
                                 f"{self.ref(h)} holds.")

    # --- 2. job slots ---
    def slots(self):
        sent, heavy = self.st["slot"], self.st["heavy"]
        wait = self.cfg.get("heads_up_slot_wait_min", 20) * 60
        live = {f"{t.id}|{self.data[t.id].get('queued_ts')}" for t in self.queued}
        for k in [k for k in sent if k not in live and self.others.get(k.split("|")[0]) != "queued"]:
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
        busy = ", ".join(f"{who(o)} runs {c} ({self.status_line(o)})"
                         for o, c in sorted(runs.items(), key=lambda x: -x[1]))
        order = [t.id for t in self.queued]
        for t in due:
            a = self.owner(t.id)
            mins = int((self.now - float(self.data[t.id].get("queued_ts"))) // 60)
            if addressable(a):
                self._slot(a, f"{self.label(t.id)} has waited {mins} min for a free job slot; all {len(running)} "
                              f"run: {busy}. It is {order.index(t.id) + 1} of {len(order)} in the queue, level "
                              f"{self.level(t.id)}{self.aging(t.id)}. {INFO}")
            sent[f"{t.id}|{self.data[t.id].get('queued_ts')}"] = self.now
            for o, c in runs.items():
                if c >= HEAVY and o != a and addressable(o) and o not in heavy:
                    if self._slot(o, f"{self.label(t.id)} ({who(a)}) has waited {mins} min for a free job slot; "
                                     f"you run {c} of the {len(running)} slots. {INFO}"):
                        heavy[o] = self.now

    def _slot(self, o, text):
        """A slot-wait message to `o`: in `o`'s slot thread (its first one is the root)."""
        root = self.st["slot_root"].get(o)
        m = self.post([o], text, re=root, subject=None if root else "job slot waits")
        if m and not root:
            self.st["slot_root"][o] = m["id"]
        return m

    # --- 3. file overlap ---
    def overlap(self):
        every = self.cfg.get("heads_up_overlap_min", 5) * 60
        at = self.st.get("overlap_at")
        if isinstance(at, (int, float)) and 0 <= self.now - at < every:
            return
        self.st["overlap_at"] = self.now
        open_ = [t for t in self.ts if self.data[t.id].get("mode") != "plan" and self.status[t.id] not in CLOSED
                 and not self.data[t.id].get("review_of") and os.path.isdir(self.data[t.id].get("workdir") or "")]
        by_repo = {}
        for t in open_:
            by_repo.setdefault(repoid.main(self.data[t.id].get("repo") or ""), []).append(t.id)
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
                    if not shared:
                        continue
                    if last is None:
                        last = resources.owner_last_starts(self.data)
                    first = self.merge_first(repo, x, y, last)
                    self._overlap(repo, x, ox, y, oy, shared, first)

    def _overlap(self, repo, x, ox, y, oy, shared, first):
        n = len(shared)
        subject = f"{mergeq.name_of(repo)} {self.ref(x)} and {self.ref(y)} both change {plural(n, 'file')}"
        text = (f"{self.label(x)} ({who(ox)}) and {self.label(y)} ({who(oy)}) both change {files_phrase(shared)}. "
                f"The merge queue would take {self.ref(first)} first.")
        self.collide("overlap", x, y, [ox, oy], subject, text, shared,
                     lambda add: f"{self.ref(x)} and {self.ref(y)} now also both change {files_phrase(add)}.")

    def merge_first(self, repo, x, y, last):
        """The task of x, y the merge queue's arbiter would take first (since: its enqueue time, else now)."""
        try:
            q = mergeq.read(mergeq.folder_of(repo)).get("queue") or []
        except (ValueError, OSError):
            q = []
        enq = {e.get("task"): e.get("enqueued_ts") for e in q if isinstance(e, dict)}
        ws = [dict(resources.waiter(self.data[z], enq.get(z) or self.now, self.cache, last), task=z) for z in (x, y)]
        return resources.arbiter_order(ws, self.now, self.cfg)[0]["task"]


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


def _names(wd, rev):
    """Paths whose working tree (staged and unstaged) differs from `rev`; None on a git failure."""
    out = _git(wd, ["-c", "core.quotepath=off", "diff", "--name-only", "-z", rev, "--"])
    return None if out is None else {p.decode("utf-8", "surrogateescape") for p in out.split(b"\0") if p}


def changed_files(d, cfg):
    """The task's own changed paths: what it changed since it forked from main (`git merge-base HEAD <main>`, main =
    its `base_branch`) that still differs from current main, plus untracked files; the harness's wiring, `finish_exclude`
    and ccbridge's own links left out. So main's own files never count (a staged `git merge main`, or main moving on).
    A checkout-mode task on main: its uncommitted changes. A git failure: none (never a whole-tree scan)."""
    wd = d.get("workdir") or ""
    main = d.get("base_branch") or d.get("base_commit") or "HEAD"
    fork = _git(wd, ["merge-base", "HEAD", main])
    fork = fork.decode("ascii", "replace").strip() if fork else (d.get("base_commit") or "HEAD")
    own = _names(wd, fork)
    if own is None:
        return set()
    vs_main = _names(wd, main) if main != fork else own
    if vs_main is not None:
        own &= vs_main
    extra = _git(wd, ["ls-files", "--others", "--exclude-standard", "-z"]) or b""
    for raw in extra.split(b"\0"):
        if raw:
            own.add(raw.decode("utf-8", "surrogateescape"))
    out = {p for p in own if not _wiring(p, cfg)} - set(worktree.made_links(wd, d.get("linked")))
    if harness.RULES_FILE in out and (_rules_only(wd, fork) or _rules_only(wd, main)):
        out.discard(harness.RULES_FILE)
    return out
