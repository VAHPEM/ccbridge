# -*- coding: utf-8 -*-
"""The Eureka pane of a repo (Terminal-tab pane `termsess.EUREKA_PANE` = 7): opened and closed by ccbridge through
the board server (docs/design/EUREKA.md "Pane plan").

CLI side (Ve's process): `ensure_open(cfg, repo)` -> "running" | "already running": (1) `termrepos.register(real)`
(the repo becomes a Terminal repo if it was not one), (2) `boardserver.ensure_server(cfg)` (under launchd when the
LaunchAgent is loaded: the pane's host is then attributed to the board, LESSONS "TCC") and `_prove` (only
one's own board gets the login: its private socket `boardsock`, else the port, `boardproof.host`), (3) a one-shot login minted
here (`termauth.new_login(port, secret, ttl=LOGIN_TTL)`: it evicts no browser login and, marked `fixed`, is never
renewed), `GET /api/term/token` with its cookie, then `POST /api/term/eureka {"repo": key, "op": "open"}` with cookie, `X-CCB-Token` and the board's own
`Origin`, (4) `termauth.revoke(value)` in a `finally`, on every path. `close(cfg, repo)` does the same with
op "close" (nothing to do when the pane is not listed); `restart(cfg, repo)` with op "restart", `"by": "cli"`.
`reap(cfg, now=None)` is tick's
`eureka_sched.round`: it closes, through that endpoint, a released Eureka (its REQ ended: `eureka_release`) once idle,
and one whose owner has no open REQ (at once when another owner waits for a slot, else once its newest activity, REQ
`updated` or the pane's launch, is older than IDLE_CLOSE) and opens one per owner with open REQs (limit, memory guard:
`eureka_sched`). Failures: `PaneError`.
Board side (`webterm_eureka.post`, after the cookie / token / Origin checks): `server_open(key, rp, pid)` =
`termsess.start(key, rp, pid, fresh=True)`, `server_close(key, .., pid)` = `termsess.forget(key, pid)`,
`server_restart(key, rp, by, pid)` = stop + start of a listed pane with `--resume` (the card's Restart button).
`pid`: 7 (the shared Eureka, the default everywhere) or `e:<owner>` (`eureka_ids`): the CLI side sends `"owner"`.
REQ state is read (never written) from `~/.ccbridge/eureka/reqs/*/req.json` (EUREKA.md "Contracts"); a malformed
file is skipped. Standard library only.

Worker wiring (`eureka_guard`, re-exported here): the pane's cwd is the checkout, which a checkout-mode task wires;
the pane must never see that. One flock (`guard_lock()`) serializes `create_task`'s decision (a listed pane of the
checkout: `--worktree auto` takes a worktree, `--worktree no` is refused before the task exists) and `ensure_open`
(an open checkout-mode task on the checkout, or leftover wiring: the pane waits, `req:wiring` for the Factory, tick
opens it later). Checkouts are compared by the identity of their git toplevel, never by path strings."""
import contextlib
import http.client
import json
import os
import threading
import time
from datetime import datetime

from . import config, eureka_ids, eureka_release, eureka_sleep, jobs, repoid_now, tasks, termsess
from .orch_base import OrchestratorError

IDLE_CLOSE = 600.0                       # s without an open REQ before `reap` closes the pane
OPEN_STATES = ("submitted", "working", "input_required")
LOGIN_TTL = 120.0                        # s the CLI's one-shot login lives at most (revoked right after use)
HTTP_TIMEOUT = 60.0                      # s per request (opening waits for the host: termsess.START_WAIT)


_restarting, _restart_guard = set(), threading.Lock()     # key (pane 7) / (key, pid) whose Restart runs: refused again


class PaneError(Exception):
    pass


class Refused(PaneError):
    """The board refused the op (409): the pane is as it was."""


# who asked for a restart -> (its first message's reason, its termrestart log reason); a fixed set, never free text
BY = {"page": ("by Ve, from the page", "restarted from the page"),
      "cli": ("by an orchestrator, from the CLI: `ccbridge eureka restart`",
              "restarted from the CLI by an orchestrator (`ccbridge eureka restart`)")}


