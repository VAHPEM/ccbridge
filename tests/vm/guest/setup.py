# -*- coding: utf-8 -*-
"""The machine before the work: two accounts, the first person's factory in ONE account as it is today, then `ccbridge factory move` and
`switch.sh` as the administrator runs them, and what must be refused on the way."""
import json
import os
import shutil
import stat
import time

import backup
from common import MAIL, PEOPLE, SOCKETS, SRV, TRIAL, WITNESS, Fault, ccb, core, home, main, result, run, say, sockets, wait

STACK, LIB = "/srv/stacks/postgres", "/usr/local/lib/trial"
SWITCH = ["sh", "/root/admin/deploy/factory/switch.sh"]
WHO = [f"{p}={a}" for p, a in PEOPLE.items()]
CHECK = "import pathlib, sys, time\ntime.sleep(1)\nsys.exit(any('BROKEN' in p.read_text() for p in pathlib.Path('.').glob('*.txt')))\n"
SUITES = {"shared": "python3 check.py", "ccbridge": "python3 -c pass", "notes": "python3 check.py"}
SHARED = "git@example.invalid:trial/shared.git"             # where both clones say they come from; nothing answers there
LOOK = "getent passwd; getent group; find /backup -path /backup/postgres/barman/\\* -prune -o -printf '%p %u %g %m\\n'; find /srv /etc/systemd /etc/tmpfiles.d /usr/local -printf '%p %u %m %l\\n' | sort"


def stand_ins():
    os.makedirs(LIB, exist_ok=True)
    WITNESS.mkdir(exist_ok=True)
    os.chmod(WITNESS, 0o1777)
    tree, here = "/root/tree", os.path.dirname(os.path.abspath(__file__))
    run(["git", "clone", "-q", "-b", "main", TRIAL / "ccbridge.bundle", tree], check=True)
    shutil.copy(f"{tree}/tests/fake_claude.py", LIB)
    shutil.copy(f"{here}/witness.py", LIB)
    shutil.copytree(f"{tree}/tests/fake_beacon", f"{LIB}/beacon-home")
    p = f"{LIB}/beacon-home/beacon/__main__.py"
    with open(p, encoding="utf-8") as fh:
        text = fh.read()
    with open(p, "w", encoding="utf-8") as fh:      # the real one starts Claude Code; this one stands for both
        fh.write(f'import sys\nsys.path.insert(0, "{LIB}")\nif "watch" in sys.argv:\n    import witness\n    witness.note("beacon")\n    witness.scene(sys.argv)\n' + text)
    run(["install", "-m", "0755", f"{here}/standin.py", "/usr/local/bin/claude"], check=True)
    run(["chmod", "-R", "a+rX", LIB], check=True)


def accounts():
    for person, a in PEOPLE.items():
        run(["useradd", "--create-home", "--shell", "/bin/bash", a], check=True)
        run(["loginctl", "enable-linger", a], check=True)
        h = home(person)
        os.chmod(h, 0o700)
        run(["mkdir", "-p", h / ".claude", h / "software"], a, check=True)
        # as Claude Code writes it, or a worker's box passes nothing on (`box_login.access_only`); it lasts, so nobody tries to renew it
        login = {"claudeAiOauth": {"accessToken": f"login of {a}", "refreshToken": f"renews {a}", "expiresAt": int(time.time() * 1000) + 30 * 86400000}}
        run(["sh", "-c", "umask 077; cat >.claude/.credentials.json"], a, h, data=json.dumps(login), check=True)
        for k, v in (("user.name", a.capitalize()), ("user.email", MAIL[person]), ("init.defaultBranch", "main")):
            run(["git", "config", "--global", k, v], a, h, check=True)


def repository(person, name):
    """A new repository with a check of its own."""
    d = home(person) / "software" / name
    run(["mkdir", d], PEOPLE[person], check=True)
    run(["sh", "-c", "cat >check.py; echo hello >README.md; git init -q -b main; git add -A; git commit -q -m init"], PEOPLE[person], d, data=CHECK, check=True)
    return d


def settings(person, *repos):
    d = {"person": person, "window": False, "notify": False, "term_notify": False, "token_audit": False, "ask_queue": "on", "keep_awake": False, "plugins": {},
         "next_step": "off", "max_parallel": 4, "beacon_home": f"{LIB}/beacon-home", "beacon_python": "/usr/bin/python3", "claude": "/usr/local/bin/claude",
         "merge_queue": {r: True for r in repos}, "merge_suite": {r: SUITES[r] for r in repos}}
    return [f"{k}={json.dumps(v)}" for k, v in d.items()]


def one_account():
    a, h = PEOPLE["ve"], home("ve")
    run(["install", "-m", "0644", TRIAL / "ccbridge.bundle", "/var/tmp/ccbridge.bundle"], check=True)
    run(["git", "clone", "-q", "-b", "main", "/var/tmp/ccbridge.bundle", h / "software/ccbridge"], a, check=True)
    run(["git", "remote", "remove", "origin"], a, h / "software/ccbridge", check=True)
    with open("/usr/local/bin/ccbridge", "w", encoding="utf-8") as fh:
        fh.write(f'#!/bin/sh\nexec "{h}/software/ccbridge/bin/ccbridge" "$@"\n')
    os.chmod("/usr/local/bin/ccbridge", 0o755)
    d = repository("ve", "shared")
    run(["git", "remote", "add", "origin", SHARED], a, d, check=True)
    run(["install", "-d", "-m", "0755", os.path.dirname(STACK)], check=True)
    run(["install", "-d", "-o", a, "-g", a, "-m", "0700", STACK], check=True)
    run(["gpasswd", "-a", a, "docker"], check=True)         # as it is today; the switch must refuse it
    ccb("ve", "config", "--init", check=True)
    ccb("ve", "config", *settings("ve", "shared", "ccbridge"), check=True)
    ccb("ve", "store", "setup", limit=900, check=True)
    ccb("ve", "store", "start", limit=300, check=True)
    ccb("ve", "store", "import", limit=300, check=True)
    backup.before()
    ccb("ve", "config", "door=on", check=True)


