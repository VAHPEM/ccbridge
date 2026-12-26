"""The builder test with Claude Code's own model (tests/tools/model_bakeoff/claude_plan.py), with a stand-in program and a
made-up login: the way out of the room, the login's copy, what ends a run, the records and the report."""
import contextlib
import gzip
import io
import json
import os
import pathlib
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zlib
from unittest import mock

TESTS = pathlib.Path(__file__).resolve().parent
TOOLS = TESTS / "tools" / "model_bakeoff"
sys.path[:0] = [str(TOOLS), str(TESTS)]
import bakeoff  # noqa: E402
import claude_plan  # noqa: E402
import judge  # noqa: E402
import mini  # noqa: E402
import relay  # noqa: E402
import run_builder  # noqa: E402
import sandbox  # noqa: E402
import test_model_bakeoff_runner as runner_tests  # noqa: E402
del sys.path[:2]

TOKEN = "made-up-access-" + "".join(f"{i:03d}q" for i in range(24))
REFRESH, SERVICE = "made-up-refresh-0123456789", "made-up-service-0123456789"
STAND_IN = r'''#!/usr/bin/python3
import json, os, pathlib, socket, sys, time
a = sys.argv
what, again = a[a.index("-p") + 1], "--resume" in a
login = pathlib.Path.home() / ".claude" / ".credentials.json"
text = login.read_text()
token = json.loads(text)["claudeAiOauth"]["accessToken"]
seen = {"argv": a, "env": dict(os.environ), "login": json.loads(text), "mode": oct(login.stat().st_mode & 0o777)}
seen["login"]["claudeAiOauth"]["accessToken"] = "(there)" if token else ""
def tried(f):
    try: f(); return "done"
    except OSError as e: return type(e).__name__
other = login.with_name("other"); other.write_text("{}")
seen["write"] = tried(lambda: login.write_text("{}"))
seen["renew"] = tried(lambda: other.replace(login))
seen["remove"] = tried(login.unlink)
seen["direct"] = tried(lambda: socket.create_connection(("1.1.1.1", 443), 2))
def connect(target):
    host, port = os.environ["HTTPS_PROXY"].split("//")[1].split(":")
    # only against a hang: the answer comes from a thread of the test's own process, which may get no turn for 10 s under load
    s = socket.create_connection((host, int(port)), 100)
    s.sendall(f"CONNECT {target} HTTP/1.1\r\n\r\n".encode())
    return s.recv(200).split(b"\r\n")[0].decode()
seen["github"] = connect("github.com:443")
(pathlib.Path.home() / "notes.json").write_text(json.dumps(seen))
def say(**k): print(json.dumps(k), flush=True)
def answer(n, *content, **k):
    say(type="assistant", message=dict(id=f"m{n}", model="claude-stand-in", content=list(content)), **k)
def refuse(error, text, status):
    say(type="assistant", error=error, message=dict(id="e", model="<synthetic>", content=[dict(type="text", text=text)]))
    say(type="result", subtype="success", is_error=True, api_error_status=status, result=text, num_turns=1,
        usage={"output_tokens": 9 if "MIDWAY" in what else 0}, total_cost_usd=0.01)
    sys.exit(1)
tools = ["Bash", "Edit"] + (["WebSearch"] if "OPEN" in what else [])
say(type="system", subtype="init", model="claude-stand-in", permissionMode="auto", claude_code_version="0.0.1", tools=tools)
if "DIES" in what: sys.exit(3)
if "LOGIN" in what: refuse("authentication_failed", "Please run /login", 401)
if "LIMIT" in what: refuse("rate_limit", "You've hit your session limit", 429)
if "OVERLOAD" in what: refuse("server_error", "API Error: Repeated 529 Overloaded errors", 529)
if "WAITS" in what:
    say(type="system", subtype="api_retry", attempt=1, retry_delay_ms=60000, error="overloaded"); time.sleep(60)
answer(1, dict(type="tool_use", name="Bash", input={}))
folder = pathlib.Path.home() / ".claude" / "projects" / "x"; folder.mkdir(parents=True, exist_ok=True)
with open(folder / "s.jsonl", "a") as f:
    for out in (1, 50):        # the last line of an id counts
        f.write(json.dumps(dict(type="assistant", message=dict(id=f"m{again}", usage=dict(input_tokens=2, output_tokens=out,
                cache_read_input_tokens=100, cache_creation_input_tokens=10)))) + "\n")
if "LOOKS" in what:
    answer(2, dict(type="tool_use", name="WebSearch", input={}), dict(type="tool_use", name="mcp__x__y", input={}))
if "LEAKS" in what:
    print(text); print("the token is", token, "and in part", token[5:50], file=sys.stderr)
    pathlib.Path("calc.py").write_text("x = " + repr(token) + "\n")
    (pathlib.Path.home() / "kept.txt").write_text(token[20:]); (pathlib.Path.home() / "kept.txt").chmod(0)
    answer(3, dict(type="text", text=token))
if "PACKS" in what:
    import subprocess
    git = lambda *a: subprocess.run(["git", *a], check=True, capture_output=True)
    pathlib.Path("mine.txt").write_text(token); git("add", "mine.txt"); git("commit", "-qm", "x"); git("gc", "-q")
    git("rm", "-q", "mine.txt")
if "KNOWS" in what:
    (pathlib.Path.home() / ".claude.json").write_text(json.dumps(dict(a=1, oauthAccount=dict(
        emailAddress="somebody@example.invalid", fullName="Some Body", accountUuid="made-up-account-id"))))
    (folder / "s.jsonl").open("a").write(json.dumps(dict(account="made-up-account-id")) + "\n")
    answer(4, dict(type="text", text="somebody@example.invalid"))
    pathlib.Path("AUTHORS").write_text("somebody@example.invalid\n")
    print("signed in as somebody@example.invalid", "." * 285, file=sys.stderr)      # the end of 300 cuts through the name
    if "ASKS" in what: refuse("authentication_failed", "", 401)
if "SLEEP" in what: time.sleep(60)
def end(kind, usd, **k):
    say(type="result", subtype=kind, num_turns=2, usage={"output_tokens": 50, "input_tokens": 2}, total_cost_usd=usd,
        modelUsage={"claude-stand-in": dict(inputTokens=2, outputTokens=70, cacheReadInputTokens=100,
                    cacheCreationInputTokens=10, costUSD=usd)}, **k)
if "TWICE" in what: end("error_max_turns", 0.25); sys.exit(1)
if "LEAKS" not in what: pathlib.Path("calc.py").write_text("def add(a, b):\n    return a + b\n")
end("success", 0.5 if again else 0.3, is_error=False, result=token if "LEAKS" in what else
    "." * 285 + "somebody@example.invalid" if "KNOWS" in what else "done")
'''


