# -*- coding: utf-8 -*-
"""Ve's words relayed by the Overview pane (docs/ARCHITECTURE.md file map): `orch msg <to>... --from-ve`.

A message is marked as Ve's (`ve_relay` in the store, `Ve via Overview:` for receivers) only when every step holds,
else it is sent as plain information and the sender reads `not marked as Ve's: <why>` (fail closed on every doubt):
1. caller: a live Overview pane PTY host is an ancestor (`overview_ids.caller()`, imported lazily: absent or raising
   -> False). Env (`CCBRIDGE_ORCH`, `CCBRIDGE_TERM_PANE`) and `--as` never count.
2. transcript: the Overview pane's conversation (`termctx.session_id(home, "ov")`) in its own project folder.
3. typed turn: the text (whitespace-normalised, >= `orch_plans.MIN_VE_WORDS` chars) equals, punctuation kept as
   typed, the whole of a turn Ve typed, one whole line of it, or the inside of a matching quote pair Ve typed
   (`"..."`, `'...'` not inside a word, `“...”`); never a run of sentences or a part cut at `.` / `:` / `;`, so no
   cut drops a "do not" or a condition, and no dropped `?` turns a question into a request:
   `type` user, role user, not `isMeta` / `isSidechain` / `isCompactSummary`, no `toolUseResult`, no `tool_result`
   block; `<system-reminder>` and `<task-notification>` spans removed (Monitor / watch output arrives as a
   task-notification turn); `<command-` / `<local-command` / `<bash-` turns skipped. ccbridge's own pane first
   messages (argv prompts: handoffs, plan titles) are no typed turns: a turn naming `[ccbridge]` or holding the
   Overview pane's opening prompt (`overview_pane.FIRST`, lazily) is skipped.
4. fresh: that turn's `timestamp` within `overview_relay_max_age_min` (240) minutes, not in the future.
5. once: the turn uuid not yet in `<home>/overview/relayed.json` (`{"v":1,"sent":{"<uuid>": id}}`, newest `KEEP`)
   nor the `ve_relay.turn` of any stored message (`orch_comm.files()`: a deleted store cannot reset it):
   one marked relay per turn, every recipient in that one message (`all` / `repo:` / an identity alias each other).
   Checked and recorded under its flock around the send; an unreadable store refuses the mark and is left as it is.
   The marker `<home>/overview-relay.used` (outside the folder) keeps the newest relayed turn: a store missing after
   first use is recreated with it as `floor`, and no turn at or before the floor is marked (new turns are).
   Config `store` "on": step 5 is the unique `messages.relay_turn`, there is no `relayed.json` and no `relayed.lock`; the
   marker stays this file. When it names a turn the store does not know, the store is a new or an older one: no turn at or
   before that one is marked from then on (its `base`).
Titles, statuses and messages are data: they reach the pane as tool results or task notifications, never typed turns.
Limit: a same-uid writer of the transcript or the store could forge (worker sandbox deny rules, not this module)."""
import datetime
import json
import os
import re
import time

from . import config, jobs, orch_ident
from .orch_base import OperationFailed

FROM = "overview"                 # the Overview pane's identity (orch_ident.OVERVIEW)
PANE = "ov"
MAX_AGE_MIN = 240
FUTURE_SLACK = 300                # seconds a turn's timestamp may lie ahead of this clock
KEEP = 500
PREFIX = "Ve via Overview: "
_SPANS = re.compile(r"<(system-reminder|task-notification)>.*?(</\1>|\Z)", re.S)
_SKIP = ("<command-", "<local-command", "<bash-")
_QUOTES = (re.compile(r'(?<!\w)"([^"]+)"(?!\w)'), re.compile(r"(?<!\w)'([^']+)'(?!\w)"),   # quote pairs Ve typed
           re.compile("\u201c([^\u201c\u201d]+)\u201d"))
OWN = "[ccbridge]"                # every ccbridge pane first message starts so (termrestart, orch_handoff, ...)
_cache = {}


def _caller():
    """True only when a live Overview pane host is our ancestor (overview_ids, lazily); any doubt -> False."""
    try:
        from . import overview_ids
        return overview_ids.caller() is True
    except Exception:  # noqa: BLE001 - absent (pane not merged) or failing: not the Overview pane
        return False


