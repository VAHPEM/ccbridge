# -*- coding: utf-8 -*-
"""The intended-running record of the Terminal panes (task t1210-165853; tmux-continuum's save): which panes should
be running, read by `termrestore` after a machine restart. `<home>/term/intended.json` {"<key>#<pane>": {"key", "repo",
"pane", "at", "watch", "unwatched", "woken" (`termasleep.note`)}}, written under `intended.lock` (atomic `jobs.write_json`).

- Added by every `termsess.start` that leaves a host running (`note("add")`): the page's Start / Restart, the
  auto-start when a repo is opened, a rules / context restart, `repo rename`'s restart, a restore; never a Eureka
  (7, `e:<owner>`: G-13, not restored past the memory guard). The Overview pane is: `"<key>#ov"`.
- Dropped only by a deliberate stop (`note("drop")`): Ve's Stop (`termrestart.page_stop`), a close
  (`termsess.forget`: the page's Close, Eureka's close and idle reap; "kept" drops nothing), `repo delete`
  (`drop_repo`, once the folder moved) and `repo forget`. `repo rename` moves its entries (`move`).
- Left by a rules restart (stop + start) and by a host that dies (shutdown signal, crash, power loss).
- `seed()` (board start) adds the panes running then; `save_watch()` keeps each Claude pane's "watch armed" flag
  (no process is left to scan after a crash) and `unwatched`: since when, as sampled, no watch of it runs while a task
  of its own has ended or waits for it (`termwait.no_watch` shows it). Every writer here never raises.
  `start_sampling()`: its own thread, so a held, waiting or switched off restore never stops the samples.
- `catch_up()`: the first message of a pane the machine's restart ended, for the restore (`termrestore._claude`) and the
  page's Start before it (`page_catch_up`); owed until a start succeeded (`start_owing`). Standard library only."""
import json
import os
import re
import stat
import sys
import threading
import time
from pathlib import Path

from . import config

NAME, LOCK = "intended.json", "intended.lock"
LEFT_MAX = 4096                     # bytes of a `rearm.json` that are read: ccbridge writes about 100
ID, IDS_MAX = re.compile(r"t\d{4}-\d{6}(?:-[a-z0-9-]{1,80})?"), 12      # the ids a first message may name
OVERVIEW = "ov"                     # = eureka_ids.OVERVIEW: recorded and restored like a Claude pane
SAVE_S = 120.0                      # seconds between two samples of `save_watch`
_now, _sleep = time.time, time.sleep


# --- what a start really began ------------------------------------------------------------------------------------------
def renamed(prelude, how=b"new conversation"):
    """The line between the old output and the new session (`termrestart._sep`, the last one in `prelude`) says `how`; what is above it stays."""
    at = max(prelude.rfind(b"--- ccbridge "), 0) if prelude else 0
    return prelude and prelude[:at] + prelude[at:].replace(b"same conversation", how)


def began(argv, prelude):
    """By the command that starts: -> (started.json's `talk`: "resumed", "new", None: not told, `prelude` that says no other). A restart that
    asked for the old conversation gets a new one when its account is another now, or when it is not there any more."""
    talk = "resumed" if "--resume" in argv else "new" if "--session-id" in argv else None
    return talk, renamed(prelude) if talk == "new" else prelude


def stamp(d):
    """Which started.json is in pane dir `d`: another one after each start that got as far as writing it."""
    try:
        st = os.stat(Path(d) / "started.json")
        return st.st_ino, st.st_mtime_ns
    except OSError:
        return None


def mode(d, asked, before=False):
    """`asked` ("resume", ...) as `restarts.jsonl` names it after the start of the pane in dir `d`. `before`: the `stamp` from before a start
    that may have failed: the same one still there tells of an earlier start, so what was asked for stays."""
    if before is not False and before == stamp(d):
        return asked
    try:
        with open(Path(d) / "started.json", encoding="utf-8") as fh:
            return "new" if asked == "resume" and json.load(fh).get("talk") == "new" else asked
    except (OSError, ValueError, AttributeError):
        return asked


