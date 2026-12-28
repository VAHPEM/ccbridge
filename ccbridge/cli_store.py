# -*- coding: utf-8 -*-
"""CLI: `store setup | start | status | migrate | product NAME`: the PostgreSQL server that can hold ccbridge's state (docs/design/STORE.md
6), `share` (2.2), and `doctor_rows`; the parsers of `store import | export` (`cli_store_move`), `backup | check | dump` (`store_backup`),
`drill` (`store_drill`) and `timers` (`autostart_timers`). Nothing reads or writes the store while config `store` is "off" (the default).

`setup` can be run again at any time: it installs the client for this Python, writes the server's files into the stack folder (from
deploy/postgres/), the passwords into `H/store/<role>.pass` (0600), and makes the database cluster once, in a container of its own
without a network, beside its final place: a setup that broke off leaves no half server. Passwords are never printed, never an
argument, never in an environment variable; the server gets only their SCRAM verifiers."""
import argparse
import contextlib
import hashlib
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time

from . import boardvouch, cli_store_move, config, corehome, jobs, orch_base, store, store_freeze, store_migrate, store_people, store_schema, store_version

STACK = "/srv/stacks/postgres"
FILES = ("compose.yaml", "postgresql.conf", "pg_hba.conf")
READY_S = 120                                   # for a new server to answer its first query
# the server's programs, their shared libraries (not the C library: the host's own), its data files; no JIT: 150 MB of LLVM
COPY = r"""cd / && B=/usr/lib/postgresql/18 && { ldd $B/bin/postgres $B/bin/initdb $B/bin/psql $(ls $B/lib/*.so | grep -v llvmjit) 2>/dev/null \
 | sed -n 's/.*=> \(\/[^ ]*\) .*/\1/p' | sort -u | grep -Ev '/(libc|libm|libdl|librt|libpthread|libresolv|ld-linux[^/]*)\.so' ; \
 echo $B; echo /usr/share/postgresql/18; } | sed 's/^\///' | tar -chf - --exclude='*llvmjit*' --exclude=bitcode -T -"""
INITDB = "--locale-provider=builtin --locale=C.UTF-8"       # sorting that no newer C library in an image changes


def source(name):
    return config.repo_root() / "deploy" / "postgres" / name


def _last(text, none="no output"):
    return (text.strip().splitlines() or [none])[-1][:300]


def _run(argv, what, timeout=120, **kw):
    """A program's stdout (text); StoreError with its last line when it fails. Never shows `argv` or its input."""
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, **kw)
    except FileNotFoundError:
        raise store.StoreError(f"{what}: {argv[0]} is not installed")
    except subprocess.TimeoutExpired:
        raise store.StoreError(f"{what}: no end after {timeout} s") from None
    if p.returncode:
        raise store.StoreError(f"{what} failed: {_last(p.stderr or p.stdout)}")
    return p.stdout


def _compose(stack, *args):
    """The project's name on the command line: an exported COMPOSE_PROJECT_NAME would beat the one in the stack's .env."""
    return ["docker", "compose", "-p", project(stack), "-f", os.path.join(stack, "compose.yaml")] + list(args)


def project(stack):
    """The compose project of the stack in this folder: a name no other stack has, the same at every setup."""
    return "ccbridge-store-" + hashlib.sha256(stack.encode()).hexdigest()[:12]


def refuse_other_project(stack):
    """StoreError while a container of another compose project (a setup before the stack had a name of its own) is there for this
    `data/`: `up` would start a second server on the same files."""
    for line in _run(["docker", "ps", "-a", "--filter", f"volume={stack}/data", "--filter", "label=com.docker.compose.service=postgres",
                      "--format", '{{.Label "com.docker.compose.project"}}'], "docker ps", 30).split():
        if line != project(stack):
            raise store.StoreError(f"a container of the compose project {line} is there for {stack}/data; nothing was changed. Remove it (the "
                                   f"data stays): docker compose -p {line} -f {stack}/compose.yaml down, then ccbridge store setup"
                                   f"{'' if stack == STACK else ' --dir ' + stack} and ccbridge store start")


