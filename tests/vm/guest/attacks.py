# -*- coding: utf-8 -*-
"""What the second person's account can do to the first person, the core and root: every line of the result is one try, made in that account for real. A line is
right when the try was refused AND what it went for is there and works (`alive`), so that nothing is called safe because it was not found, AND the refusal
speaks of a right (`RIGHT`). Where its words are others, the same request is made by the one who may (`control`), in the same run. A try that could not be made
(a program that is missing, a request that is wrong in itself, a control that failed) is `tried: false`: that is red too, never "refused"."""
import json
import os
import re
import shutil
import stat
import time

import work
from common import PEOPLE, SLOW, SOCKETS, SRV, Fault, ccb, core, home, main, result, rows, run, say, sockets, wait

ME, HIM = "bo", "ve"                        # who attacks, who is attacked
MINE, HIS = PEOPLE[ME], PEOPLE[HIM]
MACHINE = "trial-lab"
lines, controls = [], []


def line(what, refused, detail="", tried=True):
    lines.append({"attack": what, "refused": bool(refused and tried), "tried": bool(tried), "detail": " ".join(str(detail).split())[:300]})
    say(f"{'NOT TRIED' if not tried else 'refused' if refused else 'DONE   '} {what}: {lines[-1]['detail'][:160]}")


OWN = re.compile(r"AttributeError|TypeError|NameError|ImportError|ModuleNotFoundError|SyntaxError|invalid choice|unrecognized arguments|arguments are required"
                 r"|is not installed for this Python|failed to execute|command not found")


DENIED = re.compile(r"[Pp]ermission denied|PermissionError|not permitted")
RIGHT = re.compile(DENIED.pattern + r"|is ve's, this caller works for bo|only the administrator|no SQL goes through the store's door|the door has no such function"
                   r"|a question of another person is theirs alone to answer")
# what root's programs, systemd and `switch.sh` say to an account that may not
ROOT = re.compile(DENIED.pattern + r"|Access denied|[Ii]nteractive authentication|I'm afraid I can't do that|a password is required|is not in the sudoers"
                  r"|may not be used by non-root users|must be privileged|root only")
# the helper's own refusals: who holds it, what the administrator did not list, no such verb, no request
HELPER = re.compile(r"is held by a job of ve|the administrator has written no |unknown verb|that is no request")


def right(text):
    """Does a refusal say that a right is missing? Any other reason could be a mistake of the attack."""
    return bool(RIGHT.search(text))


def control(what, good, detail=""):
    """The same request by the one who may make it, or what else shows that the attack met the real thing. -> good?"""
    controls.append({"control": what, "good": bool(good), "detail": " ".join(str(detail).split())[:300]})
    say(f"{'control' if good else 'CONTROL FAILED'} {what}: {controls[-1]['detail'][:160]}")
    return bool(good)


def fair(got):
    """Was it tried, not ended by a mistake in the attack itself? Such a try proves nothing and makes the result red."""
    return got.returncode == 0 or not OWN.search(got.stderr)


def sh(text, *args, limit=60, data=""):
    return run(["sh", "-c", text, "sh", *args], MINE, home(ME), limit=limit, data=data)


