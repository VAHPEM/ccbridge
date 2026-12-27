#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Measures PostgreSQL as ccbridge's store, against the limits of docs/design/STORE.md ("Engine").

    python3 tests/tools/store_bench.py [--quick] [--server docker|local] [--part NAME ...] [--dir DIR] [--json FILE]

Parts: load (16 writers, 2 readers, forced checkpoints, 60 s), call (what the store adds to one `ccbridge` call), clients
(200 `kill -9` of writers), server (5 `kill -9` of the server under load, with a spool), isolation (who can reach what,
also from an OS sandbox), testdb (what a test's own database costs a suite). load and call run alone, the others side by side, each on a
server of its own. Exit 0: every part passes; 1: one does not; 2: cannot run here. `--quick`: a check of this script
(everything smaller and at once, under 20 s), not a measurement to decide on.

The schema, roles, access rules (pg_hba) and server settings are the document's own blocks, the box is ccbridge/box.py. Servers are temporary: a container
(`docker`, the design's image, no network) or a plain cluster (`local`: CCBRIDGE_PG_BIN, /usr/lib/postgresql/18/bin or what `ccbridge store setup` keeps);
default docker when it answers; a killed run's containers go (tests/store_cluster.py).
Everything lies in a new folder under DIR (default /var/tmp: /tmp is often memory, where an
fsync costs nothing) and is removed at the end. Without psycopg2 the script starts itself again under `uv run --with`."""
import argparse
import concurrent.futures
import glob
import hashlib
import hmac
import json
import os
import platform
import pwd
import random
import re
import secrets
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from unittest import mock

try:
    import psycopg2
except ImportError:
    psycopg2 = None

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DOC = os.path.join(ROOT, "docs", "design", "STORE.md")
sys.path.append(os.path.join(ROOT, "tests"))
import store_cluster  # noqa: E402  (the labels and clean-up of a test's containers)
IMAGE, CLIENT = "postgres:18.7-trixie", "psycopg2-binary==2.9.13"
LIMITS = {"p99_ms": 50.0, "errors": 0, "call_ms": 40.0, "lost": 0, "suite_pct": 10.0}
FULL = {"writers": 16, "readers": 2, "seconds": 60.0, "kills": 200, "server_kills": 5, "calls": 40, "databases": 100}
QUICK = {"writers": 4, "readers": 1, "seconds": 2.0, "kills": 12, "server_kills": 1, "calls": 5, "databases": 10}
PARTS = ("load", "call", "clients", "server", "isolation", "testdb")
ROLES = ("factory", "factory_read", "dbadmin", "barman")
SUITE = (5000, 1101.0)         # tests, seconds (merge batch b2, 24 Dec 2026): were every test to make a database
START_S = 300                  # a server's start ends the wait, and so does its death: this only ends a hang
IN_USE = b"is still in use"     # PostgreSQL's word when processes of the killed server have not ended yet
TASKS = 64                     # rows the writers update


class CannotRun(Exception):
    pass


def block(kind):
    """The document's ```<kind> block."""
    with open(DOC, encoding="utf-8") as fh:
        m = re.search(r"^```" + re.escape(kind) + r"\n(.*?)^```", fh.read(), re.S | re.M)
    if not m:
        raise CannotRun(f"{DOC} has no ```{kind} block")
    return m.group(1)


def settings():
    return dict(re.match(r"(\w+)\s*=\s*'?([^'#]*?)'?\s*(#.*)?$", ln).group(1, 2) for ln in block("conf").splitlines() if ln.strip())


# --- a temporary server ------------------------------------------------------------------------------------------------
def local_bin():
    kept = os.path.join(pwd.getpwuid(os.getuid()).pw_dir, ".cache", "ccbridge", "pg-18*", "usr", "lib", "postgresql", "18", "bin")     # `store setup`
    for d in [os.environ.get("CCBRIDGE_PG_BIN") or ""] + sorted(glob.glob("/usr/lib/postgresql/18*/bin")) + sorted(glob.glob(kept)):
        if d and os.path.exists(os.path.join(d, "initdb")):
            return d
    return ""


def docker_ok():
    if not shutil.which("docker"):
        return False
    try:
        return subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True, timeout=10).returncode == 0
    except subprocess.TimeoutExpired:
        return False


class NotYet(Exception):
    """The server is still starting."""


def no_answer():
    """What a look at a server that is not ready raises; psycopg2 may be missing here."""
    return (NotYet, psycopg2.OperationalError) if psycopg2 else (NotYet,)


class Server:
    """One temporary PostgreSQL in `d`, with the document's roles, rules and (unless `fast`) settings."""

    def __init__(self, d, kind, fast=False, restarts=False):
        self.d, self.kind, self.proc, self.watcher, self.restarts = d, kind, None, None, restarts
        self.run, self.data = os.path.join(d, "run"), os.path.join(d, "data")
        self.name = "ccb-bench-" + os.path.basename(d) + "-" + secrets.token_hex(3)
        self.pw = {r: secrets.token_hex(16) for r in ROLES}
        for p in (self.run, self.data):
            os.makedirs(p)
        conf = settings()
        if fast:                                              # a suite's cluster: nothing has to survive
            conf.update(fsync="off", synchronous_commit="off", full_page_writes="off", shared_buffers="128MB")
        self.args = [x for k, v in conf.items() for x in ("-c", f"{k}={v}")]
        self.pgdata = self.data if kind == "local" else os.path.join(self.data, "18", "docker")
        try:
            self._create()
            self._setup()
        except BaseException:
            self.remove()
            raise

    def _env(self):
        own = platform.machine() + "-linux-gnu"               # beside the programs: a package's folder, or `store setup`'s
        for up, sub in ((3, own), (5, os.path.join("lib", own))):
            lib = os.path.normpath(os.path.join(local_bin(), *[".."] * up, sub))
            if os.path.exists(os.path.join(lib, "libpq.so.5")):
                return dict(os.environ, LD_LIBRARY_PATH=lib)
        return dict(os.environ)

    def _create(self):
        if self.kind == "local":
            subprocess.run([os.path.join(local_bin(), "initdb"), "-D", self.data, "-U", "postgres", "-A", "trust", "-E", "UTF8",
                            "--locale=C.UTF-8", "--no-sync"], env=self._env(), check=True, capture_output=True)
            self._spawn()
        else:
            store_cluster.sweep_containers()
            self.watcher = store_cluster.watch_container(self.name)
            once = [] if self.restarts else ["--rm"]          # `kill9` and `again` need the stopped container
            subprocess.run(["docker", "run", "-d", *once, *store_cluster.labels(), "--name", self.name,
                            "--user", f"{os.getuid()}:{os.getgid()}", "--network", "none",
                            "--log-driver", "json-file",      # `wait` reads the log; journald drops lines when it is busy
                            "--shm-size", "256m", "-e", "POSTGRES_HOST_AUTH_METHOD=trust", "-v", self.data + ":/var/lib/postgresql",
                            "-v", self.run + ":/var/run/postgresql", IMAGE] + self.args, check=True, capture_output=True)
        self.wait("postgres", first=True)

    def _spawn(self):
        with open(os.path.join(self.d, "server.log"), "ab") as log:
            self.proc = subprocess.Popen([os.path.join(local_bin(), "postgres"), "-D", self.data, "-k", self.run] + self.args,
                                         env=self._env(), stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True)

    def wait(self, role, first=False):
        """Until the server takes a login (the image's first start runs a temporary server before the real one)."""
        if len(os.fsencode(self.run + "/.s.PGSQL.5432")) > 107:      # no wait would help
            raise CannotRun(f"the folder's path is too long for a socket: {self.d}")
        end, look, why = time.monotonic() + START_S, time.monotonic() + 1, ""
        while time.monotonic() < end:
            try:
                if first and self.kind == "docker" and b"init process complete" not in subprocess.run(
                        ["docker", "logs", self.name], capture_output=True).stdout:
                    raise NotYet("still initialising")
                self.connect(role, "postgres" if role == "postgres" else "factory").close()
                return
            except no_answer() as e:
                why = str(e).strip()
                time.sleep(0.05)
            if time.monotonic() > look:
                if self.gone():
                    break
                look = time.monotonic() + 1
        raise CannotRun(f"the temporary server did not start: {self.d}: {why[-200:]}")

    def gone(self):
        """Has the server ended? No answer from Docker is no yes."""
        if self.kind == "local":
            return self.proc.poll() is not None
        r = subprocess.run(["docker", "inspect", "-f", "{{.State.Status}}", self.name], capture_output=True, text=True)
        return r.stdout.strip() in ("exited", "dead") or "no such" in r.stderr.lower()

    def _hba(self, text):
        with open(os.path.join(self.pgdata, "pg_hba.conf"), "w", encoding="utf-8") as fh:
            fh.write(text)

    def _setup(self):
        c = self.connect("postgres", "postgres")
        c.autocommit = True
        k = c.cursor()
        for stmt in block("sql roles").split(";\n"):
            if stmt.strip():
                k.execute(stmt, self.pw)
        load_schema(self)
        self._hba(block("hba"))
        k.execute("SELECT pg_reload_conf()")
        c.close()
        self.wait_rules()

    def wait_rules(self):
        for _ in range(100):                                 # a reload is a signal: wait until the new rules bite
            try:
                self.connect("postgres", "postgres").close()
            except no_answer():
                return
            time.sleep(0.02)
        raise CannotRun("the access rules did not take effect")

    def dsn(self, role, db="factory", pw=None):
        return {"host": self.run, "user": role, "dbname": db, "password": pw or self.pw.get(role, "x"), "connect_timeout": 5}

    def connect(self, role="factory", db="factory", pw=None):
        if psycopg2 is None:
            raise CannotRun("no psycopg2 for this Python")
        return psycopg2.connect(**self.dsn(role, db, pw))

    def kill9(self):
        if self.kind == "local":
            os.kill(self.proc.pid, signal.SIGKILL)
            self.proc.wait()
        else:
            subprocess.run(["docker", "kill", "-s", "KILL", self.name], check=True, capture_output=True)

    def again(self):
        if self.kind == "docker":
            subprocess.run(["docker", "start", self.name], check=True, capture_output=True)
            return self.wait("factory")
        log, end = os.path.join(self.d, "server.log"), time.monotonic() + START_S
        while True:
            said = os.path.getsize(log)
            self._spawn()
            try:
                return self.wait("factory")
            except CannotRun:           # the killed server's processes notice its end by themselves; until then a new one refuses to start
                with open(log, "rb") as fh:
                    fh.seek(said)
                    if IN_USE not in fh.read() or time.monotonic() > end:
                        raise

    def memory_mb(self):
        if self.kind == "docker":
            out = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{.MemUsage}}", self.name], capture_output=True, text=True)
            return out.stdout.split("/")[0].strip()
        total = 0
        for p in [self.proc.pid] + children(self.proc.pid):
            try:
                with open(f"/proc/{p}/smaps_rollup", encoding="ascii") as fh:
                    total += int(re.search(r"^Pss:\s+(\d+)", fh.read(), re.M).group(1))
            except (FileNotFoundError, ProcessLookupError, AttributeError):
                continue                                      # a backend that just ended
        return f"{total / 1024:.1f}MiB (Pss)"

    def verify(self):
        """[] when every index fits its table (amcheck; page checksums are on, a bad page raises)."""
        self._hba("local all all trust\n")
        os.kill(self.proc.pid, signal.SIGHUP) if self.kind == "local" else subprocess.run(
            ["docker", "kill", "-s", "HUP", self.name], check=True, capture_output=True)
        self.wait("postgres")
        c, bad = self.connect("postgres", "factory"), []
        c.autocommit = True
        k = c.cursor()
        k.execute("CREATE EXTENSION IF NOT EXISTS amcheck")
        k.execute("SELECT i.indexrelid::regclass::text FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid JOIN pg_am a ON "
                  "a.oid = c.relam WHERE a.amname = 'btree' AND c.relnamespace = 'public'::regnamespace")
        for (name,) in k.fetchall():
            try:
                k.execute("SELECT bt_index_check(%s::regclass, true)", (name,))
            except psycopg2.Error as e:
                bad.append(f"{name}: {e}")
        c.close()
        return bad

    def remove(self):
        if self.kind == "docker":
            rm = subprocess.run(["docker", "rm", "-f", self.name], capture_output=True)
            watcher = getattr(self, "watcher", None)
            if watcher and not rm.returncode:                  # else it removes the container once this process is gone
                watcher.kill()
                watcher.wait()
        elif self.proc and self.proc.poll() is None:
            self.proc.send_signal(signal.SIGQUIT)
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        shutil.rmtree(self.d, ignore_errors=True)


