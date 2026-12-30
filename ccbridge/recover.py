# -*- coding: utf-8 -*-
"""After a Mac restart, the jobs the restart killed resume by themselves, once (README "After a restart").

`run(cfg, source)`: one idempotent pass, under `<home>/recover.lock` (non-blocking: a second caller gets
"recover: running (pid N)"). Callers: the board start (`spawn_boot`: a detached `python -m ccbridge recover --source
boot`), the Factory's `tick` / `watch` (`tick_run`: at most once per `TICK_GAP_S` per process, one boot.json read when
this boot is settled) and `ccbridge recover [--dry-run]`.

- **Lost**: a task's last job (or a bare `claude` job) whose meta says starting / running, `Job.status()` "lost", and
  started before this boot (`bootinfo.boot_ts()`; None: could not look, nothing is decided). A job lost without a
  restart keeps today's attention line. Also a last job the shutdown cut (`recover_jobs.interrupted_before`: recorded
  `stopped`, why `interrupted`, no `stop.requested`, not stopped by Stop all, ended within `recover_interrupt_window_s`
  before the boot): resumed the same way.
- **Claim** under the task's flock: `task.json.recover = {job, boot, ts, pid, n, started, capped, result}`; the same
  lost job is never claimed twice. A lost job that is the one the previous recovery started: `n + 1`; past
  `recover_max_in_row`: `capped`, one attention line, not resumed.
- **Resume**: `orchestrator.continue_task` with a note, logged in decisions.md with trigger `auto: lost-after-restart`
  (`orch_trigger.given`); it queues when `max_parallel` is full. A bare `claude` job resumes its own session
  (`ccbridge resume`'s path, `--resume <sid>`). Skipped: tasks waiting for Ve, race losers, held tasks, plans, FINAL.
- **Store on**: the whole spool comes in first, in the same pass (`recover_jobs.unread`); without an answer no job is judged. A job that
  still has a file there, also an unreadable one, is shown and never started again.
- **Waits** (no claim, the next pass looks again): a hold whose `health.check` fails; the boot's hold shared with
  the pane restore (`termrestore`: boot.json `hold_until`, `held`, `go`); G1 `bootinfo.loop_guard` (at most
  `boot_crash_resume_max` jobs); G2 `bootinfo.memory_ok` and `boot_start_spacing_s` between two starts.
- **State**: boot.json `recover` = {boot_ts, jobs: [{task, lost_job, result}], orphans, summary_done, last_start},
  written through `bootinfo.update`. One Log-tab line and one notification per boot (`summary`)."""
import contextlib
import fcntl
import os
import subprocess
import sys
import time

from . import bootinfo, card_slot, config, jobs, jobtokens, pause, recover_jobs, startturn, stopall, tasks
from .recover_jobs import collect, iso as _iso, resume_bare, resume_task, health_wait as _health, unread

TICK_GAP_S = 60.0          # tick / watch: at most one pass per process this often
POLL_S = 10.0              # the boot pass: hold window / network re-checks
MEM_RETRY_S = 60.0         # G2: re-measure this often (boot pass) ...
STORE_WAIT_S = 60.0        # the boot pass: for a server that is still starting
MEM_GIVE_UP_S = 1800.0     # ... for at most this long, then the jobs wait for tick / watch / `recover --go`
HOLD_MIN = 3
_now, _sleep = time.time, time.sleep
_last = {}                 # tick_run: source -> monotonic time of its last pass in this process


def _hhmm(ts):
    return time.strftime("%H:%M", time.localtime(float(ts)))


def _num(x):
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


# --- the boot's shared hold (termrestore's keys) -------------------------------------------------------------------
def _this_boot(x, bt):
    return x if isinstance(x, dict) and (_num(x.get("ts")) or 0) >= bootinfo.wall(bt) else None


