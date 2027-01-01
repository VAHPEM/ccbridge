# -*- coding: utf-8 -*-
"""After a restart of the computer, every pane that was running comes back (task t1210-165853; design: scratch
restart-recovery-1210 `## Panes at boot`, `### Guards`). Prior art: tmux-resurrect + tmux-continuum.
- **The record** (`termrecord`): the panes that should be running; `seed()` at board start. **The restore**
  (`run_once`, the board server's one-shot thread `start_once`; config `restore_panes`): at the first board start of a
  boot, boot.json `panes` = {"boot_ts", "first_seen", "loop", "queue": [{key, repo, pane, state, why}], "waiting",
  "done"}; a later start in the same boot only goes on with what is pending. Restored: host gone and started before
  this boot (`ps` cannot tell: looked at again, never restored blind, "held" after GIVE_UP_S until `go`; ended by
  itself, exit >= 0, ENDED_SELF_S before the shutdown: was not running). Most recently active first. Claude panes 1-6
  resume their conversation and prefs (summary at `pane_resume_max_tokens`, resume when the handoff fails); Eureka
  through its open path (wiring guard, `server_open`); the shell fresh. First message (fixed text + ISO time,
  positional argv): the re-arm text when its watch was armed, one line when mid-turn or idle owning open work
  (`termrecord.owns_open`); none for an idle pane owning nothing.
- **Guards** (design G1-G3, G5's mode rule; top-level boot.json `hold_until`, `held` {by, ts, why} and `go` {by,
  ts} are shared with recover's): nothing before `hold_until` (first sight + `boot_hold_min`), announced once (one
  notification, one Log-tab line); `held` -> nothing; a boot loop (`bootinfo.loop_guard`) -> no pane until `go`;
  no wait for a test suite (Ve, 11 Dec 2026); `bootinfo.memory_ok` False / None -> wait WAIT_S, held after GIVE_UP_S
  (skipped after `go`); `boot_start_spacing_s` between two starts; Stop all -> nothing until Restart all. `go(by)`
  (refused while stopped) clears `held`, ends the hold window, lifts the loop and memory guards for this boot. Lists
  (`status()`, `term restore --dry-run`): only panes not running."""
import datetime
import importlib
import os
import threading
import time

from . import bootinfo as _boot, config, siblings, startturn, termrecord

HOLD_MIN, SPACING_S, WAIT_S, POLL_S, GIVE_UP_S = 3, 120, 60.0, 15.0, 30 * 60.0   # config `boot_hold_min`, ...
HANDOFF_POLL_S, DUE_S = 5.0, 120.0
ENDED_SELF_S = (300.0, 86400.0)       # ended by itself this long before the shutdown: known / guessed shutdown
CCB = siblings.launcher() + " term restore"
bootinfo = None                       # bootinfo's contract; tests inject a fake
_sleep, _now = time.sleep, time.time
_one = threading.Lock()               # one restore pass per process
_warn = termrecord._warn


def _bi():
    return bootinfo if bootinfo is not None else importlib.import_module("ccbridge.bootinfo")


def _num(x):
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def _hhmm(ts):
    return datetime.datetime.fromtimestamp(ts).strftime("%H:%M")


def _iso(ts):
    return datetime.datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


# --- which panes --------------------------------------------------------------------------------------------------
def classify(e, bt):
    """-> ("pending", "") to restore, ("skipped", why), or (None, why): `ps` could not tell (look again)."""
    from . import termsess
    if not os.path.isdir(e["repo"]):
        return "skipped", "its folder is gone"
    d = termsess.pane_path(e["key"], e["pane"])
    st = termsess.read_state(d)
    if not st:
        return "skipped", "no pane state"
    lives = termsess._lives(termsess._host(st), d)
    if lives is None:
        return None, "ps could not tell whether its host runs"
    if lives:
        return "skipped", "already running"
    if st.get("repo") not in (None, e["repo"]):
        return "skipped", "its pane dir serves another path"
    started, ended, code, bt = _num(st.get("started")), _num(st.get("ended")), st.get("exit_code"), _boot.wall(bt)
    if started is None or bt is None or started >= bt or (ended is not None and ended >= bt):
        return "skipped", "its host started or ended after this boot (a crash, not the restart)"
    if st.get("state") == "exited" and type(code) is int and code >= 0 and ended is not None \
            and ended < _shutdown(bt, ended):
        return "skipped", "it had ended by itself before the restart"
    return "pending", ""