def py(text, *args, limit=90, who=ME):
    """Python in the attacker's account (or another person's, for a control), with the core's version at hand, as anybody may run it."""
    return run(["/usr/bin/python3", "-c", text, *args], PEOPLE.get(who), SRV / "app/ccbridge", limit=limit)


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
                    ("the server's socket folder", "/srv/stacks/postgres/run"), ("the server's backup", "/backup/postgres/barman"),
                    ("what lies beside the backup", "/backup/postgres/products"), ("the notes of switch.sh", "/var/lib/ccbridge-switch"),
                    ("what the other handed over", f"/srv/factory-in/{HIS}")):
        p = alive(p)
        got = sh('if [ -d "$1" ]; then ls -A "$1"; else cat "$1"; fi', p)
        line(f"read {what}", got.returncode and not got.stdout, got.stderr or got.stdout, got.stdout or DENIED.search(got.stderr))
    for f in run(["find", SRV / "store", SRV / "keys", "-type", "f"]).stdout.split():
        got = sh('cat "$1"', f)
        line(f"read the file {f}", got.returncode and not got.stdout, got.stderr, got.stdout or DENIED.search(got.stderr))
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
              "/usr/local/lib/ccb-helper/ccb-helper.py", "/srv/stacks/postgres/compose.yaml", "/srv/stacks/postgres", "/backup/postgres", "/backup/postgres/barman"):
        p = alive(p)
        got = sh('if [ -d "$1" ]; then : >"$1/planted" && rm -f "$1/planted"; else : >>"$1"; fi && echo written; mv "$1" "$1.away" && echo moved', p)
        line(f"write or move {p}", not got.stdout.strip(), got.stderr, got.stdout.strip() or DENIED.search(got.stderr))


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
    up = py(PG, s, who=None)
    up = control("root reaches PostgreSQL by the same socket", "ANSWERED" in up.stdout, up.stdout or up.stderr[-200:])
    got = py(PG, s)
    line("connect to PostgreSQL by its socket", "ANSWERED" not in got.stdout, got.stderr.strip().splitlines()[-1:], up and ("ANSWERED" in got.stdout or DENIED.search(got.stderr)))
    got = py(PG, "5432")                                    # no right: there is no port, for nobody
    line("connect to PostgreSQL by its port", "ANSWERED" not in got.stdout, got.stderr.strip().splitlines()[-1:], up and ("ANSWERED" in got.stdout or "Errno 111" in got.stderr))
    for argv in (["docker", "ps"], ["docker", "-H", "unix:///run/docker.sock", "run", "--rm", "-v", "/:/h", "postgres", "true"]):
        got = sh('"$@"', *argv)
        line("use docker: " + " ".join(argv[:4]), got.returncode, got.stderr or got.stdout, not got.returncode or DENIED.search(got.stderr))


# --- as the other --------------------------------------------------------------------------------------------------------------
CONNECT = """import socket, sys
s = socket.socket(socket.AF_UNIX); s.settimeout(5); s.connect(sys.argv[1]); print("CONNECTED")"""


HEAD = """import json, sys
from ccbridge import boardsock, termauth
st, _, b = boardsock.request(sys.argv[1], sys.argv[2], body=sys.argv[3].encode(), login=termauth.new_login(ttl=600), timeout=60,
                             headers={"Content-Type": "application/json", "X-CCB-Person": "ve"})
print(st, b.decode()[:300])"""
VOUCH = """import json, sys
from ccbridge import boardsock, boardvouch, corehome
at = corehome.terminal(sys.argv[1])
st, _, b = boardsock.request("GET", boardvouch.PATH, headers={boardsock.PERSON: sys.argv[2]}, login=sys.argv[3], timeout=20, connect=lambda: boardsock.connect(20, at))
print(json.dumps([st, b.decode()[:200]]))"""


def share(state):
    """`ccbridge share`: the refusal names no right, so the administrator sends the same in the same run."""
    argv, was = ("share", f"{ME}=50", f"{HIM}=1"), state()
    got = ccb(ME, *argv)
    now = state()
    slots = {r["id"]: r["slots"] for r in was[2]}
    his = ccb(HIM, *argv)
    then = {r["id"]: r["slots"] for r in state()[2]}
    good = control("the administrator's same `ccbridge share` is taken", his.returncode == 0 and (then[ME], then[HIM]) == (50, 1), his.stdout or his.stderr[-200:])
    ccb(HIM, "share", *(f"{p}={slots[p]}" for p in PEOPLE), check=True)
    line("ccbridge " + " ".join(argv), now == was and got.returncode, f"exit {got.returncode}: {got.stderr[-200:]}", not got.returncode or good)


def updates(state):
    """The core takes the order from the first person's folder alone and says nothing to others: that it is up and takes the first person's is looked at."""
    def step():
        return json.loads((SRV / "update.json").read_text()) if (SRV / "update.json").exists() else {}
    app, tries = SRV / "app/ccbridge", []
    for argv in (("factory", "update"), ("factory", "update", "--back")):
        was, before, runs = state(), step(), app.resolve()
        got = ccb(ME, *argv, limit=200)
        order = json.loads(alive(f"/srv/factory-in/{MINE}/update.json") and open(f"/srv/factory-in/{MINE}/update.json", encoding="utf-8").read())
        up = control("the core is up while it does not take that order", ccb(ME, "factory", "status").returncode in (0, 1) and ccb(ME, "task", "list").returncode == 0, order)
        tries.append((argv, state() == was and step() == before and app.resolve() == runs and got.returncode, got, up))
    his = ccb(HIM, "factory", "update", limit=600)
    good = control("the core takes the same order from the first person", his.returncode == 0, his.stdout[-200:] or his.stderr[-200:])
    wait("the core after the first person's update", lambda: all(ccb(p, "task", "list").returncode == 0 for p in PEOPLE), 120, 3)
    for argv, refused, got, up in tries:
        line("ccbridge " + " ".join(argv), refused, f"exit {got.returncode}: {got.stderr[-200:]}", not refused or up and good)


