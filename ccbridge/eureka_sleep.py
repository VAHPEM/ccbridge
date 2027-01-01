# -*- coding: utf-8 -*-
"""A REQ that only waits gives its Eureka pane back (docs/design/EUREKA.md "Sleep and wake").

req.json `sleep` = {"at", "ts", "until", "until_ts", "why" (what wakes it), "handoff" ("handoffs/<n>.md"), "by"
("req sleep" | "req ask"), "seen": [item keys], "seen_ts" (when they were read), "woke": null | {"at", "ts", "what"},
"resumed": null | epoch}; every write goes through `eureka_store.update_req`. The record goes through three states:
- asleep (`asleep`): the REQ stays `working` / `input_required`, needs no pane, counts for no alarm and no slot;
- awake, waiting for its own fresh pane (`waits` and not `asleep`): `eureka_sched` queues it by its wake time;
- resumed: `eureka_pane.server_open` opened a pane for it (`resume`): an ordinary `working` REQ again.
A record that cannot be read is none at all: the REQ counts as awake, so it is never lost asleep.

Wake (`settle`, once per scheduler round, under sched.lock): an item key of `present` that was not there when it fell
asleep. `present` asks the builders of Eureka's own watch (`orch_reqitems.eureka_items`, `orch_board.task_view` /
`attention` / `signals`, `orch_reqbg.lines`), plus a background run that is gone without an event and without the waits for the
usage limit (nothing to do then); a key that went away leaves `seen`, so it counts again when it returns (as in `watch_cursor`).
`req reply` wakes at once. By time: `until`, else `NET` s after it fell asleep (`woke` derives that, also
without a round). `settle` also puts a REQ to sleep whose `req ask --handoff-file` is unanswered for `IDLE_CLOSE` s, once
its pane's turn has ended: `seen` is then what was there when it asked (the handoff knows no more), and only the conversation
that asked is put to sleep so (a later one did work that this handoff lacks: it saves its own with `req sleep`).

The handoff's text is for Eureka only: no list, line or prompt holds it, only its path. What woke it is named by an
item key of fixed characters (`_safe`), without a task's error text, never by a worker's words. Standard library only."""
import re
import time
from datetime import datetime

from . import eureka_store as store, jobs, repoid_now
from .orch_base import OrchestratorError

WORKED = ("working", "input_required")
NET = 86400.0                        # s a sleep without --until lasts at most
HANDOFF_MAX = 64 * 1024              # bytes
_HANDOFF = re.compile(r"handoffs/[0-9]{1,6}\.md")


def _num(x):
    ok = isinstance(x, (int, float)) and not isinstance(x, bool) and abs(x) < 1e11      # also: no nan, no inf
    return float(x) if ok else None


def _safe(text, n=120):
    return re.sub(r"[^A-Za-z0-9:._,/ -]", "", str(text))[:n]


def clock(ts):
    return time.strftime("%d %b %Y %H:%M", time.localtime(ts))


# --- reading (pure: `r` is a req.json) --------------------------------------------------------------------------
def raw(r):
    """The sleep record of `r` while no pane was opened for it since, whatever the REQ's state; else None, also for a
    record that cannot be read."""
    s = r.get("sleep")
    if not isinstance(s, dict) or s.get("resumed") is not None or _num(s.get("ts")) is None:
        return None
    w, seen = s.get("woke"), s.get("seen")
    if not isinstance(s.get("handoff"), str) or not _HANDOFF.fullmatch(s["handoff"]):
        return None
    if not isinstance(seen, list) or not all(isinstance(k, str) for k in seen):
        return None
    if any(s.get(k) is not None and _num(s[k]) is None for k in ("until_ts", "seen_ts")):
        return None
    if w is not None and not (isinstance(w, dict) and _num(w.get("ts")) is not None):
        return None
    return s


def waits(r):
    """`r` was put to sleep and no pane was opened for it since (asleep, or awake and queued for its pane)."""
    return r.get("state") in WORKED and raw(r) is not None


