# -*- coding: utf-8 -*-
"""Temporary folders that know their owner, so that a later run can remove what a killed one left.

`folder(prefix)` makes `<temp folder>/<prefix>XXXXXXXX` with a record (`OWNER`) of the process that made it: pid, start time
and pid namespace. It goes at the end of the process; when a signal skips that, the next `sweep` takes it. `sweep` removes
a folder only when it is this user's and its record proves the owner dead: read in the owner's own pid namespace (a process
elsewhere sees every pid of ours as gone), no process of that pid, or one that started at another time. Anything else (no
record, another namespace, no `/proc` as on macOS) means "unknown", and the folder stays.

`own_basetemp` puts pytest's own folders into the run's folder (`RUN`). pytest alone keeps a killed run's folder for 3 days,
and gives its number to a new run once it is gone, so another process could not remove it safely. After failed tests
the folder stays (`keep`), only with the folders of those tests (`TestFolders`); of those the newest `KEPT` stay.
Names are short: a unix socket's path has at most about 107 bytes. Standard library only, no ccbridge import."""
import atexit
import json
import os
import shutil
import signal
import stat
import tempfile
import time

OWNER = ".ccb-owner"
RUN_PREFIX = "ccbt-"
PREFIXES = ("ccbt", "cct", "trp", "bakeoff-judge-", "bakeoff-mini-", "bakeoff-relay-", "bakeoff-tree-",
            "ccb-bk-", "ccb-deskapp-", "ccb-linuxdoc-", "ccb-mq-", "ccb-pm-", "ccb-probe-", "ccb-steady-", "ccb-stray-", "ccbhm", "ccbo", "ccbpr-",
            "ccbridge-chrome-", "ccbridge-graph-", "ccbridge-names-", "ccbridge-no-tcp-", "ccbridge-ovkind-", "ccbridge-ovwake-",
            "ccbridge-ovwatch-", "ccbridge-test-", "ccbridge-tpn-", "ccbridge-usage-",
            "ccbridge-webapi-", "ccbridge-win-", "rev3-")     # what `sweep` looks at; `RUN_PREFIX` is a ccbt
KEPT = 10
RUN = None          # this process's run folder (`run_folder`)
MARK = None         # (pid, marker) of a pytest process: `leftovers.RUN`, which all it starts has in its environment
MARK_ENV = "PYTEST_CCBRIDGE_RUN"
_SESSION = []       # pytest's session: did tests fail?


def namespace():
    """This process's pid namespace as text; None when that cannot be told (macOS; a /proc of another namespace)."""
    try:
        return os.readlink("/proc/self/ns/pid") if os.readlink("/proc/self") == str(os.getpid()) else None
    except OSError:
        return None


def start_of(pid):
    """The start time (ticks) of process `pid`; "" when there is none, None when that cannot be told."""
    try:
        with open(f"/proc/{int(pid)}/stat", encoding="utf-8", errors="replace") as fh:
            f = fh.read().rpartition(")")[2].split()
        return "" if f[0] in "ZX" else f[19]
    except (FileNotFoundError, ProcessLookupError):
        return "" if os.path.exists("/proc/self/stat") else None
    except (OSError, IndexError):
        return None


def me():
    return {"pid": os.getpid(), "start": start_of(os.getpid()), "ns": namespace()}


def _record():
    """The record of a new folder. The run's marker only from the pytest process that made it: a child has it in its
    environment too, and its death must not count as the run's."""
    return dict(me(), run=MARK[1]) if MARK and MARK[0] == os.getpid() else me()


def _write(folder, record):
    new = os.path.join(folder, OWNER + ".new")
    with open(new, "w", encoding="utf-8") as fh:
        json.dump(record, fh)
    os.replace(new, os.path.join(folder, OWNER))


def record_of(folder):
    """The record of this user's `folder`, or None: no folder, a link, another user's, no or a broken record."""
    try:
        st = os.lstat(folder)
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
            return None
        with open(os.path.join(folder, OWNER), encoding="utf-8") as fh:
            r = json.load(fh)
    except (OSError, ValueError):
        return None
    return r if isinstance(r, dict) else None


def owner_dead(record):
    """True only when the record's process is known to be gone."""
    pid, start, ns = (record or {}).get("pid"), (record or {}).get("start"), (record or {}).get("ns")
    if type(pid) is not int or pid < 1 or not (isinstance(start, str) and start) or not ns or ns != namespace():
        return False
    now = start_of(pid)
    return now is not None and now != start