def hold_state(d, bt, t):
    """-> (why the boot's hold keeps jobs waiting or None, go of this boot or None). Before `hold_until`, or while
    `held` without a later `go`: nothing is claimed."""
    go = _this_boot(d.get("go"), bt)
    held = _this_boot(d.get("held"), bt)
    if held and not (go and float(go["ts"]) >= float(held["ts"])):
        return f"held ({held.get('why') or 'by ' + str(held.get('by'))}); `ccbridge recover --go` starts them", go
    hu = _num(d.get("hold_until"))
    if hu is not None and hu >= bootinfo.wall(bt) and t < hu:
        return f"hold window until {_hhmm(hu)} (`ccbridge recover --hold` keeps them stopped)", go
    return None, go


def _first_sight(cfg, bt, t):
    """This boot's `recover` record and, when nobody set it yet, the shared `hold_until` (termrestore's rule)."""
    def fn(d):
        r = d.get("recover")
        if not (isinstance(r, dict) and bootinfo.same_boot(r.get("boot_ts"), bt)):
            d["recover"] = {"boot_ts": bt, "jobs": [], "orphans": [], "summary_done": False}
        hu = _num(d.get("hold_until"))
        if hu is None or hu < bootinfo.wall(bt):
            go = _this_boot(d.get("go"), bt)
            d["hold_until"] = go["ts"] if go else t + float(cfg.get("boot_hold_min", HOLD_MIN)) * 60
    d = bootinfo.update(fn)
    if not [b for b in d.get("boots") or [] if isinstance(b, dict) and bootinfo.same_boot(b.get("boot_ts"), bt)]:
        bootinfo.record_boot(bt, None)
    return d


def _mine(d, bt):
    r = d.get("recover")
    return r if isinstance(r, dict) and bootinfo.same_boot(r.get("boot_ts"), bt) else None


def settled(d, bt):
    """This boot's pass has nothing left to do: summary given and no job still waiting."""
    r = _mine(d, bt)
    return bool(r and r.get("summary_done") and not any(str(j.get("result", "")).startswith("waiting")
                                                        for j in r.get("jobs") or []))