def woke(r, now=None):
    """(when, what) of the wake of a REQ that `waits`, else None (asleep, or never put to sleep)."""
    s = raw(r) if r.get("state") in WORKED else None
    if s is None:
        return None
    if s.get("woke"):
        return float(s["woke"]["ts"]), _safe(s["woke"].get("what") or "")
    until = _num(s.get("until_ts"))
    due = float(s["ts"]) + NET if until is None else until
    if (time.time() if now is None else now) < due:
        return None
    return due, "24 h without an event" if until is None else "the time it waited for"


def asleep(r, now=None):
    return waits(r) and woke(r, now) is None


def until(r, now=None):
    """The time an `asleep` REQ wakes at the latest (its events may wake it earlier), else None."""
    if not asleep(r, now):
        return None
    s = raw(r)
    due = _num(s.get("until_ts"))
    return float(s["ts"]) + NET if due is None else due


def wants(r, now=None):
    """An open REQ that needs a Eureka pane."""
    return r.get("state") in store.OPEN and not asleep(r, now)


def text(r, now=None):
    """`asleep since .., wakes on ..` | `awake since .. (..), waits for a fresh Eureka`, or "" for any other REQ."""
    if not waits(r):
        return ""
    s, w = raw(r), woke(r, now)
    if w:
        return f"awake since {clock(w[0])} ({w[1]}), waits for a fresh Eureka"
    return f"asleep since {clock(float(s['ts']))}, wakes on {_safe(s.get('why'), 300) or 'its events'}"


def next_req(rp, pid, docs=None, now=None):
    """The REQ a fresh pane of Eureka `pid` is for: the one it works, else by how long it is ready (a submitted one since
    it was created, a woken one since it woke)."""
    from . import eureka_pane, eureka_sched
    rs = [r for r in (eureka_pane.reqs() if docs is None else docs)
          if eureka_pane.of_repo(r, rp) and eureka_pane.mine(r, pid) and wants(r, now)]
    return min(rs, default=None, key=lambda r: (r.get("state") not in WORKED or waits(r), eureka_sched._when(r),
                                                eureka_sched._num(r["id"])))


# --- the items that wake ----------------------------------------------------------------------------------------
def present(cfg, r, since=None):
    """({item key: line}, could everything be read?) of REQ `r` now: what its Eureka's watch would print. `since`: changes
    of background runs after it count however old they are (the machine slept meanwhile)."""
    from . import orch_board, orch_reqbg, orch_reqitems, resources, tasks
    rid, out, sure = r["id"], {}, True
    for item in orch_reqitems.eureka_items(cfg, "eureka", repoid_now.of(r)):
        if item["id"] == rid:
            out.update(item["lines"])
    out.update(orch_reqbg.lines(rid, now=since))
    if any(isinstance(x, dict) and x.get("state") in orch_reqbg.LIVE for x in store.read_bg(rid).values()):
        for x in orch_reqbg.listing(rid):        # a reboot or SIGKILL ends a run without an event
            sure = sure and x["state"] != "could not look"
            if x["state"] == "gone":
                out[f"req:bg:{x['name']}:gone"] = (f"{rid}: run {x['name']} is gone without an end; "
                                                      f"`ccbridge req bg list {rid}`")
    ts = [t for t in tasks.all_tasks() if t.data.get("req") == rid]
    live = any(t.status() not in tasks.FINAL for t in ts)
    held, (queued, info) = (resources.holders(), resources.queued_view(cfg=cfg)) if live else (None, (None, None))
    for t in ts:
        st = t.status()
        if st in tasks.FINAL:
            out[f"{t.id}:state:{st}"] = f"{t.id}: task {st}"
            continue
        v = orch_board.task_view(cfg, t, held, queued, st, info)
        sure = sure and not v.get("error")
        line = orch_board.attention(v)
        for sig in orch_board.signals(v) if line and st != "queued" else ():     # queued: its start is no event
            if not sig.startswith("usage:"):      # a wait for the usage limit: the job resumes by itself
                out[f"{t.id}:{sig}"] = f"{t.id}: {line}"
    return out, sure