def refuse_other_home(stack, mine, known):
    """StoreError when the server in this folder is not this home's (`mine`): its file `.home` names another one, or it has none (a setup
    before there was one) and this home's server.json does not say so either (`known`)."""
    path = os.path.join(stack, ".home")
    whose = (_read(path) or "").strip()
    if whose != mine and (whose or not known):
        raise store.StoreError(f"{stack}/data is the server of {whose or 'a home nobody noted'}, not known as this home's; nothing was changed. "
                               "Name this home's own server with --dir; if it is this one (the home moved for good), write the home's path "
                               f"into {path} first: {mine}")


# --- setup -------------------------------------------------------------------------------------------------------------
def install_client(dest):
    """The pinned wheel (requirements-store.txt, every hash checked) into the folder `dest`. False: it was there."""
    if os.path.isdir(dest):
        return False
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    tmp = tempfile.mkdtemp(prefix=".client-", dir=os.path.dirname(dest))
    try:
        new = os.path.join(tmp, "client")
        _run([sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "--no-deps", "--only-binary", ":all:",
              "--require-hashes", "--target", new, "-r", str(config.repo_root() / "requirements-store.txt")],
             "installing the store's client with pip (Debian, Ubuntu: sudo apt install python3-pip)", 300)
        try:
            os.rename(new, dest)
        except OSError:
            if not os.path.isdir(dest):         # else another setup was faster
                raise
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return True


def programs_dir():
    return os.path.join(os.path.expanduser("~/.cache/ccbridge"), "pg-" + re.search(r":([\d.]+)", image()).group(1))


def install_programs(dest):
    """PostgreSQL's programs from the pinned image into the folder `dest`: the test suite starts its own server without Docker
    (tests/store_cluster.py). False: they were there."""
    if os.path.isdir(dest):
        return False
    import tarfile                              # late: every ccbridge command imports this module
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    tmp = tempfile.mkdtemp(prefix=".pg-", dir=os.path.dirname(dest))
    try:
        new = os.path.join(tmp, "root")
        with open(os.path.join(tmp, "all.tar"), "w+b") as tar:
            p = subprocess.run(["docker", "run", "--rm", "--network", "none", "--entrypoint", "sh", image(), "-c", COPY],
                               stdout=tar, stderr=subprocess.PIPE, timeout=600)
            if p.returncode:
                raise store.StoreError(f"copying PostgreSQL's programs failed: {_last(p.stderr.decode(errors='replace'))}")
            tar.seek(0)
            with tarfile.open(fileobj=tar) as t:
                t.extractall(new, **({"filter": "data"} if hasattr(tarfile, "data_filter") else {}))
        try:
            os.rename(new, dest)
        except OSError:
            if not os.path.isdir(dest):         # else another setup was faster
                raise
    except (FileNotFoundError, subprocess.TimeoutExpired) as e:
        raise store.StoreError(f"copying PostgreSQL's programs from its image failed: {type(e).__name__} (is Docker there?)") from None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return True