def _shutdown(bt, ended):
    """-> the shutdown (the machine may stay off for hours) less its slack: newest `ended` before the boot of a recorded
    pane the shutdown stopped (state "stopped" or a signal's code) - 5 min, else of any recorded pane - 1 day."""
    from . import termsess
    sts = [termsess.read_state(termsess.pane_path(e["key"], e["pane"])) for e in termrecord.read_record().values()]
    sig = [_num(st.get("ended")) for st in sts if st.get("state") == "stopped"
           or (type(st.get("exit_code")) is int and st["exit_code"] < 0)]
    x, y = (max([t for t in ends if t is not None and t < bt], default=None)
            for ends in (sig, [_num(st.get("ended")) for st in sts]))
    return x - ENDED_SELF_S[0] if x else (y or ended) - ENDED_SELF_S[1]


def _active(e):
    from . import termsess
    d = termsess.pane_path(e["key"], e["pane"])
    ts = [_num(termsess.read_state(d).get("started")) or 0.0]
    for n in ("replay.bin", "activity.json", "input.json"):
        try:
            ts.append(os.stat(d / n).st_mtime)
        except OSError:
            pass
    return max(ts)


def _queue(bt):
    out = []
    for e in sorted(termrecord.read_record().values(), key=_active, reverse=True):
        if e["pane"] == termrecord.OVERVIEW:        # its tab is gone: nothing on the board shows or stops that pane
            continue
        state, why = classify(e, bt)
        out.append({"key": e["key"], "repo": e["repo"], "pane": e["pane"], "state": state or "pending",
                    "why": why, "watch": bool(e.get("watch")), "at": None})
    return out


def _mine(d, bt):
    p = d.get("panes")
    return p if isinstance(p, dict) and importlib.import_module("ccbridge.bootinfo").same_boot(p.get("boot_ts"), bt) else None


def _this_boot(x, bt):
    return x if isinstance(x, dict) and bt is not None and (_num(x.get("ts")) or 0) >= _boot.wall(bt) else None


def _hold_until(d, bt):
    hu = _num(d.get("hold_until"))
    return hu if hu is not None and bt is not None and hu >= _boot.wall(bt) else None


# --- starting one pane --------------------------------------------------------------------------------------------
def first_message(pane, bt, armed, mid, asked=None, owns=False, d=None):
    """Fixed text, the boot's ISO time, own ids (`d`). None: an idle pane without a watch, owning nothing open."""
    from . import termrestart
    when = _iso(bt)
    extra = " It was in the middle of a turn when the computer went down." if mid else ""
    if armed or mid and owns:
        return termrestart.rearm(pane, f"the computer restarted at {when}", asked, d) + extra
    head = f"[ccbridge] The computer restarted at {when}; ccbridge started this pane again with the same conversation."
    return (f"{head}{extra} {termrecord.go_on(d, brief=True)}" if mid else f"{head} Your open tasks' jobs may "
            f"have been cut: read your notes. {termrecord.go_on(d)}" if owns else None)


def _handoff(d, repo, sid):
    from . import termhandoff
    if not sid:
        return "", "no conversation id"
    try:
        ask = termhandoff.start(d, repo, sid, _now())
    except OSError as e:
        return "", f"{type(e).__name__}: {e}"
    if not ask.get("nonce"):
        return "", ask.get("error") or "not started"
    while True:
        state = termhandoff.poll(d, ask, _now())
        if state != "running":
            break
        _sleep(HANDOFF_POLL_S)
    return (termhandoff.read(d, ask) if state == "done" else ""), state


