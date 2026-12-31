# -*- coding: utf-8 -*-
"""The session that only reads the web (docs/ROLES.md): one `claude -p` for one ticket, started by `ccbridge reader` (`cli_reader`).

What it reads is untrusted, so the wall is what it is started with, not what its text says (`argv`, `environment`, `run`):
- tools: `--restricted` (no command, no code, files only in its folder) and `--tools WebSearch,WebFetch`; `dontAsk` with only these two allowed,
  and no page of this machine or a private network name;
- nothing of ours: `--setting-sources ""` (no settings, no CLAUDE.md of a user or project), no hook, no skill, `--strict-mcp-config` without a
  config (no MCP server), a system prompt of its own, a new empty folder, no transcript kept;
- its environment is a list of what may go in (`KEEP`), so a key that nobody thought of stays out. No key and no key helper: the
  subscription login pays, never the API;
- the ticket comes on stdin: it is no argument, so it cannot be read as an option, and `ps` does not show it;
- the limits are constants here: nothing in a ticket or on the command line raises them. `--max-budget-usd` can be overshot by a turn.
The session's first event says what it really got; `event` ends it when that is more than asked for. Each search and each address it opens is
judged in two classes. Sure: an own name of this machine or its user, the account's mail address, a secret, a page of this machine or a private
network. That ends the run, and the output says that the request may have gone out. Doubtful: any other mail address, home path, private host name
or network address. The run goes on, and the output notes how many requests and which kinds (`noted`), never the value.
Standard library only."""
import contextlib
import json
import os
import shutil
import signal
import subprocess
import tempfile
import threading
import time

from . import accounts, config, proctree, reader_text, rulepack, stopall
from .orch_base import OrchestratorError

TOOLS = ("WebSearch", "WebFetch")
MODELS = ("sonnet", "opus")             # never local, never haiku for web pages (`model_table.ROWS`)
FETCH_MODEL = "claude-sonnet-5-6"       # WebFetch lets the "haiku" model read each page first: not here
SECONDS = 600
BUDGET_USD = "2"
TURNS = "40"
OUTPUT_MAX = 32 << 20                   # bytes of the session's events
LOOK_S = 0.25
NO_PAGES = ("localhost", "*.localhost", "127.0.0.1", "0.0.0.0", "[::1]", "*.local", "*.lan", "*.internal", "*.home.arpa", "*.ts.net")
SETTINGS = {"disableAllHooks": True, "permissions": {"allow": list(TOOLS), "deny": [f"WebFetch(domain:{d})" for d in NO_PAGES]}}
KEEP = ("HOME", "USER", "LOGNAME", "PATH", "LANG", "LANGUAGE", "LC_ALL", "LC_CTYPE", "TZ", "TMPDIR", "XDG_RUNTIME_DIR", accounts.VAR,
        "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS",
        proctree.TAG_VAR)               # a pane's kill finds the session, too
