# -*- coding: utf-8 -*-
"""The processes of a REQ background run (`orch_reqbg`): start one detached, look at it, stop its tree, and the
wrapper that waits for it.

A run is `python -m ccbridge.reqbg_proc RID NAME TOKEN CWD -- ARGV...` (the wrapper, the recorded pid: the top of
the tree, its own session and process group) started through `stopall_bg.osl.spawn` (double fork, new session,
stdin /dev/null, stdout / stderr appended to the run's files, no inherited pipe; never launchd, never respawned). The
wrapper starts ARGV in CWD with the run's environment, waits for it once, and writes its exit code and end time to
the record (`eureka_store.update_bg`) when the record is still this start's (`token`) and `running`: a pause / stop
marks the record first, so a run it kills never reads as "ended". Its own environment adds only CCBRIDGE_HOME (and
the suite's forbid list), never passed to ARGV. Identity: a signal only reaches a pid whose start time (`ps lstart`)
is still the one seen (`stopall_bg.stop`); a failed `ps` is "could not look", never "gone". After the end the wrapper
stays while anything else of the run lives in its session (`_linger`): that live leader is how `orch_base.reqbg_linked`
refuses a run's process the orchestrator's commands. Standard library only."""
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from . import box, box_check, config, proctree, reqbg_bwrap

PKG_PARENT = str(Path(__file__).resolve().parent.parent)      # `-m ccbridge.reqbg_proc` imports from here
OWN_VARS = ("CCBRIDGE_HOME", config.FORBID_VAR)               # the wrapper's own: never the run's


GATE = ".reqbg-gate"          # P6: a file in the home every run's ARGV is denied to read (`confined`)
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
# Round 6: ARGV runs confined (the wrapper stays outside and writes the record) under an ALLOW-list for writes: only
# the ccbridge home's scratch/ (minus scratch/orchestrator/; the run's out dir is in it) and logs/, the temp dirs, the
# user's ~/Library/Caches and ~/.cache, and /dev/null, /dev/tty*, /dev/fd. Nothing else: no repo, no dotfile, no Python
# user site (P12). No way out of the sandbox: exec of launchctl / open / osascript / crontab / at / automator denied
# (by path and signing identifier: a copy is refused too), AppleEvents and the LaunchServices services denied (P11).
# No read of a home's term/ (Terminal login secret, cookies, pane sockets: P13) or ~/.ssh. The sandbox is inherited
# and cannot be left, so a fully detached descendant is still refused (`confined`). Paths as given and resolved (the
# sandbox matches resolved ones); the user's home both by HOME and by the password database. SBPL: the last match
# wins, so the order below is the precedence (a home or HOME inside a temp dir is still denied).
# Linux: the same limits by bubblewrap, `reqbg_bwrap`; `popen`, `preflight` and `confined` choose.
NO_EXEC = ("/bin/launchctl", "/usr/bin/open", "/usr/bin/osascript", "/usr/bin/osacompile", "/usr/bin/crontab",
           "/usr/bin/at", "/usr/bin/batch", "/usr/bin/automator")
NO_EXEC_IDS = ("com.apple.xpc.launchctl", "com.apple.open", "com.apple.osascript", "com.apple.osacompile",
               "com.apple.crontab", "com.apple.at", "com.apple.batch", "com.apple.automatorCLI")
LAUNCHCTL_ID = NO_EXEC_IDS[0]
TEMP_DIRS = ("/private/tmp", "/private/var/folders", "/tmp", "/var/folders")
UNIX_OK = ("/private/var/run/mDNSResponder", "/private/var/run/syslog")  # the only unix sockets a run may connect to


def _q(s):
    if any(c in s for c in '"\\\n\r\0'):
        raise RuntimeError(f"a path the sandbox profile cannot hold: {s!r}")
    return f'"{s}"'


def _both(p):
    return sorted({os.path.abspath(p), os.path.realpath(p)})


def _users():
    import pwd
    out = {os.path.expanduser("~")}
    try:
        out.add(pwd.getpwuid(os.getuid()).pw_dir)
    except KeyError:
        pass
    return sorted({x for u in out if u and u != "/" for x in _both(u)})


def homes(home=None):
    """The ccbridge homes a run is kept from: this one and the user's default `~/.ccbridge` (both spellings)."""
    hs = {str(home or config.home())} | {os.path.join(u, ".ccbridge") for u in _users()}
    return sorted({x for h in hs for x in _both(h)})


