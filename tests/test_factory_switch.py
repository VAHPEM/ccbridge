# -*- coding: utf-8 -*-
"""`deploy/factory/switch.sh` without root: a copy of it whose folders lie in a temporary one and whose root programs (accounts, owners, systemd, Docker)
are stand-ins that write down what they were asked. What only root can show (that the rights hold, that the units run) is in `tests/vm/`."""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FILES = ("compose.yaml", "postgresql.conf", "pg_hba.conf")
STANDIN = r'''#!@PY@ -IS
import json, os, subprocess, sys
top, me, args = "@TOP@", os.path.basename(sys.argv[0]), sys.argv[1:]
f = top + "/world.json"
w = json.load(open(f))
def save():
    json.dump(w, open(f + ".new", "w")); os.replace(f + ".new", f)
def real(prog, a):
    p = subprocess.run([prog, *a]); sys.exit(p.returncode)
def own(p):
    p = os.path.normpath(p)
    while p != "/":
        if p in w["owner"]: return w["owner"][p]
        p = os.path.dirname(p)
    return "root:root"
def ident(n, table):
    return next((v for v in table.values() if v["name"] == n), None)
if me != "stat" and me != "getent" and me != "id":
    open(top + "/calls", "a").write(json.dumps([me, *args]) + "\n")
fail = w.get("fail")
if fail and fail in " ".join([me, *args]):
    print("stand-in: told to fail", file=sys.stderr); sys.exit(1)
if me == "id":
    if args == ["-u"]: print(w["uid"])
    elif args[0] == "-nG":
        if args[1] not in w["users"]: sys.exit(1)
        print(" ".join([args[1]] + [g for g, m in w["groups"].items() if args[1] in m]))
    else: print(w["users"][args[1]]["uid"])
elif me == "getent":
    if args[0] == "passwd":
        u = w["users"].get(args[1])
        if not u: sys.exit(2)
        print(f"{args[1]}:x:{u['uid']}:{u['uid']}::{u['home']}:/bin/sh")
    else:
        if args[1] not in w["groups"] and args[1] not in w["users"]: sys.exit(2)
        print(args[1] + ":x:900:")
elif me == "useradd":
    w["users"][args[-1]] = {"uid": 990, "home": args[args.index("--home-dir") + 1]}; save()
elif me == "userdel": del w["users"][args[0]]; [m.remove(args[0]) for m in w["groups"].values() if args[0] in m]; save()
elif me == "groupadd": w["groups"][args[-1]] = []; save()
elif me == "groupdel": del w["groups"][args[0]]; save()
elif me == "gpasswd": w["groups"][args[2]].append(args[1]); save()
elif me == "chown":
    who, paths = [a for a in args if not a.startswith("-")][0], [a for a in args if not a.startswith("-")][1:]
    for p in paths:
        if "R" in args[0]:
            for k in [k for k in w["owner"] if k.startswith(os.path.normpath(p) + "/")]: del w["owner"][k]
        w["owner"][os.path.normpath(p)] = who
    save()
elif me == "stat":
    fmt, p = args[1], args[2]
    if not os.path.lexists(p): sys.exit(1)
    u, g = own(p).split(":")
    num = lambda n: n if n.isdigit() else "0" if n == "root" else str(w["users"].get(n, {"uid": 900})["uid"])
    print(fmt.replace("%a", oct(os.stat(p).st_mode & 0o7777)[2:]).replace("%U", u).replace("%G", g).replace("%u", num(u)).replace("%g", num(g)))
elif me == "runuser":
    argv = args[args.index("env") + 2:]
    while "=" in argv[0]: argv = argv[1:]
    if any("ccbridge.factory_core" in a for a in argv):
        step = argv[argv.index("sh", 2) + 2:]
        if step[0] == "accept": subprocess.run(["rm", "-rf", step[1]])
        if step[0] == "accounts":
            new = [x for x in step[1:] if x not in w["accounts"]]
            w["accounts"] += new; save()
            for x in new: print("  " + x)
        if step[0] == "others" and w["others"]: print("bo has 1 task(s)"); sys.exit(1)
        sys.exit(0)
    sys.exit(subprocess.run(argv).returncode)
elif me == "systemctl":
    unit = args[-1]
    if args[0] in ("is-active", "is-enabled"): sys.exit(0 if unit in w["units"] else 3)
    if args[0] == "restart" and unit == "factory.service":
        import socket
        for n in ("door", "board"):
            p = top + "/run/factory/" + n + ".sock"
            if not os.path.exists(p):
                os.chdir(os.path.dirname(p)); s = socket.socket(socket.AF_UNIX); s.bind(n + ".sock")
    if args[0] in ("enable", "restart"): w["units"] = sorted({*w["units"], unit}); save()
    if args[0] == "disable": w["units"] = [u for u in w["units"] if u != unit]; save()
elif me == "systemd-tmpfiles":
    for line in open(args[-1]):
        if line.startswith("d "): os.makedirs(line.split()[1], exist_ok=True)
elif me == "docker":
    if args[:1] == ["ps"]: print("abc123")
'''


