# -*- coding: utf-8 -*-
"""What the Machine page (`webmachine`) reads from this machine itself, because Prometheus does not know it (memory by
program, a card's power limit and who uses its memory, the next backup, the watch backup's folder) or is away (RAM, disk, the cards).

Names only: a process counts under its program (`program`), a known group or the first word of the kernel's short name;
no command line, path, user or pid ever leaves this module. Commands (`nvidia-smi`, `systemctl`, macOS `ps`) run with
fixed arguments, a time limit and no shell, and through `Kept`: one run at a time, in the background once a value is
there, so a slow driver never holds a request up. A machine without one of them gives None or an empty list.
Standard library only."""
import os
import re
import shutil
import subprocess
import sys
import threading
import time

PROC = "/proc"
TOP = 8                                 # programs in the answer
CMD_TIMEOUT = 5
SUPPORT = "Support model"
GROUPS = [(re.compile(p), name) for p, name in (
    (r"vllm", SUPPORT),
    (r"claude[- ](desktop|helper)", "Claude app"),
    (r"claude", "Claude Code"),
    (r"(google[ -])?chrome|chromium", "Chrome"),
    (r"firefox|isolated web|web content", "Firefox"),
    (r"gnome|gjs|mutter|xwayland|xorg|gdm|gsd-|nautilus|ptyxis|ibus|pipewire|wireplumber|xdg-|gvfs|evolution|"
     r"windowserver|finder|dock$", "Desktop"),
    (r"prometheus|grafana|alertmanager|node_exporter|dcgm-exporter|nv-hostengine|smartctl_export|nut_exporter|loki|"
     r"alloy", "Monitoring"),
    (r"docker|containerd", "Docker"),
    (r"qemu|libvirt|virt", "Virtual machines"),
    (r"node$|npm|npx|mainthread", "Node.js"),
    (r"python|pytest", "Python"),
    (r"systemd|\(sd-pam\)|dbus", "System"),
)]
WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,31}")


def program(comm):
    """The program a process belongs to, from its short name: a known group, else the name's first word."""
    comm = (comm or "").strip()
    low = comm.lower()
    for rx, name in GROUPS:
        if rx.match(low):
            return name
    m = WORD.match(comm)
    return m.group(0) if m else "Other"


class Kept:
    """`make()`'s last value for `ttl` s. An old value is served while one background run makes the next; with no value
    yet, or one older than `OLDEST` x `ttl` (nobody asked for a while), the caller waits for that run, at most `wait` s
    (then None). A failed run counts as None."""
    OLDEST = 3

    def __init__(self, make, ttl, wait=1.0):
        self.make, self.ttl, self.wait = make, ttl, wait
        self.lock, self.done = threading.Lock(), threading.Event()
        self.value, self.at, self.running = None, None, False

    def _run(self):
        try:
            v = self.make()
        except Exception:  # noqa: BLE001 - a missing tool or an odd answer: this fact is unknown
            v = None
        with self.lock:
            self.value, self.at, self.running = v, time.monotonic(), False
        self.done.set()

    def _younger(self, sec):
        return self.at is not None and time.monotonic() - self.at < sec

    def get(self):
        with self.lock:
            if not self._younger(self.ttl) and not self.running:
                self.running = True
                self.done.clear()
                threading.Thread(target=self._run, daemon=True).start()
            if self._younger(self.OLDEST * self.ttl):
                return self.value
        self.done.wait(self.wait)
        with self.lock:
            return self.value if self._younger(self.OLDEST * self.ttl) else None


def _out(argv):
    """The standard output of a fixed command, None when it is missing, fails or takes too long."""
    exe = shutil.which(argv[0])
    if not exe:
        return None
    try:
        p = subprocess.run([exe] + argv[1:], capture_output=True, text=True, timeout=CMD_TIMEOUT,
                           stdin=subprocess.DEVNULL, env=dict(os.environ, LC_ALL="C"))
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return p.stdout if p.returncode == 0 else None


def _read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def _kb(text, key):
    m = re.search(rf"^{key}:\s+(\d+) kB$", text, re.M)
    return int(m.group(1)) * 1024 if m else None


# --- memory