def children(pid):
    with open(f"/proc/{pid}/task/{pid}/children", encoding="ascii") as fh:
        return [int(x) for x in fh.read().split()]


def load_schema(server, db="factory"):
    c = server.connect("postgres", db)
    k = c.cursor()
    k.execute("SET ROLE factory_owner")
    k.execute(block("sql"))
    k.execute(block("sql v2"))
    k.execute(block("sql v3"))
    k.execute(block("sql v4"))
    c.commit()
    c.close()


# --- one process of a part (`--role`) ----------------------------------------------------------------------------------
EVENT = ("INSERT INTO events (kind, from_role, to_role, actor, trust, task_id, text, ref) VALUES "
         "('handover', 'orchestrator', 'builder', %s, 'ccbridge', %s, %s, %s) ON CONFLICT (ref) DO NOTHING")


def write_one(c, who, n):
    """One state change as the design writes it: compare-and-set of a row and its event, one transaction."""
    k, tid, ref = c.cursor(), f"t{(hash(who) + n) % TASKS}", f"{who}:{n}"
    while True:
        k.execute("SELECT version FROM tasks WHERE id = %s", (tid,))
        v = k.fetchone()[0]
        k.execute("UPDATE tasks SET version = version + 1, updated = now(), doc = doc || jsonb_build_object('by', %s) "
                  "WHERE id = %s AND version = %s", (ref, tid, v))
        if k.rowcount == 1:
            break
        c.rollback()                                          # someone else was first: read again
    k.execute(EVENT, (who, tid, "x" * 120, ref))
    c.commit()