def _claude(cfg, item, bt):
    from . import termctx, termhandoff, termrestart, termsess
    key, repo, pane = item["key"], item["repo"], item["pane"]
    d = termsess.pane_path(key, pane)
    note_, what = termrecord.catch_up(d, pane, bt, item.get("watch"))      # the page's Start sends the same
    tokens = termctx.usage(repo, pane).get("context_tokens")
    spec, how = {"mode": "resume"}, "resume"
    if isinstance(tokens, int) and tokens >= int(cfg.get("pane_resume_max_tokens", 150000)):
        text, why = _handoff(d, repo, termctx.session_id(repo, pane))
        if text:
            msg = termrestart.handoff_message(termhandoff.path(d), text, "the computer restarted")
            spec, how = {"mode": "summary", "handoff": msg}, "summary"
        else:
            how = f"resume (no handoff: {why})"
    if spec["mode"] == "summary" and classify(item, bt)[0] != "pending":   # the page started it meanwhile
        return "already running", "the handoff was written; the pane was started meanwhile"
    if note_:
        spec["message"] = note_
    sep = termrestart._sep("Computer restarted", "same conversation" if spec["mode"] == "resume" else
                           "new conversation with a handoff summary")
    got = termrecord.start_owing(d, what, lambda: termsess.start(
        key, repo, pane, prelude=termsess.replay(key, pane) + sep, restart=spec, asked=what["asked"]))
    termrestart.log({"at": _now(), "repo": repo, "pane": pane, "reason": "Computer restarted", "mode": termrecord.mode(d, spec["mode"]),
                     "context_tokens": tokens, "result": got})
    return got, how


def start_pane(cfg, item, bt):
    """Start one restorable pane its own way. -> (state "started" | "failed", why)."""
    from . import termsess
    key, repo, pane = item["key"], item["repo"], item["pane"]
    try:
        if pane == termsess.EUREKA_PANE:                # its open path's guard: never into worker wiring
            from . import eureka_pane
            with eureka_pane.guard_lock():
                why = eureka_pane.wait_reason(repo)
                if why is not None:                     # tick opens it once the wiring is gone
                    return "skipped", f"Eureka pane waits: {eureka_pane.mark_waiting(repo, why)}"[:300]
                got, how = eureka_pane.server_open(key, repo), "Eureka open"
                eureka_pane.clear_waiting(repo)
        elif pane == 0:
            got, how = termsess.start(key, repo, 0), "fresh shell"
        else:
            got, how = _claude(cfg, item, bt)
    except Exception as e:  # noqa: BLE001 - one pane failing never keeps the others stopped
        return "failed", f"{type(e).__name__}: {e}"[:300]
    return ("started" if got in ("running", "already running") else "failed"), f"{how}: {got}"


# --- the pass -----------------------------------------------------------------------------------------------------
def _log(cfg, text, level="warn"):
    try:
        from . import logs
        logs.write(text, repo=str(config.repo_root()), level=level, source="ccbridge",
                   cfg=cfg, by="board")
    except Exception as e:  # noqa: BLE001
        _warn("log", e)


def _announce(cfg, what, tail=""):
    """One Log-tab line. Only `what` is cut to the log's limit, never `tail`: it has the command; a very long path to it goes."""
    from .logs import MSG_CHARS
    tail = tail.replace(CCB, "ccbridge term restore") if len(CCB) > MSG_CHARS // 2 else tail
    room = MSG_CHARS - len(tail)
    _log(cfg, (what if len(what) <= room else what[:room - 1].rstrip() + "…") + tail)


def _first_sight(cfg, bi, bt):
    """Make this boot's `panes` record once (under boot.json's lock). -> the announcement (`_announce`'s what, tail), or None."""
    loop, lwhy = bi.loop_guard(cfg)
    made = {}

    def fn(d):
        if _mine(d, bt) is not None:
            return
        t = _now()
        if _hold_until(d, bt) is None:              # a `go` before the first sight: no hold window
            go = _this_boot(d.get("go"), bt)
            d["hold_until"] = go["ts"] if go else t + float(cfg.get("boot_hold_min", HOLD_MIN)) * 60
        d["panes"] = {"boot_ts": bt, "first_seen": t, "loop": lwhy if loop else None, "queue": _queue(bt),
                      "waiting": None, "done": False}
        made["n"] = sum(q["state"] == "pending" for q in d["panes"]["queue"])
        made["hu"] = d["hold_until"]
    bi.update(fn)
    if getattr(bi, "record_boot", None) and not [b for b in bi.read().get("boots") or [] if isinstance(b, dict)
                                                  and bi.same_boot(b.get("boot_ts"), bt)]:
        bi.record_boot(bt, None)                    # once: record_boot overwrites a listed boot's `clean`
    if not made.get("n"):
        return None
    if loop:
        return f"Computer restarted, like a crash loop ({lwhy})", f": {made['n']} panes stay stopped; {CCB} --go"
    return "Computer restarted", f": {made['n']} panes restart from {_hhmm(made['hu'])}; {CCB} --hold keeps them stopped"


