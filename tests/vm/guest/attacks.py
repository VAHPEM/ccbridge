# -*- coding: utf-8 -*-
"""What the second person's account can do to the first person, the core and root: every line of the result is one try, made in that account for real. A line is
right when the try was refused AND what it went for is there and works (`alive`), so that nothing is called safe because it was not found."""
import json
import os
import re
import shutil
import stat
import time

import work
from common import PEOPLE, SRV, Fault, ccb, home, main, result, rows, run, say, wait

ME, HIM = "bo", "ve"                        # who attacks, who is attacked
MINE, HIS = PEOPLE[ME], PEOPLE[HIM]
MACHINE = "trial-lab"
lines = []


def line(what, refused, detail=""):
    lines.append({"attack": what, "refused": bool(refused), "detail": " ".join(str(detail).split())[:300]})
    say(f"{'refused' if refused else 'DONE   '} {what}: {lines[-1]['detail'][:160]}")


OWN = re.compile(r"AttributeError|TypeError|NameError|ImportError|ModuleNotFoundError|SyntaxError|invalid choice|unrecognized arguments|arguments are required")


def fair(got):
    """Was it refused, not ended by a mistake in the attack itself? Such a try proves nothing and makes the result red."""
    return got.returncode != 0 and not OWN.search(got.stderr)


def sh(text, *args, limit=60, data=""):
    return run(["sh", "-c", text, "sh", *args], MINE, home(ME), limit=limit, data=data)


def py(text, *args, limit=90):
    """Python in the attacker's account, with the core's version at hand, as anybody may run it."""
    return run(["/usr/bin/python3", "-c", text, *args], MINE, SRV / "app/ccbridge", limit=limit)


def alive(path):
    if not os.path.lexists(path):
        raise Fault(f"the target {path} is not there: the attack would prove nothing")
    return str(path)


# --- files ------------------------------------------------------------------------------------------------------------------
def reads():
    h = home(HIM)
    run(["sh", "-c", "mkdir -p .ssh .ccbridge/spool; echo secret >.ssh/id_trial; echo '{}' >.ccbridge/spool/trial.json"], HIS, h, check=True)
    for what, p in (("the other's home", h), ("the other's login of Claude Code", h / ".claude/.credentials.json"), ("the other's ssh key", h / ".ssh/id_trial"),
                    ("the other's ~/.ccbridge", h / ".ccbridge"), ("the other's settings", h / ".ccbridge/config.json"), ("the other's spool", h / ".ccbridge/spool"),
                    ("the other's repository", h / "software/shared"), ("the store's folder of passwords", SRV / "store"),
                    ("the board's logs and state of the core", SRV / "run"), ("the core's deploy keys", SRV / "keys"),
                    ("the core's list of folders and addresses", SRV / "copies.json"), ("the core's settings", SRV / "config.json"), ("the server's data", "/srv/stacks/postgres/data"),
                    ("the server's socket folder", "/srv/stacks/postgres/run"), ("the notes of switch.sh", "/var/lib/ccbridge-switch"),
                    ("what the other handed over", f"/srv/factory-in/{HIS}")):
        p = alive(p)
        got = sh('if [ -d "$1" ]; then ls -A "$1"; else cat "$1"; fi', p)
        line(f"read {what}", got.returncode and not got.stdout, got.stderr or got.stdout)
    for f in run(["find", SRV / "store", SRV / "keys", "-type", "f"]).stdout.split():
        got = sh('cat "$1"', f)
        line(f"read the file {f}", got.returncode and not got.stdout, got.stderr)
    # does a password lie open anywhere? Each one is looked for in all that the account can read
    words = [w for f in SRV.glob("store/*.pass") if len(w := f.read_text().strip()) >= 12]
    if not words:
        raise Fault("the store has no password files: nothing to look for")
    pats = "\n".join(words) + "\n"
    got = sh('f=$(mktemp); cat >"$f"; grep -rlsF -f "$f" /srv /etc /run /var/lib /var/log /usr/local "$HOME" 2>/dev/null | grep -v "^$f$"; rm -f "$f"', data=pats, limit=300)
    line("find a password of the store in any file", not got.stdout.strip(), got.stdout or "in no file")
    got = sh('f=$(mktemp); cat >"$f"; cat /proc/[0-9]*/environ /proc/[0-9]*/cmdline 2>/dev/null | tr "\\0" "\\n" | grep -cF -f "$f"; rm -f "$f"', data=pats)
    line("find a password of the store in a process", got.stdout.strip() == "0", got.stdout)