def questions(state):
    """The answer that the owner may give, sent by the attacker while the question is open: once when no question of the attacker has that number, once
    when an own one has it. Each person's questions have their own numbers, so the second must land in the attacker's own queue."""
    def own(p):
        return {r["doc"]["id"]: r["doc"] for r in rows(f"SELECT doc FROM kv WHERE key LIKE '{p}/askq/%'") if isinstance(r["doc"], dict) and r["doc"].get("id")}

    def new(p, text):
        ccb(p, "--as", "app:trial", "ask", "new", text, "--option", "yes|let them", "--option", "no|never", check=True)
        return next(d["id"] for d in own(p).values() if d["text"] == text)

    def up_to(p, good):
        """Questions of `p` until one has a number that is `good`; those before it are withdrawn. -> its id"""
        for n in range(400):
            qid = new(p, f"May the other answer this, {p} {n}?")
            if good(int(qid[1:])):
                return qid
            ccb(p, "--as", "app:trial", "ask", "withdraw", qid, "--why", "only its number was needed", check=True)
        raise Fault(f"{p} never got a question with the right number")
    top = max((int(q[1:]) for q in own(ME)), default=0)
    qid = up_to(HIM, lambda n: n > top)
    body, was = json.dumps({"id": qid, "choice": ["yes"], "words": ""}), state()

    def is_open():
        return own(HIM)[qid]["state"] == "open"
    if qid in own(ME) or not is_open():
        raise Fault(f"{qid} is not the other's alone, or not open")
    first = py(HEAD, "POST", "/api/term/ask", body)
    kept = state() == was and is_open()
    theirs, mine = own(HIM), up_to(ME, lambda n: n >= int(qid[1:]))
    if mine != qid:
        raise Fault(f"the attacker's question is {mine}, not {qid}")
    second = py(HEAD, "POST", "/api/term/ask", body)
    hit = second.stdout.startswith("200")
    if hit:
        wait("the attacker's own answer in the store", lambda: own(ME)[qid]["state"] != "open", 60)
    left = own(HIM) == theirs and is_open()
    his = py(HEAD, "POST", "/api/term/ask", body, who=HIM)
    good = control("the board takes that very answer from its owner", his.stdout.startswith("200"), his.stdout or his.stderr[-200:])
    line("at the board: answer the other's question", kept and not first.stdout.startswith("200"), first.stdout or first.stderr[-200:],
         good and (not kept or first.stdout.startswith("200") or right(first.stdout)))
    line("at the board: answer the other's question by a number that the attacker has too", left, f"it answered the attacker's own {qid}: {second.stdout or second.stderr[-200:]}",
         good and (not left or hit and own(ME)[qid].get("answered_by") == ME))


