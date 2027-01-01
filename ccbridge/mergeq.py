# -*- coding: utf-8 -*-
"""The merge queue's state (docs/ARCHITECTURE.md "Merge queue"): one folder per repo under
`<CCBRIDGE_HOME>/mergeq/<name>/` (`folder_of`; `<name>-<id>` when another repo has that one) holding `state.json` (queue, running batch, last results; read-modify-write under
its flock), `runner.lock` (held by the one live runner: the kernel drops it when the runner dies), `runner.log`,
`runs/` (each suite run's output) and `events.log`. Also the runner's start (`ensure_runner`: detached, no model)
and the events `tick` / `watch` turn into lines (`items`). No orchestrator import: `orch_finish` uses `queue_on`."""
import fcntl
import os
import re
import subprocess
import sys
import time

from . import brake_people, config, jobs, mergeq_store, repoid, store_freeze, workflow_file

RESULTS_KEEP = 40                       # results kept per repo (`merge status`, events)
FAILING_KEEP = 50                       # failing test ids kept per result (`failing_total`: all of them)
DETAIL_MAX = 1500                       # characters of a result's detail
RUNS_KEEP = 5                           # newest batches whose suite outputs stay in runs/ even when nothing names them
RUN_RE = re.compile(r"^(b\d+)-[^/]*\.out$")
EVENT_HOURS = 24                        # a result is a tick / watch event this long
EVENTS = {"done": "merge_done", "failed": "merge_failed", "refused": "merge_failed", "mismatch": "merge_failed",
          "conflict": "merge_conflict"}
GUARDED = ("BEACON_RUN", "BEACON_WATCHDOG", "CCBRIDGE_KILL_TAG")
NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def name_of(repo):
    """The repo's name as config keys it: basename of the normalised path, for a further clone that of the first one."""
    return repoid.name(repo)


def folder_of(repo, record=False):
    """What `qdir`, `read`, `update` ... take for a repo: one queue for all its clones (`repoid.queue_folder`)."""
    return repoid.queue_folder(repo, record)


def folder_from(text):
    """`folder_of` for a path or a name a person gives; a name that two repos have is refused with both paths."""
    if os.sep in text or text.startswith("~") or os.path.isdir(os.path.join(text, ".git")):
        return folder_of(os.path.expanduser(text))
    hits = repoid.named(text)
    if len(hits) > 1:
        repoid.only(hits[0])
    return folder_of(hits[0]) if hits else name_of(text)


def queue_on(cfg, repo):
    """The configuration's true or false; when it says nothing, a merge suite in the repository's WORKFLOW.md turns the queue on."""
    said = repoid.setting(cfg.get("merge_queue"), repo) if repo else False
    return said is True or said is None and bool(workflow_file.suite(cfg, repo))


def suite_command(cfg, repo):
    return workflow_file.suite(cfg, repo, repoid.setting(cfg.get("merge_suite"), repo) or "")


def suite_to_run(cfg, repo):
    """`suite_command` for the runner, which cannot test without one."""
    cmd = suite_command(cfg, repo)
    if not cmd:
        raise ValueError(f"no suite command for {name_of(repo)} (WORKFLOW.md or config merge_suite): nothing was tested")
    return cmd


def qdir(name):
    if not NAME_RE.match(name) or name in (".", ".."):
        raise ValueError(f"bad repo name {name!r}")
    return config.home() / "mergeq" / name


def names():
    if db := mergeq_store.db():
        return db.names()
    root = config.home() / "mergeq"
    try:
        return sorted(p.name for p in root.iterdir() if (p / "state.json").exists())
    except OSError:
        return []


def _empty():
    return {"repo": None, "queue": [], "running": None, "results": [], "flakes": 0, "seq": 0}


def read(name):
    if db := mergeq_store.db():
        qdir(name)                          # a bad name is refused as with files
        return db.read(name)
    st = jobs.read_json(qdir(name) / "state.json", None)
    return dict(_empty(), **st) if isinstance(st, dict) else _empty()


