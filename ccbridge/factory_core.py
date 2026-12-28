# -*- coding: utf-8 -*-
"""The core's own steps, run as its account (`python -m ccbridge.factory_core STEP`; docs/design/STORE.md 5.1 and 8.1). `deploy/factory/switch.sh` calls
them as `factory`, never as root: this file lies in a folder that `factory` can write.

    fill DIR        the pack of `ccbridge factory move` in DIR -> app/, repos/, config.json. Nothing of the server's
    try             each program in app/ is started once
    accept DIR      the passwords and what else is the core's own; DIR goes (it held the passwords too)
    accounts P=A..  who has which Linux account, in the store; says what it changed
    others          exit 1 while anybody but the first person has a task: the way back is closed then
    holder UID NAME whose account that is and whose jobs hold the machine or card NAME, for `ccb-helper`
    dump            the daily dump, by the core's own `pg_dump`
    ready, migrate, look    steps of `factory update`, run with the new version (`factory_update`)
    serve           the core itself (`factory.service`)

Each can be run again: what is there is left as it is. Standard library only."""
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import cli_store, config, corehome, jobs, orch_base, orch_ident, store, store_door_switch, store_factory

FIRST = "ve"
PASSES = 14                         # daily dumps kept
REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}\.git\Z")
BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}\Z")
COMMIT = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?\Z")


def app():
    return config.home() / "app"


def pg_root():
    """PostgreSQL's programs, as the suite uses them."""
    return app() / os.path.basename(cli_store.programs_dir())


def pg_program(name):
    return str(pg_root() / "usr" / "lib" / "postgresql" / "18" / "bin" / name)


