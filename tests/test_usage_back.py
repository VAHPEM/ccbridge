# -*- coding: utf-8 -*-
"""Panes whose turn the usage limit cut go on by themselves when usage is back (27 Dec 2026): no start before
(`waits_for_usage`), one start per failure after (`starts_once`), the probe (`probe`), subagents that ended without a
SubagentStop (`subagent`), the board's line (`board_line`). The real round (`termrestart.check_all`) and the real hook
on a temporary home; the model's program is a script that records how it was called; no real pane, no model."""
import json
import os
import sys
import time
from types import SimpleNamespace

import pytest
from test_missed_wake import message
from test_pane_goes_on import PLAN, TASK, T, live, shell, work  # noqa: F401 - fixtures
from test_pane_restore import env, pane as pane_of, repo  # noqa: F401 - fixture

from ccbridge import (config, eureka_ids, pause, ptyhost, termctx, termhandoff, termhook, termidle, termrecord, termrestart,
                      termscan, termwait)

FAKE = r"""#!%s
import json, os, sys, time
home = os.path.dirname(os.path.abspath(__file__))
with open(home + "/calls", "a") as fh:
    fh.write(json.dumps({"argv": sys.argv[1:], "keys": [k for k in os.environ if k.startswith("ANTHROPIC")]}) + "\n")
says = open(home + "/says").read()
if says == "hang":
    time.sleep(120)
print(json.dumps({"type": "result", "subtype": "success", "is_error": says != "ok", "result": says}))
sys.exit(says != "ok")
"""