# --- REQ state (read only) -----------------------------------------------------------------------
def reqs_dir():
    return config.home() / "eureka" / "reqs"


def reqs():
    """Every readable req.json as a dict with a string `id` and `repo`; malformed files skipped."""
    if tasks.on():
        from . import eureka_store
        return [r for r in eureka_store.all_reqs() if isinstance(r.get("repo"), str)]
    out, base = [], reqs_dir()
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return out
    for name in names:
        try:
            with open(base / name / "req.json", encoding="utf-8") as f:
                doc = json.load(f)
        except (OSError, ValueError, UnicodeDecodeError):
            continue
        if isinstance(doc, dict) and isinstance(doc.get("id"), str) and isinstance(doc.get("repo"), str):
            out.append(doc)
    return out


def _same(path, real):
    return isinstance(path, str) and bool(path) and os.path.realpath(path) == os.path.realpath(real)


def of_repo(r, real):
    """REQ `r` is worked by the Eurekas of the folder `real`: its repository's first clone now."""
    return repoid_now.of(r) == os.path.realpath(real)


def mine(r, pid=None):
    """REQ `r` is for the Eureka `pid`: any REQ for None; for the shared pane 7 every REQ of its repo until the role
    gate knows owners (`eureka_ids.gate_ready`), then those without a (valid) owner; for `e:<owner>` its owner's."""
    if pid is None:
        return True
    if pid == eureka_ids.SHARED:
        return not eureka_ids.gate_ready() or not eureka_ids.valid_owner(r.get("owner") or None)
    return r.get("owner") == eureka_ids.owner_of_pid(pid)


def open_reqs(real=None, pid=None, awake=False):
    """The open REQs (state submitted | working | input_required), of the repo at `real` when given (of the Eureka
    `pid`'s owner when given: `mine`); `awake`: without those asleep (`eureka_sleep`)."""
    return [r for r in reqs() if r.get("state") in OPEN_STATES and (real is None or of_repo(r, real))
            and mine(r, pid) and not (awake and eureka_sleep.asleep(r))]


def _ts(iso):
    """An ISO-8601 time (`jobs.now_iso`: +HHMM, or +HH:MM) -> epoch seconds, or None."""
    if not isinstance(iso, str):
        return None
    for parse in (lambda s: datetime.strptime(s, "%Y-%m-%dT%H:%M:%S%z"), datetime.fromisoformat):
        try:
            d = parse(iso)
        except ValueError:
            continue
        return d.timestamp() if d.tzinfo else None
    return None


def last_activity(real, docs=None, pid=None):
    """The newest `updated` (else `created`) of the repo's REQs (`mine` of `pid`) as epoch seconds, or None."""
    times = [_ts(r.get("updated")) or _ts(r.get("created")) for r in (reqs() if docs is None else docs)
             if of_repo(r, real) and mine(r, pid)]
    times = [t for t in times if t is not None]
    return max(times) if times else None


# --- board side ----------------------------------------------------------------------------------
def _pid(pid, start=False):
    if eureka_ids.kind(pid) != "eureka" or not eureka_ids.valid(pid):
        raise ValueError(f"not a Eureka pane id: {pid!r}")
    if start and pid != eureka_ids.SHARED and not eureka_ids.gate_ready():   # close stays allowed
        raise PaneError("an owner's Eureka starts once the role gate knows it (G-13 wave 2): use the shared one")
    return pid


def server_open(key, rp, pid=eureka_ids.SHARED):
    """-> "running" | "already running" | "exited" (the child ended at once). TermError when the host fails."""
    pid = _pid(pid, True)
    with termsess._lock(key, pid):
        before = termsess.status(key, pid)["state"]
        if before != "running":
            try:                                          # a new conversation, for this REQ (a woken one: its handoff)
                rid = eureka_sleep.resume(rp, pid)
            except (LookupError, OrchestratorError) as e:
                raise PaneError(f"its REQ cannot be written: {e}") from e
            eureka_release.mark_open(termsess.pane_dir(key, pid), req=rid)
        state = termsess.start(key, rp, pid, fresh=True)
    return "already running" if before == "running" and state == "running" else state


