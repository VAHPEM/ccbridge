# -*- coding: utf-8 -*-
"""`ccbridge store import`, step "quiet" (docs/design/STORE.md 4): what still runs in this home, asked after the marker is there, so nothing can start
unseen. `running()` -> sentences, [] when nothing runs. It only reads, and names what it finds by its kind and id, never by its command line:
a job that runs or is just starting; an open merge batch or a living merge runner; tests outside the box after a merge; a background run of a request; a board watch."""
import errno
import fcntl
import os
import re

from . import config, jobs, mergeq, mergeq_outside, orch_reqbg, reqbg_proc, store, tasks

_WATCH = re.compile(r"(?:\S*/)?(?:[Pp]ython[\d.]*\s+(?:-\S+\s+)*)?(?:\S*/)?(?:ccbridge(?:\.py)?|-m ccbridge)\s+(?:--as\s+\S+\s+)?(?:overview\s+)?watch(?:\s|$)")


def running():
    out = []
    for j in jobs.active_jobs():
        out.append(f"job {j.id} ({j.meta.get('kind') or 'job'}) is {j.status()}")
    for name in mergeq.names():
        if (mergeq.read(name) or {}).get("running") or _held(config.home() / "mergeq" / name / "runner.lock"):
            out.append(f"the merge queue of {name} is at work")
        if _held(config.home() / "mergeq" / name / mergeq_outside.LOCK):
            out.append(f"the tests outside the box of {name} run")
    for rid, name, rec in _bg():
        if isinstance(rec, dict) and rec.get("state") in orch_reqbg.LIVE and reqbg_proc.look(rec) != "gone":
            out.append(f"the background run {name} of {rid} is {rec['state']}")
    out += [f"a board watch runs (pid {pid})" for pid in _watches()]
    if _held(config.home() / "overview" / "watch.lock") and not any("watch" in x for x in out):
        out.append("the Overview's watch runs")
    return out


def _held(path):
    """Somebody holds this flock."""
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_CLOEXEC)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except OSError as e:
        return e.errno in (errno.EAGAIN, errno.EACCES)
    finally:
        os.close(fd)
    return False


def _bg():
    """[(REQ, name, record)]"""
    if tasks.on():
        with store.reader() as r:
            return [(x["req_id"], x["name"], x["doc"]) for x in r.all("SELECT req_id, name, doc FROM bg_runs WHERE state = ANY(%(s)s)",
                                                                     {"s": list(orch_reqbg.LIVE)})]
    root = config.home() / "eureka" / "reqs"
    out = []
    for p in sorted(root.glob("*/bg.json")):
        d = jobs.read_json(p, {})
        out += [(p.parent.name, n, rec) for n, rec in (d.items() if isinstance(d, dict) else ())]
    return out


def _watches():
    """The pids of the `ccbridge watch` processes of this home. One that lives and whose home cannot be told counts."""
    from . import procenv
    out = []
    for pid, (stat, start, command) in sorted((jobs._ps_rows(["-A"]) or {}).items()):
        if pid == os.getpid() or stat.startswith("Z") or not _WATCH.match(command):
            continue
        try:
            env = dict(e.split(b"=", 1) for e in procenv.environ(pid) or () if b"=" in e)
        except (OSError, ValueError):
            env = None
        if env:
            theirs = env.get(b"CCBRIDGE_HOME") or os.path.join(env.get(b"HOME", b""), b".ccbridge")
            if os.path.realpath(os.fsdecode(theirs)) != os.path.realpath(config.home()):
                continue
        else:
            now = (jobs._ps_rows(["-p", str(pid)]) or {}).get(pid)
            if now is None or now[0].startswith("Z") or now[1] != start:
                continue                                        # it ended between the two looks
        out.append(pid)
    return out
