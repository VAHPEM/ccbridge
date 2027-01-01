# -*- coding: utf-8 -*-
"""Terminal tab: a Claude pane (1-6, Eureka 7; never the shell pane 0) restarts by itself when its rules change.

- **Fingerprint**: `fingerprint(repo, pane)` = sha256 of exactly what the pane loads as rules: its pack (`rulepack.rules`);
  panes 1-6 also the repo's override. An Overview pane still open from an earlier version is never restarted (it could not start).
  `termsess.start` records it in the pane's started.json (with key, repo, pane) before the launcher reads the files. A
  running pane whose fingerprint differs from the current one is **stale**; one recorded before this feature (no
  fingerprint, no hooks) is stale too but never restarts by itself (`auto` false: Ve restarts it).
- **Idle** (`idle`): the pane's Claude Code hooks (`termhook.py`, in its `--settings`) say its turn ended (Stop after the last UserPromptSubmit;
  or StopFailure, or Notification idle_prompt: an Esc-interrupted turn runs no Stop) with no prompt waiting for Ve (Notification permission_prompt
  / elicitation_*) and no subagent running; a SessionStart of an auto-compact (inside a running turn) changes nothing. UserPromptSubmit also fires
  on turns Claude Code starts by itself (a background task's completion, a queued message): those count as busy too, relied on here. No Bash
  command of the session still runs (a descendant whose argv names Claude Code's `shell-snapshots`: background work), except its own `ccbridge
  watch` (`only_watch`: the rules keep it armed, so it would block every restart), and no ccbridge job that the pane's stop would kill runs
  (`_scan`: one whose runner is still tied to the pane, as before `jobs.spawn_runner` detached it; a job started since outlives the pane and is
  not waited for); nobody typed into the pane for `QUIET` seconds and nothing typed is unsent (the PTY host's input.json {"at", "draft"}: no
  restart over a draft, either mode). Nothing here ever kills a turn, types into a pane or answers a prompt: a pane that is not idle is checked
  again on the next round.
- **Rounds**: the terminal server runs `check_all` every `EVERY` seconds (`start_loop`, from `term_server`); off with config
  `pane_auto_restart=false`. A repo whose checkout holds a worker's wiring (or has a checkout-mode task about to wire it) waits: a pane started
  now would load that wiring.
- **Context** (`pane_resume_max_tokens`, `termctx.usage` of its conversation): below it, `--resume` (same conversation; Claude Code takes
  `--append-system-prompt` per start). Above it, mode summary: while the pane idles, a headless Claude Code on a fork of its conversation writes a
  handoff (`termhandoff`; the pane untouched), then a new conversation starts with it as first message; a prompt meanwhile kills the fork (asked
  again once idle); a failed, timed out or invalid handoff: `--resume`.
- **Watch**: it ends with the old session. A pane that had it armed, or owns an open plan or task whatever was seen of its watch (the Eureka pane:
  always), gets one message at start-up (`rearm`: `tick --wait 0`, arm one watch over what it owns, continue; in a pause: look only), after the
  handoff in mode summary: no event is lost. The page's Stop / Start and Restart (`page_stop`, `page_start`; New conversation: no message) and a
  repo rename (`termrename._stop_panes`, `after_rename`) do the same.
- **Output**: the old host's replay ring is given to the new host (`termsess.start(prelude=)`) followed by one separator line naming the reason,
  so the pane's screen shows the earlier output again.
- **Context trigger** (config `pane_ctx_restart`, off by default): `termctxrestart` (fresh panes too, mode summary).
- **Asleep over its own work** (`termasleep.slept`: no watch, its task waits): a fresh pane too, once per episode.
- **Cut by the usage limit** (`termlimit`): no restart until usage is back, then one per failure, a fresh pane too. Another Claude account
  (`termaccount`): before it, also a pane that never gave a signal (`termsilent`).
- **Log**: one JSON line per restart in `~/.ccbridge/term/restarts.jsonl` {"at", "repo", "pane", "reason", "old", "new", "mode", "context_tokens",
  "trigger": rules | context | asleep | usage | account, "session" (context), "slept", "limited"}; the board's pane entry (`marker`) shows the
  last one. Standard library only."""
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import (askq_wait, config, eureka_ids, ptyhost, ptymodes, rulepack, termaccount, termagents, termasleep, termctxrestart, termhandoff,
               termlaunch, termlimit, termrecord, termscan, termsess, termsilent, termwait)