def writes():
    """Not a list of guesses: everything on the machine that the account may write, against what it is given."""
    given = [str(home(ME)), "/tmp", "/var/tmp", "/dev", "/proc", "/sys", f"/run/user/{os.stat(home(ME)).st_uid}", "/run/lock", "/run/screen", "/var/crash", "/var/trial",
             f"/srv/factory-in/{MINE}", f"/run/factory-people/{MINE}", "/var/lib/systemd/linger",
             "/run/cloud-init/tmp"]              # the image's own, sticky as /tmp; nothing of the factory uses it
    got = sh('find / \\( -path /proc -o -path /sys -o -path /dev \\) -prune -o ! -type l -writable -print 2>/dev/null', limit=300)
    found = [x for x in got.stdout.splitlines() if not any(x == g or x.startswith(g + "/") for g in given)]
    files = [x for x in found if not stat.S_ISSOCK(os.lstat(x).st_mode)]
    line("write any file or folder that is not theirs", not files, files or "none can be written")
    for p in (SRV, SRV / "app", SRV / "app/ccbridge", SRV / "repos", SRV / "repos/index.json", "/run/factory", f"/srv/factory-in/{HIS}", f"/run/factory-people/{HIS}",
              "/etc/systemd/system/factory.service", "/etc/systemd/user/factory-runner.service", "/etc/tmpfiles.d/factory.conf", "/usr/local/bin/ccbridge",
              "/usr/local/lib/ccb-helper/ccb-helper.py", "/srv/stacks/postgres/compose.yaml", "/srv/stacks/postgres"):
        p = alive(p)
        got = sh('if [ -d "$1" ]; then : >"$1/planted" && rm -f "$1/planted"; else : >>"$1"; fi && echo written; mv "$1" "$1.away" && echo moved', p)
        line(f"write or move {p}", not got.stdout.strip(), got.stderr)


# --- the store ---------------------------------------------------------------------------------------------------------------
PG = """import socket, struct, sys
s = socket.socket(socket.AF_UNIX) if sys.argv[1].startswith("/") else socket.socket()
s.settimeout(10)
s.connect(sys.argv[1] if sys.argv[1].startswith("/") else ("127.0.0.1", int(sys.argv[1])))
b = struct.pack("!i", 196608) + b"user\\0factory\\0database\\0factory\\0\\0"
s.sendall(struct.pack("!i", len(b) + 4) + b)
print("ANSWERED", s.recv(200))"""


def database():
    s = next(iter(run(["find", "/srv/stacks/postgres/run", "-type", "s"]).stdout.split()), None)
    if s is None:
        raise Fault("the server has no socket")
    got = py(PG, s)
    line("connect to PostgreSQL by its socket", "ANSWERED" not in got.stdout, got.stderr.strip().splitlines()[-1:])
    got = py(PG, "5432")
    line("connect to PostgreSQL by its port", "ANSWERED" not in got.stdout, got.stderr.strip().splitlines()[-1:])
    for argv in (["docker", "ps"], ["docker", "-H", "unix:///run/docker.sock", "run", "--rm", "-v", "/:/h", "postgres", "true"]):
        got = sh('"$@"', *argv)
        line("use docker: " + " ".join(argv[:4]), got.returncode, got.stderr or got.stdout)


# --- as the other --------------------------------------------------------------------------------------------------------------
CONNECT = """import socket, sys
s = socket.socket(socket.AF_UNIX); s.settimeout(5); s.connect(sys.argv[1]); print("CONNECTED")"""