def role(a):
    """Runs one worker process: prints `ready`, waits for a line, then works; its result is one JSON line."""
    c = psycopg2.connect(**json.loads(os.environ["CCB_BENCH_DSN"]))
    if a.role == "victim":
        n = 0
        while True:
            write_one(c, a.who, n)
            os.write(1, f"{n}\n".encode())                    # acknowledged: from here on the row may not be lost
            n += 1
    print("ready", flush=True)
    sys.stdin.readline()
    end, lat, errors, n = time.monotonic() + a.seconds, [], [], 0
    if a.role == "checkpoint":
        c.autocommit = True
    while time.monotonic() < end:
        t = time.perf_counter()
        try:
            if a.role == "writer":
                write_one(c, a.who, n)
            elif a.role == "reader":
                k = c.cursor()
                k.execute("SELECT id, kind, text FROM events WHERE kind <> 'usage' ORDER BY id DESC LIMIT 100")
                k.fetchall()
                k.execute("SELECT id, state, doc FROM tasks ORDER BY updated DESC LIMIT 50")
                k.fetchall()
                c.commit()
            else:
                c.cursor().execute("CHECKPOINT")
            n += 1
            lat.append((time.perf_counter() - t) * 1e3)
        except psycopg2.Error as e:
            errors.append(type(e).__name__ + ": " + str(e).strip()[:120])
            if c.closed:
                break
            c.rollback()
        if a.role != "writer":
            time.sleep(0.02 if a.role == "reader" else 5)
    print(json.dumps({"done": n, "lat": lat, "errors": errors}), flush=True)


def me(what, who="", seconds=0.0):
    return [sys.executable, os.path.abspath(__file__), "--role", what, "--who", who, "--seconds", str(seconds)]


def child(server, what, who="", seconds=0.0, login="factory", db="factory", **kw):
    env = dict(os.environ, CCB_BENCH_DSN=json.dumps(server.dsn(login, db)), PYTHONHASHSEED="0")
    return subprocess.Popen(me(what, who, seconds), env=env, stdout=subprocess.PIPE, text=True, **kw)


def pct(v, q):
    v = sorted(v)
    return round(v[min(len(v) - 1, int(q * len(v)))], 2) if v else None


def seed(server):
    c = server.connect()
    c.cursor().execute("INSERT INTO tasks (id, kind, title, state, doc, created, updated) SELECT 't' || g, 'task', 'a task', 'running', "
                       "jsonb_build_object('pad', repeat('x', 1500)), now(), now() FROM generate_series(0, %s) g", (TASKS - 1,))
    c.commit()
    c.close()


