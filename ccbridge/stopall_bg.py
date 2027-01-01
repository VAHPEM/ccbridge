# -*- coding: utf-8 -*-
"""Stop all's detached background work (plan stopall-1211 T2 part B): work a pane or a job left running on its own,
which neither a pane's nor a job's stop reaches. REQ-44 measures the best finder: `find` is the one function to swap.
An item (`kind` "bg" in `stopall`) is {"kind": "proc", "pid", "start", "pgid", "argv", "cwd", "env", "out", "err",
"tree"}: the top of a re-parented process tree (`procenv.top`) in which one has a ccbridge kill tag (`TAG_VAR`: each
pane and job process tree has one, kept through nohup / setsid / re-parenting). Stopped by SIGTERM to the tree (and
its process group when it leads one), SIGKILL at the deadline; started again detached from its argv / cwd / env
(secrets and ccbridge's session wiring dropped from the env), stdout / stderr appended to the files it wrote to.

`tree` [[pid, start]] is what was seen at the look: a signal goes only to a pid whose start time is still the one
seen (a reused pid is never signalled). Never touched: ccbridge's own processes (any chain through `-m ccbridge...`
or the `ccbridge` command: PTY hosts, job runners, the board, merge runners, this driver), a process without a tag
(Ve's own, Ollama, apps). The OS layer is `osl` (tests inject a fake: no real kill). Standard library only."""
import os
import re
import signal
import subprocess
import sys
import time

from . import brake_people, config, procenv, proctree, store_freeze

# ccbridge's own: `python -m ccbridge[.x]`, or the `ccbridge` command as the program or the script its interpreter
# runs (argv[0] / argv[1]); never an argument that merely names a path ending in /ccbridge (the repo itself)
CCB_CMD = re.compile(r"(?:^|\s)-m\s+ccbridge(?:\.\w+)*(?:\s|$)|^(?:\S*/)?ccbridge(?:\s|$)"
                     r"|^\S*[Pp]ython[\d.]*(?:\s+-[A-Za-z]+)*\s+(?:\S*/)?ccbridge(?:\s|$)")
SECRET = re.compile(r"TOKEN|SECRET|PASSW|API_KEY|_KEY$|AUTH|COOKIE|CREDENTIAL|_PAT$|_DSN$|_URL$|_URI$", re.I)
# What a restart needs of the env (an allowlist: any other variable, a secret a name test would miss, is dropped)
ENV_KEEP = re.compile(r"^(PATH|HOME|USER|LOGNAME|SHELL|LANG|LC_\w+|TMPDIR|TZ|TERM|VIRTUAL_ENV|CONDA_PREFIX|"
                      r"CONDA_DEFAULT_ENV|PYTHONPATH|PYTHONUNBUFFERED|PYTHONIOENCODING|PYTHONHASHSEED|HF_HOME|"
                      r"HF_HUB_CACHE|HF_DATASETS_CACHE|HF_HUB_OFFLINE|TRANSFORMERS_CACHE|TORCH_HOME|PYTORCH_\w+|"
                      r"OMP_NUM_THREADS|MKL_NUM_THREADS|TOKENIZERS_PARALLELISM)$")
TERM_WAIT_S, POLL_S = 10.0, 0.5
_DETACH = ("import subprocess, sys; p = subprocess.Popen(sys.argv[2:], start_new_session=True); "
           "open(sys.argv[1], 'w').write(f'{p.pid}\\n'); p.returncode = 0")