def git(*a, cwd):
    return subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.invalid", *a], cwd=str(cwd), check=True, capture_output=True, text=True).stdout.strip()


class Machine:
    def __init__(self, top):
        self.top = top
        text = (ROOT / "deploy" / "factory" / "switch.sh").read_text()
        text = re.sub(r"(?<![\w.$}/\"])/(srv|backup|var/lib|etc|usr/local|run)/", lambda m: f"{top}/{m[1]}/", text)
        text = text.replace("PATH=/usr/sbin:", f"PATH={top}/bin:/usr/sbin:", 1)
        (top / "admin").mkdir()
        shutil.copytree(ROOT / "deploy" / "factory", top / "admin" / "deploy" / "factory", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(ROOT / "deploy" / "postgres", top / "admin" / "deploy" / "postgres")
        self.sh = top / "admin" / "deploy" / "factory" / "switch.sh"
        self.sh.write_text(text)
        (top / "bin").mkdir()
        one = top / "bin" / "standin"
        one.write_text(STANDIN.replace("@PY@", sys.executable).replace("@TOP@", str(top)))
        one.chmod(0o755)
        for n in ("id", "getent", "useradd", "userdel", "groupadd", "groupdel", "gpasswd", "chown", "stat", "runuser", "systemctl", "systemd-tmpfiles", "docker"):
            (top / "bin" / n).symlink_to(one)
        for d in ("srv/stacks/postgres/data", "srv/stacks/postgres/run", "srv/stacks/postgres/barman", "backup/postgres", "var/lib", "etc/systemd/system", "etc/tmpfiles.d", "etc/systemd/user",
                  "usr/local/bin", "run", "home/anna/.ccbridge", "home/bert"):
            (top / d).mkdir(parents=True)
        stack = top / "srv" / "stacks" / "postgres"
        for f in (*FILES, ".env", "data/PG_VERSION", "barman/Dockerfile"):
            (stack / f).write_text(f"old {f}\n")
        stack.chmod(0o750)
        for h in ("anna", "bert"):
            (top / "home" / h).chmod(0o700)
        users = {n: {"uid": u, "home": str(top / "home" / n)} for n, u in (("anna", 1001), ("bert", 1002))}
        owner = {str(top / "home" / n): f"{n}:{n}" for n in users}
        owner.update({str(stack): "anna:anna", str(top / "backup" / "postgres"): "anna:anna"})
        self.put(uid=0, users=users, groups={"sudo": [], "docker": [], "libvirt": [], "kvm": []}, owner=owner, units=[], accounts=[], others=False)
        self.stack = stack

    def world(self):
        return json.loads((self.top / "world.json").read_text())

    def put(self, **kw):
        old = self.world() if (self.top / "world.json").exists() else {}
        (self.top / "world.json").write_text(json.dumps(dict(old, **kw)))

    def pack(self):
        src, p = self.top / "src", self.top / "home" / "anna" / ".ccbridge" / "factory-move"
        src.mkdir()
        p.mkdir()
        git("init", "-q", "-b", "main", cwd=src)
        (src / "x").write_text("x")
        git("add", "x", cwd=src)
        git("commit", "-q", "-m", "x", cwd=src)
        git("bundle", "create", "-q", str(p / "ccbridge.bundle"), "main", "HEAD", cwd=src)
        (p / "commit").write_text(git("rev-parse", "HEAD", cwd=src) + "\n")
        subprocess.run("sha256sum ./ccbridge.bundle ./commit > MANIFEST.sha256", shell=True, cwd=p, check=True)
        return p

    def run(self, *words):
        with open(self.top / "calls", "w"):
            pass
        p = subprocess.run(["sh", str(self.sh), *words], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=100)
        self.calls = [json.loads(x) for x in (self.top / "calls").read_text().splitlines()]
        return p

    def tree(self):
        """Every path below the machine's folders: its mode and what it holds."""
        out = {}
        for d in ("srv", "backup", "var", "etc", "usr", "run", "home"):
            for top, dirs, files in os.walk(self.top / d):
                for n in dirs + files:
                    p = Path(top) / n
                    out[str(p.relative_to(self.top))] = (os.lstat(p).st_mode, p.read_bytes() if p.is_file() and not p.is_symlink() else None)
        return out


@pytest.fixture
def m(tmp_path):
    if len(str(tmp_path)) > 80:                      # a socket's path is short
        pytest.fail("the temporary folder's path is too long")
    return Machine(tmp_path)


BOTH = ("ve=anna", "bo=bert")


@pytest.mark.parametrize("words, why", [
    ((), "name the people"), (("ve=anna", "bo=nobody1"), "no account nobody1"), (("ve=anna", "bo=anna"), "named twice"), (("ve=anna", "ve=bert"), "named twice"),
    (("ve=an;na",), "no name of an account"), (("VE=anna",), "no id of a person"), (("--force", "ve=anna"), "unknown word"), (("ve=factory",), "no account factory"),
    (("--back", "ve=anna"), "takes no accounts"), (("--back",), "nothing to take back")])
def test_factory_switch_refuses_words_and_changes_nothing(m, words, why):
    before = m.tree()
    p = m.run(*words)
    assert p.returncode == 1 and why in p.stderr, p.stderr
    assert m.tree() == before and m.calls == []


@pytest.mark.parametrize("group", ["sudo", "docker", "libvirt", "kvm"])
def test_factory_switch_refuses_an_account_that_is_as_good_as_root(m, group):
    m.pack()
    m.put(groups=dict(m.world()["groups"], **{group: ["bert"]}))
    before = m.tree()
    p = m.run(*BOTH)
    assert p.returncode == 1 and f"bert is in the group {group}" in p.stderr
    assert m.tree() == before and m.calls == []


def test_factory_switch_refuses_what_is_not_ready(m):
    p = m.run(*BOTH)
    assert p.returncode == 1 and "ccbridge factory move" in p.stderr            # no pack
    m.pack()
    before = m.tree()
    (m.top / "home" / "bert").chmod(0o755)
    assert "open to others" in m.run(*BOTH).stderr
    (m.top / "home" / "bert").chmod(0o700)
    m.put(uid=1000)
    assert "root only" in m.run(*BOTH).stderr
    m.put(uid=0, users=dict(m.world()["users"], factory={"uid": 1005, "home": "/home/factory"}))
    assert "did not make" in m.run(*BOTH).stderr
    assert m.tree() == before


def test_factory_switch_copies_nothing_through_a_link(m):
    """Until the switch the first person writes the server's folder: a link there must not make root hand out what it names."""
    m.pack()
    (m.top / "secret").write_text("root's own\n")
    (m.stack / ".env").unlink()
    (m.stack / ".env").symlink_to(m.top / "secret")
    before = m.tree()
    p = m.run(*BOTH)
    assert p.returncode == 1 and "through a link" in p.stderr, p.stdout + p.stderr
    assert m.tree() == before and m.calls == []


def test_factory_switch_a_dry_run_says_each_step_and_changes_nothing(m):
    m.pack()
    before, world = m.tree(), m.world()
    p = m.run("--dry-run", *BOTH)
    assert p.returncode == 0, p.stderr
    for step in ("useradd", "groupadd", "gpasswd -a bert people", "fill", "chown -hR factory:factory", "factory.service", "ccb-helper.service", "factory-dump.timer", "tmpfiles", "compose up",
                 "dry run: nothing was changed"):
        assert step in p.stdout, (step, p.stdout)
    assert m.tree() == before and m.world() == world
    assert not [c for c in m.calls if c[0] != "docker" or c[1] not in ("ps", "compose")]


def test_factory_switch_back_takes_away_what_was_not_there_before(m):
    import shutil
    m.pack()
    shutil.rmtree(m.stack / "barman")
    p = m.run(*BOTH)
    assert p.returncode == 0 and (m.stack / "barman" / "Dockerfile").is_file(), p.stdout + p.stderr
    p = m.run("--back")
    assert p.returncode == 0 and not (m.stack / "barman").exists(), p.stdout + p.stderr
    assert (m.stack / "compose.yaml").read_text() == "old compose.yaml\n"


def test_factory_switch_twice_and_back(m):
    m.pack()
    (m.top / "usr" / "local" / "bin" / "ccbridge").write_text("an older one\n")
    before = m.tree()
    p = m.run(*BOTH)
    assert p.returncode == 0, p.stdout + p.stderr
    w = m.world()
    assert w["groups"]["people"] == ["factory", "anna", "bert"] and not any(w["groups"][g] for g in ("sudo", "docker", "libvirt", "kvm"))
    assert w["owner"][str(m.stack / "data")] == "factory:factory" and w["owner"][str(m.stack)] == "root:root"
    assert (m.stack / "compose.yaml").read_text() == (ROOT / "deploy" / "postgres" / "compose.yaml").read_text()
    assert oct((m.top / "srv" / "factory-in" / "bert").stat().st_mode)[-4:] == "2750"
    tried = [c[-1] for c in m.calls if "ccbridge.factory_core" in " ".join(c)]
    given = next(i for i, c in enumerate(m.calls) if c[0] == "chown" and str(m.stack / "data") in c)
    assert next(i for i, c in enumerate(m.calls) if c[-1] == "try") < given and tried
    after, owners = m.tree(), m.world()["owner"]

    p = m.run(*BOTH)                                                             # the second run
    assert p.returncode == 0 and "nothing to do" in p.stdout, p.stdout + p.stderr
    assert m.tree() == after and m.world()["owner"] == owners
    assert not [c for c in m.calls if c[0] in ("chown", "useradd", "gpasswd", "docker") or c[:2] in (["systemctl", "restart"], ["systemctl", "enable"])]

    m.put(others=True)
    p = m.run("--back")
    assert p.returncode == 1 and "somebody else has a task" in p.stderr and m.tree() == after
    m.put(others=False)
    p = m.run("--back")
    assert p.returncode == 0, p.stdout + p.stderr
    now = m.tree()
    kept = {k for k in now if re.match(r"srv/factory-was-", k)}
    assert {k: v for k, v in now.items() if k not in kept and k != "usr/local/lib"} == before
    w = m.world()
    assert set(w["users"]) == {"anna", "bert"} and "people" not in w["groups"] and w["owner"][str(m.stack / "data")] == "1001:1001" and w["owner"][str(m.stack)] == "1001:1001"
    assert w["units"] == [] or not [u for u in w["units"] if u.startswith(("factory", "ccb"))]


@pytest.mark.parametrize("fail, given", [("ccbridge.factory_core", False), ("docker compose", True), ("systemd-tmpfiles", True)])
def test_factory_switch_broken_off_it_is_repeated(m, fail, given):
    """A program that does not run: nothing was given away. Later: the same command goes on."""
    m.pack()
    m.put(fail=fail)
    p = m.run(*BOTH)
    assert p.returncode != 0
    assert (str(m.stack / "data") in m.world()["owner"]) is given
    if not given:
        assert "Nothing was given away" in p.stderr and (m.stack / "compose.yaml").read_text() == "old compose.yaml\n"
    m.put(fail=None)
    p = m.run(*BOTH)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "nothing to do" in m.run(*BOTH).stdout


def test_factory_switch_a_way_back_that_broke_off_is_finished_first(m):
    m.pack()
    assert m.run(*BOTH).returncode == 0
    m.put(fail="userdel")
    assert m.run("--back").returncode != 0
    m.put(fail=None)
    assert "finish it with --back" in m.run(*BOTH).stderr
    assert m.run("--back").returncode == 0
    assert "factory" not in m.world()["users"] and (m.stack / "compose.yaml").read_text() == "old compose.yaml\n"


def test_factory_switch_a_further_person_later(m):
    m.pack()
    assert m.run("ve=anna").returncode == 0
    p = m.run(*BOTH)
    assert p.returncode == 0, p.stderr
    assert "bert" in m.world()["groups"]["people"] and ["systemctl", "restart", "user@1002.service"] in m.calls
    assert ["systemctl", "restart", "user@1001.service"] not in m.calls and not [c for c in m.calls if c[0] == "docker"]
    assert "/run/factory-people/bert 2710 bert factory" in (m.top / "etc" / "tmpfiles.d" / "factory.conf").read_text()


def test_factory_switch_a_merge_that_outlives_the_core_keeps_its_tmp(m):
    """The core's stop leaves its merge runner alone (KillMode=process), but takes a PrivateTmp away from it: no box starts without a /tmp."""
    m.pack()
    assert m.run(*BOTH).returncode == 0
    unit = (m.top / "etc" / "systemd" / "system" / "factory.service").read_text()
    assert "KillMode=process" in unit and "PrivateTmp" not in unit and "TemporaryFileSystem=/tmp:mode=1777" in unit


def test_factory_switch_the_units_can_be_read(m, tmp_path):
    """What it writes is what systemd takes: `systemd-analyze verify` names no key or section that is wrong."""
    if not shutil.which("systemd-analyze"):
        pytest.skip("no systemd here")
    m.pack()
    assert m.run(*BOTH).returncode == 0
    for u in ("system/factory.service", "system/ccb-helper.service", "system/factory-dump.service", "system/factory-dump.timer", "user/factory-runner.service"):
        p = subprocess.run(["systemd-analyze", "verify", "--man=no", *(["--user"] if u.startswith("user") else []), str(m.top / "etc" / "systemd" / u)],
                           capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
        assert not re.search(r"Unknown (key|section|lvalue)|Failed to parse|Invalid", p.stderr), p.stderr