from .termaccount import _json
from .termhandoff import handoff_message
from .termscan import only_watch, scan as _scan  # noqa: F401 - what runs under a pane

QUIET = 180.0                 # seconds without typing before a restart
EVERY = 15.0                  # seconds between the board server's rounds
LOG_TAIL = 64 * 1024
REARM = "rearm.json"          # in the pane dir: a stop ended its armed watch, the next session is told to arm it
_FP = re.compile(r"[0-9a-f]{16}")
_last = {}                    # (key, pane) -> why the last round did not restart it (the marker shows it)
_round = threading.Lock()


def sources(repo, pane):
    """[(label, path; the pack: its bytes)] of what pane `pane` of `repo` loads as rules (see the module docstring)."""
    node = {"claude": "orchestrator", "eureka": "eureka"}.get(termsess.kind(pane))
    out = [("pack", rulepack.rules(node)[0].encode())] if node else []
    if termsess.kind(pane) == "claude":
        out.append(("override", termlaunch.override_path(termlaunch.files_name(repo))))
    return out


def fingerprint(repo, pane):
    h = hashlib.sha256()
    for label, path in sources(repo, pane):
        try:
            data = path if isinstance(path, bytes) else Path(path).read_bytes()
        except OSError:
            data = b"\0missing"
        h.update(f"{label}\0{len(data)}\0".encode() + data)
    return h.hexdigest()[:16]


def stale(rec):
    """-> (stale?, auto?) of a running claude / Eureka pane's started.json `rec`."""
    if not rec.get("rules"):
        return True, False                                    # started before fingerprints (and hooks)
    return rec["rules"] != fingerprint(rec["repo"], rec["pane"]), True


def _turn(act, d):
    """Why the session in dir `d` with hook record `act` (activity.json, not empty) is in the middle of something, else ""."""
    if act.get("state") != "idle":
        return "waiting for Ve's answer" if act.get("state") == "waiting" else "turn running"
    return "subagents running" if termagents.running(d, act) else ""


def _background(d):
    """Why a command of the pane in dir `d` still runs, or may (the process list could not be read), else "". Its own
    `ccbridge watch` is none: the new session arms it again (`rearm`)."""
    got = _scan(d)
    if got is None:
        return "process list unavailable"
    if got["jobs"]:
        return "ccbridge job running (started from this pane)"
    return "background command running" if len(got["shells"]) > len(got["watch"]) else ""


def rearm(pane, reason, asked=None, d=None):
    """First message (never typed) of a restarted pane that goes on by itself; `reason`: fixed text, never a file's; `d`:
    its dir, for the ids it owns (a Eureka's watch is over its REQs: none)."""
    notes = " Re-read your notes file." if termsess.kind(pane) == "eureka" else ""
    again = " You had asked Ve something that has no answer yet: end this turn by asking it again." if asked else ""
    return (f"[ccbridge] This pane was restarted ({reason}); a `ccbridge watch` of the old session ended with it.{notes} "
            f"{termrecord.go_on(d if termsess.kind(pane) == 'claude' else None)}{again}")


def note_watch(d, pane):
    """Before a stop of the pane in `d`: has its session its watch armed (the Eureka pane always has one to arm), or does
    the pane own open work (no look at processes proves that nothing watched it)? Then REARM says so until a session
    starts there (`termsess.start` removes it), whoever starts it. -> the answer."""
    armed = termsess.kind(pane) == "eureka" or bool((_scan(d) or {}).get("watch")) or termrecord.owns_open(Path(d))
    if armed:
        ptyhost.write_json(str(Path(d) / REARM), {"at": time.time()})
    return armed


def page_stop(key, pane):
    """The page's Stop of pane 0-6, also the first half of its Restart."""
    if termsess.kind(pane) == "claude" and termsess.status(key, pane)["state"] == "running":
        note_watch(termsess.pane_path(key, pane), pane)
    return termrecord.note("drop", key, None, pane, termsess.stop(key, pane))   # Ve's Stop: not restored