def _sub(*paths):
    return " ".join(f"(subpath {_q(x)})" for p in paths for x in _both(p))


def profile(home=None):
    """The run's sandbox profile (SBPL) for `home` (default: this home)."""
    hs, us = homes(home), _users()
    temp = list(TEMP_DIRS) + ([os.environ["TMPDIR"]] if os.path.isabs(os.environ.get("TMPDIR", "")) else [])
    j = os.path.join
    rules = ["(version 1)(allow default)", "(deny file-write*)",
             f"(allow file-write* {_sub(*temp)} (literal \"/dev/null\") (regex #\"^/dev/tty\") (subpath \"/dev/fd\"))",
             f"(deny file-write* {_sub(*us)})",
             f"(allow file-write* {_sub(*[j(u, 'Library', 'Caches') for u in us] + [j(u, '.cache') for u in us])})",
             f"(deny file-write* file-read* {_sub(*[j(h, 'term') for h in hs] + [j(u, '.ssh') for u in us])})",
             f"(deny file-write* {_sub(*hs)})",
             f"(allow file-write* {_sub(*[j(h, d) for h in hs for d in ('scratch', 'logs')])})",
             f"(deny file-write* {_sub(*[j(h, 'scratch', 'orchestrator') for h in hs])})",
             "(deny file-read* file-write* " + " ".join(f"(literal {_q(j(h, GATE))})" for h in hs) + ")",
             "(deny process-exec " + " ".join(f"(literal {_q(x)})" for x in NO_EXEC)
             + " " + " ".join(f'(signing-identifier "{i}")' for i in NO_EXEC_IDS) + ")",
             "(deny appleevent-send)",
             # P14: connect() to a unix socket is network-outbound, not file-read: pane hosts, Claude Code, MCP
             # servers and other agents listen on them. Only DNS and syslog; TCP / UDP stay open.
             "(deny network-outbound (remote unix-socket))",
             "(allow network-outbound " + " ".join(f"(remote unix-socket (path-literal {_q(s)}))" for s in UNIX_OK)
             + ")",
             '(deny mach-lookup (global-name-regex #"^com\\.apple\\.coreservices\\.") '
             '(global-name-regex #"^com\\.apple\\.lsd\\."))']
    return "\n".join(rules)


def gate_file(home=None):
    return Path(home or config.home()) / GATE


def confined():
    """True when this process runs in a req bg run's sandbox: a home's gate file is denied to it (EPERM), where any
    other process sees it or finds none. Refuses only, grants nothing; never writes; no env read but the home naming
    the store acted on (plus the user's default home: another home is not the store the run is kept from). On Linux
    the sandbox's own marker says it, whatever home the environment names."""
    if proctree._linux():
        return reqbg_bwrap.marked()
    for h in {str(config.home())} | {os.path.join(u, ".ccbridge") for u in _users()}:
        try:
            os.stat(os.path.join(h, GATE))
        except PermissionError:
            return True
        except OSError:
            pass
    return False


def sandboxed(run, home=None):
    """`run` prefixed with `sandbox-exec` and the run's profile for `home` (default: this home)."""
    return [SANDBOX_EXEC, "-p", profile(home), "--"] + list(run)


def popen(run, home=None, cwd=None, out=None, **kw):
    """`subprocess.Popen` of `run` in this system's sandbox; with the box on in the box, where it writes only its folder `out`."""
    cfg = config.load()
    if box.on(cfg):
        return box.popen(box.reqbg(cfg, cwd or os.getcwd(), str(out)), run, cwd, **kw)
    if proctree._linux():
        return reqbg_bwrap.popen(run, home, cwd, **kw)
    return subprocess.Popen(sandboxed(run, home), cwd=cwd, **kw)