# --- the pass ------------------------------------------------------------------------------------------------------
@contextlib.contextmanager
def _locked():
    """-> True holding `recover.lock`, or the pid of the pass holding it."""
    config.home().mkdir(parents=True, exist_ok=True)
    fd = os.open(str(config.home() / "recover.lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield (os.pread(fd, 32, 0).decode("ascii", "replace").strip() or "?")
            return
        os.ftruncate(fd, 0)
        os.pwrite(fd, str(os.getpid()).encode(), 0)
        yield True
    finally:
        os.close(fd)


def run(cfg=None, source="cli", dry_run=False):
    """One pass. -> lines (empty when there is nothing to say). `dry_run`: no file is written."""
    with bootinfo.writes_nothing() if dry_run else contextlib.nullcontext():
        cfg = config.load() if cfg is None else cfg
        out = [] if dry_run or source in ("tick", "watch") else card_slot.tick(cfg)        # not `recover_after_boot`'s, nor a pause's: a model is owed
        out += _run(cfg, source, dry_run)
        return out + card_slot.wait(cfg) if source == "boot" and not dry_run else out


def _run(cfg, source, dry_run):
    if not cfg.get("recover_after_boot", True):
        return ["recover: off (config recover_after_boot)"] if source == "cli" else []
    if not dry_run and stopall.read()["state"] in stopall.LOCKED:     # Stop all: nothing resumes until Restart all; a store that is away: `_pass` waits
        return [f"recover: {stopall.line()}"] if source == "cli" else []
    bt = bootinfo.boot_ts()
    if bt is None:
        return ["recover: boot time unknown (sysctl failed): nothing done"] if source == "cli" else []
    if source in ("tick", "watch", "step") and settled(bootinfo.read(), bt):
        return []
    if source in ("tick", "watch") and pause.line(cfg):      # held: the round says so once; `pause_step` comes back
        return []
    if dry_run:
        return _dry(cfg, bt)
    with _locked() as got:
        if got is not True:
            return [f"recover: running (pid {got})"]
        return _pass(cfg, bt, source)


def tick_run(cfg, source="tick"):
    """The Factory's tick / watch hook: at most one pass per `TICK_GAP_S` in this process; never raises."""
    t = time.monotonic()
    if source in _last and t - _last[source] < TICK_GAP_S:
        return []
    _last[source] = t
    try:
        return [ln for ln in run(cfg, source) if not ln.startswith("recover: running")]
    except Exception as e:  # noqa: BLE001 - a round goes on
        return [f"recover: error: {type(e).__name__}: {e}"]


def _net(cfg):
    end = _now() + float(cfg.get("recover_net_wait_s", 600))
    while not bootinfo.net_ok():
        if _now() >= end:
            return False
        _sleep(POLL_S)
    return True


def _pass(cfg, bt, source):
    from . import orch_merge
    out = []
    if source == "boot" and not _net(cfg):
        text = f"restart {_iso(bt)}: the network is still down; lost jobs resume at the next tick / watch"
        _log(cfg, text)
        _notify(cfg, text)
        return [f"recover: {text}"]             # into recover.log
    if why := unread(STORE_WAIT_S if source == "boot" else 0.0):
        return [f"recover: no job judged, the next pass looks again: {why}"]
    if stopall.stopped():                       # what Stop all left is known only now
        return [f"recover: {stopall.line()}"]
    if source in ("boot", "cli"):
        out += orch_merge.merge_tick()          # an interrupted merge batch gets its runner now
    d = _first_sight(cfg, bt, _now())
    cands, done = collect(bt, cfg)
    for jid in [c["job"].id for c in cands] + [e["lost_job"] for e in done]:     # also one nobody resumes by itself
        jobtokens.mark_cut(jobs.Job(config.jobs_dir() / jid), "a Mac restart", bt)
    cands = _order(cands, cfg)
    results = {e["task"]: e for e in done}
    resumed = sum(1 for e in (_mine(d, bt) or {}).get("jobs") or [] if _counts(e.get("result")))
    for i, c in enumerate(cands):
        why = _gate(cfg, bt, source, resumed)
        if why is not None:
            for rest in cands[i:]:
                results[rest["key"]] = {"task": rest["key"], "lost_job": rest["job"].id, "result": f"waiting: {why}"}
            break
        hw = _health(c, cfg)
        if hw:
            results[c["key"]] = {"task": c["key"], "lost_job": c["job"].id, "result": hw}
            continue
        res = resume_task(c, cfg, bt) if c["kind"] == "task" else resume_bare(c, cfg, bt)
        results[c["key"]] = {"task": c["key"], "lost_job": c["job"].id, "result": res}
        out.append(f"recover: {c['key']} (lost job {c['job'].id}): {res}")
        if _counts(res):
            resumed += 1
            bootinfo.update(lambda x: x.setdefault("recover", {}).update(last_start=_now()))
    recover_jobs.let_go(done)
    out += [f"recover: {e['task']}: {e['result']}" for e in results.values() if e["result"].startswith("waiting")]
    return out + _record(cfg, bt, results)


def _counts(res):
    return str(res or "").startswith(("resumed", "queued"))


def _order(cands, cfg):
    from . import resources
    return resources.arbiter_order(cands, _now(), cfg) if cands else []


def _gate(cfg, bt, source, resumed):
    """Before each start: the shared hold, G1, G2, the spacing. The boot pass waits here; others return the why.
    -> why or None."""
    t0 = _now()
    while True:
        if held := pause.line(cfg):         # also with --go, and when it began during this wait
            return held
        d, t = bootinfo.read(), _now()
        why, go = hold_state(d, bt, t)
        wait = POLL_S
        if why is None and not go:
            loop, lwhy = bootinfo.loop_guard(cfg)
            if loop and resumed >= int(cfg.get("boot_crash_resume_max", 1)):
                return f"boot loop ({lwhy}); `ccbridge recover --go` starts them"
        if why is None:
            last = _num((_mine(d, bt) or {}).get("last_start"))
            gap = float(cfg.get("boot_start_spacing_s", 120))
            if last is not None and t < last + gap:
                why, wait = "spacing between two starts", last + gap - t
        if why is None and not go:
            ok, mwhy = bootinfo.memory_ok(cfg)
            if ok is not True:
                why, wait = (f"memory: {mwhy}" if ok is False else f"memory unknown: {mwhy}"), MEM_RETRY_S
                if t - t0 >= MEM_GIVE_UP_S:
                    return why
        if why is None and (left := startturn.turn(gap)):       # another person's start: after it the memory is looked at anew
            why, wait = "spacing between two starts", left
        if why is None:
            return None
        if source != "boot" or why.startswith("held"):
            return why
        _sleep(max(0.0, min(wait, MEM_RETRY_S)))


def _record(cfg, bt, results):
    """Merge this pass's results into boot.json `recover`, the orphan plans, and the boot's summary (once)."""
    from . import orch_owner
    try:
        orphans = [o["plan"] for o in orch_owner.orphans(cfg)]
    except Exception:  # noqa: BLE001 - the orphan view never stops a pass
        orphans = []
    say = {}

    def fn(d):
        r = d.setdefault("recover", {"boot_ts": bt})
        by = {e.get("task"): e for e in r.get("jobs") or [] if isinstance(e, dict)}
        by.update(results)
        r["jobs"], r["orphans"] = list(by.values()), orphans
        window = any("hold window" in str(e["result"]) for e in by.values())
        if not r.get("summary_done") and not window:
            r["summary_done"] = True
            say["text"] = summary(bt, r["jobs"], orphans)
    bootinfo.update(fn)
    if say.get("text"):
        _log(cfg, say["text"])
        _notify(cfg, say["text"])
        return [say["text"]]
    return []


def summary(bt, entries, orphans):
    """`restart <iso>: N jobs resumed, M waiting (<why>), K capped; orphan plans: <ids>`, or None when nothing."""
    n = sum(1 for e in entries if _counts(e.get("result")))
    waits = [e["result"][len("waiting: "):] for e in entries if str(e.get("result", "")).startswith("waiting")]
    k = sum(1 for e in entries if e.get("result") == "capped")
    if not (n or waits or k or orphans):
        return None
    why = sorted({w.split(";")[0].split(" (")[0][:60] for w in waits})
    return (f"restart {_iso(bt)}: {n} jobs resumed, {len(waits)} waiting" + (f" ({', '.join(why)})" if why else "")
            + f", {k} capped; orphan plans: {', '.join(orphans) or 'none'}")


def _dry(cfg, bt):
    d, t = bootinfo.read(), _now()
    why, go = hold_state(d, bt, t)
    if why is None and _num(d.get("hold_until")) is None and not go:
        why = f"hold window until {_hhmm(t + float(cfg.get('boot_hold_min', HOLD_MIN)) * 60)} (first pass)"
    cands, done = collect(bt, cfg)
    out = [f"recover --dry-run: boot {_iso(bt)}" + (f"; waits: {why}" if why else "")]
    for c in _order(cands, cfg):
        hw = _health(c, cfg)
        out.append(f"  would resume {c['key']} (lost job {c['job'].id})" + (f"; {hw}" if hw else ""))
    out += [f"  {e['task']} (lost job {e['lost_job']}): {e['result']}" for e in done]
    return out if (cands or done) else out + ["  nothing lost by the restart"]


# --- outputs -------------------------------------------------------------------------------------------------------
def _log(cfg, text):
    try:
        from . import logs
        logs.write(text[:logs.MSG_CHARS], repo=str(config.repo_root()), level="warn", source="ccbridge",
                   cfg=cfg, by="board")
    except Exception:  # noqa: BLE001 - the log is best effort
        pass


def _notify(cfg, text):
    try:
        from . import runner
        runner.notify(cfg, "ccbridge", text)
    except Exception:  # noqa: BLE001
        pass


def spawn_boot(cfg=None):
    """The board start: a detached `python -m ccbridge recover --source boot` (new session, no pipes) unless this boot
    is settled or recover is off. Its environment: mergeq's runner's (no session marker, kill tag or API key).
    -> its pid or None. Never raises (the board server keeps serving)."""
    try:
        from . import ledgerio, mergeq, termlaunch
        cfg = config.load() if cfg is None else cfg
        bt = bootinfo.boot_ts()
        if not cfg.get("recover_after_boot", True) or bt is None or settled(bootinfo.read(), bt):
            return None
        drop = set(termlaunch.SESSION_MARKERS + termlaunch.API_KEYS + ledgerio.PANE_VARS + mergeq.GUARDED)
        env = {k: v for k, v in os.environ.items() if k not in drop}
        env["PYTHONPATH"] = os.pathsep.join(x for x in (str(config.repo_root()), env.get("PYTHONPATH")) if x)
        config.home().mkdir(parents=True, exist_ok=True)
        with open(config.home() / "recover.log", "ab") as log:
            p = subprocess.Popen([sys.executable, "-m", "ccbridge", "recover", "--source", "boot"],
                                 cwd=str(config.home()), stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=env,
                                 start_new_session=True)
        return p.pid
    except Exception:  # noqa: BLE001
        return None


# --- board items ---------------------------------------------------------------------------------------------------
def _item(kind, task, sig, line):
    return {"id": f"recover:{kind}:{task}", "kind": "recover", "task": task, "status": "recover", "attention": line,
            "waits_for_finish": False, "signals": [sig], "lines": {sig: line}}


def board_items(ts=None):
    """NEEDS YOU items: `cardslot:<card>` (`card_slot.items`), `recover:capped:<task>`, `recover:refused:<task>`, `recover:waits:<task>:<hold>` and one
    `recover:held:<boot>` while the boot's hold / guards keep jobs waiting. Never fails the board."""
    try:
        out, ts = card_slot.items(config.load()), tasks.all_tasks() if ts is None else ts
        for t in ts:
            c = t.data.get("recover")
            if not isinstance(c, dict) or not (c.get("capped") or str(c.get("result", "")).startswith("refused")):
                continue
            lj = t.last_job
            if lj is None or lj.id != c.get("job") or t.status() in tasks.FINAL:
                continue
            if c.get("capped"):
                line = (f"{t.id}: lost again after an automatic resume (restart at {_iso(c['boot'])}): continue by "
                        f"hand (`ccbridge task continue {t.id}`) or split it")
                out.append(_item("capped", t.id, f"recover:capped:{t.id}:{c['job']}", line))
            else:
                out.append(_item("refused", t.id, f"recover:refused:{t.id}:{c['job']}",
                                 f"{t.id}: not resumed after the restart: {c['result'][len('refused: '):]}"))
        d = bootinfo.read()
        r = d.get("recover") if isinstance(d.get("recover"), dict) else {}
        bt = r.get("boot_ts")
        waiting = any(str(e.get("result", "")).startswith("waiting") for e in r.get("jobs") or [])
        if not waiting or not bootinfo.same_boot(bt, bootinfo.boot_ts()):       # sysctl only while something waits
            return out
        guards = set()
        for e in r.get("jobs") or []:
            res = str(e.get("result", ""))
            if not res.startswith("waiting: "):
                continue
            w = res[len("waiting: "):]
            if "health check failed" in w:
                hold = w.split(":")[0]
                out.append(_item("waits", f"{e['task']}:{hold}", f"recover:waits:{e['task']}:{hold}:{int(bt)}",
                                 f"{e['task']}: waits for {hold} ({w[len(hold) + 2:]}) before resuming"))
            elif not w.startswith(("hold window", "spacing", "paused since", "ccbridge is paused")):
                guards.add(w.split(";")[0])
        if guards:
            g = "; ".join(sorted(guards))
            out.append(_item("held", str(int(bt)), f"recover:held:{int(bt)}:{g}",
                             f"automatic start of lost jobs held: {g}; `ccbridge recover --go` to start now"))
        return out
    except Exception:  # noqa: BLE001 - a view: the board shows the rest
        return []