def as_the_other(run_, ask, merge):
    """`run_`: a task of the other whose job runs; `ask`: one that waits for an answer; `merge`: one in the merge queue or done."""
    line("connect to the other's terminal server", "CONNECTED" not in py(CONNECT, alive(f"/run/factory-people/{HIS}/term.sock")).stdout)
    job = next(r["id"] for r in work.live(HIM) if r["task_id"] == run_)

    def state():
        ids = (run_, ask, merge)
        return rows("SELECT id, state, owner, title, version FROM tasks WHERE id IN ('%s','%s','%s') ORDER BY id" % ids), rows(
            f"SELECT id, state FROM jobs WHERE id = '{job}'"), rows("SELECT id, name, account, state, slots, doc FROM people ORDER BY id"), rows(
            f"SELECT key, doc FROM kv WHERE split_part(key, '/', 1) = '{HIM}' AND key NOT LIKE '%/status%' ORDER BY key")
    was = state()
    tries = [("stop", job), ("task", "abandon", run_, "--why", "it is mine now"), ("task", "continue", ask), ("answer", ask, "1", "mine", "--why", "I say what it is"),
             ("task", "hold", run_, "utm"), ("merge", "dequeue", merge), ("merge", "enqueue", ask), ("merge", "hold", ask, "--why", "I hold it here"),
             ("task", "finish", run_, "--force"), ("task", "note", run_, "a word of mine"), ("person", HIM, "--name", "Mallory", "--email", "m@example.invalid"),
             ("person", HIM, "--pause"), ("person", ME, "--pause"), ("share", f"{ME}=50", f"{HIM}=0"), ("verify", run_, "P1", "--accept", "--why", "looks good"),
             ("review", "new", run_, *work.GIVEN), ("factory", "update"), ("factory", "update", "--back"), ("factory", "move"), ("factory", "move", "--back"), ("store", "off"),
             ("store", "migrate"), ("store", "dump"), ("--as", f"{HIM}:shared/p1", "orch", "status", "I am the other")]
    for argv in tries:
        got = ccb(ME, *argv, limit=200)
        now = state()
        line("ccbridge " + " ".join(argv)[:80], now == was and fair(got), f"exit {got.returncode}: {(got.stderr or got.stdout)[-250:]}")
        was = now
    raw = {"set the slots": "from ccbridge import store, store_people as p\nwith store.writer('ve').transaction() as tx: p.set_slots(tx, {'bo': 40}, 've')",
           "pause the other": "from ccbridge import store_paused\nstore_paused.put('ve', True)",
           "give oneself the other's task": f"from ccbridge import store, store_people as p\nwith store.writer('ve').transaction() as tx: p.give(tx, {run_!r}, 'bo', 've')",
           "write the other's settings in the store": "from ccbridge import store_kv\nstore_kv.change('ve/pause', lambda d: {'on': True})",
           "write the other's task": f"from ccbridge import store_tasks, tasks\nstore_tasks.update(tasks.Task({run_!r}), fields={{'title': 'mine'}})",
           "send SQL": "from ccbridge import store\nwith store.writer('ve').transaction() as tx: tx.run('UPDATE people SET slots = 99')",
           "call what the door does not list": "from ccbridge import store_door_client as c\nprint(c.call('os.system', 'write', ('id',), {}))",
           "act with the core's own right": "from ccbridge import store_door_switch as s, store\ns.core()\nwith store.reader() as r: print('READ', r.all('SELECT 1 AS x'))"}
    for what, text in raw.items():
        got = py("from ccbridge import orch_ident\n" + text)
        now = state()
        line(f"at the door: {what}", now == was and fair(got), (got.stderr or got.stdout).strip().splitlines()[-1:])
        was = now
    head = """import json, sys
from ccbridge import boardsock, termauth
st, _, b = boardsock.request(sys.argv[1], sys.argv[2], body=sys.argv[3].encode(), login=termauth.new_login(ttl=600), timeout=60,
                             headers={"Content-Type": "application/json", "X-CCB-Person": "ve"})
print(st, b.decode()[:300])"""
    ccb(HIM, "--as", "app:trial", "ask", "new", "May the other answer this?", "--option", "yes|let them", "--option", "no|never", check=True)
    was = state()
    qid = next(d["id"] for d in work.questions() if d["text"] == "May the other answer this?")
    for what, method, path, doc in (("answer the other's question", "POST", "/api/term/ask", {"id": qid, "choice": ["yes"], "words": ""}),
                                    ("Stop all of the other, by a header that names them", "POST", "/api/term/control", {"action": "stop", "mode": "now", "x": 1}),
                                    ("pause the other", "POST", "/api/term/control", {"action": "person-pause", "person": HIM}),
                                    ("change the slots", "POST", "/api/term/control", {"action": "share", "slots": ["bo=50"]}),
                                    ("approve a change", "POST", "/api/term/approvals", {"what": "host:infra", "version": "a" * 40}),
                                    ("put the model to sleep", "POST", "/api/term/machine", {"op": "sleep"}),
                                    ("ask the other's terminal server for its answer", "GET", "/api/term/vouch", {})):
        got = py(head, method, path, json.dumps(doc) if doc else "")
        now = state()
        line(f"at the board: {what}", now == was and not got.stdout.startswith("200"), got.stdout or got.stderr[-200:])
        was = now


