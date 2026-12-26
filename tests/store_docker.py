# -*- coding: utf-8 -*-
"""A store of its own in real containers, for the tests of the backup (docs/design/STORE.md 8). `ccbridge store ...` runs as it is; a `docker`
in front of the real one on PATH gives each container `store_cluster`'s labels, so that `sweep_containers` knows whose it is, and a watcher per
container removes it when this process is killed. Nothing of the machine's own store is touched: the project's name comes from the folder."""
import glob
import os
import shutil
import stat
import subprocess
import tempfile
import time

import pytest

import box_hides
import store_cluster
from ccbridge import cli, cli_store, orch_base, store, store_backup

WRAP = r"""#!/bin/sh
case "$1" in
  run) shift; exec {real} run {labels} "$@" ;;
  compose) p=$3; f=$5; shift 5; exec {real} compose -p "$p" -f "$f" -f {over} "$@" ;;
esac
exec {real} "$@"
"""

SWITCH = "SELECT pg_logical_emit_message(true, 'x', repeat('x', 1000)); SELECT pg_switch_wal()"


def why_not():
    """Why these tests cannot run here, or "". In a box also with Docker's socket (a hold): the box has a /tmp of its own, Docker mounts the
    machine's, and makes the folders it does not find there, as root."""
    if box_hides.inside():
        return box_hides.why("needs Docker for real containers: they do not see the box's own /tmp (the logic is tested with a stand-in in test_store_backup.py)")
    if not shutil.which("docker"):
        return "needs Docker for real containers: there is no `docker` here (the logic is tested with a stand-in in test_store_backup.py)"
    r = store_cluster._docker("info", "--format", "{{.ServerVersion}}")
    return "" if r and r.returncode == 0 else "needs Docker for real containers: its server does not answer (the logic is tested with a stand-in)"


class Stack:
    def __init__(self, monkeypatch, conf=()):
        for old in glob.glob("/tmp/ccb-bk-*-*"):              # a killed run's
            if os.lstat(old).st_uid == os.getuid() and not store_cluster._stat(int(old.split("-")[2])):
                shutil.rmtree(old, ignore_errors=True)
        store_cluster.sweep_containers()
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix=f"ccb-bk-{os.getpid()}-", dir="/tmp"))      # a socket's path is short
        self.home, self.stack, self.disk = (os.path.join(self.dir, x) for x in ("h", "s", "disk"))
        self.to = os.path.join(self.disk, "barman")
        self.real, self.capture = shutil.which("docker"), None
        for d in (self.home, self.disk):
            os.mkdir(d, 0o700)
        os.mkdir(os.path.join(self.dir, "bin"))
        labels = store_cluster.labels()
        over = os.path.join(self.dir, "labels.yaml")
        with open(over, "w") as fh:
            fh.write("services:\n" + "".join(f"  {s}:\n    labels:\n" + "".join(f"      - '{x}'\n" for x in labels[1::2]) for s in ("postgres", "barman")))
        path = os.path.join(self.dir, "bin", "docker")
        with open(path, "w") as fh:
            fh.write(WRAP.format(real=self.real, over=over, labels=" ".join(f"'{x}'" for x in labels)))
        os.chmod(path, stat.S_IRWXU)
        client, programs = store_cluster.client(), store_cluster.programs()
        monkeypatch.setenv("PATH", os.path.join(self.dir, "bin") + os.pathsep + os.environ["PATH"])
        monkeypatch.setenv("CCBRIDGE_HOME", self.home)
        with open(os.path.join(self.dir, "bin", "systemctl"), "w") as fh:
            fh.write("#!/bin/sh\nexit 1\n")              # no user systemd: its timers are tested in test_store_backup.py
        os.chmod(fh.name, stat.S_IRWXU)
        monkeypatch.setenv("CCBRIDGE_SYSTEMCTL", fh.name)
        monkeypatch.setattr(store, "client_dir", lambda: client)
        monkeypatch.setattr(cli_store, "programs_dir", lambda: programs)
        monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda *a, **k: None)
        p = cli_store.project(self.stack)
        self.names = [f"{p}-postgres-1", f"{p}-barman-1", p.replace("store-", "store-setup-"), p.replace("store-", "store-drill-")]
        self.watchers = [store_cluster.watch_container(n) for n in self.names]
        try:
            self.ok("setup", "--dir", self.stack)
            if conf:
                with open(os.path.join(self.stack, "postgresql.conf"), "a") as fh:
                    fh.write("\n" + "\n".join(conf) + "\n")
            self.ok("start")
        except BaseException:
            self.close()
            raise

    def close(self):
        for n in self.names:
            subprocess.run([self.real, "rm", "-f", "-v", n], capture_output=True, timeout=60)
        for w in self.watchers:
            w.kill()
            w.wait()
        shutil.rmtree(self.dir, ignore_errors=True)
        left = subprocess.run([self.real, "ps", "-aq"] + [x for n in self.names for x in ("--filter", f"name={n}")], capture_output=True, text=True)
        assert not left.stdout.strip() and not os.path.exists(self.dir)

    def run(self, *argv):
        """`ccbridge store ARGV` in this process. -> (exit code, what it printed)."""
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = cli.main(["store", *argv])
        return code, out.getvalue()

    def ok(self, *argv):
        code, out = self.run(*argv)
        if code:                                # Barman's errors often say no more than "check the log"
            log = subprocess.run([self.real, "logs", "--tail", "40", self.names[1]], capture_output=True, text=True, timeout=60)
            pytest.fail(f"{out}\n--- the log of Barman's container\n{log.stdout}{log.stderr}")
        return out

    def rows(self):
        """{name: (level, text)} of `store check`."""
        return {ln[5:].partition(": ")[0]: (ln[:4].strip(), ln[5:].partition(": ")[2]) for ln in self.run("check")[1].splitlines()}

    def sql(self, text, db="factory"):
        return self.docker("exec", "-i", "-u", "postgres", self.names[0], "psql", "-XAtq", "-v", "ON_ERROR_STOP=1", "-h", "/run/superuser", db,
                           input=text).strip()

    def docker(self, *args, **kw):
        r = subprocess.run([self.real, *args], capture_output=True, text=True, timeout=120, **kw)
        assert r.returncode == 0, r.stderr
        return r.stdout + (r.stderr if args[0] == "logs" else "")

    def said(self):
        """The kinds of the lines written for Ve."""
        import json
        return [json.loads(ln)["kind"] for p in sorted(glob.glob(os.path.join(self.home, "logs", "*", "*.jsonl"))) for ln in open(p, encoding="utf-8")]