def _mode(p):
    try:
        return os.stat(p).st_mode
    except OSError:
        return 0


def people_are_up():
    for p, account in PEOPLE.items():
        wait(f"{p}'s terminal server", lambda account=account: stat.S_ISSOCK(_mode(f"/run/factory-people/{account}/term.sock")), 180)


def different(before):
    """What is not as in `before`, but for the files that the running server makes and removes in its own two folders."""
    odd = sorted(set(run(["sh", "-c", LOOK]).stdout.splitlines()) ^ set(before.splitlines()))
    return [ln for ln in odd if not ln.startswith((f"{STACK}/data/", f"{STACK}/run/"))]


def there_and_back(before):
    """`--back` leaves the machine as it was but for what it says it keeps, the first person works in one account again, and packs again. -> its seconds"""
    began = time.monotonic()
    run([*SWITCH, "--back"], limit=600, check=True)
    odd = [ln for ln in different(before) if "/srv/factory-was-" not in ln]
    result(back_left_different=odd[:20])
    if odd:
        raise Fault(f"--back left something else than there was: {odd[:6]}")
    ccb("ve", "factory", "move", "--back", limit=300, check=True)
    took = round(time.monotonic() - began)                  # the backup's own proof is not part of it
    one_account_again()
    return took


def one_account_again():
    """Works again as before the switch, once its board is started as `move --back` says; and packs again."""
    a = PEOPLE["ve"]
    run(["gpasswd", "-a", a, "docker"], check=True)
    ccb("ve", "serve", limit=180, check=True)
    wait("the board of one account", lambda: ccb("ve", "task", "list").returncode == 0, 90, 2)
    backup.after_back()
    ccb("ve", "factory", "move", "--repo", home("ve") / "software/shared", limit=900, check=True)
    run(["gpasswd", "-d", PEOPLE["ve"], "docker"], check=True)


def switch():
    a, t = PEOPLE["ve"], {}
    shutil.copytree(TRIAL / "deploy", "/root/admin/deploy")
    got = run([*SWITCH, "--dry-run", *WHO])
    if got.returncode == 0 or "docker" not in got.stderr:
        raise Fault("switch.sh took an account that is in the group docker")
    began = time.monotonic()
    if "left out: shared" not in ccb("ve", "factory", "move", limit=900, check=True).stdout:
        raise Fault("move did not name the repository that it does not know")
    ccb("ve", "factory", "move", "--back", limit=300, check=True)
    began = time.monotonic()
    ccb("ve", "factory", "move", "--repo", home("ve") / "software/shared", limit=900, check=True)
    t["move"] = round(time.monotonic() - began)
    run(["gpasswd", "-d", a, "docker"], check=True)
    before = run(["sh", "-c", LOOK]).stdout
    run([*SWITCH, "--dry-run", *WHO], check=True)
    if odd := different(before):
        raise Fault(f"--dry-run changed something: {odd[:6]}")
    at = time.monotonic()
    run([*SWITCH, *WHO], limit=1500, check=True)
    t["switch"] = round(time.monotonic() - at)
    people_are_up()
    t["stands_still"] = round(time.monotonic() - began)
    if "nothing to do" not in run([*SWITCH, *WHO], limit=300, check=True).stdout:
        raise Fault("the second run of switch.sh changed something")
    backup.after_switch()
    t["back"] = there_and_back(before)
    run([*SWITCH, *WHO], limit=1500, check=True)
    people_are_up()
    backup.switched_again()
    backup.folder_away(lambda: run([*SWITCH, *WHO], limit=300, check=True))
    result(switch_seconds=t, refuses_docker=True, dry_run_changed_nothing=True, second_run_changed_nothing=True)


def after():
    for p, a in PEOPLE.items():
        ccb(p, "person", p, "--name", a.capitalize(), "--email", MAIL[p], check=True)
    ccb("ve", "share", "ve=4", "bo=4", check=True)
    ccb("bo", "config", *settings("bo", "shared", "notes"), check=True)
    for p in PEOPLE:
        ccb(p, "factory", "status", check=True)
    run(["git", "clone", "-q", SRV / "repos/shared.git", home("bo") / "software/shared"], PEOPLE["bo"], check=True,
        env={"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "safe.directory", "GIT_CONFIG_VALUE_0": "*"})
    run(["git", "remote", "set-url", "origin", SHARED], PEOPLE["bo"], home("bo") / "software/shared", check=True)      # one repository: one address
    ccb("bo", "factory", "repo", repository("bo", "notes"), limit=240, check=True)
    result(copies=core("""import json
from ccbridge import factory_core as f, mergeq_bare as m
t = m.table()
for r in t.values():                        # the core pushes to a bare repository of this machine
    r["origin"] = "/srv/factory/origin-" + r["dir"]
    f.git(["init", "-q", "--bare", r["origin"]])
f.write_table(t)
print(json.dumps(sorted(r["dir"] for r in t.values())))"""))


def go(_argv):
    SOCKETS.write_text(json.dumps(sorted(sockets())))       # before anything of ccbridge's: `attacks.listens` holds the distribution's against it
    for what, fn in (("the stand-ins", stand_ins), ("two accounts", accounts), ("the first person's factory, in one account", one_account),
                     ("the switch", switch), ("names, slots, the other repositories", after)):
        say(what)
        fn()
    return 0


if __name__ == "__main__":
    main(go)
