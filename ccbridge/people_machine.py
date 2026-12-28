# -*- coding: utf-8 -*-
"""What of this machine each person uses, for the People page: processor, memory and disk traffic of their slice (`user-<uid>.slice`: their
sessions, panes and the jobs that run as units in it), the size of their home and its limit, and the memory of the graphics cards.

- **The slice**: its cgroup files, read at the request of the page. Processor "now" is the difference of two looks; its sum over the window comes
  from Prometheus (config `prometheus_url`, the series of cAdvisor by the slice's path), or from the files when systemd says that the slice became
  active inside the window (`began`). Its folder's times say nothing: they move with every session and unit that comes or goes in it.
- **The home**: two gauges the host measures as root and gives to Prometheus, named in config `person_home_metric` and `person_limit_metric`, with
  the label `person`. ccbridge neither measures a home nor sets a limit.
- **The cards**: `nvidia-smi`'s list of processes, each one's owner from `/proc` (`machine_local.Kept`: never waited for twice).

Every number is {"v": value} or {"v": None, "why": a sentence}: what is not known is never 0. No path, command or process id leaves this module."""
import os
import pwd
import re
import threading
import time

from . import machine_local, webmachine

CGROUP = "/sys/fs/cgroup"
SYS = "/sys"
LIMIT = 2.0                     # s for all questions to Prometheus of one document
OFF = "Prometheus is switched off in the settings (prometheus_url)"
MIXED = "a disk is partly in a RAID: what went to it cannot be told from the RAID's own copies"
AWAY = "Prometheus did not answer"
NO_ACCOUNT = "no Linux account is on record for this person"
NOT_IN = "not signed in and nothing of theirs runs: the machine has no slice for them now"
_seen = {}                      # slice folder -> (at, processor seconds, processors in use): the look before this one
_lock = threading.Lock()


def known(v):
    return {"v": v}


def unknown(why):
    return {"v": None, "why": why}


def uid_of(account):
    """The user id of a Linux account, None without one."""
    try:
        return pwd.getpwnam(account).pw_uid if isinstance(account, str) and account else None
    except (KeyError, ValueError):
        return None


def account_of(uid):
    """The Linux account of a user id, None without one."""
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return None


def folder(uid):
    return f"{CGROUP}/user.slice/user-{uid}.slice"


