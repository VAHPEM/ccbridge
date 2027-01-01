# -*- coding: utf-8 -*-
"""The suite's PostgreSQL (docs/design/STORE.md 6.4): one temporary server per suite run, without Docker while testing. conftest's
fixture `store_db` gives a test a database of its own in it; a test that asks for none costs nothing.

- One per run: the server belongs to the run's outermost pytest / run_parallel.py / run_suite.sh process (`owner`), so test
  processes side by side find the same one (the folder's name holds that pid and its start time; a flock lets one of them start it).
- Gone at the end: this file run as a script is the server's keeper: it starts the server and stops and removes it once the owner is
  gone, however that ended. If the keeper itself is killed the kernel ends the server, and the next run sweeps the folder.
- Programs: PostgreSQL's own from the pinned image, copied once to ~/.cache/ccbridge/pg-<version>/ (`cli_store.install_programs`: Docker, once); the
  client from requirements-store.txt beside it. No server possible: the tests that ask for one fail, they are not skipped.
- Containers (the copy above, store_bench.py's servers) carry our label and their owner's process. A new server or bench first removes
  those whose owner is gone; a bench server also has a watcher (this file as a script) that removes it when the owner dies."""
import contextlib
import fcntl
import glob
import hashlib
import json
import os
import pwd
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import types
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.path.join(pwd.getpwuid(os.getuid()).pw_dir, ".cache", "ccbridge")       # not $HOME: the suite and its tests set another
BASE = "/tmp"                           # not TMPDIR: every test process may have its own, and a socket's path is short
RUNNERS = ("pytest", "py.test", "run_parallel.py", "run_suite.sh")
OURS, OWNER = "ccbridge.test", "ccbridge.owner"        # the labels of a test's or a bench's container
GRACE = 10.0                            # s a watcher goes on removing: a `docker run` under way when the owner died still ends


@contextlib.contextmanager
def flock(path):
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def programs():
    """The folder that holds usr/lib/postgresql/18/bin: `ccbridge store setup` fills it, else the first test does (needs Docker, once)."""
    from ccbridge import cli_store
    d = os.path.join(CACHE, os.path.basename(cli_store.programs_dir()))
    if not os.path.isdir(d):
        os.makedirs(CACHE, exist_ok=True)
        with flock(d + ".lock"):
            with _labelled(cli_store):
                cli_store.install_programs(d)
    return d


def client():
    """The client's folder, installed the first time as `ccbridge store setup` does; put on this process's sys.path."""
    from ccbridge import cli_store, store
    d = os.path.join(CACHE, os.path.basename(store.client_dir()))
    if not os.path.isdir(d):
        os.makedirs(CACHE, exist_ok=True)
        with flock(d + ".lock"):
            cli_store.install_client(d)
    if d not in sys.path:
        sys.path.append(d)
    return d


# --- processes ---------------------------------------------------------------------------------------------------------
def _stat(pid):
    """(parent, start time in ticks) of a live process, else None."""
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as fh:
            f = fh.read().rpartition(")")[2].split()
    except OSError:
        return None
    return None if f[0] in "ZX" else (int(f[1]), int(f[19]))


def _runs_tests(pid):
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as fh:
            argv = [a.decode(errors="replace") for a in fh.read().split(b"\0")[:8]]
    except OSError:
        return False
    return any(os.path.basename(a) in RUNNERS and " " not in a for a in argv)


def owner():
    """(pid, start) of the outermost process of this run of the suite: this one, or an ancestor that runs tests."""
    pid = best = os.getpid()
    while pid > 1:
        if _runs_tests(pid):
            best = pid
        st = _stat(pid)
        pid = st[0] if st else 0
    return best, _stat(best)[1]


def alive(own):
    st = _stat(own[0])
    return st is not None and st[1] == own[1]


