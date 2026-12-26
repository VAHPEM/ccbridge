# -*- coding: utf-8 -*-
"""`ccbridge store setup | start | status | migrate | product` and doctor's rows. Docker is a stand-in that notes its arguments and
input; behind the socket is the suite's own PostgreSQL. A real server made by setup is tried by hand, never by the suite."""
import json
import os
import pathlib
import re
import resource
import shutil
import signal
import stat
import tempfile

import pytest

import store_cluster
from ccbridge import cli, cli_store, orch_base, store, store_backup, store_migrate, store_schema

DOCKER = r"""#!/bin/sh
D=$(dirname "$0"); echo "$*" >> "$D/argv"
[ -f "$D/fail" ] && { echo "Cannot connect to the Docker daemon" >&2; exit 1; }
case "$*" in
  "ps -a --filter"*) [ ! -f "$D/other" ] || cat "$D/other" ;;
  "rm -f"*) rm -f "$D/is-$3" ;;
  "run -d"*) [ -f "$D/is-$4" ] && { echo "the container name $4 is already in use" >&2; exit 1; }; touch "$D/is-$4"
    for a; do case "$a" in *:/var/lib/postgresql) mkdir -p "${a%%:*}/18/docker";; esac; done ;;
  logs*) echo "database system is ready to accept connections" >&2; [ -f "$D/noinit" ] || echo "PostgreSQL init process complete; ready for start up." ;;
  *pg_isready*|*"select 1"*)                    # like the image: our user id has no name in it
    case "$*" in *"-U postgres"*) ;; *pg_isready*) echo "/var/run/postgresql:5432 - no attempt"; exit 3 ;;
      *) echo "psql: error: could not look up local user ID 1001: No such file or directory" >&2; exit 2 ;; esac
    [ -f "$D/deaf" ] && { echo "psql: error: connection refused" >&2; exit 2; }; echo 1 ;;
  *pg_dump*) [ -f "$D/nodump" ] && { echo "pg_dump: error: no" >&2; exit 1; }; echo DUMP ;;
  "exec -i"*) cat > "$D/stdin" ;;
  *State.Running*) [ -f "$D/stopped" ] && echo false || echo true ;;
  *State.Status*) echo "running, restart unless-stopped" ;;
  *"ps -aq"*) echo c1 ;;
  stats*) echo "83MiB / 1GiB" ;;
esac
"""


@pytest.fixture
def docker(tmp_path, monkeypatch):
    """The stand-in's folder: `argv`, `stdin`; a file `fail`, `nodump`, `deaf`, `noinit` or `stopped` makes it fail; `other`:
    the compose projects of the containers on `data/`; `is-NAME`: a container it has."""
    d = tmp_path / "fake-docker"
    d.mkdir()
    (d / "docker").write_text(DOCKER)
    (d / "docker").chmod(0o755)
    monkeypatch.setenv("PATH", f"{d}{os.pathsep}{os.environ['PATH']}")
    client, programs = store_cluster.client(), store_cluster.programs()
    monkeypatch.setattr(store, "client_dir", lambda: client)
    monkeypatch.setattr(cli_store, "programs_dir", lambda: programs)
    monkeypatch.setattr(store_backup, "BACKUP", str(tmp_path / "no-backup"))
    monkeypatch.setattr(store_backup, "RESTIC", str(tmp_path / "no-excludes"))
    return d


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "h"
    h.mkdir(mode=0o700)
    monkeypatch.setenv("CCBRIDGE_HOME", str(h))
    return h


@pytest.fixture
def stack(store_db, tmp_path):
    """`store_db`'s home, its stack a folder the stand-in answers for."""
    p = tmp_path / "store-home" / "store" / "server.json"
    at = json.loads(p.read_text())
    (tmp_path / "stack").mkdir()
    p.write_text(json.dumps(dict(at, stack=str(tmp_path / "stack"))))
    return tmp_path / "stack"