def git(args, cwd=None, **kw):
    """git without anybody's settings and without hooks. -> stdout; StoreError with its last line."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", GIT_TERMINAL_PROMPT="0", **kw.pop("env", {}))
    return cli_store._run(["git", "-c", "core.hooksPath=/dev/null", "-c", "protocol.ext.allow=never", *args], f"git {args[0]}", kw.pop("timeout", 600),
                          cwd=str(cwd) if cwd else None, env=env, **kw)


# --- fill, try --------------------------------------------------------------------------------------------------------
def _new_folder(dest, make):
    """`dest` made whole by `make(folder)` or not at all. False: it was there."""
    if dest.is_dir():
        return False
    tmp = dest.with_name(f".{dest.name}.new")
    shutil.rmtree(tmp, ignore_errors=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    make(tmp)
    os.rename(tmp, dest)
    return True


def bare(name, bundle, branch, origin="", ref="", head=""):
    """The bare copy `repos/<name>` from `bundle`, readable for the people, writable for the core alone. False: it was there. `ref`, `head`:
    what the branch is called in the bundle of a person, and the commit it must be."""
    if not REPO.match(name) or not BRANCH.match(branch):
        raise store.StoreError(f"{name!r}, {branch!r}: that is no repository of a pack")

    def make(d):
        git(["init", "-q", "--bare", "--shared=0644", f"--initial-branch={branch}", str(d)])     # what a merge writes later, under `serve`'s umask, too
        git(["-c", "fetch.fsckObjects=true", "fetch", "-q", "--no-tags", str(bundle), f"+{ref or 'refs/heads/' + branch}:refs/heads/{branch}"], d)
        if head and git(["rev-parse", f"refs/heads/{branch}"], d).strip() != head:
            raise store.StoreError(f"what was handed over is not {head[:10]}")
        if origin:
            git(["remote", "add", "origin", origin], d)
        for top, dirs, files in os.walk(d):
            os.chmod(top, 0o755)
            for f in files:
                os.chmod(os.path.join(top, f), 0o644)
    return _new_folder(config.home() / "repos" / name, make)


def mergeq_table():
    d = jobs.read_json(config.home() / "copies.json", {})
    return d if isinstance(d, dict) else {}


def answers():
    d = jobs.read_json(config.home() / "repos" / "index.json", {}).get("answers")
    return d if isinstance(d, dict) else {}


def write_table(repos, said=None):
    """`copies.json`, the core's own, and `repos/index.json` for the people: which copy is whose repository, without folders and addresses.
    `answers`: account -> what the core said to its last order (`factory_repo`)."""
    said = answers() if said is None else said
    corehome.write_open(config.home() / "copies.json", repos, 0o600)            # `switch.sh` fills with umask 022
    p = config.home() / "repos" / "index.json"
    corehome.write_open(p, dict({k: {"dir": r["dir"], "branch": r["branch"]} for k, r in repos.items()}, answers=said))


def answer(account, said):
    write_table(mergeq_table(), dict(answers(), **{account: said}))


def deploy_key(name):
    """The key the core pushes `repos/<name>` with, made once. -> its public half."""
    d = config.home() / "keys"
    d.mkdir(mode=0o700, exist_ok=True)
    p = d / name[:-len(".git")]
    if not p.exists():
        cli_store._run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", f"factory {name}", "-f", str(p)], "ssh-keygen", 60)
    return Path(f"{p}.pub").read_text(encoding="ascii").strip()


def fill(folder, say=print):
    src, home = Path(folder), config.home()
    cfg = jobs.read_json(src / "config.json", None)
    repos = jobs.read_json(src / "repos.json", None)
    if not isinstance(cfg, dict) or not isinstance(repos, dict):
        raise store.StoreError(f"{src} is no pack of `ccbridge factory move`")
    for name in ("run", "logs", "mergeq", "beacon-runs", "private", "store"):
        (home / name).mkdir(mode=0o700, exist_ok=True)
    os.makedirs(home / "repos", exist_ok=True)
    os.chmod(home / "repos", 0o755)
    if not (home / "config.json").exists():
        jobs.write_json(home / "config.json", cfg)
        os.chmod(home / "config.json", 0o600)
        say("  made config.json")
    for p in sorted((src / "app").glob("*")) if (src / "app").is_dir() else ():
        if p.name.startswith((".", "ccbridge")) or p.is_symlink() or not p.is_dir():
            raise store.StoreError(f"{p.name} in the pack is no program's folder")
        if _new_folder(app() / p.name, lambda d, p=p: shutil.copytree(p, d, symlinks=True)):
            say(f"  made app/{p.name}")
    if cli_store.install_client(store.client_dir()):
        say(f"  made {os.path.relpath(store.client_dir(), home)}")
    there = Path(cli_store.programs_dir())              # where a suite looks for them (tests/store_cluster.py)
    if not os.path.lexists(there):
        there.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(pg_root(), there)
    if _new_folder(app() / "venvs" / "suite", _venv):
        say("  made app/venvs/suite")
    for key, r in repos.items():
        if bare(r["dir"], src / "repos" / f"{r['dir']}.bundle", r["branch"], r.get("origin") or ""):
            say(f"  made repos/{r['dir']}")
        if r.get("origin"):
            say(f"  deploy key of {r['dir']} (give it to the host of {r['origin']}, with write access): {deploy_key(r['dir'])}")
    write_table(dict(repos, **mergeq_table()))
    known = {x for k, r in repos.items() for x in (k, os.path.basename(r.get("path") or ""), r["dir"][:-len(".git")])}       # a private one is not named
    more = {k: {n: v for n, v in cfg[k].items() if n in known} if isinstance(cfg[k], dict) else cfg[k] for k in ("merge_queue", "merge_suite", "box") if k in cfg}
    corehome.write_open(home / "repos" / "settings.json", more)     # for `factory join`
    return 0


def _venv(d):
    """Made in its final name's folder: a venv names its own path, so the scripts are not used, only `bin/python`."""
    cli_store._run([sys.executable, "-m", "venv", str(d)], "python3 -m venv (Debian, Ubuntu: sudo apt install python3-venv)", 300)
    wants = config.repo_root() / "deploy" / "factory" / "requirements-suite.txt"
    cli_store._run([str(d / "bin" / "python"), "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "--only-binary", ":all:",
                    "--require-hashes", "-r", str(wants)], "installing the suite's packages with pip", 600)