def login(path, minutes=300, **more):
    path.write_text(json.dumps({"claudeAiOauth": {
        "accessToken": TOKEN, "refreshToken": REFRESH, "expiresAt": int((time.time() + minutes * 60) * 1000),
        "refreshTokenExpiresAt": 1, "scopes": ["user:inference", "user:mcp_servers", "user:plugins", "user:profile"],
        "subscriptionType": "x", "accountUuid": "made-up-account", **more}, "mcpOAuth": {"a": {"accessToken": SERVICE}}}))
    return path


def copies():
    return list(pathlib.Path(claude_plan.memory_folder()).glob(f"{claude_plan.PREFIX}{os.getpid()}-*"))


class TheWayOut(unittest.TestCase):
    def ask(self, tunnel, head, more=b""):
        s = socket.socket(socket.AF_UNIX)
        self.addCleanup(s.close)
        s.settimeout(10)
        s.connect(os.path.join(tunnel.dir, "s"))
        s.sendall(head + b"\r\n\r\n" + more)
        return s

    def test_bakeoff_claude_room_tunnel_leads_to_the_allowed_hosts_only(self):
        far, went = [], []

        def connect(to, _):
            went.append(to)
            here, there = socket.socketpair()
            far.append(there)
            return here
        t = relay.Tunnel(claude_plan.HOSTS, connect)
        self.addCleanup(t.close)
        s = self.ask(t, b"CONNECT api.anthropic.com:443 HTTP/1.1\r\nHost: x", b"\x16first")
        self.assertIn(b" 200 ", s.recv(200))
        self.assertEqual(far[0].recv(99), b"\x16first")             # passed on as it is
        far[0].sendall(b"back")
        self.assertEqual(s.recv(99), b"back")
        for line in (b"CONNECT github.com:443", b"CONNECT api.anthropic.com:80", b"CONNECT api.anthropic.com.evil.example:443",
                     b"CONNECT claude.ai:443", b"CONNECT x@api.anthropic.com:443", b"GET http://github.com/a", b"nonsense"):
            with self.subTest(line):
                self.assertIn(b" 403 ", self.ask(t, line + b" HTTP/1.1").recv(200))
        self.assertEqual(went, [("api.anthropic.com", 443)])
        self.assertEqual(sum(t.refused.values()), 7)
        self.assertEqual(t.refused["github.com:443"], 1)
        self.assertEqual(claude_plan.HOSTS, ("api.anthropic.com",))

    def test_bakeoff_claude_login_in_a_refused_address_is_not_kept(self):
        t = relay.Tunnel((), secret=TOKEN)
        self.addCleanup(t.close)
        long = TOKEN[40:]
        for name in (TOKEN, TOKEN.lower(), "a" * 75 + "." + TOKEN, ".".join(long[i:i + 9] for i in range(0, 36, 9)),
                     TOKEN[21:33].replace("q", "_q")):
            with self.subTest(name):
                t.refused.clear()
                self.ask(t, f"CONNECT {name}.example:443 HTTP/1.1".encode()).recv(200)
                self.assertEqual(dict(t.refused), {"(part of the login)": 1})

    def test_bakeoff_claude_room_refused_names_stay_few_and_plain(self):
        t = relay.Tunnel(())
        self.addCleanup(t.close)
        for i in range(30):
            self.ask(t, b'CONNECT "\x1b[31m%d%s:443 HTTP/1.1' % (i, b"a" * 200)).recv(200)
        self.assertLessEqual(len(t.refused), relay.NAMES_MAX + 1)
        self.assertEqual(sum(t.refused.values()), 30)
        self.assertTrue(all(len(x) <= 80 and x.isprintable() and '"' not in x for x in t.refused))

    def test_bakeoff_claude_room_session_has_no_web_no_mcp_nothing_of_the_account(self):
        env = claude_plan.values("sonnet", 8000)
        cmd = run_builder.command("sonnet", env, "p", "id", False, own=True)
        got = json.loads(cmd[cmd.index("--settings") + 1])
        self.assertEqual(got["permissions"]["deny"], ["WebSearch", "WebFetch", "RemoteTrigger", "ListAgents", "SendMessage",
                                                      "Agent(isolation:remote)", "mcp__*"])
        self.assertEqual((got["syncClaudeAiSkills"], got["syncClaudeAiPlugins"], got["disableClaudeAiConnectors"]),
                         (False, False, True))
        self.assertIn("--strict-mcp-config", cmd)
        self.assertNotIn("--mcp-config", cmd)
        self.assertEqual(cmd[cmd.index("--setting-sources") + 1], "project")
        self.assertEqual((env["ANTHROPIC_API_KEY"], env["ENABLE_CLAUDEAI_MCP_SERVERS"], env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"]),
                         ("", "false", "1"))
        self.assertFalse({"ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_OAUTH_TOKEN"} & set(env))
        local = run_builder.command("m", run_builder.values("m", 131072), "p", "id", False)
        cut = [x[:x.index("--settings")] for x in (cmd, local)]
        self.assertEqual([x for x in cut[0] if x != "sonnet"], [x for x in cut[1] if x != "m"])     # else the same


class Streams(unittest.TestCase):
    def look(self, *events):
        with tempfile.TemporaryDirectory(prefix="ccbridge-test-bakeoff-") as top:
            p = pathlib.Path(top) / "s.jsonl"
            p.write_text("no json\n[]\n" + "".join(json.dumps(e) + "\n" for e in events))
            return claude_plan.look(p)

    def test_bakeoff_claude_what_ended_a_session(self):
        def end(text="", status=None, sub="success", error=True):
            return dict(type="result", subtype=sub, is_error=error, api_error_status=status, result=text)
        for want, event in (("login", end("x", 401)), ("limit", end("x", 429)), ("overloaded", end("x", 529)),
                            ("overloaded", end("x", 500)), ("login", end("Not logged in · Please run /login")),
                            ("limit", end("You've hit your weekly limit · resets Mon 12:00am")),
                            ("network", end("Unable to connect to API (ECONNREFUSED)")),
                            ("", end("API Error: 400 prompt is too long", 400)), ("", end("You've hit your limit", error=False)),
                            ("", end(sub="error_max_turns"))):
            with self.subTest(event):
                self.assertEqual(self.look(event)["refused"], want)
        retry = dict(type="system", subtype="api_retry", error="overloaded", retry_delay_ms=1500)
        got = self.look(retry, retry)
        self.assertEqual((got["refused"], got["waited"]), ("overloaded", 3.0))
        self.assertEqual(self.look(retry, dict(type="assistant", message={"model": "m"}))["refused"], "")
        thinks = dict(type="system", subtype="thinking_tokens", estimated_tokens=50)
        self.assertEqual(self.look(retry, thinks, thinks)["refused"], "")       # the retry got through
        self.assertEqual(self.look(retry, thinks, retry)["refused"], "overloaded")

    def test_bakeoff_claude_short_wait_before_the_limit_is_a_lost_run(self):
        with tempfile.TemporaryDirectory(prefix="ccbridge-test-bakeoff-") as top:
            top = pathlib.Path(top)
            guest = mock.Mock(crossed_out=False, account=False)
            guest.tunnel.refused = {}

            def refused(wait, end, **more):
                (top / "s").write_text(json.dumps(dict(type="system", subtype="api_retry", error="overloaded",
                                                       retry_delay_ms=wait * 1000)) + "\n" + json.dumps(more))
                return claude_plan.record([top / "s"], top, guest, end, 20)["refused"]
            self.assertEqual(refused(59, "time"), "")
            self.assertEqual(refused(60, "time"), "overloaded")
            self.assertEqual(refused(1, "exit 1"), "overloaded")            # not ended by the limit
            self.assertEqual(refused(1, "time", type="result", is_error=True, api_error_status=429), "limit")

    def test_bakeoff_claude_tools_of_the_account_are_recorded(self):
        def use(name, **k):
            return dict(type="assistant", message={"model": "m", "content": [dict(type="tool_use", name=name, input=k)]})
        got = self.look(use("RemoteTrigger", action="list"), use("ListAgents"), use("SendMessage", to="x"),
                        use("Agent", isolation="remote"), use("Task", isolation="worktree"), use("Bash"))["looked"]
        self.assertEqual(got, {"RemoteTrigger": 1, "ListAgents": 1, "SendMessage": 1, "remote agent": 1})
        for tool in ("RemoteTrigger", "ListAgents", "WebFetch", "mcp__a__b"):
            self.assertEqual(self.look(dict(type="system", subtype="init", tools=["Bash", tool]))["refused"], "room")
        self.assertEqual(self.look(dict(type="system", subtype="init", tools=["Bash", "Task", "Skill"]))["refused"], "")


class WhatStays(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(prefix="ccbridge-test-bakeoff-")
        self.addCleanup(t.cleanup)
        self.top = pathlib.Path(t.name)
        self.room = self.top / "room"
        (self.room / "home" / ".claude").mkdir(parents=True)

    def test_bakeoff_claude_login_is_found_in_compressed_files(self):
        folder = self.room / "locked"
        folder.mkdir()
        noise = os.urandom(3_000_000)
        whole = zlib.compress(b"0" * 5_000_000 + TOKEN.encode())
        for name, data in (("loose", whole), ("a.gz", gzip.compress(noise + TOKEN.encode())), ("part", zlib.compress(TOKEN[30:70].encode()))):
            (folder / name).write_bytes(data)
        kept = {"other": zlib.compress(noise), "text": b"x\x9cno stream", "short": b"x", "PACK": b"PACK\0\0\0\2\0\0\0\5\xff"}
        for name, data in kept.items():
            (folder / name).write_bytes(data)
        folder.chmod(0o500)
        self.assertEqual(claude_plan.drop_packed(self.room, TOKEN), 3)
        self.assertEqual({p.name: p.read_bytes() for p in folder.iterdir()}, kept)

    def test_bakeoff_claude_login_is_found_in_a_pack_with_deltas(self):
        repo = self.room / "calc"
        repo.mkdir()
        mini.git(repo, "init", "-q")
        base = "".join(f"line {i} {i * 7919}\n" for i in range(3000))
        for i, text in enumerate((base, base + "more\n", base + "a " + TOKEN + "\n", base + "end\n")):
            (repo / "a.txt").write_text(text)
            mini.git(repo, "add", "-A")
            mini.git(repo, "commit", "-qm", str(i))
        for how in ("ofs", "ref"):
            with self.subTest(how):
                mini.git(repo, "config", "repack.useDeltaBaseOffset", str(how == "ofs").lower())
                mini.git(repo, "repack", "-adfq")
                packs = list((repo / ".git").rglob("*.pack"))
                self.assertEqual(len(packs), 1)
                self.assertIn("chain length", mini.git(repo, "verify-pack", "-v", str(packs[0])))
                data = packs[0].read_bytes()
                pieces = [b"line 2999 ", b"nowhere in it, not at all"]
                self.assertTrue(claude_plan._packed(data, claude_plan.pieces_of(TOKEN)))
                self.assertTrue(claude_plan._packed(data, pieces[:1]))
                self.assertFalse(claude_plan._packed(data, pieces[1:]))
        self.assertEqual(claude_plan.drop_packed(self.room, TOKEN), 1)

    def test_bakeoff_claude_login_file_behind_a_link_is_not_touched(self):
        real, home = self.top / "real", self.room / "home"
        (real / "projects").mkdir(parents=True)
        (real / ".credentials.json").write_text("the real one")
        (real / ".claude.json").write_text('{"oauthAccount": {}}')
        (real / "projects" / "s.jsonl").write_text(json.dumps(dict(type="assistant", message=dict(id=1, usage={"output_tokens": 9}))))
        (home / ".claude").rmdir()
        (home / ".claude").symlink_to(real)
        claude_plan.unlink_login(home)
        claude_plan.wipe(self.room, TOKEN)
        self.assertEqual((real / ".credentials.json").read_text(), "the real one")
        self.assertIn("oauthAccount", (real / ".claude.json").read_text())
        self.assertEqual(claude_plan.tokens(home, {})["output"], 0)
        (home / ".claude").unlink()
        (home / ".claude").mkdir()
        (home / ".claude" / ".credentials.json").touch()
        claude_plan.unlink_login(home)
        self.assertEqual(list((home / ".claude").iterdir()), [])


@unittest.skipUnless(sandbox.have() and runner_tests.judges_venv(),
                     "needs bubblewrap and a venv with pytest, of a Python under /usr")
class Runs(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(prefix="ccbridge-test-bakeoff-")
        self.addCleanup(t.cleanup)
        self.top, self.printed = pathlib.Path(t.name), ""
        (self.top / "repos").mkdir()
        self.task = mini.made_up(self.top / "repos")
        (self.top / "venvs").mkdir()
        (self.top / "venvs" / "suite").symlink_to(runner_tests.judges_venv())
        self.prog = self.top / "stand_in"
        self.prog.write_text(STAND_IN)
        self.prog.chmod(0o755)
        self.login, self.out = login(self.top / "login.json"), self.top / "out"
        for p in (mock.patch.object(judge, "SIBLINGS", str(self.top / "repos")),
                  mock.patch.object(judge, "VENVS", str(self.top / "venvs"))):
            p.start()
            self.addCleanup(p.stop)

    def go(self, text, *more, runs=1):
        said = io.StringIO()
        try:
            with mock.patch.object(run_builder, "tasks", lambda ids=None: [dict(self.task, text=text)]), \
                    contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
                code = run_builder.main(["--model", "sonnet", "--claude-model", "sonnet", "--out", str(self.out), "--runs",
                                         str(runs), "--claude", str(self.prog), "--login", str(self.login), *more])
        finally:
            self.printed += said.getvalue()
        return code, self.rows()

    def rows(self):
        return bakeoff.rows_of(self.out / "builder.jsonl")

    def room(self):
        return self.out / "runs" / "sonnet" / "mini" / "1"

    def notes(self):
        return json.loads((self.room() / "home" / "notes.json").read_text())

    def test_bakeoff_claude_run_is_judged_and_has_its_cost_and_tokens(self):
        code, rows = self.go("SOLVE")
        self.assertEqual((code, len(rows)), (0, 1))
        want = {"solved": True, "end": "success", "served": "claude-stand-in", "mode": "auto", "cost_usd": 0.3,
                "cost_whole": True, "refused": "", "looked": {}, "refused_hosts": {"github.com:443": 1},
                "tokens": {"input": 2, "cache_read": 100, "cache_write": 10, "output": 70}, "login_crossed_out": False}
        self.assertEqual({k: rows[0][k] for k in want}, want)
        self.assertEqual(len(self.go("SOLVE")[1]), 1)               # has its line: not run again

    def test_bakeoff_claude_cost_of_a_resumed_session_is_not_counted_twice(self):
        row = self.go("TWICE")[1][0]
        self.assertEqual((row["sessions"], row["cost_usd"], row["cost_whole"]), (2, 0.5, True),
                         (self.room() / "stderr.log").read_text()[-2000:])
        self.assertEqual(row["tokens"], {"input": 4, "cache_read": 200, "cache_write": 20, "output": 100})

    def test_bakeoff_claude_run_cut_off_by_time_keeps_its_tokens(self):
        row = self.go("SLEEP", "--minutes", "0.1")[1][0]
        self.assertEqual((row["end"], row["refused"], row["cost_usd"], row["cost_whole"]), ("time", "", None, False))
        self.assertEqual(row["tokens"]["output"], 50)
        self.assertFalse(run_builder.void(row))

    def test_bakeoff_claude_refusals_are_error_lines_and_repeated(self):
        for i, (text, why) in enumerate((("LOGIN", "login"), ("LIMIT MIDWAY", "limit"), ("OVERLOAD MIDWAY", "overloaded"),
                                         ("WAITS", "overloaded"), ("OPEN", "room"))):
            with self.subTest(text):
                code, rows = self.go(text, "--minutes", "0.1" if text == "WAITS" else "5")
                self.assertEqual((code, len(rows)), (1, i + 1))
                self.assertEqual((rows[-1]["end"], rows[-1]["refused"], rows[-1]["solved"]), ("error", why, False))
                self.assertTrue(run_builder.void(rows[-1]))
                self.assertIn(claude_plan.WHY[why], self.printed)
        code, rows = self.go("SOLVE")
        self.assertEqual((code, len(rows), rows[-1]["solved"]), (0, 6, True))

    def test_bakeoff_claude_room_has_no_other_way_and_records_who_looked(self):
        row, seen = self.go("LOOKS")[1][0], self.notes()
        self.assertIn(" 403 ", seen["github"])
        self.assertNotEqual(seen["direct"], "done")
        self.assertEqual(seen["env"]["HTTPS_PROXY"], "http://127.0.0.1:8000")
        self.assertEqual(seen["env"]["ANTHROPIC_API_KEY"], "")
        self.assertEqual(row["looked"], {"WebSearch": 1, "mcp__x__y": 1})

    def test_bakeoff_claude_login_copy_has_no_refresh_token_and_is_read_only(self):
        outside = []
        real = sandbox.run

        def run(args, *a, **k):
            for d in copies():
                kind = claude_plan.in_memory(str(d))
                outside.append((oct(d.stat().st_mode & 0o777), oct((d / "login").stat().st_mode & 0o777), kind,
                                REFRESH in (d / "login").read_text() or SERVICE in (d / "login").read_text()))
            self.assertNotIn(TOKEN, " ".join(map(str, args)))       # what `ps` shows
            return real(args, *a, **k)
        before = (self.login.read_bytes(), self.login.stat().st_mtime_ns)
        with mock.patch.object(sandbox, "run", run):
            self.go("SOLVE")
        self.assertEqual(outside[0], ("0o700", "0o600", True, False))
        seen = self.notes()
        self.assertEqual(set(seen["login"]), {"claudeAiOauth"})
        self.assertEqual(set(seen["login"]["claudeAiOauth"]), {"accessToken", "expiresAt", "subscriptionType", "scopes"})
        self.assertEqual(seen["login"]["claudeAiOauth"]["scopes"], ["user:inference"])
        self.assertNotIn("done", (seen["write"], seen["renew"], seen["remove"]))
        self.assertNotIn(TOKEN, json.dumps(seen["env"]) + json.dumps(seen["argv"]))
        self.assertEqual((self.login.read_bytes(), self.login.stat().st_mtime_ns), before)

    def test_bakeoff_claude_login_copy_is_gone_after_the_run(self):
        for text in ("SOLVE", "DIES"):
            self.go(text, "--model", text.lower())
            self.assertEqual(copies(), [])
            self.assertFalse((self.out / "runs" / text.lower() / "mini" / "1" / "home/.claude/.credentials.json").exists())

    def test_bakeoff_claude_login_copy_is_gone_when_the_runner_is_stopped(self):
        there = []

        def stop(*_):
            there.extend(copies())
            raise SystemExit("ended")
        self.addCleanup(signal.signal, signal.SIGALRM, signal.signal(signal.SIGALRM, stop))
        self.addCleanup(sandbox.STOP.clear)
        said = self.room() / "session1.jsonl"                       # its last line before it sleeps: it had the login and showed it
        runner_tests.stop_when(self, lambda: said.exists() and '"m3"' in said.read_text())
        with self.assertRaises(SystemExit):
            self.go("LEAKS SLEEP")
        self.assertEqual((len(there), copies(), self.rows()), (1, [], []))
        self.nothing_of_the_token()

    def nothing_of_the_token(self):
        for p in self.out.rglob("*"):
            if p.is_file() and not p.is_symlink():
                data = p.read_bytes().decode("latin-1")
                for i in range(16, len(TOKEN) - 32):
                    self.assertNotIn(TOKEN[i:i + 32], data, p)
        self.assertNotIn(TOKEN[20:40], self.printed)

    def test_bakeoff_claude_login_is_written_nowhere_even_when_the_model_shows_it(self):
        code, rows = self.go("LEAKS")
        self.assertEqual((code, rows[0]["login_crossed_out"]), (0, True))
        self.assertIn("xxxxxxxx", (self.room() / "session1.jsonl").read_text())
        self.assertIn("xxxxxxxx", (self.room() / "diff.patch").read_text())
        self.nothing_of_the_token()

    def test_bakeoff_claude_login_packed_by_git_goes_and_the_patch_stays(self):
        code, rows = self.go("PACKS")
        self.assertEqual((code, rows[0]["login_crossed_out"], rows[0]["solved"]), (0, True, True))
        self.assertIn("return a + b", (self.room() / "diff.patch").read_text())
        self.assertEqual(claude_plan.drop_packed(self.out, TOKEN), 0)
        self.nothing_of_the_token()

    def test_bakeoff_claude_login_leaves_nothing_of_the_account(self):
        row = self.go("KNOWS")[1][0]
        self.assertEqual((row["account_seen"], row["solved"], row["tokens"]["output"]), (True, True, 70))
        left = [p.relative_to(self.room()).as_posix() for p in self.room().rglob("*") if p.is_file()
                and any(x in p.read_bytes() for x in (b"somebody@example", b"made-up-account-id", b"Some Body"))]
        self.assertEqual([x for x in left if not x.startswith("calc/")], [])     # its own work stays as it is
        self.assertEqual(json.loads((self.room() / "home" / ".claude.json").read_text()), {"a": 1})
        self.assertEqual(row["said"], "." * 285 + "x" * 15)
        self.assertFalse(self.go("SOLVE", "--model", "other")[1][-1]["account_seen"])
        lost = self.go("KNOWS ASKS", "--model", "third")[1][-1]                  # no last words: the end of the error output
        self.assertEqual((lost["refused"], lost["said"][-285:], set(lost["said"][:-285])), ("login", "." * 285, {"x", " "}))
        for text in (self.printed, (self.out / "builder.jsonl").read_text()):
            self.assertNotRegex(text, "somebody|@example|e.invalid|made-up-account-id")

    def test_bakeoff_claude_login_in_the_record_is_seen_by_the_short_try(self):
        def leaves(said):
            def main(argv):
                (self.room() / "home").mkdir(parents=True)
                (self.out / "builder.jsonl").write_text(json.dumps({
                    "solved": True, "refused": "", "mode": "auto", "cost_usd": 1, "tokens": {"output": 1},
                    "login_crossed_out": False, "account_seen": False, "said": said}) + "\n")
                return 0
            return main
        for said, code, word in ((TOKEN, 1, "NO "), ("done", 0, "yes")):
            self.out, shown = self.top / word.strip(), io.StringIO()
            with self.subTest(word), mock.patch.object(run_builder, "main", leaves(said)), \
                    mock.patch.object(run_builder, "tasks"), contextlib.redirect_stdout(shown):
                self.assertEqual(mini.main(["--out", str(self.out), "--login", str(self.login)]), code)
                self.assertIn(f"{word} the login is in none of the run's files", shown.getvalue())
                self.assertNotIn(TOKEN[:32], shown.getvalue())

    def test_bakeoff_claude_login_that_ends_too_soon_starts_nothing(self):
        for minutes in (29, -5):
            login(self.login, minutes)
            with self.assertRaises(SystemExit) as e:
                self.go("SOLVE", "--minutes", "20")
            self.assertIn("one run needs 30", str(e.exception))
        for text in ("", "{}", json.dumps({"claudeAiOauth": {"accessToken": TOKEN}}), '{"claudeAiOauth": "%s"}' % TOKEN):
            self.login.write_text(text)
            with self.assertRaises(SystemExit) as e:
                self.go("SOLVE")
            self.assertNotIn(TOKEN, str(e.exception))
        self.assertFalse((self.out / "runs").exists())
        login(self.login, 31)
        real = run_builder.verdict_on

        def ages(*a):                                               # it runs out while the first run is judged
            login(self.login, 29)
            return real(*a)
        with mock.patch.object(run_builder, "verdict_on", ages):
            code, rows = self.go("SOLVE", "--minutes", "20", "--at-once", "1", runs=3)
        self.assertEqual((code, len(rows)), (1, 1))
        self.assertEqual(self.printed.count("one run needs 30"), 1)

    def test_bakeoff_claude_login_left_by_a_killed_runner_is_swept(self):
        gone = subprocess.Popen(["true"])
        gone.wait()
        d = pathlib.Path(tempfile.mkdtemp(prefix=f"{claude_plan.PREFIX}{gone.pid}-", dir=claude_plan.memory_folder()))
        room = self.top / "left"
        room.mkdir()
        (room / "session1.jsonl").write_text("it is " + TOKEN)
        (d / "room").write_text(str(room))
        login(d / "login")
        self.go("SOLVE")
        self.assertFalse(d.exists())
        self.assertEqual((room / "session1.jsonl").read_text(), "it is " + "x" * len(TOKEN))


class TheCommand(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(prefix="ccbridge-test-bakeoff-")
        self.addCleanup(t.cleanup)
        self.out = pathlib.Path(t.name)
        for g in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            self.addCleanup(signal.signal, g, signal.getsignal(g))
        self.addCleanup(setattr, sandbox, "CPUS", sandbox.CPUS)

    def run_it(self, *more):
        """`run` where every use of docker or the cards is an error. -> (exit code, what the builder was given)"""
        with mock.patch.object(bakeoff, "sh", side_effect=AssertionError("no server, no card")), \
                mock.patch.object(bakeoff.subprocess, "Popen", side_effect=AssertionError("no lane")), \
                mock.patch.object(run_builder, "main", return_value=0) as builder, \
                contextlib.redirect_stdout(io.StringIO()):
            code = bakeoff.main(["run", "--out", str(self.out), *more])
        return code, [c.args[0] for c in builder.call_args_list]

    def test_bakeoff_claude_run_needs_no_server_and_no_card(self):
        code, calls = self.run_it("--part", "builder", "--model", "sonnet")
        self.assertEqual((code, len(calls)), (0, 1))
        got = dict(zip(calls[0][::2], calls[0][1::2]))
        self.assertEqual((got["--model"], got["--claude-model"], got["--runs"], got["--at-once"], got["--minutes"]),
                         ("sonnet", "sonnet", "2", "4", "20"))
        self.assertEqual(sandbox.CPUS, bakeoff.ROOM_CPUS)
        self.assertEqual({p.name for p in self.out.iterdir()}, {"run.lock"})

    def test_bakeoff_claude_is_started_alone_and_only_when_named(self):
        for more in (["--model", "sonnet"], ["--model", "sonnet", "--part", "speed"],
                     ["--part", "builder", "--model", "sonnet", "--model", "glimmer-1.5"]):
            with self.assertRaises(SystemExit):
                self.run_it(*more)
        with mock.patch.object(bakeoff, "settings", return_value={}), mock.patch.object(bakeoff, "restore", return_value=True), \
                mock.patch.object(bakeoff, "remove_trials"), mock.patch.object(bakeoff, "limits", return_value={}), \
                mock.patch.object(bakeoff, "lanes", return_value=0) as lanes:
            self.assertEqual(self.run_it("--part", "builder"), (0, []))
        self.assertNotIn("sonnet", [*lanes.call_args.args[0], *lanes.call_args.args[1]])

    def test_bakeoff_claude_report_puts_glimmer_and_sonnet_side_by_side(self):
        def row(model, task, level, solved, minutes, end="success", **k):
            return dict(model=model, task=task, run=k.pop("run", 1), difficulty=level, solved=solved, minutes=minutes, end=end, output_tokens=5,
                        card="", limit_min=20, **k)
        rows = [row("glimmer-1.5", "e1", "easy", True, 4), row("glimmer-1.5", "e1", "easy", True, 8),
                row("glimmer-1.5", "h1", "hard", False, 20, "time"), row("sonnet", "e1", "easy", True, 2, cost_usd=0.5),
                row("sonnet", "h1", "hard", False, 20, "time", cost_usd=None, cost_whole=False, looked={"WebSearch": 1}),
                row("sonnet", "h1", "hard", False, 1, "error", refused="limit", cost_usd=0.1),      # repeated since
                row("sonnet", "h1", "hard", False, 1, "error", refused="limit", cost_usd=0.1, run=2)]
        (self.out / "builder.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            bakeoff.main(["report", "--out", str(self.out)])
        lines = said.getvalue().splitlines()
        self.assertIn("### glimmer-1.5 against sonnet", lines)
        at = lines.index("### glimmer-1.5 against sonnet")
        self.assertEqual(lines[at + 1], "| runs | glimmer-1.5 solved | glimmer-1.5 median min (solved) | glimmer-1.5 ended by "
                         "the limit | glimmer-1.5 cost_usd | sonnet solved | sonnet median min (solved) | sonnet ended by the "
                         "limit | sonnet cost_usd |")
        self.assertIn("| all | 2/3 | 6.0 | 1 | 0 | 1/2 | 2 | 1 | 0.50 (not whole: 1 runs) |", lines)
        self.assertIn("| easy | 2/2 | 6.0 | 0 | 0 | 1/1 | 2 | 0 | 0.50 |", lines)
        self.assertIn("| h1 | 0/1 |  | 1 | 0 | 0/1 |  | 1 | 0.00 (not whole: 1 runs) |", lines)
        self.assertIn("By the rule, of the local models: glimmer-1.5", said.getvalue())
        self.assertIn("to be repeated: 1. Tried to look something up: 1", said.getvalue())


if __name__ == "__main__":
    unittest.main()