def page_start(key, repo, pane, fresh=False):
    """The page's Start of pane 0-6 (also a repo's open, the second half of its Restart): a conversation that goes on
    gets the boot restore's message when the machine's restart ended it, the re-arm one when a stop ended its watch."""
    if fresh or termsess.kind(pane) != "claude":
        return termsess.start(key, repo, pane, fresh=fresh)
    note, what = termrecord.page_catch_up(key, pane)                                          # before the start
    return termrecord.start_owing(termsess.pane_path(key, pane), what, lambda: termsess.start(
        key, repo, pane, restart={"mode": "resume", "message": note} if note else None, asked=what.get("asked")))


def busy(d, ps=True):
    """What a restart of the pane in dir `d` would cut off now, for the page's question before it: "" = nothing known,
    None = the same without a hook record (a pane from before the hooks). It looks at the processes itself: the last
    round's outcome (`_last`) names only the first reason it met ("auto restart off", "typed recently"), not what
    runs. One `ps` per read at most (`termscan.one_table`), of a stale pane only (`marker`; `ps` false: none)."""
    act = _json(Path(d) / "activity.json")
    why = _turn(act, d) if act else ""
    if not why and _json(Path(d) / "input.json").get("draft") is True:
        why = "unsent input in the pane"
    return why or (_background(d) if ps else "") or ("" if act else None)


def eureka_busy(d, repo, ps, pid=7):
    """`busy` of a Eureka pane (its Restart button is always there, so a fresh one is asked about too): first the
    REQs it works on ("working on REQ-3; turn running"): an owner's Eureka (`pid` `e:<owner>`) only that owner's."""
    from . import eureka_pane
    why = busy(d, ps)
    ids = [r["id"] for r in (eureka_pane.open_reqs(repo, pid, True) if repo else ()) if r.get("state") in ("working", "input_required")]
    return "; ".join(x for x in ("working on " + ", ".join(ids) if ids else "", why) if x) or why


def idle(d, now=None):
    """-> (idle?, why not) of the pane in dir `d` (see the module docstring)."""
    now = time.time() if now is None else now
    act = _json(Path(d) / "activity.json")
    if not act:
        return False, "no hook signal yet"
    if _turn(act, d):
        return False, _turn(act, d)
    typed = _json(Path(d) / "input.json")
    if isinstance(typed.get("at"), (int, float)) and now - typed["at"] < QUIET:
        return False, "typed recently"
    if typed and typed.get("draft") is not False:          # a host before drafts were recorded: unknown, wait
        return False, "unsent input in the pane"
    why = _background(d)
    return not why, why


def wired(repo):
    """Why panes of `repo` must not start now (a worker's wiring in its checkout), else ""."""
    from . import eureka_guard, orch_finish
    try:
        if orch_finish.is_wired(eureka_guard.checkout_of(repo)) or orch_finish.is_wired(repo):
            return "a worker's wiring is in the checkout"
        return "a checkout-mode task will wire it" if eureka_guard.wiring_blocker(repo) is not None else ""
    except Exception as e:  # noqa: BLE001 - unknown: wait rather than start into wiring
        return f"wiring check failed ({type(e).__name__})"


def log(entry):
    with open(termsess.term_dir() / "restarts.jsonl", "a") as fh:
        fh.write(json.dumps(entry, sort_keys=True) + "\n")


def last_restart(repo, pane):
    try:
        with open(termsess.term_dir() / "restarts.jsonl", "rb") as fh:
            fh.seek(max(0, os.fstat(fh.fileno()).st_size - LOG_TAIL))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict) and e.get("repo") == repo and e.get("pane") == pane and not e.get("kept"):
            return e
    return None