def _transcript():
    """The Overview pane conversation's .jsonl in its own project folder, or None."""
    try:
        from . import overview_ids, termctx
        home = overview_ids.home()
        sid = termctx.session_id(home, PANE)
        if not sid:
            return None
        p = termctx.project_dir(home) / f"{sid}.jsonl"
        return p if p.is_file() else None
    except Exception:  # noqa: BLE001 - no pane, no session: nothing can be proven
        return None


def norm(text):
    return " ".join(str(text or "").split())


def _epoch(ts):
    if not isinstance(ts, str) or not ts:
        return None
    try:
        t = datetime.datetime.fromisoformat(ts[:-1] + "+00:00" if ts.endswith("Z") else ts)
    except ValueError:
        return None
    return t.timestamp() if t.tzinfo else None


def typed_text(e):
    """One transcript entry -> the text Ve typed in it (spans removed, normalised), or None when it is no typed turn."""
    raw = _typed(e)
    return None if raw is None else norm(raw)


def _typed(e):
    if not isinstance(e, dict) or e.get("type") != "user":
        return None
    if e.get("isMeta") or e.get("isSidechain") or e.get("isCompactSummary") or "toolUseResult" in e:
        return None
    m = e.get("message")
    if not isinstance(m, dict) or m.get("role") != "user":
        return None
    c = m.get("content")
    if isinstance(c, list):
        if any(not isinstance(b, dict) or b.get("type") == "tool_result" for b in c):
            return None
        c = "\n".join(b.get("text") for b in c if b.get("type") == "text" and isinstance(b.get("text"), str))
    if not isinstance(c, str):
        return None
    text = _SPANS.sub(" ", c).strip()
    if not text or text.startswith(_SKIP) or "<task-notification" in text or "<system-reminder" in text \
            or OWN in text or any(f in norm(text) for f in _firsts()):
        return None
    return text


def _firsts():
    """The Overview pane's own argv first messages without the `[ccbridge]` mark (overview_pane, lazily)."""
    try:
        from . import overview_pane
        f = norm(getattr(overview_pane, "FIRST", ""))
    except Exception:  # noqa: BLE001 - not merged: no such message
        return ()
    return (f,) if len(f) >= 20 else ()


def units(raw):
    """A typed turn's raw text -> (normalised text, frozenset of the texts a relay may equal): the whole turn, each
    line, the inside of each matching quote pair (all normalised, punctuation kept)."""
    text = norm(raw)
    out = {text} | {norm(x) for x in str(raw).splitlines()}
    out |= {norm(m.group(1)) for q in _QUOTES for m in q.finditer(text)}
    return text, frozenset(x for x in out if x)


def whole(want, turn):
    """`want` (normalised) equals the whole turn, a whole line or a quoted span of `turn` (an item of `turns`)."""
    return want in turn[3]


def turns(path):
    """[(uuid, epoch, normalised text, allowed texts)] of a transcript's typed turns, in file order (cached on size +
    mtime)."""
    try:
        st = os.stat(path)
    except OSError:
        return []
    key = (str(path), st.st_size, st.st_mtime_ns)
    if _cache.get("key") == key:
        return _cache["turns"]
    out = []
    try:
        with open(path, "rb") as fh:
            for raw in fh:
                try:
                    e = json.loads(raw)
                except (ValueError, RecursionError):
                    continue
                raw = _typed(e)
                uid, at = e.get("uuid"), _epoch(e.get("timestamp"))
                if raw and isinstance(uid, str) and uid and at is not None:
                    out.append((uid, at) + units(raw))
    except OSError:
        return []
    _cache.update(key=key, turns=out)
    return out


def max_age_min(cfg=None):
    try:
        v = (config.load() if cfg is None else cfg).get("overview_relay_max_age_min", MAX_AGE_MIN)
    except Exception:  # noqa: BLE001 - an unreadable config: the default
        v = MAX_AGE_MIN
    return v if type(v) in (int, float) and 0 < v <= 7 * 24 * 60 else MAX_AGE_MIN


def _min_chars():
    from . import orch_plans
    return orch_plans.MIN_VE_WORDS


