# -*- coding: utf-8 -*-
"""Queue: a card whose model steps aside for one job (docs/core/spec/queue.md, "Time slots"). `docker` is a stand-in: a script that keeps the
container's state in a file and writes down each call."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from marks import checks  # noqa: E402

BOX = world.TOP + "/docker"
DOCKER = f"""#!/bin/sh
for name; do :; done
echo "$1 $name" >> {BOX}/calls
case "$1" in
inspect) cat {BOX}/state ;;
stop) [ -e {BOX}/stuck ] && {{ echo "it does not stop" >&2; exit 1; }}; echo exited > {BOX}/state ;;
start) echo running starting > {BOX}/state ;;
esac
"""


def with_model(**config):
    w = world.World(config=dict({"max_parallel": 9, "resources": {"card": {"capacity": 24000, "unit": "MB"}}, "support_model_keeps": {"card": 9000},
                                 "card_models": {"card": {"container": "a-model", "local": False}}}, **config))
    w.write(BOX + "/state", "running\n")
    w.write(BOX + "/calls", "")
    w.path(w.write(world.HOME + "/bin/docker", DOCKER)).chmod(0o755)
    return w


def calls(w, op):
    return [ln for ln in w.path(BOX + "/calls").read_text().splitlines() if ln.startswith(op + " ")]


def state(w):
    return w.path(BOX + "/state").read_text().strip()


def cut_off(w):
    """Alpha has the card, its model stopped for it; then the whole job is killed, and the runner with it that would bring the model back"""
    a, _ = w.new("Alpha", "--hold", "card=20000")
    w.working(a)
    assert state(w) == "exited" and calls(w, "stop") == ["stop a-model"]
    runner = w.jobs_of(a)[0]["pid"]
    for p in w.cell.ps():
        if runner in (p["session"], p["parent"]):
            w.cell.kill(p["pid"])


@checks("QUEUE-42", "QUEUE-44", "QUEUE-45")
def test_a_card_is_owed_until_its_model_answers():
    with with_model() as w:
        cut_off(w)
        world.until(lambda: w.tick() and state(w) == "running starting", "the model is started", 180 + w.slack())
        b, _ = w.queued("Beta", "--hold", "card=1000")              # it loads: the card is still owed, nobody gets any of it
        for r in [w.begin("tick") for _ in range(4)]:
            r.result()
        assert not w.jobs_of(b) and len(calls(w, "start")) == 1     # one start, though several looked
        w.write(BOX + "/state", "running healthy\n")
        world.until(lambda: w.tick() and w.jobs_of(b), "the card is free once its model answers", 120 + w.slack())
        assert len(calls(w, "start")) == len(calls(w, "stop")) == 1


@checks("QUEUE-43")
def test_a_model_that_does_not_stop_fails_the_job_before_its_worker():
    with with_model() as w:
        w.write(BOX + "/stuck", "")
        a, _ = w.new("Alpha", "--hold", "card=20000")
        w.ended(a)
        job = w.jobs_of(a)[0]
        assert job["state"] == "failed" and not w._sign(a, ".waiting").exists()
        assert "did not stop" in w.cc("digest", job["id"]).out
        b, _ = w.new("Beta", "--hold", "card=1000")
        world.until(lambda: w.tick() and w.jobs_of(b), "the card is free: its model never stopped", 60 + w.slack())


@checks("QUEUE-46")
@pytest.mark.parametrize("brake", ["pause on", "stop-all --yes --now"])
def test_a_brake_does_not_keep_the_model_from_coming_back(brake):
    with with_model() as w:
        a, _ = w.new("Alpha", "--hold", "card=20000")
        w.working(a)
        assert state(w) == "exited"
        w.cc(*brake.split(), limit=180)
        w.ended(a)
        world.until(lambda: state(w) == "running starting", "the model is started under the brake", 120 + w.slack())
        w.write(BOX + "/state", "running healthy\n")
        before = len(w.jobs())
        w.cc(*w.words("Beta"), code=0 if brake.startswith("pause") else 2)
        assert len(w.jobs()) == before, "the brake is off already, so this shows nothing"