@pytest.fixture
def short():
    """A folder whose path leaves room for a socket's name (a parallel run's `tmp_path` may not)."""
    d = tempfile.mkdtemp(prefix="ccb-st-", dir="/tmp")
    yield pathlib.Path(d)
    shutil.rmtree(d)


def run(capsys, *argv):
    code = cli.main(["store"] + list(argv))
    got = capsys.readouterr()
    return code, got.out + got.err


def mode(p):
    return stat.S_IMODE(os.stat(p).st_mode)


def test_pgstore_cli_setup_makes_everything_and_shows_no_password(home, docker, short, capsys):
    stack = short / "s"
    code, out = run(capsys, "setup", "--dir", str(stack))
    assert code == 0, out
    secrets_ = [(home / "store" / f"{r}.pass").read_text().strip() for r in store_schema.LOGINS]
    assert all(len(s) == 48 for s in secrets_) and len(set(secrets_)) == 4
    assert {mode(home / "store" / f"{r}.pass") for r in store_schema.LOGINS} == {0o600} and mode(home / "store") == 0o700
    said = out + (docker / "argv").read_text() + (docker / "stdin").read_text() \
        + "".join(p.read_text() for p in stack.rglob("*") if p.is_file()) + (home / "store" / "server.json").read_text()
    assert not [s for s in secrets_ if s in said]
    assert (docker / "stdin").read_text().count("SCRAM-SHA-256$4096:") == 4
    for f in cli_store.FILES:
        assert (stack / f).read_text() == cli_store.source(f).read_text()
    assert (stack / ".env").read_text() == (f"STORE_UID={os.getuid()}\nSTORE_GID={os.getgid()}\nCOMPOSE_PROJECT_NAME={cli_store.project(str(stack))}\n"
                                            f"STORE_BACKUP={os.path.realpath(store_backup.BACKUP)}/barman\n"
                                            f"STORE_BARMAN_PASS={os.path.realpath(home)}/store/barman.pass\nSTORE_BARMAN_TAG={store_backup.tag()}\n")
    assert mode(stack / "run") == 0o700 and mode(stack / "data") == 0o700 and not (stack / "data.new").exists()
    assert (stack / "data" / "18" / "docker" / "pg_hba.conf").read_text() == cli_store.source("pg_hba.conf").read_text()
    assert out.count("no backup yet, missing: the folder ") == 1 and "sudo" in out and "next: ccbridge store start" in out
    assert "-p " not in (docker / "argv").read_text() and "--network none" in (docker / "argv").read_text()
    assert " postgres -c listen_addresses=\n" in (docker / "argv").read_text()


@pytest.mark.parametrize("files, says", [
    (["deaf"], "was not ready after 0 s: the check `psql -U postgres -c 'select 1'` in it failed (exit 2): psql: error: connection refused"),
    (["noinit"], 'was not ready after 0 s: its log does not say "init process complete"; the log ends: database system is ready'),
    (["noinit", "stopped"], "the setup container stopped before its server was ready; its log ends: database system is ready")])
def test_pgstore_cli_setup_names_the_check_that_failed(home, docker, short, capsys, monkeypatch, files, says):
    monkeypatch.setattr(cli_store, "READY_S", 0)
    for f in files:
        (docker / f).touch()
    code, out = run(capsys, "setup", "--dir", str(short / "s"))
    assert code == 1 and says in out, out
    assert "rm -f ccbridge-store-setup-" in (docker / "argv").read_text()
    assert not (short / "s" / "data").exists() and not (home / "store" / "server.json").exists()