# --- containers --------------------------------------------------------------------------------------------------------
def _start_of(pid):
    """When process `pid` started, as text; "" when it is gone, None when that cannot be told."""
    if os.path.exists("/proc/self/stat"):
        try:
            with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as fh:
                f = fh.read().rpartition(")")[2].split()
            return "" if f[0] in "ZX" else f[19]
        except (FileNotFoundError, ProcessLookupError):
            return ""
        except (OSError, IndexError):
            return None
    try:                                                # no /proc
        r = subprocess.run(["ps", "-o", "stat=,lstart=", "-p", str(pid)], env=dict(os.environ, LC_ALL="C", TZ="UTC0"),
                           capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode:
        return "" if r.returncode == 1 and not (r.stdout.strip() or r.stderr.strip()) else None
    state, _, start = r.stdout.strip().partition(" ")
    return "" if state.startswith("Z") else start.strip() or None


def _pids():
    """The pid namespace: a pid of another one says nothing here."""
    try:
        return os.readlink("/proc/self/ns/pid")
    except OSError:
        return ""


def owner_label():
    """This process as `uid|pid namespace|pid|start`."""
    return f"{os.getuid()}|{_pids()}|{os.getpid()}|{_start_of(os.getpid()) or ''}"


def labels():
    """The `docker run` arguments of a container of this process."""
    return ["--label", OURS + "=1", "--label", f"{OWNER}={owner_label()}"]


def owner_gone(label):
    """True only when it is certain that the process of an `owner_label` is gone."""
    f = label.split("|")
    if len(f) != 4 or f[0] != str(os.getuid()) or f[1] != _pids() or not f[2].isdigit() or not int(f[2]) or not f[3]:
        return False
    now = _start_of(int(f[2]))
    return now is not None and now != f[3]


def _docker(*args):
    try:
        return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):        # no Docker, or it does not answer
        return None


def sweep_containers():
    """Remove the containers with our label whose owner is gone; no other one. -> the ids removed."""
    r = _docker("ps", "-a", "--no-trunc", "--filter", f"label={OURS}=1", "--format",
                '{{.ID}}\t{{.Label "%s"}}\t{{.Label "%s"}}' % (OURS, OWNER))
    gone = []
    for line in r.stdout.splitlines() if r and not r.returncode else []:
        f = line.split("\t")
        if len(f) == 3 and f[1] == "1" and owner_gone(f[2]):
            rm = _docker("rm", "-f", "-v", f[0])
            if rm and not rm.returncode:
                gone.append(f[0])
    return gone