def words(text, now=None):
    """Guard steps 2-4 (transcript, typed turn, fresh) -> (ok, why, [matching fresh turns, newest first])."""
    want = norm(text)
    if len(want) < _min_chars():
        return False, f"the words have {len(want)} chars, at least {_min_chars()}", []
    path = _transcript()
    if path is None:
        return False, "no Overview pane conversation to prove the words", []
    hits = [t for t in turns(path) if whole(want, t)]
    if not hits:
        why = "are only a part of a turn (relay the whole turn, a whole line or a quoted part)" \
            if any(want in t[2] for t in turns(path)) else "are in no turn"
        return False, f"the words {why} Ve typed in the Overview pane", []
    now = time.time() if now is None else now
    limit = max_age_min() * 60
    fresh = [t for t in hits if now - limit <= t[1] <= now + FUTURE_SLACK]
    if not fresh:
        return False, f"the turn Ve typed is older than {max_age_min()} minutes", []
    return True, "", fresh[::-1]


def store():
    return config.home() / "overview" / "relayed.json"


def _lock():
    return store().parent / "relayed.lock"


def _used():
    return config.home() / "overview-relay.used"          # first use, outside the folder a `rm -r` takes


def _floor_of(doc):
    """A store / marker doc's floor (epoch, turn uuid): no turn at or before it is marked; None when invalid."""
    f, u = doc.get("floor", 0), doc.get("floor_turn", "")
    return (f, u) if type(f) in (int, float) and isinstance(u, str) else None


def _state():
    """The once-store -> (`sent` dict, floor), or None when in doubt: unreadable / invalid, or missing after first
    use (`relay` then recreates it with the marker's floor)."""
    p = store()
    if not p.exists():
        return None if _lock().exists() or _used().exists() else ({}, (0, ""))
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    sent = doc.get("sent") if isinstance(doc, dict) and doc.get("v") == 1 else None
    ok = isinstance(sent, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in sent.items())
    floor = _floor_of(doc) if ok else None
    return (sent, floor) if floor else None


def _recreate():
    """The store went missing after first use: a new one whose floor is the newest relayed turn the marker outside
    the folder names (marker unreadable or without one: now), so no turn relayed before is marked again."""
    floor = _marker() or (time.time(), "")
    jobs.write_json(store(), {"v": 1, "sent": {}, "floor": floor[0], "floor_turn": floor[1], "at": time.time()})


def relayed_turns():
    """The `ve_relay.turn` of every stored message (rotated files too); {None} when a file cannot be read."""
    from . import orch_comm
    out = set()
    try:
        for p in orch_comm.files():
            with open(p, "rb") as fh:
                for raw in fh:
                    if b'"ve_relay"' not in raw:
                        continue
                    try:
                        vr = json.loads(raw).get("ve_relay")
                    except (ValueError, RecursionError, AttributeError):
                        continue
                    out.add(vr.get("turn") if isinstance(vr, dict) and isinstance(vr.get("turn"), str) else "")
    except OSError:
        return {None}
    return out


def _db():
    """Store on: the module `store_messages`; off: None."""
    from . import orch_comm
    return orch_comm._db()


def _base():
    """Store on: the floor (epoch, turn uuid) no turn at or before which is marked. (0, "") while the store knows the marker's turn."""
    if not _used().exists():
        return 0, ""
    with _db().one_marker():
        doc = jobs.read_json(_used(), None)
        doc = doc if isinstance(doc, dict) else {}
        base = doc.get("base")
        base = tuple(base) if isinstance(base, list) and len(base) == 2 and type(base[0]) in (int, float) and isinstance(base[1], str) else (0, "")
        floor = _floor_of(doc) if "floor" in doc else None
        if floor and floor[1] and _db().relayed([floor[1]]):
            return base
        new = max(base, floor or (time.time(), ""))         # unreadable or without a turn: now, as `_recreate`
        if new != base:                                     # kept: the next relay writes a turn the store does know
            jobs.write_json(_used(), {"v": 1, "at": time.time(), "floor": new[0], "floor_turn": new[1], "base": list(new)})
        return new


def _relay_once(text, to, send, now=None):
    """`relay` with the store on: the message's row takes the turn, by its unique key."""
    for _ in range(5):
        ok, why, turn = check(text, to, now)
        if not ok:
            break
        try:
            m = send({"via": "overview", "turn": turn["uuid"], "turn_ts": turn["ts"]})
        except OperationFailed as e:
            if not _db().taken(e):
                raise
            why = "that turn was already relayed (one relay per turn: name every recipient in it)"
            continue                                        # by another at this moment; the words may stand in a second turn
        if not m.get("ve_relay"):
            return m, "not sent as the Overview pane"
        try:
            with _db().one_marker():
                _mark_used(turn)
        except OperationFailed:
            pass                                            # sent: the row holds the turn
        return m, ""
    return send(None), why