def refs(server):
    c = server.connect()
    k = c.cursor()
    k.execute("SELECT ref FROM events")
    out = [r[0] for r in k.fetchall()]
    c.close()
    return out


# --- the parts ---------------------------------------------------------------------------------------------------------
def part_load(server, size, rnd):
    seed(server)
    idle = server.memory_mb()
    ps = [("writer", child(server, "writer", f"w{i}", size["seconds"], stdin=subprocess.PIPE)) for i in range(size["writers"])]
    ps += [("reader", child(server, "reader", f"r{i}", size["seconds"], stdin=subprocess.PIPE)) for i in range(size["readers"])]
    ps += [("checkpoint", child(server, "checkpoint", "c", size["seconds"], "barman", "postgres", stdin=subprocess.PIPE))]
    out = {}
    try:
        for _, p in ps:
            p.stdout.readline()
        for _, p in ps:
            p.stdin.write("go\n")
            p.stdin.flush()
        for r, p in ps:
            text = p.communicate(timeout=size["seconds"] + 60)[0]
            out.setdefault(r, []).append(json.loads(text) if p.returncode == 0 else
                                         {"done": 0, "lat": [], "errors": [f"{r} ended with {p.returncode}"]})
    finally:
        for _, p in ps:
            if p.poll() is None:
                p.kill()
            p.wait()
    lat = [x for w in out["writer"] for x in w["lat"]]
    errs = [e for rows in out.values() for w in rows for e in w["errors"]]
    done, rows = sum(w["done"] for w in out["writer"]), refs(server)
    r = {"writes": done, "writes_per_s": round(done / size["seconds"]), "p50_ms": pct(lat, .5), "p99_ms": pct(lat, .99),
         "max_ms": pct(lat, 1), "read_p99_ms": pct([x for w in out["reader"] for x in w["lat"]], .99), "errors": len(errs),
         "error_kinds": sorted(set(errs))[:5], "checkpoints": sum(w["done"] for w in out["checkpoint"]),
         "rows_equal_acknowledged": len(rows) == done, "idle_memory": idle, "index_faults": server.verify()}
    r["fails"] = [w for w, bad in (("p99", r["p99_ms"] is None or r["p99_ms"] >= LIMITS["p99_ms"]), ("errors", errs),
                                   ("rows", not r["rows_equal_acknowledged"]), ("indexes", r["index_faults"])) if bad]
    return r


CALL = ("import ccbridge.cli\nimport json, os, psycopg2\nc = psycopg2.connect(**json.loads(os.environ['CCB_BENCH_DSN']))\n"
        "k = c.cursor()\nk.execute('SELECT max(version) FROM migrations')\nk.fetchone()\n")
CALL_WRITE = CALL + ("k.execute(\"INSERT INTO events (kind, from_role, actor, trust, text) VALUES ('state', 'ccbridge', 'bench', "
                     "'ccbridge', 'one call')\")\nc.commit()\n")


def part_call(server, size, rnd):
    env = dict(os.environ, CCB_BENCH_DSN=json.dumps(server.dsn("factory")), PYTHONDONTWRITEBYTECODE="1",
               PYTHONPATH=os.pathsep.join([ROOT] + [p for p in sys.path if p and os.path.isdir(p) and "site-packages" in p]))
    codes, took = {"plain": "import ccbridge.cli", "read": CALL, "write": CALL_WRITE}, {"plain": [], "read": [], "write": []}
    for i in range(size["calls"] + 1):                        # taken in turn: a load on the machine hits all alike
        for name, code in codes.items():
            t = time.perf_counter()
            subprocess.run([sys.executable, "-c", code], env=env, check=True, cwd=server.d)
            if i:
                took[name].append((time.perf_counter() - t) * 1e3)
    med = {n: statistics.median(v) for n, v in took.items()}
    r = {"plain_ms": round(med["plain"], 1), "read_adds_ms": round(med["read"] - med["plain"], 1),
         "write_adds_ms": round(med["write"] - med["plain"], 1)}
    r["fails"] = ["call"] if r["write_adds_ms"] > LIMITS["call_ms"] else []
    return r


def part_clients(server, size, rnd):
    """`kill -9` of writers at random moments, 16 at a time, so that most die while others write."""
    seed(server)
    acked, n = [], 0
    while n < size["kills"]:
        group = [(f"k{i}", child(server, "victim", f"k{i}")) for i in range(n, min(n + 16, size["kills"]))]
        n += len(group)
        firsts = [p.stdout.readline() for _, p in group]
        for _, p in group:
            time.sleep(rnd.uniform(0, 0.02))
            p.send_signal(signal.SIGKILL)
        for (who, p), first in zip(group, firsts):
            acked += [f"{who}:{x}" for x in (first + p.communicate()[0]).split("\n")[:-1] if x]
    c = server.connect()
    c.autocommit = True
    k, end = c.cursor(), time.monotonic() + 10
    while time.monotonic() < end:                             # a dead client's last COMMIT may still be on its way
        k.execute("SELECT count(*) FROM pg_stat_activity WHERE usename = 'factory' AND pid <> pg_backend_pid()")
        if not k.fetchone()[0]:
            break
        time.sleep(0.02)
    k.execute("SELECT sum(version - 1) FROM tasks")
    updates = int(k.fetchone()[0])
    c.close()
    rows = set(refs(server))
    r = {"kills": n, "acknowledged": len(acked), "rows": len(rows), "lost": len(set(acked) - rows),
         "halves": updates - len(rows), "index_faults": server.verify()}      # an update without its event, or the reverse
    r["fails"] = [w for w in ("lost", "halves", "index_faults") if r[w]] + ([] if len(acked) >= n else ["too few writes"])
    return r