def _warn(what, e):
    print(f"termrecord: {what}: {type(e).__name__}: {e}", file=sys.stderr)


def record_path():
    return config.home() / "term" / NAME


def _ok(e):
    return (isinstance(e, dict) and isinstance(e.get("key"), str) and isinstance(e.get("repo"), str)
            and (type(e.get("pane")) is int and 0 <= e["pane"] <= 6       # 7: a Eureka, never restored (G-13)
                 or e.get("pane") == OVERVIEW))                            # the Overview pane "ov" (overview_pane)


def _pane(pane):
    return OVERVIEW if pane == OVERVIEW else int(pane)


def read_record():
    """{rid: entry} (well-formed entries only); {} when missing or broken. Never creates anything."""
    try:
        with open(record_path(), encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in doc.items() if _ok(v)} if isinstance(doc, dict) else {}


def _edit(fn, adds=False):
    from . import jobs, termsess
    if not adds and not record_path().exists():     # nothing to drop or move: creates nothing (no term/ dir)
        return {}
    d = termsess.term_dir()
    with jobs.locked(d / LOCK):
        rec = read_record()
        before = json.dumps(rec, sort_keys=True)
        fn(rec)
        if json.dumps(rec, sort_keys=True) != before:
            jobs.write_json(d / NAME, rec)
    return rec


def rid(key, pane):
    return f"{key}#{_pane(pane)}"


def _put(rec, key, repo, pane):
    old = rec.get(rid(key, pane)) or {}
    rec[rid(key, pane)] = dict(old, key=key, repo=os.path.realpath(str(repo)), pane=_pane(pane), at=_now())


def note(op, key, repo, pane, result=None):
    """A start ("add": only when `result` is "running") or a deliberate stop ("drop": unless "kept"). Never raises.
    -> `result`, so a caller wraps its own return value. A Eureka (7, `e:<owner>`) is never recorded: a reboot never
    restores Eurekas past the memory guard (G-13); Ve or tick reopens them."""
    from . import eureka_ids
    try:
        if eureka_ids.kind(pane) == "eureka":
            return result
        if op == "add" and result == "running":
            _edit(lambda r: _put(r, key, repo, pane), adds=True)
        elif op == "drop" and result != "kept":
            _edit(lambda r: r.pop(rid(key, pane), None))
    except Exception as e:  # noqa: BLE001 - the record never breaks a start or a stop
        _warn(f"{op} pane {pane}", e)
    return result


def _keys(paths):
    from . import termrepos
    return {k for p in paths for q in {p, os.path.realpath(p)} for k in termrepos.pane_keys(q)}


def drop_repo(paths):
    """`repo delete` (its folder moved) / `repo forget`: every entry of the repo, under any spelling. Never raises."""
    try:
        keys, reals = _keys(paths), {os.path.realpath(p) for p in paths}
        _edit(lambda r: [r.pop(k) for k, e in list(r.items()) if e["key"] in keys or e["repo"] in reals])
    except Exception as e:  # noqa: BLE001
        _warn("drop repo", e)


def move(spellings, dest):
    """`repo rename` done: its entries move to `dest`, same key form (as `termrestart.after_rename`). Never raises."""
    from . import termrepos
    new = termrepos.pane_keys(dest)

    def edit(r):
        for k, e in list(r.items()):
            idx = next((termrepos.pane_keys(s).index(e["key"]) for s in spellings
                        if e["key"] in termrepos.pane_keys(s)), None)
            if idx is not None:
                del r[k]
                r[rid(new[idx], e["pane"])] = dict(e, key=new[idx], repo=os.path.realpath(dest))
    try:
        _edit(edit)
    except Exception as e:  # noqa: BLE001
        _warn("move", e)


