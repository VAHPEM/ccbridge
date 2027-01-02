# -*- coding: utf-8 -*-
"""What a scenario starts from: a closed room (`cell.py`) with a ccbridge home, a git repository whose remote is a folder, a database when the store is
on, and stand-ins for Claude and beacon. A scenario calls `bin/ccbridge` of the tree under test and looks at what the specification names:
exit codes, output, records, tables, processes. Nothing here imports ccbridge. How to write one: docs/core/SCENARIOS.md."""
import contextlib
import functools
import glob
import json
import os
import pwd
import signal
import sys
import threading
import time
from collections import namedtuple

import pytest

import cell

NOW = "\n--- what the world did then ---\n"      # from here on an error of `until` tells the state, no longer what was wrong (`marks.differs`)
TELL_S = 20                             # s: for each command that asks for it
STATE_MOST = 5800                       # characters of it
LIMIT = 240                             # s: for one command and for one wait, on a machine under load (`ccbridge serve` once took over 90)
TOP = cell.INSIDE
HOME, STATE, REPO, PG = (f"{TOP}/{x}" for x in ("user", "state", "repo", "pg"))
CACHE = os.path.join(pwd.getpwuid(os.getuid()).pw_dir, ".cache/ccbridge")       # PostgreSQL's programs and its client, as the suite keeps them
PARTS = ("store", "door", "dispatcher", "queue", "merge", "runner", "terminal", "control", "ledger", "plugins")
MEMORY_OFF = {"boot_mem_free_min_pct": 0, "boot_swap_free_min_mb": 0}      # no scenario waits for the machine's free memory ...
MEMORY_SHORT = {"boot_mem_free_min_pct": 100, "boot_swap_free_min_mb": 10 ** 9}      # ... but where it is the point, with and without swap
SWITCH = "CCBRIDGE_SCENARIO_PARTS"      # queue=rust,control=shadow: config `core_parts` of every world; a part not named is python
BLIND = ["unshare", "--user", "--map-current-user", "--keep-caps", "--mount", "sh", "-c", 'mount -t tmpfs none /proc && exec "$@"', "sh"]      # by `World.blind`
Done = namedtuple("Done", "code out err")


class WorldError(RuntimeError):
    pass


_open = []                              # the worlds of this process that have begun and not ended