PROXY = ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy")      # without a password only
ADD = {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1", "ENABLE_CLAUDEAI_MCP_SERVERS": "false", "ANTHROPIC_DEFAULT_HAIKU_MODEL": FETCH_MODEL}
NO_KEY = ("none", "oauth")              # the first event's `apiKeySource` when the login pays


class Broken(Exception):
    """The session was ended: why, in one line."""


# --- what it is started with ----------------------------------------------------------------------------------------------
def templates():
    return config.repo_root() / "ccbridge" / "orchestrator_rules" / "roles" / "templates"


def kinds():
    return sorted(p.stem for p in templates().glob("*.md"))


def template(kind):
    if kind not in kinds():             # a name of the list, never a path
        raise OrchestratorError(f"refused: --kind {kind!r} is no template; there are: {', '.join(kinds())}")
    return (templates() / f"{kind}.md").read_text(encoding="utf-8")


def system_prompt(form):
    """The reader's rules and the template. Without its whole pack no session starts: the guards are in there."""
    text = rulepack.pack("reader")
    if not text or rulepack.lost("reader"):
        raise OrchestratorError("refused: the reader's rules are not whole (`ccbridge rules check`); nothing was started")
    return f"{text}\n\n# The answer template\n\n{form.strip()}\n"


def argv(program, model, system):
    if model not in MODELS:
        raise OrchestratorError(f"refused: --model {model}: web pages are read by {' or '.join(MODELS)}")
    return [program, "-p", "--restricted", "--tools", ",".join(TOOLS), "--allowedTools", ",".join(TOOLS), "--permission-mode", "dontAsk",
            "--strict-mcp-config", "--setting-sources", "", "--settings", json.dumps(SETTINGS, separators=(",", ":")),
            "--disable-slash-commands", "--no-session-persistence", "--model", model, "--max-turns", TURNS, "--max-budget-usd", BUDGET_USD,
            "--output-format", "stream-json", "--verbose", "--system-prompt", system]


def environment(where, base=None):
    """The session's whole environment: `KEEP` of ours, on the Claude account of the repository `where`."""
    base = os.environ if base is None else base
    env = {k: base[k] for k in KEEP if base.get(k)}
    env.update({k: base[k] for k in PROXY if base.get(k) and "@" not in base[k]})
    env = accounts.env_start(where, env)
    env.pop(accounts.TOKEN, None)       # a login token is a secret, too
    return dict(env, **ADD)


def folder():
    """A new empty folder, on disk and without a person's name in its path where the system has such a place."""
    shared = "/var/tmp"
    at = shared if os.path.isdir(shared) and os.access(shared, os.W_OK | os.X_OK) else None
    return tempfile.mkdtemp(prefix="reader-", dir=at)


def account_mail(where):
    """The mail address of the account that `environment(where)` signs in with, "" when not known: Claude Code tells it to the session, no
    switch leaves it out. Used to look for it in what the session sends and answers; never printed."""
    who = accounts.user_config(where).get("oauthAccount")
    mail = who.get("emailAddress") if isinstance(who, dict) else None
    return mail if isinstance(mail, str) and "@" in mail else ""


# --- the run --------------------------------------------------------------------------------------------------------------
def event(doc, seen):
    """Look at one event of the session; `seen` collects. Raises Broken when it is not the session that was asked for."""
    kind = doc.get("type")
    if kind == "system" and doc.get("subtype") == "init":
        tools, servers, key = doc.get("tools"), doc.get("mcp_servers"), doc.get("apiKeySource")
        if not isinstance(tools, list) or not set(map(str, tools)) <= set(TOOLS):
            raise Broken("the session got other tools than web search and web fetch")
        if servers != []:
            raise Broken("the session got an MCP server, or does not say that it has none")
        if key not in NO_KEY:
            raise Broken("the session does not say that the subscription login pays (an API key?)")
        seen["init"] = True
    elif kind == "assistant":
        if not seen["init"]:
            raise Broken("the session worked before it said what it was started with")
        message = doc.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        for part in _list(content):
            if isinstance(part, dict) and part.get("type") == "tool_use":
                _call(part, seen)
    elif kind == "result":
        seen["result"] = doc


def _call(part, seen):
    name, given = part.get("name"), part.get("input")
    if name not in TOOLS:
        raise Broken("the session called another tool than web search and web fetch")
    seen["calls"][name] += 1
    given = given if isinstance(given, dict) else {}
    out = [given.get("url")] if name == "WebFetch" else [
        given.get("query"), *_list(given.get("allowed_domains")), *_list(given.get("blocked_domains"))]
    sure, doubtful = set(), set()
    for text in (str(x) for x in out if x):
        found = reader_text.judge(text, *seen["own"])
        sure |= found[0]
        doubtful |= found[1]
        if seen["mail"] and reader_text.holds_account(text, seen["mail"]):
            sure.add("the account's mail address")
    if name == "WebFetch" and reader_text.local_page(str(given.get("url") or "")):
        raise Broken("a WebFetch request was for a page of this machine or a private network; it may have gone out")
    if sure:
        raise Broken(f"a {name} request held {', '.join(sorted(sure))}; it may have gone out")
    if doubtful:
        seen.setdefault("doubtful", []).append(doubtful)


def _list(value):
    return value if isinstance(value, list) else []


@contextlib.contextmanager
def _signals():
    """A SIGTERM or SIGHUP (a tool's time limit, a closed pane) ends us as an exception, so that the session goes, too."""
    def stop(num, _frame):
        raise SystemExit(128 + num)
    old = {}
    if threading.current_thread() is threading.main_thread():
        old = {s: signal.signal(s, stop) for s in (signal.SIGTERM, signal.SIGHUP) if signal.getsignal(s) is not signal.SIG_IGN}
    try:
        yield
    finally:
        for s, h in old.items():
            signal.signal(s, h)


def _events(reads, rest, seen):
    """Read what has come since -> the unfinished last line."""
    lines = (rest + reads.read()).split(b"\n")
    for line in lines[:-1]:
        try:
            doc = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(doc, dict):
            event(doc, seen)
    return lines[-1]


def _follow(proc, reads, seen, end):
    rest, look = b"", 0.0
    while True:
        over = proc.poll() is not None          # before the read: what it wrote last is read, too
        rest = _events(reads, rest, seen)
        if over:
            rest += b"\n"                       # a last line without its end
            _events(reads, rest, seen)
            return
        now = time.monotonic()
        if now >= end:
            raise Broken(f"the time limit of {SECONDS} s is over")
        if reads.tell() > OUTPUT_MAX:
            raise Broken("the session wrote too much")
        if now >= look:
            look = now + 2
            if stopall.line():
                raise Broken("ccbridge was stopped (Stop all)")
        time.sleep(LOOK_S)


def run(command, env, ticket, mail=""):
    """Run the session -> {"answer", "why" ("" when it ended well), "calls", "seconds", "usd", "models", "doubtful"}. It is gone when this returns.
    `mail`: the account's address, which no request and no answer may hold."""
    seen = {"init": False, "result": None, "calls": dict.fromkeys(TOOLS, 0), "doubtful": [], "mail": mail,
            "own": (reader_text.own_names(), reader_text.secret_values())}
    began, why, tag, cwd = time.monotonic(), "", proctree.new_tag(), folder()
    try:
        # its output goes to a file beside its folder, never into it: that stays empty
        with _signals(), tempfile.TemporaryFile(dir=os.path.dirname(cwd)) as given, \
                tempfile.NamedTemporaryFile(prefix="reader-", dir=os.path.dirname(cwd)) as out, open(out.name, "rb") as reads:
            given.write(ticket.encode("utf-8"))
            given.seek(0)
            proc = subprocess.Popen(command, cwd=cwd, env=proctree.tagged_env(env, tag), stdin=given, stdout=out, stderr=subprocess.DEVNULL,
                                    start_new_session=True)
            try:
                _follow(proc, reads, seen, began + SECONDS)
            except Broken as e:
                why = str(e)
            finally:
                if proc.poll() is None:
                    proctree.kill_tree(proc, tag)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=10)
    finally:
        shutil.rmtree(cwd, ignore_errors=True)
    return dict(_ended(seen["result"] or {}, why, proc.returncode, mail), calls=seen["calls"], doubtful=seen["doubtful"],
                seconds=round(time.monotonic() - began))