def _text(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read(1 << 20)
    except OSError:
        return None


def _device(name):
    """The folder in /sys of a block device, by number (8:0) or name (/dev/sda, sda); None: this machine has no such device."""
    name = name[5:] if name.startswith("/dev/") else name
    if not re.fullmatch(r"\w[\w!.:-]*", name):
        return None
    path = os.path.realpath(f"{SYS}/dev/block/{name}" if ":" in name else f"{SYS}/class/block/{name}")
    return path if os.path.isdir(path) else None


def _parts(path):
    """The partitions of the device at `path`, or itself when it has none."""
    try:
        return [e.path for e in os.scandir(path) if os.path.isfile(f"{e.path}/partition")] or [path]
    except OSError:
        return [path]


def _holders(part):
    try:
        return os.listdir(f"{part}/holders")
    except OSError:
        return []


def _above(path, on):
    """`on`, {name of a device: the parts it lies on}, with all that is stacked (LVM, encryption, RAID) on the device at `path` or on a partition of it."""
    for part in {path, *_parts(path)}:
        for h in _holders(part):
            new = h not in on
            on.setdefault(h, set()).add(part)
            if new and (up := _device(h)):
                _above(up, on)
    return on


def _only(path, names):
    """Whether everything on the device at `path` goes through a device of `names`."""
    return all((held := _holders(part)) and all(h in names or (up := _device(h)) and _only(up, names) for h in held) for part in _parts(path))


def _copies(path, members, write):
    """How often the disks of `members` count a byte that went through the device at `path` above them; None: not known (RAID with parity, RAID 10,
    RAID of LVM, writes to a mirror with a failed member: it has only the bytes from before). A hot spare is linked as a member but gets no byte."""
    if os.path.isdir(f"{path}/md"):
        said = {m: [(_text(f"{path}/md/dev-{os.path.basename(m)}/{k}") or "").strip() for k in ("state", "slot")] for m in members}
        members = [m for m, (state, slot) in said.items() if not ("spare" in state.split(",") and slot == "none")]   # a spare that is rebuilding has a slot
        if not members:
            return 0
        if write and any("faulty" in said[m][0].split(",") for m in members):
            return None
        level = (_text(f"{path}/md/level") or "").strip()
        return 1 if level in ("raid0", "linear") else (len(members) if write else 1) if level == "raid1" else None
    return None if any(re.search(r"_[rm]image_\d+$", (_text(f"{m}/dm/name") or "").strip()) for m in members) else 1


def once(rows, write=False):
    """The sum of {device: bytes} (`write`: bytes written) with each byte once, or MIXED. The kernel counts what goes through a stacked device on it and
    again on the devices below, so only the lowest devices in `rows` count: a disk's row has what went through LVM or encryption and what did not. A
    loop device (a file on another disk) counts only when nothing else does. A mirror writes a byte once per member (not on a hot spare): the copies are taken off. Where
    the copies are not known, the RAID's own row stands for its disks if they hold nothing else."""
    at = {d: _device(d) for d in rows}
    name = {d: os.path.basename(p) for d, p in at.items() if p}
    over = {d: _above(at[d], {}) for d in name}
    covered = [d for d in name if any(name[d] in o for o in over.values())]
    low = [d for d in rows if d not in covered]
    low = [d for d in low if not name.get(d, "").startswith("loop")] or low
    raids = {}
    for d in covered:
        members = set().union(*(over[b].get(name[d], ()) for b in low if b in over))
        if members and (n := _copies(at[d], members, write)) != 1:
            raids[d] = n
    total = sum(rows[d] for d in low) - sum((n - 1) * rows[d] for d, n in raids.items() if n is not None)
    if blind := {name[d]: d for d, n in raids.items() if n is None}:
        below = [d for d in low if d in over and any(n in over[d] for n in blind)]
        if any(n in over[d] for n in blind for d in raids) or not all(_only(at[d], blind) for d in below):
            return MIXED
        total += sum(rows[d] for d in blind.values()) - sum(rows[d] for d in below)
    # less than went through one RAID alone: its disks' rows do not have it all (2 %: Prometheus' rows are estimates)
    return MIXED if raids and total < 0.98 * max(rows[d] for d in raids) else total


def cgroup(path):
    """{"cpu": processor seconds since it began, "memory": bytes, "read", "write": bytes since it began} of a control group;
    a figure its files do not have is None, disk traffic that cannot be told is MIXED; None: there is no such group."""
    stat = _text(f"{path}/cpu.stat")
    if stat is None:
        return None
    usec = re.search(r"^usage_usec (\d+)$", stat, re.M)
    mem, io = _text(f"{path}/memory.current"), _text(f"{path}/io.stat")
    mem = mem.strip() if mem else ""
    out = {"cpu": int(usec[1]) / 1e6 if usec else None, "memory": int(mem) if mem.isdigit() else None, "read": None, "write": None}
    if io is not None:
        for k, key in (("read", "rbytes"), ("write", "wbytes")):
            out[k] = once({d: int(n[1]) for d, text in re.findall(r"(\d+:\d+)((?: [\w.]+=\S+)+)", io) if (n := re.search(rf" {key}=(\d+)", text))}, k == "write")
    return out


def began(uid):
    """When the slice of `uid` became active, in unix seconds, as the system's systemd says it; None: it does not say."""
    text = machine_local._out(["systemctl", "show", f"user-{int(uid)}.slice", "--property=ActiveEnterTimestamp", "--timestamp=unix"])
    m = re.search(r"^ActiveEnterTimestamp=@([1-9]\d*)$", text or "", re.M)
    return int(m[1]) if m else None


def cores(path, got, clock=time.monotonic):
    """Processors in use between the last look at this group and now, None at the first one. Two looks within a second (two pages): the same answer."""
    at = clock()
    with _lock:
        was = _seen.get(path)
        if was and at - was[0] < 1.0:
            return was[2]
        rate = None
        if was and None not in (got["cpu"], was[1]) and at - was[0] <= 900 and got["cpu"] >= was[1]:
            rate = (got["cpu"] - was[1]) / (at - was[0])
        _seen[path] = (at, got["cpu"], rate)
        for old in [k for k, v in _seen.items() if at - v[0] > 900]:
            del _seen[old]
    return rate


def queries(uid, person, seconds, cfg):
    """{figure: PromQL}. `person` is a person's id (letters, digits, - and _), checked by `orch_ident.valid_person` before."""
    at = f'{{id="/user.slice/user-{int(uid)}.slice"}}' if uid is not None else None
    out = {k: f"sum{by}(increase({m}{at}[{int(seconds)}s]))" for k, m, by in (
        ("cpu", "container_cpu_usage_seconds_total", ""), ("read", "container_fs_reads_bytes_total", " by (device) "),
        ("write", "container_fs_writes_bytes_total", " by (device) "))} if at else {}
    if at:
        out["peak"] = f"max(max_over_time(container_memory_usage_bytes{at}[{int(seconds)}s]))"
    for k, key in (("home", "person_home_metric"), ("limit", "person_limit_metric")):
        if cfg[key]:
            out[k] = f'max({cfg[key]}{{person="{person}"}})'
    return out


def _disks(rows, write):
    """Prometheus' disk traffic, one row per device, as `once` counts it (or MIXED); None: no reading."""
    got = {str(r["metric"].get("device", "")): v for r in rows if (v := webmachine.number(r["value"][1])) is not None}
    return once(got, write) if got else None


def ask(rows, seconds, cfg):
    """{(person, figure): number} from Prometheus for `rows` [(person, uid)], and why there is none at all (None: it answered)."""
    base = webmachine.check_url(cfg["prometheus_url"], "prometheus_url")
    if not base:
        return {}, OFF
    end = time.monotonic() + LIMIT
    todo = {(p, k): (lambda q=q: webmachine.query(base, "query", {"query": q}, max(0.05, end - time.monotonic())))
            for p, uid in rows for k, q in queries(uid, p, seconds, cfg).items()}
    got = webmachine.in_time(todo, LIMIT)
    return {k: v for k, r in got.items() if (v := _disks(r, k[1] == "write") if k[1] in ("read", "write") else webmachine.scalar(r)) is not None}, None if got or not todo else AWAY


def use(person, uid, seconds, cfg, prom, why, now, clock=time.monotonic):
    """What `person` used in the last `seconds` s and uses now; `prom`, `why`: `ask`'s answer."""
    out, got = {}, None
    if uid is None:
        out.update({k: unknown(NO_ACCOUNT) for k in ("cpu_now", "memory_now", "cpu", "read", "write", "memory_peak")})
    else:
        got = cgroup(folder(uid))
        rate = cores(folder(uid), got, clock) if got else None
        out["cpu_now"] = unknown(NOT_IN) if got is None else unknown("it takes two looks: here in a few seconds") if rate is None else known(round(rate, 3))
        out["memory_now"] = unknown(NOT_IN) if got is None else unknown("the slice does not count its memory") if got["memory"] is None else known(got["memory"])
        # systemd is asked only when a count of the files could stand in for Prometheus
        since = began(uid) if got and any(got[k] is not None and prom.get((person, k)) is None for k in ("cpu", "read", "write")) else None
        for k in ("cpu", "read", "write"):
            v = prom.get((person, k))
            if MIXED in (v, got[k] if got and v is None else None):
                out[k] = unknown(MIXED)
            elif v is not None:
                out[k] = known(round(v, 1))
            elif since is not None and since >= now - seconds and got[k] is not None:      # it began inside the window: its own counters are all there is
                out[k] = dict(known(got[k]), since=since)
            elif got is not None and got[k] is None and k != "cpu":
                out[k] = unknown("the host does not count the disk traffic of a slice (systemd: IOAccounting=yes)")
            else:
                out[k] = unknown(f"{why or 'Prometheus has no reading of this slice'}, and the slice's own count "
                                 + ("is not there" if got is None else "is of longer than this" if since is not None else
                                    "may be of longer than this: systemd does not say when it began"))
        v = prom.get((person, "peak"))
        out["memory_peak"] = known(int(v)) if v is not None else unknown(why or "Prometheus has no reading of this slice")
    for k, key, what in (("home", "person_home_metric", "the size of the home"), ("limit", "person_limit_metric", "the disk limit")):
        v = prom.get((person, k))
        out[k] = known(int(v)) if v is not None else unknown(
            f"{what} is not looked for (config {key} is empty)" if not cfg[key] else why or f"the host does not tell {what} (metric {cfg[key]})")
    return out


# --- the cards
def _apps():
    """[(card's uuid, process id, bytes)] of the processes that hold a card's memory; None without `nvidia-smi`."""
    text = machine_local._out(["nvidia-smi", "--query-compute-apps=gpu_uuid,pid,used_memory", "--format=csv,noheader,nounits"])
    if text is None:
        return None
    rows = [[x.strip() for x in line.split(",")] for line in text.splitlines()]
    return [(r[0], int(r[1]), machine_local._mib(r[2])) for r in rows if len(r) == 3 and r[1].isdigit()]


def owner(pid):
    """The user id of a process, None when it is gone."""
    try:
        return os.stat(os.path.join(machine_local.PROC, str(pid))).st_uid
    except OSError:
        return None


apps = machine_local.Kept(_apps, 10)


def cards(uid, held, names):
    """The cards' memory that `uid`'s processes hold: [{"card", "name", "ram"}] in the cards' order, all of them; `held`: `_apps`' list or None;
    `names`: {uuid: (number, name)}."""
    if held is None or uid is None:
        return unknown("this machine has no graphics card that nvidia-smi knows" if held is None else NO_ACCOUNT)
    by, blind = {}, False
    for uuid, pid, ram in held:
        if owner(pid) == uid:
            blind = blind or ram is None
            by[uuid] = by.get(uuid, 0) + (ram or 0)
    if blind:
        return unknown("nvidia-smi does not say how much a process of theirs holds")
    return known([{"card": names.get(u, (None, ""))[0], "name": webmachine.card_name(names.get(u, (None, ""))[1]), "ram": n}
                  for u, n in sorted(by.items(), key=lambda x: (names.get(x[0], (99, ""))[0], x[0]))])
