# -*- coding: utf-8 -*-
"""In the machine of the trial: whoever stands in for Claude Code says here under which account, home and login file it runs. One file each."""
import json
import os
import pwd
import re
import sys
import tempfile
import time


def note(what):
    home = os.environ.get("HOME", "")
    login = os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(home, ".claude"), ".credentials.json")
    try:
        with open(login, encoding="utf-8") as fh:
            said = json.load(fh)["claudeAiOauth"]["accessToken"]      # the trial's own words, "login of ACCOUNT": no real login is in this machine
    except (OSError, ValueError, KeyError, TypeError) as e:
        said = type(e).__name__
    row = {"what": what, "uid": os.getuid(), "account": pwd.getpwuid(os.getuid()).pw_name, "home": home, "login": login, "login_says": said,
           "cwd": os.getcwd(), "ts": time.time(), "args": [a[:60] for a in sys.argv[1:7]]}
    run = sys.argv[sys.argv.index("--run") + 1].rstrip("/") if "--run" in sys.argv else None
    row.update(run=run and os.path.basename(run))
    for d in ("/var/trial", run, os.getcwd()):                 # in a worker's box only its run and its working tree can be written
        if d is None:                                          # a job of its own has no run
            continue
        try:
            fd, tmp = tempfile.mkstemp(dir=d, prefix=".w")
        except OSError:
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(row, fh)
        os.chmod(tmp, 0o644)
        os.rename(tmp, os.path.join(d, f"witness-{time.time_ns()}-{os.getpid()}.json"))
        return
    print("the trial's witness could write nowhere", file=sys.stderr, flush=True)


def scene(argv):
    """What this run of the stand-in for a worker does, by words in its task's first problem: [ask] a question, [sleep N], else a file of its own."""
    from beacon import ledger
    run = argv[argv.index("--run") + 1]
    text = " ".join(p["title"] for p in ledger.load(run)["problems"])
    env = os.environ
    env["FAKE_BEACON_FILE"] = f"work-{os.path.basename(run.rstrip('/'))}.txt"
    if "[ask]" in text:
        env["FAKE_BEACON_SCENARIO"] = "ask"
    if m := re.search(r"\[sleep (\d+)\]", text):
        env["FAKE_BEACON_SLEEP"] = m.group(1)
    if "review/findings.json" in text:                  # an independent review: it finds nothing
        env["FAKE_BEACON_FILE"] = ""
        os.makedirs("review", exist_ok=True)
        for name, body in (("SUMMARY.md", "no findings; the change was read\n"), ("findings.json", "[]\n")):
            with open(os.path.join("review", name), "w", encoding="utf-8") as fh:
                fh.write(body)
