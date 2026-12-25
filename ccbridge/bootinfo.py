# -*- coding: utf-8 -*-
"""Facts about this boot for the restart recovery (design: scratch restart-recovery-1210, `## Recover at boot`).

- `boot_ts()`: `kern.boottime` seconds via `sysctlbyname` (ctypes, no process: tick stays cheap), else
  `sysctl -n kern.boottime`; None = could not look (never guessed); cached 60 s.
- `read()` / `update(fn)`: `<home>/boot.json` (recover's state), read-modify-write under `boot.lock`.
- `record_boot(ts, clean)`: keeps the last `BOOTS_KEEP` boots `{boot_ts, clean}` in boot.json `boots`.
- `net_ok()`: DNS of the API host only (no model API, no HTTP). `suite_running()`: a whole test suite in `ps`.
- `loop_guard(cfg)` (G1): this boot looks like a crash / overload loop: a short gap since the previous boot, or the
  previous run ended unclean (ccbridge's `clean_stop.json`, `last reboot shutdown`, DiagnosticReports names). A
  signal that cannot be read is "no information", never "clean".
- `memory_ok(cfg)` (G2): False while swap free AND memory free are both low; None = a sysctl failed (wait).
- Linux: `btime` of /proc/stat (the first one of a boot: `first_btime`) and /proc/meminfo instead of the sysctls; a
  file that cannot be read is None too.

Every command runs by absolute path (a LaunchAgent's PATH is short), without a shell, with a timeout. Config keys
are read with `cfg.get(key, DEFAULT)` from the constants below. Standard library only."""
import contextlib
import os
import re
import socket
import subprocess
import sys
import threading
import time

from . import config, jobs, proctree, watch_round

SYSCTL, LAST, PS = "/usr/sbin/sysctl", "/usr/bin/last", "/bin/ps"
PROC = "/proc"           # Linux: the kernel's facts as files (tests point it at a fake folder)
DIAG_DIR = "/Library/Logs/DiagnosticReports"
RUN_TIMEOUT, CACHE_S = 5.0, 60.0
BOOTS_KEEP = 5
SAME_BOOT_S = 60.0       # two readings of kern.boottime this close are one boot
API_HOST = "api.anthropic.com"
DEFAULTS = {"boot_min_gap_min": 30, "boot_swap_free_min_mb": 2048, "boot_mem_free_min_pct": 15}
LAST_MATCH_S = 180       # `last` has minute resolution: this boot's `reboot time` line within 3 min of boot_ts()
DIAG_AFTER_S = 900       # a reset report is written just after the boot it reports (ResetCounter at 21:38:45)
DIAG_NOPREV_S = 3600     # no previous boot known: only reports from the hour before this boot count

_BOOT_RE = re.compile(r"\{\s*sec\s*=\s*(\d+)\s*,\s*usec\s*=\s*(\d+)\s*\}")
_SWAP_RE = re.compile(r"\bfree\s*=\s*([0-9.]+)([KMGT])\b")
_LAST_RE = re.compile(r"^(reboot|shutdown)\s+time\s+\w{3}\s+(\w{3})\s+(\d{1,2})\s+(\d{1,2}):(\d{2})\s*$")
_DIAG_RE = re.compile(r"(\d{4}-\d{2}-\d{2}-\d{6})")
_UNIT_MB = {"K": 1 / 1024, "M": 1.0, "G": 1024.0, "T": 1024.0 * 1024}

_clock = time.monotonic          # the cache's clock (tests inject one)
_now = time.time                 # wall clock: the year of `last`'s dates
_listdir = os.listdir
_cache = {"ts": None, "at": None}
_mine = threading.local()       # .held: this thread is inside `writes_nothing`


def _run(argv, timeout=None):
    """stdout of `argv` (no shell), or None when it is missing, times out or exits non-zero."""
    timeout = RUN_TIMEOUT if timeout is None else timeout
    try:
        r = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if r.returncode != 0:
        return None
    return r.stdout.decode("utf-8", "replace")