def _clear(path):
    """Remove `path`; folders that a test closed to itself are opened first. Links are not followed."""
    if os.path.islink(path) or not os.path.isdir(path):
        try:
            os.unlink(path)
        except OSError:
            pass
        return
    shutil.rmtree(path, ignore_errors=True)
    if os.path.isdir(path):
        try:
            os.chmod(path, 0o700)
            for d, dirs, _ in os.walk(path):
                for x in dirs:
                    if not os.path.islink(os.path.join(d, x)):
                        os.chmod(os.path.join(d, x), 0o700)
        except OSError:
            pass
        shutil.rmtree(path, ignore_errors=True)


def _names(folder):
    try:
        return os.listdir(folder)
    except OSError:
        return []


def _family():
    """This process and its ancestors; None when that cannot be told."""
    out, pid = set(), os.getpid()
    while pid > 0 and pid not in out:
        out.add(pid)
        try:
            with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as fh:
                pid = int(fh.read().rpartition(")")[2].split()[1])
        except (OSError, IndexError, ValueError):
            return None
    return out


def _marked(pid, marks):
    """Is `pid` this user's, in this pid namespace, with one of `marks` (whole values) as the marker in its environment?"""
    try:
        if os.stat(f"/proc/{pid}").st_uid != os.getuid() or os.readlink(f"/proc/{pid}/ns/pid") != namespace():
            return False
        with open(f"/proc/{pid}/environ", "rb") as fh:
            name = os.fsencode(MARK_ENV) + b"="
            found = {x[len(name):] for x in fh.read().split(b"\0") if x.startswith(name)}
    except OSError:
        return False
    return len(found) == 1 and found <= marks


def end_runs(marks):
    """SIGKILL what runs of a dead owner left running, known by the run's marker. Through a pidfd, with the environment read
    again once it is held: a reused pid is never hit. Without pidfds nothing is killed."""
    marks = {os.fsencode(m) for m in marks if isinstance(m, str) and m}
    spare = _family() if marks and namespace() else None
    if spare is None or not hasattr(os, "pidfd_open") or not hasattr(signal, "pidfd_send_signal"):
        return
    for _ in range(20):                 # a killed one's parent may have started another meanwhile
        left = [p for p in map(int, filter(str.isdigit, _names("/proc"))) if p not in spare and _marked(p, marks)]
        if not left:
            return
        for pid in left:
            try:
                fd = os.pidfd_open(pid)
            except OSError:
                continue
            try:
                if _marked(pid, marks):
                    signal.pidfd_send_signal(fd, signal.SIGKILL)
            except OSError:
                pass
            finally:
                os.close(fd)
        time.sleep(0.05)


def in_use(names):
    """Which of these folder names (each has a random part) a running process has in its command line, environment or cwd."""
    left, used = {os.fsencode(n): n for n in names}, set()
    for pid in filter(str.isdigit, _names("/proc") if left else ()):
        text = b""
        for part in ("cmdline", "environ", "cwd"):
            try:
                if part == "cwd":
                    text += os.fsencode(os.readlink(f"/proc/{pid}/cwd"))
                else:
                    with open(f"/proc/{pid}/{part}", "rb") as fh:
                        text += fh.read() + b"\0"
            except OSError:         # it ended, or is another user's
                pass
        used |= {n for b, n in left.items() if b in text}
    return used


def remove(folder, busy=False):
    """Remove an owned folder. The record goes last: what cannot be removed now still has its owner for a later sweep.
    `busy`: only empty it, because a process still uses it and could make it again, then without a record."""
    record = record_of(folder)
    try:
        os.chmod(folder, 0o700)
    except OSError:
        pass
    for name in _names(folder):
        if name != OWNER:
            _clear(os.path.join(folder, name))
    if busy or set(_names(folder)) - {OWNER}:
        return
    _clear(os.path.join(folder, OWNER))
    try:
        os.rmdir(folder)
    except FileNotFoundError:
        pass
    except OSError:                 # a process that outlived the run wrote into it just now
        if record:
            try:
                _write(folder, record)
            except OSError:
                pass


def bases():
    return sorted({os.path.realpath(p) for p in (tempfile.gettempdir(), "/tmp", f"/run/user/{os.getuid()}")})   # the last: private_systemd