def seed():
    """Add every pane running now (its host alive by `ps`), so the first reboot after this code lands works too."""
    from . import eureka_pane, termrepos, termsess
    if not record_path().parent.is_dir():   # no pane ever ran here: nothing to seed, and a read creates no term/ dir
        return []
    paths = set(termrepos.known_paths()) | {rp for rp, _ in eureka_pane.open_panes()}
    found = []
    for p in sorted(paths):
        for key in termrepos.pane_keys(p):
            for pane in termsess.PANES:
                if termsess.kind(pane) == "eureka":
                    continue                    # never restored (see `note`)
                d = termsess.pane_path(key, pane)
                st = termsess.read_state(d)
                if st.get("state") == "running" and termsess._lives(termsess._host(st), d) is True:
                    found.append((key, st.get("repo") if isinstance(st.get("repo"), str) else p, pane, st, d))
    try:                            # the Overview pane (one per machine, its pseudo-repo is no Terminal repo)
        from . import overview_ids
        key, d = overview_ids.key(), overview_ids.pane_dir()
        st = termsess.read_state(d)
        if st.get("state") == "running" and termsess._lives(termsess._host(st), d) is True:
            found.append((key, str(overview_ids.home()), OVERVIEW, st, d))
    except Exception as e:  # noqa: BLE001 - the others are still seeded
        _warn("seed overview", e)
    added = []

    def edit(r):                    # looked at again under the lock: a Stop drops (after its host is gone) under it
        for k, rp, n, st, d in found:
            if rid(k, n) not in r and termsess._lives(termsess._host(st), d) is True:
                _put(r, k, rp, n)
                added.append((k, rp, n))
    if found:
        _edit(edit, adds=True)
    return added


def save_watch():
    """Record, for each running Claude pane, whether its `ccbridge watch` is armed (read after a crash), and since when
    its own ended or waiting task has nobody watching (`unwatched`; what cannot be read changes nothing)."""
    from . import termasleep, termscan, termsess, termwait
    rec, flags, bare = read_record(), {}, {}
    with termscan.one_table():
        for k, e in rec.items():
            d = termsess.pane_path(e["key"], e["pane"])
            st = termsess.read_state(d)
            if termsess.kind(e["pane"]) in ("claude", "overview") and st.get("state") == "running" \
                    and termsess._lives(termsess._host(st), d) is True:       # gone (a crash) or unknown: kept
                got = termscan.scan(d)
                if got is not None:
                    flags[k] = bool(got["watch"])
                    if termsess.kind(e["pane"]) == "claude":
                        bare[k] = d if termscan.armed(d) is False else None
    try:
        marked = termasleep.marked(rec)
        waits = termwait.waiting_events(list({d for d in (*bare.values(), *marked.values()) if d}))
    except Exception as e:  # noqa: BLE001 - unknown: `unwatched` stays as it is
        _warn("waiting work", e)
        bare, waits, marked = {}, {}, {}

    def edit(r):
        for k, f in flags.items():
            if k in r:
                r[k]["watch"] = f
        for k, d in bare.items():
            if k in r and waits.get(d):
                r[k].setdefault("unwatched", _now())
            elif k in r:
                r[k].pop("unwatched", None)
        for k, d in marked.items():         # started again for an event that waits no more: the next one is new
            left = termasleep.still((r.get(k) or {}).get("woken"), waits.get(d))
            if k in r and left != r[k].get("woken"):
                r[k]["woken"] = left
    after = {k: dict(e) for k, e in rec.items()}
    edit(after)
    if after != rec:
        _edit(edit)


def _sample():
    while True:
        try:
            save_watch()
        except Exception as e:  # noqa: BLE001 - the next sample tries again
            _warn("save", e)
        _sleep(SAVE_S)


def start_sampling():
    """`save_watch` now and every `SAVE_S`, in a daemon thread of the board server. Before a boot's restore too: a pane
    that does not run is left as recorded, and a running one is never restored, so the restore reads the same flags."""
    th = threading.Thread(target=_sample, name="termrecord", daemon=True)
    th.start()
    return th


def open_of(idents):
    """{identity: [open task or plan]} of the orchestrators `idents`, by the owner `ccbridge orch list` lists each under
    (`orch_aware.owner_of`). May raise."""
    from . import orch_aware, tasks, watch_round
    out = {}
    with watch_round.one():             # one `ps`; store on: all documents in one answer
        for t in tasks.all_tasks():
            who = orch_aware.owner_of(t)
            if who in idents and t.status() not in tasks.FINAL:
                out.setdefault(who, []).append(t)
    return out


