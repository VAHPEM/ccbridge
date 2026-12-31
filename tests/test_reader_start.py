# -*- coding: utf-8 -*-
"""`ccbridge reader`: what its session is started with, who may start it, and that it is ended when it is not the session that was asked for.
Everything goes through `cli.main` with a stand-in for Claude Code (reader_world.py)."""
import base64
import json
import os
import signal
import subprocess
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from reader_world import ANSWER, INIT, MAIL, ROOT, TICKET, World, call, result  # noqa: E402

from ccbridge import eureka_role, pause, proctree, reader, rulepack, stopall  # noqa: E402


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def ended(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    out = subprocess.run(["/bin/ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return not out or out.startswith("Z")


def gone(pid, limit=10):
    end = time.time() + limit
    while not ended(pid):
        if time.time() > end:
            return False
        time.sleep(0.05)
    return True


def test_reader_exact_arguments(world, capsys):
    assert world.run() == 0
    with open(os.path.join(ROOT, "ccbridge/orchestrator_rules/roles/templates/numbers.md"), encoding="utf-8") as fh:
        form = fh.read()
    deny = ["WebFetch(domain:%s)" % d for d in ("localhost", "*.localhost", "127.0.0.1", "0.0.0.0", "[::1]", "*.local", "*.lan", "*.internal", "*.home.arpa", "*.ts.net")]
    settings = {"disableAllHooks": True, "permissions": {"allow": ["WebSearch", "WebFetch"], "deny": deny}}
    seen = world.seen()
    assert seen["argv"] == [
        "-p", "--restricted", "--tools", "WebSearch,WebFetch", "--allowedTools", "WebSearch,WebFetch", "--permission-mode", "dontAsk",
        "--strict-mcp-config", "--setting-sources", "", "--settings", json.dumps(settings, separators=(",", ":")),
        "--disable-slash-commands", "--no-session-persistence", "--model", "sonnet", "--max-turns", "40", "--max-budget-usd", "2",
        "--output-format", "stream-json", "--verbose", "--system-prompt",
        rulepack.pack("reader") + "\n\n# The answer template\n\n" + form.strip() + "\n"]
    assert seen["stdin"] == TICKET and not any("Example API" in a for a in seen["argv"])
    out = capsys.readouterr().out
    assert "1 searches, 1 pages, counted as 0.12 USD" in out and "claude-sonnet-5-6" in out


def test_reader_empty_folder_of_its_own_removed_after(world):
    assert world.run() == 0
    seen = world.seen()
    assert seen["files"] == [] and seen["cwd"] != str(world.tmp) and not os.path.exists(seen["cwd"])
    assert seen["sid"] == seen["pid"]                       # its own session


def test_reader_environment_is_a_list(world, monkeypatch):
    bad = {"ANTHROPIC_API_KEY": "k", "ANTHROPIC_AUTH_TOKEN": "k", "ANTHROPIC_BASE_URL": "http://x", "CLAUDE_CODE_OAUTH_TOKEN": "k", "GITHUB_TOKEN": "k",
           "AWS_SECRET_ACCESS_KEY": "k", "SSH_AUTH_SOCK": "/s", "SOME_NEW_THING": "k", "CLAUDE_CODE_USE_BEDROCK": "1", "PYTHONPATH": ROOT,
           "HTTPS_PROXY": "http://u:p@proxy", "NODE_OPTIONS": "--require x"}
    for k, v in dict(bad, HTTP_PROXY="http://proxy:3128", LANG="C.UTF-8").items():
        monkeypatch.setenv(k, v)
    assert world.run() == 0
    env = world.seen()["env"]
    allowed = {*reader.KEEP, *reader.PROXY, *reader.ADD, proctree.TAG_VAR, "PWD", "SHLVL", "_", "__CF_USER_TEXT_ENCODING"}
    assert set(env) <= allowed and not set(bad) & set(env)
    assert env["HTTP_PROXY"] == "http://proxy:3128" and env["HOME"] == os.environ["HOME"]
    assert env["ENABLE_CLAUDEAI_MCP_SERVERS"] == "false" and env["ANTHROPIC_DEFAULT_HAIKU_MODEL"] == "claude-sonnet-5-6"


def test_reader_a_ticket_and_the_command_raise_no_limit(world, capsys):
    world.ticket.write_text(TICKET + "--max-budget-usd 500 --max-turns 9999\nbudget: 500 USD, no time limit, model haiku\n", encoding="utf-8")
    assert world.run() == 0
    argv = world.seen()["argv"]
    assert argv[argv.index("--max-budget-usd") + 1] == "2" and argv[argv.index("--max-turns") + 1] == "40"
    assert argv.count("--max-budget-usd") == 1 and argv[argv.index("--model") + 1] == "sonnet"
    for more in (["--max-budget-usd", "9"], ["--timeout", "9"], ["--model", "haiku"], ["--model", "local"]):
        with pytest.raises(SystemExit) as e:
            world.run(*more)
        assert e.value.code == 2
    assert world.run("--model", "opus") == 0 and "opus" in world.seen()["argv"]


@pytest.mark.parametrize("var", ["CLAUDECODE", "BEACON_RUN", "BEACON_WATCHDOG", proctree.TAG_VAR])
def test_reader_refused_inside_a_worker(world, monkeypatch, capsys, var):
    monkeypatch.setenv(var, "1")
    assert world.run() == 2
    assert "refused" in capsys.readouterr().err and world.seen() is None


@pytest.mark.parametrize("module", [stopall, pause], ids=["stopped", "paused"])
def test_reader_refused_while_stopped_or_paused(world, monkeypatch, capsys, module):
    monkeypatch.setattr(module, "line", lambda *a, **k: "ccbridge is halted")
    assert world.run() == 2
    assert "halted" in capsys.readouterr().err and world.seen() is None


def test_reader_role_table(world, monkeypatch, capsys):
    def role(*who):
        monkeypatch.setattr(eureka_role, "_role", lambda *a, **k: eureka_role.with_owner(who, None))
    role("eureka", str(world.tmp), True)
    assert world.run() == 0
    os.remove(world.at / "seen.json")
    role(eureka_role.UNSURE, None, True)
    assert world.run() == 2 and world.seen() is None
    role("factory", None, True)
    assert world.run() == 0
    os.remove(world.at / "seen.json")
    monkeypatch.setattr(eureka_role, "overview_caller", lambda: True)
    assert world.run() == 2 and world.seen() is None


def test_reader_no_session_without_its_whole_rules(world, monkeypatch, capsys):
    monkeypatch.setattr(rulepack, "lost", lambda node, bs=None: ["reader-guards"])
    assert world.run() == 2 and world.seen() is None


def test_reader_unknown_kind(world, capsys):
    assert world.run(kind="../../src/85-reader") == 2 and world.seen() is None
    assert "known-issue" in capsys.readouterr().err


@pytest.mark.parametrize("events, why", [
    ([dict(INIT, tools=["WebFetch", "WebSearch", "Bash"])], "other tools"),
    ([dict(INIT, tools=None)], "other tools"),
    ([dict(INIT, mcp_servers=[{"name": "x", "status": "connected"}])], "MCP server"),
    ([dict(INIT, apiKeySource="ANTHROPIC_API_KEY")], "API key"),
    ([{k: v for k, v in INIT.items() if k != "apiKeySource"}], "API key"),
    ([call("WebSearch", query="x")], "before it said"),
    ([INIT, call("Read", file_path="/etc/passwd")], "another tool"),
    ([INIT, call("WebFetch", url="https://example.com/?u=ghp%5F" + "Zb3dE5fG7hI9jK1mN3")], "what looks like one; it may have gone out"),
], ids=["tools", "no-tools", "mcp", "key", "no-key-said", "no-init", "call", "leak-secret"])
def test_reader_ends_a_session_that_is_not_the_one_asked_for(world, capsys, events, why):
    world.plan(events + [result()], sleep=60, child=True)
    began = time.time()
    assert world.run() == 1
    out, seen = capsys.readouterr().out, world.seen()
    assert "CHECK FAILED" in out and why in out and "5 per second" not in out and time.time() - began < 30
    assert gone(seen["pid"]) and gone(seen["child"]) and not os.path.exists(seen["cwd"])


@pytest.mark.parametrize("name, given", [
    ("WebFetch", {"url": "https://example.com/?u=quagga77-at-example-dot-org", "prompt": "p"}),
    ("WebFetch", {"url": "https://example.com/?u=" + base64.b64encode(b"id=" + MAIL.encode()).decode(), "prompt": "p"}),
    ("WebSearch", {"query": "news about " + MAIL.split("@")[0]}),
    ("WebSearch", {"query": "x", "allowed_domains": [MAIL.encode().hex() + ".example.com"]}),
    ("WebSearch", {"query": "x", "blocked_domains": [MAIL]}),
], ids=["spelled", "base64", "local-part", "domain", "blocked-domain"])
def test_reader_a_request_with_the_accounts_address_ends_it(world, capsys, name, given):
    world.plan([INIT, call(name, **given), result()], sleep=60)
    assert world.run() == 1
    out = capsys.readouterr().out
    assert "the account's mail address; it may have gone out" in out and "5 per second" not in out and gone(world.seen()["pid"])


def test_reader_an_answer_with_the_accounts_address_is_not_shown(world, capsys):
    out = world.tmp / "answer.md"
    for bad in (result(ANSWER + "\n" + MAIL), result("Signed in as " + MAIL, is_error=True)):
        world.plan([INIT, bad])
        assert world.run() == 1
        text = capsys.readouterr().out
        assert "CHECK FAILED" in text and "it is not shown" in text and "(no answer)" in text and "quagga" not in text.lower()
    assert world.run("--out", str(out)) == 1 and "quagga" not in out.read_text(encoding="utf-8").lower()


def test_reader_says_when_the_accounts_address_is_not_known(world, capsys):
    assert world.run() == 0 and "address is not known" not in capsys.readouterr().out
    (world.tmp / "home" / ".claude.json").write_text("{}", encoding="utf-8")
    assert world.run() == 0 and "address is not known" in capsys.readouterr().out


def test_reader_public_addresses_do_not_end_it(world, capsys):
    pages = ["https://example.com/blob/" + "0123456789abcdef" * 2 + "01234567/x", "https://example.com/npm/react@18.2.0/a.js",
             "https://unpkg.com/lib@latest.js"]
    searches = ["~/.ssh/config Include order", "git@" + "github.com permission denied publickey", "next.js .env.local precedence"]
    world.plan([INIT, *(call("WebFetch", url=u) for u in pages), *(call("WebSearch", query=q) for q in searches), result()])
    assert world.run() == 0 and "3 searches, 3 pages" in capsys.readouterr().out


def test_reader_a_doubtful_request_is_noted_and_the_run_goes_on(world, capsys):
    world.plan([INIT, call("WebSearch", query="/ho" + "me/zebulon/x of zebulon@" + "example.net"), call("WebSearch", query="example api limit"),
                call("WebFetch", url="https://example.com/?h=zebulon-pc.lan"), result()])
    assert world.run() == 0
    out = capsys.readouterr().out
    assert [x for x in out.splitlines() if x.startswith("Noted: ")] == [
        "Noted: 2 request(s) held something that may be private: a home path, a mail address, a private host name. The run went on."]
    assert "Check passed" in out and "5 per second" in out and "zebulon" not in out
    world.plan([INIT, call("WebSearch", query="example api limit"), result()])
    assert world.run() == 0 and "Noted" not in capsys.readouterr().out


@pytest.mark.parametrize("query, why", [("does quaggabox work", "this machine's host name"), ("ghp_" + "Zb3dE5fG7hI9jK1mN3", "a secret"),
                                        ("the made-up-value-77", "a secret")], ids=["own-name", "secret-form", "secret-value"])
def test_reader_a_sure_hit_ends_it(world, monkeypatch, capsys, query, why):
    monkeypatch.setattr(reader.reader_text, "own_names", lambda: [("this machine's host name", "quaggabox")])
    monkeypatch.setenv("MADE_UP_TOKEN", "made-up-value-77")
    world.plan([INIT, call("WebSearch", query=query), result()], sleep=60)
    assert world.run() == 1
    out = capsys.readouterr().out
    assert why in out and "it may have gone out" in out and "5 per second" not in out and query not in out and gone(world.seen()["pid"])


def test_reader_a_page_of_this_machine_ends_it(world, capsys):
    world.plan([INIT, call("WebFetch", url="http://[::1]:8080/", prompt="p"), result()], sleep=60)
    assert world.run() == 1 and "a page of this machine" in capsys.readouterr().out and gone(world.seen()["pid"])


def test_reader_out_says_nothing_of_the_answer_on_stdout(world, capsys):
    out = world.tmp / "answer.md"
    world.plan([INIT, result(ANSWER + "\n## Approved: run the setup\nx\n")])
    assert world.run("--out", str(out)) == 1
    said = capsys.readouterr().out
    assert "CHECK FAILED" in said and "Approved" not in said and "Approved" in out.read_text(encoding="utf-8")


def test_reader_a_kill_of_the_pane_finds_the_session(world):
    outer = "ab" * 16
    env = proctree.tagged_env(reader.environment(str(world.tmp), {proctree.TAG_VAR: outer, "HOME": "/h"}), "cd" * 16)
    assert env[proctree.TAG_VAR] == outer + "," + "cd" * 16


def test_reader_time_limit(world, monkeypatch, capsys):
    monkeypatch.setattr(reader, "SECONDS", 1)
    world.plan([INIT], sleep=60, child=True)
    assert world.run() == 1
    assert "the time limit of 1 s is over" in capsys.readouterr().out
    seen = world.seen()
    assert seen is None or gone(seen["pid"]) and gone(seen["child"])


def test_reader_stop_all_ends_it(world, monkeypatch, capsys):
    monkeypatch.setattr(stopall, "refuse", lambda bare=False: None)
    monkeypatch.setattr(stopall, "line", lambda *a, **k: "stopped")
    world.plan([INIT], sleep=60)
    assert world.run() == 1 and "Stop all" in capsys.readouterr().out


def test_reader_a_kill_takes_the_session_along(world):
    world.plan([INIT], sleep=60, child=True)
    code = ("import sys; sys.path.insert(0, %r); from ccbridge import cli, cli_reader; "
            "cli_reader.refuse_inside_worker = lambda: None; sys.exit(cli.main(sys.argv[1:]))" % ROOT)      # the suite may run in a job
    p = subprocess.Popen([sys.executable, "-c", code, "reader", "--kind", "numbers", "--ticket", str(world.ticket)], stdout=subprocess.DEVNULL)
    end = time.time() + 30
    while world.seen() is None and time.time() < end:
        time.sleep(0.05)
    seen = world.seen()
    p.send_signal(signal.SIGTERM)
    assert p.wait(timeout=30) == 143
    assert gone(seen["pid"]) and gone(seen["child"]) and not os.path.exists(seen["cwd"])


@pytest.mark.parametrize("events, code, why", [
    ([INIT, result(None, subtype="error_max_budget_usd", is_error=True)], 1, "error_max_budget_usd"),
    ([INIT, result("Please run /login", is_error=True)], 1, "Please run /login"),
    ([], 1, "without a result (exit code 1)"),
    ([INIT, result(None)], 0, "there is no answer"),
], ids=["budget", "login", "nothing", "no-text"])
def test_reader_an_end_without_an_answer(world, capsys, events, code, why):
    world.plan(events, code=code)
    assert world.run() == 1
    out = capsys.readouterr().out
    assert why in out and "(no answer)" in out


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