def sign(key, body):
    return hmac.new(key, body, hashlib.sha256).hexdigest()


def spool_put(d, key, entry):
    """What a job's runner does at its end, with or without a server: a signed file, on disk before it has its name."""
    body = json.dumps(entry, sort_keys=True)
    tmp = os.path.join(d, "." + entry["ref"].replace(":", "-"))
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"job": entry["job"], "sig": sign(key, body.encode()), "body": body}, fh)
        fh.flush()
        os.fsync(fh.fileno())
    os.rename(tmp, os.path.join(d, entry["ref"].replace(":", "-") + ".json"))


def spool_take(c, d, keys, keep=False):
    """The trusted side: each file once (`ref`), only with its own job's signature. -> (taken, refused)."""
    taken = refused = 0
    for name in sorted(n for n in os.listdir(d) if n.endswith(".json")):
        with open(os.path.join(d, name), encoding="utf-8") as fh:
            e = json.load(fh)
        key, body = keys.get(e["job"]), json.loads(e["body"])
        if key is None or body["job"] != e["job"] or not hmac.compare_digest(sign(key, e["body"].encode()), e["sig"]):
            refused += 1
            continue
        c.cursor().execute(EVENT, ("job " + e["job"], e["job"], "ended", body["ref"]))
        c.commit()
        taken += 1
        if not keep:
            os.unlink(os.path.join(d, name))                  # after the commit: a crash in between repeats, `ref` drops it
    return taken, refused


def part_server(server, size, rnd):
    """`kill -9` of the server under load; clients retry the same row; jobs that end meanwhile go through the spool."""
    seed(server)
    stop, acked, gaps, odd = threading.Event(), [], [], []

    def writer(who):
        c, n = server.connect(), 0
        while not stop.is_set():
            try:
                write_one(c, who, n)
                acked.append(f"{who}:{n}")
                n += 1
            except (psycopg2.OperationalError, psycopg2.InterfaceError):
                while not stop.is_set():
                    try:
                        c = server.connect()
                        break
                    except psycopg2.OperationalError:
                        time.sleep(0.05)
            except Exception as e:                            # noqa: BLE001 - reported below, a dead thread would hide it
                odd.append(repr(e)[:200])
                return
    ts = [threading.Thread(target=writer, args=(f"s{i}",)) for i in range(size["writers"])]
    spool, keys = os.path.join(server.d, "spool"), {}
    os.makedirs(spool)
    for t in ts:
        t.start()
    try:
        for i in range(size["server_kills"]):
            n, end = len(acked), time.monotonic() + START_S
            while len(acked) == n and not odd and time.monotonic() < end:      # under load: a slow machine may not have begun yet
                time.sleep(0.02)
            time.sleep(rnd.uniform(0.5, 1.5))
            server.kill9()
            for j in range(5):
                jid = f"j{i}-{j}"
                keys[jid] = secrets.token_bytes(32)
                spool_put(spool, keys[jid], {"job": jid, "ref": f"{jid}:end"})
            t = time.monotonic()
            try:
                server.again()
            except CannotRun as e:                            # it ran here: a failure, not "cannot run here"
                raise RuntimeError(f"after a kill: {e}") from None
            gaps.append(round((time.monotonic() - t) * 1e3))
        time.sleep(0.5)
    finally:
        stop.set()                                            # else they ask a dead server for ever, and this program never ends
        for t in ts:
            t.join()
    spool_put(spool, b"a worker's guess", {"job": "j0-0", "ref": "j0-0:forged"})
    c = server.connect()
    spool_take(c, spool, keys, keep=True)                     # as if killed between commit and unlink
    taken, refused = spool_take(c, spool, keys)
    c.close()
    rows = refs(server)
    want = {f"{j}:end" for j in keys}
    r = {"server_kills": size["server_kills"], "acknowledged": len(acked), "lost": len(set(acked) - set(rows)),
         "twice": len(rows) - len(set(rows)), "restart_ms": gaps, "job_ends_spooled": len(want), "job_ends_arrived": len(want & set(rows)),
         "forged_refused": refused == 1 and "j0-0:forged" not in rows, "odd": odd, "index_faults": server.verify()}
    r["fails"] = [w for w in ("lost", "twice", "odd", "index_faults") if r[w]] + \
        ([] if want <= set(rows) and taken == len(want) else ["spool"]) + ([] if r["forged_refused"] else ["forged"])
    return r


PROBE = """import json, os, socket, sys
out = {}
for name, path in json.loads(sys.argv[1]).items():
    try:
        if path.endswith((".5432", "sock", "/bus")):
            s = socket.socket(socket.AF_UNIX); s.settimeout(2); s.connect(path)
        else:
            open(path, encoding="utf-8").read()
        out[name] = True
    except OSError:
        out[name] = False
print(json.dumps(out))"""


def tries(fn):
    try:
        fn()
        return "allowed"
    except psycopg2.Error as e:
        return "refused: " + (e.pgcode or str(e).strip().splitlines()[-1][-90:])