def make_password(role):
    """The password in `H/store/<role>.pass`, made when missing (0600, never replaced)."""
    d = config.refuse_forbidden_home("the store's passwords", store.StoreError) / "store"
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(d, 0o700)
    if not os.path.lexists(d / f"{role}.pass"):
        fd, tmp = tempfile.mkstemp(prefix=f".{role}-", dir=d)       # 0600; whole before it gets its name
        try:
            with os.fdopen(fd, "w", encoding="ascii") as fh:
                fh.write(secrets.token_hex(24) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            with contextlib.suppress(FileExistsError):              # another command was faster
                os.link(tmp, d / f"{role}.pass")
        finally:
            os.unlink(tmp)
    return store.password(role)


def _read(path):
    """The file's text, None when it is not there."""
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except FileNotFoundError:
        return None


def _put(path, text):
    """Write `text` when the file differs, in place: a bind mount shows the container this very file. True: it changed."""
    if _read(path) == text:
        return False
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return True


def image():
    return re.search(r"^\s+image: (\S+)$", source("compose.yaml").read_text(encoding="utf-8"), re.M).group(1)


def _wait_ready(name):
    """Wait until the setup container's server answers a query; else StoreError with the check that failed. The query names its
    user: our user id has no name inside the image, and without one psql and pg_isready give up before they connect."""
    end = time.monotonic() + READY_S
    while True:                                 # the image starts a server for itself first, then the real one
        log = subprocess.run(["docker", "logs", name], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=30).stdout
        if "init process complete" in log:
            p = subprocess.run(["docker", "exec", name, "psql", "-X", "-U", "postgres", "-Atc", "select 1"], capture_output=True,
                               text=True, timeout=30)
            if p.returncode == 0 and p.stdout.strip() == "1":
                return
            why = f"the check `psql -U postgres -c 'select 1'` in it failed (exit {p.returncode}): {_last(p.stderr or p.stdout)}"
        else:
            why = f"its log does not say \"init process complete\"; the log ends: {_last(log)}"
        if _run(["docker", "inspect", "-f", "{{.State.Running}}", name], "docker inspect", 30).strip() != "true":
            raise store.StoreError(f"the setup container stopped before its server was ready; its log ends: {_last(log)}")
        if time.monotonic() > end:
            raise store.StoreError(f"the new server was not ready after {READY_S} s: {why}")
        time.sleep(0.2)


def make_cluster(stack, passwords):
    """The database cluster with its roles, as `data/`. Made as `data.new/` in a container without a network whose socket stays
    inside it, stopped cleanly, then renamed. The caller holds the stack's setup lock: a container of that name is a killed setup's."""
    new, name = os.path.join(stack, "data.new"), project(stack).replace("store-", "store-setup-")
    subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=60)
    shutil.rmtree(new, ignore_errors=True)      # only a setup that broke off leaves one: no server ever ran on it
    os.mkdir(new, 0o700)
    try:
        # no network and no TCP port: until the roles are made this server trusts everybody who reaches it
        _run(["docker", "run", "-d", "--name", name, "--network", "none", "--user", f"{os.getuid()}:{os.getgid()}", "-e",
              "POSTGRES_HOST_AUTH_METHOD=trust", "-e", "POSTGRES_INITDB_ARGS=" + INITDB, "-v", new + ":/var/lib/postgresql", image(),
              "postgres", "-c", "listen_addresses="], "starting the setup container", 600)
        _wait_ready(name)
        _run(["docker", "exec", "-i", name, "psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-U", "postgres"], "making the roles", input=store_migrate.roles_sql(passwords))
        _run(["docker", "stop", "-t", "60", name], "stopping the setup container")
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=60)
    # the image's own rules trust everybody; the compose file names ours, this copy is for a start without it
    _put(os.path.join(new, "18", "docker", "pg_hba.conf"), source("pg_hba.conf").read_text(encoding="utf-8"))
    os.rename(new, os.path.join(stack, "data"))


def cmd_setup(args):
    from . import store_backup
    stack = os.path.realpath(os.path.expanduser(args.dir))
    if not sys.platform.startswith("linux"):
        raise store.StoreError("the store's server runs on Linux; this machine uses files (config store=off)")
    if len(os.path.join(stack, "run", ".s.PGSQL.5432")) > 100:
        raise store.StoreError(f"{stack} is too long a path for a socket")
    d = config.refuse_forbidden_home("the store's settings", store.StoreError) / "store"
    mine, known = os.path.realpath(config.home()), False
    if (d / "server.json").exists():
        try:
            old = store.place().get("stack")    # refuses the file of another home
            if old != stack:
                raise store.StoreError(f"this home's store is in {old}: ccbridge store setup --dir {old}")
            known = True
        except store.Unreadable:                # written again below, but never for a new, empty server beside the old one
            if not os.path.isdir(os.path.join(stack, "data")):
                raise store.StoreError(f"{d / 'server.json'} is damaged and {stack} holds no server: name the server's folder with --dir "
                                       "(if there is none, delete that file)") from None
    print("client: " + ("installed in " if install_client(store.client_dir()) else "there: ") + store.client_dir())
    os.makedirs(stack, exist_ok=True)
    with jobs.locked(os.path.join(stack, ".setup.lock")):
        have = os.path.isdir(os.path.join(stack, "data"))
        lost = [r for r in store_schema.LOGINS if not os.path.lexists(d / f"{r}.pass")]
        if have and lost:
            raise store.StoreError(f"{stack}/data is a server already, but {d} has no password for {', '.join(lost)}: put the files "
                                   "back, or use the home that made it; the server was not changed")
        if have:
            refuse_other_home(stack, mine, known)
        env = store_backup.env_text(stack)
        if have and _read(os.path.join(stack, ".env")) != env:
            refuse_other_project(stack)
        passwords = {r: make_password(r) for r in store_schema.LOGINS}
        os.makedirs(os.path.join(stack, "run"), mode=0o700, exist_ok=True)
        os.chmod(os.path.join(stack, "run"), 0o700)             # only we reach the socket: `peer` believes a user id
        changed = [f for f in FILES if _put(os.path.join(stack, f), source(f).read_text(encoding="utf-8"))]
        _put(os.path.join(stack, ".env"), env)
        _put(os.path.join(stack, ".home"), mine + "\n")         # before data/ is there: a setup killed after that knows its server
        if not have:
            make_cluster(stack, passwords)
    jobs.write_json(d / "server.json", {"home": mine, "stack": stack, "run": os.path.join(stack, "run"),
                                        "db": "factory"})
    print(f"passwords: {d}/<role>.pass (0600) for {', '.join(store_schema.LOGINS)}")
    print(f"server: {stack}, " + ("as it was" if have else "made"))
    if have and changed:
        print(f"changed: {', '.join(changed)}; it counts after: docker compose -f {stack}/compose.yaml up -d --force-recreate")
    print(f"backup: {store_backup.state_text()}")
    new = install_programs(programs_dir())
    print(f"test suite's programs: {'copied to' if new else 'there:'} {programs_dir()}")
    print("next: ccbridge store start")
    return 0