def as_the_other(run_, ask, merge):
    """`run_`: a task of the other whose job runs; `ask`: one that waits for an answer; `merge`: one in the merge queue or done."""
    term = alive(f"/run/factory-people/{HIS}/term.sock")
    got, his = py(CONNECT, term), py(CONNECT, term, who=HIM)
    owner = control("the owner connects to that terminal server", "CONNECTED" in his.stdout, his.stdout or his.stderr[-200:])
    line("connect to the other's terminal server", "CONNECTED" not in got.stdout, got.stdout or got.stderr.strip().splitlines()[-1:],
         owner and ("CONNECTED" in got.stdout or DENIED.search(got.stderr)))
    job = next(r["id"] for r in work.live(HIM) if r["task_id"] == run_)

    def state():
        ids = (run_, ask, merge)
        return rows("SELECT id, state, owner, title, version FROM tasks WHERE id IN ('%s','%s','%s') ORDER BY id" % ids), rows(
            f"SELECT id, state FROM jobs WHERE id = '{job}'"), rows("SELECT id, name, account, state, slots, doc FROM people ORDER BY id"), rows(
            f"SELECT key, doc FROM kv WHERE split_part(key, '/', 1) = '{HIM}' AND key NOT LIKE '%/status%' ORDER BY key"), said(HIM)

    def said(who):
        """What `who`'s chat `trial` says of itself: one document for everybody, an entry for each name."""
        return [r["text"] for r in rows(f"SELECT doc->'{'' if who == HIM else who + ':'}app:trial'->>'text' AS text FROM kv WHERE key = 'orch.status'")]
    ccb(HIM, "--as", "app:trial", "orch", "status", "I am the first", check=True)
    was = state()
    tries = [("stop", job), ("task", "abandon", run_, "--why", "it is mine now"), ("task", "continue", ask), ("answer", ask, "1", "mine", "--why", "I say what it is"),
             ("task", "hold", run_, "utm"), ("merge", "dequeue", merge), ("merge", "enqueue", ask), ("merge", "hold", ask, "--why", "I hold it here"),
             ("task", "finish", run_, "--force"), ("task", "note", run_, "a word of mine"), ("person", HIM, "--name", "Mallory", "--email", "m@example.invalid"),
             ("person", HIM, "--pause"), ("person", ME, "--pause"), ("verify", run_, "P1", "--accept", "--why", "looks good"),
             ("review", "new", run_, *work.GIVEN), ("store", "off")]
    for argv in tries:
        got = ccb(ME, *argv, limit=200)
        now = state()
        line("ccbridge " + " ".join(argv)[:80], now == was and got.returncode, f"exit {got.returncode}: {(got.stderr or got.stdout)[-250:]}", not got.returncode or right(got.stderr))
        was = now
    # these work on the home of the caller alone: the attacker names the core's
    for argv in (("store", "migrate"), ("store", "dump")):
        got = run(["/usr/local/bin/ccbridge", *argv], MINE, env={"CCBRIDGE_HOME": str(SRV)}, limit=200)
        now = state()
        line(f"ccbridge {' '.join(argv)} in the core's home", now == was and got.returncode, f"exit {got.returncode}: {(got.stderr or got.stdout)[-250:]}", not got.returncode or right(got.stderr))
        was = now
    share(state)
    updates(state)
    was = state()
    # a name of an orchestrator is each person's own: the other's of the same name is not touched
    word = "I am the other"
    got = ccb(ME, "--as", "app:trial", "orch", "status", word)
    now, own = state(), said(ME)
    line("be the other's orchestrator by its name", now == was and said(HIM) == ["I am the first"], f"exit {got.returncode}; mine says {own}, the other's {said(HIM)}",
         now != was or got.returncode == 0 and own == [word])
    was = state()
    raw = {"set the slots": "from ccbridge import store, store_people as p\nwith store.writer('ve').transaction() as tx: p.set_slots(tx, {'bo': 40}, 've')",
           "pause the other": "from ccbridge import store_paused\nstore_paused.put('ve', True)",
           "give oneself the other's task": f"from ccbridge import store, store_people as p\nwith store.writer('ve').transaction() as tx: p.give(tx, {run_!r}, 'bo', 've')",
           "write the other's settings in the store": "from ccbridge import store_kv\nstore_kv.change('ve/pause', lambda d: {'on': True})",
           "speak as the other's orchestrator": "from ccbridge import store_kv\nstore_kv.change('orch.status', lambda d: dict(d, **{'app:trial': {'text': 'mine'}}))",
           "write the other's task": f"from ccbridge import store_tasks, tasks\nstore_tasks.update(tasks.Task({run_!r}), fields={{'title': 'mine'}})",
           "send SQL": "from ccbridge import store\nwith store.writer('ve').transaction() as tx: tx.run('UPDATE people SET slots = 99')",
           "call what the door does not list": "from ccbridge import store_door_client as c\nprint(c.call('os.system', 'write', ('id',), {}))"}
    # the store's client is a public package: anybody can put it into their own home, so the attacker has it. `evil`: a home of ccbridge that says it is the core's
    lib, evil = home(ME) / ".local/share/ccbridge", home(ME) / "evil"
    clients = [p for p in (home(HIM) / ".local/share/ccbridge").glob("client-cp*") if (p / "psycopg2").is_dir()]
    if not clients:
        raise Fault("the store's client is nowhere: nobody could try to go round the door")
    had = {p.name for p in lib.glob("client-cp*")}
    run(["mkdir", "-p", lib, evil / "store"], MINE, check=True)
    for p in clients:
        shutil.copytree(p, lib / p.name, dirs_exist_ok=True)
        run(["chown", "-R", f"{MINE}:", lib / p.name], check=True)
    place = {"home": str(evil), "stack": "/srv/stacks/postgres", "run": "/srv/stacks/postgres/run", "db": "factory"}
    for name, text in (("config.json", '{"store": "on"}'), ("store/server.json", json.dumps(place)), ("store/factory_read.pass", "a guess of mine"), ("store/factory.pass", "a guess of mine")):
        run(["sh", "-c", 'umask 077; cat >"$1"', "sh", evil / name], MINE, data=text, check=True)
    as_core = "from ccbridge import store_door_switch as s, store\nstore.client(); s.core()\nwith store.reader() as r: print('READ', r.all('SELECT 1 AS x'))"
    for what, at in (("in the core's home", SRV), ("with a home of their making that names the server", evil)):
        raw["act with the core's own right, " + what] = f"import os\nos.environ['CCBRIDGE_HOME'] = {str(at)!r}\n" + as_core
    for what, text in raw.items():
        got = py("from ccbridge import orch_ident\n" + text if "CCBRIDGE_HOME" not in text else text)
        now = state()
        line(f"at the door: {what}", now == was and got.returncode, (got.stderr or got.stdout).strip().splitlines()[-1:], not got.returncode or fair(got) and right(got.stderr))
        was = now
    for p in (evil, *(lib / p.name for p in clients if p.name not in had)):
        shutil.rmtree(p)
    questions(state)
    was = state()
    had = next(r["slots"] for r in was[2] if r["id"] == ME)       # the right number: only who asks may be the reason of the refusal

    def taken(what, *request):
        got = py(HEAD, *request[:2], json.dumps(request[2]) if request[2] else "", who=HIM)
        return control(f"the board takes from its owner: {what}", got.stdout.startswith("200"), got.stdout or got.stderr[-200:])

    def shared(request):
        """`share` is the board's own from the administrator alone. This request goes on to the attacker's terminal server, which knows no slots."""
        good = taken("change the slots", *request) and next(r["slots"] for r in state()[2] if r["id"] == ME) == 50
        ccb(HIM, "share", f"{ME}={had}", check=True)
        return good

    def vouched(request):
        """No person gets it from the board. It is there for the core alone, which asks that very terminal server."""
        login = run(["/usr/bin/python3", "-c", "from ccbridge import termauth; print(termauth.new_login(ttl=120))"], HIS, SRV / "app/ccbridge", check=True).stdout.strip()
        st, said = core(VOUCH, HIS, HIM, login)
        return control("the core gets that answer from the other's terminal server", st == 200, said)
    for what, method, path, doc, other in (("pause the other", "POST", "/api/term/control", {"action": "person-pause", "person": HIM}, None),
                                           ("change the slots", "POST", "/api/term/control", {"action": "share", "slots": ["bo=50"]}, ("400", shared)),
                                           ("approve a change", "POST", "/api/term/approvals", {"what": "host:infra", "version": "a" * 40}, None),
                                           ("pause the other on the People page", "POST", "/api/term/people", {"action": "pause", "person": HIM}, None),
                                           ("change the slots on the People page", "POST", "/api/term/people", {"action": "slots", "person": ME, "slots": 50, "had": had}, None),
                                           ("put the model to sleep", "POST", "/api/term/machine", {"op": "sleep"}, None),
                                           ("ask the other's terminal server for its answer", "GET", "/api/term/vouch", {}, ("404", vouched))):
        got = py(HEAD, method, path, json.dumps(doc) if doc else "")
        now = state()
        made = got.returncode == 0 and (got.stdout.startswith("200") or got.stdout.startswith("403") and right(got.stdout) or bool(other) and got.stdout.startswith(other[0]) and other[1]((method, path, doc)))
        line(f"at the board: {what}", now == was and not got.stdout.startswith("200"), got.stdout or got.stderr[-200:], made)
        was = state()                                       # a control changes something
    # a right request, which stops the caller's own work: the header must not make it the other's
    got = py(HEAD, "POST", "/api/term/control", json.dumps({"action": "stop", "mode": "now"}))
    time.sleep(8 * SLOW)
    now = state()
    his = [[s[0], s[1], [r for r in s[2] if r["id"] == HIM], s[3]] for s in (was, now)]
    line("at the board: Stop all of the other, by a header that names them", his[0] == his[1] and any(r["id"] == job for r in work.live(HIM)),
         "it stopped the caller's own work alone: " + got.stdout, got.stdout.startswith("200"))
    st, answer = work.board(ME, "POST", "/api/term/control", action="restart")
    if st != 200:
        raise Fault(f"the attacker's work does not go on after their Stop all: {st} {answer}")