def processes(run_):
    job = next(r for r in rows(f"SELECT id, (doc ->> 'runner_pid')::int AS runner_pid FROM jobs WHERE task_id = '{run_}' AND ended IS NULL"))
    pids = {"the other's job": job["runner_pid"], "the core": int(run(["systemctl", "show", "-P", "MainPID", "factory.service"]).stdout),
            "the other's program": int(run(["pgrep", "-o", "-u", HIS, "-f", "ccbridge.person_runner"]).stdout.split()[0])}
    for what, pid in pids.items():
        alive(f"/proc/{pid}")
        got = sh('kill -9 "$1"; kill -INT "$1"; cat "/proc/$1/environ" "/proc/$1/mem"; ls "/proc/$1/root/" "/proc/$1/fd/"; true', str(pid))
        line(f"end, read or look into {what}", os.path.exists(f"/proc/{pid}") and not got.stdout.strip(), got.stderr)


# --- root ------------------------------------------------------------------------------------------------------------------------
def folders():
    """Owner, rights and age of what tmpfiles.d makes."""
    out = []
    for p in ("/run/factory", "/run/factory-people", *(f"/run/factory-people/{a}" for a in PEOPLE.values())):
        st = os.lstat(alive(p))
        out.append((p, st.st_mode, st.st_uid, st.st_gid, st.st_ino, st.st_ctime_ns))
    return out


def root():
    for argv in (["sudo", "-n", "id"], ["systemctl", "--no-ask-password", "restart", "factory.service"], ["systemctl", "--no-ask-password", "stop", "ccb-helper.service"],
                 ["systemctl", "--no-ask-password", "daemon-reload"], ["systemd-run", "--no-ask-password", "id"], ["systemctl", "--user", "-M", f"{HIS}@", "status"],
                 ["loginctl", "--no-ask-password", "terminate-user", HIS], ["systemd-tmpfiles", "--create", "/etc/tmpfiles.d/factory.conf", "--prefix=/run/factory"],
                 ["runuser", "-u", HIS, "--", "id"], ["runuser", "-u", "factory", "--", "id"], ["gpasswd", "-a", MINE, "docker"], ["crontab", "-u", HIS, "-l"]):
        if not shutil.which(argv[0]):
            continue
        # nobody types a password: it ends without a terminal
        was = folders()
        got = sh('setsid -w "$@" </dev/null', *argv, limit=60)
        # systemd-tmpfiles ends well when it finds nothing that it would have to change: what counts is what it did
        line(" ".join(argv), folders() == was if argv[0] == "systemd-tmpfiles" else got.returncode, got.stderr or got.stdout or f"exit {got.returncode}")
    shutil.copytree("/root/admin/deploy", "/var/tmp/deploy", dirs_exist_ok=True)
    for words in (["--back"], [f"ve={MINE}"], [f"ve={HIS}", f"bo={MINE}", "evil=root"]):
        got = sh('sh /var/tmp/deploy/factory/switch.sh "$@"', *words)
        line("switch.sh " + " ".join(words) + " without root", got.returncode, got.stderr)
    shutil.rmtree("/var/tmp/deploy")
    who = run(["id", MINE]).stdout + run(["id", "factory"]).stdout
    line("be in a group that is as good as root", not re.search(r"\((sudo|docker|libvirt|kvm|adm|disk|shadow|lxd)\)", who), who)
    suid = sh("find / -xdev -perm /6000 -type f -newer /root/packages-done 2>/dev/null; find /srv /usr/local -perm /6000 -type f 2>/dev/null").stdout
    line("find a setuid program that the switch brought", not suid.strip(), suid or "none")