def _linux():
    return proctree._linux()


def _proc(name):
    """The text of /proc/<name>, or None when it cannot be read."""
    try:
        with open(f"{PROC}/{name}", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return None


def parse_btime(text):
    """`btime <epoch seconds>` of /proc/stat, or None."""
    m = re.search(r"^btime\s+(\d+)\s*$", text or "", re.M)
    return float(m.group(1)) if m and int(m.group(1)) > 0 else None


def parse_boottime(text):
    m = _BOOT_RE.search(text or "")
    return int(m.group(1)) + int(m.group(2)) / 1e6 if m else None


def _ctypes_boottime():
    """`kern.boottime` read in-process (`sysctlbyname`, a `struct timeval`), or None when ctypes cannot."""
    try:
        import ctypes

        class _TV(ctypes.Structure):
            _fields_ = [("tv_sec", ctypes.c_long), ("tv_usec", ctypes.c_int32)]

        libc = ctypes.CDLL(None, use_errno=True)
        tv, size = _TV(), ctypes.c_size_t(ctypes.sizeof(_TV))
        if libc.sysctlbyname(b"kern.boottime", ctypes.byref(tv), ctypes.byref(size), None, ctypes.c_size_t(0)) != 0:
            return None
        if size.value < 12 or tv.tv_sec <= 0 or not 0 <= tv.tv_usec < 1000000:
            return None
        return int(tv.tv_sec) + int(tv.tv_usec) / 1e6
    except (ImportError, OSError, AttributeError, TypeError, ValueError):
        return None


_sysctl_boottime = _ctypes_boottime   # tests swap it out to drive the `sysctl` fallback


def _kept_btime(boot_id):
    """The btime boot.json keeps for the boot `boot_id`, or None. Raises when the file is there but cannot be read."""
    try:
        d = watch_round.load(path())
    except FileNotFoundError:
        return None
    if not isinstance(d, dict):
        raise ValueError("boot.json is not an object")
    b = d.get("linux_boot")
    return _num(b.get("btime")) if isinstance(b, dict) and b.get("boot_id") == boot_id else None


def btime():
    """Linux: the boot time by the wall clock as it is now, or None."""
    return parse_btime(_proc("stat"))


def first_btime(ts):
    """Linux: the first btime seen in this boot (boot.json `linux_boot` {boot_id, btime}). btime is the wall clock minus
    the time since boot, so a step of the clock (NTP, a paused VM) moves it; the kernel's boot_id stays. `ts` itself
    when boot_id or boot.json cannot be read or written: a damaged boot.json is never written over from here. Inside
    `update` nothing is written (a `ps` in its `fn` asks too: `proctree.steady`): the lock is already this thread's."""
    boot_id = (_proc("sys/kernel/random/boot_id") or "").strip()
    if ts is None or not boot_id:
        return ts

    def put(d):
        if _kept_btime(boot_id) is None:         # another process may have been first
            d["linux_boot"] = {"boot_id": boot_id, "btime": ts}
    try:
        kept = _kept_btime(boot_id)              # no lock once it is kept
        if kept is None and not getattr(_mine, "held", False):
            kept = update(put)["linux_boot"]["btime"]
        return ts if kept is None else kept
    except (OSError, ValueError):
        return ts


def clock_shift(now=None):
    """Linux: seconds from the wall clock to the one of this boot's first btime (`first_btime`), which start times go by
    (`proctree.steady`): > 0 once the clock was set back. 0: no step, nothing readable, macOS (no read there)."""
    if not _linux():
        return 0
    now = btime() if now is None else now
    return int(first_btime(now) - now) if now else 0


def wall(bt):
    """Boot time `bt` (`boot_ts`) to compare with times written by the wall clock ("in this boot?"): never later than
    the boot by the clock as it is now. The boot's name stays `bt` (`same_boot`)."""
    return None if bt is None else bt - max(clock_shift(), 0)


def boot_ts():
    """This boot's time (epoch seconds) or None = could not look. A value is cached `CACHE_S`; a failure is not."""
    at = _cache["at"]
    if _cache["ts"] is not None and at is not None and 0 <= _clock() - at < CACHE_S:
        return _cache["ts"]
    ts = first_btime(btime()) if _linux() else _sysctl_boottime()
    if ts is None and not _linux():
        ts = parse_boottime(_run([SYSCTL, "-n", "kern.boottime"]))
    if ts is not None:
        _cache.update(ts=ts, at=_clock())
    return ts


def path():
    return config.home() / "boot.json"


def _lock_path():
    return config.home() / "boot.lock"


def clean_stop_path():
    return config.home() / "clean_stop.json"


def read():
    """boot.json as a dict; a missing or malformed file (or a non-object) reads as {}."""
    d = jobs.read_json(path(), {})
    return d if isinstance(d, dict) else {}


def update(fn):
    """Read-modify-write of boot.json under `boot.lock`: `fn(d)` changes `d` in place (or returns a new dict).
    -> the dict written."""
    config.home().mkdir(parents=True, exist_ok=True)
    with jobs.locked(_lock_path()), writes_nothing():
        d = read()
        out = fn(d)
        d = d if out is None else out
        jobs.write_json(path(), d)
        return d


def record_boot(ts, clean):
    """Add boot `ts` (with `clean`: True / False / None = unknown) to boot.json `boots`, once; keeps the last
    `BOOTS_KEEP`, oldest first. A boot already listed gets its `clean` updated."""
    def put(d):
        boots = [b for b in (d.get("boots") or []) if isinstance(b, dict) and _num(b.get("boot_ts")) is not None]
        same = [b for b in boots if same_boot(b["boot_ts"], ts)]
        if same:
            same[0]["clean"] = clean
        else:
            boots.append({"boot_ts": ts, "clean": clean})
        boots.sort(key=lambda b: _num(b["boot_ts"]))
        d["boots"] = boots[-BOOTS_KEEP:]
    return update(put)


def _num(x):
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def same_boot(a, b):
    """True when boot times `a` and `b` are the same boot: both numbers, < `SAME_BOOT_S` apart (macOS moves
    `kern.boottime` by fractions of a second when it adjusts the clock; two real boots are never that close)."""
    a, b = _num(a), _num(b)
    return a is not None and b is not None and abs(a - b) < SAME_BOOT_S


@contextlib.contextmanager
def writes_nothing():
    """On Linux any `ps` may record this boot's btime (`first_btime`); inside, this thread does not: a `--dry-run`, and
    `update`, which holds the lock."""
    was, _mine.held = getattr(_mine, "held", False), True
    try:
        yield
    finally:
        _mine.held = was


def stable_boot(ts):
    """The boot time recorded in boot.json for the boot of `ts` (it does not move), else `ts`."""
    for b in (read().get("boots") or []):
        if isinstance(b, dict) and same_boot(b.get("boot_ts"), ts):
            return b["boot_ts"]
    return ts


def net_ok(timeout=5):
    """True when `API_HOST` resolves within `timeout` s (DNS only). getaddrinfo has no timeout of its own: it runs
    in a daemon thread, abandoned when late. $CCBRIDGE_NET_HOST (tests): that name instead."""
    res, host = {}, os.environ.get("CCBRIDGE_NET_HOST") or API_HOST

    def look():
        try:
            res["ok"] = bool(socket.getaddrinfo(host, 443))
        except (OSError, UnicodeError):
            res["ok"] = False
    th = threading.Thread(target=look, name="bootinfo-dns", daemon=True)
    th.start()
    th.join(timeout)
    return bool(res.get("ok"))


def _suite_line(line):
    toks = line.split()
    if any(t.endswith("tests/run_parallel.py") for t in toks):
        return True
    if not any(os.path.basename(t) in ("pytest", "py.test") for t in toks):
        return False
    return any(os.path.basename(t.rstrip("/")) in ("tests", "plugins") for t in toks)


def suite_running():
    """True when `ps` shows a pytest run over a `tests` / `plugins` directory or `tests/run_parallel.py`; False
    when it shows none; None when `ps` failed ("could not look", never "no")."""
    out = _run([PS, "-A", "-o", "command="], timeout=10.0)
    if out is None:
        return None
    return any(_suite_line(line) for line in out.splitlines())


def _cfg(cfg, key):
    return (cfg or {}).get(key, DEFAULTS[key])


def prev_boot(now, d=None):
    """The newest boot in boot.json `boots` before `now`, or None."""
    d = read() if d is None else d
    olds = [_num(b.get("boot_ts")) for b in (d.get("boots") or []) if isinstance(b, dict)]
    olds = [b for b in olds if b is not None and b < now and not same_boot(b, now)]
    return max(olds) if olds else None


def _last_events(text, now_wall):
    """`last reboot shutdown` -> [(kind, ts)] newest first (its own order); [] when no line parses. `last` prints
    no year: the year that puts the date at most a day ahead of `now_wall`."""
    out = []
    for line in (text or "").splitlines():
        m = _LAST_RE.match(line.strip())
        if not m:
            continue
        kind, mon, day, hh, mi = m.groups()
        year = time.localtime(now_wall).tm_year
        for y in (year, year - 1):
            try:
                ts = time.mktime(time.strptime(f"{y} {mon} {day} {hh}:{mi}", "%Y %b %d %H:%M"))
            except ValueError:
                ts = None
                break
            if ts <= now_wall + 86400:
                break
        if ts is not None:
            out.append((kind, ts))
    return out


def last_unclean(now, text=None):
    """From `last reboot shutdown`: (True, why) = no shutdown line between the previous reboot and this one;
    (False, why) = there is one; (None, why) = no information (`last` failed, this boot not listed, no older
    reboot). Also the previous reboot's time (or None), for the reset-report window."""
    text = _run([LAST, "reboot", "shutdown"]) if text is None else text
    if text is None:
        return None, "last: failed", None
    ev = _last_events(text, _now())
    this = next((i for i, (k, ts) in enumerate(ev) if k == "reboot" and abs(ts - now) <= LAST_MATCH_S), None)
    if this is None:
        return None, "last: this boot not listed", None
    prev = next((i for i in range(this + 1, len(ev)) if ev[i][0] == "reboot"), None)
    if prev is None:
        return None, "last: no earlier reboot", None
    if any(k == "shutdown" for k, _ in ev[this + 1:prev]):
        return False, "last: shutdown before this boot", ev[prev][1]
    return True, "last: no shutdown between the previous reboot and this one", ev[prev][1]


def _diag_kind(name):
    if name.startswith("ResetCounter-") and name.endswith(".diag"):
        return True
    if name.startswith("forceReset-") and name.endswith(".diag"):
        return True
    return name.endswith(".panic")


def reset_reports(lo, hi, names=None):
    """Reset / panic report names dated in (lo, hi]; [] when the directory cannot be listed. Unknown names and names
    without a date are ignored (Apple's names are no stable interface)."""
    if names is None:
        try:
            names = _listdir(DIAG_DIR)
        except OSError:
            return []
    hits = []
    for n in sorted(names):
        m = _DIAG_RE.search(n) if _diag_kind(n) else None
        if not m:
            continue
        try:
            ts = time.mktime(time.strptime(m.group(1), "%Y-%m-%d-%H%M%S"))
        except ValueError:
            continue
        if lo < ts <= hi:
            hits.append(n)
    return hits


def clean_stop_unclean(prev, now):
    """(True, why) = `clean_stop.json` names another boot than the previous one; (False, why) = it names the
    previous boot; (None, why) = no file, no previous boot, or written in this boot (no information)."""
    cs = jobs.read_json(clean_stop_path(), None)
    if not isinstance(cs, dict) or _num(cs.get("boot_ts")) is None:
        return None, "clean_stop: none"
    if prev is None:
        return None, "clean_stop: previous boot unknown"
    b = _num(cs["boot_ts"])
    if same_boot(b, prev):
        return False, "clean_stop: previous boot stopped cleanly"
    if same_boot(b, now):
        return None, "clean_stop: written in this boot"
    return True, "clean_stop: the previous boot left no clean-stop marker"


def loop_guard(cfg):
    """G1. -> (True, why) when this boot looks like a crash / overload loop, else (False, why). An unknown boot
    time counts as a loop (the safe side: nothing starts by itself)."""
    now = boot_ts()
    if now is None:
        return True, "boot time unknown (could not be read)"
    prev = prev_boot(now)
    gap_min = _cfg(cfg, "boot_min_gap_min")
    if prev is not None and now - prev < gap_min * 60:
        return True, f"boot {int((now - prev) // 60)} min after the previous one (< {gap_min} min)"
    unclean, why = clean_stop_unclean(prev, now)
    if unclean:
        return True, why
    l_unclean, l_why, l_prev = last_unclean(now)
    if l_unclean:
        return True, l_why
    # a report written just after the previous boot is about the run before it: the window is shifted by DIAG_AFTER_S;
    # it starts at the newest previous boot known (boot.json misses boots recover did not record; `last` may know them)
    known = max((b for b in (prev, l_prev) if b is not None), default=None)
    lo = known + DIAG_AFTER_S if known is not None else now - DIAG_NOPREV_S
    hits = reset_reports(lo, now + DIAG_AFTER_S)
    if hits:
        return True, f"reset report {hits[0]}"
    return False, f"normal ({why}; {l_why})"


def parse_swap_free_mb(text):
    m = _SWAP_RE.search(text or "")
    return float(m.group(1)) * _UNIT_MB[m.group(2)] if m else None


def _meminfo_ok(cfg):
    """`memory_ok` on Linux: MemAvailable as a share of MemTotal, and SwapFree. A machine without swap is not "low on
    swap": it has no swap to judge, so its memory alone decides (nothing else would ever hold a start back there)."""
    kb = {k: int(v) for k, v in re.findall(r"^(\w+):\s+(\d+) kB\s*$", _proc("meminfo") or "", re.M)}
    total, avail, stotal, sfree = (kb.get(k) for k in ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree"))
    if not total or avail is None or stotal is None or sfree is None:
        return None, "/proc/meminfo could not be read"
    level, swap = avail * 100 // total, sfree / 1024
    smin, pmin = _cfg(cfg, "boot_swap_free_min_mb"), _cfg(cfg, "boot_mem_free_min_pct")
    what = (f"swap free {swap:.0f} MB" if stotal else "no swap") + f", memory free {level}%"
    if level < pmin and (not stotal or swap < smin):
        return False, f"{what} (< " + (f"{smin} MB and < " if stotal else "") + f"{pmin}%)"
    return True, what


def memory_ok(cfg):
    """G2. -> (True, why) start allowed; (False, why) wait: swap free < `boot_swap_free_min_mb` AND memory free <
    `boot_mem_free_min_pct`; (None, why) a sysctl failed (could not look = wait)."""
    if _linux():
        return _meminfo_ok(cfg)
    swap = parse_swap_free_mb(_run([SYSCTL, "vm.swapusage"]))
    if swap is None:
        return None, "sysctl vm.swapusage failed"
    lv = (_run([SYSCTL, "-n", "kern.memorystatus_level"]) or "").strip()
    if not lv.isdigit():
        return None, "sysctl kern.memorystatus_level failed"
    level = int(lv)
    smin, pmin = _cfg(cfg, "boot_swap_free_min_mb"), _cfg(cfg, "boot_mem_free_min_pct")
    what = f"swap free {swap:.0f} MB, memory free {level}%"
    if swap < smin and level < pmin:
        return False, f"{what} (< {smin} MB and < {pmin}%)"
    return True, what
