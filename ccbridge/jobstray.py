# -*- coding: utf-8 -*-
"""Processes that shed the job (pol-rev5 F4): one Bash call can start a daemon with an empty environment (no kill
tag; a platform binary's environment is hidden from `ps -E` anyway), in a session of its own, and exit at once, so
the daemon is re-parented to pid 1 before the runner's watch sees it. The process table then ties it to nothing.

What ccbridge does about it (`jobkill.sweep`):
- cwd      an orphan (ppid 1; Linux: or `procenv.adopters`, or the job's `jobkill.adopter`) of this user that started at or after the job's child,
           whose working directory is inside the job's directory (the child's cwd recorded by the watch, the job's
           `cwd`), is the job's: it is added to the identity-checked kill (pid + start time,
           `proctree.kill_found`), but only when it leads its process group or that group's leader is gone (its group
           is killed with it). Never: ccbridge's own helpers (`-m ccbridge`: runners, the graph server), this
           process, the runner, a process that carries another job's kill tag, and nothing at all for a job whose dir
           is $HOME, / or holds $HOME.
           Linux: the user's own programs are such orphans too (a terminal or an editor opened in the repo), and their
           environment can be read (`procenv.whole`). So the rule kills only a process whose environment is empty or
           carries this job's kill tag. One with any other environment, or one that cannot be read, is never killed,
           only listed; under a system path (`/usr/bin/python3 server.py`, but also the user's terminal) it gets a
           line in runner.log and nothing else: `doctor` and `board` stay quiet about it.
- listed   every other orphan of this user started during the job, outside the system / app paths, is recorded
           in the job's meta (`stray`: pid, start, command) and logged; `doctor` and `board` list those still alive
           (same pid AND start time), so a person can look at them.

The gap that remains (it needs root or a kernel-tracked job id the standard library cannot set): a daemon that
also changes its working directory out of the job's directory is not killed, only listed, and only when it was
started while the job ran and is not under /System, /Library, /Applications, /usr or an .app bundle."""
import json
import os
import subprocess
import time

from . import proctree

SYSTEM = ("/System/", "/Library/", "/Applications/", "/usr/", "/sbin/", "/private/var/", "/opt/homebrew/Caskroom/")
OWN = ("-m ccbridge", "ccbridge.graphserver", "ccbridge _runner")


def epoch(lstart):
    """`ps -o lstart` text (LC_ALL=C, "Wed Nov 25 13:00:54 2026") -> epoch seconds, None when unparsable."""
    try:
        return time.mktime(time.strptime(" ".join((lstart or "").split()), "%a %b %d %H:%M:%S %Y"))
    except (ValueError, OverflowError):
        return None


def cwds(pids=None):
    """-> {pid: cwd} of this user's processes (`lsof -d cwd`, Linux: /proc), {} when lsof fails."""
    if proctree._linux():
        from . import procenv
        return procenv.cwds(pids or None)
    cmd = ["lsof", "-a", "-d", "cwd", "-Fpn"] + (["-p", ",".join(map(str, pids))] if pids else
                                                  ["-u", str(os.getuid())])
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=20,
                             stdin=subprocess.DEVNULL).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    res, pid = {}, None
    for ln in out.splitlines():
        if ln.startswith("p") and ln[1:].isdigit():
            pid = int(ln[1:])
        elif ln.startswith("n") and pid is not None:
            res[pid] = ln[1:]
    return res