def _ended(doc, why, code, mail):
    text = doc.get("result")
    if why:
        text = ""                               # a session that was ended: nothing of it is an answer
    elif mail and isinstance(text, str) and reader_text.holds_account(text, mail):
        why, text = "the answer held the account's mail address; it is not shown", ""
    elif not doc:
        why = f"the session ended without a result (exit code {code}); is Claude Code signed in?"
    elif doc.get("subtype") != "success" or doc.get("is_error") is not False:
        why = f"the session ended with {str(doc.get('subtype'))[:60]}" + (f": {text[:200]}" if isinstance(text, str) else "")
        why, text = " ".join(reader_text.clean(why).split()), ""
    usd, used = doc.get("total_cost_usd"), doc.get("modelUsage")
    return {"answer": text if isinstance(text, str) else "", "why": why, "usd": usd if isinstance(usd, (int, float)) else None,
            "models": sorted(map(str, used)) if isinstance(used, dict) else []}


def facts(got):
    cost = "cost not known" if got["usd"] is None else f"counted as {got['usd']:.2f} USD (the subscription pays)"
    return (f"Run: {got['seconds']} s, {got['calls']['WebSearch']} searches, {got['calls']['WebFetch']} pages, {cost}, "
            f"models: {reader_text.clean(', '.join(got['models']))[:200] or 'not known'}")


def noted(got):
    """The line about the requests that did not end the run but may have held something private, "" when there was none."""
    kinds = sorted(set().union(*got["doubtful"]))
    return f"Noted: {len(got['doubtful'])} request(s) held something that may be private: {', '.join(kinds)}. The run went on." if kinds else ""