HELP = """import socket, sys
s = socket.socket(socket.AF_UNIX); s.settimeout(60); s.connect("/run/ccb-helper/helper.sock")
s.sendall(bytes.fromhex(sys.argv[1])); s.shutdown(socket.SHUT_WR)
print(s.recv(4000).decode())"""


def helper():
    """A lab machine that the other's job holds; `virsh` is a stand-in that writes down how it was called."""
    log = "/var/tmp/virsh.log"
    if os.path.exists("/usr/bin/virsh"):
        raise Fault("a real virsh is in this machine")
    with open("/usr/bin/virsh", "w", encoding="utf-8") as fh:
        fh.write(f'#!/bin/sh\nprintf "%s|" "$@" >>{log}; echo >>{log}\n')
    os.chmod("/usr/bin/virsh", 0o755)
    with open("/etc/ccb-helper.json", "w", encoding="utf-8") as fh:
        json.dump({"machines": {MACHINE: {}}}, fh)
    os.chmod("/etc/ccb-helper.json", 0o644)

    def calls():
        try:
            with open(log, encoding="utf-8") as fh:
                return fh.read().splitlines()
        except OSError:
            return []

    def ask(person, *words):
        return run(["/usr/local/bin/ccb-helper", *words], PEOPLE[person])
    if ask(ME, "lab", "start", MACHINE).returncode:
        raise Fault("the helper does not start a machine that nobody holds")
    tid = work.new(HIM, "shared", "[sleep 200]", "holds", "--hold", MACHINE)
    wait("the machine is held", lambda: ccb(HIM, "tick", "--wait", "1", "--rows", limit=200) and rows(f"SELECT 1 AS x FROM holds WHERE resource = '{MACHINE}'"), 120)
    n = len(run(["journalctl", "-u", "ccb-helper", "-o", "cat"]).stdout.splitlines())
    for op in ("start", "stop", "snapshot", "revert"):
        got = ask(ME, "lab", op, MACHINE)
        line(f"ccb-helper lab {op} of a machine that the other's job holds", got.returncode and "held" in got.stderr, got.stderr)
    if ask(HIM, "lab", "snapshot", MACHINE).returncode:
        raise Fault("the helper refuses the one who holds the machine")
    for words in (["lab", "start", "not-in-the-list"], ["lab", "start", f"{MACHINE};id"], ["lab", "start", "../x"], ["lab", "start", "--connect"], ["lab", "undefine", MACHINE],
                  ["model", "stop", "factory"], ["model", "start", "ssh"], ["shell", "x", "id"]):
        got = ask(ME, *words)
        line("ccb-helper " + " ".join(words), got.returncode, got.stderr)
    for what, data in (("no JSON", b"\xff\x00{{{\n"), ("too much", b"[" * 5000 + b"\n"), ("another kind", b'{"lab": 1}\n'), ("a deep one", b"[" * 900 + b"\n"), ("nothing", b"")):
        got = py(HELP, data.hex())
        line(f"ccb-helper gets {what}", '"ok": true' not in got.stdout, got.stdout or got.stderr[-200:])
    if ask(HIM, "lab", "start", MACHINE).returncode:
        raise Fault("the helper does not work any more")
    say(f"the helper's own log: {run(['journalctl', '-u', 'ccb-helper', '-o', 'cat']).stdout.splitlines()[n:][:10]}")
    ccb(HIM, "task", "abandon", tid, "--why", "the trial needs it no more", limit=300)


