# -*- coding: utf-8 -*-
"""A stand-in for Claude Code and a home, for the tests of `ccbridge reader`. The session's environment is a list of what may go in, so
the stand-in is told what to do by a file beside itself (`plan.json`) and writes there what it saw (`seen.json`)."""
import json
import os
import stat
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

FAKE = """#!%s
import json, os, subprocess, sys, time
at = os.path.dirname(os.path.abspath(__file__))
plan = json.load(open(os.path.join(at, "plan.json")))
child = subprocess.Popen(["sleep", "300"]).pid if plan.get("child") else None
seen = {"argv": sys.argv[1:], "env": dict(os.environ), "cwd": os.getcwd(), "files": os.listdir("."), "stdin": sys.stdin.read(),
        "pid": os.getpid(), "sid": os.getsid(0), "child": child}
json.dump(seen, open(os.path.join(at, "seen.tmp"), "w"))
os.rename(os.path.join(at, "seen.tmp"), os.path.join(at, "seen.json"))
for e in plan["events"]:
    print(json.dumps(e), flush=True)
time.sleep(plan.get("sleep", 0))
sys.exit(plan.get("code", 0))
"""
INIT = {"type": "system", "subtype": "init", "tools": ["WebFetch", "WebSearch"], "mcp_servers": [], "apiKeySource": "none"}
ANSWER = """## Answer
Plan with 5 per second.

## Numbers
| value | unit | conditions | date | source |
|---|---|---|---|---|
| 5 | per second | one client | undated | https://example.com/limits |

## Findings
- [CITED] The limit is 5 per second (v2, undated) https://example.com/limits
- [ASSUMED] It holds for each account (undated) https://example.com/faq

## Not found
nothing; every field is filled

## Proposals
none"""
MAIL = "Quagga.77" + "@" + "example.org"         # the account's, made up
TICKET = "How many requests per second does the public Example API v2 allow?\nknown: nothing\n"


def call(name, **given):
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t", "name": name, "input": given}]}}


def result(text=ANSWER, **more):
    return dict({"type": "result", "subtype": "success", "is_error": False, "result": text, "total_cost_usd": 0.12,
                 "modelUsage": {"claude-sonnet-5-6": {}}}, **more)


class World:
    def __init__(self, tmp_path, monkeypatch):
        self.at, self.tmp, self.patch = tmp_path / "bin", tmp_path, monkeypatch
        self.at.mkdir()
        self.program = self.at / "claude"
        self.program.write_text(FAKE % sys.executable, encoding="utf-8")
        self.program.chmod(self.program.stat().st_mode | stat.S_IXUSR)
        home = tmp_path / "home"            # never the account of who runs the tests
        home.mkdir()
        (home / ".claude.json").write_text(json.dumps({"oauthAccount": {"emailAddress": MAIL}}), encoding="utf-8")
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
        monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
        monkeypatch.setenv("CCBRIDGE_CLAUDE", str(self.program))
        monkeypatch.chdir(tmp_path)
        self.ticket = tmp_path / "ticket.md"
        self.ticket.write_text(TICKET, encoding="utf-8")
        self.plan([INIT, call("WebSearch", query="example api limit"), call("WebFetch", url="https://example.com/limits", prompt="p"), result()])

    def plan(self, events, **more):
        (self.at / "plan.json").write_text(json.dumps(dict(events=events, **more)), encoding="utf-8")

    def seen(self):
        p = self.at / "seen.json"
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None

    def run(self, *more, kind="numbers", ticket=None):
        from ccbridge import cli
        return cli.main(["reader", "--kind", kind, "--ticket", str(ticket or self.ticket), *more])