def server_close(key, rp=None, if_idle=False, pid=eureka_ids.SHARED):
    """Stop + forget the Eureka `pid` -> "forgotten"; with `if_idle` (reap) "kept" when a released pane is not idle any
    more, or any other has an open REQ of its owner (`eureka_release.keep`), checked under the pane's lock right before
    the stop (a turn or a REQ that started after reap's scan keeps its pane)."""
    pid = _pid(pid)

    def keep():
        launched = next((t for r, p, t in eureka_ids.open_pids() if p == pid and _same(r, rp)), None)
        return eureka_release.keep(rp, pid, launched)
    if not (if_idle and rp):
        return termsess.forget(key, pid)
    from . import termrestart
    with termrestart._round:                                # no rules restart between the check and the stop
        return termsess.forget(key, pid, keep=keep)


def server_restart(key, rp, by="page", pid=eureka_ids.SHARED):
    """The page's Restart (Ve; `by` "cli": `ccbridge eureka restart`, an orchestrator, see BY): stop pane 7 and start
    it again with the same conversation and its old output first ->
    "running" | "exited". Only a pane ccbridge opened (listed) and whose checkout holds no worker wiring; a refusal
    (PaneError) changes nothing. The new host is the board's child in the same pane dir: state.json (pid, start time)
    and role.json are written again by `termsess.start`, so the role follows it and the old host's tree is dead.
    Locks: `guard_lock()` (no task wires the checkout meanwhile), the rules rounds' (no automatic restart in between),
    the pane's (no close / open in between)."""
    from . import termrepos, termrestart
    pane, real = _pid(pid, True), os.path.realpath(str(rp))
    d, (note_why, log_why) = termsess.pane_path(key, pane), BY[by]
    rk = key if pane == eureka_ids.SHARED else (key, pane)
    with _restart_guard:
        if rk in _restarting:
            raise PaneError("the Eureka pane is being restarted already")
        _restarting.add(rk)
    try:
        with guard_lock(), termrestart._round, termsess._lock(key, pane):
            if not (d / "state.json").exists():                    # listed: started once, not forgotten
                raise PaneError("the Eureka pane is not open: ccbridge opens it (`ccbridge eureka open`)")
            if termsess.read_state(d).get("repo") not in (None, real):
                raise PaneError("the Eureka pane runs for another path: close it first")
            if termrepos.renaming(real):
                raise PaneError(f"{real} is being renamed or deleted")
            from . import stopall
            if stopall.stopped():                                  # Stop all: its stop would stay a stop
                raise PaneError(stopall.line() or "Stop all")
            why = wait_reason(real)
            if why is not None:
                raise PaneError(wait_text(real, why))
            rec, asked = termrestart._json(d / "started.json"), termrestart._asked(d)
            termsess.stop(key, pane)
            note = termrestart.rearm(pane, note_why, asked)          # its watch ended with the old host
            state = termsess.start(key, real, pane, restart={"mode": "resume", "message": note}, asked=asked,
                                   prelude=termsess.replay(key, pane) + termrestart._sep("Restart", "same conversation"))
            termrestart.log({"at": time.time(), "repo": real, "pane": pane, "reason": log_why,
                             "old": rec.get("rules"), "new": termrestart._json(d / "started.json").get("rules"),
                             "mode": "resume", "context_tokens": None})
            return state
    finally:
        with _restart_guard:
            _restarting.discard(rk)


# --- CLI side ------------------------------------------------------------------------------------
def _key(real):
    from . import webterm
    return webterm.repo_key(real)


def _real(repo):
    real = os.path.realpath(os.path.expanduser(str(repo or "")))
    if not repo or not os.path.isdir(real):
        raise PaneError(f"not a directory: {repo!r}")
    return real