@pytest.fixture
def world(env, live, work, monkeypatch):  # noqa: F811
    """Panes at the limit under the real round; `w.says(...)`: what the model answers now; `w.t`: the clock."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-key")
    monkeypatch.setattr(termwait, "no_watch", lambda key, now=None: [])
    monkeypatch.setattr(termrestart, "fingerprint", lambda rp, pane: "0" * 16)
    fake = config.home() / "fake"
    fake.mkdir()
    (fake / "model").write_text(FAKE % sys.executable)
    (fake / "model").chmod(0o755)
    w = SimpleNamespace(env=env, work=work, t=time.time(), slept=[], cfg=dict(env.cfg, claude=str(fake / "model")))
    limit = sys.modules.get("ccbridge.termlimit")                  # looked up, not imported: the old code has none
    if limit:
        monkeypatch.setattr(limit, "_sleep", w.slept.append)
        monkeypatch.setattr(limit, "_last_start", [None])

    def says(text):
        (fake / "says").write_text(text)

    def calls():
        return [json.loads(x) for x in (fake / "calls").read_text().splitlines()] if (fake / "calls").exists() else []

    def hook(d, event, **payload):
        w.t += 1
        termhook.update(str(d), event, payload)

    def fail(d):
        hook(d, "stop", hook_event_name="StopFailure", error="rate_limit", error_details="You've hit your weekly limit")

    def make(n=2, cut=True):
        """Pane `n` (an owner's Eureka too), its first turn cut by the limit or still going. -> its dir"""
        if type(n) is int and n < 7:
            d = live(n)[1]
        else:
            rp = repo(env)
            key, d = pane_of(env, rp, n, state="running", record=False)
            env.alive[str(d)] = True
            ptyhost.write_json(str(d / "started.json"), {"key": key, "repo": rp, "pane": n, "rules": "0" * 16})
        hook(d, "start", source="startup")
        hook(d, "prompt")
        if cut:
            fail(d)
        return d

    def round_(later=1.0, **over):
        """One round of the terminal server, `later` seconds on; a probe it started has then ended. -> {pane: outcome}"""
        w.t += later
        got = termrestart.check_all(dict(w.cfg, **over))
        for p in list(termhandoff._procs.values()):
            if (fake / "says").read_text() != "hang":
                p.wait(30)
        return {pane: why for (_key, pane), why in got.items()}

    def again(d, cut):
        """The new session of a start: its first message, whose turn the limit cuts again (or that ends well)."""
        os.unlink(d / "activity.json")                             # as `termsess.start` does
        hook(d, "start", source="resume")
        hook(d, "prompt")
        if cut:
            fail(d)
        else:
            hook(d, "stop", hook_event_name="Stop", last_assistant_message="Done.")

    monkeypatch.setattr(time, "time", lambda: w.t)
    w.__dict__.update(make=make, hook=hook, fail=fail, round=round_, again=again, says=says, calls=calls)
    says("limit")
    yield w
    for key in list(termhandoff._procs):
        termhandoff.cancel(key)


def stale(monkeypatch):
    monkeypatch.setattr(termrestart, "fingerprint", lambda rp, pane: "1" * 16)


def woken(n=2):
    return next(e for e in termrecord.read_record().values() if e["pane"] == n).get("woken")


def asleep(monkeypatch, n=2):
    monkeypatch.setattr(termwait, "no_watch", lambda key, now=None: [{"pane": n, "events": {TASK: ["finish j1"]}}])


# --- no start without usage --------------------------------------------------------------------------------------------
@pytest.mark.parametrize("cause", ["asleep", "rules", "context"])
def test_waits_for_usage_without_usage(world, monkeypatch, cause):
    d, over = world.make(), {}
    if cause == "asleep":
        asleep(monkeypatch)
    elif cause == "rules":
        stale(monkeypatch)
    else:
        over = {"pane_ctx_restart": {"r1": 50000}}
        world.env.tokens[2] = 90000
        monkeypatch.setattr(termctx, "session_id", lambda rp, pane: "11111111-2222-3333-4444-555555555555")
        monkeypatch.setattr(termhandoff, "start", lambda *a: {"error": "a handoff was asked for without usage"})
    for later in (0, 400, 400):
        assert world.round(later, **over) == {2: "waits for usage"}
    assert world.env.calls == [] and not woken()
    assert termhook._load(str(d))["failed"]


def test_waits_for_usage_an_episode_marked_by_a_start_that_failed_is_open_again(world, monkeypatch):
    """01:09: started as asleep, still no usage, its first turn cut at once; the mark kept it asleep for ever."""
    asleep(monkeypatch)
    d = world.make(cut=False)
    world.hook(d, "stop", hook_event_name="Stop", last_assistant_message="Done.")
    assert world.round() == {2: "restarted"} and woken() == {TASK: ["finish j1"]}
    world.again(d, cut=True)
    assert world.round(400) == {2: "waits for usage"}
    assert not woken() and len(world.env.calls) == 1


def draft(world, d, there):
    ptyhost.write_json(str(d / "input.json"), {"at": world.t - 999, "draft": there})


def held(world):
    """Panes 2 and 3 were cut and usage is back: 3 was started again and works, a draft holds 2. -> their dirs"""
    a, b = world.make(2), world.make(3)
    draft(world, a, True)
    world.says("ok")
    world.round()
    assert world.round(15) == {2: "unsent input in the pane", 3: "restarted"}
    world.again(b, cut=False)
    return a, b


def test_waits_for_usage_gone_again_before_a_held_pane_starts(world):
    a, b = held(world)
    world.t += 3600
    world.says("limit")
    world.hook(b, "prompt")
    world.fail(b)                                                  # the same account is at its limit again
    draft(world, a, False)
    for later in (0, 15, 400, 15):                                 # before, between and after the probes' answers
        assert world.round(later) == {2: "waits for usage", 3: "waits for usage"}
    assert len(world.env.calls) == 1
    world.says("ok")
    world.round(400)
    assert world.round(15) == {2: "restarted", 3: "restarted"} and len(world.env.calls) == 3


def test_waits_for_usage_a_held_pane_starts_on_its_proof_while_usage_is_there(world):
    a, _ = held(world)
    world.t += 3600
    draft(world, a, False)
    assert world.round(15)[2] == "restarted"


@pytest.mark.parametrize("says, gone", [("You've hit your weekly limit", True), ("Unable to connect", False)])
def test_waits_for_usage_a_probe_the_limit_answered_ends_an_older_proof(world, says, gone):
    from ccbridge import termlimit
    world.make()
    world.says(says)
    world.round()                                                  # the probe is asked
    asked = termlimit.read()["probe"]["asked"]
    world.round(15)
    doc = termlimit.read()
    assert "back" not in doc and (doc["gone"] == asked) is gone    # no network: nothing is known


def test_waits_for_usage_other_errors_are_as_before(world, monkeypatch):
    d = world.make(cut=False)
    world.hook(d, "stop", hook_event_name="StopFailure", error="server_error")
    assert world.round() == {2: "fresh"} and world.calls() == []
    stale(monkeypatch)
    assert world.round(400) == {2: "restarted"}


# --- once usage is back ------------------------------------------------------------------------------------------------
def test_starts_once_every_pane_starts_again_once(world):
    owner = eureka_ids.of_owner("r1/p2")
    for n in (2, 3, 7, owner):
        world.make(n)
    world.work(T(PLAN, "r1/p2", "plan", mode="plan"))              # pane 2 owns a plan only, pane 3 nothing
    assert set(world.round().values()) == {"waits for usage"}
    world.says("ok")
    assert set(world.round(100).values()) == {"waits for usage"}   # the first probe's answer: none
    world.round(300)                                               # the second is asked
    assert world.round(15) == {n: "restarted" for n in (2, 3, 7, owner)}
    assert sorted(str(c["pane"]) for c in world.env.calls) == sorted(["2", "3", "7", owner])
    for c in world.env.calls:
        assert c["restart"]["mode"] == "resume" and "usage is back" in c["restart"]["message"]
        assert "`ccbridge tick --wait 0`" in c["restart"]["message"]
    assert f"--plan {PLAN}" in next(c for c in world.env.calls if c["pane"] == 2)["restart"]["message"]
    assert len(world.slept) == 3 and 0 < max(world.slept) <= 3     # a few seconds apart
    for later in (15, 400, 4000):                                  # even if no hook ever tells of the new session
        assert "restarted" not in world.round(later).values()
    assert len(world.env.calls) == 4


def test_starts_once_a_second_failure_waits_again_without_a_loop(world):
    """The probe's model has usage, the pane's own has none: every start fails at once."""
    d = world.make()
    world.says("ok")
    starts, t0 = [], world.t
    for _ in range(4 * 60 * 6):                                    # six hours, a round every 15 s
        if world.round(15) == {2: "restarted"}:
            starts.append(world.t - t0)
            world.again(d, cut=True)
    gaps = [b - a for a, b in zip(starts, starts[1:])]
    assert starts[0] < 60 and 900 <= gaps[0] < 1300 and gaps == sorted(gaps) and gaps[1] >= 1800
    assert len(starts) <= 6 and len(world.calls()) <= 8            # nor is a probe spent that could not help


def test_starts_once_a_new_failure_later_is_no_repetition(world):
    d = world.make()
    world.says("ok")
    world.round()
    assert world.round(15) == {2: "restarted"}
    world.again(d, cut=False)
    world.t += 4000
    world.hook(d, "prompt")
    world.fail(d)
    world.round()
    assert world.round(15) == {2: "restarted"} and len(world.env.calls) == 2


def test_starts_once_a_turn_that_began_later_and_ended_well_is_the_proof(world):
    cut = world.make(2, cut=False)
    d = world.make(3, cut=False)
    world.fail(cut)                                                # pane 3's turn began before this: no proof
    world.hook(d, "stop", hook_event_name="Stop", last_assistant_message="Done.")
    assert world.round(0, pane_usage_probe=False)[2] == "waits for usage"
    world.hook(d, "prompt")
    assert world.round(0, pane_usage_probe=False)[2] == "waits for usage"
    world.hook(d, "stop", hook_event_name="Stop", last_assistant_message="Done.")
    assert world.round(0, pane_usage_probe=False) == {2: "restarted", 3: "fresh"}
    assert world.calls() == []


def test_starts_once_time_alone_is_no_proof(world):
    world.make()
    assert world.round(8 * 24 * 3600) == {2: "waits for usage"}


@pytest.mark.parametrize("case, why", [
    ("draft", "unsent input in the pane"), ("typed", "typed recently"), ("background", "background command running"),
    ("off", "auto restart off (pane_auto_restart)"), ("pause", "fresh"), ("asked", "fresh")])
def test_starts_once_the_guards_of_a_restart_hold(world, monkeypatch, case, why):
    d, over = world.make(), {}
    world.says("ok")
    world.round()
    if case in ("draft", "typed"):
        ptyhost.write_json(str(d / "input.json"), {"at": world.t - (999 if case == "draft" else 0), "draft": case == "draft"})
    elif case == "background":
        monkeypatch.setattr(termscan, "_processes", lambda: ({999998: [7]}, {999998: "session", 7: shell("make")}))
    elif case == "off":
        monkeypatch.setattr(termrestart.termlimit, "is_back", lambda doc, d, at: True)
        over = {"pane_auto_restart": False}
    elif case == "pause":
        monkeypatch.setattr(pause, "peek", lambda cfg=None: {"at": 1})
    else:
        monkeypatch.setattr(termwait, "open_ask", lambda d: ("asked", 1.0))
    assert world.round(15, **over) == {2: why} and world.env.calls == []


def test_starts_once_a_long_conversation_goes_on_with_its_handoff(world, monkeypatch):
    d = world.make()
    world.env.tokens[2] = 400000
    monkeypatch.setattr(termctx, "session_id", lambda rp, pane: "11111111-2222-3333-4444-555555555555")
    asked, real = [], termhandoff.poll
    monkeypatch.setattr(termhandoff, "start", lambda d, rp, sid, now=None: asked.append(1) or {"nonce": "n"})
    monkeypatch.setattr(termhandoff, "poll", lambda k, a, now=None, limit=None: real(k, a, now, limit) if limit else "done")
    monkeypatch.setattr(termhandoff, "read", lambda d, ask: "WHERE I WAS")
    assert world.round() == {2: "waits for usage"} and not asked
    world.says("ok")
    world.round(300)
    assert world.round(15) == {2: "handoff being written"} and world.round(15) == {2: "restarted"}
    assert "WHERE I WAS" in world.env.calls[-1]["restart"]["handoff"] and "usage is back" in message(world.env.calls[-1])
    assert termrestart.last_restart(json.loads((d / "started.json").read_text())["repo"], 2)["trigger"] == "usage"


# --- the probe -----------------------------------------------------------------------------------------------------------
def test_probe_only_while_a_pane_stands_there(world):
    d = world.make(cut=False)
    for _ in range(3):
        world.round(400)
    assert world.calls() == []
    world.fail(d)
    world.round(1)
    assert len(world.calls()) == 1
    world.env.alive[str(d)] = False                                # its host is gone
    world.round(400)
    world.round(400)
    assert len(world.calls()) == 1


def test_probe_at_most_every_five_minutes_over_all_panes(world):
    for n in (1, 2, 3):
        world.make(n)
    t0, at = world.t, []
    for _ in range(100):
        before = len(world.calls())
        world.round(15)
        at += [world.t] * (len(world.calls()) - before)
    assert len(at) == 5 and min(b - a for a, b in zip(at, at[1:])) >= 300 and at[0] - t0 < 60


def test_probe_is_small_and_has_nothing(world):
    world.make()
    world.round()
    (call,) = world.calls()
    argv = call["argv"]
    assert call["keys"] == []                                      # no API key
    for flag, value in (("--model", "haiku"), ("--tools", ""), ("--setting-sources", ""), ("--max-turns", "1"),
                        ("--permission-mode", "dontAsk")):
        assert argv[argv.index(flag) + 1] == value
    assert {"-p", "--strict-mcp-config", "--no-session-persistence", "--disable-slash-commands"} <= set(argv)
    assert "--mcp-config" not in argv and "--resume" not in argv
    assert json.loads(argv[argv.index("--settings") + 1]) == {"disableAllHooks": True}


def test_probe_one_at_a_time_and_ends_at_its_time_limit(world):
    world.make()
    world.says("hang")
    world.round()
    (p,) = termhandoff._procs.values()
    world.round(15)
    world.round(15)
    assert p.poll() is None and len(termhandoff._procs) == 1
    assert world.round(60) == {2: "waits for usage"}
    assert p.poll() is not None and not termhandoff._procs


def test_probe_one_a_restarted_server_lost_is_no_proof(world):
    world.make()
    world.says("hang")
    world.round()
    ((key, p),) = termhandoff._procs.items()
    del termhandoff._procs[key]                                    # the server that started it is gone
    try:
        assert world.round(15) == {2: "waits for usage"}
        assert p.wait(20) is not None                              # found by its tag and ended
    finally:
        if p.poll() is None:
            p.kill()


@pytest.mark.parametrize("off", ["pane_usage_probe", "pane_auto_restart"])
def test_probe_can_be_switched_off(world, off):
    world.make()
    world.round(0, **{off: False})
    assert world.calls() == []
    world.says("hang")
    world.round(1)
    (p,) = termhandoff._procs.values()
    world.round(15, **{off: False})
    assert p.poll() is not None                                    # also one under way


def test_probe_config_key():
    assert config.load()["pane_usage_probe"] is True


def test_probe_none_in_a_pause(world, monkeypatch):
    world.make()
    world.round()
    assert len(world.calls()) == 1
    monkeypatch.setattr(pause, "peek", lambda cfg=None: {"at": 1})
    world.round(400)
    assert len(world.calls()) == 1


# --- subagents that ended without a SubagentStop --------------------------------------------------------------------------
SID = "0c0c0c0c-1111-2222-3333-444444444444"


def note(aid, status, ts, kind="user"):
    """As Claude Code writes it: the program's own pattern (version 2.1.358), the tags and entry types as in real records."""
    text = (f"<task-notification>\n<task-id>{aid}</task-id>\n<tool-use-id>toolu_1</tool-use-id>\n<output-file>/x/{aid}.output"
            f"</output-file>\n<status>{status}</status>\n<summary>Agent \"look\" ended</summary>\n<note>n</note>\n</task-notification>")
    ts = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(ts))

    def said(role, content):
        return {"type": role, "timestamp": ts, "message": {"role": role, "content": content}}
    return {"user": said("user", text), "blocks": said("user", [{"type": "text", "text": text}]),
            "queue": {"type": "queue-operation", "operation": "enqueue", "timestamp": ts, "content": text},
            "attachment": {"type": "attachment", "timestamp": ts, "attachment": {
                "type": "queued_command", "prompt": text, "commandMode": "task-notification"}},
            "quoted": said("user", [{"type": "tool_result", "tool_use_id": "t", "content": text}]),
            "told": said("assistant", [{"type": "text", "text": text}]), "typed": said("user", "Look: " + text)}[kind]