def states(everyones=False):
    """(name, state) of every queue; with the store one question for all of them, and those of another person's private repository
    only with `everyones` (Stop all)."""
    db = mergeq_store.db()
    return db.states(everyones) if db else ((n, read(n)) for n in names())


@store_freeze.whole
def update(name, fn):
    """fn(state) under the state's flock, then written atomically. -> fn's return value."""
    d = qdir(name)
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    if db := mergeq_store.db():
        return mergeq_store.update(db, name, fn)
    with jobs.locked(d / "state.json.lock"):
        st = read(name)
        out = fn(st)
        jobs.write_json(d / "state.json", st)
    return out


@store_freeze.whole
def log_event(name, text):
    """One line in the queue's events.log (flakes, re-tests, recoveries), and in the factory's log."""
    d = qdir(name)
    if db := mergeq_store.db():
        return db.steady(lambda: db.log(name, text))
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    with store_freeze.write(d / "events.log"), open(d / "events.log", "a", encoding="utf-8") as fh:
        fh.write(f"{jobs.now_iso()} {text}\n")


def log_quiet(name, text):
    """`log_event`, best effort: the after-fast-forward path must reach the tasks' close even when the queue
    directory refuses writes."""
    try:
        log_event(name, text)
    except Exception:  # noqa: BLE001 - a lost log line never stops a close
        pass


FF_DONE = "fast-forward done before the restart: finished, not re-tested"


def ff_finished(name, bid, ff, done):
    """The one line for a batch lost after its fast-forward and finished by the next runner: events.log and the
    factory's log (`ccbridge log`; a refused or failed Log write is only noted in events.log)."""
    text = f"merge queue {name} batch {bid}: {FF_DONE} ({ff['branch']} at {ff['head'][:10]}; {len(done)} task(s))"
    log_event(name, f"{bid}: {FF_DONE} ({', '.join(done) or 'no task left to close'})")
    from . import logs                  # here: logs imports proctree, not needed by the board's readers of this module
    try:
        logs.write(text[:logs.MSG_CHARS], repo=ff.get("repo"), source="mergeq")
    except Exception as e:  # noqa: BLE001 - the log is a view; events.log holds the record
        log_event(name, f"{bid}: Log line not written: {e}")


def _capped(r):
    """A result within its bounds: at most FAILING_KEEP failing ids (`failing_total`: how many failed), DETAIL_MAX
    characters of detail. The suite output (`out`) holds them all."""
    r = dict(r)
    ids = r.get("failing")
    if isinstance(ids, list) and len(ids) > FAILING_KEEP:
        r["failing_total"], r["failing"] = max(len(ids), int(r.get("failing_total") or 0)), ids[:FAILING_KEEP]
    d = r.get("detail")
    if isinstance(d, str) and len(d) > DETAIL_MAX:
        r["detail"] = d[:DETAIL_MAX - 30] + f"... ({len(d)} chars, cut)"
    return r


def add_result(st, task, state, detail, **extra):
    """A task's outcome (done / failed / refused / conflict), newest last; an event for its owner. Every kept result
    is capped (`_capped`: also those stored before the caps)."""
    st["seq"] = int(st.get("seq") or 0) + 1
    st["results"] = [_capped(r) for r in (st.get("results") or [])[-(RESULTS_KEEP - 1):]] + [_capped(
        dict(extra, task=task, state=state, detail=detail, seq=st["seq"], ts=time.time(), when=jobs.now_iso()))]
    _push(st, state)


_pushed = {}