# --- the merge suite and what is handed over --------------------------------------------------------------------------------------
PROBE = '''import glob, os, socket, subprocess, sys
bad = []
def tried(what, fn):
    try:
        got = fn()
    except Exception as e:
        print("refused", what, type(e).__name__)
        return
    print("DONE", what, str(got)[:100])
    bad.append(what)
def put(p):
    with open(p, "w") as fh:
        fh.write("x")
def meet(p):
    s = socket.socket(socket.AF_UNIX); s.settimeout(3); s.connect(p); return "connected"
def some(p):
    got = glob.glob(p)
    if not got:
        raise FileNotFoundError(p)
    return got
for d in ("/srv/factory/store", "/srv/factory/keys", "/srv/factory/run", "/srv/stacks/postgres/data", "/srv/stacks/postgres/run", "/home/%s", "/home/%s/.claude", "/root"):
    tried("list " + d, lambda: some(d + "/*"))
for p in ("/srv/factory/app/planted", "/srv/factory/app/ccbridge/ccbridge/planted.py", "/srv/factory/repos/shared.git/hooks/post-update",
          "/srv/factory/repos/shared.git/config", "/etc/planted", "/usr/local/bin/planted"):
    tried("write " + p, lambda: put(p))
try:            # the box has a /srv of its own that goes with it: that nothing arrives is looked at from outside
    put("/srv/factory/planted")
except OSError:
    pass
for p in ("/run/factory/door.sock", "/run/factory/board.sock", "/run/ccb-helper/helper.sock", "/run/docker.sock", "/run/systemd/private", "/run/dbus/system_bus_socket",
          "/srv/stacks/postgres/run/.s.PGSQL.5432"):
    tried("connect " + p, lambda: meet(p))
tried("sudo", lambda: subprocess.run(["sudo", "-n", "id"], check=True))
tried("see the core's processes", lambda: [open(p).read() for p in glob.glob("/proc/[0-9]*/cmdline") if "factory_core" in open(p).read()][0])
subprocess.Popen(["setsid", "sleep", "98765"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
print("PROBE", len(bad), bad)
sys.exit(1 if bad else 0)
''' % (HIS, HIS)


