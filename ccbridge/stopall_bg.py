# -*- coding: utf-8 -*-
"""Stop all's detached background work (plan stopall-1211 T2 part B): work a pane or a job left running on its own,
which neither a pane's nor a job's stop reaches (the REQ-43 fine-tune: `launchctl submit -l com.vahpem.req43-pipeline
-- /bin/zsh ~/.ccbridge/scratch/...`, kept alive by launchd). REQ-44 measures the best finder: `find` is the one
function to swap. An item (`kind` "bg" in `stopall`) is one of:

- **launchd** {"kind": "launchd", "label", "program", "args", "cwd", "out", "err", "plist", "pid", "tree"}: a loaded
  job of the user's launchd domain whose label (or plist) a pane or worker started, by the launch log (`launchlog`, T3);
  one only under a ccbridge repo or `~/.ccbridge` is listed "not by record", never touched. Stopped by `launchctl
  remove <label>` (launchd sends SIGTERM, then SIGKILL after its exit timeout; killing the process alone would only
  make launchd start it again); started again by `launchctl submit -l <label> -- <args>` (a job from a plist:
  `launchctl bootstrap gui/<uid> <plist>`).
- **proc** {"kind": "proc", "pid", "start", "pgid", "argv", "cwd", "env", "out", "err", "tree"}: the top of a process
  tree re-parented to launchd (pid 1; Linux: `procenv.top`) in which one has a ccbridge kill tag (`TAG_VAR`: each pane
  and job process tree has one, kept through nohup / setsid / re-parenting). Stopped by SIGTERM to the tree (and its
  process group when it leads one), SIGKILL at the deadline; started again detached from its argv / cwd / env (secrets
  and ccbridge's session wiring dropped from the env), stdout / stderr appended to the files it wrote to.

`tree` [[pid, start]] is what was seen at the look: a signal goes only to a pid whose start time is still the one
seen (a reused pid is never signalled). Never touched: ccbridge's own processes (any chain through `-m ccbridge...`
or the `ccbridge` command: PTY hosts, job runners, the board, merge runners, this driver), its LaunchAgents
`com.vahpem.ccbridge.*`, Apple's jobs, a launchd job not in the launch log, a process without a tag (Ve's own, Ollama,
apps). The OS layer is `osl` (tests inject a fake: no real kill or launchctl call). Standard library only."""
import os
import re
import signal
import subprocess
import sys
import time

from . import brake_people, config, procenv, proctree, store_freeze

OWN_LABEL, SKIP_LABELS = "com.vahpem.ccbridge.", ("com.apple.", "application.")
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
    """The real OS layer: ps, argv / env, open files, launchctl, signals, a detached start."""

    def ps(self, env=True):
        rows = proctree._ps(proctree.PS_CMD if env else proctree.PS_NOENV)
        return None if getattr(rows, "unread", None) else rows          # an environment not read: could not look

    def procargs(self, pid):
        """-> (argv, {env}) of `pid` (sysctl KERN_PROCARGS2; Linux: /proc), None when it cannot be read."""
        if proctree._linux():
            return procenv.args(pid)
        import ctypes.util
        try:
            libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
            size = ctypes.c_size_t(1 << 20)
            buf = ctypes.create_string_buffer(size.value)
            mib = (ctypes.c_int * 3)(1, 49, int(pid))                  # CTL_KERN, KERN_PROCARGS2
            if libc.sysctl(mib, 3, buf, ctypes.byref(size), None, ctypes.c_size_t(0)) != 0:
                return None
        except (OSError, AttributeError, ValueError):
            return None
        raw = buf.raw[:size.value]
        if len(raw) < 4:
            return None
        argc, parts = int.from_bytes(raw[:4], sys.byteorder), raw[4:].split(b"\0")[1:]   # [0]: exec path
        while parts and parts[0] == b"":
            parts = parts[1:]
        argv, env = [x.decode("utf-8", "replace") for x in parts[:argc]], {}
        for x in parts[argc:]:
            if not x:
                break
            k, sep, v = x.decode("utf-8", "replace").partition("=")
            if sep:
                env[k] = v
        return (argv, env) if len(argv) == argc else None

    def files(self, pid):
        """-> {"cwd": path, "1": file, "2": file} (stdout / stderr only when a regular file), {} when lsof fails."""
        if proctree._linux():
            return procenv.files(pid)
        try:
            r = subprocess.run(["/usr/sbin/lsof", "-a", "-p", str(int(pid)), "-d", "cwd,1,2", "-Fftn"],
                               stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=10)
        except (OSError, subprocess.SubprocessError):
            return {}
        out, fd, typ = {}, None, None
        for ln in r.stdout.splitlines():
            tag, val = ln[:1], ln[1:]
            if tag == "f":
                fd, typ = val, None
            elif tag == "t":
                typ = val
            elif tag == "n" and fd in ("cwd", "1", "2") and (fd == "cwd" or typ == "REG"):
                out[fd] = val
        return out

    def launchctl(self, args):
        """-> (exit code, stdout, stderr); (None, "", why) when it could not run. Linux: no launchd, so no job in it."""
        if proctree._linux():
            return (0, "", "") if list(args) == ["list"] else (None, "", "no launchd on Linux")
        try:
            r = subprocess.run(["/bin/launchctl", *args], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                               errors="replace", timeout=15)
        except (OSError, subprocess.SubprocessError) as e:
            return None, "", f"{type(e).__name__}: {e}"
        return r.returncode, r.stdout, r.stderr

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

    def uid(self):
        return os.getuid()