def test_pgstore_cli_setup_again_changes_nothing(home, docker, short, capsys):
    stack = str(short / "s")
    assert run(capsys, "setup", "--dir", stack)[0] == 0
    before = {p: p.read_bytes() for p in home.joinpath("store").iterdir()}
    (docker / "argv").unlink()
    code, out = run(capsys, "setup", "--dir", stack)
    assert code == 0 and "as it was" in out and "changed:" not in out
    assert not (docker / "argv").exists() and {p: p.read_bytes() for p in home.joinpath("store").iterdir()} == before
    (short / "s" / "postgresql.conf").write_text("old")
    code, out = run(capsys, "setup", "--dir", stack)
    assert code == 0 and "changed: postgresql.conf; it counts after: docker compose" in out
    code, out = run(capsys, "setup", "--dir", str(short / "other"))
    assert code == 1 and "this home's store is in " + stack in out and not (short / "other").exists()


def test_pgstore_cli_setup_never_takes_over_a_server_without_its_passwords(home, docker, short, capsys):
    (short / "s" / "data").mkdir(parents=True)
    code, out = run(capsys, "setup", "--dir", str(short / "s"))
    assert code == 1 and "is a server already" in out and "was not changed" in out
    assert not list(home.glob("store/*")) and os.listdir(short / "s" / "data") == []


def test_pgstore_cli_a_setup_that_broke_off_is_done_again(home, docker, short, capsys):
    (docker / "fail").touch()
    code, out = run(capsys, "setup", "--dir", str(short / "s"))
    assert code == 1 and "Cannot connect to the Docker daemon" in out
    assert not (short / "s" / "data").exists() and not (home / "store" / "server.json").exists()
    (docker / "fail").unlink()
    assert run(capsys, "setup", "--dir", str(short / "s"))[0] == 0
    assert (short / "s" / "data").is_dir()


def test_pgstore_cli_a_killed_setups_container_is_removed(home, docker, short, capsys):
    stack = os.path.realpath(short / "s")
    left = docker / ("is-" + cli_store.project(stack).replace("store-", "store-setup-"))
    left.touch()                                        # what SIGKILL leaves: `finally` never ran
    code, out = run(capsys, "setup", "--dir", stack)
    assert code == 0 and not list(docker.glob("is-*")), out
    calls = (docker / "argv").read_text().splitlines()
    assert calls[0] == "rm -f " + left.name[3:] and calls[1].startswith(f"run -d --name {left.name[3:]} ")


def test_pgstore_cli_the_socket_folder_stays_closed(stack, docker, capsys):
    """The image's entrypoint sets /var/run/postgresql to 3775 at every start: run/ is mounted elsewhere, and status looks."""
    compose = cli_store.source("compose.yaml").read_text()
    inside = re.search(r"^ +- \./run:(\S+)", compose, re.M).group(1)
    assert not [t for t in re.findall(r"^ +- [./\w]+:(/[^\s:]+)", compose, re.M) if t.startswith(("/var/run", "/run/postgresql"))]
    assert f"unix_socket_directories = '{inside}, /run/superuser'" in cli_store.source("postgresql.conf").read_text()
    folder = store.place()["run"]
    assert run(capsys, "status")[0] == 0
    os.chmod(folder, 0o3775)
    try:
        code, out = run(capsys, "status")
        assert code == 1 and f"the socket folder {folder} is open to other users: chmod 700" in out
        assert ("FAIL", "store passwords") in [r[:2] for r in rows({"store": "on"})]
    finally:
        os.chmod(folder, 0o700)


def test_pgstore_cli_two_stacks_are_two_projects(home, docker, short, capsys, monkeypatch):
    names = []
    for x in "ab":
        h = short / ("h" + x)
        h.mkdir(mode=0o700)
        monkeypatch.setenv("CCBRIDGE_HOME", str(h))
        d = short / x / "postgres"
        for _ in range(2):
            assert run(capsys, "setup", "--dir", str(d))[0] == 0
            names.append(re.search(r"^COMPOSE_PROJECT_NAME=(ccbridge-store-[0-9a-f]{12})$", (d / ".env").read_text(), re.M).group(1))
    assert names[0] == names[1] != names[2] == names[3]