class OS:
    """The real OS layer: ps, argv / env, open files, signals, a detached start."""

    def ps(self, env=True):
        rows = proctree._ps(proctree.PS_CMD if env else proctree.PS_NOENV)
        return None if getattr(rows, "unread", None) else rows          # an environment not read: could not look

    def procargs(self, pid):
        """-> (argv, {env}) of `pid`, None when it cannot be read."""
        return procenv.args(pid)

    def files(self, pid):
        """-> {"cwd": path, "1": file, "2": file} (stdout / stderr only when a regular file)."""
        return procenv.files(pid)

    def kill(self, pid, sig):
        os.kill(pid, sig)

    def killpg(self, pgid, sig):
        os.killpg(pgid, sig)

    def spawn(self, argv, cwd, env, out, err):
        """Start `argv` detached (new session, double fork, no inherited pipe). -> its pid."""
        d = config.home() / "stopall-bg"
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
        pidf = d / f"start-{os.getpid()}-{time.time_ns()}.pid"
        fo = open(out, "ab") if out else subprocess.DEVNULL
        fe = open(err, "ab") if err and err != out else (fo if err else subprocess.DEVNULL)
        try:
            p = subprocess.Popen([sys.executable, "-I", "-S", "-c", _DETACH, str(pidf), *argv], cwd=cwd, env=env,
                                 stdin=subprocess.DEVNULL, stdout=fo, stderr=fe, start_new_session=True)
            p.wait(timeout=60)
            return int(pidf.read_text().strip())
        finally:
            for f in {id(fo): fo, id(fe): fe}.values():
                if f is not subprocess.DEVNULL:
                    f.close()
            try:
                pidf.unlink()
            except OSError:
                pass


osl = OS()


class Unsure(RuntimeError):
    """Stopped (SIGTERM sent) but whether it is gone could not be looked at: `item` is
    recorded as stopped (Restart all checks it again) and the error reported."""

    def __init__(self, item, msg):
        super().__init__(msg)
        self.item = item


def write_private(path, obj):
    """Atomic JSON write, mode 0600 (stopall.json holds background work's argv / cwd / env)."""
    import json
    tmp = f"{path}.tmp{os.getpid()}"
    with store_freeze.write(path):
        with open(tmp, "w", encoding="utf-8", opener=lambda p, how: os.open(p, how, 0o600)) as fh:
            os.fchmod(fh.fileno(), 0o600)
            json.dump(obj, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp, str(path))
_now, _sleep = time.time, time.sleep


# --- the finder ----------------------------------------------------------------------------------------------------
def clean_env(env):
    """The env a restart needs: only the allowlisted `ENV_KEEP` (paths, locale, Python / ML caches), never a name
    that looks secret nor a value holding a credential (`scheme://user:pw@`); the kill tag kept: the next Stop all
    finds the restarted work again. Session wiring (beacon, Claude Code, ccbridge's own) is not on the list."""
    return {k: v for k, v in (env or {}).items() if isinstance(v, str) and (k == proctree.TAG_VAR or (
        ENV_KEEP.match(k) and not SECRET.search(k) and not re.search(r"://[^/\s]*@", v)))}


def _tree(table, top):
    """[[pid, start]] of `top` and its descendants in `table`."""
    kids, out, todo = {}, [], [top]
    for pid, row in table.items():
        kids.setdefault(row[0], []).append(pid)
    while todo:
        p = todo.pop()
        if p in table and [p, table[p][2]] not in out:
            out.append([p, table[p][2]])
            todo += kids.get(p, [])
    return out


def find_procs(table, plain):
    """Tops of detached trees (parent: init) holding a process with a kill tag; never one through ccbridge."""
    me, tops, adopt = os.getpid(), {}, procenv.adopters(plain)
    tagged = {p: 1 for p, row in table.items() if proctree._tags(proctree.env_text(row, plain.get(p)))}   # never argv
    for pid in tagged:
        chain, p = [], pid
        while p in table and p > 1 and p not in chain:
            chain.append(p)
            p = table[p][0]
        if p != 1 or not chain or me in chain:
            continue                    # not re-parented to init (its pane's / job's tree stops it), or ours
        if any(CCB_CMD.search((plain.get(c) or (0, 0, "", ""))[3]) for c in chain):
            continue                    # a PTY host, a job runner, the board, a merge runner: ccbridge's own
        tops.setdefault(procenv.top(chain, tagged, adopt))
    out = []
    for top in filter(None, tops):
        ppid, pgid, start, _ = table[top]
        (argv, env), fs = osl.procargs(top) or (None, {}), osl.files(top)
        if brake_people.other_home(env):
            continue
        out.append({"kind": "proc", "pid": top, "start": start, "pgid": pgid, "argv": argv,
                    "cwd": fs.get("cwd"), "env": clean_env(env), "out": fs.get("1"), "err": fs.get("2"),
                    "tree": _tree(table, top)})
    return out