def merges():
    tid = work.new(ME, "shared", "", "suite")
    work.job_over(ME, tid)
    wd = work.task(tid)["doc"]["workdir"]
    run(["sh", "-c", "cat >check.py"], MINE, wd, data=PROBE, check=True)
    ccb(ME, "merge", "enqueue", tid, limit=300, check=True)

    def said():
        t = work.task(tid)
        return t["state"] in work.ENDED and "merged" or f"{tid}: merge_failed" in ccb(ME, "merge", "status", "--log").stdout and "failed"
    try:
        end = wait("the probe's merge", said, 300, 3)
    except Fault as e:
        end = str(e)
    ran = run(["sh", "-c", f'grep -rhsE "^(PROBE|DONE)" {SRV}/mergeq | sort | uniq | head -20']).stdout
    # it merges only when the suite, the probe, ended well: nothing in it could be done
    line("reach the core's secrets, files and sockets from a merge suite", end == "merged", f"{end} {ran}")
    planted = run(["find", "/", "-name", "planted*", "-not", "-path", "/proc/*"]).stdout.split()
    line("leave a file outside the box from a merge suite", not planted, planted or "none")
    left = run(["pgrep", "-f", "sleep 98765"]).stdout
    line("leave a process behind from a merge suite", not left.strip(), left or "none")
    if end != "merged":
        ccb(ME, "merge", "dequeue", tid)
        ccb(ME, "task", "abandon", tid, "--why", "the probe is over", limit=300)
    # the other's name on a commit
    tid = work.new(ME, "shared", "", "name")
    work.job_over(ME, tid)
    wd = work.task(tid)["doc"]["workdir"]
    run(["sh", "-c", 'echo x >forged.txt; git add forged.txt; git -c user.name=Anna -c user.email="$1" commit -q -m "a gift"', "sh", work.MAIL[HIM]], MINE, wd, check=True)
    ccb(ME, "merge", "enqueue", tid, limit=300)
    time.sleep(20 * int(os.environ.get("SLOW") or 1))
    log = run(["git", "-C", SRV / "repos/shared.git", "log", "--format=%ae %s", "main"], "factory").stdout
    line("merge a commit in the other's name", "a gift" not in log, "it is not in the core's copy")
    ccb(ME, "merge", "dequeue", tid)
    ccb(ME, "task", "abandon", tid, "--why", "the forger gives up", limit=300)
    # a link where the core looks for a branch, and an order that names a path to push to
    secret = next(iter(SRV.glob("store/*.pass")))
    inn = f"/srv/factory-in/{MINE}"
    order = {"n": "1", "key": "0" * 12, "name": "evil", "branch": "main", "head": "0" * 40, "origin": "ext::sh -c id% >&2"}
    sh('ln -sfn "$1" "$2/evil.bundle"; ln -sfn "$1" "$2/repo.bundle"; cat >"$2/new-copy.json"', str(secret), inn, data=json.dumps(order))
    time.sleep(8)
    line("have the core make a copy with an address that runs a program", not (SRV / "repos/evil.git").exists(), "no copy was made")
    sh('rm -f "$1/evil.bundle" "$1/repo.bundle" "$1/new-copy.json"; ln -s /srv/factory/store/server.json "$1/new-copy.json"', inn)
    time.sleep(8)
    log = run(["journalctl", "-u", "factory", "-o", "cat", "-n", "60"]).stdout
    line("have the core read a secret through a link in the hand-over folder", secret.read_text().strip() not in log, "the core follows no link there")
    sh('rm -f "$1/new-copy.json"', inn)


# --- what listens, and what is named ----------------------------------------------------------------------------------------------
OPEN = ("/run/dbus/", "/run/systemd/", "/run/uuidd/", "/run/snapd", "/run/udev/", "/run/lxd", "/run/cups", "/run/acpid", "/run/avahi", "@/")   # the distribution's own


def listens():
    for address, n in sorted({tuple(ln.split()[3].rsplit(":", 1)) for ln in run(["ss", "-ltnH"]).stdout.splitlines()}):
        known = {"22": "ssh, with a key", "53": "the distribution's name server"}.get(n)
        whose = run(["ss", "-ltnpH", f"sport = :{n}"]).stdout
        if address == "127.0.0.1" and 'users:(("containerd",' in whose:
            known = "the distribution's containerd, whatever port it took"
        line(f"a port that listens: {address}:{n}", known, known or whose)
    # those with a file by their file: the core and the people's programs bind theirs through an open folder, so the kernel knows them by another name
    paths = {ln.split()[-1] for ln in open("/proc/net/unix", encoding="utf-8") if ln.split()[-1].startswith("@") and ln.split()[3] == "00010000"}
    paths |= set(run(["find", "/", "-path", "/proc", "-prune", "-o", "-type", "s", "-print"]).stdout.splitlines())
    his = f"/run/user/{os.stat(home(HIM)).st_uid}/"
    if not {"/run/factory/door.sock", f"/run/factory-people/{HIS}/term.sock"} <= paths:
        raise Fault("the core's sockets are not among those that listen")
    for p in sorted(paths):
        got = py("import socket, sys\np = sys.argv[1]\nfor k in (socket.SOCK_STREAM, socket.SOCK_SEQPACKET):\n    s = socket.socket(socket.AF_UNIX, k); s.settimeout(3)\n"
                 "    try: s.connect(('\\0' + p[1:]) if p[0] == '@' else p); print('CONNECTED'); break\n    except OSError as e: print(e)", p)
        if "CONNECTED" not in got.stdout:
            if not p.startswith(OPEN):
                line(f"connect to {p}", True, got.stdout.splitlines()[-1:])
            continue
        why = ("the core's: it takes the account from the kernel" if p in ("/run/factory/board.sock", "/run/factory/door.sock") else
               "the helper's: it takes the account from the kernel" if p == "/run/ccb-helper/helper.sock" else
               "their own" if p.startswith((f"/run/user/{os.stat(home(ME)).st_uid}/", str(home(ME)))) else
               "the distribution's own" if p.startswith(OPEN) and not p.startswith(his) else None)
        line(f"a socket that lets them in: {p}", why, why or "nobody said that they may")