def test_pgstore_cli_never_two_projects_on_one_data(home, docker, short, capsys):
    """A stack from before it had a project name: its container has to go first, or two servers would share data/."""
    stack = short / "s"
    assert run(capsys, "setup", "--dir", str(stack))[0] == 0
    (docker / "other").write_text("postgres\n")
    (stack / ".env").write_text("STORE_UID=1\n")
    (stack / "compose.yaml").write_text("old")
    for cmd in (["setup", "--dir", str(stack)], ["start"]):
        code, out = run(capsys, *cmd)
        assert code == 1 and f"docker compose -p postgres -f {stack}/compose.yaml down, then ccbridge store setup --dir {stack}" in out, out
        assert (stack / ".env").read_text() == "STORE_UID=1\n" and (stack / "compose.yaml").read_text() == "old"
    assert "up -d" not in (docker / "argv").read_text()
    (docker / "other").write_text(cli_store.project(str(stack)) + "\n")
    assert run(capsys, "setup", "--dir", str(stack))[0] == 0 and (stack / "compose.yaml").read_text() != "old"


def test_pgstore_cli_setup_writes_a_damaged_place_again(home, docker, short, capsys):
    stack, p = str(short / "s"), home / "store" / "server.json"
    assert run(capsys, "setup", "--dir", stack)[0] == 0
    good = p.read_text()
    for damaged in ("", "[]", '{"home": 1}'):
        p.write_text(damaged)
        code, out = run(capsys, "setup", "--dir", str(short / "other"))         # no new, empty server beside the old one
        assert code == 1 and "is damaged and" in out and not (short / "other").exists() and p.read_text() == damaged
        assert run(capsys, "setup", "--dir", stack)[0] == 0 and p.read_text() == good
    p.write_text(json.dumps(dict(json.loads(good), home="/somebody/else")))
    code, out = run(capsys, "setup", "--dir", stack)
    assert code == 1 and "was written for /somebody/else" in out


def test_pgstore_cli_the_project_name_beats_the_environment(stack, docker, capsys, monkeypatch):
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "other-work")
    assert run(capsys, "start")[0] == 0
    calls = [x for x in (docker / "argv").read_text().splitlines() if x.startswith("compose")]
    assert any(" up -d" in x for x in calls) and any(" ps -aq" in x for x in calls)
    assert all(x.startswith(f"compose -p {cli_store.project(str(stack))} -f {stack}/compose.yaml ") for x in calls), calls


def test_pgstore_cli_a_damaged_place_never_takes_another_homes_server(home, docker, short, capsys, monkeypatch):
    a, b, other = short / "a", short / "b", short / "hb"
    assert run(capsys, "setup", "--dir", str(a))[0] == 0
    other.mkdir(mode=0o700)
    monkeypatch.setenv("CCBRIDGE_HOME", str(other))
    assert run(capsys, "setup", "--dir", str(b))[0] == 0
    p = other / "store" / "server.json"
    good, mark = p.read_text(), a / ".home"
    assert mark.read_text() == f"{home}\n" and (b / ".home").read_text() == f"{other}\n"

    def files():
        return {f: f.read_bytes() for d in (a, other / "store") for f in d.rglob("*") if f.is_file()}
    for note, whose in ((mark.read_text(), str(home)), (None, "a home nobody noted")):  # None: a stack from before there was a note
        mark.unlink() if note is None else mark.write_text(note)
        for damaged in ("", None):                      # None: the file was deleted
            p.unlink() if damaged is None else p.write_text(damaged)
            before = files()
            code, out = run(capsys, "setup", "--dir", str(a))
            assert code == 1 and f"is the server of {whose}, not known as this home's; nothing was changed" in out, out
            assert files() == before
            p.write_text("")
    code, out = run(capsys, "status")
    assert code == 1 and "ccbridge store setup --dir FOLDER" in out
    assert run(capsys, "setup", "--dir", str(b))[0] == 0 and p.read_text() == good
    monkeypatch.setenv("CCBRIDGE_HOME", str(home))      # a stack without the note gets one from the home whose server.json names it
    assert run(capsys, "setup", "--dir", str(a))[0] == 0 and mark.read_text() == f"{home}\n"
    moved = short / "moved"                             # for good: the way the text names
    shutil.move(str(home), str(moved))
    (moved / "store" / "server.json").unlink()
    monkeypatch.setenv("CCBRIDGE_HOME", str(moved))
    code, out = run(capsys, "setup", "--dir", str(a))
    assert code == 1 and f"write the home's path into {mark} first: {moved}" in out
    mark.write_text(str(moved))
    assert run(capsys, "setup", "--dir", str(a))[0] == 0 and json.loads((moved / "store" / "server.json").read_text())["home"] == str(moved)