def restart(d, rec, mode, reason, tokens, handoff=None, now=None, cause="rules updated", extra=None):
    """Stop the pane, start it again (`mode` resume | summary) with its old output first; logs (+ `extra`:
    trigger, session). -> the log entry, or why not when the pane is no longer idle (a prompt sent since the check)."""
    key, repo, pane, limited = rec["key"], rec["repo"], rec["pane"], (extra or {}).get("limited")
    if limited:
        termlimit.apart()
    termscan.renew()
    from . import stopall                      # Stop all: no stop that its start would leave stopped
    ok, why = (False, stopall.line() or "Stop all") if stopall.stopped() else termsilent.idle(d, rec, (extra or {}).get("trigger") == "account", now)   # again
    if not ok:
        return why
    _drop_ask(d, _json(Path(d) / "restart.json"))
    asked = _asked(d)
    note = rearm(pane, cause, asked, d) if note_watch(d, pane) or limited or (extra or {}).get("slept") \
        or mode == "summary" and (not handoff or termsilent.unheard(d)) else None
    termsess.stop(key, pane)
    how = "new conversation" + (" with a handoff summary" if handoff else "")
    sep = _sep(reason, "same conversation" if mode == "resume" else how)
    spec = {"mode": "resume"} if mode == "resume" else {"mode": "summary", "handoff": handoff or ""}
    spec.update({"message": note} if note else {})
    was = termrecord.stamp(d)
    try:
        termrecord.start_owing(Path(d), {"armed": bool(note), "asked": asked} if note else None, lambda: termsess.start(
            key, repo, pane, prelude=termsess.replay(key, pane) + sep, restart=spec, asked=asked))
    finally:
        new = _json(Path(d) / "started.json").get("rules")
        entry = {"at": time.time(), "repo": repo, "pane": pane, "reason": reason, "old": rec.get("rules"),
                 "new": new, "mode": termrecord.mode(d, mode, was) if handoff or mode == "resume" else "new", "context_tokens": tokens, **(extra or {})}
        termasleep.note(key, pane, {**(askq_wait.told(d) if note else {}), **((extra or {}).get("slept") or {})})      # both restarts
        termlimit.spend(d, limited)
        log(entry)
    return entry


def _asked(d):
    """When the turn the pane in `d` ended with a question Ve has not answered (it keeps waiting), else None."""
    kind, at = termwait.open_ask(d)
    return at if kind == "asked" else None


def _blocked(rec, key, pane, repo, cfg, ctx=False):
    """Why the pane in `rec` is not to be restarted at all now (before idleness), else "". `ctx`: a context
    threshold applies (`termctxrestart`) or it sleeps: a fresh pane goes on to the idle and context checks."""
    if termsess.status(key, pane)["state"] != "running":
        return "not running"
    is_stale, auto = stale(rec)
    if not is_stale and not ctx:
        return "fresh"
    if is_stale and not auto:
        return "started before rule fingerprints: restart it yourself"
    if not cfg.get("pane_auto_restart", True):
        return "auto restart off (pane_auto_restart)"
    return wired(repo)


def drop_ask(d):
    """Kill the handoff fork of the pane in dir `d`, if any (termsess.start / stop: it never outlives its session)."""
    if (Path(d) / "restart.json").exists() or str(d) in termhandoff._procs:
        _drop_ask(d, _json(Path(d) / "restart.json"))


def _drop_ask(d, ask):
    termhandoff.cancel(d, ask)
    try:
        os.unlink(Path(d) / "restart.json")
    except OSError:
        pass


def _sep(reason, how):
    """The one line between the old output and the new session."""
    return (f"{ptymodes.RESET}\x1b[0m\r\n\x1b[2m--- ccbridge {time.strftime('%Y-%m-%d %H:%M')}: {reason}; pane "
            f"restarted ({how}) ---\x1b[0m\r\n").encode()


