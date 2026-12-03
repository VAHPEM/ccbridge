# -*- coding: utf-8 -*-
"""Terminal tab: a Claude pane (1-6, Eureka 7; never the shell pane 0) restarts by itself when its rules change.

- **Fingerprint**: `fingerprint(repo, pane)` = sha256 of exactly what the pane loads as rules: `rules.md` (panes 1-6) or
  `eureka.md` (pane 7), every file of the mechanics plugin `orchestrator_rules/plugin/`, and for panes 1-6 the repo's
  override `~/.ccbridge/term/overrides/<name>.md` (so an override change hits only that repo's panes). `termsess.start`
  records it in the pane's started.json (with key, repo, pane) before the launcher reads the files. A running pane
  whose recorded fingerprint differs from the current one is **stale**; one recorded before this feature (no
  fingerprint, no hooks) is stale too but never restarts by itself (`auto` false: Ve restarts it).
- **Idle** (`idle`): the pane's Claude Code hooks (`termhook.py`, in its `--settings`) say its turn ended (Stop after
  the last UserPromptSubmit; or StopFailure, or Notification idle_prompt: an Esc-interrupted turn runs no Stop) with
  no prompt waiting for Ve (Notification permission_prompt / elicitation_*) and no subagent running; a SessionStart
  of an auto-compact (inside a running turn) changes nothing. UserPromptSubmit also fires on turns Claude Code starts
  by itself (a background task's completion, a queued message): those count as busy too, relied on here. No Bash
  command of the session still runs (a descendant whose argv names Claude Code's `shell-snapshots`: background work);
  nobody typed into the pane for `QUIET` seconds and nothing typed is unsent (the PTY host's input.json {"at",
  "draft"}: no restart over a draft, either mode). Nothing here ever kills a turn, types into a pane or answers a
  prompt: a pane that is not idle is checked again on the next round.
- **Rounds**: the board server runs `check_all` every `EVERY` seconds (`start_loop`, from `graphserver.serve`); off
  with config `pane_auto_restart=false`. A repo whose checkout holds a worker's wiring (or has a checkout-mode task
  about to wire it) waits: a pane started now would load that wiring.
- **Context** (`pane_resume_max_tokens`, `termctx.usage` of the pane's conversation): below it the pane restarts with
  `--resume` (same conversation, new rules: Claude Code takes `--append-system-prompt` / `--plugin-dir` from each
  start). Above it, mode summary: while the pane stays idle, a headless Claude Code on a fork of its conversation
  writes a handoff file (`termhandoff`: the pane is not touched, its conversation unchanged); then the pane restarts in
  a new conversation whose first message is that handoff. A new prompt in the pane meanwhile kills the fork (asked
  again once idle); a fork that fails, times out or writes no valid handoff: restart with `--resume` instead.
- **Output**: the old host's replay ring is given to the new host (`termsess.start(prelude=)`) followed by one
  separator line naming the reason, so the pane's screen shows the earlier output again.
- **Log**: one JSON line per restart in `~/.ccbridge/term/restarts.jsonl` {"at", "repo", "pane", "reason", "old",
  "new", "mode", "context_tokens"}; the board's pane entry (`marker`) shows the last one. Standard library only."""
import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import config, ptyhost, ptymodes, termhandoff, termlaunch, termsess, termwait

QUIET = 180.0                 # seconds without typing before a restart
EVERY = 15.0                  # seconds between the board server's rounds
HANDOFF_MAX = 40000           # characters of a handoff given to the new conversation
LOG_TAIL = 64 * 1024
_last = {}                    # (key, pane) -> why the last round did not restart it (the marker shows it)
_round = threading.Lock()


def sources(repo, pane):
    """[(label, path)] of what pane `pane` of `repo` loads as rules (see the module docstring)."""
    rules = termlaunch.RULES_DIR / ("eureka.md" if pane == termlaunch.EUREKA_PANE else "rules.md")
    out = [("rules", rules)]
    for top, dirs, files in os.walk(termlaunch.PLUGIN_DIR):
        dirs.sort()
        out += [("plugin/" + os.path.relpath(os.path.join(top, f), termlaunch.PLUGIN_DIR), Path(top) / f)
                for f in sorted(files)]
    if pane != termlaunch.EUREKA_PANE:
        out.append(("override", termlaunch.override_path(termlaunch.repo_name(repo))))
    return out


def fingerprint(repo, pane):
    h = hashlib.sha256()
    for label, path in sources(repo, pane):
        try:
            data = Path(path).read_bytes()
        except OSError:
            data = b"\0missing"
        h.update(f"{label}\0{len(data)}\0".encode() + data)
    return h.hexdigest()[:16]