def sweep(where=None):
    """Remove the folders of dead owners, and of the kept ones all but the newest `KEPT`. `where`: these folders only.
    What a dead run left running ends first (`end_runs`); a folder that is in use all the same is emptied now and goes with a
    sweep after that process's end."""
    gone, marks = [], set()
    for base in bases() if where is None else where:
        kept = []
        for name in _names(base):
            path = os.path.join(base, name)
            r = record_of(path) if name.startswith(PREFIXES) else None
            if r is None:
                continue
            if isinstance(r.get("kept"), (int, float)):         # its run is over, whoever that was
                kept.append((r["kept"], path))
            elif owner_dead(r):
                gone.append(path)
                marks.add(r.get("run") if isinstance(r.get("run"), str) else "")
        gone += [path for _, path in sorted(kept, reverse=True)[KEPT:]]
    end_runs(marks)
    used = in_use([os.path.basename(p) for p in gone])
    for path in gone:
        remove(path, busy=os.path.basename(path) in used)


def folder(prefix, dir=None):
    """A new folder of this process, removed at its end at the latest (`remove` does it earlier). Its path is `mkdtemp`'s, links
    not resolved: macOS's /private/tmp would make a socket's path longer."""
    if not prefix.startswith(PREFIXES):
        raise ValueError(f"{prefix!r} is not in tmp_owner.PREFIXES: no sweep would find the folder")
    path = tempfile.mkdtemp(prefix=prefix, dir=dir)
    try:
        _write(path, _record())
    except BaseException:
        shutil.rmtree(path, ignore_errors=True)
        raise
    atexit.register(_at_exit, path, os.getpid())
    return path


class TemporaryDirectory(tempfile.TemporaryDirectory):
    """The standard one, with an owner. The default prefix is as long as "tmp"."""

    def __init__(self, prefix="cct"):
        if not prefix.startswith(PREFIXES):
            raise ValueError(f"{prefix!r} is not in tmp_owner.PREFIXES: no sweep would find the folder")
        super().__init__(prefix=prefix)
        _write(self.name, _record())


def _at_exit(path, pid):
    if os.getpid() != pid or not os.path.isdir(path):           # a forked child is not the owner
        return
    if path == RUN and _SESSION and _SESSION[0].testsfailed and _names(os.path.join(path, "p")):
        keep(path)
    else:
        remove(path)
    if path == RUN:
        sweep()                     # what was still in use at the start


def keep(path):
    """Tests failed: their folders (in `p`) stay for whoever looks into it, the rest goes."""
    for name in _names(path):
        if name not in (OWNER, "p"):
            _clear(os.path.join(path, name))
    try:
        _write(path, dict(me(), kept=time.time()))
    except OSError:                 # no room: the folder goes with the next sweep
        pass


def run_folder():
    """This process's run folder; the first call also sweeps."""
    global RUN
    if RUN is None:
        sweep()
        RUN = folder(RUN_PREFIX, dir=os.path.realpath(tempfile.gettempdir()))
    return RUN


class TestFolders:
    """A pytest plugin: a test's `tmp_path` goes once the test is over and none of its reports failed. pytest's own policy
    "failed" looks at the test's body only, so it also removes the folder of a test whose setup or teardown failed."""
    __test__ = False

    def __init__(self):
        self.paths, self.failed = [], False         # of the test that runs now

    def pytest_fixture_post_finalizer(self, fixturedef):
        if fixturedef.argname == "tmp_path" and fixturedef.cached_result and fixturedef.cached_result[0]:
            self.paths.append(str(fixturedef.cached_result[0]))

    def pytest_runtest_logreport(self, report):
        self.failed = self.failed or report.failed
        if report.when == "teardown":               # the last report of a test
            paths, failed = self.paths, self.failed
            self.paths, self.failed = [], False
            for path in () if failed else paths:
                _clear(path)


def own_basetemp(session, factory):
    """pytest makes its folders in `RUN`/p, and `TestFolders` keeps those of failed tests only. A `--basetemp` of the caller
    stays. Set here and not in pyproject.toml: a plugin's repository has settings of its own."""
    _SESSION[:] = [session]
    if factory._given_basetemp is None and factory._basetemp is None:
        factory._given_basetemp = type(session.config.rootpath)(run_folder()) / "p"
    factory._retention_policy = "all"
    plugins = session.config.pluginmanager
    if not plugins.has_plugin("ccbridge-test-folders"):
        plugins.register(TestFolders(), "ccbridge-test-folders")