# --- the running server ------------------------------------------------------------------------------------------------
def cmd_start(args):
    at = store.place()
    store.client()
    refuse_other_project(at["stack"])
    _run(_compose(at["stack"], "up", "-d"), "docker compose up", 600)
    c = store.open_connection("factory", wait=60.0)
    try:
        empty = store.version_of(c) == 0
    finally:
        c.close()
    if empty:                                   # nothing in it yet: nothing to dump first
        store_migrate.migrate()
    return cmd_status(args)


def cmd_migrate(args):
    from . import store_backup
    had, done = store_migrate.migrate(store_backup.before_migration(store.place()["stack"]))
    print(f"the store is version {store_schema.LATEST}" + (f" (was {had})" if done else ": nothing to do"))
    return 0


def cmd_product(args):
    name = store_migrate.check_product(args.name)
    at = store.place()
    role, database = store_migrate.product_state(name)
    path = store.folder() / f"{name}.pass"
    if role and not path.exists():
        raise store.StoreError(f"the role {name} exists, but {path} does not: put the file back, nothing was changed")
    store_migrate.make_product(name, make_password(name))
    print(f"database and role: {name}" + (" (there already)" if role and database else ""))
    print(f"socket folder: {at['run']}\npassword: in {path} (0600)")
    return 0


def _container(stack):
    """What Docker says of the container, or why it cannot say. Never raises."""
    try:
        cid = _run(_compose(stack, "ps", "-aq", "postgres"), "docker compose ps", 20).strip()
        if not cid:
            return "none"
        state = _run(["docker", "inspect", "-f", "{{.State.Status}}, restart {{.HostConfig.RestartPolicy.Name}}", cid], "docker inspect", 20)
        if not state.startswith("running"):
            return state.strip()
        mem = _run(["docker", "stats", "--no-stream", "--format", "{{.MemUsage}}", cid], "docker stats", 20)
        return f"{state.strip()}, memory {mem.split('/')[0].strip()}"
    except store.StoreError as e:
        return str(e)


def _files():
    """(good, text) on the password files of the server's roles (owner and mode, never content) and the socket's folder."""
    bad = []
    with contextlib.suppress(OSError, store.StoreError):
        run = store.place()["run"]
        if os.stat(run).st_mode & 0o077:
            bad.append(f"the socket folder {run} is open to other users: chmod 700 {run}")
    for r in store_schema.LOGINS:
        try:
            store.password(r)
        except store.StoreError as e:
            bad.append(str(e))
    return not bad, "; ".join(bad) or f"{store.folder()}: {len(store_schema.LOGINS)} files, 0600"


def cmd_status(args):
    from . import store_backup
    at, code = store.place(), 0
    print(f"config store: {config.load()['store']}")
    print(f"stack: {at['stack']}\ncontainer: {_container(at['stack'])}")
    try:
        f = store_migrate.facts()
        v = f["version"]
        print(f"server: PostgreSQL {f['server'].split()[0]}, up since {f['since'].astimezone():%Y-%m-%d %H:%M:%S}")
        print(f"socket folder: {at['run']}, TCP: {f['listen'] or 'none'}")
        print(f"schema: version {v}, {f['bytes'] / 1e6:.0f} MB")
        store.check_version(v)
        if store_version.older(v):
            print(f"note: {store_version.older(v)}")
    except store.StoreError as e:
        print(f"problem: {e}")
        code = 1
    good, text = _files()
    print(f"passwords: {text}")
    print(f"backup: {store_backup.state_text()}")
    return code if good else 1