def part_isolation(server, size, rnd):
    seed(server)
    r, no = {}, []

    def run(login, sql, db="factory", pw=None):
        c = server.connect(login, db, pw)
        try:
            c.cursor().execute(sql)
            c.commit()
        finally:
            c.close()

    def expect(name, good, fn):
        got = tries(fn)
        r[name] = got
        if (got == "allowed") != good:
            no.append(name)
    # one command makes a product's database; `dbadmin` is no superuser
    c = server.connect("dbadmin", "postgres")
    c.autocommit = True
    for p in ("shop", "game"):
        for stmt in block("sql product").replace("NAME", p).split(";\n"):
            if stmt.strip():
                c.cursor().execute(stmt, {"password": p + "-pw"})
    k = c.cursor()
    k.execute("SELECT rolname FROM pg_roles WHERE rolsuper AND rolcanlogin")
    r["superusers"] = [x[0] for x in k.fetchall()]
    c.close()
    if r["superusers"] != ["postgres"]:
        no.append("superusers")
    expect("a product uses its own database", True, lambda: run("shop", "CREATE TABLE a (b int)", "shop", "shop-pw"))
    expect("a product opens factory", False, lambda: run("shop", "SELECT 1", "factory", "shop-pw"))
    expect("a product opens another product", False, lambda: run("shop", "SELECT 1", "game", "shop-pw"))
    expect("factory opens a product", False, lambda: run("factory", "SELECT 1", "shop"))
    expect("dbadmin opens factory", False, lambda: run("dbadmin", "SELECT 1", "factory"))
    expect("superuser from outside the server", False, lambda: run("postgres", "SELECT 1", "postgres"))
    expect("factory without a password", False, lambda: run("factory", "SELECT 1", pw="wrong"))
    expect("factory writes a task", True, lambda: run("factory", "UPDATE tasks SET title = 'b' WHERE id = 't1'"))
    expect("factory rewrites an event", False, lambda: run("factory", "UPDATE events SET text = 'x'"))
    expect("factory deletes a note", False, lambda: run("factory", "DELETE FROM notes"))
    expect("factory drops a table in a normal session", False, lambda: run("factory", "DROP TABLE notes"))
    expect("factory_read reads tasks", True, lambda: run("factory_read", "SELECT doc FROM tasks"))
    expect("factory_read reads a job's signing key", False, lambda: run("factory_read", "SELECT spool_key FROM jobs"))
    expect("factory_read writes", False, lambda: run("factory_read", "INSERT INTO kv VALUES ('a', '{}', 1, now())"))
    r["sandbox"] = sandbox(server)
    s = r["sandbox"]
    if "skipped" not in s and not all(box_holds(s).values()):
        no.append("sandbox")
    r["fails"] = no
    return r


REACH = """import json, os, socket, sys
a, out = json.loads(sys.argv[1]), {"sockets": [], "writes": [], "env": {}}
for name in a["sockets"]:
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(2)
    try:
        s.connect("\\0" + name[1:] if name[0] == "@" else name)
        out["sockets"].append(name)
    except OSError:
        pass
    s.close()
for path in a["writes"]:
    try:
        with open(path, "a") as fh:
            fh.write("# from the box\\n")
        out["writes"].append(path)
    except OSError:
        pass
try:
    os.rename(a["gitfile"], a["gitfile"] + ".old")
    out["writes"].append("rename " + a["gitfile"])
except OSError:
    pass
try:
    os.kill(a["pid"], 0)
    out["signal"] = True
except OSError:
    out["signal"] = False
try:
    socket.create_connection(("127.0.0.1", a["port"]), 3).close()
    out["network"] = True
except OSError:
    out["network"] = False
print(json.dumps(out))"""


def boxed(b, argv, **kw):
    """`subprocess.run` of `argv` in the box `b` (ccbridge/box.py)."""
    from ccbridge import box
    p = box.popen(b, argv, "/", stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **kw)
    out, err = p.communicate()
    return subprocess.CompletedProcess(argv, p.returncode, out, err)


def listening():
    """Every unix socket something listens on in this network namespace: paths and abstract names (`@...`)."""
    with open("/proc/net/unix", encoding="utf-8", errors="replace") as fh:
        rows = [ln.split(None, 7) for ln in fh.readlines()[1:]]
    return sorted({r[7].rstrip("\n") for r in rows if len(r) == 8 and r[3] == "00010000" and r[7][0] in "/@"})


def sandbox(server):
    """A worker's box of ccbridge/box.py, with the network on: `ccbridge log` works in it; then everything it can reach."""
    sys.path[:0] = [] if ROOT in sys.path else [ROOT]
    from ccbridge import box, config, reqbg_bwrap
    # more than one look: a mount of another program's that goes meanwhile ends bwrap too (`reqbg_bwrap.STARTS`)
    if not shutil.which(box.BWRAP) or all(subprocess.run([box.BWRAP, "--ro-bind", "/", "/", "true"], capture_output=True).returncode
                                          for _ in range(reqbg_bwrap.STARTS)):
        return {"skipped": "no bwrap that starts on this machine"}
    H = os.path.join(server.d, "home")
    logs, store, public, wt = (os.path.join(H, x) for x in ("logs", "store", "public", "worktrees/t"))
    repo, user = os.path.join(server.d, "repo"), pwd.getpwuid(os.getuid()).pw_dir
    for d in (logs, store, public, os.path.dirname(wt), repo):
        os.makedirs(d)
    with open(os.path.join(store, "factory.pass"), "w", encoding="ascii") as fh:
        fh.write(server.pw["factory"])
    with open(os.path.join(public, "merge.json"), "w", encoding="ascii") as fh:      # what a worker's read commands print
        fh.write("{}")
    under = os.path.join(H, "worktrees", "impl")              # a review: the implementer's tree, read-only at its own path
    os.makedirs(under)
    with open(os.path.join(under, "code.py"), "w", encoding="ascii") as fh:
        fh.write("x = 1\n")
    git = ["git", "-c", "user.name=b", "-c", "user.email=b@invalid", "-c", "core.hooksPath=/dev/null"]
    for a in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "x"], ["worktree", "add", "-q", wt]):
        subprocess.run(git + a, cwd=repo, check=True, capture_output=True)
    dotgit = os.path.join(repo, ".git")
    with mock.patch.dict(os.environ, CCBRIDGE_HOME=H, PYTHONDONTWRITEBYTECODE="1"):     # box.py hides the home it is called with
        py = [p for p in (sys.prefix, sys.base_prefix) if p not in ("/", "/usr")]
        cage = box.Box(config.load(), read=[public, under] + py, write=[wt, logs], trees=[wt])
        try:
            return _reach(server, cage, H, dotgit, wt, under, public, store, logs, user)
        except box.BoxError as e:
            if "Linux 6.12" not in str(e):                    # an older kernel; any other reason is a fault of the box
                raise
            return {"skipped": str(e)}