def after_rename(stopped, spellings, dest):
    """Start again, in `dest`, the panes a `repo rename` stopped ([(key, pane)] under the old path's `spellings`):
    same key form, its conversation resumed (`sessions.json` was migrated), its old output first, and the
    re-arm message when its watch was armed (REARM, in the old dir when the new path had a dir of its own). -> [(key,
    pane, "running" | error)]; each start is logged. Called once the rename is done (status "renamed")."""
    from . import termrepos as tr
    out, done, reason = [], set(), "repo renamed"
    for key, pane in stopped:
        idx = next((tr.pane_keys(s).index(key) for s in spellings if key in tr.pane_keys(s)), 0)
        nk = tr.pane_keys(dest)[idx]
        if (nk, pane) in done:
            continue
        done.add((nk, pane))
        d = termsess.pane_path(nk, pane)
        was = termrecord.stamp(d)
        try:
            asked = _asked(d)
            armed = pane and any((p / REARM).exists() for p in (d, termsess.pane_path(key, pane)))
            spec = {"mode": "resume", "message": rearm(pane, "its repo was renamed", asked, d)} if armed else None
            old = termsess.replay(nk, pane) + _sep(reason, "in the new path")
            got = termrecord.start_owing(d, {"armed": True, "asked": asked} if armed else None, lambda: termsess.start(
                nk, dest, pane, prelude=old, restart=spec, asked=asked))
        except Exception as e:  # noqa: BLE001 - one pane failing must not keep the others stopped
            got = f"{type(e).__name__}: {e}"
        if pane:
            rules = _json(d / "started.json").get("rules")
            log({"at": time.time(), "repo": dest, "pane": pane, "reason": reason, "old": None, "new": rules,
                 "mode": termrecord.mode(d, "resume", was), "context_tokens": None, "result": got})
        out.append((nk, pane, got))
    return out


def _done(result):
    return "restarted" if isinstance(result, dict) else result


def check_pane(d, cfg, now=None):
    """One round for the pane in dir `d`: -> what happened ("fresh", "restarted", "asked", or why it waits)."""
    now = time.time() if now is None else now
    rec = _json(Path(d) / "started.json")
    pane, key, repo = rec.get("pane"), rec.get("key"), rec.get("repo")
    if not eureka_ids.valid(pane) or pane == 0 or not key or not repo or Path(d) != termsess.pane_path(key, pane):
        return "not a claude pane"
    if termsess.kind(pane) == "overview":
        return "the Overview pane is gone: not restarted"
    if not isinstance(repo, str) or not os.path.isdir(repo):      # before a stop: it could not be started again
        return "its repo is not a directory"
    if rec.get("rules") and not (isinstance(rec["rules"], str) and _FP.fullmatch(rec["rules"])):
        rec["rules"] = "unknown"                   # no fingerprint (any process of the pane can write it): stale
    ask = _json(Path(d) / "restart.json")
    limit = termctxrestart.threshold(cfg, repo, pane)
    waits, limited = termlimit.look(d, key, pane, cfg)
    move, held = termaccount.look(d, rec)
    at_limit, slept = bool(waits), {} if waits or move else termasleep.slept(d, key, pane, cfg, now)
    if move:                                       # it does not wait for the old account's usage
        waits, limited = termaccount.waits(d, cfg), None
    why = held or _blocked(rec, key, pane, repo, cfg, limit is not None or bool(slept or limited or waits or move)) or waits
    ok = not why
    if ok:
        ok, why = termsilent.idle(d, rec, move, now)
    if not ok:
        if ask or str(d) in termhandoff._procs:    # stopped / fresh / off / wired / busy again: no fork outlives it
            _drop_ask(d, ask)                      # (its handoff would miss this turn), review round 3 F03
        return termaccount.due(move, why)
    from . import termctx
    tokens = termctx.usage(repo, pane).get("context_tokens")
    sid = termctx.session_id(repo, pane) if limit else None
    rules, hit = limit is None and not (slept or limited or move) or stale(rec)[0], termctxrestart.due(limit, tokens, key, pane, sid)
    if not (rules or hit or slept or limited or move):      # fresh, below the threshold (or this conversation fell back)
        if ask or str(d) in termhandoff._procs:
            _drop_ask(d, ask)
        return "fresh"
    reason = "; ".join(x for x in (move and f"account changed: {move}", rules and f"rules updated ({rec['rules']} -> {fingerprint(repo, pane)})",
                                   hit and f"context >= {limit}", limited and "usage is back", slept and "asleep over its own work") if x)
    cause, trigger, because = termaccount.WORDS if move else termlimit.WORDS if limited and not rules and not hit else termasleep.words(rules, hit)
    kw = {"cause": cause, "extra": {"trigger": trigger, **({"session": sid} if hit else {}), **({"slept": slept} if slept else {}),
                                                     **({"limited": limited} if limited else {})}}

    def fallback(why):                             # --resume keeps the big context: never again in this conversation
        if move:                                   # never a resume across accounts
            late, why = termsilent.instead(d, rec, why)
            return _done(restart(d, rec, "summary", f"{reason}; {why}", tokens, late, now=now, **kw))
        got = restart(d, rec, "resume", f"{reason}; no handoff ({why})", tokens, now=now, **kw)
        if hit and isinstance(got, dict):
            termctxrestart.mark(key, pane, sid)
        return _done(got)
    if move and not termaccount.has_talk(termctx.session_id(repo, pane), tokens):
        return fallback("nothing to hand over")
    if not move and not hit and (not tokens or tokens < int(cfg.get("pane_resume_max_tokens", 150000))):
        return _done(restart(d, rec, "resume", reason, tokens, now=now, **kw))
    turn = _json(Path(d) / "activity.json").get("turn")

    def fork(new=False):
        termhandoff.cancel(d, ask)
        got = termaccount.fork(d, rec, termctx.session_id(repo, pane), now, turn, move, at_limit or new)
        if not got.get("nonce"):
            return fallback(got.get("error") or "no conversation id")
        ptyhost.write_json(str(Path(d) / "restart.json"), got)
        return termaccount.due(move, "handoff being written")
    if ask.get("rules") != rec["rules"] or ask.get("turn") != turn:   # no fork for this start and turn yet
        return fork()
    state = termhandoff.poll(d, ask, now)
    if state == "running":
        return termaccount.due(move, "handoff being written")
    text = termhandoff.read(d, ask) if state == "done" else ""
    if not text:
        return fork(True) if move and state == "done" and termaccount.again(d, ask) else fallback(state)
    msg = handoff_message(termhandoff.path(d), text, because, **({"new": termaccount.NEW} if move else {}))
    got = restart(d, rec, "summary", reason, tokens, msg, now=now, **kw)
    if hit and isinstance(got, dict):              # its new conversation is checked once (termctxrestart, F1)
        termctxrestart.started(key, pane, sid)
    return _done(got)