def _processes():
    """(short name, own memory in bytes) of every process: Linux `/proc/<pid>/status` (RssAnon: memory shared between
    the processes of one program is not counted once per process), else `ps` (resident size)."""
    if os.path.isdir(os.path.join(PROC, "self")):
        for pid in os.listdir(PROC):
            if pid.isdigit():
                text = _read(os.path.join(PROC, pid, "status"))
                m, rss = re.match(r"Name:\t(.*)", text), _kb(text, "RssAnon")
                if m and rss:
                    yield m.group(1), rss
    elif sys.platform == "darwin":
        for line in (_out(["ps", "-axo", "rss=,comm="]) or "").splitlines():
            rss, _, comm = line.strip().partition(" ")
            if rss.isdigit() and int(rss):
                yield os.path.basename(comm.strip()), int(rss) * 1024


def programs():
    """[{"name", "ram"}], the `TOP` biggest programs first."""
    total = {}
    for comm, rss in _processes():
        name = program(comm)
        total[name] = total.get(name, 0) + rss
    rows = sorted(total.items(), key=lambda kv: (-kv[1], kv[0]))[:TOP]
    return [{"name": n, "ram": v} for n, v in rows]


def memory():
    """(used, total) RAM in bytes, each None when this system does not say."""
    text = _read(os.path.join(PROC, "meminfo"))
    total, free = _kb(text, "MemTotal"), _kb(text, "MemAvailable")
    if total is None:
        try:
            total = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
        except (OSError, ValueError):
            total = None
    return (total - free if total is not None and free is not None else None), total


def disk():
    """(used, total, available) bytes of the system disk."""
    try:
        s = os.statvfs("/")
    except OSError:
        return None, None, None
    return (s.f_blocks - s.f_bfree) * s.f_frsize, s.f_blocks * s.f_frsize, s.f_bavail * s.f_frsize


# --- graphics cards

def _num(v):
    try:
        return float(v)
    except ValueError:                                     # "[N/A]"
        return None


def _mib(v):
    v = _num(v)
    return None if v is None else int(v * 1024 * 1024)


def _cards():
    fields = "uuid,name,memory.used,memory.total,utilization.gpu,power.draw,power.limit,temperature.gpu"
    text = _out(["nvidia-smi", f"--query-gpu={fields}", "--format=csv,noheader,nounits"])
    if text is None:
        return None
    out = []
    for i, line in enumerate(text.splitlines()):
        c = [x.strip() for x in line.split(",")]
        if len(c) == 8:
            out.append({"card": i, "uuid": c[0], "name": c[1], "used": _mib(c[2]), "total": _mib(c[3]), "load": _num(c[4]),
                        "power": _num(c[5]), "power_limit": _num(c[6]), "temp": _num(c[7]), "programs": {}})
    by = {g["uuid"]: g["programs"] for g in out}
    text = _out(["nvidia-smi", "--query-compute-apps=gpu_uuid,pid,used_memory", "--format=csv,noheader,nounits"]) or ""
    for line in text.splitlines():
        c = [x.strip() for x in line.split(",")]
        if len(c) == 3 and c[0] in by and c[1].isdigit() and _mib(c[2]):
            name = program(_read(os.path.join(PROC, c[1], "comm")))
            by[c[0]][name] = by[c[0]].get(name, 0) + _mib(c[2])
    for g in out:
        g["programs"] = [{"name": n, "ram": v} for n, v in sorted(g["programs"].items(), key=lambda kv: -kv[1])]
    return out


# --- the next backup

def _next_backup():
    """"03:17", when systemd's timer starts the next backup; None without the timer."""
    text = _out(["systemctl", "show", "restic-backup.timer", "-p", "NextElapseUSecRealtime"]) or ""
    m = re.search(r"=.*\s(\d\d:\d\d):\d\d\b", text)
    return m.group(1) if m else None


# --- the watch backup (deploy/products/watch/nightly.sh)

WHOLE = re.compile(r"\d{8}-\d{6}")


def watch_backup():
    """(when the newest whole backup was made or None, when the timer was installed); None without `--install`."""
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    mark = os.path.join(base, "watch-backup", "folder")
    try:
        since = os.path.getmtime(mark)
        with open(mark, encoding="utf-8") as f:
            folder = f.read().rstrip("\n")
    except (OSError, ValueError):
        return None
    try:
        names = sorted((n for n in os.listdir(folder) if WHOLE.fullmatch(n)), reverse=True)
    except OSError:
        names = []
    for name in names:
        try:
            return os.path.getmtime(os.path.join(folder, name, "SHA256SUMS")), since
        except OSError:
            continue
    return None, since


cards = Kept(_cards, 10)
next_backup = Kept(_next_backup, 300)