def find(cfg=None):
    """-> [items] of detached background work running now. Raises when the process list cannot be read (Stop all
    reports "could not look", never "nothing runs")."""
    table = osl.ps(True)
    plain = procenv.plain(table, osl.ps)
    if table is None or plain is None:
        raise RuntimeError("ps failed: could not look")
    return find_procs(table, plain)


# --- stop / start --------------------------------------------------------------------------------------------------
def label(x):
    cmd = " ".join(x.get("argv") or []) or "?"
    return f"background process {x.get('pid')} ({cmd[:120]})"


def _alive(x, table=None):
    """[pid] of `x`'s tree still running as seen (pid + start); None when ps failed (could not look)."""
    t = osl.ps(False) if table is None else table
    if t is None:
        return None
    return [p for p, s in x.get("tree") or [] if p in t and t[p][2] == s]


def _signal(x, sig):
    alive = _alive(x)
    if alive is None:
        raise RuntimeError("ps failed: could not look; nothing signalled")
    top = x.get("pid")
    if x.get("kind") == "proc" and top in alive and x.get("pgid") == top and top > 1:
        try:
            osl.killpg(top, sig)               # its process group (nohup / setsid made it a leader)
        except (ProcessLookupError, PermissionError):
            pass
    for p in alive:
        if p > 1 and p != os.getpid():
            try:
                osl.kill(p, sig)
            except (ProcessLookupError, PermissionError):
                pass
    return alive


def stop(x, soft=False):
    """Stop one item. `soft` (safe Stop all): SIGTERM only, the deadline sends SIGKILL
    (`kill_left`); else SIGTERM, up to TERM_WAIT_S, then SIGKILL. -> the item, None when it was gone already. A ps
    failing after the SIGTERM is "could not look", never "gone": it is looked at again until TERM_WAIT_S, then
    `Unsure` (no SIGKILL sent blind)."""
    if not _signal(x, signal.SIGTERM):
        return None
    if not soft:
        end = _now() + TERM_WAIT_S
        while _now() < end and _alive(x) != []:
            _sleep(POLL_S)
        alive = _alive(x)
        if alive is None:
            raise Unsure(x, "ps failed after SIGTERM: could not look whether it is gone; SIGKILL not sent")
        if alive:
            _signal(x, signal.SIGKILL)
    return x


def kill_left(items):
    """At the safe stop's deadline: SIGKILL what is still alive of the items it stopped softly. -> [labels]. Raises
    when ps failed for one (could not look: never taken as gone), after the others were killed."""
    out, unsure = [], []
    for x in items:
        if not isinstance(x, dict):
            continue
        alive = _alive(x)
        if alive is None:
            unsure.append(label(x))
        elif alive:
            _signal(x, signal.SIGKILL)
            out.append(label(x))
    if unsure:
        raise RuntimeError(f"ps failed: could not look; SIGKILL not sent to {', '.join(unsure)}"
                           + (f" (killed: {', '.join(out)})" if out else ""))
    return out


def start(x, cfg, by, when):
    """-> ("started" | "skipped" | "failed", why). A failure is reported, never raised to Restart all."""
    alive = _alive(x)
    if alive is None:                    # could not look: the old copy may still run; kept for the next Restart all
        return "failed", "ps failed: could not look whether it still runs; not started"
    if alive:
        return "skipped", f"still running (pid {alive[0]}): not started twice"
    if not x.get("argv"):
        return "failed", "its command line could not be read when it was stopped"
    if not (isinstance(x.get("cwd"), str) and os.path.isdir(x["cwd"])):
        return "failed", f"its folder is gone: {x.get('cwd')}"
    try:
        pid = osl.spawn(list(x["argv"]), x["cwd"], dict(x.get("env") or {}), x.get("out"), x.get("err"))
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        return "failed", f"{type(e).__name__}: {e}"[:200]
    return "started", f"pid {pid}"


def public(x, keep=False):
    if keep:
        return dict(x)
    return {"kind": x.get("kind"), "what": label(x), "pid": x.get("pid"), "start": x.get("start")}


def ident(x):
    return ("bg", f"{x.get('pid')}:{x.get('start')}")