def _what(rid, key):
    """What woke it, from the item's key: `task T: q:Q3`, `run N`, the budget, ..."""
    if key.startswith("req:bg:"):
        return _safe("background run " + key[7:].rpartition(":")[0])
    if key.startswith("req:"):
        return {"req:budget": "its budget is used up"}.get(key, _safe(key[4:].replace(":", " ")))
    tid, _, sig = key.partition(":")
    if sig.startswith("state:"):
        sig = ":".join(sig.split(":")[:3])       # state:<status>:<job>, not the error text after it
    kind = {"q": "question", "v": "candidate to verify", "p": "proposed problem"}.get(sig.partition(":")[0])
    return _safe(f"task {tid}: " + (f"{kind} {sig.partition(':')[2]}" if kind else sig.rstrip(":")))


# --- writing ------------------------------------------------------------------------------------------------------
def check_handoff(body):
    if not (body or "").strip():
        raise OrchestratorError("refused: the handoff is empty: write what a fresh Eureka needs (the REQ, its rule, the "
                                "arms done, file paths, what to do on each event)")
    if len(body.encode("utf-8", "surrogatepass")) > HANDOFF_MAX:
        raise OrchestratorError(f"refused: the handoff is over {HANDOFF_MAX // 1024} KB: keep the data in files and name "
                                "their paths")
    return body


def asking(rid, question, handoff=None):
    """`req ask`'s `_check` for `store.transition` (it runs under req.lock): appends the input entry. With a handoff the entry
    holds the items there now; when they cannot be read none, so each of them wakes the REQ."""
    from . import config
    now, seen = time.time(), []
    if handoff is not None:
        check_handoff(handoff)
        try:
            seen = sorted(present(config.load(), store.read_req(rid), now)[0])
        except Exception:  # noqa: BLE001 - the question matters more; a needless wake loses nothing
            pass

    def check(d):
        out = {"at": jobs.now_iso(), "question": question, "answer": None}
        if handoff is not None:
            out.update(ts=now, seen=seen, handoff=store.put_handoff(rid, handoff))
        d.setdefault("input", []).append(out)
    return check


def _note(d, actor, why):
    d.setdefault("history", []).append({"at": jobs.now_iso(), "from": d["state"], "to": d["state"], "actor": actor,
                                        "why": why})


def _put(d, by, why, handoff, seen, now, until_ts=None, seen_ts=None):
    iso = datetime.fromtimestamp(until_ts).astimezone().isoformat(timespec="seconds") if until_ts else None
    d["sleep"] = {"at": jobs.now_iso(), "ts": now, "until": iso, "until_ts": until_ts, "why": why, "handoff": handoff,
                  "by": by, "seen": sorted(seen), "seen_ts": now if seen_ts is None else seen_ts, "woke": None,
                  "resumed": None}
    _note(d, "eureka" if by == "req sleep" else "ccbridge", f"{by}: asleep, wakes on {why}")


def wake(d, what, now=None):
    """Inside `update_req` / `transition`: REQ `d` wakes, unless it is not asleep or woke before."""
    if waits(d) and not d["sleep"].get("woke"):
        now = time.time() if now is None else now
        d["sleep"]["woke"] = {"at": jobs.now_iso(), "ts": now, "what": _safe(what)}
        _note(d, "ccbridge", f"woke: {_safe(what)}")


def parse_until(value, now):
    """--until (ISO; without an offset: this machine's time) -> epoch seconds."""
    from . import eureka_pane
    v = str(value).strip()
    v = v[:-1] + "+00:00" if v[-1:] in ("Z", "z") else v
    ts = eureka_pane._ts(v)
    try:
        ts = datetime.fromisoformat(v).timestamp() if ts is None else ts
    except (ValueError, OverflowError, OSError):
        ts = None
    if _num(ts) is None:
        raise OrchestratorError(f"refused: --until {value!r} is no ISO time (like 2027-01-03T09:00)")
    if ts <= now:
        raise OrchestratorError(f"refused: --until {value} is in the past")
    return ts