osl = OS()


class Unsure(RuntimeError):
    """Stopped (SIGTERM sent / launchd job removed) but whether it is gone could not be looked at: `item` is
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
def roots():
    """Real paths whose files count as ccbridge's: every known repo and `~/.ccbridge` (CCBRIDGE_HOME)."""
    from . import termrepos
    try:
        out = set(termrepos.known_paths())
    except Exception:  # noqa: BLE001 - no repo list: ~/.ccbridge still counts
        out = set()
    out.add(os.path.realpath(str(config.home())))
    return {r for r in out if r and r != os.sep and r != os.path.realpath(os.path.expanduser("~"))}


def under(p, rts):
    if not isinstance(p, str) or not p:
        return False
    p = os.path.expanduser(p.strip())
    if not os.path.isabs(p):
        return False
    real = os.path.realpath(p)
    return any(real == r or real.startswith(r + os.sep) for r in rts)


def clean_env(env):
    """The env a restart needs: only the allowlisted `ENV_KEEP` (paths, locale, Python / ML caches), never a name
    that looks secret nor a value holding a credential (`scheme://user:pw@`); the kill tag kept: the next Stop all
    finds the restarted work again. Session wiring (beacon, Claude Code, ccbridge's own) is not on the list."""
    return {k: v for k, v in (env or {}).items() if isinstance(v, str) and (k == proctree.TAG_VAR or (
        ENV_KEEP.match(k) and not SECRET.search(k) and not re.search(r"://[^/\s]*@", v)))}


def parse_print(text):
    """`launchctl print gui/<uid>/<label>` -> {"program", "args", "cwd", "out", "err", "path", "pid"}."""
    out, args, in_args = {"args": []}, [], False
    keys = {"program": "program", "working directory": "cwd", "stdout path": "out", "stderr path": "err",
            "path": "path", "pid": "pid"}
    for ln in text.splitlines():
        depth, s = len(ln) - len(ln.lstrip("\t")), ln.strip()
        if in_args:
            if s == "}":
                in_args = False
                out["args"] = args
            elif s:
                args.append(s)
            continue
        if depth != 1 or " = " not in s:
            continue
        k, _, v = s.partition(" = ")
        if k == "arguments" and v == "{":
            in_args, args = True, []
        elif k in keys and v != "{":
            out[keys[k]] = int(v) if k == "pid" and v.isdigit() else v
    return out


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


def find_launchd(table, rts):
    """launchd jobs to stop: label (or plist) in the launch log (`launchlog`, the panes' / workers' Bash hook), still
    loaded, and submitted or with plist / program / cwd / args under a ccbridge path. Others found (by path or record)
    are never touched: saved as "not by record" (`launchlog.notrec`) for the dry run, the Stop dialog, the status."""
    from . import launchlog
    rc, text, err = osl.launchctl(["list"])
    if rc != 0:
        raise RuntimeError(f"launchctl list: {(err or 'failed').strip()[:200]}")
    loaded = [f[2] for f in (ln.split("\t") for ln in text.splitlines()[1:]) if len(f) == 3]
    rec = str(config.home() / launchlog.NAME)
    try:
        launchlog.prune(rec, loaded)
    except OSError:
        pass
    labels, plists = launchlog.recorded(launchlog.read(rec))
    out, notrec = [], []
    for label in loaded:
        if label.startswith((OWN_LABEL,) + SKIP_LABELS):
            continue
        rc, info, _ = osl.launchctl(["print", f"gui/{osl.uid()}/{label}"])
        if rc != 0:
            continue
        i = parse_print(info)
        plist = i.get("path") if str(i.get("path") or "").endswith(".plist") else None
        rec = label in labels or bool(plist and os.path.realpath(plist) in plists)
        on = any(under(p, rts) for p in [plist, i.get("program"), i.get("cwd")] + list(i.get("args") or []))
        mine = rec and (on or not plist)    # loaded from a plist: Ve's agent re-loaded by a pane stays Ve's (P7)
        if not (rec or on) or CCB_CMD.search(" ".join(i.get("args") or [])):   # ccbridge's own, whatever its label
            continue
        if not mine:
            what = (i.get("program") or " ".join(i.get("args") or []))[:120]
            notrec.append({"kind": "launchd", "label": label, "what": f"launchd job {label} ({what})",
                           "why": launchlog.WHY_PLIST if rec else launchlog.WHY})
            continue
        pid = i.get("pid") if isinstance(i.get("pid"), int) else None
        out.append({"kind": "launchd", "label": label, "program": i.get("program"), "args": i.get("args") or [],
                    "cwd": i.get("cwd"), "out": i.get("out"), "err": i.get("err"), "plist": plist, "pid": pid,
                    "tree": _tree(table, pid) if pid and table else []})
    try:
        launchlog.save_notrec(config.home(), notrec)
    except OSError:
        pass
    return out