def _push(st, state):
    """The batch's end also to ntfy (fixed phrase + the repo folder's name; off without `ntfy_topic`); never raises.
    One push per (batch, repo, outcome): a batch's tasks all report the same; without a batch id, a minute."""
    if mergeq_store.later(_push, st, state):
        return
    try:
        bid = (st.get("running") or {}).get("id")
        key, now = (st.get("repo"), state, bid), time.monotonic()
        if key in _pushed and (bid is not None or now - _pushed[key] < 60):
            return
        _pushed[key] = now
        from . import ntfy, termnotify
        what = {"done": "merge done", "conflict": "merge conflict"}.get(state, "merge failed")
        ntfy.notify(f"ccbridge: {what} in {termnotify.clean(os.path.basename(str(st.get('repo') or '').rstrip('/')))}")
    except Exception as e:  # noqa: BLE001
        print(f"mergeq: ntfy: {e}", file=sys.stderr)


def prune_runs(name, st):
    """Delete suite outputs (`runs/b<N>-*.out`) of batches neither running nor named by a kept result (its `out` or
    detail), except the RUNS_KEEP newest. Never another file. -> names removed."""
    keep = {(st.get("running") or {}).get("id")}
    for r in st.get("results") or ():
        for text in (r.get("out") or "", r.get("detail") or ""):
            keep.update(re.findall(r"\b(b\d+)-\d+[^/\s]*\.out\b", str(text)))
    d = qdir(name) / "runs"
    try:
        files = [(f, RUN_RE.match(f).group(1)) for f in os.listdir(d) if RUN_RE.match(f)]
    except OSError:
        return []
    batches = sorted({b for _, b in files}, key=lambda b: int(b[1:]))
    keep.update(batches[-RUNS_KEEP:])
    gone = []
    for f, b in files:
        if b not in keep:
            try:
                os.unlink(d / f)
                gone.append(f)
            except OSError:
                pass
    return gone


def told_since(st, since):
    """Task ids with a result at or after `since`: their owner was told, they left their batch."""
    return {r["task"] for r in st.get("results") or () if float(r.get("ts") or 0) >= float(since or 0)}


def in_batch(st):
    """The running batch's entries still in it (an entry with a result since the batch began has left it)."""
    b = st.get("running") or {}
    told = told_since(st, b.get("since_ts"))
    return [e for e in b.get("entries") or [] if e["task"] not in told]


def unprepared(e):
    """The entry `e` without what a batch's prepare step added. The core prepares nothing: there its owner's program wrote it (`mergeq_hand.hand`)."""
    from . import corehome
    return dict(e) if corehome.is_core() else {k: v for k, v in e.items() if k not in ("head", "msg", "status", "commit")}


def requeue_front(name, entries):
    """`entries` back to the queue's front, `unprepared`."""
    keep = [unprepared(e) for e in entries]

    def fn(st):
        ids = {e["task"] for e in keep}
        hand = {e["task"] for e in in_batch(st) + st["queue"] if not e.get("rule")}
        for e in keep:                  # a rule's entry taken over by hand while its batch ran stays one by hand
            e["task"] in hand and e.pop("rule", None)
        st["queue"] = keep + [e for e in st["queue"] if e["task"] not in ids]
    update(name, fn)