def preflight(home=None):
    """Fail closed (P6): raise RuntimeError unless the sandbox works here (`sandbox-exec` there, the profile valid; on
    Linux a tiny run under bubblewrap whose limits hold): a run never starts unconfined."""
    if proctree._linux():
        cfg = config.load()
        why = box_check.probe(cfg) if box.on(cfg) else reqbg_bwrap.probe(home)
        if why:
            raise RuntimeError(why)
        return
    if not os.access(SANDBOX_EXEC, os.X_OK):
        raise RuntimeError(f"no {SANDBOX_EXEC}: a REQ background run runs only in its sandbox")
    try:
        p = subprocess.run(sandboxed(["/usr/bin/true"], home), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.PIPE, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RuntimeError(f"the run's sandbox could not be tried: {type(e).__name__}: {e}") from None
    if p.returncode != 0:
        msg = p.stderr.decode("utf-8", "replace").strip().splitlines()[:1]
        raise RuntimeError(f"the run's sandbox does not work here (exit {p.returncode}: {msg[0] if msg else '?'})")


def make_gate(home=None):
    """The (empty) gate file in the home, made before a run starts (by the wrapper: outside the sandbox)."""
    g = gate_file(home)
    g.parent.mkdir(parents=True, exist_ok=True)
    if not g.exists():
        g.touch()
    return g


def run_env(env):
    """What the run gets of `env`: `stopall_bg.clean_env`'s allowlist (secrets and session wiring dropped), and no
    kill tag either: a pane's restart or Stop all's anonymous-process finder must never take it for the pane's."""
    from . import stopall_bg
    return {k: v for k, v in stopall_bg.clean_env(env).items() if k != proctree.TAG_VAR}


def table():
    """{pid: (ppid, pgid, start, command)} of every process, None when ps failed (could not look)."""
    return proctree._ps(proctree.PS_NOENV)


def spawn(rid, name, token, argv, cwd, env, out, err):
    """Start the wrapper of run `name` detached. -> (pid, start time) of the wrapper; start None when ps failed
    every try (P8: the wrapper then records its own, `_own_start`; until then `look` says "could not look")."""
    from . import stopall_bg
    wenv = dict(env)
    for k in OWN_VARS:
        if os.environ.get(k):
            wenv[k] = os.environ[k]
    wenv["CCBRIDGE_HOME"] = str(config.home())
    args = [sys.executable, "-m", "ccbridge.reqbg_proc", rid, name, token, cwd, "--"] + list(argv)
    pid = stopall_bg.osl.spawn(args, PKG_PARENT, wenv, out, err)
    return pid, _start_of(pid)


def _start_of(pid, tries=3):
    """`pid`'s start time (`ps lstart`), a few tries; None when ps failed each time or the pid is not there."""
    for i in range(tries):
        t = table()
        if t is not None:
            return t[pid][2] if pid in t else None
        time.sleep(0.2 * (i + 1))
    return None


def look(rec, t=None):
    """A recorded running run now: "running" (its pid with its start time), "gone", or None (ps failed, or P8: its
    start time was never seen: a pid alone never identifies it)."""
    t = table() if t is None else t
    if t is None:
        return None
    pid = rec.get("pid")
    if not isinstance(pid, int) or pid not in t:
        return "gone"
    if not rec.get("start"):
        return None
    return "running" if rec.get("start") == t[pid][2] else "gone"


def stop_tree(rec):
    """SIGTERM to the run's tree (and its process group), SIGKILL after `stopall_bg.TERM_WAIT_S`; only pids whose
    start time is the one seen now. -> True when something was signalled, False when it was gone. Raises
    RuntimeError when ps failed (could not look: nothing signalled blind)."""
    from . import stopall_bg
    t = table()
    seen = None if t is None else look(rec, t)
    if seen is None:
        raise RuntimeError("could not look whether the run still runs (ps failed or its start time was never seen); "
                           "nothing signalled")
    if seen != "running":
        return _sweep(rec) if proctree._linux() else False
    pid = rec["pid"]
    item = {"kind": "proc", "pid": pid, "pgid": t[pid][1], "tree": stopall_bg._tree(t, pid)}
    done = stopall_bg.stop(item) is not None
    return (_sweep(rec) or done) if proctree._linux() else done


SWEEP_S = 3.0


def _sweep(rec):
    """Linux, after a stop: SIGKILL to a bwrap of this run that is still there. Its pid 1 ignores SIGTERM, and one forked
    while the stop looked was in no tree. Known by the wrapper's session (`rec["pid"]`: a number the system gives to nobody
    while the session has a member) and its command; its end ends all in its pid namespace. -> True when there was one;
    RuntimeError when it could not look or one stays."""
    sid, found, end = rec["pid"], False, time.time() + SWEEP_S
    while True:
        t = table()
        if t is None:
            raise RuntimeError("ps failed: could not look whether a part of the run is left")
        if sid in t and t[sid][2] != rec.get("start"):
            return found                 # the number is another process's now: nothing of this run is left
        left = [p for p in (_members(sid, t) or []) if t[p][3].startswith(reqbg_bwrap.BWRAP + " ")]
        if not left:
            return found
        if time.time() > end:
            raise RuntimeError(f"a part of the run is still there after SIGKILL (pid {left[0]})")
        found = True
        for p in left:
            try:
                os.kill(p, signal.SIGKILL)
            except OSError:
                pass
        time.sleep(0.1)


# --- the wrapper -----------------------------------------------------------------------------------------------------
def _ended(rid, name, token, code, began):
    from . import eureka_store as store, orch_reqbg

    def change(runs):
        rec = runs.get(name)
        if not isinstance(rec, dict) or rec.get("token") != token or rec.get("state") != "running":
            return None                  # paused / stopped / started again meanwhile: not this start's end
        dur = max(0, int(time.time() - began))
        rec.update(state="ended", exit=code, ended_at=orch_reqbg.now_iso(), ended_ts=time.time())
        orch_reqbg.event(rec, "ended", "the run itself", exit=code, dur=dur)
        return dur
    dur = store.update_bg(rid, change)
    if dur is not None:
        orch_reqbg.after(rid, name, "ended", "the run itself", f"exit {code} after {orch_reqbg.duration(dur)}",
                         actor="ccbridge")


def _own_start(rid, name, token):
    """P8: the wrapper's start time into its record when `spawn` could not see it (this start's token only). Store on: its pid too, and
    -> why the run must not start: its record was stopped or started again meanwhile, or could not be written."""
    from . import eureka_store as store
    from .orch_reqbg import LIVE, pid_seen
    st, stored = _start_of(os.getpid(), tries=5), store.on()

    def change(runs):
        rec = runs.get(name)
        if stored:
            if not isinstance(rec, dict) or rec.get("token") != token or rec.get("state") not in LIVE:       # being stopped: who stops it ends it
                return "its record is not this start's any more"
            pid_seen(rec, os.getpid(), rec.get("start") or st)
        elif st and isinstance(rec, dict) and rec.get("token") == token and rec.get("pid") == os.getpid() and \
                not rec.get("start"):
            rec["start"] = st
    try:
        return store.update_bg(rid, change)
    except Exception as e:  # noqa: BLE001 - the run still runs; list says "could not look" for it
        return f"its record could not be written: {e}" if stored else None    # without a pid there it would be started twice


def main(argv):
    rid, name, token, cwd = argv[:4]
    run = argv[5:] if len(argv) > 4 and argv[4] == "--" else argv[4:]
    env = {k: v for k, v in os.environ.items() if k not in OWN_VARS}
    from .orch_base import OrchestratorError, REQBG_VAR
    from .orch_reqbg import out_dir
    env[REQBG_VAR] = f"{rid}/{name}"     # P5: a child that leaves the session (setsid) is still refused by it
    began = time.time()
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    from . import eureka_store as store
    if store.on():
        from . import store_eureka
        store_eureka.as_wrapper()
    no = _own_start(rid, name, token)
    try:
        if no:
            raise RuntimeError(no)
        make_gate()
        p = popen(run, cwd=cwd, out=out_dir(rid, name), env=env, stdin=subprocess.DEVNULL)
        code = p.wait()
    except (OSError, RuntimeError) as e:  # no program / folder / sandbox: exit 127 at once, never unconfined
        print(f"ccbridge req bg: could not start {run[:1]}: {e}", file=sys.stderr)
        code = 127
    try:
        _ended(rid, name, token, code, began)
    except OrchestratorError as e:       # the store is away: the record says "running" without its process, `list` "gone"
        print(f"ccbridge req bg: the end of the run was not recorded: {e}", file=sys.stderr)
    _linger()
    return 0


LINGER_S = 2.0


def _members(me, t=None):
    """Pids other than `me` in session `me` (a run's leftovers: `cmd &`), None when ps failed."""
    t = table() if t is None else t
    if t is None:
        return None
    out = []
    for pid in t:
        try:
            if pid != me and os.getsid(pid) == me:
                out.append(pid)
        except OSError:
            pass
    return out


def _linger():
    """P5: the wrapper leads its run's session while anything of the run still lives (a child left behind by `cmd &`,
    reparented to launchd): `orch_base.reqbg_linked` finds such a process by that live leader, and refuses it the
    orchestrator's commands. A failed ps waits too (could not look)."""
    me = os.getpid()
    while True:
        left = _members(me)
        if left == []:
            return
        time.sleep(LINGER_S)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