def try_(say=print):
    """StoreError names the first program that does not run."""
    root = str(app() / "ccbridge")
    for what, argv in (("ccbridge", [sys.executable, "-m", "ccbridge", "--version"]),
                       ("the store's client", [sys.executable, "-c", "from ccbridge import store; store.client()"]),
                       ("the core", [sys.executable, "-c", "import ccbridge.factory_core, ccbridge.graphserver, ccbridge.store_live, ccbridge.mergeq_run"]),
                       ("pg_dump", [pg_program("pg_dump"), "--version"]),
                       ("the suite's Python", [str(app() / "venvs" / "suite" / "bin" / "python"), "-c", "import pytest"]),
                       ("git", ["git", "--version"])):
        cli_store._run(argv, f"trying {what}", 120, cwd=root, env=dict(os.environ, **pg_env()))
        say(f"  runs: {what}")
    return 0


def pg_env():
    """For PostgreSQL's programs: their libraries lie beside them."""
    libs = sorted({str(p.parent) for p in pg_root().glob("**/*-linux-gnu*/*.so*")})
    return {"LD_LIBRARY_PATH": os.pathsep.join(libs)}


# --- accept, accounts, others -------------------------------------------------------------------------------------------
def accept(folder, say=print):
    src, home = Path(folder), config.home()
    if not src.is_dir():
        if (home / "store" / "server.json").exists():
            return 0                                        # it was done before
        raise store.StoreError(f"{src} is not there, and the core has no settings of the server")
    at = jobs.read_json(src / "store" / "server.json", None)
    if not isinstance(at, dict) or not at.get("run"):
        raise store.StoreError("the pack names no server")
    (home / "store").mkdir(mode=0o700, exist_ok=True)
    for p in sorted((src / "store").glob("*.pass")):
        fd = os.open(home / "store" / (p.name + ".new"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as fh:
            fh.write(p.read_text(encoding="ascii"))
        os.rename(home / "store" / (p.name + ".new"), home / "store" / p.name)
    if (src / "public").is_dir() and not (home / "public").is_dir():
        shutil.copytree(src / "public", home / "public")
    jobs.write_json(home / "store" / "server.json", dict(at, home=str(home)))       # last: with it the settings are whole
    shutil.rmtree(src)
    say("  took over the server's settings")
    return 0


def _patient(fn, wait=90.0):
    """`fn()`, asked again for `wait` s while the server is still starting."""
    end = time.monotonic() + wait
    while True:
        try:
            return fn()
        except store.Down:
            if time.monotonic() >= end:
                raise
        time.sleep(1.0)


def accounts(pairs, say=print):
    want = {}
    for x in pairs:
        pid, _, account = x.partition("=")
        if not orch_ident.valid_person(pid) or not corehome.ACCOUNT.match(account):
            raise store.StoreError(f"{x} is no ID=ACCOUNT")
        want[pid] = account

    def go():
        with store.writer(FIRST).transaction() as tx:
            return store_factory.set_accounts(tx, want, FIRST)
    for line in _patient(go):
        say(f"  {line}")
    return 0


def others(say=print):
    """Whose tasks close the way back."""
    def go():
        with store.reader() as r:
            return store_factory.others(r, FIRST)
    rows = _patient(go, 10.0)
    for r in rows:
        say(f"{r['person']} has {r['n']} task(s)")
    return 1 if rows else 0


def holder(uid, name):
    """For `ccb-helper`: whose account `uid` is, and whose jobs hold `name`. One line of JSON."""
    from . import store_people
    def go():
        with store.reader() as r:
            try:
                me, why = store_people.caller(r, int(uid)), None
            except (store.Paused, store.StoreError) as e:
                if isinstance(e, store.Down):
                    raise
                me, why = None, str(e)
            return {"person": me, "why": why, "held": store_factory.holders(r, name)}
    print(json.dumps(_patient(go, 10.0)))
    return 0


# --- dump --------------------------------------------------------------------------------------------------------------
def pg_dump(path):
    """The database of the store as the file `path`: whole or not at all. As `factory`, who may act as the tables' owner."""
    at, tmp = store.place(), f"{path}.tmp"
    env = dict(os.environ, PGPASSFILE=str(_passfile(at)), **pg_env())
    try:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        os.close(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        cli_store._run([pg_program("pg_dump"), "-w", "-h", at["run"], "-U", "factory", "--role=factory_owner", "-Fc", "-f", tmp, at["db"]],
                       "the dump", 1800, env=env)
        with open(tmp, "rb") as fh:
            os.fsync(fh.fileno())
        os.rename(tmp, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
    return path


def _passfile(at):
    """The password for `pg_dump`: in a 0600 file, never in an argument or the environment."""
    p = store.folder() / "pgpass"
    text = f"*:*:*:factory:{store.password('factory')}\n"
    fd = os.open(f"{p}.new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as fh:
        fh.write(text)
    os.rename(f"{p}.new", p)
    return p


def dump_folder():
    d = Path(store.place()["stack"]) / "dump"
    if not d.is_dir():
        raise store.StoreError(f"{d} is not there: switch.sh makes it")
    return d


def dump(say=print):
    d = dump_folder()
    path = d / f"factory-{time.strftime('%Y%m%d')}.dump"
    pg_dump(path)
    for p in sorted(d.glob("factory-????????.dump"))[:-PASSES]:
        p.unlink()
    say(f"dump: {path}")
    return 0


# --- steps of an update, with the new version ----------------------------------------------------------------------------
def ready():
    """What this version needs beside itself is there, and it starts."""
    cli_store.install_client(store.client_dir())
    from . import graphserver, mergeq_run, store_live  # noqa: F401 - that they can be imported is the test
    return 0


def migrate():
    from . import store_migrate
    had, done = store_migrate.migrate()
    print(f"migrated: {had} -> {done}")
    return 0


def look():
    store_factory.look()
    return 0


# --- serve -------------------------------------------------------------------------------------------------------------
def serve():
    if not corehome.is_core():
        raise store.StoreError(f"this account is not the core's (config core: {corehome.account() or 'none'})")
    os.umask(0o077)
    os.environ["PATH"] = f"{app() / 'venvs' / 'suite' / 'bin'}{os.pathsep}{os.environ.get('PATH') or '/usr/bin:/bin'}"      # a suite's `python3`
    from . import factory_loops, graphserver
    factory_loops.start()
    graphserver.serve(str(config.home() / "beacon-runs"))
    return 0


STEPS = {"fill": (fill, 1), "try": (try_, 0), "accept": (accept, 1), "others": (others, 0), "dump": (dump, 0), "serve": (serve, 0), "holder": (holder, 2),
         "ready": (ready, 0), "migrate": (migrate, 0), "look": (look, 0)}


@store_door_switch.as_core
def main(argv):
    try:
        orch_base.refuse_inside_worker()
        if argv and argv[0] == "accounts" and len(argv) > 1:
            return accounts(argv[1:])
        if not argv or argv[0] not in STEPS or len(argv) - 1 != STEPS[argv[0]][1]:
            print(__doc__, file=sys.stderr)
            return 2
        return STEPS[argv[0]][0](*argv[1:])
    except (orch_base.OrchestratorError, OSError, KeyError, TypeError, json.JSONDecodeError) as e:
        print(f"{type(e).__name__}: {e}" if not isinstance(e, orch_base.OrchestratorError) else e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