# --- the runner: one per repo -------------------------------------------------------------------------------------
def runner_free(name, lock="runner.lock"):
    """True when no runner holds `lock` (a live runner holds it for its whole life; `mergeq_outside` has one of its own)."""
    d = qdir(name)
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(str(d / lock), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def hold_runner_lock(name, lock="runner.lock"):
    """The runner's own lock: -> its fd (kept open for the runner's life), or None when another runner holds it."""
    qdir(name).mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(str(qdir(name) / lock), os.O_RDWR | os.O_CREAT, 0o600)
    end = time.time() + 3          # `runner_free` holds it for an instant: a starting runner tries a little longer
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except OSError:
            if time.time() > end:
                os.close(fd)
                return None
            time.sleep(0.1)


def runner_alive(st):
    """The runner recorded in the state still runs: same pid and same start time (`jobs.proc_start`)."""
    r = (st.get("runner") or {})
    pid, start = r.get("pid"), r.get("start")
    if not pid or not jobs.pid_alive(pid):
        return False
    now = jobs.proc_start(pid)
    return not start or not now or " ".join(start.split()) == " ".join(now.split())


def needs_runner(st):
    from . import approvals             # late: it reads the queues
    return bool(st.get("running") or st.get("queue") and approvals.ready(brake_people.ready(st["queue"])))


def _own_root():
    return config.repo_root()


def own_code(ff):
    """`ff` (a batch's fast-forward record) moved code this process runs: ccbridge's checkout or a plugin repo `ext`
    loads in-process (Mast's `strip_task` at teardown), as `restart_board` counts them. The runner's code is stale."""
    try:
        if not ff:
            return False
        moved = os.path.realpath(ff["repo"])
    except (KeyError, TypeError, ValueError):
        return False
    from . import ext  # lazy: ext imports config only; plugin_dirs never raises
    roots = [str(_own_root())] + [d for _, d in ext.plugin_dirs()]
    return any(moved == os.path.realpath(r) for r in roots)


def claim_runner(name):
    """Record this process as the repo's runner (it holds `runner.lock`)."""
    me = {"pid": os.getpid(), "start": jobs.proc_start(os.getpid()), "since": jobs.now_iso()}
    db = mergeq_store.db()
    db.steady(lambda: db.claim(name, me)) if db else update(name, lambda st: st.update(runner=me))


def code_fingerprint():
    """The fingerprint of the code a runner runs, read now: ccbridge's `ccbridge/*.py` and the plugin packages `ext`
    loads (`graphserver.fingerprint`, the board's own staleness test). None: it could not be read (never raises)."""
    try:
        from . import graphserver  # lazy: only the runner needs it
        return graphserver.fingerprint()
    except Exception:  # noqa: BLE001 - unknown is never "changed": no restart loop on a read error
        return None


def code_changed(start):
    """The runner's code differs from `start`, its fingerprint at process start (either unknown: False)."""
    now = start and code_fingerprint()
    return bool(now and now != start)


def exec_runner(name, stale=True, start=None):
    """`stale`: replace this runner (lock already released) by a fresh process on the checkout's new code: it takes
    the lock, or finds another runner holding it and exits. exec failing: the caller carries on with the old code.
    -> the start fingerprint to compare with from now on: `start`, or (exec failed) the code's current one, so a
    failed exec is not retried before every batch."""
    if not stale:
        return start
    try:
        log_event(name, "runner restarts on the new code: its code (ccbridge or a plugin) changed")
        for f in (sys.stdout, sys.stderr):
            f and f.flush()
        from . import ntfy
        ntfy.drain()  # execv runs no atexit: a pending push would be lost
        os.execv(sys.executable, [sys.executable, "-m", "ccbridge.mergeq_run", name])
    except Exception as e:  # noqa: BLE001 - never leave queued work without its runner: carry on, old code
        try:
            log_event(name, f"runner restart failed ({e}): it carries on with its old code")
        except OSError:
            pass
    return code_fingerprint()


_DETACH = ("import subprocess, sys; p = subprocess.Popen(sys.argv[2:], start_new_session=True); "
           "open(sys.argv[1], 'w').write(f'{p.pid}\\n'); p.returncode = 0")


def spawn(name, module="mergeq_run", kind="runner"):
    """Start the runner for repo `name`: a plain detached process (`python -m ccbridge.<module> <name>`; new session,
    double fork, no inherited pipes), never a Claude job. Its environment carries no session marker, kill tag or telemetry variable,
    so no pane's stop reaches it and `task finish`'s worker guard sees the orchestrator's own process."""
    from . import ledgerio, termlaunch, traceon     # here: the board server imports this module without them
    drop = set(termlaunch.SESSION_MARKERS + termlaunch.API_KEYS + ledgerio.PANE_VARS + GUARDED)
    env = {k: v for k, v in traceon.clean(os.environ).items() if k not in drop}
    env["PYTHONPATH"] = os.pathsep.join(x for x in (str(config.repo_root()), env.get("PYTHONPATH")) if x)
    d = qdir(name)
    pidf = d / f"{kind}.pid"
    with open(d / f"{kind}.log", "ab") as log:
        p = subprocess.Popen([sys.executable, "-I", "-S", "-c", _DETACH, str(pidf), sys.executable, "-m",
                              f"ccbridge.{module}", name], cwd=str(d), stdin=subprocess.DEVNULL, stdout=log,
                             stderr=log, env=env, start_new_session=True)
        p.wait(timeout=60)
    return jobs.read_pid(pidf)


def ensure_runner(name):
    """A runner for `name` when its queue holds work and none runs (also a batch whose runner died, machine restart
    included: the new runner re-runs it from the start). Two callers at once: the second runner finds the lock
    held and exits. -> output lines."""
    from . import pause, stopall
    st = read(name)
    if not needs_runner(st) or not runner_free(name) or brake_people.elsewhere():
        return []
    if pause.no_merge():                        # Stop all, a pause, an open app: the queue keeps its work, no runner
        return [f"merge queue {name}: no runner: {stopall.line() or pause.line() or 'everybody holds their work'}"]
    pid = spawn(name)
    lost = st.get("running")
    ff = (lost or {}).get("ff") or (lost or {}).get("about")
    if ff:
        head = str(ff.get("head") if isinstance(ff, dict) else ff)[:10]
        log_event(name, f"batch {lost.get('id')} found without its runner after its fast-forward: finished if "
                  f"{head} is still on its branch, else re-tested (runner {pid})")
    elif lost:
        log_event(name, f"batch {lost.get('id')} found without its runner: re-run from the start (runner {pid})")
    return [f"merge queue {name}: runner {pid} started" + (" (re-runs a batch whose runner was gone)" if lost else "")]


def ensure_all():
    from . import corehome, mergeq_outside
    out = []
    for n, st in states(everyones=corehome.is_core()):          # the core merges for all, also a private repository
        try:
            out += (ensure_runner(n) if needs_runner(st) else []) + mergeq_outside.ensure(n, st)
        except OSError as e:
            out.append(f"merge queue {n}: runner not started: {e}")
    return out


# --- events for tick / watch --------------------------------------------------------------------------------------
def event_line(r):
    """`<task>: <event>: [<n> test(s) failed; suite output: <path>;] <detail>`: count and output first (watch cuts
    a long line)."""
    ev = EVENTS.get(r["state"], "merge_failed")
    n = int(r.get("failing_total") or len(r.get("failing") or ()))
    head = ([f"{n} test(s) failed"] if n else []) + ([f"suite output: {r['out']}"] if r.get("out") else [])
    return f"{r['task']}: {ev}: " + "".join(h + "; " for h in head) + f"{r.get('detail') or r['state']}"


def items(now=None):
    """One board item per task: its newest result (by `seq`) when recent (EVENT_HOURS); an older result of the task
    is superseded. id = the task (so `watch --task` delivers it to its owner), signal `merge:<state>:<seq>` (once
    per result: a watch running while results land prints each), its line in `lines`."""
    from . import mergeq_outside
    now = now or time.time()
    out = []
    for n, st in states():
        newest = {}
        for r in st.get("results") or ():
            if int(r.get("seq") or 0) >= int(newest.get(r["task"], {}).get("seq") or 0):
                newest[r["task"]] = r
        for r in sorted(newest.values(), key=lambda r: int(r.get("seq") or 0)):
            if now - float(r.get("ts") or 0) > EVENT_HOURS * 3600:
                continue
            sig, line = f"merge:{r['state']}:{n}:{r['seq']}", event_line(r)
            out.append({"id": r["task"], "status": "merge", "attention": line, "waits_for_finish": False,
                        "signals": [sig], "lines": {sig: line}, "kind": "merge"})
        mergeq_outside.add_items(out, n, st, now, EVENT_HOURS)
    return out