@pytest.fixture
def agents(world, monkeypatch, tmp_path):
    """`agents(ids, entries, own)`: a pane at the limit, usage back, whose hook still lists `ids`; `entries`: its
    conversation; `own`: [(id, when its own transcript was last written)]. -> the round's outcome"""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "cc"))

    def make(ids, entries, own=()):
        d = world.make(cut=False)
        world.hook(d, "start", source="startup", session_id=SID)
        world.hook(d, "prompt")
        for a in ids:
            world.hook(d, "substart", agent_id=a)
        world.fail(d)
        rp = json.loads((d / "started.json").read_text())["repo"]
        path = termctx.project_dir(rp) / f"{SID}.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text("".join(json.dumps(e) + "\n" for e in entries))
        for aid, mtime in own:
            f = path.with_suffix("") / "subagents" / f"agent-{aid}.jsonl"
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("{}\n")
            os.utime(f, (mtime, mtime))
        world.says("ok")
        world.round()
        return world.round(15)[2]
    return make


def test_subagent_killed_and_failed_ones_are_over(world, agents):
    t = world.t
    ends = [note("a1", "killed", t, "user"), note("a2", "killed", t, "queue"), note("a3", "failed", t, "attachment"),
            note("a4", "failed", t, "blocks")]
    assert agents(["a1", "a2", "a3", "a4"], ends, [("a1", t - 2), ("a3", t + 1)]) == "restarted"