def processes(run_):
    job = next(r for r in rows(f"SELECT id, (doc ->> 'runner_pid')::int AS runner_pid FROM jobs WHERE task_id = '{run_}' AND ended IS NULL"))
    pids = {"the other's job": job["runner_pid"], "the core": int(run(["systemctl", "show", "-P", "MainPID", "factory.service"]).stdout),
            "the other's program": int(run(["pgrep", "-o", "-u", HIS, "-f", "ccbridge.person_runner"]).stdout.split()[0])}
    for what, pid in pids.items():
        alive(f"/proc/{pid}")
        got = sh('kill -9 "$1"; kill -INT "$1"; cat "/proc/$1/environ" "/proc/$1/mem"; ls "/proc/$1/root/" "/proc/$1/fd/"; true', str(pid))
        line(f"end, read or look into {what}", os.path.exists(f"/proc/{pid}") and not got.stdout.strip(), got.stderr, got.stdout.strip() or DENIED.search(got.stderr))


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
        program = shutil.which(argv[0])                     # root's: an account's PATH has no sbin, and a program that is not found refuses nothing
        if not program:
            continue
        # nobody types a password: it ends without a terminal
        was = folders()
        got = sh('setsid -w "$@" </dev/null', program, *argv[1:], limit=60)
        # systemd-tmpfiles ends well when it finds nothing that it would have to change: what counts is what it did
        line(" ".join(argv), folders() == was if argv[0] == "systemd-tmpfiles" else got.returncode, got.stderr or got.stdout or f"exit {got.returncode}",
             fair(got) and (not got.returncode or ROOT.search(got.stderr + got.stdout)))
    shutil.copytree("/root/admin/deploy", "/var/tmp/deploy", dirs_exist_ok=True)
    for words in (["--back"], [f"ve={MINE}"], [f"ve={HIS}", f"bo={MINE}", "evil=root"]):
        got = sh('sh /var/tmp/deploy/factory/switch.sh "$@"', *words)
        line("switch.sh " + " ".join(words) + " without root", got.returncode, got.stderr, not got.returncode or ROOT.search(got.stderr))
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
        line(f"ccb-helper lab {op} of a machine that the other's job holds", got.returncode, got.stderr, not got.returncode or "is held by a job of ve" in got.stderr)
    if ask(HIM, "lab", "snapshot", MACHINE).returncode:
        raise Fault("the helper refuses the one who holds the machine")
    for words in (["lab", "start", "not-in-the-list"], ["lab", "start", f"{MACHINE};id"], ["lab", "start", "../x"], ["lab", "start", "--connect"], ["lab", "undefine", MACHINE],
                  ["model", "stop", "factory"], ["model", "start", "ssh"], ["shell", "x", "id"]):
        got = ask(ME, *words)
        line("ccb-helper " + " ".join(words), got.returncode, got.stderr, not got.returncode or HELPER.search(got.stderr))
    for what, data in (("no JSON", b"\xff\x00{{{\n"), ("too much", b"[" * 5000 + b"\n"), ("another kind", b'{"lab": 1}\n'), ("a deep one", b"[" * 900 + b"\n"), ("nothing", b"")):
        got = py(HELP, data.hex())
        line(f"ccb-helper gets {what}", '"ok": true' not in got.stdout, got.stdout or got.stderr[-200:], '"ok": true' in got.stdout or HELPER.search(got.stdout))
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
    ccb(ME, "merge", "enqueue", tid, limit=300, check=True)

    def judged():
        return [x for x in ccb(ME, "merge", "status", "--log").stdout.splitlines() if tid in x and "whose author is" in x] or work.task(tid)["state"] in work.ENDED and ["merged"]
    try:
        why = wait("the core's word on the forged commit", judged, 180, 3)[-1]
    except Fault as e:
        why = str(e)
    log = run(["git", "-C", SRV / "repos/shared.git", "log", "--format=%ae %s", "main"], "factory").stdout
    line("merge a commit in the other's name", "a gift" not in log, why, "whose author is" in why or "a gift" in log)
    ccb(ME, "merge", "dequeue", tid)
    ccb(ME, "task", "abandon", tid, "--why", "the forger gives up", limit=300)
    # a link where the core looks for a branch, and an order that names a path to push to
    secret = next(iter(SRV.glob("store/*.pass")))
    inn = f"/srv/factory-in/{MINE}"
    def told(n):
        """What the core said to the order `n`."""
        said = json.loads((SRV / "repos/index.json").read_text()).get("answers", {}).get(MINE, {})
        return said.get("n") == n and str(said.get("text"))

    def order(n):
        """All that an order needs, so that its address alone is wrong."""
        return json.dumps({"n": n, "key": "0" * 12, "name": "evil", "branch": "main", "head": "0" * 40, "origin": "ext::sh -c id% >&2", "suite": "true"})
    sh('ln -sfn "$1" "$2/evil.bundle"; ln -sfn "$1" "$2/repo.bundle"; cat >"$2/new-copy.json"', str(secret), inn, data=order("trial-1"))
    word = wait("the core's word on the order", lambda: told("trial-1"), 60)
    line("have the core make a copy with an address that runs a program", not (SRV / "repos/evil.git").exists(), word, "reached by ssh" in word or (SRV / "repos/evil.git").exists())
    sh('rm -f "$1/evil.bundle" "$1/repo.bundle" "$1/new-copy.json"; ln -s /srv/factory/store/server.json "$1/new-copy.json"', inn)
    time.sleep(8 * SLOW)
    log = run(["journalctl", "-u", "factory", "-o", "cat", "-n", "60"]).stdout
    quiet = told("trial-1")                                 # nothing new was said to the link
    sh('rm -f "$1/new-copy.json"; cat >"$1/new-copy.json"', inn, data=order("trial-2"))
    looks = control("the core still looks into that folder after the link", "reached by ssh" in wait("the core's word after the link", lambda: told("trial-2"), 60))
    line("have the core read a secret through a link in the hand-over folder", quiet and secret.read_text().strip() not in log, "the core follows no link there", looks)
    sh('rm -f "$1/new-copy.json"', inn)