def orphans(since, adopter=None):
    """-> [(pid, start text, command)] of this user's orphans (parent: `procenv.adopters`) started at or after `since`
    (epoch). `adopter`: [pid, start] of one more process that takes orphans (`jobkill.adopter`), while it is still that one."""
    from . import procenv
    try:
        r, fix = proctree.steady(lambda: subprocess.run(
            ["ps", "-A", "-ww", "-o", "pid=,uid=,ppid=,stat=,lstart=,command="], capture_output=True, text=True,
            errors="replace", timeout=10, stdin=subprocess.DEVNULL, env=dict(os.environ, LC_ALL="C")))
    except (OSError, subprocess.SubprocessError):
        return []
    me, out = os.getuid(), []
    rows = [f for f in (ln.split(None, 9) for ln in r.stdout.splitlines())
            if len(f) == 10 and all(x.isdigit() for x in f[:3])]
    adopt = procenv.adopters({int(f[0]): (int(f[2]), f[9]) for f in rows})
    if adopter:
        adopt |= {int(f[0]) for f in rows if [int(f[0]), fix(f[4:9])] == list(adopter)}
    for f in rows:
        if int(f[1]) != me or int(f[2]) not in adopt or int(f[0]) in adopt:
            continue
        if f[3].startswith("Z"):        # dead, its parent never reaped it: nothing is left running
            continue
        st = fix(f[4:9])
        e = epoch(st)
        if e is not None and since is not None and e >= since and int(f[0]) not in (os.getpid(), 1):
            out.append((int(f[0]), st, f[9]))
    return out


def _inside(path, dirs):
    p = os.path.realpath(path)
    return any(p == d or p.startswith(d.rstrip(os.sep) + os.sep) for d in dirs)


def _other_job_dirs(mine):
    """The working dirs of the other running jobs (one job per working tree)."""
    try:
        from . import jobs
        dirs = [os.path.realpath(j.meta.get("cwd") or "") for j in jobs.active_jobs()]
    except Exception:     # noqa: BLE001
        return []
    home = os.path.realpath(os.path.expanduser("~"))
    return [d for d in dirs if d and d not in mine and not _inside(home, [d])]


def _shed(pid, tag):
    """May the directory rule kill `pid`? macOS: yes (its environment may be hidden). Linux: module docstring."""
    if not proctree._linux():
        return True
    from . import procenv
    env = procenv.whole(pid)
    return env is not None and (not env or tag in proctree._var_tags(env))


def strays(dirs, since, spare=(), tag=None, spared=None, adopter=None):
    """-> ({pid: start} to kill: orphans inside the job's dirs, [(pid, start, command)] to list: the others). Never
    a dir that is $HOME, / or holds $HOME (a job run from ~ would claim every orphan); never an orphan that carries
    another job's kill tag in its environment. `spared` (a list) gets those that only `_shed` saved from the kill, also
    one whose system path keeps it out of the second list: the caller logs them, so that none goes unsaid."""
    home = os.path.realpath(os.path.expanduser("~"))
    dirs = [d for d in (os.path.realpath(x) for x in dirs if x) if not _inside(home, [d])]
    if since is None:
        return {}, []
    found = [o for o in orphans(since, adopter) if o[0] not in spare and not any(s in o[2] for s in OWN)]
    if not found:
        return {}, []
    table = proctree.ps_table() or {}
    found = [o for o in found if not (o[0] in table and len(table[o[0]]) > 3 and table[o[0]][3]
                                      and tag not in table[o[0]][3])]
    where = cwds([o[0] for o in found]) if found else {}
    others = _other_job_dirs(dirs)
    kill, listed = {}, []
    for pid, st, cmd in found:
        pg = table[pid][1] if pid in table else None        # its group is killed with it: only a group of its own
        own_group = pg is not None and (pg == pid or pg not in table)    # or one whose leader is gone
        ours = bool(dirs) and own_group and pid in where and _inside(where[pid], dirs)
        if ours and _shed(pid, tag):
            kill[pid] = st
            continue
        if pid in where and _inside(where[pid], others):
            continue                                        # another running job's: its own sweep decides
        if ours and spared is not None:
            spared.append((pid, st, cmd[:200]))
        if not cmd.startswith(SYSTEM) and ".app/" not in cmd.split(" ", 1)[0]:
            listed.append((pid, st, cmd[:200]))
    return kill, listed