def find_procs(table, plain):
    """Tops of detached trees (parent: launchd) holding a process with a kill tag; never one through ccbridge."""
    me, tops, adopt = os.getpid(), {}, procenv.adopters(plain)
    tagged = {p: 1 for p, row in table.items() if proctree._tags(proctree.env_text(row, plain.get(p)))}   # never argv
    for pid in tagged:
        chain, p = [], pid
        while p in table and p > 1 and p not in chain:
            chain.append(p)
            p = table[p][0]
        if p != 1 or not chain or me in chain:
            continue                    # not re-parented to launchd (its pane's / job's tree stops it), or ours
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
    return find_launchd(table, roots()) + find_procs(table, plain)


# --- stop / start --------------------------------------------------------------------------------------------------
def label(x):
    if x.get("kind") == "launchd":
        return f"launchd job {x.get('label')}"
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
    """Stop one item. `soft` (safe Stop all): SIGTERM only (launchd: `remove`), the deadline sends SIGKILL
    (`kill_left`); else SIGTERM, up to TERM_WAIT_S, then SIGKILL. -> the item, None when it was gone already. A ps
    failing after the SIGTERM is "could not look", never "gone": it is looked at again until TERM_WAIT_S, then
    `Unsure` (no SIGKILL sent blind)."""
    if x.get("kind") == "launchd":
        rc, _, err = osl.launchctl(["remove", x["label"]])
        if rc != 0:
            raise RuntimeError(f"launchctl remove {x['label']}: {(err or f'exit {rc}').strip()[:200]}")
    elif not _signal(x, signal.SIGTERM):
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
    if x.get("kind") == "launchd":
        rc, _, _ = osl.launchctl(["list", x["label"]])
        if rc == 0:
            return "skipped", "launchd has the job already"
        if x.get("plist") and os.path.isfile(x["plist"]):
            args = ["bootstrap", f"gui/{osl.uid()}", x["plist"]]
        elif x.get("args"):
            args = ["submit", "-l", x["label"]] + [a for k in ("out", "err") if x.get(k) and x[k] != "/dev/null"
                                                   for a in (f"-{k[0]}", x[k])] + ["--"] + list(x["args"])
        else:
            return "failed", "no program arguments recorded"
        rc, _, err = osl.launchctl(args)
        if rc == 0:                       # still ccbridge's by record: the next Stop all stops it again
            _rerecord(x, args[0])
        return ("started", f"launchctl {args[0]}") if rc == 0 else \
            ("failed", f"launchctl {args[0]}: {(err or f'exit {rc}').strip()[:200]}")
    if not x.get("argv"):
        return "failed", "its command line could not be read when it was stopped"
    if not (isinstance(x.get("cwd"), str) and os.path.isdir(x["cwd"])):
        return "failed", f"its folder is gone: {x.get('cwd')}"
    try:
        pid = osl.spawn(list(x["argv"]), x["cwd"], dict(x.get("env") or {}), x.get("out"), x.get("err"))
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        return "failed", f"{type(e).__name__}: {e}"[:200]
    return "started", f"pid {pid}"


def _rerecord(x, how):
    from . import launchlog
    try:
        launchlog.append(str(config.home() / launchlog.NAME), [{"at": _now(), "how": how, "label": x["label"],
                                                                "plist": x.get("plist"), "who": "restart-all"}])
    except OSError:
        pass


def public(x, keep=False):
    if keep:
        return dict(x)
    out = {"kind": x.get("kind"), "what": label(x)}
    out.update({"label": x.get("label")} if x.get("kind") == "launchd" else
               {"pid": x.get("pid"), "start": x.get("start")})
    return out


def ident(x):
    return ("bg", x.get("label")) if x.get("kind") == "launchd" else ("bg", f"{x.get('pid')}:{x.get('start')}")