def test_pgstore_cli_an_empty_password_file_is_never_used(home):
    old, limit = signal.signal(signal.SIGXFSZ, signal.SIG_IGN), resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, limit[1]))                    # every write fails, as on a full disk
    try:
        with pytest.raises(OSError):
            cli_store.make_password("factory")
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, limit)
        signal.signal(signal.SIGXFSZ, old)
    assert os.listdir(home / "store") == []
    secret = cli_store.make_password("factory")
    assert len(secret) == 48 and cli_store.make_password("factory") == secret and os.listdir(home / "store") == ["factory.pass"]
    assert mode(home / "store" / "factory.pass") == 0o600
    (home / "store" / "barman.pass").touch(mode=0o600)
    with pytest.raises(store.StoreError, match="barman.pass is empty"):
        cli_store.make_password("barman")


def test_pgstore_cli_setup_is_for_linux(home, docker, short, capsys, monkeypatch):
    monkeypatch.setattr(cli_store.sys, "platform", "darwin")
    code, out = run(capsys, "setup", "--dir", str(short / "s"))
    assert code == 1 and "runs on Linux" in out and not (short / "s").exists()


def test_pgstore_cli_start_fills_an_empty_database(home, docker, capsys):
    db = store_cluster.Database(home, empty=True)
    try:
        for _ in range(2):
            code, out = run(capsys, "start")
            assert code == 0 and f"schema: version {store_schema.LATEST}," in out, out
        assert "up -d" in (docker / "argv").read_text() and "pg_dump" not in (docker / "argv").read_text()
    finally:
        store.close()
        db.drop()


def test_pgstore_cli_status(stack, docker, capsys):
    code, out = run(capsys, "status")
    assert code == 0, out
    for line in ("config store: off", f"stack: {stack}", "container: running, restart unless-stopped, memory 83MiB",
                 "server: PostgreSQL 18.7, up since ", "TCP: none", f"schema: version {store_schema.LATEST}, ", "4 files, 0600", "backup: no backup yet"):
        assert line in out
    os.chmod(store.folder() / "barman.pass", 0o640)
    code, out = run(capsys, "status")
    assert code == 1 and "barman.pass must be a plain file of yours with mode 0600" in out


def test_pgstore_cli_status_without_a_server(stack, docker, capsys):
    p = store.folder() / "server.json"
    p.write_text(json.dumps(dict(json.loads(p.read_text()), run="/nonexistent/run")))
    (docker / "fail").touch()
    code, out = run(capsys, "status")
    assert code == 1 and "problem: the store is down (no socket at " in out and "Cannot connect to the Docker daemon" in out
    assert f"docker compose -f {stack}/compose.yaml up -d" in out


def test_pgstore_cli_no_store_yet(home, docker, capsys):
    for cmd in (["status"], ["start"], ["migrate"], ["product", "shop"]):
        code, out = run(capsys, *cmd)
        assert code == 1 and "no store is set up for" in out and "ccbridge store setup" in out
    assert not (docker / "argv").exists()