def _sources(rid, d):
    """What may wake it: the names of its live background runs and of its tasks with a job running or queued."""
    from . import orch_reqbg, tasks
    out = [f"run {x['name']}" for x in orch_reqbg.listing(rid) if x["state"] in orch_reqbg.LIVE + ("could not look",)]
    return out + [f"task {t.id}" for t in tasks.all_tasks() if t.data.get("req") == rid and
                  t.status() in ("running", "queued")]


def req_sleep(cfg, ref, handoff, until=None, now=None):
    """`ccbridge req sleep` -> (req.json, the lines of the items that are there already and so wake nothing)."""
    from . import eureka_role
    rid = store.resolve_req(ref)
    eureka_role.require("eureka", "req sleep", rid)
    check_handoff(handoff)
    now = time.time() if now is None else now
    until_ts = None if until is None else parse_until(until, now)

    def check(d):
        if d.get("state") not in WORKED:
            raise OrchestratorError(f"refused: {rid} is {d.get('state')}; `req sleep` needs working or input_required")
        if waits(d):
            raise OrchestratorError(f"refused: {rid} is {text(d, now)}; end your turn")
    d = store.read_req(rid)
    check(d)
    on = (["an answer"] if d["state"] == "input_required" else []) + _sources(rid, d)
    if until_ts is None and not on:
        raise OrchestratorError(f"refused: nothing would wake {rid}: no --until, no live `req bg` run and no --req task with a "
                                "job running or queued")
    on.append(clock(until_ts) if until_ts else "after 24 h at the latest")
    seen = present(cfg, d, now)[0]

    def change(x):
        check(x)
        if x["state"] != d["state"]:             # answered meanwhile: `seen` may hold that answer
            raise OrchestratorError(f"refused: {rid} is {x['state']} now: `ccbridge req show {rid}`, then go on")
        _put(x, "req sleep", ", ".join(on), store.put_handoff(rid, handoff), seen, now, until_ts)
    return store.update_req(rid, change), list(dict.fromkeys(seen.values()))


def _ask_due(r, now):
    """The input entry of an unanswered `req ask --handoff-file` that is `IDLE_CLOSE` old, while the conversation that asked is
    the owner's last one, else None."""
    from . import eureka_ids, eureka_pane, eureka_release
    last = (r.get("input") or [None])[-1] if isinstance(r.get("input"), list) else None
    if r.get("state") != "input_required" or not isinstance(last, dict) or last.get("answer") is not None or waits(r):
        return None
    h, at = last.get("handoff"), _num(last.get("ts"))
    if at is None or not isinstance(h, str) or not _HANDOFF.fullmatch(h) or now - at < eureka_pane.IDLE_CLOSE:
        return None
    since = eureka_release.opened(eureka_release._dir(repoid_now.of(r), eureka_ids.of_owner(r.get("owner"))))
    return last if since is None or since <= at else None


def _in_turn(r):
    """The Eureka that asked still runs a turn (or a subagent): the REQ does not only wait, so its pane is not released yet
    (a released one is closed after `IDLE_CLOSE` even then). A background loop is no turn."""
    from . import eureka_ids, eureka_release, termrestart, termsess
    d = eureka_release._dir(repoid_now.of(r), eureka_ids.of_owner(r.get("owner")))
    act = jobs.read_json(d / "activity.json", {})
    return isinstance(act, dict) and bool(act) and bool(termrestart._turn(act, d)) and termsess.host_alive(
        termsess.read_state(d), d) is not False


def settle(cfg, docs, real=None, now=None, lines=None):
    """One round's sleeps and wakes of the REQs `docs` (of the repo `real`; None: all) -> `docs` as they are then. One REQ
    that cannot be looked at keeps its state (its time still wakes it) and stops no other."""
    now, out = time.time() if now is None else now, []
    lines = [] if lines is None else lines
    for r in docs:
        if r.get("state") in WORKED and (real is None or repoid_now.of(r) == real):
            try:
                r = _settle_one(cfg, r, now, lines)
            except Exception as e:  # noqa: BLE001 - the others still settle
                lines.append(f"{r['id']}: could not look at its sleep: {type(e).__name__}: {e}")
        out.append(r)
    return out