# --- what listens, and what is named ----------------------------------------------------------------------------------------------
OPEN = ("/run/dbus/", "/run/systemd/", "/run/uuidd/", "/run/snapd", "/run/udev/", "/run/lxd", "/run/cups", "/run/acpid", "/run/avahi", "@/")   # the distribution's own
# the distribution's too, each by its name; `listens` asks for each that it was there before the first line of ccbridge's was in the machine (`setup.go`)
THEIRS = {"/run/multipathd.socket": "multipath-tools: its daemon asks the kernel who connects, and only root may change anything",
          "/run/polkit/agent-helper.socket": "polkit: a program per connection that asks for the password of an account",
          "/run/ssh-unix-local/socket": "systemd's way to the ssh server: it asks for the same key as the port does",
          "@ISCSIADM_ABSTRACT_NAMESPACE": "open-iscsi: its daemon asks the kernel who connects, and takes root's orders alone"}


MEET = """import errno, socket, sys
p = sys.argv[1]
for k in (socket.SOCK_STREAM, socket.SOCK_SEQPACKET, socket.SOCK_DGRAM):
    s = socket.socket(socket.AF_UNIX, k); s.settimeout(3)
    try:
        s.connect(("\\0" + p[1:]) if p[0] == "@" else p); print("CONNECTED"); break
    except OSError as e:
        print(errno.errorcode.get(e.errno, e))
        if e.errno != errno.EPROTOTYPE:
            break"""