def open_work(d):
    """-> [open task or plan] of the orchestrator identity of pane dir `d` (`<repo>/p<N>`, `orch_ident.pane_of_dir`),
    as `open_of`; [] when it cannot tell."""
    try:
        from . import orch_ident
        hit = orch_ident.pane_of_dir(d)
        if not hit or orch_ident.is_unknown(hit[0]):
            return []
        return open_of({hit[0]}).get(hit[0], [])
    except Exception as e:  # noqa: BLE001 - owners unreadable: no wake-up message, the start goes on
        _warn("owners", e)
        return []


def owns_open(d):
    """Does the pane in dir `d` own an open task or plan, or does a question of it wait (`askq_wait`)? False when it cannot tell."""
    from . import askq_wait
    return bool(open_work(d)) or askq_wait.pane_waits(d)


def watch_args(d):
    """The arguments " --plan ID --task ID ..." for what the pane in dir `d` owns open (a task of an own plan comes with the plan),
    "" when nothing, more than `IDS_MAX`, or an id not of ccbridge's own form (`ID`): the bare watch then covers all the pane's own work (`watch_own`)."""
    from . import askq_wait
    return args_of(open_work(d), askq_wait.plans_of(d)) if d else ""


def args_of(work, asking=()):
    """`watch_args` of the open tasks and plans `work`, and of the plans `asking` whose question or answer waits."""
    plans = sorted({t.id for t in work if t.data.get("mode") == "plan"}.union(asking))
    alone = sorted(t.id for t in work if t.data.get("mode") != "plan" and t.data.get("plan") not in plans)
    ids = [("--plan", i) for i in plans] + [("--task", i) for i in alone]
    return "".join(f" {f} {i}" for f, i in ids) if len(ids) <= IDS_MAX and all(ID.fullmatch(i) for _f, i in ids) else ""


def go_on(d=None, brief=False):
    """What a pane ccbridge started again does next, in its first message: catch up, arm one watch over what it owns
    (`watch_args`), continue; in a pause only look; before all that the answers of Ve it has not taken. `brief`: continue / only look, no catch up."""
    from . import pause
    try:
        halt = pause.peek(config.load())
    except Exception as e:  # noqa: BLE001 - unknown: `tick` and every start ask the pause themselves
        halt = _warn("pause", e)
    look = "ccbridge is paused: only look, start and continue no work until the pause ends."
    from . import askq_wait
    told = askq_wait.first(d) if d else ""
    if brief:
        return told + (look if halt else "Continue where you were.")
    return (f"{told}Run `ccbridge tick --wait 0` once to catch up, start one `ccbridge watch --once{watch_args(d and Path(d))}` "
            f"in the background again (Bash run_in_background) as your rules say"
            + (f". {look}" if halt else ", then continue where you were."))


def _num(x):
    return x if type(x) in (int, float) and 0 <= x < 1e11 else None       # a time; not NaN, not an overflow