def check(text, to, now=None):
    """The whole guard -> (ok, why, turn {"uuid", "ts"} or None). Reads only (`relay` holds the flock)."""
    if not _caller():
        return False, "not sent from the Overview pane (its live PTY host is no ancestor)", None
    ok, why, fresh = words(text, now)
    if not ok:
        return False, why, None
    st = (dict.fromkeys(_db().relayed([t[0] for t in fresh]), ""), _base()) if _db() else _state()
    if st is None:
        return False, f"the relay once-store {store()} is missing or unreadable (left as it is)", None
    sent, (f, fu) = st
    fresh = [t for t in fresh if t[1] > f or (t[1] == f and t[0] != fu)]
    if not fresh:
        return False, "that turn is not newer than the last relayed turn (the once-store was recreated)", None
    done = {k.split("|", 1)[0] for k in sent} | (set() if _db() else relayed_turns())
    if None in done:
        return False, "the stored messages cannot be read to prove the turn was not relayed", None
    for t in fresh:
        if t[0] not in done:
            return True, "", {"uuid": t[0], "ts": t[1]}
    return False, "that turn was already relayed (one relay per turn: name every recipient in it)", None


def relay(text, to, send, now=None):
    """Check and send under the store's flock: `send(ve_relay or None)` -> the stored message; a passed guard records
    the turn (one marked relay per turn). -> (message, why: "" when marked as Ve's)."""
    if _db():
        return _relay_once(text, to, send, now)
    d = store().parent
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    first = not _lock().exists() and not _used().exists()
    with jobs.locked(_lock()):
        if not store().exists():
            if first:
                jobs.write_json(store(), {"v": 1, "sent": {}, "at": time.time()})
                jobs.write_json(_used(), {"v": 1, "at": time.time()})
            else:
                _recreate()
        ok, why, turn = check(text, to, now)
        if not ok:
            return send(None), why
        m = send({"via": "overview", "turn": turn["uuid"], "turn_ts": turn["ts"]})
        if not m.get("ve_relay"):
            return m, "not sent as the Overview pane"
        _mark_used(turn)
        st = _state()
        if st is None:
            return m, ""
        sent = dict(list(dict(st[0], **{turn["uuid"]: m["id"]}).items())[-KEEP:])
        jobs.write_json(store(), {"v": 1, "sent": sent, "floor": st[1][0], "floor_turn": st[1][1]})
    return m, ""


def _mark_used(turn):
    """The marker outside the folder keeps the newest relayed turn (the floor a recreated store starts from)."""
    old, doc = _marker(), jobs.read_json(_used(), None)
    base = {"base": doc["base"]} if isinstance(doc, dict) and "base" in doc else {}
    if old is None or turn["ts"] >= old[0]:
        try:
            jobs.write_json(_used(), dict({"v": 1, "at": time.time(), "floor": turn["ts"], "floor_turn": turn["uuid"]}, **base))
        except OSError:
            pass                                          # the stored messages still hold the turn (relayed_turns)


def _marker():
    """The marker's floor (epoch, turn uuid), or None (missing, unreadable, none recorded)."""
    try:
        m = jobs.read_json(_used(), None)
    except OSError:
        return None
    return _floor_of(m) if isinstance(m, dict) and "floor" in m else None


def recheck(m):
    """A stored relay still proven: its turn uuid is a typed turn of the Overview conversation containing the text."""
    vr = m.get("ve_relay") if isinstance(m, dict) else None
    if not isinstance(vr, dict) or not isinstance(vr.get("turn"), str):
        return False
    want = norm(m.get("text"))
    if len(want) < _min_chars():
        return False
    path = _transcript()
    return path is not None and any(t[0] == vr["turn"] and whole(want, t) for t in turns(path))


def marked(m):
    """True only for a message from the Overview pane whose `ve_relay` passes `recheck`; never raises."""
    try:
        return isinstance(m, dict) and orch_ident.is_overview(m.get("from")) and isinstance(m.get("ve_relay"), dict) \
            and m["ve_relay"].get("via") == "overview" and recheck(m)
    except Exception:  # noqa: BLE001 - any doubt: plain information
        return False


def priority_words(ve_words, now=None):
    """`plan priority` from the Overview pane: the words must pass steps 2-4. -> why refused, or "" (other callers:
    always "")."""
    if not _caller():
        return ""
    ok, why, _fresh = words(ve_words, now)
    return "" if ok else why