def _json(path):
    try:
        with open(path) as fh:
            doc = json.load(fh)
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def stale(rec):
    """-> (stale?, auto?) of a running claude / Eureka pane's started.json `rec`."""
    if not rec.get("rules"):
        return True, False                                    # started before fingerprints (and hooks)
    return rec["rules"] != fingerprint(rec["repo"], rec["pane"]), True


def _shell_children(pid):
    """Bash commands of Claude Code (argv naming `shell-snapshots`) that still run under `pid`."""
    try:
        out = subprocess.run(["ps", "-axo", "pid=,ppid=,command="], capture_output=True, text=True,
                             timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    kids, cmd = {}, {}
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            kids.setdefault(int(parts[1]), []).append(int(parts[0]))
            cmd[int(parts[0])] = parts[2] if len(parts) > 2 else ""
    seen, todo = set(), list(kids.get(pid, []))
    while todo:
        p = todo.pop()
        if p not in seen:
            seen.add(p)
            todo += kids.get(p, [])
    return [p for p in seen if "/shell-snapshots/" in cmd.get(p, "")]


def _turn(act):
    """Why the session with hook record `act` (activity.json, not empty) is in the middle of something, else ""."""
    if act.get("state") != "idle":
        return "waiting for Ve's answer" if act.get("state") == "waiting" else "turn running"
    return "subagents running" if act.get("agents") else ""


def _background(d):
    """Why a Bash command of the pane in dir `d` still runs, or may (the process list could not be read), else ""."""
    child = termsess.read_state(d).get("child_pid")
    bg = _shell_children(child) if isinstance(child, int) else None
    return "process list unavailable" if bg is None else "background command running" if bg else ""


def busy(d):
    """What a restart of the pane in dir `d` would cut off now, for the page's question before it: "" = nothing known,
    None = the same without a hook record (a pane from before the hooks). It looks at the processes itself: the last
    round's outcome (`_last`) names only the first reason it met ("auto restart off", "typed recently"), not what
    runs. One `ps` per read, of a stale pane only (`marker`)."""
    act = _json(Path(d) / "activity.json")
    why = _turn(act) if act else ""
    if not why and _json(Path(d) / "input.json").get("draft") is True:
        why = "unsent input in the pane"
    return why or _background(d) or ("" if act else None)


def idle(d, now=None):
    """-> (idle?, why not) of the pane in dir `d` (see the module docstring)."""
    now = time.time() if now is None else now
    act = _json(Path(d) / "activity.json")
    if not act:
        return False, "no hook signal yet"
    if _turn(act):
        return False, _turn(act)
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
        if isinstance(e, dict) and e.get("repo") == repo and e.get("pane") == pane:
            return e
    return None


def restart(d, rec, mode, reason, tokens, handoff=None, now=None):
    """Stop the pane, start it again (`mode` resume | summary) with its old output first; logs. -> the log entry, or
    why not when the pane is no longer idle (a prompt sent since the round's idle check: never cut off)."""
    key, repo, pane = rec["key"], rec["repo"], rec["pane"]
    ok, why = idle(d, now)                     # again, right before the stop: the round's check may be stale
    if not ok:
        return why
    _drop_ask(d, _json(Path(d) / "restart.json"))
    termsess.stop(key, pane)
    old = termsess.replay(key, pane)
    sep = _sep(reason, "same conversation" if mode == "resume" else "new conversation with a handoff summary")
    spec = {"mode": mode, "handoff": handoff} if mode == "summary" else {"mode": "resume"}
    try:
        termsess.start(key, repo, pane, prelude=old + sep, restart=spec, asked=_asked(d))
    finally:
        new = _json(Path(d) / "started.json").get("rules")
        entry = {"at": time.time(), "repo": repo, "pane": pane, "reason": reason, "old": rec.get("rules"),
                 "new": new, "mode": mode, "context_tokens": tokens}
        log(entry)
    return entry


def _asked(d):
    """When the turn the pane in `d` ended with a question Ve has not answered (it keeps waiting), else None."""
    kind, at = termwait.open_ask(d)
    return at if kind == "asked" else None


def _blocked(rec, key, pane, repo, cfg):
    """Why the pane in `rec` is not to be restarted at all now (before idleness), else ""."""
    if termsess.status(key, pane)["state"] != "running":
        return "not running"
    is_stale, auto = stale(rec)
    if not is_stale:
        return "fresh"
    if not auto:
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
    same key form, its conversation resumed (`sessions.json` was migrated), its old output first. -> [(key, pane,
    "running" | error)]; each start is logged. Called once the rename is done (status "renamed")."""
    from . import termrepos as tr
    out, done = [], set()
    for key, pane in stopped:
        idx = next((tr.pane_keys(s).index(key) for s in spellings if key in tr.pane_keys(s)), 0)
        nk = tr.pane_keys(dest)[idx]
        if (nk, pane) in done:
            continue
        done.add((nk, pane))
        reason = "repo renamed"
        try:
            got = termsess.start(nk, dest, pane, prelude=termsess.replay(nk, pane) + _sep(reason, "in the new path"),
                                 asked=_asked(termsess.pane_path(nk, pane)))
        except Exception as e:  # noqa: BLE001 - one pane failing must not keep the others stopped
            got = f"{type(e).__name__}: {e}"
        if pane:
            rules = _json(termsess.pane_path(nk, pane) / "started.json").get("rules")
            log({"at": time.time(), "repo": dest, "pane": pane, "reason": reason, "old": None, "new": rules,
                 "mode": "resume", "context_tokens": None, "result": got})
        out.append((nk, pane, got))
    return out


def _done(result):
    return "restarted" if isinstance(result, dict) else result


def handoff_message(path, text):
    if len(text) > HANDOFF_MAX:
        text = text[:HANDOFF_MAX] + f"\n[handoff cut at {HANDOFF_MAX} characters; the whole file: {path}]"
    return (f"[ccbridge] This pane was restarted because its rules changed. The previous conversation was long, so "
            f"this is a new one; your previous session wrote this handoff ({path}):\n\n{text}\n\n"
            f"Continue from it under the current rules.")


def check_pane(d, cfg, now=None):
    """One round for the pane in dir `d`: -> what happened ("fresh", "restarted", "asked", or why it waits)."""
    now = time.time() if now is None else now
    rec = _json(Path(d) / "started.json")
    pane, key, repo = rec.get("pane"), rec.get("key"), rec.get("repo")
    if pane not in range(1, 8) or not key or not repo or Path(d) != termsess.pane_path(key, pane):
        return "not a claude pane"
    ask = _json(Path(d) / "restart.json")
    why = _blocked(rec, key, pane, repo, cfg)
    ok = not why
    if ok:
        ok, why = idle(d, now)
    if not ok:
        if ask or str(d) in termhandoff._procs:    # stopped / fresh / off / wired / busy again: no fork outlives it
            _drop_ask(d, ask)                      # (its handoff would miss this turn), review round 3 F03
        return why
    from . import termctx
    tokens = termctx.usage(repo, pane).get("context_tokens")
    reason = f"rules updated ({rec['rules']} -> {fingerprint(repo, pane)})"
    if not tokens or tokens < int(cfg.get("pane_resume_max_tokens", 150000)):
        return _done(restart(d, rec, "resume", reason, tokens, now=now))
    turn = _json(Path(d) / "activity.json").get("turn")
    if ask.get("rules") != rec["rules"] or ask.get("turn") != turn:   # no fork for this start and turn yet
        termhandoff.cancel(d, ask)
        sid = termctx.session_id(repo, pane)
        try:
            ask = dict(termhandoff.start(d, repo, sid, now), rules=rec["rules"], turn=turn) if sid else {}
        except OSError as e:
            ask = {"error": f"{type(e).__name__}: {e}"}
        if not ask.get("nonce"):
            why = ask.get("error") or "no conversation id"
            return _done(restart(d, rec, "resume", f"{reason}; no handoff ({why})", tokens, now=now))
        ptyhost.write_json(str(Path(d) / "restart.json"), ask)
        return "handoff being written"
    state = termhandoff.poll(d, ask, now)
    if state == "running":
        return "handoff being written"
    text = termhandoff.read(d, ask) if state == "done" else ""
    if not text:
        return _done(restart(d, rec, "resume", f"{reason}; no handoff ({state})", tokens, now=now))
    return _done(restart(d, rec, "summary", reason, tokens, handoff_message(termhandoff.path(d), text), now=now))


def check_all(cfg=None):
    """One round over every pane dir with a started.json (the board server's loop). -> {(key, pane): outcome}."""
    cfg = cfg if cfg is not None else config.load()
    out = {}
    with _round:
        for sub in sorted(termsess.term_dir().iterdir()):
            rec = _json(sub / "started.json") if sub.is_dir() else {}
            if not rec.get("key"):
                continue
            try:
                res = check_pane(sub, cfg)
            except Exception as e:  # noqa: BLE001 - one pane's failure never stops the others
                res = f"check failed: {type(e).__name__}: {e}"[:200]
            out[(rec["key"], rec.get("pane"))] = _last[(rec["key"], rec.get("pane"))] = res
    return out


def marker(key, pane):
    """The board's `rules` entry of a running claude / Eureka pane: {"stale", "auto", "waiting", "busy", "last"}."""
    d = termsess.pane_path(key, pane)
    rec = _json(d / "started.json")
    if not rec:
        return None
    is_stale, auto = stale(rec) if rec.get("repo") and rec.get("pane") else (True, False)
    return {"stale": is_stale, "auto": auto, "waiting": _last.get((key, pane)) if is_stale else None,
            "busy": busy(d) if is_stale else None,
            "last": last_restart(rec.get("repo"), pane)}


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