def alive(stray, starts=None):
    """The recorded strays (`[[pid, start, command], ...]`) still running as the same process (pid and start).
    `starts`: {pid: start text} (default: one `ps`)."""
    if starts is None:
        starts = {p: proctree._start(row) for p, row in (proctree.ps_table() or {}).items()}
    return [s for s in stray or [] if len(s) >= 2 and starts.get(s[0]) == s[1]]


def leftovers(last=50, starts=None):
    """-> [{"pid", "start", "cmd", "jobs"}]: the strays of the last `last` ended jobs that still run as the same
    process (pid AND start), ONE entry per process with every job that listed it (a daemon started while two jobs
    ran is listed by both: one entry, jobs [A, B]). `starts`: {pid: start text} (default: the board's snapshot or
    one `ps`). A job still running is skipped (its sweep has not decided yet)."""
    from . import jobs
    found = {}
    for j in jobs.all_jobs()[-last:]:
        meta = j.meta
        stray = meta.get("stray")
        if not stray or meta.get("status") in ("running", "starting"):
            continue
        if starts is None:          # one ps for all (the board's own snapshot when it has one)
            rows = jobs._table() or jobs._ps_rows(["-A"]) or {}
            starts = {p: row[1] for p, row in rows.items()}
        for s in alive(stray, starts):
            e = found.setdefault((s[0], s[1]), {"pid": s[0], "start": s[1], "jobs": [],
                                                "cmd": str(s[2] if len(s) > 2 else "")[:200]})
            if j.id not in e["jobs"]:
                e["jobs"].append(j.id)
    return sorted(found.values(), key=lambda e: e["pid"])


def environments():
    """-> {pid: (start, env)} of every process: env = the text `ps -E` adds past the plain command line, "" when
    it adds none (a platform binary's environment is hidden, or it is empty); None when ps -E failed.
    Linux (`procenv.rows`): a process whose environment could not be read is left out."""
    withenv, plain = proctree._ps(proctree.PS_CMD), proctree._ps(proctree.PS_NOENV)
    if withenv is None or plain is None:
        return None
    out = {}
    for pid, row in withenv.items():
        base = plain.get(pid)
        if base and base[2] == row[2] and row[3].startswith(base[3]) and pid not in getattr(withenv, "unread", ()):
            out[pid] = (row[2], row[3][len(base[3]):].strip())
    return out


def attribute(entries, envs=None, tags=None):
    """Adds "attr" to each entry: ("job", job id) when its environment carries a job's kill tag (that job's, kill
    failed or the tag is of no known job: id "?"), ("none",) no kill tag in a visible environment, ("hidden",) no
    environment shown (platform binary or empty), ("unknown",) ps -E failed or the process changed (gone / pid
    reused since the listing: identity is pid + start). `envs`: `environments()`; `tags`: {kill tag: job id}."""
    if envs is None:
        envs = environments()
    if tags is None:
        from . import jobs
        tags = {j.meta.get("kill_tag"): j.id for j in jobs.all_jobs() if j.meta.get("kill_tag")}
    for e in entries:
        st, env = (envs or {}).get(e["pid"], (None, None))
        if envs is None or st != e["start"] or env is None:
            e["attr"] = ("unknown",)
        elif not env:
            e["attr"] = ("hidden",)
        else:
            found = proctree._tags(env)
            e["attr"] = ("job", next((tags[t] for t in found if t in tags), "?")) if found else ("none",)
    return entries


def attr_text(attr):
    kind = attr[0]
    if kind == "job":
        return (f"carries job {attr[1]}'s kill tag: that job's process" if attr[1] != "?" else
                "carries a kill tag of no known job: a job's process")
    if kind == "none":
        return "not tied to a job (started while it ran; no kill tag in its environment)"
    if kind == "hidden":
        return ("not tied to a job by tag (started while it ran; environment hidden: platform binary, or empty)")
    return "attribution unknown (ps -E failed or the process changed)"