def watch_container(name):
    """A detached process that removes container `name` once this process is gone. Kill it when the container is removed."""
    keep_env = ("PATH", "HOME", "LANG", "XDG_RUNTIME_DIR", "DOCKER_HOST", "DOCKER_CONFIG", "DOCKER_CONTEXT", "DOCKER_CERT_PATH",
                "DOCKER_TLS_VERIFY")            # not the run's mark: what stops a job or a suite must not stop this one
    return subprocess.Popen([sys.executable, os.path.abspath(__file__), "watch", name, owner_label(), str(GRACE)],
                            env={k: os.environ[k] for k in keep_env if k in os.environ}, cwd="/", stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def _watch(name, own, grace):
    if not own.rpartition("|")[2]:                      # no start time: it could never be told gone
        return
    while not owner_gone(own):
        time.sleep(0.5)
    end = time.monotonic() + grace
    while True:
        _docker("rm", "-f", "-v", name)
        if time.monotonic() >= end:
            return
        time.sleep(1)


@contextlib.contextmanager
def _labelled(cli_store):
    """`cli_store.install_programs`'s container gets our labels; its `--rm` ends it by itself."""
    def run(argv, *a, **kw):
        if argv[:2] == ["docker", "run"]:
            argv = argv[:2] + labels() + argv[2:]
        return subprocess.run(argv, *a, **kw)
    with mock.patch.object(cli_store, "subprocess", types.SimpleNamespace(**dict(vars(subprocess), run=run))):
        yield


# --- the server --------------------------------------------------------------------------------------------------------
def sweep():
    """Remove the folders whose run and keeper are both gone."""
    for d in glob.glob(f"{BASE}/ccb-pg-{os.getuid()}-*-*"):
        pid, start = d.rsplit("-", 2)[1:]
        with contextlib.suppress(OSError):      # another process may remove the folder at any moment
            if alive((int(pid), int(start))) or os.lstat(d).st_uid != os.getuid():
                continue
            fd = os.open(os.path.join(d, "keeper.lock"), os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                shutil.rmtree(d, ignore_errors=True)
            finally:
                os.close(fd)


def server(own=None, real_rules=False, private=False):
    """The run's server, started when there is none: {"run", "passwords", "dir", "keeper", "server", "private"}; its database `factory` is migrated
    and is the template of the tests' databases. `private`: a second server for one test (`private_server`), `real_rules`: such a one with
    deploy/postgres/pg_hba.conf as it is. It ends by the file `stop` in its folder, or with this process."""
    private = private or real_rules
    own = own or ((os.getpid(), _stat(os.getpid())[1]) if private else owner())
    d = f"{BASE}/ccb-pg-{os.getuid()}-{own[0]}-{own[1]}" if not private else tempfile.mkdtemp(prefix="ccb-pgr-", dir=BASE)
    if not os.path.isdir(d):
        sweep()
        sweep_containers()
    with contextlib.suppress(FileExistsError):
        os.mkdir(d, 0o700)
    st = os.lstat(d)
    assert st.st_uid == os.getuid() and not st.st_mode & 0o077, d + " is not ours"
    client()
    ready = os.path.join(d, "ready.json")
    with flock(os.path.join(d, "start.lock")):
        if not os.path.exists(ready):
            try:
                _start(d, own, real_rules)
                _template(d)
            except BaseException:
                if private:                             # nobody else could end it
                    with contextlib.suppress(OSError):  # its keeper took the folder away
                        open(os.path.join(d, "stop"), "w").close()
                raise
            os.rename(os.path.join(d, "up.json"), ready)
    with open(ready, encoding="utf-8") as fh:
        return dict(json.load(fh), private=private)


@contextlib.contextmanager
def private_server():
    """A server of this test's own, for a test that does something to a whole server (stops its processes, changes its settings or roles): the
    run's one is everybody's. Gone when the block ends, however it ends. `Database(home, up=...)` makes a database in it."""
    up = server(private=True)
    try:
        yield up
    finally:
        with contextlib.suppress(FileNotFoundError):
            open(os.path.join(up["dir"], "stop"), "w").close()
        end = time.monotonic() + 30
        while os.path.exists(up["dir"]) or _stat(up["server"]):
            if time.monotonic() > end:
                raise RuntimeError(f"the test's own PostgreSQL does not end: {up['dir']}")
            time.sleep(0.02)


def _start(d, own, real_rules):
    with contextlib.suppress(FileNotFoundError):
        os.unlink(os.path.join(d, "up.json"))
    env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG") if k in os.environ}       # not the run's mark: `leftovers` waits for no keeper
    env["PYTHONPATH"] = ROOT
    log = os.path.join(d, "keeper.log")
    with open(log, "ab") as out:
        p = subprocess.Popen([sys.executable, os.path.abspath(__file__), d, str(own[0]), str(own[1]), programs(),
                              "real" if real_rules else "suite"], env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                             start_new_session=True)
    end = time.monotonic() + 60
    while not os.path.exists(os.path.join(d, "up.json")):
        if p.poll() is not None or time.monotonic() > end:
            with open(log, encoding="utf-8", errors="replace") as fh:
                raise RuntimeError("the suite's PostgreSQL did not start:\n" + fh.read()[-3000:])
        time.sleep(0.02)
    p.returncode = 0                    # it outlives this process: no "still running" warning from Popen


def make_home(home, up, db):
    """A ccbridge home whose store is database `db` of the server `up`."""
    s = os.path.join(home, "store")
    os.makedirs(s, mode=0o700, exist_ok=True)
    for role, pw in up["passwords"].items():
        fd = os.open(os.path.join(s, role + ".pass"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(pw + "\n")
    with open(os.path.join(s, "server.json"), "w", encoding="utf-8") as fh:
        json.dump({"home": str(home), "stack": up["dir"], "run": up["run"], "db": db}, fh)


def _template(d):
    from ccbridge import orch_base, store_migrate
    with open(os.path.join(d, "up.json"), encoding="utf-8") as fh:
        up = json.load(fh)
    home = os.path.join(d, "home")
    make_home(home, up, "factory")
    # the suite may run below a job's runner: this is its own server, not the store
    with mock.patch.dict(os.environ, CCBRIDGE_HOME=home), mock.patch.object(orch_base, "refuse_inside_worker"):
        store_migrate.migrate()


NEWEST = ("test_store_door", "test_store_person", "test_store_migrate", "test_pgstore_cli", "test_approvals", "test_people_sums")      # the door needs version 5, approvals 6, the sums 7; the others say what the newest is, and make old ones


def migrated(home, version):
    """The empty store of `home` is brought to `version` only, as an older ccbridge left it."""
    from ccbridge import orch_base, store, store_migrate, store_schema
    with mock.patch.dict(os.environ, CCBRIDGE_HOME=str(home)), mock.patch.object(orch_base, "refuse_inside_worker"), \
            mock.patch.object(store_schema, "MIGRATIONS", store_schema.MIGRATIONS[:version]), \
            mock.patch.object(store_schema, "LATEST", version), mock.patch.object(store, "LATEST", version), mock.patch.object(store, "OLDEST", min(version, store.OLDEST)):
        store_migrate.migrate()


class Database:
    """A test's own database, a copy of the migrated template, and the home that leads to it. `version`: a store that is still at that one;
    `STORE_TESTS_VERSION=4` makes every one so (docs/design/STORE.md 2.3: the code of a new version runs on the old one too), but not in the
    files `NEWEST`."""

    def __init__(self, home, empty=False, up=None, version=None):
        if not empty and version is None and os.environ.get("STORE_TESTS_DOOR") != "1" and not os.path.basename(os.environ.get("PYTEST_CURRENT_TEST", "").partition("::")[0]).startswith(NEWEST):
            version = int(os.environ.get("STORE_TESTS_VERSION") or 0)
        if os.environ.get("STORE_TESTS_DOOR") == "1":
            import door_case
            door_case.has_database()
        self.up, self.home = up or server(), str(home)
        self.name = "t_" + hashlib.sha256(self.home.encode()).hexdigest()[:20]
        self.admin(f"CREATE DATABASE {self.name} OWNER factory_owner" + ("" if empty or version else " TEMPLATE factory"), db="postgres")
        make_home(self.home, self.up, self.name)
        if version:
            migrated(self.home, version)

    def admin(self, sql, args=None, db=None):
        """SQL as the superuser, each call its own transaction (only the suite's rules allow that)."""
        import psycopg2
        c = psycopg2.connect(host=self.up["run"], user="postgres", dbname=db or self.name)
        try:
            c.autocommit = True
            k = c.cursor()
            k.execute(sql, args)
            return k.fetchall() if k.description else k.rowcount
        finally:
            c.close()

    def env(self, **more):
        """The environment of a child process that uses this database."""
        path = os.pathsep.join([ROOT, client()])
        return dict(os.environ, CCBRIDGE_HOME=self.home, PYTHONPATH=path, **more)

    def drop(self):
        self.admin(f"DROP DATABASE IF EXISTS {self.name} WITH (FORCE)", db="postgres")


# --- the keeper (this file as a script) --------------------------------------------------------------------------------
def _die_with_parent():
    import ctypes
    ctypes.CDLL(None).prctl(1, signal.SIGINT)           # PR_SET_PDEATHSIG: a killed keeper takes its server along


def keep(d, own, root, rules):
    from ccbridge import store_migrate, store_schema
    lock = os.open(os.path.join(d, "keeper.lock"), os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(lock, fcntl.LOCK_EX)
    pgbin = os.path.join(root, "usr", "lib", "postgresql", "18", "bin")
    libs = ":".join(sorted({os.path.dirname(p) for p in glob.glob(os.path.join(root, "**", "*-linux-gnu*", "*.so*"), recursive=True)}))
    env = dict(os.environ, LD_LIBRARY_PATH=libs)
    data, run, hba = (os.path.join(d, x) for x in ("data", "run", "pg_hba.conf"))
    shutil.rmtree(data, ignore_errors=True)
    os.makedirs(run, mode=0o700, exist_ok=True)
    subprocess.run([os.path.join(pgbin, "initdb"), "-D", data, "-U", "postgres", "-A", "trust", "-E", "UTF8", "--no-sync",
                    "--locale-provider=builtin", "--locale=C.UTF-8"], env=env, check=True, stdout=subprocess.DEVNULL)
    with open(hba, "w", encoding="utf-8") as fh:
        fh.write("local all postgres trust\n")
    conf = os.path.join(ROOT, "deploy", "postgres", "postgresql.conf")
    fast = {"hba_file": hba, "unix_socket_directories": run, "fsync": "off", "synchronous_commit": "off", "full_page_writes": "off",
            "shared_buffers": "128MB", "summarize_wal": "off", "max_wal_size": "4GB"}
    pg = subprocess.Popen([os.path.join(pgbin, "postgres"), "-D", data, "-c", "config_file=" + conf]
                          + [x for k, v in fast.items() for x in ("-c", f"{k}={v}")], env=env, preexec_fn=_die_with_parent)
    try:
        passwords = {r: secrets.token_hex(16) for r in store_schema.LOGINS}
        psql = [os.path.join(pgbin, "psql"), "-X", "-q", "-v", "ON_ERROR_STOP=1", "-h", run, "-U", "postgres"]
        while subprocess.run(psql + ["-c", "SELECT 1"], env=env, capture_output=True).returncode:
            if pg.poll() is not None or not alive(own):
                raise SystemExit("the server did not start")
            time.sleep(0.02)
        subprocess.run(psql, input=store_migrate.roles_sql(passwords), text=True, env=env, check=True, stdout=subprocess.DEVNULL)
        with open(os.path.join(ROOT, "deploy", "postgres", "pg_hba.conf"), encoding="utf-8") as fh:
            text = fh.read()
        if rules == "suite":                            # the tests' databases have names of their own, and a superuser makes them
            text = "local all postgres trust\nlocal all factory,factory_read,dbadmin scram-sha-256\n" + text
        with open(hba, "w", encoding="utf-8") as fh:
            fh.write(text)
        pg.send_signal(signal.SIGHUP)
        if rules != "suite":                            # until the superuser is locked out
            while not subprocess.run(psql + ["-c", "SELECT 1"], env=env, capture_output=True).returncode:
                time.sleep(0.02)
        up = os.path.join(d, "up.json")
        with open(up + ".new", "w", encoding="utf-8") as fh:
            json.dump({"run": run, "dir": d, "passwords": passwords, "keeper": os.getpid(), "server": pg.pid}, fh)
        os.rename(up + ".new", up)
        while alive(own) and pg.poll() is None and not os.path.exists(os.path.join(d, "stop")):
            time.sleep(0.2)
    finally:
        if pg.poll() is None:
            pg.send_signal(signal.SIGQUIT)              # nothing in it has to survive
            pg.send_signal(signal.SIGCONT)              # a test that stopped it (SIGSTOP) may have died before it let it go on
            pg.wait()
        shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    if sys.argv[1] == "watch":
        _watch(sys.argv[2], sys.argv[3], float(sys.argv[4]))
        sys.exit()
    keep(sys.argv[1], (int(sys.argv[2]), int(sys.argv[3])), sys.argv[4], sys.argv[5])