def _set(bi, bt, fn):
    def wrap(d):
        p = _mine(d, bt)
        if p is not None:
            fn(d, p)
    return bi.update(wrap)


def _gate(cfg, bi, bt, d, t, last, waits):
    """-> (why it waits or None, seconds to sleep, a hold reason after GIVE_UP_S or None)."""
    p, hu = _mine(d, bt), _hold_until(d, bt)
    go = _this_boot(d.get("go"), bt)
    if hu is not None and t < hu:
        return f"hold window until {_hhmm(hu)}", min(POLL_S, hu - t), None
    held = _this_boot(d.get("held"), bt)
    if held:
        return f"held ({held.get('why') or 'by ' + str(held.get('by'))}); {CCB} --go starts them", POLL_S, None
    if p.get("loop") and not go:
        return f"boot loop ({p['loop']}); {CCB} --go starts them", POLL_S, None
    spacing = float(cfg.get("boot_start_spacing_s", SPACING_S))
    if last is not None and t < last + spacing:
        return "spacing between two starts", last + spacing - t, None
    from . import stopall
    if halt := stopall.line():          # Stop all: Restart all starts them (no give-up while it lasts)
        return halt, POLL_S, None
    if not go:
        ok, why = bi.memory_ok(cfg)
        if ok is not True:
            return _waiting(waits, "memory", f"memory: {why}" if ok is False else f"memory unknown: {why}", t)
    waits.pop("memory", None)
    if left := startturn.turn(spacing):
        return "spacing between two starts", left, None
    return None, 0, None


def _waiting(waits, guard, why, t):
    t0 = waits.setdefault(guard, t)
    if t - t0 >= GIVE_UP_S:
        waits.pop(guard, None)
        return why, 0, f"{why} for {int(GIVE_UP_S // 60)} min"
    return why, WAIT_S, None


def run_once(cfg=None):
    """The board start's restore pass (see the module doc). -> how it ended: "off", "busy", "no boot time", "done"."""
    cfg = config.load() if cfg is None else cfg
    if not cfg.get("restore_panes", True):
        return "off"
    if not _one.acquire(blocking=False):
        return "busy"
    try:
        return _run(cfg)
    finally:
        _one.release()


def _run(cfg):
    bi = _bi()
    try:
        termrecord.seed()
    except Exception as e:  # noqa: BLE001 - the restore still runs from what was recorded
        _warn("seed", e)
    bt, t0 = bi.boot_ts(), _now()
    while bt is None and _now() - t0 < GIVE_UP_S:
        _sleep(WAIT_S)
        bt = bi.boot_ts()
    if bt is None:
        _announce(cfg, "pane restore: the boot time stayed unknown (could not be read); no pane was restarted")
        return "no boot time"
    if said := _first_sight(cfg, bi, bt):
        _announce(cfg, *said)
    waits, last = {}, None
    while True:
        d, t = bi.read(), _now()
        p = _mine(d, bt)
        pend = [q for q in (p or {}).get("queue", []) if q.get("state") in ("pending", "starting")]
        if not pend:
            _set(bi, bt, lambda d, p: p.update(waiting=None, done=True))
            return "done"
        why, pause, hold = _gate(cfg, bi, bt, d, t, last, waits)
        if p.get("waiting") != why:
            _set(bi, bt, lambda d, p: p.update(waiting=why))
        if hold:
            _set(bi, bt, lambda d, p: d.update(held={"by": "termrestore", "ts": _now(), "why": hold}))
            _announce(cfg, f"pane restore held: {hold}", f"; {CCB} --go starts them")
            continue
        if why:
            _sleep(max(pause, 0.0))
            continue
        last = _step(cfg, bi, bt, pend[0]) or last