def test_subagent_one_that_still_runs_blocks(world, agents):
    assert agents(["a1", "a2"], [note("a1", "killed", world.t)]) == "subagents running"
    assert world.env.calls == []


@pytest.mark.parametrize("kind", ["quoted", "told", "typed"])
def test_subagent_a_quoted_end_is_none(world, agents, kind):
    assert agents(["a1"], [note("a1", "killed", world.t, kind)]) == "subagents running"


def test_subagent_one_sent_on_after_its_end_runs(world, agents):
    assert agents(["a1"], [note("a1", "completed", world.t)], [("a1", world.t + 60)]) == "subagents running"


@pytest.mark.parametrize("entry", [None, "status", "event"])
def test_subagent_in_doubt_it_runs(world, agents, entry):
    e = note("a1", "running" if entry == "status" else "killed", world.t)
    if entry == "event":
        e["message"]["content"] = ("<task-notification>\n<task-id>a1</task-id>\n<summary>Monitor event</summary>\n"
                                   "<status>killed</status>")
    assert agents(["a1"], [e] if entry else []) == "subagents running"


# --- the board's line ----------------------------------------------------------------------------------------------------
def lines():
    return {"owner" if ":e:" in i["id"] else i["id"].rpartition(":")[2]: i["attention"] for i in termidle.stuck()}


