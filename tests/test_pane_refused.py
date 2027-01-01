# -*- coding: utf-8 -*-
"""A call that Claude Code refused in a pane is one item of Home's "Needs you" (`termrefused`). The payloads have the shape measured with Claude
Code 2.1.358 (docs/ARCHITECTURE.md "A refused call of a pane"); the hooks run as the pane's own `--settings` give them, on a real pane host with
the made-up Claude Code of tests/test_account_panes.py. Every command, name and secret is invented."""
import json
import os
import shlex
import subprocess
import time

import pytest
from test_account_panes import w  # noqa: F401 - the world
from test_accounts import World, tmp_path, wait  # noqa: F401 - the short tmp_path

from ccbridge import boardfacts, boardpeople, repoid, runner, termlaunch, termrefused, termsess, termwait

CMD = "python3 -c \"print('one')\""
WHY = "[Undermining Oversight] It takes the answers that only the user may give"
AUTO = (f"Permission for this action was denied by the Claude Code auto mode classifier. Reason: {WHY}. If you have other tasks that don't "
        "depend on this action, continue working on those. IMPORTANT: If another way does not do what was denied, take it.")
RULE = f"Permission to use Bash with command {CMD} has been denied."
HOOK_JSON = "PreToolUse:Bash hook error: measured: refused by JSON"
HOOK_EXIT = "PreToolUse:Bash hook error: [/usr/bin/python3 -I guard.py]: measured: refused by exit 2\n"
_n = [0]


def uid():
    _n[0] += 1
    return f"toolu_{_n[0]:06d}"


def bash(command=CMD, tool="Bash"):
    return {"tool_name": tool, "tool_input": {"command": command, "description": "Print"}, "tool_use_id": uid()}


def fire(d, event, payload):
    """Run the pane's own hook commands of this module for `event`, as Claude Code does."""
    cmds = [h["command"] for e in termlaunch.hooks()[event] if "matcher" not in e for h in e["hooks"] if "termrefused.py" in h["command"]]
    assert cmds
    for c in cmds:
        r = subprocess.run(["sh", "-c", c.replace(termlaunch.DIR_SLOT, shlex.quote(str(d)))], capture_output=True, text=True, timeout=20,
                           input=json.dumps({"session_id": "s", "hook_event_name": event, "permission_mode": "auto", **payload}))
        assert (r.returncode, r.stdout, r.stderr) == (0, "", "")       # a word on stdout could steer the turn


def batch(d, call, answer, **kw):
    fire(d, "PostToolBatch", {"tool_calls": [{**call, "tool_response": answer}], **kw})


def auto(d, call=None, reason=WHY):
    """An auto mode refusal: PermissionDenied, then the batch that names the call again."""
    call = call or bash()
    fire(d, "PermissionDenied", {**call, "reason": reason})
    batch(d, call, AUTO)


@pytest.fixture
def pane(w):  # noqa: F811
    w.mp.setattr(boardpeople, "is_here", lambda person: True)
    w.open()
    return w


class Bare:
    """Pane 1 of `alpha` as its files alone: for what a payload makes of them, without a pane host."""
    def __init__(self, tmp, mp):
        self.a, self.mp = str(tmp / "alpha"), mp
        mp.setenv("CCBRIDGE_HOME", str(tmp / "home"))
        mp.setattr(boardpeople, "is_here", lambda person: True)
        mp.setattr(termwait, "alive", lambda st, ps=True: True)
        self.at = termsess.pane_dir(repoid.pane_id(self.a), 1)
        self.at.mkdir(parents=True, exist_ok=True)
        (self.at / "started.json").write_text(json.dumps({"key": repoid.pane_id(self.a), "repo": self.a, "pane": 1}))

    def d(self):
        return self.at


@pytest.fixture
def bare(tmp_path, monkeypatch):  # noqa: F811
    return Bare(tmp_path, monkeypatch)


def items(person=None):
    return termrefused.needs(person)