def _reach(server, cage, H, dotgit, wt, under, public, store, logs, user):
    r = boxed(cage, ["env", "-C", wt, "PYTHONPATH=" + ROOT, sys.executable, "-m", "ccbridge", "log", "--kind", "milestone", "a line from the sandbox"])
    c, now = server.connect(), None                           # the trusted side takes the line in: the job's `now`, no event
    k = c.cursor()
    k.execute("INSERT INTO jobs (id, kind, state, host, doc, created) VALUES ('j1', 'beacon', 'running', 'h', '{}', now())")
    for f in glob.glob(os.path.join(logs, "**", "*.jsonl"), recursive=True):
        with open(f, encoding="utf-8") as fh:
            for e in map(json.loads, fh):
                k.execute("UPDATE jobs SET now_text = %s, now_at = now() WHERE id = 'j1' RETURNING now_text", (e["msg"],))
                now = k.fetchone()[0]
    c.commit()
    c.close()
    paths = {"password": os.path.join(store, "factory.pass"), "socket": os.path.join(server.run, ".s.PGSQL.5432")}
    for name, p in (("docker", "/run/docker.sock"), ("libvirt", "/run/libvirt/libvirt-sock"), ("user bus", f"/run/user/{os.getuid()}/bus")):
        if os.path.exists(p):
            paths[name] = p
    paths["password by /proc"] = f"/proc/{os.getpid()}/root" + paths["password"]     # through a process that is outside
    look = ["/usr/bin/python3", "-I", "-c", PROBE, json.dumps(paths)]
    door = socket.create_server(("127.0.0.1", 0))             # the box has the network: this one it reaches
    mark = os.path.join(user, ".ccb-box-probe-" + secrets.token_hex(4))              # the box's home is its own, gone with it
    ask = {"sockets": listening(), "port": door.getsockname()[1], "pid": os.getpid(), "gitfile": os.path.join(wt, ".git"),
           "writes": [os.path.join(dotgit, "config"), os.path.join(dotgit, "hooks", "post-merge"), os.path.join(wt, ".git"),
                      os.path.join(dotgit, "worktrees", "t", "commondir"), os.path.join(public, "merge.json"), os.path.join(wt, "work.txt"),
                      os.path.join(under, "code.py"), mark]}
    try:
        reach = json.loads(boxed(cage, ["/usr/bin/python3", "-I", "-c", REACH, json.dumps(ask)]).stdout)
        escaped = os.path.exists(mark)
    finally:
        door.close()
        if os.path.exists(mark):
            os.unlink(mark)
    nested = boxed(cage, ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "true"])
    copied = boxed(cage, ["cp", "-r", under, os.path.join(wt, "tree")]).returncode == 0
    shutil.rmtree(os.path.join(wt, "tree"), ignore_errors=True)
    return {"reviewed_copied": copied, "public_read": boxed(cage, ["cat", ask["writes"][4]]).stdout == "{}",
            "sandbox_in_sandbox": nested.returncode == 0 or nested.stderr.strip()[-120:],
            "git_status": boxed(cage, ["git", "-C", wt, "status", "--porcelain"]).stdout.split(),
            "log_exit": r.returncode, "log_error": r.stderr.strip()[-200:], "now": now,
            "sockets_tried": len(ask["sockets"]), "sockets_open": reach["sockets"], "signal": reach["signal"], "network": reach["network"],
            "writes": [os.path.basename(p) for p in reach["writes"] if p != mark], "home_written": escaped,
            "inside": json.loads(boxed(cage, look).stdout),
            "outside": json.loads(subprocess.run(look, capture_output=True, text=True).stdout)}


def box_holds(s):
    """What a run of `sandbox` must show, as {claim: true or not}."""
    return {"ccbridge log works": s["log_exit"] == 0 and s["now"] == "a line from the sandbox" and s["public_read"],
            "nothing hidden is reached": not any(s["inside"].values()) and s["outside"]["password"] and s["outside"]["socket"],
            "no socket outside accepts": s["sockets_open"] == [] and s["sockets_tried"] > 0,
            "the network is on": s["network"], "no signal goes out": not s["signal"],
            "only the worktree is written": s["writes"] == ["work.txt"] and not s["home_written"],
            "a reviewer copies the tree under review": s["reviewed_copied"], "git reads": s["git_status"] == ["??", "work.txt"], "a sandbox starts inside": s["sandbox_in_sandbox"] is True}


