# -*- coding: utf-8 -*-
"""`deploy/factory/switch.sh` without root: a copy of it whose folders lie in a temporary one and whose root programs (accounts, owners, systemd, Docker)
are stand-ins that write down what they were asked. What only root can show (that the rights hold, that the units run) is in `tests/vm/`."""
import ast
import json
import marshal
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FILES = ("compose.yaml", "postgresql.conf", "pg_hba.conf")
# It starts about a hundred times in each test: so it is compiled once, keeps its state as a Python literal and
# loads `json` and `subprocess` only where it needs them
STANDIN = r'''import os, sys
class Late:
    def __init__(self, name): self.name = name
    def __getattr__(self, what): return getattr(__import__(self.name), what)
json, subprocess = Late("json"), Late("subprocess")
top, me, args = "@TOP@", os.path.basename(sys.argv[0]), sys.argv[1:]
f = top + "/world"
w = eval(open(f).read())
def save():
    open(f + ".new", "w").write(repr(w)); os.replace(f + ".new", f)
def real(prog, a):
    os.execvp(prog, [prog, *a])
def own(p):
    p = os.path.normpath(p)
    while p != "/":
        if p in w["owner"]: return w["owner"][p]
        p = os.path.dirname(p)
    return "root:root"
def ident(n, table):
    return next((v for v in table.values() if v["name"] == n), None)
if me != "stat" and me != "getent" and me != "id":
    open(top + "/calls", "a").write(repr([me, *args]) + "\n")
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
    if len(args) == 1:
        for n, u in w["users"].items(): print(f"{n}:x:{u['uid']}:{u.get('gid', u['uid'])}::{u['home']}:/bin/sh")
        sys.exit(0)
    if args[0] == "passwd":
        u = w["users"].get(args[1])
        if not u: sys.exit(2)
        print(f"{args[1]}:x:{u['uid']}:{u.get('gid', u['uid'])}::{u['home']}:/bin/sh")
    else:
        if args[1] not in w["groups"] and args[1] not in w["users"]: sys.exit(2)
        print(args[1] + ":x:900:")
elif me == "useradd":
    w["users"][args[-1]] = {"uid": 990, "home": args[args.index("--home-dir") + 1]}; save()
elif me == "userdel": del w["users"][args[0]]; [m.remove(args[0]) for m in w["groups"].values() if args[0] in m]; save()
elif me == "groupadd": w["groups"][args[-1]] = []; save()
elif me == "groupdel": del w["groups"][args[0]]; save()
elif me == "gpasswd": getattr(w["groups"][args[2]], "remove" if args[0] == "-d" else "append")(args[1]); save()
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
    os.execvp(argv[0], argv)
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
    if args[:1] == ["ps"] and ("barman" not in " ".join(args) or w.get("barman") and ("-a" in args or not w.get("barman_down"))): print("abc123")
    if args[:1] == ["compose"] and "up" in args and args[-1] == "barman": w["barman_down"] = False; save()
    if args[:1] == ["compose"]:                       # what the program would read
        d = os.path.dirname(args[args.index("-f") + 1])
        open(top + "/composed", "a").write(json.dumps([args, *(open(d + "/" + n).read() for n in ("compose.yaml", ".env"))]) + "\n")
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
        code = top / "standin.code"
        code.write_bytes(marshal.dumps(compile(STANDIN.replace("@TOP@", str(top)), "standin", "exec")))
        one.write_text(f"""#!{sys.executable} -IS
import marshal, os, sys
code = 0
try: exec(marshal.loads(open({str(code)!r}, "rb").read()))
except SystemExit as e: code = e.code or 0
sys.stdout.flush(); sys.stderr.flush(); os._exit(code)
""")
        one.chmod(0o755)
        for n in ("id", "getent", "useradd", "userdel", "groupadd", "groupdel", "gpasswd", "chown", "stat", "runuser", "systemctl", "systemd-tmpfiles", "docker"):
            (top / "bin" / n).symlink_to(one)
        for d in ("srv/stacks/postgres/data", "srv/stacks/postgres/run", "srv/stacks/postgres/barman", "backup/postgres/barman", "var/lib", "etc/systemd/system", "etc/tmpfiles.d", "etc/systemd/user",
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
        return ast.literal_eval((self.top / "world").read_text())

    def put(self, **kw):
        old = self.world() if (self.top / "world").exists() else {}
        (self.top / "world").write_text(repr(dict(old, **kw)))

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
        self.calls = [ast.literal_eval(x) for x in (self.top / "calls").read_text().splitlines()]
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
    m.put(fail=fail.replace("STACK", str(m.stack)))
    p = m.run(*BOTH)
    assert p.returncode != 0
    assert (str(m.stack / "data") in m.world()["owner"]) is given
    if not given:
        assert "Nothing was given away" in p.stderr and (m.stack / "compose.yaml").read_text() == "old compose.yaml\n"
    m.put(fail=None)
    p = m.run(*BOTH)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "nothing to do" in m.run(*BOTH).stdout


def composed(m):
    f = m.top / "composed"
    return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []


@pytest.mark.parametrize("fail, lasts", [
    ("docker stop", None), ("chown -h root:root STACK", None), ("chown -hR factory:factory", None), ("app/ccbridge accept", "app/ccbridge others"),
    ("docker compose", None), ("systemd-tmpfiles", "app/ccbridge others"), ("app/ccbridge accounts", "app/ccbridge others"),
    ("systemctl enable factory.service", None), ("systemctl enable ccb-helper.service", None), ("systemctl restart user@1002", None)])
def test_factory_switch_broken_off_it_goes_back(m, fail, lasts):
    """From each step on. Before the core was started once, a server that cannot be asked (`lasts`) does not shut the way."""
    m.pack()
    before = m.tree()
    m.put(fail=fail.replace("STACK", str(m.stack)))
    p = m.run(*BOTH)
    assert p.returncode != 0 and (m.top / "var/lib/ccbridge-switch/owner").exists(), p.stdout + p.stderr
    m.put(fail=lasts)
    p = m.run("--back")
    assert p.returncode == 0, p.stdout + p.stderr
    assert {k: v for k, v in m.tree().items() if not k.startswith("srv/factory-was-") and k != "usr/local/lib"} == before
    w = m.world()
    assert w["owner"][str(m.stack / "data")] == w["owner"][str(m.stack)] == "1001:1001" and set(w["users"]) == {"anna", "bert"}
    assert [x for x in composed(m) if "up" in x[0]][-1][2].startswith("STORE_UID=1001\nSTORE_GID=1001\n")


def test_factory_switch_no_way_back_when_the_core_ran_and_cannot_be_asked(m):
    m.pack()
    m.put(fail="systemctl enable factory.service")
    assert m.run(*BOTH).returncode != 0
    m.put(fail="app/ccbridge others")
    before = m.tree()
    p = m.run("--back")
    assert p.returncode == 1 and "could not be asked" in p.stderr and "up -d postgres" in p.stderr and m.tree() == before


@pytest.mark.parametrize("password", ["own", "link", "none"])
def test_factory_switch_root_starts_nothing_by_a_persons_file(m, password):
    """Until the switch the first person writes .env and compose.yaml, and after --back again: root's `docker compose` never reads theirs."""
    m.pack()
    m.put(barman=True)
    evil = f"STORE_UID=0\nSTORE_GID=0\nSTORE_BACKUP=/etc\nSTORE_BACKUP={m.top}/backup/postgres/barman\nSTORE_BARMAN_PASS=/etc/shadow\nCOMPOSE_FILE=/x\nSTORE_BARMAN_TAG=$(x)\nSTORE_BARMAN_TAG=t1\n"
    (m.stack / ".env").write_text(evil)
    mine = m.top / "home" / "anna" / ".ccbridge" / "store" / "barman.pass"
    mine.parent.mkdir()
    (m.top / "secret").write_text("root's own\n")
    if password == "own":
        mine.write_text("p\n")
    elif password == "link":
        mine.symlink_to(m.top / "secret")
    assert m.run(*BOTH).returncode == 0
    p = m.run("--back")
    assert p.returncode == 0, p.stdout + p.stderr
    ours = (ROOT / "deploy" / "postgres" / "compose.yaml").read_text()
    seen = composed(m)
    assert len(seen) >= 4
    for args, compose, env in seen:
        assert compose == ours, args
        assert re.fullmatch(rf"STORE_UID=(990|1001)\nSTORE_GID=(990|1001)\nCOMPOSE_PROJECT_NAME=ccbridge-store-[0-9a-f]{{12}}\nSTORE_BACKUP={m.top}/backup/postgres/barman\n"
                            rf"STORE_BARMAN_PASS=({m.top}/srv/factory/store/barman.pass|{mine})\nSTORE_BARMAN_TAG=t1(-core)?\n", env), env
        assert "up" not in args or "--force-recreate" in args
    started = [args[-1] for args, _, env in seen if "up" in args and "STORE_UID=1001" in env]
    assert started == (["postgres", "barman"] if password == "own" else ["postgres"])
    assert ("THE BACKUP WAS NOT STARTED" in p.stdout) is (password != "own")
    # put back as it was; it was the person's before it had its mode, so that no setuid program was root's in between
    assert (m.stack / ".env").read_text() == evil and (m.stack / "compose.yaml").read_text() == "old compose.yaml\n"
    given = [c for c in m.calls if c[0] == "chown" and c[2] == "1001:1001"]
    assert ["chown", "-hR", "1001:1001", f"{m.top}/var/lib/ccbridge-switch/files/barman"] in given and not [c for c in given if c[3].startswith(f"{m.stack}/barman")]


def test_factory_switch_the_backup_goes_on_in_its_own_folder(m):
    """Barman on another folder begins an empty catalogue, and says nothing: refused before a change, or not started and said."""
    m.pack()
    m.put(barman=True)
    (m.stack / ".env").write_text("STORE_BACKUP=/mnt/other\n")
    before = m.tree()
    p = m.run(*BOTH)
    assert p.returncode == 1 and "another folder" in p.stderr and m.tree() == before
    assert not [c for c in m.calls if c[0] in ("chown", "useradd", "docker")]
    right = m.top / "backup" / "postgres" / "barman"
    (m.stack / ".env").write_text(f"STORE_BACKUP={right}\n")
    (m.top / "elsewhere").mkdir()
    right.rmdir()
    right.symlink_to(m.top / "elsewhere")
    for words in (BOTH, ("--back",)):
        p = m.run(*words)
        assert p.returncode == 0 and "THE BACKUP WAS NOT STARTED" in p.stdout, p.stdout + p.stderr
    assert not [a for a, _, _ in composed(m) if "barman" in a]


@pytest.mark.parametrize("fail", ["systemctl daemon-reload", "chown -hR root:root SRV", "chmod 0700 SRV", "mv -T SRV", "rm -rf IN", "userdel"])
def test_factory_switch_back_broken_off_late_and_repeated(m, fail):
    """The server's folder is the first person's again by then: root takes it back before it writes in it. The core's old home is root's alone at the
    end, and the last line names it."""
    m.pack()
    assert m.run(*BOTH).returncode == 0
    for n in ("chmod", "mv", "rm"):                         # the real program, unless it is told to fail
        one = m.top / "bin" / n
        words = fail.replace("SRV", f"{m.top}/srv/factory").replace("IN", f"{m.top}/srv/factory-in")
        one.write_text(f'#!/bin/sh\n[ ! -e "{m.top}/broken" ] || case "{n} $*" in "{words}"*) exit 1 ;; esac\nexec /usr/bin/{n} "$@"\n')
        one.chmod(0o755)
    (m.top / "broken").touch()
    m.put(fail=fail.replace("SRV", f"{m.top}/srv/factory"))
    assert m.run("--back").returncode != 0
    assert m.world()["owner"][str(m.stack)] == "1001:1001"
    (m.top / "broken").unlink()
    m.put(fail=None)
    p = m.run("--back")
    assert p.returncode == 0, p.stdout + p.stderr
    kept = list((m.top / "srv").glob("factory-was-*"))
    assert len(kept) == 1 and f"is in {kept[0]}." in p.stdout and oct(kept[0].stat().st_mode & 0o7777) == "0o700"
    owner = m.world()["owner"]                              # the stand-in's table does not follow a `mv`
    assert owner[f"{m.top}/srv/factory"] == "root:root" and owner[str(m.stack)] == "1001:1001"
    taken = m.calls.index(["chown", "-h", "root:root", str(m.stack)])
    given = m.calls.index(["chown", "-h", "1001:1001", str(m.stack)])
    assert taken < m.calls.index(["chown", "-h", "1001:1001", f"{m.top}/var/lib/ccbridge-switch/env"]) < given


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
    conf = m.top / "etc" / "tmpfiles.d" / "factory.conf"
    assert "/run/factory-people/bert 2710 bert factory" in conf.read_text()

    w = m.world()                                           # a third one: everybody is named, or nothing happens
    carl = m.top / "home" / "carl"
    carl.mkdir(mode=0o700)
    m.put(users=dict(w["users"], carl={"uid": 1003, "home": str(carl)}), owner=dict(w["owner"], **{str(carl): "carl:carl"}))
    before, world = m.tree(), m.world()
    for noted in (True, False):                             # broken off before it was noted: the folders' file tells it too
        if not noted:
            (m.top / "var/lib/ccbridge-switch/people.d/bert").unlink()
            before = m.tree()
        p = m.run("ve=anna", "cy=carl")
        assert p.returncode == 1 and "bert has a place here and is not named" in p.stderr, p.stdout + p.stderr
        assert m.tree() == before and m.world() == world
    assert m.run(*BOTH, "cy=carl").returncode == 0
    assert all(f"/run/factory-people/{a} 2710 {a} factory" in conf.read_text() for a in ("anna", "bert", "carl"))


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
        said = verified(m, u)
        assert not wrong_in(said, m), said


def verified(m, u, *more):
    """Without a runtime folder `--user` reads no unit at all, and says nothing wrong of it."""
    p = subprocess.run(["systemd-analyze", "verify", "--man=no", *(["--user"] if u.startswith("user") else []), *(str(m.top / "etc" / "systemd" / x) for x in (u, *more))],
                       capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60, env=dict(os.environ, XDG_RUNTIME_DIR=str(m.top / "run")))
    assert "Failed to initialize manager" not in p.stderr, p.stderr
    return p.stderr


def wrong_in(said, m):
    """What `systemd-analyze verify` finds wrong in the files of this machine; the distribution's own units are not ours to judge."""
    return [ln for ln in said.splitlines() if f"{m.top}/etc/systemd/" in ln and re.search(r"Unknown (key|section|lvalue)|Failed to parse|Invalid", ln)]


@pytest.mark.parametrize("u", ["system/factory.service", "system/factory-dump.timer", "user/factory-runner.service"])
def test_factory_switch_a_wrong_key_in_our_unit_is_found(m, u):
    if not shutil.which("systemd-analyze"):
        pytest.skip("no systemd here")
    m.pack()
    assert m.run(*BOTH).returncode == 0
    f = m.top / "etc" / "systemd" / u
    f.write_text(f.read_text().replace("[Install]", "NoSuchKey=1\n\n[Install]", 1))
    said = verified(m, u)
    assert len(wrong_in(said, m)) == 1 and "NoSuchKey" in wrong_in(said, m)[0], said
    assert not wrong_in("/usr/lib/systemd/user/spice-vdagent.service:9: Unknown key 'X' in section [Service], ignoring.\n", m)


# --- the backup, and who is taken out ----------------------------------------------------------------------------------------------------
NOT = "THE BACKUP WAS NOT STARTED"


@pytest.fixture
def mb(m):
    """The machine with a backup: Barman's folder, and two of other parts beside it."""
    m.pack()
    m.backup = m.top / "backup" / "postgres"
    m.right = m.backup / "barman"
    for n in ("products", "watch"):
        (m.backup / n).mkdir(mode=0o755)
        (m.backup / n / "file").write_text(n)
    (m.right / "store").mkdir()
    m.right.chmod(0o700)
    m.backup.chmod(0o700)
    (m.stack / ".env").write_text("STORE_BARMAN_TAG=t1\n")
    store = m.top / "home" / "anna" / ".ccbridge" / "store"
    store.mkdir()
    (store / "barman.pass").write_text("p\n")
    m.put(barman=True)
    return m


def mode(p):
    return oct(p.stat().st_mode & 0o7777)


def beside(m):
    return {k: v for k, v in m.tree().items() if k.startswith(("backup/postgres/products", "backup/postgres/watch"))}


def owners(m):
    return {k[len(str(m.backup)):]: v for k, v in m.world()["owner"].items() if k.startswith(str(m.backup))}


def can_fail(m, words):
    """The real program, unless `broken` is there and it is called with these words."""
    n, _, rest = words.partition(" ")
    if n == "chown":
        m.put(fail=words)
        return
    one = m.top / "bin" / n
    one.write_text(f'#!/bin/sh\n[ ! -e "{m.top}/broken" ] || [ "$*" != "{rest}" ] || exit 1\nexec /usr/bin/{n} "$@"\n')
    one.chmod(0o755)
    (m.top / "broken").touch()


def mend(m):
    m.put(fail=None)
    (m.top / "broken").unlink(missing_ok=True)


def handed_over(m):
    assert owners(m) == {"": "root:1001", "/barman": "factory:factory"} and (mode(m.backup), mode(m.right)) == ("0o1770", "0o700")


def given_back(m):
    assert owners(m) == {"": "1001:1001", "/barman": "1001:1001"} and (mode(m.backup), mode(m.right)) == ("0o700", "0o700")


def test_factory_switch_backup_only_its_own_folder_and_no_siblings(mb):
    m = mb
    siblings = beside(m)
    p = m.run("--dry-run", *BOTH)
    assert p.returncode == 0 and f"chown -hR factory:factory {m.right}" in p.stdout and "backup build barman" in p.stdout, p.stdout + p.stderr
    p = m.run(*BOTH)
    assert p.returncode == 0 and NOT not in p.stdout, p.stdout + p.stderr
    handed_over(m)
    assert not [c for c in m.calls if c[0] == "chown" and "R" in c[1] and str(m.backup) in c[3:]]
    # the folder above is root's before the one that changes hands is touched: nobody puts a link there in between
    # and it is root's itself until its mode is set
    at = [m.calls.index(["chown", *a]) for a in (["-h", "root:1001", str(m.backup)], ["-h", "root:root", str(m.right)], ["-hR", "factory:factory", str(m.right)])]
    assert at == sorted(at)
    unit = (m.top / "etc/systemd/system/factory.service").read_text()
    assert f"\nTemporaryFileSystem={m.backup}:ro\nBindPaths=-{m.right}\n" in unit
    assert "nothing to do" in m.run(*BOTH).stdout
    p = m.run("--back")
    assert p.returncode == 0 and NOT not in p.stdout, p.stdout + p.stderr
    given_back(m)
    assert beside(m) == siblings
    assert [a[-1] for a, _, env in composed(m) if "up" in a and "STORE_UID=1001" in env] == ["postgres", "barman"]


@pytest.mark.parametrize("words", ["chown -h root:1001 B", "chmod 1770 B", "chown -h root:root B/barman", "chown -hR factory:factory B/barman", "chmod 0700 B/barman"])
@pytest.mark.parametrize("on", ["again", "back"])
def test_factory_switch_backup_siblings_when_it_broke_off(mb, words, on):
    m = mb
    siblings = beside(m)
    can_fail(m, words.replace("B", str(m.backup), 1))
    assert m.run(*BOTH).returncode != 0
    mend(m)
    if on == "again":
        p = m.run(*BOTH)
        assert p.returncode == 0, p.stdout + p.stderr
        handed_over(m)
    p = m.run("--back")
    assert p.returncode == 0, p.stdout + p.stderr
    given_back(m)
    assert beside(m) == siblings


@pytest.mark.parametrize("words", ["chown -h root:root B/barman", "chown -hR 1001:1001 B/barman", "chmod 700 B/barman", "chown -h 1001:1001 B", "chmod 700 B"])
def test_factory_switch_backup_siblings_when_back_broke_off(mb, words):
    m = mb
    siblings = beside(m)
    assert m.run(*BOTH).returncode == 0
    can_fail(m, words.replace("B", str(m.backup), 1))
    assert m.run("--back").returncode != 0
    mend(m)
    p = m.run("--back")
    assert p.returncode == 0, p.stdout + p.stderr
    given_back(m)
    assert beside(m) == siblings


@pytest.mark.parametrize("fail", ["backup build barman", "--force-recreate barman"])
def test_factory_switch_barman_does_not_start_and_stops_nothing(mb, fail):
    m = mb
    m.put(fail=fail, barman_down=True)
    p = m.run(*BOTH)
    assert p.returncode == 0 and "\ndone. " in p.stdout, p.stdout + p.stderr
    assert NOT in p.stdout and re.search(rf"docker compose -p ccbridge-store-\w+ -f {m.stack}/compose.yaml --profile backup up -d --build barman", p.stdout)
    assert "factory.service" in m.world()["units"]
    m.put(fail=None)                                        # the next call tries it again, and once it runs there is nothing to do
    p = m.run(*BOTH)
    assert p.returncode == 0 and NOT not in p.stdout and m.world()["barman_down"] is False, p.stdout + p.stderr
    handed_over(m)
    assert "nothing to do" in m.run(*BOTH).stdout
    m.put(fail=fail)
    p = m.run("--back")
    assert p.returncode == 0 and "\ndone. " in p.stdout and NOT in p.stdout and "with: ccbridge store backup" in p.stdout, p.stdout + p.stderr
    given_back(m)
    assert "factory" not in m.world()["users"] and (m.stack / ".env").read_text() == "STORE_BARMAN_TAG=t1\n"


def test_factory_switch_backup_disk_is_away(mb):
    """Neither way is shut by it, and what is left to do is said; the core's unit makes no folder on the disk below."""
    m = mb
    shutil.move(m.backup, m.top / "disk")
    m.put(barman_down=True)
    p = m.run(*BOTH)
    assert p.returncode == 0 and NOT in p.stdout and "this same command" in p.stdout, p.stdout + p.stderr
    assert "BindPaths" not in (m.top / "etc/systemd/system/factory.service").read_text()
    shutil.move(m.top / "disk", m.backup)
    p = m.run(*BOTH)
    assert p.returncode == 0 and NOT not in p.stdout and "BindPaths" in (m.top / "etc/systemd/system/factory.service").read_text(), p.stdout + p.stderr
    handed_over(m)
    shutil.move(m.backup, m.top / "disk")
    p = m.run("--back")
    assert p.returncode == 0 and NOT in p.stdout and "WAS NOT GIVEN BACK" in p.stdout, p.stdout + p.stderr
    shutil.move(m.top / "disk", m.backup)
    by_hand(m, re.search(r"as root: (.*)", p.stdout)[1])
    given_back(m)


@pytest.mark.parametrize("words", [BOTH, ("--back",)])
def test_factory_switch_backup_no_mode_through_a_link(mb, words):
    """The first person puts a link in the place of `barman/` whenever it is theirs after a `chown`: what it leads to keeps its mode."""
    m = mb
    if words != BOTH:
        m.right.chmod(0o4755)                               # any mode they like: root notes it
        assert m.run(*BOTH).returncode == 0
    prog = m.top / "etc" / "program"
    prog.write_text("x")
    prog.chmod(0o755)
    one = m.top / "bin" / "chown"
    keep = one.resolve()
    one.unlink()
    (m.top / "bin" / "kept").mkdir()
    (m.top / "bin" / "kept" / "chown").symlink_to(keep)
    one.write_text(f"""#!{sys.executable} -IS
import json, os, subprocess, sys
r = subprocess.run(["{m.top}/bin/kept/chown", *sys.argv[1:]]).returncode
own, w = "{m.right}", eval(open("{m.top}/world").read())["owner"]
if w.get(own, w["{m.backup}"]) in ("1001:1001", "anna:anna", "root:1001") and not os.path.islink(own):
    os.rename(own, "{m.backup}/away"); os.symlink("{prog}", own)
sys.exit(r)
""")
    one.chmod(0o755)
    m.run(*words)
    assert m.right.is_symlink() and mode(prog) == "0o755"


def test_factory_switch_backup_disk_comes_between_two_ways_back(mb):
    m = mb
    assert m.run(*BOTH).returncode == 0
    shutil.move(m.backup, m.top / "disk")
    m.put(fail="systemctl daemon-reload")
    assert m.run("--back").returncode != 0
    shutil.move(m.top / "disk", m.backup)
    m.put(fail=None)
    p = m.run("--back")
    assert p.returncode == 0 and NOT in p.stdout and "with: ccbridge store backup" in p.stdout, p.stdout + p.stderr
    given_back(m)


def test_factory_switch_backup_folder_that_was_opened_is_shut_again(mb):
    m = mb
    assert m.run(*BOTH).returncode == 0
    m.put(owner=dict(m.world()["owner"], **{str(m.backup): "anna:1001"}))       # what admin.sh of the products did
    m.backup.chmod(0o700)
    p = m.run(*BOTH)
    assert p.returncode == 0 and "LOOK AT" not in p.stdout, p.stdout + p.stderr
    handed_over(m)
    assert "nothing to do" in m.run(*BOTH).stdout
    m.put(owner=dict(m.world()["owner"], **{str(m.right): "anna:anna"}))        # another folder was put there meanwhile
    p = m.run(*BOTH)
    assert "LOOK AT" in p.stdout and "as it should be: see" in p.stdout and "nothing to do" not in p.stdout, p.stdout
    m.put(barman_down=True)                                 # then it is handed over, and that is said too
    assert "LOOK AT" in m.run(*BOTH).stdout
    handed_over(m)


def test_factory_switch_backup_folder_with_the_setgid_bit_is_shut_for_good(mb):
    """`chmod 1770` keeps the bit on a folder. Then each run changed it again, and admin.sh, which looks for 1770, did not know it."""
    m = mb
    m.backup.chmod(0o2700)
    assert mode(m.backup) == "0o2700"
    assert m.run(*BOTH).returncode == 0
    assert mode(m.backup) == "0o1770"
    assert "nothing to do" in m.run(*BOTH).stdout
    assert m.run("--back").returncode == 0
    assert mode(m.backup) == "0o2700"                       # and it is as it was before


def opened(m):
    m.put(owner=dict(m.world()["owner"], **{str(m.backup): "anna:1001"}))
    m.backup.chmod(0o700)


@pytest.mark.parametrize("what", ["link", "nothing"])
def test_factory_switch_backup_folder_is_shut_whatever_lies_in_it_round7(mb, what):
    m = mb
    assert m.run(*BOTH).returncode == 0
    opened(m)
    m.right.rename(m.backup / "away")
    if what == "link":
        m.right.symlink_to(m.top / "home" / "anna")
    for _ in range(2):                                      # the second run finds it shut, and still does not say that all is well
        p = m.run(*BOTH)
        assert p.returncode == 0 and "LOOK AT" in p.stdout and "disk" in p.stdout and "nothing to do" not in p.stdout, p.stdout + p.stderr
        assert owners(m)[""] == "root:1001" and mode(m.backup) == "0o1770"
    assert "something is not as it should be" in p.stdout


def test_factory_switch_backup_folder_that_was_roots_is_put_back_round7(mb):
    m = mb
    m.put(owner=dict(m.world()["owner"], **{str(m.backup): "root:root", str(m.right): "anna:anna"}))
    m.backup.chmod(0o755)
    assert m.run(*BOTH).returncode == 0
    opened(m)
    p = m.run(*BOTH)
    assert p.returncode == 0 and "LOOK AT" not in p.stdout, p.stdout + p.stderr
    assert owners(m) == {"": "root:0", "/barman": "factory:factory"} and mode(m.backup) == "0o755"
    assert "nothing to do" in m.run(*BOTH).stdout


def test_factory_switch_backup_late_way_back_breaks_off_inside_chown_round7(mb):
    """A `chown -R` that does the folder first and then breaks off: the next --back does all of it again."""
    m = mb
    assert m.run(*BOTH).returncode == 0
    shutil.move(m.backup, m.top / "disk")
    m.put(fail="systemctl daemon-reload")
    assert m.run("--back").returncode != 0
    shutil.move(m.top / "disk", m.backup)
    m.put(fail=f"chown -hR 1001:1001 {m.right}")
    assert m.run("--back").returncode != 0
    m.put(fail=None, owner=dict(m.world()["owner"], **{str(m.right): "1001:1001", str(m.right / "store"): "factory:factory"}))
    p = m.run("--back")
    assert p.returncode == 0, p.stdout + p.stderr
    given_back(m)                                           # nothing in it is somebody else's


@pytest.mark.parametrize("folder, done", [("1770 0 1001", True), ("1770 1001 1001", False), ("770 0 1001", False), ("755 0 0", False), ("700 1005 1005", True)])
def test_factory_switch_products_leave_the_folder_shut_round7(tmp_path, folder, done):
    """`deploy/products/admin.sh`, run again after the switch by the administrator (1005), who is not the first person (1001)."""
    text = (ROOT / "deploy/products/admin.sh").read_text()
    a, u, g = folder.split()
    stat = f"""stat() {{ local f=${{2//%a/{a}}}; f=${{f//%u/{u}}}; echo "${{f//%g/{g}}}"; }}\n"""
    head = f"DUMPS={tmp_path} OWNER=1005 GROUP=1005\n" + stat
    p = subprocess.run(["bash", "-c", head + re.search(r"^is_folder\(\).*$", text, re.M)[0] + "\nis_folder"], stdin=subprocess.DEVNULL, timeout=30)
    assert (p.returncode == 0) is done


TIMERS = ["factory-backup.timer", "factory-drill.timer"]


def test_factory_switch_roots_timers_for_copy_and_drill_come_and_go(mb):
    before = mb.tree()
    dry = mb.run("--dry-run", *BOTH)
    assert dry.returncode == 0 and all(t in dry.stdout for t in TIMERS) and mb.tree() == before
    assert mb.run(*BOTH).returncode == 0
    lib, units = mb.top / "usr/local/lib/ccb-helper/ccb-backup.py", mb.top / "etc/systemd/system"
    assert lib.read_bytes() == (ROOT / "deploy/factory/ccb-backup.py").read_bytes() and mode(lib) == "0o755"
    assert ["chown", "root:root"] in [c[:2] for c in mb.calls if c[-1].startswith(str(lib))]
    assert set(TIMERS) <= set(mb.world()["units"])
    for name in ("backup", "drill"):
        text = (units / f"factory-{name}.service").read_text()
        # root's own file with fixed words: no shell, no other file that names something, nothing of the core's or a person's
        assert re.findall(r"^Exec.*", text, re.M) == [f"ExecStart=/usr/bin/python3 -I {lib} {name}"]
        assert not re.search(r"EnvironmentFile|User=|srv/factory|home/|%", text), text
        assert "Persistent=true" in (units / f"factory-{name}.timer").read_text()
    again = mb.run(*BOTH)
    assert again.returncode == 0 and "nothing to do" in again.stdout, again.stdout
    copies = mb.top / "var/lib/ccb-backup"                      # what a run leaves
    copies.mkdir()
    (copies / "state.json").write_text("{}")
    back = mb.run("--back")
    assert back.returncode == 0, back.stdout + back.stderr
    for name in ("backup", "drill"):
        off, stop = (next(i for i, c in enumerate(mb.calls) if c == ["systemctl", *w]) for w in (["disable", "--now", f"factory-{name}.timer"], ["stop", f"factory-{name}.service"]))
        assert off < stop < next(i for i, c in enumerate(mb.calls) if c[:2] == ["docker", "stop"])
    assert not copies.exists() and not lib.parent.exists() and not list(units.glob("factory*")) and not set(TIMERS) & set(mb.world()["units"])


def test_factory_switch_no_backup_no_timers_of_root(m):
    m.pack()
    assert m.run(*BOTH).returncode == 0
    assert not set(TIMERS) & set(m.world()["units"]) and not list((m.top / "etc/systemd/system").glob("factory-drill*"))


def test_factory_switch_without_a_backup_the_way_to_the_timers(mb):
    """STORE.md 8.1, "Switched without a backup": the same words bring none; back, a backup, and the switch anew do."""
    units = lambda: set(TIMERS) & set(mb.world()["units"])       # noqa: E731
    mb.put(barman=False)
    for words in (BOTH, BOTH, ("--back",)):
        p = mb.run(*words)
        assert p.returncode == 0 and not units(), p.stdout + p.stderr
    mb.put(barman=True)                                           # the first person's `ccbridge store backup`
    mb.put(owner={k: v.replace("1001", "anna") for k, v in mb.world()["owner"].items()})        # the real stat names the account of a number
    shutil.rmtree(mb.top / "src")
    shutil.rmtree(mb.top / "home" / "anna" / ".ccbridge" / "factory-move")       # `ccbridge factory move --back` takes the pack away
    mb.pack()                                                     # `ccbridge factory move` anew
    p = mb.run(*BOTH)
    assert p.returncode == 0 and units() == set(TIMERS), p.stdout + p.stderr


def test_factory_switch_an_older_switch_gets_the_timers_by_the_same_words(mb):
    """An installation from before them: the second call brings them and leaves the server alone."""
    assert mb.run(*BOTH).returncode == 0
    for name in ("backup", "drill"):
        for kind in ("service", "timer"):
            (mb.top / f"etc/systemd/system/factory-{name}.{kind}").unlink()
    (mb.top / "usr/local/lib/ccb-helper/ccb-backup.py").unlink()
    mb.put(units=[u for u in mb.world()["units"] if u not in TIMERS])
    p = mb.run(*BOTH)
    assert p.returncode == 0 and set(TIMERS) <= set(mb.world()["units"]), p.stdout + p.stderr
    assert not [c for c in mb.calls if c[0] == "useradd" or c[0] == "chown" and c[-1].startswith((str(mb.top / "srv"), str(mb.backup))) or c[:2] in (["docker", "stop"], ["docker", "compose"])]


def test_factory_switch_without_its_backup_program_nothing_begins(mb):
    (mb.sh.parent / "ccb-backup.py").unlink()
    before = mb.tree()
    p = mb.run(*BOTH)
    assert p.returncode == 1 and "ccb-backup.py is missing" in p.stderr and mb.tree() == before


def test_factory_switch_roots_backup_units_can_be_read(mb):
    """All four in one look: systemd names the file of each line that it does not know."""
    if not shutil.which("systemd-analyze"):
        pytest.skip("no systemd here")
    assert mb.run(*BOTH).returncode == 0
    units = [f"system/factory-{n}.{k}" for n in ("backup", "drill") for k in ("service", "timer")]
    said = verified(mb, *units)
    assert not wrong_in(said, mb), said
    for u in units:
        f = mb.top / "etc" / "systemd" / u
        f.write_text(f.read_text() + "\n[Unit]\nNoSuchKey=1\n")
    said = verified(mb, *units)
    assert all(any(f"{u}:" in ln and "NoSuchKey" in ln for ln in wrong_in(said, mb)) for u in units), said


def by_hand(m, commands):
    subprocess.run(["sh", "-ec", commands], check=True, env={"PATH": f"{m.top}/bin:/usr/bin:/bin"}, stdin=subprocess.DEVNULL, timeout=60)


def test_factory_switch_the_first_person_is_never_taken_out(mb):
    m = mb
    assert m.run(*BOTH).returncode == 0
    p = m.run("bo=bert")
    assert p.returncode == 1 and "anna is the first person" in p.stderr and "take anna out" not in p.stderr, p.stderr


def test_factory_switch_backup_folder_is_opened_to_nobody_else(mb):
    m = mb
    before = m.tree()
    users = m.world()["users"]
    m.put(users=dict(users, bert=dict(users["bert"], gid=1001)))
    p = m.run(*BOTH)
    assert p.returncode == 1 and "not theirs alone" in p.stderr and m.tree() == before
    m.put(users=users, owner=dict(m.world()["owner"], **{str(m.backup): "root:root", str(m.right): "anna:anna"}))
    m.backup.chmod(0o755)                                   # root's own already: it stays as it is
    assert m.run(*BOTH).returncode == 0
    assert owners(m) == {"": "root:root", "/barman": "factory:factory"} and mode(m.backup) == "0o755"


@pytest.mark.parametrize("why", ["deleted", "docker"])
def test_factory_switch_somebody_is_taken_out(mb, why):
    """An account that has a place and may not have it any more: the refusal says what the administrator does, and that opens the switch again."""
    m = mb
    assert m.run(*BOTH).returncode == 0
    w = m.world()
    if why == "deleted":
        del w["users"]["bert"]
        w["groups"]["people"].remove("bert")
    else:
        w["groups"]["docker"].append("bert")
    m.put(**w)
    for words in (BOTH, BOTH[:1]):                          # named or not
        p = m.run(*words)
        assert p.returncode == 1 and "To take bert out for good" in p.stderr, p.stderr
    by_hand(m, re.search(r"8\.1\): (.*); then this command", p.stderr)[1])
    p = m.run("ve=anna")
    assert p.returncode == 0, p.stdout + p.stderr
    assert "bert" not in (m.top / "etc/tmpfiles.d/factory.conf").read_text() and "bert" not in m.world()["groups"]["people"]
    assert not os.path.exists(m.top / "srv/factory-in/bert") and "nothing to do" in m.run("ve=anna").stdout