def _http(port, method, path, headers, body=None):
    """-> (status, JSON doc or {}) from the own board; PaneError when it cannot be reached. The headers hold a login:
    `boardsock.request` proves whose board it is before they are sent. Without a proven socket (a board from before it,
    macOS, a record that is not written) the port, with the port's own proof."""
    from . import boardsock
    data = json.dumps(body).encode() if body is not None else b""
    hdrs = dict(headers, Host=f"127.0.0.1:{port}")
    if data:
        hdrs.update({"Content-Type": "application/json", "Content-Length": str(len(data))})
    try:
        try:
            status, _, raw = boardsock.request(method, path, headers=hdrs, body=data, timeout=HTTP_TIMEOUT)
        except boardsock.NotOwn:                         # Stopped too: nothing was sent, so nothing is done twice
            status, raw = _by_port(port, method, path, hdrs, data)
    except (OSError, http.client.HTTPException) as e:
        raise PaneError(f"board server not reachable on port {port}: {type(e).__name__}: {e}") from e
    try:
        doc = json.loads(raw.decode("utf-8")) if raw else {}
    except (ValueError, UnicodeDecodeError):
        doc = {}
    return status, doc if isinstance(doc, dict) else {}


def _by_port(port, method, path, headers, data):
    """`_http`'s request over 127.0.0.1:port: once connected, and before the login is sent, whose board has the port is
    looked at again."""
    from . import boardproof
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=HTTP_TIMEOUT)
    try:
        c.connect()
        if boardproof.check(port) is None:
            raise PaneError(f"board server on port {port} ended meanwhile")
        c.request(method, path, body=data or None, headers=headers)
        r = c.getresponse()
        return r.status, r.read(65536)
    except boardproof.NotOwn as e:
        raise PaneError(str(e)) from e
    finally:
        c.close()


def _prove(port, what):
    """Own board, or PaneError: asked before a login is made. `ensure_server` has waited for the start already."""
    from . import boardproof, boardsock
    with contextlib.suppress(boardsock.NotOwn):
        if boardsock.state() is not None:
            return
    try:
        boardproof.host(port, wait=2.0)
    except boardproof.NotOwn as e:
        raise PaneError(str(e) + (f" ({what})" if what and what != "already running" else "")) from e


def _post(cfg, real, op, keep=None, by=None, pid=eureka_ids.SHARED):
    """The one-shot login, GET the token, POST /api/term/eureka; the login is revoked on every path. `keep()`
    (reap's close) is asked again once the board runs, right before the POST: true -> "kept", nothing sent."""
    from . import boardserver, termauth
    try:
        _, what = boardserver.ensure_server(cfg)
    except Exception as e:  # noqa: BLE001 - any failure to start the board is "no board server"
        raise PaneError(f"board server not started: {type(e).__name__}: {e}") from e
    if keep is not None and keep():
        return "kept"
    port = int(cfg["graph_port"])
    _prove(port, what)
    value = termauth.new_login(port, termauth.ensure_secret(), ttl=LOGIN_TTL)
    try:
        auth = {"Cookie": f"{termauth.cookie_name(port)}={value}", "Origin": f"http://127.0.0.1:{port}"}
        st, doc = _http(port, "GET", "/api/term/token", auth)
        if st != 200 or not isinstance(doc.get("token"), str):
            raise PaneError(f"board server on port {port} gave no terminal token ({st} {doc.get('error', '')}; "
                            f"{what or 'running'})".rstrip())
        st, doc = _http(port, "POST", "/api/term/eureka", dict(auth, **{"X-CCB-Token": doc["token"]}),
                        dict({"repo": _key(real), "op": op}, **({"if_idle": True} if keep is not None else {}),
                             **({"by": by} if by else {}),
                             **({"owner": eureka_ids.owner_of_pid(pid)} if pid != eureka_ids.SHARED else {})))
        if st == 409:
            raise Refused(f"board server refused {op} ({st}): {doc.get('error', '')}".rstrip(": "))
        if st != 200:
            raise PaneError(f"board server refused {op} ({st}): {doc.get('error', '')}".rstrip(": "))
        return str(doc.get("state") or "")
    finally:
        termauth.revoke(value)