def fixture(*conf):
    @pytest.fixture(scope="module")
    def stack():
        if why := why_not():
            pytest.skip(why)
        with pytest.MonkeyPatch.context() as mp:
            s = Stack(mp, conf)
            try:
                yield s
            finally:
                s.close()
    return stack


# --- for the tests of a server and a folder that do not fit: test_store_backup_anew.py, _older.py, _passed.py
def much_log(s):
    for _ in range(12):
        s.sql(SWITCH)
    s.sql("CHECKPOINT")


def begins_anew(s, *argv):
    n = len(s.said())
    out = s.ok("backup", *argv)
    assert ", full, in " in out and s.said()[n:] == ["milestone"], (out, s.said()[n:], s.sql("SELECT pg_walfile_name(pg_current_wal_lsn())"))
    s.ok("backup")
    assert s.said()[n:] == ["milestone"] and s.rows()["log"][1].startswith("followed")
    s.ok("drill")                               # what it copies from here on can be restored


def compose(s, *argv):
    r = subprocess.run(cli_store._compose(s.stack, "--profile", "backup", *argv), capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr


def up(s, ready=lambda s: True):
    """Wait until the server answers and Barman's place is `ready`. -> the place."""
    end = time.monotonic() + 90
    while True:
        try:
            if ready(at := store_backup.slot(s.stack)):
                return at
        except store_backup.store.StoreError as e:
            at = e                              # it is just starting
        assert time.monotonic() < end, at
        time.sleep(1)


def put_back(s, name):
    """`data/` is moved aside, the folder NAME beside the backup takes its place, and only the server is started."""
    compose(s, "stop")
    os.rename(s.stack + "/data", s.disk + "/before-" + name)
    os.rename(s.disk + "/" + name, s.stack + "/data")
    compose(s, "up", "-d", "postgres")
    up(s)