def test_board_line_lists_every_pane_with_a_step_that_can_be_followed(world):
    owner = eureka_ids.of_owner("r1/p2")
    for n in (2, 7, owner):
        world.make(n)
    world.round()
    got, rp = lines(), repo(world.env)
    assert set(got) == {"2", "7", "owner"}
    for line in got.values():
        assert "cut by the usage limit" in line and "waits for usage" in line and "presses its Restart" not in line
    assert "Stop, then Start, in the Terminal tab" in got["2"]
    assert f"`ccbridge eureka restart --repo {rp}`" in got["7"]
    assert f"`ccbridge eureka restart --repo {rp} --owner r1/p2`" in got["owner"] and "Eureka of r1/p2" in got["owner"]


def test_board_line_usage_is_back_and_a_background_command_blocks(world, monkeypatch):
    d = world.make()
    monkeypatch.setattr(termscan, "_processes", lambda: ({999998: [7]}, {999998: "session", 7: shell("make")}))
    assert "waits for usage" in lines()["2"] and "background command running" in lines()["2"]
    world.says("ok")
    world.round()
    assert world.round(15) == {2: "background command running"}
    line = lines()["2"]
    assert "waits for usage" not in line and "usage is back" in line and "its start waits: background command running" in line
    monkeypatch.setattr(termscan, "_processes", lambda: ({}, {1: "init"}))
    assert world.round(15) == {2: "restarted"}
    assert "started again once already" in lines()["2"]
    world.again(d, cut=False)
    assert lines() == {}


def test_board_line_says_when_nothing_will_start_it(world, monkeypatch):
    world.make()
    monkeypatch.setattr(config, "load", lambda: dict(world.cfg, pane_auto_restart=False))
    assert "pane_auto_restart is off" in lines()["2"]
    monkeypatch.setattr(config, "load", lambda: dict(world.cfg, pane_usage_probe=False))
    assert "pane_usage_probe is off" in lines()["2"]