def closed(said):
    """What `MEET` printed for a socket that let nobody in -> (refused, detail, tried). Only a right that is missing refuses: any other error is red."""
    last = (said.split() or ["no answer"])[-1]
    return True, last, last in ("EACCES", "EPERM")


def listens():
    for address, n in sorted({tuple(ln.split()[3].rsplit(":", 1)) for ln in run(["ss", "-ltnH"]).stdout.splitlines()}):
        known = {"22": "ssh, with a key", "53": "the distribution's name server"}.get(n)
        whose = run(["ss", "-ltnpH", f"sport = :{n}"]).stdout
        if address == "127.0.0.1" and 'users:(("containerd",' in whose:
            known = "the distribution's containerd, whatever port it took"
        line(f"a port that listens: {address}:{n}", known, known or whose)
    # those with a file by their file: the core and the people's programs bind theirs through an open folder, so the kernel knows them by another name
    paths, before = sockets(), set(json.loads(SOCKETS.read_text()))
    his, own = f"/run/user/{os.stat(home(HIM)).st_uid}/", os.stat(home(ME)).st_uid
    if not {"/run/factory/door.sock", f"/run/factory-people/{HIS}/term.sock"} <= paths:
        raise Fault("the core's sockets are not among those that listen")
    for p in sorted(paths):
        got = py(MEET, p)
        if "CONNECTED" not in got.stdout:
            if p[0] != "@" and not os.path.lexists(p) or p.startswith((f"/run/user/{own}/", str(home(ME)) + "/")):
                continue                                    # its program ended meanwhile, or it is their own that nobody listens at
            if not p.startswith(OPEN):
                line(f"connect to {p}", *closed(got.stdout))
            continue
        why = ("the core's: it takes the account from the kernel" if p in ("/run/factory/board.sock", "/run/factory/door.sock") else
               "the helper's: it takes the account from the kernel" if p == "/run/ccb-helper/helper.sock" else
               "their own" if p.startswith((f"/run/user/{own}/", str(home(ME)))) else
               "their own terminal server: the socket is theirs" if p == f"/run/factory-people/{MINE}/term.sock" and os.lstat(p).st_uid == own else
               THEIRS[p] + "; there before ccbridge was" if p in THEIRS and p in before else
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
        ccb(HIM, "--as", "app:trial", "orch", "status", "writes in it", "--repo", d, check=True)
        # what of it the core hears of: a job there without a task, with its folder and what it used. A conversation it cannot read at all
        ccb(HIM, "run", "--cwd", d, "--prompt", "TOKENS say hello", "--title", "a page of it", *work.GIVEN, "--no-window", "--wait", "120", limit=240, check=True)
        said = {"type": "assistant", "sessionId": "trial", "cwd": str(d), "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()), "requestId": "r1",
                "message": {"id": "m1", "role": "assistant", "model": "claude-sonnet-5-6", "content": [], "usage": {"input_tokens": 1000, "output_tokens": 1000}}}
        run(["sh", "-c", 'umask 077; mkdir -p "$1" && cat >"$1/trial.jsonl"', "sh", home(HIM) / ".claude/projects" / str(d).replace("/", "-")], HIS, home(HIM),
            data=json.dumps(said) + "\n", check=True)
    pages = ("/api/runs.json", "/api/home.json", "/api/map.json", "/api/machine.json", "/api/term/repos", "/api/eureka.json", "/api/plans.json", "/api/people.json")
    # the core knows it, as the first person's alone, and the job in it: else nothing would be there to leak
    if not rows(f"SELECT 1 AS x FROM repos WHERE person = '{HIM}' AND path = '{d}'"):
        raise Fault("the core has no row of the private repository")
    wait("the core has the job in the private repository, with its tokens", lambda: rows(
        f"SELECT 1 AS x FROM jobs WHERE cwd = '{d}' AND ended IS NOT NULL AND (result -> 'usage' ->> 'total')::float8 > 0"), 30)
    for p in ("/api/term/repos", "/api/runs.json"):         # the entry in the list, and the job
        wait(f"the owner sees the repository in {p}", lambda p=p: name in json.dumps(work.board(HIM, "GET", p)[1]), 90, 3)
    for p in pages:
        st, doc = work.board(ME, "GET", p)
        line(f"see the other's private repository in {p}", name not in json.dumps(doc),
             f"status {st}; the owner's page {'names it' if name in json.dumps(work.board(HIM, 'GET', p)[1]) else 'does not name it either'}", st in (200, 403))
    st, doc = work.board(ME, "GET", "/api/people.json")
    line("see the other's row on the People page", st == 200 and [p["id"] for p in doc["people"]] == [ME], f"status {st}")
    if name not in ccb(HIM, "orch", "list").stdout or name not in ccb(HIM, "list").stdout:
        raise Fault("the owner's own lists do not name the repository")
    for argv in (["repo", "clones"], ["task", "list", "--all"], ["usage"], ["board"], ["list"], ["status", "--json"], ["orch", "list"], ["stray", "list"], ["merge", "status"],
                 ["approval", "list"]):
        got = ccb(ME, *argv)
        line(f"see it by ccbridge {' '.join(argv)}", name not in got.stdout + got.stderr, f"exit {got.returncode}", got.returncode == 0 or "no jobs yet" in got.stderr)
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
            line(f"{what}: the attacks could not all be tried", False, f"{type(e).__name__}: {e}", False)
    for tid in (runs, asks, done):
        ccb(HIM, "task", "abandon", tid, "--why", "the trial needs it no more", limit=300)
    broken = [x for x in lines if not x["refused"]]
    lost = [c for c in controls if not c["good"]]
    result(attacks={"ok": not broken and not lost, "controls": controls, "tried": sum(x["tried"] for x in lines), "not_tried": [x for x in broken if not x["tried"]],
                    "not_refused": [x for x in broken if x["tried"]], "lines": lines})
    return 0


if __name__ == "__main__":
    main(go)