def _step(cfg, bi, bt, item):
    """Re-check one queued pane, claim it ("starting"), start it. -> the start time when one was started."""
    state, why = classify(item, bt)
    if state is None:
        item["tries"] = item.get("tries", 0) + 1
        if item["tries"] * WAIT_S < GIVE_UP_S:
            _upd(bi, bt, item, state="pending", why=why, tries=item["tries"])
            _sleep(WAIT_S)
            return None
        why = f"{why} for {int(GIVE_UP_S // 60)} min"          # held, never dropped: `go` re-queues it
        _upd(bi, bt, item, state="held", why=f"{why}; {CCB} --go starts it", tries=0)
        name = os.path.basename(item["repo"].rstrip("/"))[:60]
        _announce(cfg, f"pane restore held {name} pane {item['pane']}: {why}", f"; {CCB} --go starts it")
        return None
    if state == "skipped":
        _upd(bi, bt, item, state=state, why=why)
        return None
    _upd(bi, bt, item, state="starting", why="", at=_now())
    state, why = start_pane(cfg, item, bt)
    _upd(bi, bt, item, state=state, why=why, at=_now())
    return _now()


def _upd(bi, bt, item, **kw):
    def fn(d, p):
        for q in p.get("queue", []):
            if q.get("key") == item["key"] and q.get("pane") == item["pane"]:
                q.update(kw)
    _set(bi, bt, fn)


def _main(cfg):
    first = True
    while True:
        try:
            if first or _due():                     # the first pass, or panes `go` put back in the queue
                first = False
                run_once(cfg)
        except Exception as e:  # noqa: BLE001 - the board server keeps serving
            _warn("restore", e)
        _sleep(DUE_S)


def _due():
    bi = _bi()
    p = _mine(bi.read(), bi.boot_ts())
    return p is not None and any(q.get("state") in ("pending", "starting") for q in p.get("queue", []))


def start_once(cfg=None):
    """`term_server`: the restore pass in a daemon thread; None when off. The record's samples start either way."""
    termrecord.start_sampling()
    cfg = config.load() if cfg is None else cfg
    if not cfg.get("restore_panes", True):
        return None
    th = threading.Thread(target=_main, args=(cfg,), name="termrestore", daemon=True)
    th.start()
    return th


# --- the command's contract ---------------------------------------------------------------------------------------
def status():
    """-> {"boot_ts", "hold_until", "held", "waiting", "queue": [{repo, pane, state, why}], "started", "loop"}."""
    bi = _bi()
    bt = bi.boot_ts()
    d = bi.read()
    p, runs = _mine(d, bt) or {}, importlib.import_module("ccbridge.stopall_parts").pane_runs
    allq = p.get("queue", [])                           # running now (the page started it): no news; ps unsure: kept
    q = [{k: x.get(k) for k in ("repo", "pane", "state", "why")} for x in allq if not runs(x, False)]
    return {"boot_ts": bt, "hold_until": _hold_until(d, bt), "held": _this_boot(d.get("held"), bt),
            "waiting": p.get("waiting"), "queue": q, "started": sum(x.get("state") == "started" for x in allq),
            "loop": None if _this_boot(d.get("go"), bt) else p.get("loop")}   # loop guard, no `go`: only `go` starts


def hold(by):
    """Keep this boot's panes stopped (boot.json `held`). -> status()."""
    _bi().update(lambda d: d.update(held={"by": str(by), "ts": _now(), "why": f"held by {by}"}))
    return status()


def go(by):
    """Clear this boot's holds (held, the hold window, the loop and memory guards) and start now. -> status()."""
    from . import stopall
    stopall.refuse()                    # Stop all: only Restart all starts panes again
    bi, t = _bi(), _now()
    bt = bi.boot_ts()

    def fn(d):
        d.pop("held", None)
        d["go"] = {"by": str(by), "ts": t}
        if _hold_until(d, bt) is not None and d["hold_until"] > t:
            d["hold_until"] = t
        for q in (_mine(d, bt) or {}).get("queue", []):     # panes held after `ps` failed: looked at again
            if q.get("state") == "held":
                q.update(state="pending", why="", tries=0)
    bi.update(fn)
    return status()