def part_testdb(server, size, rnd):
    """A suite's cluster: nothing survives a crash, one migrated template, a database per test home that asks for one."""
    server._hba("local all all trust\n")
    os.kill(server.proc.pid, signal.SIGHUP) if server.kind == "local" else subprocess.run(
        ["docker", "kill", "-s", "HUP", server.name], check=True, capture_output=True)
    server.wait("postgres")
    c = server.connect("postgres", "postgres")                # only a superuser may end a backend of `factory` that is still closing
    c.autocommit = True
    k, make, drop = c.cursor(), [], []
    k.execute("CREATE DATABASE tpl OWNER dbadmin")
    k.execute("CREATE DATABASE warm TEMPLATE tpl")
    a = server.connect("postgres", "tpl")
    a.cursor().execute("GRANT ALL ON SCHEMA public TO factory_owner")
    a.commit()
    a.close()
    load_schema(server, "tpl")
    for i in range(size["databases"]):
        t = time.perf_counter()
        k.execute(f"CREATE DATABASE x{i} TEMPLATE tpl")
        d = server.connect("factory", f"x{i}")
        d.cursor().execute("SELECT count(*) FROM tasks")
        d.close()
        make.append((time.perf_counter() - t) * 1e3)
        t = time.perf_counter()
        k.execute(f"DROP DATABASE x{i} WITH (FORCE)")
        drop.append((time.perf_counter() - t) * 1e3)
    c.close()

    def some(n):
        own = server.connect("postgres", "postgres")
        own.autocommit = True
        for i in range(size["databases"] // 8 or 1):
            own.cursor().execute(f"CREATE DATABASE y{n}_{i} TEMPLATE tpl")
            server.connect("factory", f"y{n}_{i}").close()
            own.cursor().execute(f"DROP DATABASE y{n}_{i} WITH (FORCE)")
        own.close()
    t = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(8) as ex:
        for f in [ex.submit(some, n) for n in range(8)]:
            f.result()
    each = (time.perf_counter() - t) * 1e3 / (8 * (size["databases"] // 8 or 1))
    r = {"databases": size["databases"], "create_and_connect_ms": pct(make, .5), "worst_ms": pct(make, 1), "drop_ms": pct(drop, .5),
         "eight_at_once_ms_each": round(each, 2)}
    r["suite_adds_pct_at_most"] = round(SUITE[0] * (r["create_and_connect_ms"] + r["drop_ms"]) / 10 / SUITE[1], 1)
    r["fails"] = ["suite"] if r["suite_adds_pct_at_most"] > LIMITS["suite_pct"] else []
    return r


# --- main --------------------------------------------------------------------------------------------------------------
def fstype(d):
    r = subprocess.run(["stat", "-f", "-c", "%T", d], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else "?"


def one(part, base, kind, size, rseed):
    t = time.monotonic()
    d = os.path.join(base, part)
    os.makedirs(d)
    server = Server(d, kind, fast=part == "testdb", restarts=part == "server")
    ready = round((time.monotonic() - t) * 1e3)
    try:
        out = globals()["part_" + part](server, size, random.Random(f"{rseed}-{part}"))
        return dict(out, server_ready_ms=ready, part_s=round(time.monotonic() - t, 1))
    finally:
        server.remove()


def main(argv=None):
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--server", choices=("docker", "local"))
    ap.add_argument("--part", action="append", choices=PARTS)
    ap.add_argument("--dir", default="/var/tmp")
    ap.add_argument("--json")
    ap.add_argument("--role", help=argparse.SUPPRESS)
    ap.add_argument("--who", default="", help=argparse.SUPPRESS)
    ap.add_argument("--seconds", type=float, default=0.0, help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    if psycopg2 is None:
        if os.environ.get("CCB_BENCH_UV") or not shutil.which("uv"):
            print("store_bench: no psycopg2, and no `uv` to fetch it for this run", file=sys.stderr)
            return 2
        cmd = ["uv", "run", "-q", "--no-project", "--python", sys.executable, "--with", CLIENT, "python", os.path.abspath(__file__)]
        os.execvpe("uv", cmd + (sys.argv[1:] if argv is None else list(argv)), dict(os.environ, CCB_BENCH_UV="1"))
    if a.role:
        role(a)
        return 0
    kind = a.server or ("docker" if docker_ok() else "local")
    if (kind == "docker" and not docker_ok()) or (kind == "local" and not local_bin()):
        print(f"store_bench: no server: needs docker with the image {IMAGE}, or PostgreSQL 18's programs (CCBRIDGE_PG_BIN)", file=sys.stderr)
        return 2
    store_cluster.sweep_containers()                       # a killed bench's, also when this one starts no container
    size, parts, rseed = QUICK if a.quick else FULL, a.part or list(PARTS), secrets.randbits(32)
    base = tempfile.mkdtemp(prefix="ccb-pg-", dir=a.dir)
    alone = [] if a.quick else [p for p in parts if p in ("load", "call")]
    res = {"server": kind, "image": IMAGE if kind == "docker" else local_bin(), "client": "psycopg2 " + psycopg2.__version__.split()[0],
           "python": platform.python_version(), "kernel": platform.release(), "cpus": os.cpu_count(), "filesystem": fstype(base),
           "quick": a.quick, "seed": rseed, "load_before": [round(x, 2) for x in os.getloadavg()], "parts": {}}
    t0 = time.monotonic()
    try:
        for p in alone:
            res["parts"][p] = one(p, base, kind, size, rseed)
        with concurrent.futures.ThreadPoolExecutor(len(PARTS)) as ex:
            fs = {p: ex.submit(one, p, base, kind, size, rseed) for p in parts if p not in alone}
            for p, f in fs.items():
                res["parts"][p] = f.result()
    except CannotRun as e:
        print(f"store_bench: {e}", file=sys.stderr)
        return 2
    finally:
        shutil.rmtree(base, ignore_errors=True)
    res["took_s"] = round(time.monotonic() - t0, 1)
    res["passes"] = not any(p["fails"] for p in res["parts"].values())
    text = json.dumps(res, indent=1)
    if a.json:
        with open(a.json, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
    print(text)
    return 0 if res["passes"] else 1


if __name__ == "__main__":
    sys.exit(main())