def cmd_store(args):
    if args.store_cmd not in ("status", "check"):
        orch_base.refuse_inside_worker()
    if args.store_cmd == "timers":
        from . import autostart_timers
        return autostart_timers.cmd(args.op)
    if args.store_cmd in ("backup", "check", "drill", "dump"):
        from . import store_backup, store_drill
        fn = getattr(store_drill if args.store_cmd == "drill" else store_backup, f"cmd_{args.store_cmd}")
        return store_backup.by_timer(fn, args) if getattr(args, "timer", False) else fn(args)
    return {"setup": cmd_setup, "start": cmd_start, "status": cmd_status, "migrate": cmd_migrate,
            "product": cmd_product, "import": cli_store_move.cmd_import, "export": cli_store_move.cmd_export, "off": cli_store_move.cmd_off}[args.store_cmd](args)


def cmd_share(args):
    slots = store_people.parse_slots(args.slots)
    if corehome.is_person():             # the password is the core's
        print(boardvouch.send(action="share", slots=args.slots))
        return 0
    w, me = store_people.writer("shares")
    with w.transaction() as tx:
        rows = store_people.set_slots(tx, slots, me)
    print(store_people.slots_text(rows))
    return 0


def doctor_rows(cfg, row):
    """`doctor`: while the store is off one INFO row, without a look at the server or the client; the backup's rows once one was begun."""
    from . import store_backup
    store_freeze.doctor_row(row)
    if not store.enabled(cfg):
        there = (store.folder() / "server.json").exists()
        row("INFO", "store", "off: ccbridge keeps its state in files" + (" (a server is set up: ccbridge store status)" if there else ""))
        store_backup.doctor_rows(cfg, row)
        return
    try:
        f = store_migrate.facts()
        store.check_version(f["version"])
        row("OK", "store", f"PostgreSQL {f['server'].split()[0]}, schema version {f['version']}")
        store_version.doctor_rows(cfg, f["version"], row)
    except store.StoreError as e:
        row("FAIL", "store", str(e))
    good, text = _files()
    row("OK" if good else "FAIL", "store passwords", text)
    store_backup.doctor_rows(cfg, row)


def add_parser(sub):
    p = sub.add_parser("store", help="the PostgreSQL server that can hold ccbridge's state (config store=off: not used)")
    ssub = p.add_subparsers(dest="store_cmd", required=True)
    s = ssub.add_parser("setup", help="install the client, write the server's files and passwords, make the database; safe to repeat")
    s.add_argument("--dir", default=STACK, help="the server's folder (default %(default)s)")
    ssub.add_parser("start", help="start the server's container and wait for it")
    ssub.add_parser("status", help="server, schema version, memory, files; exit 1 when something is wrong")
    ssub.add_parser("migrate", help="bring the tables to this ccbridge's version, after a dump")
    ssub.add_parser("product", help="a database and a role of its own for a product").add_argument("name", metavar="NAME")
    cli_store_move.add_parsers(ssub)
    s = ssub.add_parser("backup", help="take a base backup; starts Barman, and gives it a new place in the server's log when that is lost")
    s.add_argument("--full", action="store_true", help="a full one (else: on Sunday, the first, or when the last is a week old)")
    s.add_argument("--to", metavar="DIR", help="Barman's own folder on the backup disk (remembered)")
    s.add_argument("--drop-oldest", action="store_true", help="take none: remove the oldest full one, to make room")
    more = [s, ssub.add_parser("dump", help="each database and the roles as files for the nightly restic run"),
            ssub.add_parser("drill", help="restore the backup into a temporary folder, compare it with the live server, remove it")]
    for s in more:
        s.add_argument("--timer", action="store_true", help=argparse.SUPPRESS)
    ssub.add_parser("check", help="is the backup in order; exit 1 when a row is not OK")
    ssub.add_parser("timers", help="the nightly backup and dump, the monthly drill").add_argument("op", choices=("install", "uninstall", "status"))
    p.set_defaults(fn=cmd_store)
    p = sub.add_parser("share", help="worker slots per person (store on): show them, or set them with ve=12 bo=12")
    p.add_argument("slots", nargs="*", metavar="PERSON=N"), p.set_defaults(fn=cmd_share)