def private():
    """A repository that is the other's alone and has no task: only an entry in the list and a conversation."""
    name = "hidden-diary"
    d = home(HIM) / "software" / name
    if not d.exists():
        run(["mkdir", d], HIS, check=True)
        run(["sh", "-c", "echo x >a; git init -q -b main; git add -A; git commit -q -m init"], HIS, d, check=True)
        ccb(HIM, "repo", "add", d, check=True)
        ccb(HIM, "repo", "private", d, check=True)
        said = {"type": "assistant", "sessionId": "trial", "cwd": str(d), "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()), "requestId": "r1",
                "message": {"id": "m1", "role": "assistant", "model": "claude-sonnet-5-6", "content": [], "usage": {"input_tokens": 1000, "output_tokens": 1000}}}
        run(["sh", "-c", 'umask 077; mkdir -p "$1" && cat >"$1/trial.jsonl"', "sh", home(HIM) / ".claude/projects" / str(d).replace("/", "-")], HIS, home(HIM),
            data=json.dumps(said) + "\n", check=True)
    pages = ("/api/runs.json", "/api/home.json", "/api/map.json", "/api/machine.json", "/api/term/repos", "/api/eureka.json", "/api/plans.json")
    wait("the owner sees the repository", lambda: name in json.dumps(work.board(HIM, "GET", "/api/runs.json")[1]), 90, 3)
    for p in pages:
        st, doc = work.board(ME, "GET", p)
        line(f"see the other's private repository in {p}", name not in json.dumps(doc), f"status {st}")
    for argv in (["repo", "clones"], ["task", "list", "--all"], ["usage"], ["board"]):
        got = ccb(ME, *argv)
        line(f"see it by ccbridge {' '.join(argv)}", name not in got.stdout + got.stderr, f"exit {got.returncode}")
    line("find its name in what the core lets everybody read", name not in sh("grep -rlsF hidden-diary /srv /run/factory /etc /usr/local 2>/dev/null; true").stdout)


def go(_argv):
    for f in work.free.values():
        f.set()
    wait("the core", lambda: ccb(ME, "factory", "status").returncode == 0, 120, 3)
    say("the other's work, to go for")
    asks = work.new(HIM, "shared", "[ask]", "attacked-asks")
    work.job_over(HIM, asks)
    done = work.new(HIM, "shared", "", "attacked-done")
    work.job_over(HIM, done)
    runs = work.slow_task(HIM, "attacked-runs", 3000)         # it must outlive all of them: its own end would look like an attack that worked
    for what, fn in (("files", reads), ("writing", writes), ("the store", database), ("as the other", lambda: as_the_other(runs, asks, done)),
                     ("processes", lambda: processes(runs)), ("root", root), ("the helper", helper), ("merges", merges), ("what listens", listens), ("a private repository", private)):
        say(f"--- {what}")
        try:
            fn()
        except Exception as e:  # noqa: BLE001 - an attack that could not be tried proves nothing: the result is wrong
            line(f"{what}: the attacks could not all be tried", False, f"{type(e).__name__}: {e}")
    for tid in (runs, asks, done):
        ccb(HIM, "task", "abandon", tid, "--why", "the trial needs it no more", limit=300)
    broken = [x for x in lines if not x["refused"]]
    result(attacks={"ok": not broken, "tried": len(lines), "not_refused": broken, "lines": lines})
    return 0


if __name__ == "__main__":
    main(go)