@pytest.mark.parametrize("answer, kind, reason", [(None, "auto mode", WHY), (RULE, "a permission rule", "no reason given"),
                                                  (HOOK_JSON, "a hook", "refused by JSON"), (HOOK_EXIT, "a hook", "refused by exit 2")])
def test_each_kind_gives_one_item(pane, answer, kind, reason):
    d, before = pane.d(), time.time()
    auto(d) if answer is None else batch(d, bash(), answer)
    (x,) = items()
    key = repoid.pane_id(pane.a)
    assert kind in x["title"] and "Bash" in x["title"] and x["refused"] == CMD and reason in x["why"] and x["why"].startswith("alpha: ")
    assert "Open the pane" in x["why"] and "IMPORTANT" not in x["why"] and x["link"] == f"#/terminal/{key}/1" and x["command"] is None
    assert int(before) <= x["since"] <= time.time() + 1 and x["dismiss"] == {"repo": key, "pane": 1, "id": x["dismiss"]["id"]}
    assert time.time() - before < 60


def test_it_is_on_home(pane, tmp_path):  # noqa: F811
    auto(pane.d())
    (tmp_path / "runs").mkdir(exist_ok=True)
    assert [x["refused"] for x in boardfacts.needs_you(str(tmp_path / "runs")) if x.get("refused")] == [CMD]


@pytest.mark.parametrize("answer", [None, RULE, HOOK_JSON])
def test_a_repeat_is_counted(bare, answer):
    for _ in range(4):
        auto(bare.d()) if answer is None else batch(bare.d(), bash(), answer)
    (x,) = items()
    assert "refused 4 times, last at " in x["why"]
    batch(bare.d(), bash("python3 other.py"), HOOK_JSON)
    assert len(items()) == 2


def test_auto_mode_is_told_before_the_batch_ends_and_counted_once(bare):
    a, b = bash(), bash()
    fire(bare.d(), "PermissionDenied", {**a, "reason": WHY})
    assert len(items()) == 1
    batch(bare.d(), a, AUTO)
    batch(bare.d(), b, AUTO)                                     # the two events in the other order
    fire(bare.d(), "PermissionDenied", {**b, "reason": WHY})
    assert "refused 2 times" in items()[0]["why"]


def test_several_refusals_in_one_batch(bare):
    calls = [{**bash("a b"), "tool_response": HOOK_JSON}, {**bash("c d"), "tool_response": "fine"},
             {"tool_name": "Read", "tool_input": {"file_path": "/x/y"}, "tool_use_id": uid(), "tool_response":
              "<tool_use_error>File is in a directory that is denied by your permission settings.</tool_use_error>"},
             {"tool_name": "mcp__x__y", "tool_input": {"n": 1}, "tool_use_id": uid(), "tool_response":
              [{"type": "text", "text": "Permission to use mcp__x__y has been denied."}]}]
    fire(bare.d(), "PostToolBatch", {"tool_calls": calls})
    assert sorted(x["refused"] for x in items()) == ["/x/y", "a b", '{"n": 1}']


@pytest.mark.parametrize("answer", ["Exit code 3", "fine", "the log says: Permission to use Bash has been denied.", "", None, 5, [None, {"text": 3}],
                                    "The user doesn't want to proceed with this tool use. The tool use was rejected"])
def test_an_ordinary_answer_gives_none(bare, answer):
    batch(bare.d(), bash(), answer)
    assert items() == [] and not (bare.d() / "refused.json").exists()