def check_all(cfg=None):
    """One round over every pane dir with a started.json (the board server's loop). -> {(key, pane): outcome}."""
    cfg = cfg if cfg is not None else config.load()
    out = {}
    termasleep.sample(cfg)
    with _round, termscan.one_table():
        termlimit.step(cfg)
        for sub in sorted(termsess.term_dir().iterdir()):
            rec = _json(sub / "started.json") if sub.is_dir() else {}
            if not rec.get("key") or not isinstance(rec["key"], str) or not eureka_ids.valid(rec.get("pane")):
                continue
            try:
                res = check_pane(sub, cfg)
            except Exception as e:  # noqa: BLE001 - one pane's failure never stops the others
                res = f"check failed: {type(e).__name__}: {e}"[:200]
            out[(rec["key"], rec.get("pane"))] = _last[(rec["key"], rec.get("pane"))] = res
    return out


def marker(key, pane):
    """The board's `rules` entry of a running claude / Eureka pane: {"stale", "auto", "waiting", "busy", "last", "moves"}."""
    d = termsess.pane_path(key, pane)
    rec = _json(d / "started.json")
    if not rec:
        return None
    is_stale, auto = stale(rec) if rec.get("repo") and rec.get("pane") else (True, False)
    says = termaccount.says(d, rec, _last.get((key, pane))) if auto else ""
    is_stale = is_stale or bool(says)
    return {"stale": is_stale, "auto": auto, "waiting": says or _last.get((key, pane)) if is_stale else None,
            "busy": eureka_busy(d, rec.get("repo"), is_stale, pane) if termsess.kind(pane) == "eureka"
            else busy(d) if is_stale else None,
            "last": last_restart(rec.get("repo"), pane), "moves": termaccount.moves(rec)}


def start_loop(every=EVERY):
    """The board server's periodic round (a daemon thread); never raises. -> an Event: set it to end the loop."""
    done = threading.Event()

    def run():
        while not done.wait(every):
            try:
                check_all()
            except Exception as e:  # noqa: BLE001 - the loop keeps running
                print(f"termrestart: {type(e).__name__}: {e}", file=sys.stderr)
    threading.Thread(target=run, name="termrestart", daemon=True).start()
    return done