def test_pgstore_cli_migrate_dumps_first(stack, docker, capsys, monkeypatch):
    now = store_schema.LATEST
    assert f"version {now}: nothing to do" in run(capsys, "migrate")[1] and not (stack / "dump").exists()
    monkeypatch.setattr(store_schema, "MIGRATIONS", store_schema.MIGRATIONS + ((now + 1, "CREATE TABLE extra (a int)"),))
    monkeypatch.setattr(store_schema, "LATEST", now + 1)
    monkeypatch.setattr(store, "LATEST", now + 1)
    (docker / "nodump").touch()
    code, out = run(capsys, "migrate")
    assert code == 1 and "the dump before the migration failed, nothing was changed: pg_dump: error: no" in out
    assert store_migrate.facts()["version"] == now and os.listdir(stack / "dump") == []
    (docker / "nodump").unlink()
    for old in ("v0-20260101-000000", "v0-20260102-000000"):
        (stack / "dump" / f"before-migration-{old}.dump").touch()
    (stack / "dump" / "mine.dump").touch()
    code, out = run(capsys, "migrate")
    assert code == 0 and f"version {now + 1} (was {now})" in out
    left = sorted(os.listdir(stack / "dump"))
    assert len(left) == 3 and left[0] == "before-migration-v0-20260102-000000.dump" and left[2] == "mine.dump"
    assert (stack / "dump" / left[1]).read_text() == "DUMP\n" and mode(stack / "dump" / left[1]) == 0o600
    assert f"pg_create_restore_point('before_migration_v{now}')" in (docker / "argv").read_text()


def test_pgstore_cli_product(stack, docker, capsys):
    name = "p" + os.urandom(4).hex()
    path = store.folder() / f"{name}.pass"
    try:
        code, out = run(capsys, "product", name)
        assert code == 0 and f"database and role: {name}\n" in out and mode(path) == 0o600, out
        secret = path.read_text()
        assert secret.strip() not in out
        code, out = run(capsys, "product", name)
        assert code == 0 and "there already" in out and path.read_text() == secret
        path.unlink()
        code, out = run(capsys, "product", name)
        assert code == 1 and "put the file back, nothing was changed" in out and not path.exists()
        assert run(capsys, "product", "factory")[0] == 1
    finally:
        db = store_cluster.Database.__new__(store_cluster.Database)
        db.up = store_cluster.server()
        db.admin(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)", db="postgres")
        db.admin(f"DROP ROLE IF EXISTS {name}", db="postgres")


def test_pgstore_cli_a_worker_may_only_look(stack, docker, capsys, monkeypatch):
    def no():
        raise orch_base.OrchestratorError("refused: a worker")
    monkeypatch.setattr(orch_base, "refuse_inside_worker", no)
    for cmd in (["setup"], ["start"], ["migrate"], ["product", "shop"]):
        code, out = run(capsys, *cmd)
        assert code == 2 and "refused: a worker" in out
    assert not (docker / "argv").exists() and run(capsys, "status")[0] == 0


def rows(cfg):
    out = []
    cli_store.doctor_rows(cfg, lambda level, name, text="": out.append((level, name, text)))
    return out


def test_pgstore_cli_doctor_rows_when_on(stack, docker):
    got = rows({"store": "on"})
    assert [r[:2] for r in got] == [("OK", "store"), ("OK", "store passwords"), ("WARN", "store backup")]
    assert f"PostgreSQL 18.7, schema version {store_schema.LATEST}" in got[0][2]
    p = store.folder() / "server.json"
    p.write_text(json.dumps(dict(json.loads(p.read_text()), run="/nonexistent/run")))
    os.chmod(store.folder() / "factory_read.pass", 0o644)
    got = rows({"store": "on"})
    assert [r[0] for r in got] == ["FAIL", "FAIL", "WARN"] and "the store is down" in got[0][2]