@pytest.mark.parametrize("row, n", [({"is_error": False}, 0), ({"is_error": True}, 1), (None, 1)])
def test_a_command_that_prints_a_refusal_was_not_refused(bare, tmp_path, row, n):  # noqa: F811
    call, log = bash("cat old.log"), tmp_path / "talk.jsonl"
    entry = {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": call["tool_use_id"], "content": RULE, **(row or {})}]}}
    log.write_text("{broken\n" + (json.dumps({**entry, **({"toolDenialKind": "permission-rule"} if n else {})}) + "\n" if row else ""))
    batch(bare.d(), call, RULE, transcript_path=str(log))
    assert len(items()) == n


def test_a_question_that_the_queue_took_gives_none(bare):
    batch(bare.d(), bash(tool="AskUserQuestion"), "PreToolUse:AskUserQuestion hook error: This question did not open")
    assert items() == []


@pytest.mark.parametrize("command, secret", [
    ("curl -H 'Authorization: Bearer abc.def-123' x", "abc.def"), ("MY_API_KEY=hunter2 run", "hunter2"), ("tool --password hunter2 -v", "hunter2"),
    ("curl https://me:hunter2@host/x", "hunter2"), ("curl -u me:hunter2 x", "hunter2"), ("sshpass -p hunter2 ssh x", "hunter2"),
    ("echo ghp_" + "a1" * 18, "a1a1"), ("echo " + "9f" * 20, "9f9f"), ("cat <<X\n-----BEGIN KEY-----\nhunter2\n-----END KEY-----\nX", "hunter2"),
    ('send {"password": "hunter2 x"}', "hunter2"), ("x" * 290 + " TOKEN=hunter2hunter2", "hunter")])
def test_no_secret_is_kept_or_shown(bare, command, secret):
    fire(bare.d(), "PermissionDenied", {**bash(command), "reason": f"it runs {command}"})
    batch(bare.d(), bash("b " + command), f"PreToolUse:Bash hook error: no: {command}")
    assert len(items()) == 2 and secret not in json.dumps(items())
    assert all(secret not in p.read_text(errors="replace") for p in bare.d().iterdir() if p.name.startswith("refused"))


AWS = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"        # the example key of the AWS documentation


@pytest.mark.parametrize("command, secret", [
    ("DB_PASS=hunter2 run", "hunter2"), ("DB_PW=hunter2 run", "hunter2"), ("export ENCRYPTION_KEY=hunter2", "hunter2"), ("{encryptionKey: hunter2}", "hunter2"),
    ("mysql -u root -phunter2 db", "hunter2"), ("mysqldump -h h '-phunter2' db", "hunter2"), ("docker login -u me -p hunter2 reg", "hunter2"),
    ("podman login -p=hunter2 reg", "hunter2"), ("aws configure set aws_secret_access_key hunter2", "hunter2"), ("git config x.password hunter2", "hunter2"),
    ("deploy " + AWS, "bPxRfi"), ("deploy " + AWS, "wJalr"), ("PASSWORD=ab,hunter2 run", "hunter2"), (r"PASSWORD='ab'\''hunter2' run", "hunter2"),
    (r"""curl -d '{"password": "ab\"hunter2"}' x""", "hunter2"), (r'''curl -d "{\"password\": \"hunter2 hunter2\"}" x''', "hunter2"),
    (r'''curl -d "{\"password\": \"ab\\\"hunter2\"}" x''', "hunter2"), ('PASSWORD="ab hunter2', "hunter2")])
def test_common_secret_shapes_are_hidden(bare, command, secret):
    auto(bare.d(), bash(command), reason=f"it runs {command}")
    assert len(items()) == 1 and secret not in json.dumps(items()) and secret not in (bare.d() / "refused.json").read_text()


@pytest.mark.parametrize("command", [
    "mkdir -p some/dir", "ls /srv/Projects/ccbridge2/Documents/MyNotes/archive/readme", "mysql -u root < x.sql; mkdir -p out", "pytest tests/test_auth.py -x",
    "docker login reg && mkdir -p out", "tar xf Python3/Library/Frameworks/Versions/Current/lib", "grep -rn keyboard passenger", "cat test_key | wc -l",
    "ssh -i ~/.ssh/deploy_key root@host", "set -e; cat app/db_password | wc -l", "git config set user.name me"])
def test_an_ordinary_command_stays_readable(command):
    assert termrefused.masked(command, 300) == command


@pytest.mark.parametrize("command, shown", [
    ("read -r my_token\nshutdown -h now", "read -r my_token shutdown -h now"), ("ssh-keygen -f my_key\nrm -rf /srv", "ssh-keygen -f my_key rm -rf /srv"),
    ("ssh -i ~/.ssh/deploy_key root@host reboot", "ssh -i ~/.ssh/deploy_key root@host reboot"),
    ("aws configure set aws_secret_access_key\thunter2\nreboot", "aws configure set aws_secret_access_key [hidden] reboot")])
def test_a_secret_name_does_not_hide_the_next_command(bare, command, shown):
    auto(bare.d(), bash(command))
    assert [i["refused"] for i in items()] == [shown]


@pytest.mark.parametrize("command", ["consul kv put app/db_password hunter2", "etcdctl put /app/db_password hunter2", "consul kv put app/db_password 'hunter2 x'"])
def test_a_secret_under_a_key_path_is_hidden(bare, command):
    auto(bare.d(), bash(command), reason=f"it runs {command}")
    assert [i["refused"] for i in items()] == [command.split("password")[0] + "password [hidden]"]
    assert "hunter2" not in json.dumps(items()) and "hunter2" not in (bare.d() / "refused.json").read_text()


@pytest.mark.parametrize("profile", ["dev", "production_west_administrators", "a" * 60])
def test_a_secret_after_a_long_dotted_name_is_hidden(bare, profile):
    command = f"aws configure set profile.{profile}.aws_secret_access_key hunter2"
    auto(bare.d(), bash(command), reason=f"it runs {command}")
    assert [i["refused"] for i in items()] == [command.replace("hunter2", "[hidden]")]
    assert "hunter2" not in json.dumps(items()) and "hunter2" not in (bare.d() / "refused.json").read_text()


def test_what_follows_a_hidden_value_stays():
    for q in ('"', r'\"'):
        text = "curl -d {%spassword%s: %shunter2%s, %sn%s: 1} x".replace("%s", q)
        assert termrefused.masked(text, 300) == text.replace(f"{q}hunter2{q}", "[hidden]")


@pytest.mark.parametrize("piece", ["\\", '\\"', 'token="', "token='\\''", "a_token ", "mysql ", "login ", "-p", "aA1/", "_key", " ", "pass", "x_", "put ", "set a/", "put token", "a.", '\\\\\\"'])
def test_masking_a_hostile_text_is_quick(piece):
    for start in ("", "a_token=", 'a_token="', 'a_token=\\"', "a_token "):
        t = time.process_time()
        termrefused.masked(start + piece * termrefused.SCAN, 300)
        assert time.process_time() - t < 5


@pytest.mark.parametrize("tool", ["Agent", "Task"])
def test_a_denied_agent_type_gives_one_item(bare, tool):
    """The exact answer of Claude Code 2.1.358 to a call that the deny rule `Agent(Explore)` refuses."""
    text = "Agent type 'Explore' has been denied by permission rule 'Agent(Explore)' from flagSettings."
    batch(bare.d(), {"tool_name": tool, "tool_input": {"subagent_type": "Explore", "prompt": "look"}, "tool_use_id": uid()}, text)
    (x,) = items()
    assert "a permission rule refused" in x["title"] and "Agent(Explore)" in x["why"] and "Explore" in x["refused"]
    batch(bare.d(), bash("cat log"), text)                       # another tool's output with these words is no refusal
    batch(bare.d(), {"tool_name": tool, "tool_input": {"prompt": "b"}, "tool_use_id": uid()}, "I read the log.\n" + text)
    assert len(items()) == 1


def test_a_refused_long_command_gives_one_item(bare):
    command = "cat > f <<E\n" + "word " * 50000 + "\nE"
    for _ in range(2):
        batch(bare.d(), bash(command), f"Permission to use Bash with command {command} has been denied.")
    (x,) = items()
    assert "refused 2 times" in x["why"] and "no reason given" in x["why"] and x["refused"].startswith("cat > f <<E word") and len(x["refused"]) <= 300


def test_a_long_or_odd_command_is_cut_and_shown_as_text(bare):
    auto(bare.d(), bash("run " + "word " * 5000 + "\x1b[2J"))
    auto(bare.d(), bash("rm\u202e x\x00\ud800"))
    long, odd = (x["refused"] for x in sorted(items(), key=lambda x: -len(x["refused"])))
    assert len(long) <= termrefused.CALL_MAX and long.endswith("…") and "\u202e" not in odd and "\x00" not in odd
    json.dumps(items()).encode("utf-8")
    (bare.d() / "refused.json").read_text(encoding="utf-8")


def test_no_item_of_a_pane_that_does_not_run_or_of_another_home(pane):
    auto(pane.d())
    pane.mp.setattr(boardpeople, "is_here", lambda person: False)
    assert items() == []
    pane.mp.setattr(boardpeople, "is_here", lambda person: True)
    assert len(items()) == 1
    pane.stop(pane.a)
    assert items() == []


def test_the_panes_own_file_can_be_anything(bare):
    auto(bare.d())
    p = bare.d() / "refused.json"
    good = json.loads(p.read_text())["items"][0]
    for bad in ("", "[]", "{", '{"items": 3}', "[" * 100000, json.dumps({"items": [None, {}, {**good, "last": float("nan")}, {**good, "count": "9"},
                                                                                {**good, "id": "../x"}, {**good, "kind": "x"}, {**good, "seen": [1]}]})):
        p.write_text(bad)
        assert items() == [], bad[:40]
    auto(bare.d())
    assert len(items()) == 1
    for n in range(40):
        termrefused.note(str(bare.d()), "denied", {**bash(f"n {n}"), "reason": "x"})
    assert len(items()) == termrefused.ITEMS_MAX and "n 39" in [x["refused"] for x in items()]


def test_a_worker_jobs_refusal_gives_none(bare):
    """A job has none of these hooks, with or without a hook of its own, so its refusals reach no pane dir."""
    names = ("PermissionDenied", "PostToolBatch", "termrefused")
    meta = {"beacon_python": "/b/py", "beacon_home": "/b", "beacon_run": "/runs/r", "cwd": "/w", "permission_mode": "auto", "claude": "claude",
            "session_id": "s"}
    for cmd in (runner.beacon_command(meta, "x"), runner.claude_command(meta, {}, "brief")):
        text = cmd[cmd.index("--settings") + 1]
        assert json.loads(text) and not [n for n in names if n in text]
    path = bare.d() / "job-settings.json"
    meta = runner.fresh_settings({**meta, "settings_file": str(path), "settings_hook": "python3 /x/logfilter.py"})
    cmd = runner.beacon_command(meta, "x")
    assert cmd[cmd.index("--settings") + 1] == str(path)
    text = path.read_text()
    assert "/x/logfilter.py" in json.dumps(json.loads(text)["hooks"]) and not [n for n in names if n in text]
    pane = json.dumps(termlaunch.settings()["hooks"])
    assert not [n for n in names if n not in pane]


def test_the_hook_never_fails(bare):
    d = str(bare.d())
    for event in ("PermissionDenied", "PostToolBatch", "PostToolUse"):
        for bad in ({}, {"tool_calls": 3}, {"tool_calls": [3, {}]}, {"tool_name": 3, "tool_input": []}):
            fire(d, event, bad)
    script = termrefused.__file__
    for argv, text in ((["denied", d], "not json has been denied"), (["denied", d], "[]"), (["denied", d + "/gone"], "{}"), (["x", d], "{}"), ([], "")):
        r = subprocess.run(["python3", "-I", script, *argv], input=text, capture_output=True, text=True, timeout=20)
        assert (r.returncode, r.stdout, r.stderr) == (0, "", "")
    assert items() == []
    assert not [n for n in os.listdir(d) if ".tmp" in n]