def entry_line(e, acked=False):
    """One line per process: pid, start, the jobs it overlapped, attribution, command."""
    jobs_ = ", ".join(e["jobs"])
    at = attr_text(e["attr"]) if "attr" in e else ""
    return (f"pid {e['pid']} (started {e['start']}) · job(s) {jobs_}" + (f" · {at}" if at else "")
            + (" · ACKNOWLEDGED" if acked else "") + f" · {e['cmd'][:120]}")


ACK_FILE, ACK_LOCK = "stray_ack.json", "stray_ack.lock"


def _ack_path(name=ACK_FILE):
    from . import config
    return config.home() / name


def acks():
    """-> ({(pid, start): record} of the processes a person marked as theirs (`ccbridge stray ack`), problem text
    or None). A missing file: none; an unreadable / malformed one: none, and the problem says so (every process is
    warned about again: the safe side)."""
    p = _ack_path()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}, None
    except (OSError, ValueError) as e:
        return {}, f"ack file {p} unreadable ({type(e).__name__}): ignored"
    recs = data.get("acked") if isinstance(data, dict) else None
    if not isinstance(recs, list):
        return {}, f"ack file {p} malformed: ignored"
    return {(r["pid"], r["start"]): r for r in recs if isinstance(r, dict) and type(r.get("pid")) is int
            and isinstance(r.get("start"), str)}, None


def unacked(entries, acked):
    return [e for e in entries if (e["pid"], e["start"]) not in acked]


def acknowledge(pids=(), every=False, force=False):
    """Mark listed leftover processes as the person's own, by pid + start time (a reused pid is not covered).
    `every`: every listed one. A process that carries a job's kill tag, or whose attribution cannot be read, is
    refused unless `force`. Acks of processes no longer alive are dropped. -> (acked entries, [(pid, why)])."""
    from . import jobs
    rows = jobs._ps_rows(["-A"]) or {}
    starts = {p: row[1] for p, row in rows.items()}
    entries = attribute(leftovers(starts=starts))
    by_pid = {e["pid"]: e for e in entries}
    chosen, refused = (list(entries) if every else []), []
    for pid in pids:
        if pid in by_pid:
            chosen.append(by_pid[pid])
        else:
            refused.append((pid, "not listed: no live process left after a job has this pid"))
    ok = []
    for e in {(e["pid"], e["start"]): e for e in chosen}.values():
        if e["attr"][0] in ("job", "unknown") and not force:
            refused.append((e["pid"], attr_text(e["attr"]) + "; --force acknowledges it anyway"))
        else:
            ok.append(e)
    if not ok:
        return [], refused
    path = _ack_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with jobs.locked(_ack_path(ACK_LOCK)):
        cur, problem = acks()
        if problem and path.exists():
            os.replace(path, path.with_name(path.name + ".corrupt"))     # kept for a look, a fresh file follows
        cur = {k: r for k, r in cur.items() if starts.get(k[0]) == k[1]}      # dead (or pid reused): dropped
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S")
        for e in ok:
            cur[(e["pid"], e["start"])] = {"pid": e["pid"], "start": e["start"], "cmd": e["cmd"], "jobs": e["jobs"],
                                           "attr": list(e["attr"]), "at": stamp}
        jobs.write_json(path, {"acked": sorted(cur.values(), key=lambda r: r["pid"])})
    return ok, refused


def summary(entries=None):
    """The board's one line, or None: the count of leftover processes not acknowledged and where to look."""
    entries = leftovers() if entries is None else entries
    if not entries:
        return None
    acked, problem = acks()
    left = unacked(entries, acked)
    if not left:
        return None
    why = "" if proctree._linux() else " (outside the job's dir)"
    return (f"WARNING: {len(left)} process(es) left after a job ended, not killed{why}"
            + (f" [{problem}]" if problem else "") + ": `ccbridge stray list` shows them (pid, jobs, whether a job's "
            "kill tag ties them to it); `ccbridge stray ack PID...` marks yours")
