# -*- coding: utf-8 -*-
"""Queue: the account whose limit a start would hit, and what a job gets without a hold (docs/core/spec/queue.md, "The queue", "Lab and screen")."""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from marks import checks, differs # noqa: E402

SECOND = world.TOP + "/second"


def two_accounts(w):
    """A second repository that uses a second Claude account. Both are signed in as the stand-in needs it: files without a login in them."""
    w.sh(f"mkdir -p -m 700 {world.HOME}/.claude; git init -q --bare {SECOND}.git; git init -q {SECOND}; cd {SECOND}; echo two > b.py\n"      # a copy of the first would
         f"echo '*.go*' > .gitignore; git add .; git commit -qm two; git remote add origin {SECOND}.git; git push -qu origin main")           # count as the first
    def typed(words):                   # as the room's own person does: the command asks for the name again, on a terminal
        w.sh(f"cd {world.REPO}; printf 'other\\n' | script -qec '{w.tree}/bin/ccbridge account {words}' /dev/null")
    typed("add other")
    places = [p["folder"] for p in json.loads(w.cc("account", "list", "--json").out)["accounts"]]
    assert len(places) == 2, places
    user = {"hasCompletedOnboarding": True, "hasCompletedClaudeInChromeOnboarding": True,
            "projects": {r: {"hasTrustDialogAccepted": True} for r in (world.REPO, SECOND)}}
    for p in places:
        w.write(p + "/.credentials.json", "{}")
        w.write(p + "/.claude.json", json.dumps(user))
    typed(f"use other --repo {SECOND}")
    assert json.loads(w.cc("account", "list", "--json").out)["accounts"][1]["repos"] == [SECOND]


def at_its_limit(w, task):
    """Claude has told the task's job that its account is used up for an hour, as beacon writes it down."""
    now = time.time()
    with w.path(w.tasks()[task]["beacon_run"] + "/watch.jsonl").open("a") as fh:
        fh.write(json.dumps({"event": "wait", "kind": "rate_limit", "until": now + 3600, "ts": now}) + "\n")


@differs("QUEUE-14", "queue", "got a job at the limit")
def test_a_new_task_waits_for_the_limit_of_its_account():
    with world.World(config={"max_parallel": 3}) as w:
        a, _ = w.new("Alpha")
        w.working(a)
        at_its_limit(w, a)
        b, said = w.new("Beta")
        assert not w.jobs_of(b), "a new task got a job at the limit"
        assert "queued: " in said.out and w.tasks()[b]["queued_ts"]


@checks("QUEUE-14")
def test_a_usage_limit_holds_up_only_its_own_account():
    with world.World(config={"max_parallel": 1}) as w:
        two_accounts(w)
        a, _ = w.new("Alpha")
        w.working(a)
        b, _ = w.queued("Beta")
        w.cc(*w.words("Gamma", repo=SECOND))
        c = w.task_id("Gamma")
        at_its_limit(w, a)
        w.settings(max_parallel=3)
        w.tick()
        assert w.jobs_of(c), "the limit of one account held up the other"
        assert not w.jobs_of(b) and w.tasks()[b]["queued"]


@checks("QUEUE-41")
def test_a_job_without_the_hold_gets_no_way_to_the_screen():
    screen = {"DISPLAY": ":7", "WAYLAND_DISPLAY": "wayland-7", "XAUTHORITY": world.HOME + "/.Xauthority"}
    with world.World(config={"max_parallel": 3}) as w:
        a, _ = w.new("Alpha", env=dict(screen, FAKE_BEACON_SESSIONS=json.dumps(["env > seen.go.env"])))
        w.working(a)
        env = dict(ln.split("=", 1) for ln in (w.path(w.tasks()[a]["workdir"]) / "seen.go.env").read_text().splitlines() if "=" in ln)
        assert env.get("HOME") and not set(screen) & set(env), set(screen) & set(env)
        assert not w.processes("--real-only")                       # the server of the real screen