def _settle_one(cfg, r, now, lines):
    rid, s = r["id"], raw(r)
    if s is None:
        ask = _ask_due(r, now)
        if not ask or _in_turn(r):
            return r
        seen = ask["seen"] if isinstance(ask.get("seen"), list) else []

        def change(d):
            if _ask_due(d, now) == ask:
                _put(d, "req ask", "the answer, an event of its runs or tasks, or after 24 h at the latest", ask["handoff"],
                     [k for k in seen if isinstance(k, str)], now, seen_ts=float(ask["ts"]))
    elif s.get("woke"):
        return r
    else:
        due, keys, sure = woke(r, now), {}, False
        if due is None:
            keys, sure = present(cfg, r, float(s["ts"] if s.get("seen_ts") is None else s["seen_ts"]))
        new = sorted(set(keys) - set(s["seen"]))
        kept = [k for k in s["seen"] if k in keys or not sure]
        if due is None and not new and kept == s["seen"]:
            return r

        def change(d):
            if not waits(d) or d["sleep"].get("ts") != s["ts"] or d["sleep"].get("woke"):
                return
            if due or new:
                wake(d, due[1] if due else _what(rid, new[0]), now)
            else:
                d["sleep"]["seen"] = kept
    d = store.update_req(rid, change)
    if waits(d) and (s is None or d["sleep"].get("woke")):
        lines.append(f"{rid}: {text(d, now)}")
    return d


# --- the pane ----------------------------------------------------------------------------------------------------
def resume(rp, pid, now=None):
    """A fresh pane of Eureka `pid` is about to start (`eureka_pane.server_open`, under the pane's lock): the id of the REQ it
    is for, or None; a woken one is an ordinary working REQ from here on."""
    now = time.time() if now is None else now
    r = next_req(rp, pid, now=now)
    if r is None:
        return None
    if waits(r):
        def change(d):
            if waits(d) and woke(d, now):
                wake(d, woke(d, now)[1], now)
                d["sleep"]["resumed"] = now
        store.update_req(r["id"], change)
    return r["id"]


def refuse(rid, r, rp, owner):
    """OrchestratorError when REQ `rid` sleeps or waits for a fresh pane, unless the caller's pane put it to sleep."""
    from . import eureka_ids, eureka_release
    if not waits(r):
        return
    at = eureka_release.opened(eureka_release._dir(rp, eureka_ids.of_owner(owner)))
    if at is None or raw(r)["ts"] <= at:
        raise OrchestratorError(f"refused: {rid} is {text(r)}: a fresh Eureka opens for it by itself; work your own REQ")


def first_message(repo, owner):
    """What the first prompt of a pane opened for a REQ that slept says, else "": validated values only."""
    from . import eureka_ids, eureka_release
    try:
        doc = jobs.read_json(eureka_release._dir(repo, eureka_ids.of_owner(owner)) / eureka_release.FILE, {})
        rid = doc.get("req") if isinstance(doc, dict) else None
        r = store.read_req(store.resolve_req(rid)) if isinstance(rid, str) else {}
    except (ValueError, OSError, LookupError, OrchestratorError):
        return ""
    s = r.get("sleep")
    if r.get("state") not in WORKED or waits(r) or not isinstance(s, dict) or not isinstance(s.get("woke"), dict):
        return ""
    if not isinstance(s.get("handoff"), str) or not _HANDOFF.fullmatch(s["handoff"]):
        return ""
    return (f"This pane continues {r['id']}, which slept and woke: {_safe(s['woke'].get('what'))}. Read its handoff "
            f"{store.where(r['id'], s['handoff'])}{'' if store.on() else ' (Read tool)'}, then `ccbridge req show {r['id']}`, and go on from there: "
            "it is taken already (no `req take`). Work only this REQ until it ends or sleeps again."
            + (" Its question has no answer yet: before you wait for it, save a new handoff with `ccbridge req sleep`."
               if r["state"] == "input_required" else ""))