def _owned(pid):
    """`_post`'s pid argument: none for the shared pane 7 (its request is exactly as before)."""
    return {} if pid == eureka_ids.SHARED else {"pid": pid}


def ensure_open(cfg, repo, pid=eureka_ids.SHARED):
    """Open the repo's Eureka pane (idempotent). -> "running" | "already running" | "waiting: <why>" (an open
    checkout-mode task's wiring is, or will be, in the checkout, or leftover wiring is: `eureka_guard`; tick opens it
    later); PaneError otherwise. The check and the open hold `guard_lock()`, as `create_task`'s decision does."""
    from . import termrepos
    real = _real(repo)
    termrepos.register(real)
    with guard_lock():
        why = wait_reason(real)  # a checkout-mode task, or leftover wiring (also a listed, exited pane: a restart)
        if why is not None:
            return mark_waiting(real, why, pid)
        state = _post(cfg, real, "open", **_owned(pid))
        clear_waiting(real, pid)
    if state not in ("running", "already running"):
        raise PaneError(f"the Eureka pane's host did not stay up (state {state or 'unknown'}): see its pane")
    return state


def restart(cfg, repo, pid=eureka_ids.SHARED):
    """`ccbridge eureka restart`: the page's Restart of the repo's open Eureka pane (same conversation, resume), through
    the board server, said to come from the CLI (BY["cli"]). -> "running" | "exited"; Refused: not open, wiring, ..."""
    real = _real(repo)
    if not is_open(real, pid):
        raise Refused("the Eureka pane is not open: ccbridge opens it (`ccbridge eureka open`)")
    return _post(cfg, real, "restart", by="cli", **_owned(pid))


def is_open(real, pid=eureka_ids.SHARED):
    """The Eureka `pid` (pane 7: the shared one) of the repo is listed (a state.json: running or exited, not
    forgotten)."""
    pid = _pid(pid)
    if pid == eureka_ids.SHARED:
        return pid in termsess.listed(_key(real))
    return (termsess.pane_path(_key(real), pid) / "state.json").exists()


def close(cfg, repo, pid=eureka_ids.SHARED):
    """Close (forget) the repo's Eureka pane through the board server. -> "closed" | "not open". A pane that waits
    for a checkout-mode task waits no more: tick will not open it."""
    real = _real(repo)
    clear_waiting(real, pid)
    if not is_open(real, pid):
        return "not open"
    _post(cfg, real, "close", **_owned(pid))
    return "closed"


def open_panes():
    """[(real repo path, launch time)] of every listed Eureka pane, any owner (`eureka_ids.open_pids`: role.json
    written by `termsess.start`, trusted only in the dir named by its repo's key and owner; launch = its mtime)."""
    return [(rp, launched) for rp, _pid, launched in eureka_ids.open_pids()]


def _busy(rp, launched, now, pid=None):
    """The repo at `rp` has an open REQ that is not asleep (`mine` of `pid`), or such REQ activity (or the pane's launch) younger than
    IDLE_CLOSE (fresh scan)."""
    docs = [r for r in reqs() if of_repo(r, rp) and mine(r, pid)]
    if any(eureka_sleep.wants(r) for r in docs):
        return True
    return now - max(t for t in (last_activity(rp, docs), launched) if t is not None) < IDLE_CLOSE


def reap(cfg, now=None):
    """tick's Eureka round: `eureka_sched.round` (the wiring retries, idle / pressed closes, opens per owner within
    `eureka_max` and the memory guard). -> its lines."""
    from . import eureka_sched
    return eureka_sched.round(cfg, now=now)


# --- worker wiring: never in the pane's checkout (eureka_guard) ---------------------------------------
from .eureka_guard import (checkout_id, checkout_of, clear_waiting, decide_worktree, guard_lock,  # noqa: E402,F401
                           leftover_wiring, mark_waiting, pane_listed, retry_waiting, wait_reason, wait_text,
                           waiting_panes, wiring_blocker, wiring_items)