def _states():
    """What every open world does just now. Never an error: the one that is being told counts."""
    worlds = list(_open)
    return "".join(NOW + w.state()[:STATE_MOST // len(worlds)] for w in worlds)


def until(look, what, limit=LIMIT, every=0.05, tell=True):
    """Waits for the thing itself: what `look` gives as soon as it is true. When the limit is over, the error holds the state of the world (`tell`)."""
    end = time.monotonic() + limit
    while True:
        seen = look()
        if seen:
            return seen
        if time.monotonic() > end:
            raise AssertionError(f"not within {limit} s: {what}" + (_states() if tell else ""))
        time.sleep(every)


def has_rust(part, tree=cell.TREE):
    """Is there Rust code for the part: a module of its name in one of the core's programs."""
    return any(glob.glob(os.path.join(tree, "core", "crates", "*", "src", part + end)) for end in (".rs", "/mod.rs"))


def parts(text=None, tree=cell.TREE):
    """Who runs each part, by the switch. Asking for a side that does not exist is an error, never a run on Python."""
    said = {}
    for word in filter(None, (os.environ.get(SWITCH, "") if text is None else text).replace(" ", "").split(",")):
        part, _, side = word.partition("=")
        if part not in PARTS or side not in ("python", "shadow", "rust"):
            raise WorldError(f"{SWITCH}: `{word}` is not PART=python, shadow or rust with a part of {', '.join(PARTS)}")
        if side != "python" and not has_rust(part, tree):
            raise WorldError(f"{SWITCH}: the part {part} has no Rust code, so it cannot run as {side}")
        said[part] = side
    return said


def _programs():
    """(PostgreSQL's folder, its client's folder for this Python)."""
    pg = [d for d in sorted(glob.glob(CACHE + "/pg-*")) if os.path.isdir(d)]
    client = [d for d in sorted(glob.glob(f"{CACHE}/client-cp3{sys.version_info[1]}-*")) if os.path.isdir(d)]
    if not pg or not client:
        raise WorldError(f"PostgreSQL's programs or its client are not in {CACHE}: `ccbridge store setup`, or any test of the store, puts them there")
    return pg[-1], client[-1]


class World:
    """`config`: settings beside the defaults; `store=False`: the old files instead of the database; `tree`: the ccbridge tree under test."""

    def __init__(self, store=True, tree=cell.TREE, config=None, env=None, _bare=False):
        self.parts, self.store, self.tree = parts(tree=tree), store, str(tree)
        self.pg, client = _programs()
        self.shown, self._words = [self.pg, client], None
        self.cell = cell.Cell(tree=self.tree, shown=self.shown)
        self.env = {"PATH": HOME + "/bin:/usr/bin:/bin", "HOME": HOME, "LANG": "C.UTF-8", "USER": "ve", "CCBRIDGE_HOME": STATE, "CCBRIDGE_PYTHON": cell.PYTHON,
                    "PYTHONDONTWRITEBYTECODE": "1", "CCBRIDGE_OLLAMA_URL": "off", "CCBRIDGE_TMP_CHECK": "off",
                    "CCBRIDGE_NET_HOST": "127.0.0.1", "CCBRIDGE_CLAUDE": self.tree + "/tests/fake_claude.py",
                    "CCBRIDGE_BEACON_HOME": self.tree + "/tests/fake_beacon", "CCBRIDGE_BEACON_PYTHON": cell.PYTHON,
                    "FAKE_BEACON_WAIT_FILE": "{run}.go", "FAKE_BEACON_FILE": "", "CLAUDE_CONFIG_DIR": HOME + "/.claude", **(env or {})}
        self._n, self._client = 0, client
        try:
            if _bare:
                return
            archive, words = _start(self.tree) if store else (_plain(self.tree), None)
            self._unpack(archive)
            if store:
                self._postgres(words)
            settings = {**MEMORY_OFF, **({"store": "on", "queue_round": "on"} if store else {}), **(config or {})}      # `on`: the service looks at the queue
            if self.parts:
                settings["core_parts"] = self.parts
            self.settings(**settings)
            self._core()
            _open.append(self)
        except BaseException:
            self.close()
            raise

    def _core(self):
        """Starts the core's program when a part is not on Python, and wants the proof that it, not Python, acts for each part on `rust`."""
        moved = [p for p, side in self.parts.items() if side != "python"]
        if not moved:
            return
        built = [p for p in (f"{self.tree}/core/target/{kind}/factoryd" for kind in ("release", "debug")) if os.access(p, os.X_OK)]
        if not built:
            raise WorldError(f"{SWITCH}: {', '.join(moved)}: core/target has no factoryd; `cargo build` in core/ makes it")
        self.spawn([built[0]], TOP + "/factoryd.log")
        for part in moved:
            if self.parts[part] == "rust":
                self.proved(part)

    def proved(self, part, limit=LIMIT):
        """A core program holds the part's lock (CORE-50): the kernel's list of locks says who. Anything else is an error, not a run on Python."""
        def holds():
            return any(p["exe"].startswith(self.tree + "/core/") for p in self.holders(f"{STATE}/run/part-{part}.lock"))
        try:
            until(holds, "", limit, tell=False)
        except AssertionError:
            raise WorldError(f"{SWITCH}: no program of core/ holds part-{part}.lock within {limit} s, so nothing proves that {part} runs on Rust") from None

    def holders(self, lock):
        """The live processes that hold this lock file, by the kernel's list of locks."""
        lock = self.path(lock)
        if not lock.exists():
            return []
        inode, rows = str(lock.stat().st_ino), [ln.split() for ln in self.path("/proc/locks").read_text().splitlines()]
        pids = {int(r[4]) for r in rows if "->" not in r and r[1] == "FLOCK" and r[5].rpartition(":")[2] == inode}
        return [p for p in self.cell.ps() if p["pid"] in pids]

    # --- acting ---
    def begin(self, *argv, cwd=REPO, env=None, limit=LIMIT, input="", before=()):
        """A `ccbridge` command that runs beside others; `.result()` of the answer is its `Done`."""
        return self._ask([*before, self.tree + "/bin/ccbridge", *map(str, argv)], cwd, env, limit, input)

    def _ask(self, argv, cwd, env, limit, input=""):
        f = self.cell.ask("run", argv=argv, env=dict(self.env, **(env or {})), cwd=cwd, limit=limit, input=input)
        return _Answer(f, argv, limit)

    def cc(self, *argv, code=0, **how):
        """One `ccbridge` command to its end; `code`: the exit code it has to have (None: any)."""
        r = self.begin(*argv, **how).result()
        assert code is None or r.code == code, f"ccbridge {' '.join(map(str, argv))}: exit code {r.code}, not {code}\n{r.out[-3000:]}\n{r.err[-3000:]}"
        return r

    def sure(self, before, shows):
        """`before`, after a look that it does in this room what it is for: the shell's test `shows` holds behind it. Without this a scenario that
        expects nothing to happen is green also when the command behind the prefix never ran."""
        r = self._ask([*before, "/bin/sh", "-c", f"{shows} && echo sure"], TOP, None, LIMIT).result()
        if r.out != "sure\n":
            raise WorldError(f"the command's prefix does not work here ({shows}): {r}")
        return before

    def blind(self):
        """`before` a command: it cannot look at any process."""
        return self.sure(BLIND, "! test -e /proc/self")

    def sh(self, script, cwd=TOP, env=None):
        r = self._ask(["/bin/sh", "-ec", script], cwd, env, LIMIT).result()
        if r.code:
            raise WorldError(f"{script}: {r.code}\n{r.err[-2000:]}")
        return r.out

    def spawn(self, argv, log, env=None, cwd=TOP):
        return self.cell.get("spawn", argv=argv, env=dict(self.env, **(env or {})), cwd=cwd, log=log)["pid"]

    def settings(self, **new):
        """Writes `config.json` as a person's editor does (None: takes the key out)."""
        p = self.path(STATE + "/config.json")
        now = json.loads(p.read_text()) if p.exists() else {}
        now = {k: v for k, v in dict(now, **new).items() if v is not None}
        q = p.with_name("config.json.edit")
        q.write_text(json.dumps(now, indent=1))
        q.chmod(0o600)
        q.rename(p)

    def serve(self):
        """The service that looks at the queue without a command, started as its unit starts it."""
        self.cc("serve")

    def person(self, pid="bo", slots=0):
        """A second person of this machine: a Linux account of their own (a user namespace maps the process to another number), a home and a repository
        of their own, the same database. -> `cc`, `begin`, `new`, `queued`, `tick` and `repo` of theirs."""
        return _Person(self, pid, slots)

    def slack(self):
        """Seconds to add to a limit of the specification: what three commands need on this machine just now."""
        t = time.monotonic()
        self.cc("resources")
        return 3 * (time.monotonic() - t)

    def write(self, inside, text):
        p = self.path(inside)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return inside

    def words(self, title, *options, repo=REPO, text="Change a file."):
        """The words of `ccbridge task new` for a task of this title, for `cc` or `begin`."""
        self._n += 1
        spec = self.write(f"{TOP}/specs/{self._n}.md", f"# {title}\n\n## Goals\n1. {text}\n")
        check = self.write(f"{TOP}/specs/{self._n}-list.md", f"# {title}\n- [ ] P1: {text}\n")
        return ["task", "new", "--kind", "build", "--model", "sonnet", "--model-why", "a stand-in answers", "--repo", repo, "--title", title, "--spec", spec, "--checklist", check, *options]

    def new(self, title, *options, **how):
        """Makes a task -> (its id, the answer). Its job runs until `let_go`."""
        how.setdefault("env", None)
        r = self.cc(*self.words(title, *options), **how)
        return self.task_id(title), r

    def tick(self):
        """`ccbridge tick`; 3 is its exit code when something needs the orchestrator."""
        r = self.cc("tick", code=None)
        assert r.code in (0, 3), f"ccbridge tick: exit code {r.code}\n{r.out[-3000:]}\n{r.err[-3000:]}"
        return r

    def plan(self, title, level=None):
        """Makes a plan of this priority -> its id."""
        p = self.cc("plan", "new", "--title", title, "--checklist", self.write(f"{TOP}/specs/{title}.md", f"# {title}\n- [ ] P1: one\n")).out.split()[1]
        if level:
            self.cc("plan", "priority", p, level, "--ve-words", f"{title} is {level} from now on")
        return p

    def queued(self, title, *options, **how):
        """Makes a task that has to wait -> (its id, the reason the start gave)."""
        t, said = self.new(title, *options, **how)
        line = next((ln for ln in said.out.splitlines() if ln.startswith("queued: ")), "")
        assert line and self.tasks()[t]["queued_ts"] and not self.jobs_of(t), f"{title} does not wait:\n{said.out}"
        return t, line.removeprefix("queued: ").split(" (`")[0]

    def _sign(self, task, end=""):
        """A file in the job's own working folder: a closed-off job sees no other folder of the scenario's."""
        t = self.tasks()[task]
        return self.path(f"{t['workdir']}/{task}.go{end}")

    def let_go(self, *tasks):
        """The jobs of these tasks (now and later) finish their work."""
        for t in tasks:
            self._sign(t).touch()

    # --- looking ---
    def path(self, inside):
        return self.cell.path(inside)

    def state(self):
        """What goes on in the room, in a few thousand characters, for the error of a wait that ran out: its processes, `merge status`, the newest lines
        of the merge queue's log and of its runner's. A part that cannot be had says why in its place."""
        def logs(name):
            return "\n".join(p.read_text(errors="replace")[-3000:] for p in sorted(self.path(STATE + "/mergeq").glob("*/" + name)))

        def lines():
            if not self.store:
                return logs("events.log")
            return "\n".join(r["line"] for r in reversed(self.sql("SELECT at || ' ' || text AS line FROM events WHERE kind = 'merge' ORDER BY id DESC LIMIT 15", TELL_S)))

        def processes():
            rows = [(p, self.said(p)) for p in self._others()]
            return "\n".join(f"{p['pid']} (of {p['parent']}) {' '.join(said.split())[:160]}" for p, said in rows if "postgres" not in said)

        def status():
            r = self.begin("merge", "status", limit=TELL_S).result()
            return f"{r.out}{r.err}"
        told = []
        for name, look, most in (("processes", processes, 1800), ("merge status", status, 1200), ("merge log", lines, 1400), ("runner.log", lambda: logs("runner.log"), 1200)):
            try:
                said = look().strip()
            except Exception as e:  # noqa: BLE001 - this tells of another error and must not take its place
                said = f"not to be had: {type(e).__name__}: {e}"[:300]
            if len(said) > most:            # a log's end counts, of the others the beginning
                said = "... " + said[-most:] if name.endswith("log") else said[:most] + " ..."
            told.append(f"[{name}]\n{said or '-'}")
        return "\n".join(told)

    def sql(self, query, limit=LIMIT):
        """The rows of a query, each a dict, read as the database's administrator."""
        r = self._ask([self.pg + "/usr/lib/postgresql/18/bin/psql", "-X", "-q", "-At", "-v", "ON_ERROR_STOP=1", "-h", PG + "/run", "-U", "postgres", "-d",
                       "factory", "-c", f"SELECT coalesce(json_agg(q), '[]') FROM ({query}) q" if query.startswith("SELECT") else query], TOP, {"LD_LIBRARY_PATH": self._libs}, limit).result()
        if r.code:
            raise WorldError(f"{query}: {r.err[-1500:]}")
        return json.loads(r.out) if r.out.strip() else []

    @functools.cached_property
    def _libs(self):
        return ":".join(sorted({os.path.dirname(p) for p in glob.glob(self.pg + "/**/*-linux-gnu*/*.so*", recursive=True)}))

    def _files(self, kind, name):
        out = []
        for p in sorted(self.path(f"{STATE}/{kind}").glob("*/" + name)):
            with contextlib.suppress(FileNotFoundError):
                out.append(json.loads(p.read_text()))
        return out

    def tasks(self):
        """Every task's record by its id: the fields the specification names, whichever way they are kept."""
        rows = [dict(r["doc"], id=r["id"]) for r in self.sql("SELECT id, doc FROM tasks ORDER BY created, id")] if self.store else \
            self._files("tasks", "task.json")
        return {r["id"]: r for r in rows}

    def jobs(self):
        """Every job's record by its id, oldest first; `state`, `task`, `pid` of its runner and `ended` beside the record's own fields."""
        if self.store:
            rows = [dict(r["doc"], id=r["id"], state=r["state"], task=r["task_id"], pid=r["runner_pid"], ended=r["ended"], wants=r["wants"], claimed=r["claimed"])
                    for r in self.sql("SELECT id, task_id, state, runner_pid, ended, wants, claimed, doc FROM jobs ORDER BY created, id")]
        else:
            rows = [dict(r, state=r["status"], pid=r.get("runner_pid"), task=r.get("task"), ended=r.get("ended"), wants=r.get("holds") or [])
                    for r in self._files("jobs", "meta.json")]
        return {r["id"]: r for r in rows}

    def jobs_of(self, task):
        return [j for j in self.jobs().values() if j["task"] == task]

    def live(self):
        return [j for j in self.jobs().values() if not j["ended"]]

    def task_id(self, title):
        found = [t["id"] for t in self.tasks().values() if t["title"] == title]
        assert len(found) == 1, f"{len(found)} tasks are called {title}"
        return found[0]

    def working(self, *tasks):
        """Waits until the worker of each task is at its work (the stand-in says so, from inside the job)."""
        for t in tasks:
            until(lambda t=t: self._sign(t, ".waiting").exists(), f"the worker of {t} is at work")

    def ended(self, *tasks):
        for t in tasks:
            until(lambda t=t: all(j["ended"] for j in self.jobs_of(t)) and self.jobs_of(t), f"the job of {t} has ended")

    def said(self, process):
        """The command line of a process, to compare with words. The path of the tree under test is `<tree>` in it: the suite also runs in a folder of the
        merge queue, whose path holds words that scenarios look for, and nearly every process here has that path in its command line."""
        line = " ".join(process["argv"])
        for path in sorted({self.tree, os.path.realpath(self.tree), cell.TREE, os.path.realpath(cell.TREE)}, key=len, reverse=True):
            line = line.replace(path, "<tree>")
        return line

    def processes(self, *words):
        """The live processes of the room whose command line has all these words in it, the path of the tree under test aside."""
        return [p for p in self.cell.ps() if all(w in self.said(p) for w in words)]

    def commands(self, *words):
        """The same without their children: one that was forked a moment ago still has the words of its parent, and may be the start of a job."""
        ps = self.processes(*words)
        return [p for p in ps if p["parent"] not in {q["pid"] for q in ps}]

    # --- begin and end ---
    def _postgres(self, words):
        self._words = ["synchronous_commit=on" if x == "synchronous_commit=off" else x for x in words]       # a kill loses nothing that was answered, as in the product
        self.spawn(self._words, TOP + "/postgres.log", env={"LD_LIBRARY_PATH": self._libs})

        def answers():
            with contextlib.suppress(WorldError):
                return self.sql("SELECT 1 AS one")
        until(answers, "the database answers")

    def store_away(self):
        """The database is gone at once, as by a crash; `store_back` starts it again on its files."""
        for p in self.processes(PG + "/"):
            self.cell.kill(p["pid"])
        until(lambda: not self.processes(PG + "/") and not self.processes("postgres:"), "the database is gone")

    def store_back(self):
        self._postgres(self._words)

    def reboot(self, orderly=False):
        """The machine restarts: every process ends at once (`orderly`: is asked to first), the files stay, and a new room with a boot identity and a
        time since the boot of its own goes on from them. The database runs again; the service starts when the scenario says so.
        Where the system allows no such room the scenario is skipped, and says why."""
        if cell.no_restart():
            pytest.skip(cell.no_restart())
        old = self.cell
        if orderly:
            for p in self._others():
                old.kill(p["pid"], signal.SIGTERM)
            until(lambda: not [p for p in self._others() if "postgres" not in self.said(p).partition(" ")[0]], "every process has ended in order")
        until(lambda: not [old.kill(p["pid"]) for p in self._others()], "every process is gone")
        off = time.time()
        files = _pack(self)
        until(lambda: time.time() > off + 2, "the machine is off")      # the kernel tells its start in whole seconds: it has to lie after the last job's
        self.cell = cell.Cell(tree=self.tree, shown=self.shown, anew=True)
        old.close()
        self._unpack(files)
        for name in ("postmaster.pid", "*/postmaster.pid"):
            for p in self.path(PG).glob(name):
                p.unlink()                      # its number may be another process's in the new room
        if self._words:
            self._postgres(self._words)

    def _others(self):
        """Every process of the room but its first two (bwrap's own and the agent)."""
        ps = self.cell.ps()
        agent = next(p["pid"] for p in ps if p["pid"] != 1 and p["argv"][-1:] and p["argv"][-1].endswith("/agent.py"))
        return [p for p in ps if p["pid"] not in (1, agent) and p["argv"]]

    def _unpack(self, files):
        self.path(TOP + "/start.tar").write_bytes(files)
        self.sh(f"tar -xf {TOP}/start.tar -C {TOP} && rm {TOP}/start.tar")

    def close(self):
        if self in _open:
            _open.remove(self)
        self.cell.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class _Person:
    def __init__(self, w, pid, slots):
        self.w, self.home, self.repo = w, f"{TOP}/{pid}-state", f"{TOP}/{pid}-repo"
        uid = 1 + sum(1 for r in w.sql("SELECT id FROM people") if r["id"] != "ve")
        self.before = ["unshare", "--user", f"--map-user={uid}", f"--map-group={uid}"]
        mine, theirs = pwd.getpwuid(os.getuid()).pw_name, pwd.getpwuid(uid).pw_name
        w.sql(f"UPDATE people SET account = '{mine}' WHERE id = 've'")
        w.sql(f"INSERT INTO people (id, name, account, slots) VALUES ('{pid}', '{pid.title()}', '{theirs}', {slots})")
        w.sh(f"mkdir -m 700 {self.home}; cp -rp {STATE}/store {self.home}/; cp -p {STATE}/config.json {self.home}/; cp -r {REPO} {self.repo}")
        server = w.path(self.home + "/store/server.json")
        server.write_text(json.dumps(dict(json.loads(server.read_text()), home=self.home)))
        self.env = {"CCBRIDGE_HOME": self.home, "USER": theirs}

    def begin(self, *argv, cwd=None, env=None, limit=LIMIT, input=""):
        return self.w._ask([*self.before, self.w.tree + "/bin/ccbridge", *map(str, argv)], cwd or self.repo, dict(self.env, **(env or {})), limit, input)

    def words(self, title, *options, **how):
        return self.w.words(title, *options, **dict({"repo": self.repo}, **how))

    task_id = property(lambda self: self.w.task_id)
    tasks = property(lambda self: self.w.tasks)
    jobs_of = property(lambda self: self.w.jobs_of)


class _Answer:
    def __init__(self, future, argv, limit):
        self.future, self.argv, self.limit = future, argv, limit

    def done(self):
        return self.future.done()

    def result(self):
        a = self.future.result(self.limit + 60)
        if "error" in a:
            raise WorldError(a["error"])
        if a["code"] is None:
            raise AssertionError(f"{' '.join(self.argv[:6])}: {a['err']}")
        return Done(a["code"], a["out"], a["err"])


for _name in ("cc", "new", "queued", "tick"):
    setattr(_Person, _name, getattr(World, _name))


# --- the start of every world, made once by each test process and kept in its memory ---------------------------------------
_LOCK = threading.RLock()
_GIT = f"""mkdir -p -m 700 {HOME} {STATE} {TOP}/specs; mkdir {HOME}/bin; ln -s {cell.PYTHON} {HOME}/bin/python3
git config --global user.name Ve; git config --global user.email ve@example.org; git config --global init.defaultBranch main
git init -q --bare {TOP}/remote.git; git init -q {REPO}; cd {REPO}
echo one > a.py; echo "*.go*" > .gitignore; git add .; git commit -qm one; git remote add origin {TOP}/remote.git; git push -qu origin main"""


def _pack(w):
    w.sh(f"tar -cf /tmp/start.tar -C {TOP} .")
    return w.path("/tmp/start.tar").read_bytes()


@functools.lru_cache(None)
def _plain(tree):
    with _LOCK, World(store=False, tree=tree, _bare=True) as w:
        w.sh(_GIT)
        return _pack(w)


@functools.lru_cache(None)
def _start(tree):
    """-> (archive, PostgreSQL's words). The suite's own keeper (a process, tests/store_cluster.py) makes the server and its roles, `ccbridge store
    migrate` its tables, then both end and the folder is packed."""
    with _LOCK, World(store=True, tree=tree, _bare=True) as w:
        w.sh(_GIT + f"\nmkdir -p {HOME}/.local/share/ccbridge; ln -s {w._client} {HOME}/.local/share/ccbridge/; mkdir -m 700 {PG} {STATE}/store")
        born = w.sh("cut -d' ' -f22 /proc/1/stat").strip()
        keeper = w.spawn([cell.PYTHON, w.tree + "/tests/store_cluster.py", PG, "1", born, w.pg, "suite"], TOP + "/keeper.log",
                         env={"PYTHONPATH": w.tree + ":" + w._client})
        up = w.path(PG + "/up.json")

        def ready():
            if not any(p["pid"] == keeper for p in w.cell.ps()):
                raise WorldError("PostgreSQL did not start:\n" + w.path(TOP + "/keeper.log").read_text()[-2000:])
            return up.exists()
        until(ready, "PostgreSQL runs")
        up = json.loads(up.read_text())
        for role, password in up["passwords"].items():
            p = w.path(f"{STATE}/store/{role}.pass")
            p.write_text(password + "\n")
            p.chmod(0o600)
        w.write(STATE + "/store/server.json", json.dumps({"home": STATE, "stack": up["dir"], "run": up["run"], "db": "factory"}))
        w.cc("store", "migrate", cwd=TOP)
        words = next(p["argv"] for p in w.cell.ps() if p["pid"] == up["server"])
        w.cell.kill(keeper, signal.SIGKILL)         # its server gets a SIGINT by that and ends in order
        until(lambda: not any(p["pid"] == up["server"] for p in w.cell.ps()), "PostgreSQL has ended")
        return _pack(w), words