def _left(d):
    """THE reader of `rearm.json` in pane dir `d`: its content, {} when the file is there but says nothing readable,
    None when there is none, or when a host of the pane ran after the failed start that left it (`start_owing`):
    told by now. The pane can write the file: a regular one of at most `LEFT_MAX` bytes, never a block,
    never an exception."""
    from . import termrestart, termsess
    try:
        fd = os.open(str(d / termrestart.REARM), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError:
        return {}
    try:
        raw = os.read(fd, LEFT_MAX + 1) if stat.S_ISREG(os.fstat(fd).st_mode) else b""
        doc = json.loads(raw) if len(raw) <= LEFT_MAX else {}
    except (OSError, ValueError, RecursionError):
        doc = {}
    finally:
        os.close(fd)
    doc = doc if isinstance(doc, dict) else {}
    at = _num(doc.get("at"))
    if at is not None and (doc.get("owed") is True or "boot" in doc):       # a stop's file has neither: it stays
        st = termsess.read_state(d)
        if any((_num(st.get(k)) or 0) > at for k in ("started", "ended")):
            return None
    return doc


def watch_left(d):
    """-> (does `rearm.json` say that the watch of the pane in dir `d` ended with its session?, when the question was
    asked that a failed start left open, or None)."""
    doc = _left(d)
    return (False, None) if doc is None else (doc.get("armed") is not False, _num(doc.get("asked")))


def owed(d):
    """What the machine's restart still owes the pane in dir `d`, as `start_owing` left it: {"boot", "armed", "mid", "owns",
    "asked"}; None: nothing, or a host of the pane ran since. Only times and yes / no are taken from the file."""
    doc = _left(d) or {}
    boot = _num(doc.get("boot"))
    if boot is None or _num(doc.get("at")) is None:
        return None
    return dict({k: doc.get(k) is True for k in ("armed", "mid", "owns")}, boot=boot, asked=_num(doc.get("asked")))


def catch_up(d, pane, bt, watch):
    """-> (first message or None, what it was made from, for `start_owing`; its "asked": when the unanswered question
    was asked or None) of the Claude pane in dir `d` that the restart at `bt` ended (`termrestore.classify`: pending),
    or that a failed start still owes it (`owed`); `watch`: the record's flag. Read before the start."""
    from . import termrestart, termrestore
    o = owed(d)
    if o is None:
        act, asked = termrestart._json(d / "activity.json"), termrestart._asked(d)
        armed = bool(watch) or watch_left(d)[0]
        mid = bool(act) and bool(termrestart._turn(act, d))
        o = {"boot": bt, "armed": armed, "mid": mid, "asked": asked, "owns": not armed and owns_open(d)}
    return termrestore.first_message(pane, o["boot"], o["armed"], o["mid"], o["asked"], o["owns"], d), o


def page_catch_up(key, pane):
    """The page's Start: `catch_up` of a pane still recorded as running (Ve's Stop drops it) that the restore would
    start now, or whose start failed since; a host started since this boot is no such pane, so it is told once,
    whichever path comes first. Else (also when the boot time or `ps` cannot tell) the re-arm message when a stop
    left `rearm.json`, else (None, {}). Never raises: the start goes on."""
    from . import termrestart, termrestore, termsess
    d = termsess.pane_path(key, pane)
    try:
        e = read_record().get(rid(key, pane))
        bt = termrestore._bi().boot_ts() if e else None
        if e and (owed(d) or bt is not None and termrestore.classify(e, bt)[0] == "pending"):
            return catch_up(d, pane, bt, e.get("watch"))
    except Exception as e:  # noqa: BLE001
        _warn(f"catch up pane {pane}", e)
    doc = _left(d)
    if doc is None or _num(doc.get("boot")) is not None:            # "boot": the restart's, and Ve stopped it since
        return None, {}
    asked = termrestart._asked(d) or _num(doc.get("asked"))
    armed = doc.get("armed") is not False           # False: a failed start left only the open question
    return termrestart.rearm(pane, "by Ve, from the page", asked, d) if armed else None, {"armed": armed, "asked": asked}


def start_owing(d, what, go):
    """`go()`, a `termsess.start` of the pane in dir `d` whose first message was made from `what` (`page_catch_up`).
    When it failed after the pane's files went, or its child ended at once, nobody read that message: `rearm.json`
    (marked "owed") says so until a host of the pane ran (`_left`). A start refused before that changes nothing.
    -> `go`'s result."""
    from . import ptyhost, termrestart, termsess

    def files():
        return termsess.read_state(d).get("started"), (d / termrestart.REARM).exists()
    before, got = files(), None
    try:
        got = go()
        return got
    finally:
        if (got == "exited" or got is None and files() != before) and any(
                (what or {}).get(k) for k in ("armed", "mid", "owns", "asked")):
            try:
                ptyhost.write_json(str(d / termrestart.REARM), dict(what, at=time.time(), owed=True))
            except OSError as e:
                _warn("owed message", e)
