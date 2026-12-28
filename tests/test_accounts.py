# -*- coding: utf-8 -*-
"""One Claude account per repository (`accounts`, `cli_account`). Every account, folder, login and key here is invented; Claude Code is a script
that writes down its arguments and its environment. No test signs in or calls a model."""
import ast
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest
import tmp_owner

from ccbridge import (accounts, box, box_job, box_login, cli, cli_account, config, eureka_launch, helper_judge, jobs, jobscan, labcheck, ledgerio,
                      logs, orch_base, orch_handoff, orch_ident, orch_problems, proctree, repoid, runner, store, store_files, termctx, termhandoff,
                      termlaunch, termlimit, termrepos, termrestart, termsess, worker_sandbox)
from ccbridge.orch_base import OrchestratorError

ROOT = Path(__file__).resolve().parent.parent
VAR = accounts.VAR
FAKE = """#!{python}
import json, os, sys, time
if "--help" in sys.argv:                 # what a pane's start asks about options
    sys.exit()
if sys.argv[1:3] == ["auth", "status"]:
    print(json.dumps({{"loggedIn": True, "authMethod": "made-up", "email": "person@example.invalid", "subscriptionType": os.path.basename(os.environ.get("{var}", "unset"))}}))
    sys.exit()
with open({seen!r}, "a") as fh:
    fh.write(json.dumps({{"argv": sys.argv[1:], "env": dict(os.environ)}}) + "\\n")
if "-p" in sys.argv:
    print(json.dumps({{"type": "result", "subtype": "success", "is_error": False, "result": "ok", "session_id": "made-by-claude"}}))
else:
    time.sleep(60)
"""
MADE_UP = "made-up-token-0123456789"


class World:
    def __init__(self, tmp, monkeypatch, var=True):
        self.tmp, self.mp = tmp, monkeypatch
        self.home, self.user, self.seen = tmp / "ccb", tmp / "user", tmp / "seen.jsonl"
        self.user.mkdir()
        self.main = tmp / "conf" if var else self.user / ".claude"
        (self.main / "projects").mkdir(parents=True)
        (self.main / "skills").mkdir()
        (self.main / "settings.json").write_text("{}")
        self.user_file = self.main / ".claude.json" if var else self.user / ".claude.json"
        self.user_file.write_text(json.dumps({"mcpServers": {"labhand": {"command": "/bin/true"}}}))
        claude = tmp / "claude"
        claude.write_text(FAKE.format(python=sys.executable, var=VAR, seen=str(self.seen)))
        claude.chmod(0o755)
        monkeypatch.setenv("HOME", str(self.user))
        monkeypatch.setenv("CCBRIDGE_HOME", str(self.home))
        monkeypatch.setenv("CCBRIDGE_CLAUDE", str(claude))
        monkeypatch.setenv(VAR, str(self.main)) if var else monkeypatch.delenv(VAR, raising=False)
        monkeypatch.delenv(accounts.TOKEN, raising=False)
        self.home.mkdir(mode=0o700)
        self.claude, self.a, self.b = str(claude), self.repo("alpha"), self.repo("beta")

    def repo(self, name):
        d = self.tmp / "work" / name
        d.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(d)], check=True)
        return str(d)

    def ve(self, word=None):
        """The caller is a person in a plain shell who types `word`."""
        self.mp.setattr(cli_account, "only_ve", lambda: None)
        self.mp.setattr(cli_account, "confirm", lambda w, what: None)

    def add(self, name="work"):
        self.ve()
        assert cli.main(["account", "add", name]) == 0
        return self.home / "accounts" / name

    def use(self, name, repo):
        self.ve()
        assert cli.main(["account", "use", name, "--repo", repo]) == 0

    def two(self):
        """`alpha` on work, `beta` on main."""
        at = self.add()
        self.use("work", self.a)
        self.use("main", self.b)
        return at

    def starts(self):
        # The fake writes a line in pieces; a poll can catch it half-written,
        # so only parse lines that end in a newline.
        return [json.loads(ln) for ln in self.seen.read_text().splitlines(True) if ln.endswith("\n")] if self.seen.exists() else []

    def pane(self, repo, pane=1, **kw):
        """A real pane with the made-up Claude Code -> (what it got, started.json)."""
        key, n = repoid.pane_id(repo), len(self.starts())
        assert termsess.start(key, repo, pane, **kw) == "running"
        wait(lambda: len(self.starts()) > n)
        return self.starts()[-1], json.loads((termsess.pane_path(key, pane) / "started.json").read_text())

    def stop(self, repo, pane=1):
        termsess.stop(repoid.pane_id(repo), pane)

    def talk(self, argv):
        """Claude Code has written the conversation of this start."""
        sid = argv[argv.index("--session-id") + 1]
        d = self.main / "projects" / "-x"
        d.mkdir(exist_ok=True)
        (d / f"{sid}.jsonl").write_text("{}\n")
        return sid

    def job(self, repo, **meta):
        job = jobs.new_job("a job", "claude", **{**dict(cwd=repo, claude=self.claude, session_id="s-1", contract=False), **meta})
        job.p("brief.md").write_text("Say ok.")
        n = len(self.starts())
        jobs.spawn_runner(job)
        wait(lambda: len(self.starts()) > n and jobs.Job(job.dir).status() not in jobs.ACTIVE)
        return self.starts()[-1], jobs.Job(job.dir).meta


def wait(fn, s=30):
    end = time.time() + s
    while not fn():
        assert time.time() < end, "it did not come"
        time.sleep(0.05)


@pytest.fixture
def tmp_path(request):
    """A short one instead of pytest's: a pane's socket path has to fit 103 bytes, also below the merge suite's folder."""
    at = Path(tmp_owner.folder("ccbpr-", dir="/tmp"))
    request.addfinalizer(lambda: tmp_owner.remove(at))
    return at


@pytest.fixture
def w(tmp_path, monkeypatch):
    orch_ident.forget()
    world = World(tmp_path, monkeypatch)
    yield world
    for repo in (world.a, world.b):
        for pane in (1, 7):
            termsess.stop(repoid.pane_id(repo), pane)
    orch_ident.forget()


@pytest.fixture
def unset(tmp_path, monkeypatch):
    """The user has not set the variable."""
    return World(tmp_path, monkeypatch, var=False)


def tree(at):
    return sorted(str(p.relative_to(at)) for p in at.rglob("*"))


# --- P1: one account -------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("var", [True, False])
def test_one_account_unchanged_env(tmp_path, monkeypatch, var):
    """Pane, Eureka, shell, job and helper get the caller's variable and token as they are, and no account is written anywhere."""
    w = World(tmp_path, monkeypatch, var)
    monkeypatch.setenv(accounts.TOKEN, MADE_UP)
    want = {k: os.environ.get(k) for k in (VAR, accounts.TOKEN)}
    main_before = tree(w.main)
    base = termlaunch.pane_env()[0]
    for pane in (0, 1, 7):
        d = termlaunch.describe(w.a, pane)
        env = d["command"]["env"]
        assert {k: env.get(k) for k in want} == want and "account" not in d["command"], pane
        assert {k: v for k, v in env.items() if k in base} == base and VAR not in d["removed"] + d["added"]
        assert str(w.home / "accounts") not in json.dumps(d["command"]["argv"])
    meta = {"id": "j", "cwd": w.a}
    assert accounts.env_start(meta, runner.child_env()) == runner.child_env()
    assert {k: ledgerio.helper_env("/x").get(k) for k in want} == want
    assert str(w.home / "accounts") not in worker_sandbox.worker_settings(repo=w.a, meta=meta)
    assert accounts.job_fields({"cwd": w.a, "resume": True}) == {}
    assert not (w.home / "accounts").exists() and not list(w.home.glob("accounts*")) and tree(w.main) == main_before


@pytest.mark.parametrize("var", [True, False])
def test_one_account_unchanged_paths(tmp_path, monkeypatch, var):
    w = World(tmp_path, monkeypatch, var)
    assert {str(p) for p in (termlaunch._claude_config_dir(), jobscan.config_dir(), box_login.claude_dir(), termrepos.claude_projects().parent)} == {str(w.main)}
    assert worker_sandbox.user_config()["mcpServers"] and accounts.user_file() == str(w.user_file)
    assert termctx.project_dir(w.a).parent == w.main / "projects"
    assert accounts.user_settings() == "~/.claude/settings.json" and box_login.login_file() == str(w.main / ".credentials.json")


def test_one_account_unchanged_starts(w):
    got, rec = w.pane(w.a)
    assert got["env"][VAR] == str(w.main) and "account" not in rec
    w.talk(got["argv"])
    w.stop(w.a)
    again, _ = w.pane(w.a)
    assert "--resume" in again["argv"]
    got, meta = w.job(w.a)
    assert got["env"][VAR] == str(w.main) and "account" not in meta and "fork" not in meta
    assert not list(w.home.glob("accounts*"))


# --- P2: each start and reader -----------------------------------------------------------------------------------------------
def test_per_repo_pane_and_eureka(w):
    at = w.two()
    for pane in (1, 7):
        got, rec = w.pane(w.a, pane)
        assert got["env"][VAR] == str(at) and rec["account"] == "work"
        got, rec = w.pane(w.b, pane)
        assert got["env"][VAR] == str(w.main) and rec["account"] == "main"
    assert termlaunch.describe(w.a, 0)["command"]["env"][VAR] == str(at)


def test_per_repo_pane_has_autocompact_too(w):
    """One command line carries both: the window of the pane's conversation and the folder of its account."""
    at, program = w.two(), Path(w.claude)
    program.write_text(program.read_text().replace("    sys.exit()\n", "    sys.exit(print('  --autocompact <tokens>'))\n", 1))
    for pane in (1, 7):
        for repo, folder in ((w.a, at), (w.b, w.main)):
            got, _ = w.pane(repo, pane)
            assert got["argv"][got["argv"].index("--autocompact") + 1] == "183k" and got["env"][VAR] == str(folder)


def test_per_repo_job(w):
    at = w.two()
    for repo, folder, name in ((w.a, at, "work"), (w.b, w.main, "main")):
        got, meta = w.job(repo)
        assert got["env"][VAR] == str(folder) and meta["account"] == name
    old = {"id": "from-before", "cwd": w.a}          # a job from before the second account ran on main
    assert accounts.of(old) == "main" and accounts.env_start(old, {})[VAR] == str(w.main)


def test_per_repo_worktree_and_clone(w):
    w.two()
    g = ["git", "-C", w.a, "-c", "user.name=x", "-c", "user.email=x@example.invalid"]
    subprocess.run(g + ["commit", "-q", "--allow-empty", "-m", "x"], check=True)
    subprocess.run(g + ["worktree", "add", "-q", str(w.tmp / "wt")], check=True, capture_output=True)
    assert accounts.for_repo(w.tmp / "wt") == "work" and accounts.for_repo(w.b) == "main"


def test_per_repo_rename_keeps_the_choice(w):
    w.two()
    new = str(w.tmp / "work" / "gamma")
    repoid.move(w.a, new, [])
    os.rename(w.a, new)
    assert accounts.for_repo(new) == "work"


def test_per_repo_readers(w):
    at = w.two()
    (at / ".claude.json").write_text(json.dumps({"mcpServers": {"other": {}, "labhand": {"command": "/bin/its-own"}}, "projects": {w.a: {"hasTrustDialogAccepted": True}}}))
    assert "other" in worker_sandbox.user_config(w.a)["mcpServers"] and labcheck.registered(w.a)["command"] == "/bin/its-own"
    assert labcheck.registered(w.b)["command"] == labcheck.registered()["command"] == "/bin/true"
    assert orch_handoff.trust(w.a) == "yes" and orch_handoff.trust(w.b) != "yes"
    meta = {"id": "j", **accounts.fields("work"), "cwd": w.a, "allow_labhand": True}
    assert worker_sandbox.worker_mcp_servers(meta)["labhand"]["command"] == "/bin/its-own"
    sid = "0" * 8 + "-1111-4111-8111-" + "1" * 12
    d = termctx.project_dir(w.a)
    assert d.parent == w.main / "projects"
    d.mkdir()
    (d / f"{sid}.jsonl").write_text("{}\n")
    assert jobscan.transcripts(sid, w.a) and termlaunch.conversation_exists(sid)
    assert (at / "projects" / d.name / f"{sid}.jsonl").exists()              # the same one by the account's own path


def test_per_repo_handoff_and_helper(w):
    at = w.two()
    out = w.tmp / "out"
    termhandoff.spawn("k", [w.claude, "-p", "x"], w.a, out, 0, repo=w.a)
    wait(lambda: termhandoff.poll("k", {"asked": 0}, 1) == "done")
    assert w.starts()[-1]["env"][VAR] == str(at)
    (at / "settings.json").unlink()
    (at / "settings.json").write_text('{"permissions": {}, "mark": 1}')
    w.mp.setenv(VAR, str(at))                       # `ccbridge read` runs in the session it judges for
    assert any(d.get("mark") for d, _root, _live in helper_judge.settings({}, w.a))


def test_per_repo_usage_probe(w):
    """The probe that asks whether usage is back runs on the account of the pane that waits."""
    at = w.two()
    w.pane(w.a)
    d, n = termsess.pane_path(repoid.pane_id(w.a), 1), len(w.starts())
    w.mp.setattr(termlimit, "failed_at", lambda sub: time.time() - 7200 if sub == d else None)
    termlimit.step(config.load())
    wait(lambda: len(w.starts()) > n)
    got = w.starts()[-1]
    assert "Say ok." in got["argv"] and got["env"][VAR] == str(at)


def test_per_repo_verify_environment(w):
    """A verify runs in the environment of the task's worker: its repository's account, also for a caller of another one."""
    at = w.two()
    w.mp.setattr(orch_problems, "beacon_paths", lambda cfg: ("/x", sys.executable))
    w.mp.setenv(accounts.TOKEN, MADE_UP)
    for repo, folder, caller in ((w.a, at, w.main), (w.b, w.main, at)):
        w.mp.setenv(VAR, str(caller))
        env = orch_problems.check_env({}, type("T", (), {"data": {"repo": repo, "beacon_run": "/r"}})())
        assert env[VAR] == str(folder) and accounts.TOKEN not in env


def test_caller_env_of_another_account(w):
    """A pane of `work` starts something for a repository on main, and the other way round."""
    at = w.two()
    w.mp.setenv(accounts.TOKEN, MADE_UP)
    w.mp.setenv(VAR, str(at))
    assert w.pane(w.b)[0]["env"][VAR] == str(w.main) and accounts.main_dir() == w.main
    got = w.job(w.b)[0]["env"]
    assert got[VAR] == str(w.main) and accounts.TOKEN not in got
    assert config.coach_run({"python": sys.executable, "pkg": "-c"}, [f"import os; print(os.environ['{VAR}'])"]).stdout.strip() == str(w.main)
    w.mp.setenv(VAR, str(w.main))
    assert w.job(w.a)[0]["env"][VAR] == str(at)


def test_caller_env_unset_stays_unset(unset):
    w = unset
    at = w.two()
    w.mp.setenv(VAR, str(at))
    assert VAR not in termlaunch.describe(w.b, 1)["command"]["env"] and VAR in termlaunch.describe(w.b, 1)["removed"]
    assert VAR not in accounts.env_start({"cwd": w.b}, runner.child_env())
    assert accounts.user_file() == str(w.user_file) and accounts.main_dir() == w.main


def test_per_repo_start_during_a_freeze(w):
    """A pane starts while a store import runs, also the first one on a second account, which writes the state."""
    w.two()
    (w.home / "store").mkdir(exist_ok=True)
    (w.home / "store" / "freeze").write_text(json.dumps({"why": "a test", "since": "2026-12-26T10:00:00+07:00", "pid": 1}))
    assert w.pane(w.a)[1]["account"] == "work" and accounts.state()["talks"]
    with pytest.raises(store.StoreError):
        jobs.write_json(w.home / "tasks.json", {})


# --- P3: who, and names --------------------------------------------------------------------------------------------------------
COMMANDS = (["account", "add", "more"], ["account", "use", "main"], ["account", "use", "work", "--default"], ["account", "remove", "work"])


def refused(w, capsys):
    before, there = (w.home / "accounts.json").read_bytes(), tree(w.home / "accounts")
    for argv in COMMANDS:
        w.mp.chdir(w.a)
        assert cli.main(list(argv)) == 2, argv
        assert "refused" in capsys.readouterr().err
    assert (w.home / "accounts.json").read_bytes() == before and tree(w.home / "accounts") == there


@pytest.fixture
def strict(w):
    """Two accounts, then the real check of who calls; a refusal must come before anything is asked."""
    w.two()
    w.mp.undo()
    for k, v in (("HOME", w.user), ("CCBRIDGE_HOME", w.home), ("CCBRIDGE_CLAUDE", w.claude), (VAR, w.main)):
        w.mp.setenv(k, str(v))
    w.mp.setattr(cli_account, "confirm", lambda *a: pytest.fail("it went past the check"))
    orch_ident.forget()
    return w


@pytest.mark.parametrize("pane", [0, 1, 2, 3, 4, 5, 6, 7])
def test_only_ve_no_pane(strict, capsys, pane):
    strict.mp.setattr(orch_ident, "whoami", lambda: (f"alpha:{pane}" if pane < 7 else "alpha:eureka", strict.a, "pane"))
    refused(strict, capsys)


def test_only_ve_no_worker(strict, capsys):
    strict.mp.setenv("BEACON_RUN", "/x")
    refused(strict, capsys)


def test_only_ve_no_job_without_its_environment(strict, capsys):
    strict.mp.setattr(orch_base, "job_linked", lambda plain: True)
    refused(strict, capsys)


def test_only_ve_no_req_bg(strict, capsys):
    strict.mp.setenv(orch_base.REQBG_VAR, "1")
    refused(strict, capsys)


def test_only_ve_no_app_chat(strict, capsys):
    strict.mp.setattr(orch_ident, "_pane_caller", lambda: None)
    strict.mp.setattr(orch_ident, "worker_above", lambda *a: False)
    strict.mp.setattr(orch_base, "refuse_inside_worker", lambda: None)
    strict.mp.setattr(cli_account, "refuse_inside_worker", lambda: None)
    strict.mp.setenv(orch_ident.ENV, "app:chat")
    refused(strict, capsys)


def test_only_ve_no_unknown_claude_code(strict, capsys):
    strict.mp.setenv("CLAUDECODE", "1")
    refused(strict, capsys)


def test_only_ve_needs_a_terminal(strict, capsys):
    strict.mp.undo()
    strict.mp.setenv("CCBRIDGE_HOME", str(strict.home))
    strict.mp.setenv(VAR, str(strict.main))
    strict.mp.setattr(cli_account, "only_ve", lambda: None)
    strict.mp.setattr(sys, "stdin", open(os.devnull))
    refused(strict, capsys)


def test_only_ve_types_the_word(w):
    class Tty:
        def isatty(self):
            return True
    w.mp.setattr(sys, "stdin", Tty())
    w.mp.setattr("builtins.input", lambda ask: "wrong")
    with pytest.raises(OrchestratorError, match="nothing was changed"):
        cli_account.confirm("work", "text")
    w.mp.setattr("builtins.input", lambda ask: "work")
    cli_account.confirm("work", "text")


@pytest.mark.parametrize("name", ["..", "../x", "a/b", "/tmp/x", "", ".", "A", "a--b", "-a", "a-", "a" * 25, "a\n", "é", "main"])
def test_name_refused(w, name):
    w.ve()
    assert cli.main(["account", "add", "--", name]) == 2
    assert not list(w.home.glob("accounts*"))


def test_name_refused_in_the_state(w):
    w.two()
    p = w.home / "accounts.json"
    st = json.loads(p.read_text())
    st["accounts"]["../../conf"] = {}
    p.write_text(json.dumps(st))
    with pytest.raises(accounts.AccountError):
        accounts.for_repo(w.a)


CALLER = """import os, subprocess, sys
if sys.argv[1] == "detach":                 # nothing above it but init: neither this test's worker nor its session
    if os.fork():
        os._exit(0)
    os.setsid()
    if os.fork():
        os._exit(0)
    env = {k: v for k, v in os.environ.items() if k != sys.argv[3]}
    env.update({"CLAUDECODE": "1"} if sys.argv[2] == "own" else {})
    subprocess.run([sys.executable, __file__, "ask", sys.argv[2]], env=env)
else:
    from ccbridge import cli_account, orch_base
    if sys.argv[2] == "own":                # a session its first check lets pass (one in a pane's shell)
        cli_account.refuse_inside_worker = lambda: None
    try:
        cli_account.only_ve()
        said = "passed"
    except orch_base.OrchestratorError as e:
        said = str(e)
    with open(os.environ["SAID"] + ".new", "w") as fh:
        fh.write(said)
    os.replace(os.environ["SAID"] + ".new", os.environ["SAID"])
"""


@pytest.mark.parametrize("who, answer", [("nobody", "passed"), ("above", "refused: only Ve"), ("own", "refused: only Ve")])
def test_only_ve_by_the_real_ancestry(w, who, answer):
    """No made-up answer about who calls: real processes, `ps` and /proc. `above`: a job's process whose child dropped its environment."""
    script, said = w.tmp / "caller.py", w.tmp / "said"
    script.write_text(CALLER)
    env = {"PATH": os.environ["PATH"], "HOME": str(w.user), "CCBRIDGE_HOME": str(w.home), "PYTHONPATH": str(ROOT), "SAID": str(said)}
    env.update({proctree.TAG_VAR: "a" * 32} if who == "above" else {})
    subprocess.run([sys.executable, str(script), "detach", who, proctree.TAG_VAR], env=env, check=True, timeout=30)
    wait(said.exists)
    assert said.read_text().startswith(answer), said.read_text()


# --- P4: nothing falls back -------------------------------------------------------------------------------------------------------
def no_start(w, repo):
    n = len(w.starts())
    for pane in (1, 7):
        with pytest.raises((termsess.TermError, accounts.AccountError)):
            termsess.start(repoid.pane_id(repo), repo, pane)
        with pytest.raises(accounts.AccountError):
            termlaunch.describe(repo, pane)
    before = list(config.jobs_dir().glob("*"))
    with pytest.raises(OrchestratorError):
        jobs.new_job("x", "claude", cwd=repo)
    assert list(config.jobs_dir().glob("*")) == before
    with pytest.raises(accounts.AccountError):          # a job made before it broke
        accounts.env_start({"id": "j", "cwd": repo, "account": "work"}, {})
    assert len(w.starts()) == n


@pytest.mark.parametrize("text", ["", "{", "[]", "null", "{}", '{"version": 1, "main": {}, "accounts": {}, "repos": {}, "talks": {}, "default": "main"}',
                                  {"default": []}, {"default": {}}, {"default": None}])
def test_no_fallback_broken_state(w, text):
    """`text`: the file's whole text, or what is changed in a good one."""
    w.two()
    p = w.home / "accounts.json"
    p.write_text(text if isinstance(text, str) else json.dumps(dict(json.loads(p.read_text()), **text)))
    with pytest.raises(accounts.AccountError):
        accounts.state()
    no_start(w, w.a)
    no_start(w, w.b)
    assert accounts.main_dir() == w.main            # the board still finds the conversations
    env = termlaunch.describe(w.a, 0)["command"]["env"]
    assert env[VAR] == accounts.NOWHERE             # a shell opens, but Claude Code finds no account in it


def test_no_fallback_missing_state(w):
    w.two()
    (w.home / "accounts.json").unlink()
    no_start(w, w.a)


def test_no_fallback_unknown_account(w):
    w.two()
    p = w.home / "accounts.json"
    st = json.loads(p.read_text())
    st["repos"][accounts.key(w.a)] = "gone"
    p.write_text(json.dumps(st))
    with pytest.raises(termsess.TermError, match="gone"):
        termsess.start(repoid.pane_id(w.a), w.a, 1)
    with pytest.raises(OrchestratorError):
        jobs.new_job("x", "claude", cwd=w.a)
    assert accounts.start_for(w.b) == "main"        # the others go on


def test_no_fallback_empty_account_list(w):
    """`work` is chosen but no account is listed: the same refusal as `for_repo`'s, never main."""
    w.two()
    p = w.home / "accounts.json"
    p.write_text(json.dumps(dict(json.loads(p.read_text()), accounts={})))
    with pytest.raises(accounts.AccountError, match="'work'"):
        accounts.start_for(w.a)
    no_start(w, w.a)
    assert accounts.start_for(w.b) is None and w.pane(w.b)[0]["env"][VAR] == str(w.main)      # its choice is main


@pytest.mark.parametrize("version", [0, 2, "1", "x", None, True, 1.5])
def test_no_fallback_unknown_version(w, version):
    w.two()
    p = w.home / "accounts.json"
    p.write_text(json.dumps(dict(json.loads(p.read_text()), version=version)))
    before = p.read_bytes()
    with pytest.raises(accounts.AccountError, match="not of version 1"):
        accounts.state()
    no_start(w, w.a)
    no_start(w, w.b)
    for argv in (["add", "more"], ["use", "main", "--repo", w.a], ["use", "main", "--default"], ["remove", "work"]):
        assert cli.main(["account", *argv]) != 0
    assert p.read_bytes() == before                 # nothing writes such a file back


@pytest.mark.parametrize("bad", [None, {}, {"added": 1}, {"added": 1, "id": "work"}, {"added": 1, "id": "main"}])
def test_no_fallback_account_without_an_id(w, bad):
    w.two()
    p = w.home / "accounts.json"
    p.write_text(json.dumps(dict(json.loads(p.read_text()), accounts={"work": bad})))
    no_start(w, w.a)


def test_no_fallback_token_of_a_broken_state(w):
    """Pane 0 opens for the repair, without what would sign Claude Code in there."""
    w.two()
    w.mp.setenv(accounts.TOKEN, MADE_UP)
    assert accounts.TOKEN not in termlaunch.describe(w.a, 0)["command"]["env"]
    (w.home / "accounts.json").write_text("{")
    got = termlaunch.describe(w.a, 0)
    assert accounts.TOKEN not in got["command"]["env"] and accounts.TOKEN in got["removed"] and got["command"]["env"][VAR] == accounts.NOWHERE


@pytest.mark.parametrize("name", [".credentials.json", ".claude.json", "backups", "sessions", "cache", "."])
def test_login_that_is_a_link(w, name):
    """What is an account's own is no link, and neither is its folder: it would run as another account."""
    at = w.two()
    (w.main / ".credentials.json").write_text("{}")
    assert accounts.start_for(w.a) == "work"
    if name == ".":
        at.rename(w.tmp / "elsewhere")
        at.symlink_to(w.tmp / "elsewhere")
    else:
        (at / name).symlink_to(w.main / name)
    no_start(w, w.a)
    with pytest.raises(accounts.AccountError, match="is not a folder of yours" if name == "." else "is a link"):
        accounts.ready("work")
    assert cli_account.look("work", accounts.state(), [])["missing"]
    assert accounts.start_for(w.b) == "main"


def test_login_that_is_a_link_in_a_left_folder(w):
    """`add` takes over a folder with its own links only."""
    w.add()
    (w.main / ".credentials.json").write_text("{}")
    for n, (name, to) in enumerate(((".credentials.json", w.main / ".credentials.json"), ("odd", w.main / "skills"), ("skills", w.tmp))):
        left = w.home / "accounts" / f"left-{n}"
        left.mkdir(mode=0o700)
        (left / name).symlink_to(to)
        assert cli.main(["account", "add", left.name]) == 2 and left.name not in accounts.names(accounts.state())
    (w.home / "accounts" / "good").mkdir(mode=0o700)
    (w.home / "accounts" / "good" / "skills").symlink_to(w.main / "skills")
    assert cli.main(["account", "add", "good"]) == 0


def test_login_that_is_a_link_is_not_signed_out(w, capsys):
    """Signing out through it would sign main out."""
    at = w.add()
    (at / ".credentials.json").symlink_to(w.main / ".credentials.json")
    assert cli.main(["account", "remove", "work"]) == 2
    err = capsys.readouterr().err
    assert "is a link" in err and "logout" not in err


def test_no_fallback_missing_folder(w):
    at = w.two()
    at.rename(w.tmp / "away")
    no_start(w, w.a)


def test_no_fallback_open_folder(w):
    w.two().chmod(0o755)
    no_start(w, w.a)


def test_no_fallback_repository_not_told(w):
    w.two()
    w.mp.setattr(repoid, "key", lambda p: (_ for _ in ()).throw(repoid.RepositoryListUnreadable("x")))
    with pytest.raises(accounts.AccountError):
        accounts.start_for(w.a)


@pytest.mark.parametrize("name", ["projects", "settings.json", "skills"])
def test_link_replaced(w, name):
    at = w.two()
    p = at / name
    p.unlink()
    p.write_text("its own") if name.endswith(".json") else p.mkdir()
    no_start(w, w.a)
    assert not p.is_symlink()                       # nothing was overwritten
    p.unlink() if p.is_file() else p.rmdir()
    p.symlink_to(w.tmp)
    no_start(w, w.a)
    p.unlink()
    assert accounts.start_for(w.a) == "work" and p.resolve() == w.main / name


def test_link_replaced_or_new(w):
    at = w.two()
    assert not (at / "agents").exists()
    (w.main / "agents").mkdir()
    accounts.start_for(w.a)
    assert os.readlink(at / "agents") == str(w.main / "agents")
    assert not any((at / n).is_symlink() for n in accounts.OWN)


# --- P5: conversations ---------------------------------------------------------------------------------------------------------------
def switched(w, pane=1):
    """A stopped pane of alpha with a conversation of main; alpha uses work now."""
    w.add()
    w.use("main", w.a)
    got, _ = w.pane(w.a, pane)
    sid = w.talk(got["argv"])
    w.stop(w.a, pane)
    w.use("work", w.a)
    return sid


def fresh(got, sid):
    assert "--resume" not in got["argv"] and sid not in got["argv"] and "--session-id" in got["argv"], got["argv"]


@pytest.mark.parametrize("pane", [1, 7])
@pytest.mark.parametrize("restart", [None, {"mode": "resume"}, {"mode": "resume", "message": "go on"}])
def test_no_resume_across_any_start(w, pane, restart):
    """The page's Start (none), the round, rename, boot restore, Restart all and the Eureka restart (resume) all end in `termsess.start`."""
    sid = switched(w, pane)
    got, rec = w.pane(w.a, pane, restart=restart, prelude=b"x same conversation x" if restart else None)
    fresh(got, sid)
    assert rec["account"] == "work" and ((restart or {}).get("message") or "ccbridge watch") in got["argv"][-1]
    sid = w.talk(got["argv"])
    w.stop(w.a, pane)
    got, _ = w.pane(w.a, pane, restart={"mode": "resume"})       # on the same account it goes on
    assert got["argv"][got["argv"].index("--resume") + 1] == sid


def test_no_resume_across_page_start(w):
    sid = switched(w)
    termrestart.page_start(repoid.pane_id(w.a), w.a, 1)
    wait(lambda: len(w.starts()) == 2)
    fresh(w.starts()[-1], sid)


def test_no_resume_across_without_the_panes_word(w):
    """The pane wrote or lost its started.json: whose the conversation is stands in ccbridge's own state."""
    w.two()
    got, _ = w.pane(w.a)
    sid = w.talk(got["argv"])
    w.stop(w.a)
    (termsess.pane_path(repoid.pane_id(w.a), 1) / "started.json").unlink()
    w.use("main", w.a)
    fresh(w.pane(w.a)[0], sid)


def test_no_resume_across_after_remove(w):
    w.two()
    got, _ = w.pane(w.a)
    sid = w.talk(got["argv"])
    w.stop(w.a)
    w.use("main", w.a)
    assert cli.main(["account", "remove", "work"]) == 0
    fresh(w.pane(w.a)[0], sid)


def again(w):
    """`work` is removed and added again: another account under the old name."""
    w.use("main", w.a)
    assert cli.main(["account", "remove", "work"]) == 0 and cli.main(["account", "add", "work"]) == 0
    w.use("work", w.a)


@pytest.mark.parametrize("pane", [1, 7])
def test_no_resume_across_a_name_used_again(w, pane):
    w.two()
    got, rec = w.pane(w.a, pane)
    sid, old = w.talk(got["argv"]), rec.get("account_id")
    w.stop(w.a, pane)
    _, first = w.job(w.a)
    again(w)
    got, rec = w.pane(w.a, pane, restart={"mode": "resume"})
    fresh(got, sid)
    assert rec["account"] == "work" and rec["account_id"] == accounts.ident("work") != old
    got, meta = w.job(w.a, resume=True, parent=first["id"], session_id="made-by-claude")
    assert "--fork-session" in got["argv"] and meta["fork"] == old and meta["account_id"] == rec["account_id"]
    with pytest.raises(accounts.AccountError, match="another Claude account"):          # and the old job itself never runs on the new one
        accounts.env_start(first, {})


@pytest.mark.parametrize("pane", [1, 7])
def test_no_resume_across_an_unused_conversation(w, pane):
    """A pane opened on `work` where nothing was said: its id stays work's, and main gets one of its own."""
    keep = {"mode": "resume"} if pane == 7 else None                                   # without it Eureka begins a new id each time
    w.two()
    unused, _ = w.pane(w.a, pane, restart=keep)
    w.stop(w.a, pane)
    w.use("main", w.a)
    got, _ = w.pane(w.a, pane, restart=keep)
    sid = w.talk(got["argv"])
    assert "--session-id" in got["argv"] and sid not in unused["argv"]
    w.stop(w.a, pane)
    got, _ = w.pane(w.a, pane, restart=keep)
    assert got["argv"][got["argv"].index("--resume") + 1] == sid
    w.stop(w.a, pane)
    (termsess.pane_path(repoid.pane_id(w.a), pane) / "started.json").unlink()          # the state's note is the only word left
    w.use("work", w.a)
    fresh(w.pane(w.a, pane, restart=keep)[0], sid)


@pytest.mark.parametrize("pane", [1, 7])
@pytest.mark.parametrize("was, now", [("main", "work"), ("work", "main")])
def test_no_resume_after_transcripts_were_away(w, pane, was, now):
    """One start while no transcript can be seen does not hand the conversation's id to the other account."""
    keep = {"mode": "resume"} if pane == 7 else None
    w.two()
    w.use(was, w.a)
    sid = w.talk(w.pane(w.a, pane, restart=keep)[0]["argv"])
    w.stop(w.a, pane)
    w.use(now, w.a)
    projects, away = w.main / "projects", w.tmp / "away"
    projects.rename(away)
    projects.mkdir()
    fresh(w.pane(w.a, pane, restart=keep)[0], sid)
    w.stop(w.a, pane)
    projects.rmdir()
    away.rename(projects)
    fresh(w.pane(w.a, pane, restart=keep)[0], sid)
    assert accounts.talk(sid) == accounts.ident(was)


def test_no_resume_by_a_command_with_the_other_accounts_id(w):
    """The look under the lock: an id noted for one account never becomes another's, resumed or not."""
    w.two()
    sid = w.talk(w.pane(w.a)[0]["argv"])
    with pytest.raises(accounts.AccountError, match="changed during the start"):
        accounts.pane_started({"argv": ["claude", "--session-id", sid], "account": "main"}, "main")
    assert accounts.talk(sid) == accounts.ident("work")


def full(w, **extra):
    """More conversations than are kept, all old and gone, and `extra` -> what a prune leaves."""
    w.two()
    talks = {**{f"gone-{i}": [accounts.ident("work"), 1] for i in range(accounts.TALKS_MAX + 1)}, **extra}
    accounts._prune(talks)
    return talks


def test_prune_wrong_talk(w):
    """What is not [id, number] is no TypeError, and stays: whose that conversation is, is not known."""
    (w.main / "projects" / "-x").mkdir()
    (w.main / "projects" / "-x" / "there.jsonl").write_text("{}")
    wrong = {"a": "work", "b": None, "c": [], "d": ["0" * 16], "e": ["0" * 16, "1"], "f": [1, 1], "g": {"x": 1}, "h": ["0" * 16, 1, 1], "i": ["0" * 16, True]}
    assert full(w, **wrong) == wrong


def test_prune_not_while_the_transcripts_are_away(w):
    assert len(full(w)) == accounts.TALKS_MAX + 1


@pytest.mark.parametrize("value", [["work"], {"a": 1}, None, 5, True])
def test_list_wrong_repo_value(w, capsys, value):
    w.two()
    p = w.home / "accounts.json"
    st = json.loads(p.read_text())
    st["repos"][accounts.key(w.a)] = value
    p.write_text(json.dumps(st))
    capsys.readouterr()
    assert cli.main(["account", "list"]) == 0
    out = capsys.readouterr().out
    assert f"wrong value: {json.dumps(value)}" in out and w.a in out and "nothing starts there" in out
    assert cli.main(["account", "list", "--json"]) == 0 and any("wrong value" in k for k in json.loads(capsys.readouterr().out)["unknown"])
    with pytest.raises(accounts.AccountError):
        accounts.for_repo(w.a)


def test_no_resume_across_a_record_without_an_id(w):
    """A name alone does not say which account it was: a new conversation, a fork."""
    w.two()
    got, _ = w.pane(w.a)
    sid = w.talk(got["argv"])
    w.stop(w.a)
    p = termsess.pane_path(repoid.pane_id(w.a), 1) / "started.json"
    rec = json.loads(p.read_text())
    rec.pop("account_id", None)
    p.write_text(json.dumps(rec))
    got, _ = w.pane(w.a)
    fresh(got, sid)
    sid = w.talk(got["argv"])
    w.stop(w.a)
    with accounts.changing() as st:
        st["talks"][sid] = ["work", 1]
    fresh(w.pane(w.a)[0], sid)
    _, first = w.job(w.a)
    jobs.Job(config.jobs_dir() / first["id"]).update(account_id=None)
    got, meta = w.job(w.a, resume=True, parent=first["id"], session_id="made-by-claude")
    assert "--fork-session" in got["argv"] and meta["fork"] == accounts.UNKNOWN


def test_no_resume_across_a_name_used_again_during_the_start(w):
    w.two()
    got, _ = w.pane(w.a)
    w.talk(got["argv"])
    w.stop(w.a)
    cmd = termlaunch.describe(w.a, 1)["command"]
    assert "--resume" in cmd["argv"] and accounts.pane_started(cmd, "work")["account"] == "work"
    again(w)
    with pytest.raises(accounts.AccountError, match="changed during the start"):
        accounts.pane_started(cmd, "work")


def test_remove_during_a_start(w, capsys):
    """Both commands between the start's look at the account and its host: the pane that is starting is counted."""
    at, real, codes = w.two(), termlaunch.pane_command, []

    def meanwhile(*a, **k):
        cmd = real(*a, **k)
        w.use("main", w.a)
        codes.append(cli.main(["account", "remove", "work"]))
        return cmd
    w.mp.setattr(termlaunch, "pane_command", meanwhile)
    got, _ = w.pane(w.a)
    assert codes == [2] and "starting" in capsys.readouterr().err and got["env"][VAR] == str(at) and at.is_dir()
    assert cli.main(["account", "remove", "work"]) == 2 and "runs on work" in capsys.readouterr().err
    w.stop(w.a)
    assert cli.main(["account", "remove", "work"]) == 0


def test_remove_during_a_start_seen_by_the_start(w):
    """Without that count: the start looks again itself, under the lock."""
    w.two()
    cmd = termlaunch.describe(w.a, 1)["command"]
    w.use("main", w.a)
    assert cli.main(["account", "remove", "work"]) == 0
    with pytest.raises(accounts.AccountError, match="no Claude account 'work'"):
        accounts.pane_started(cmd, "work")


def test_no_resume_across_a_change_during_the_start(w):
    w.two()
    w.mp.setattr(accounts, "pane_start", lambda repo, pane, d, fresh, restart, prelude, asked=None: ("main", fresh, restart, prelude))
    with pytest.raises(accounts.AccountError, match="changed during the start"):
        accounts.pane_started(termlaunch.describe(w.a, 1)["command"], "main")


def test_no_resume_across_nor_an_approval_set():
    """Claude Code's own menu and its approvals are Ve's."""
    for p in (ROOT / "ccbridge").rglob("*.py"):
        text = p.read_text(encoding="utf-8")
        for word in ("allow-account-switch", "DISABLE_ACCOUNT_DIALOG", "approvedAccountMoves"):
            assert word not in text, (p.name, word)


def test_fork_job(w):
    w.add()
    w.use("main", w.a)
    _, first = w.job(w.a)
    w.use("work", w.a)
    got, meta = w.job(w.a, resume=True, parent=first["id"], session_id="made-by-claude")
    assert meta["fork"] == "main" and meta["account"] == "work"
    assert got["argv"][got["argv"].index("--resume") + 1:][:2] == ["made-by-claude", "--fork-session"]
    _, same = w.job(w.a, resume=True, parent=meta["id"], session_id="its-own-now")
    assert "fork" not in same
    _, cut = w.job(w.a, resume=True, parent=meta["id"], session_id="made-by-claude")      # the fork ended before it had an id
    assert cut["fork"] == "main"


# --- P6: the box ------------------------------------------------------------------------------------------------------------------------
def login(at, end=None):
    text = {"claudeAiOauth": {"accessToken": f"{MADE_UP}-{at.name}", "refreshToken": f"refresh-{at.name}", "expiresAt": (end or time.time() + 9e5) * 1000}}
    (at / box_login.NAME).write_text(json.dumps(text))


@pytest.fixture
def logins(w):
    at = w.two()
    (w.tmp / "memory").mkdir(mode=0o700)
    w.mp.setattr(box_login, "memory", lambda: str(w.tmp / "memory"))
    login(at), login(w.main)
    return at


def test_box_login_of_the_jobs_account(w, logins):
    got = {}

    def worker(job, meta, cfg, login, lab):
        got[meta["account"]] = Path(login.folder, box_login.NAME).read_text()
        raise box.BoxError("far enough")
    w.mp.setattr(box, "worker", worker)
    for repo in (w.a, w.b):
        with pytest.raises(box.BoxError, match="far enough"):
            job = jobs.new_job("x", "claude", cwd=repo, claude=w.claude)
            box_job.start(job, ["x"], {"cfg": config.load()}, env={})
    assert f"{MADE_UP}-work" in got["work"] and f"{MADE_UP}-conf" not in got["work"] and f"{MADE_UP}-conf" in got["main"]
    assert "refresh" not in "".join(got.values())


def test_box_login_folder_in_the_box(w, logins):
    b = type("B", (), {})()
    b.read, b.write, b.at, b.files, b.symlinks = [], [], [], {}, {}
    (logins / ".claude.json").write_text(json.dumps({"mcpServers": {"x": {"env": {"K": MADE_UP}}}, "own": 1}))
    box_login.add(b, {"id": "j", **accounts.fields("work"), "cwd": w.a}, box_login.Login("j", None, "work"))
    assert json.loads(b.files[str(logins / ".claude.json")])["own"] == 1 and MADE_UP not in "".join(b.files.values())
    assert b.symlinks[str(logins / "projects")] == str(w.main / "projects") and b.symlinks[str(logins / "settings.json")]
    assert b.symlinks[str(logins / box_login.NAME)] == f"{box_login.INSIDE}/{box_login.NAME}"
    assert not any(str(w.home) in p for p in b.read + b.write) and str(w.main / box_login.NAME) not in b.symlinks


def test_box_login_renewed_per_account(w, logins):
    end, told = time.time() + 10, []
    login(logins, end), login(w.main, end)
    w.mp.setattr(logs, "write", lambda text, **kw: told.append(text))
    one, two = box_login.Login("a", w.claude, "work"), box_login.Login("b", w.claude, "main")
    assert one.renew() and two.renew() and not one.renew() and not two.renew()         # one try each, neither forgets the other's
    assert [s["env"][VAR] for s in w.starts()] == [str(logins), str(w.main)]
    assert "account work" in told[0] and accounts.sign_in("work") in told[0] and "account main" in told[1] and MADE_UP not in "".join(told)
    assert all(len(t) <= logs.MSG_CHARS for t in told)
    box_login.Login("c")._sweep()                   # the locks of renewals are no dead runner's
    assert sorted(p.name for p in (w.tmp / "memory").glob("renew*")) == ["renew-work.lock", "renew.lock"]


def test_hidden_from_the_box(w):
    at = w.two()
    for p in (at, at / ".credentials.json", w.home / "accounts.json", w.home / "accounts"):
        assert box.secret(str(p)), p


def test_hidden_from_the_stores_import(w, logins):
    """The import names the accounts' folder as one entry that stays: no login is read, hashed or copied, and none stops it."""
    (logins / "sessions").mkdir()
    (logins / "sessions" / "any-name").write_text("x")
    ls = store_files.listing(str(w.home))
    mine = {p: (f.fate, f.sha) for p, f in ls.files.items() if p.startswith("accounts")}
    assert mine == {"accounts": ("file", None), "accounts.json": ("file", None), "accounts.lock": ("file", None)}
    assert not [p for p in ls.unknown if p.startswith("accounts")]


def test_hidden_from_panes_and_workers(w):
    at, other = w.two(), w.add("spare")

    def deny(argv_or_text):
        text = argv_or_text if isinstance(argv_or_text, str) else argv_or_text[argv_or_text.index("--settings") + 1]
        return set(json.loads(text)["permissions"]["deny"])
    work = [deny(termlaunch.describe(w.a, 1)["command"]["argv"]), deny(eureka_launch.command(w.a)),
            deny(worker_sandbox.worker_settings(repo=w.a, meta={"id": "j", **accounts.fields("work"), "cwd": w.a}))]
    for d in work:
        for p in (w.home / "accounts.json", other, at / ".credentials.json", w.main / ".credentials.json", w.main / ".claude.json"):
            assert {f"Read(/{p})", f"Edit(/{p})", f"Bash(*{p}*)"} <= d, p
        assert f"Read(/{at}/**)" not in d and f"Read(/{at})" not in d          # it reads its own skills there
    main = deny(termlaunch.describe(w.b, 1)["command"]["argv"])
    assert {f"Read(/{at}/**)", f"Read(/{other}/**)", f"Bash(*{at}*)"} <= main


# --- P7: the commands ----------------------------------------------------------------------------------------------------------------------
def test_commands_list(w, capsys):
    w.mp.setattr(cli_account, "only_ve", lambda: (_ for _ in ()).throw(OrchestratorError("no")))
    assert cli.main(["account", "list"]) == 0 and "one Claude account, main" in capsys.readouterr().out
    assert not list(w.home.glob("accounts*"))
    w.ve()
    at = w.two()
    (at / ".claude.json").write_text(json.dumps({"hasCompletedOnboarding": True, "oauthAccount": {"emailAddress": "person@example.invalid"}}))
    capsys.readouterr()
    cli.main(["account", "list"])
    out = capsys.readouterr().out
    assert "person@example.invalid" in out and f"used by {w.a}" in out and f"sign-in: {accounts.sign_in('work')}" in out and "trust of" in out
    w.mp.setattr(cli_account, "only_ve", lambda: (_ for _ in ()).throw(OrchestratorError("no")))
    cli.main(["account", "list", "--json"])
    out = capsys.readouterr().out
    assert "example.invalid" not in out and [r["name"] for r in json.loads(out)["accounts"]] == ["main", "work"]


def test_commands_add(w, capsys):
    key = "Zz9" * 9
    servers = {"lab": {"command": "/bin/lab", "args": ["--token", "short", f"--key={key}", key, "/bin/plain"], "env": {"LAB_KEY": key}, "odd": key},
               "net": {"type": "http", "url": f"https://x.invalid/?k={key}", "headers": {"Authorization": key}}}
    w.user_file.write_text(json.dumps({"mcpServers": servers}))
    at = w.add()
    out = capsys.readouterr().out
    assert at.stat().st_mode & 0o777 == 0o700 and os.readlink(at / "projects") == str(w.main / "projects")
    assert json.loads((w.home / "accounts.json").read_text())["main"] == {"set": str(w.main)}
    assert key not in out and "short" not in out and "<LAB_KEY>" in out and "/bin/plain" not in out and "left out" in out and "sign in" in out
    assert cli.main(["account", "add", "work"]) == 2
    (w.home / "accounts" / "left").mkdir()
    (w.home / "accounts" / "left" / "file").write_text("x")
    assert cli.main(["account", "add", "left"]) == 2 and "left" not in json.loads((w.home / "accounts.json").read_text())["accounts"]


def test_commands_add_leaves_keys_out(w, capsys):
    """Only what is known to be harmless is printed; each thing left out is named."""
    key, url = "MADEUPKEY0123456789abcdef", "https://mcp.example.invalid"
    servers = {
        "http": {"type": "http", "url": f"{url}/s/{key}/mcp"}, "short": {"type": "http", "url": f"{url}/hunter"}, "plain": {"type": "http", "url": url},
        "host": {"type": "http", "url": f"https://{key}.example.invalid"}, "user": {"type": "http", "url": "https://hunter:hunter@mcp.example.invalid"},
        "remote": {"command": "npx", "args": ["-y", "mcp-remote@1.2", f"{url}/{key}"]},
        "header": {"command": "npx", "args": ["--header", "Authorization: Bearer hunter/key"]},
        "word": {"command": "npx", "args": ["-y", "@made/up", "--port", "hunter", "hunter", "-phunter", "--db=hunter"]},
        "after": {"command": "npx", "args": ["--token", "hunter"]}, "path": {"command": "/bin/lab", "args": ["/hunter", "hunter"]},
        "line": {"command": "KEY=hunter lab"}, "odd": {"command": ["hunter"], "url": ["hunter"], "type": "Hunter hunter", "args": "hunter"}}
    w.user_file.write_text(json.dumps({"mcpServers": servers}))
    w.add()
    text = capsys.readouterr().out
    assert key not in text and "hunter" not in text and key.lower() not in text
    lines = text.splitlines()
    of = {n: lines[i:i + 2] for n in servers for i, x in enumerate(lines) if f" --scope user {n} " in x}
    named = {n: rows[1].partition("left out, may be keys: ")[2] for n, rows in of.items()}
    assert named == {
        "http": "url path", "short": "url path", "plain": "", "host": "url", "user": "url path", "remote": "argument 3", "header": "argument 2",
        "word": "argument 4, argument 5, argument 6, argument 7 (--db)", "after": "argument 2", "path": "argument 1, argument 2", "line": "command",
        "odd": "command, url, type, args"}
    assert f'"{url}"' in of["plain"][0] and '"-y", "mcp-remote@1.2", "<argument 3>"' in of["remote"][0] and '"@made/up", "--port"' in of["word"][0]


def test_commands_remove(w, capsys):
    at = w.two()
    assert cli.main(["account", "remove", "work"]) == 2 and w.a in capsys.readouterr().err
    w.use("main", w.a)
    login(at)
    assert cli.main(["account", "remove", "work"]) == 2 and "Sign out first" in capsys.readouterr().err
    (at / box_login.NAME).unlink()
    job = jobs.new_job("x", "claude", cwd=w.a, starter_pid=os.getpid(), starter_start=jobs.proc_start(os.getpid()))
    job.update(account="work")
    assert cli.main(["account", "remove", "work"]) == 2 and "runs on" in capsys.readouterr().err
    job.update(status="done")
    assert cli.main(["account", "remove", "main"]) == 2
    assert cli.main(["account", "remove", "work"]) == 0
    assert not at.exists() and (w.main / "skills").is_dir() and (w.main / "projects").is_dir()
    assert termlaunch.describe(w.a, 1)["command"]["env"][VAR] == str(w.main)


def test_commands_token_reported(w, capsys):
    w.two()
    (w.main / "settings.json").write_text(json.dumps({"env": {accounts.TOKEN: MADE_UP}}))
    capsys.readouterr()
    cli.main(["account", "list"])
    out = capsys.readouterr().out
    assert f"{accounts.TOKEN} is set in {w.main / 'settings.json'}" in out and MADE_UP not in out


def test_commands_doctor_rows(w):
    rows = []
    cli_account.doctor_rows(w.claude, lambda *r: rows.append(r), True)
    assert [r[1] for r in rows] == ["login"] and "· conf ·" in rows[0][2]
    w.two()
    rows.clear()
    cli_account.doctor_rows(w.claude, lambda *r: rows.append(r), True)
    assert [(r[0], r[1]) for r in rows] == [("OK", "login main"), ("OK", "login work")] and "· work ·" in rows[1][2] and "@" not in str(rows)
    (w.home / "accounts.json").write_text("{")
    rows.clear()
    cli_account.doctor_rows(w.claude, lambda *r: rows.append(r), True)
    assert [r[0] for r in rows] == ["FAIL"]


def test_default_new_repositories(w):
    w.add()
    assert accounts.start_for(w.a) == "main"                    # seen now, on the default of now
    repoid.meet(w.b)                                            # known, never started
    assert cli.main(["account", "use", "work", "--default"]) == 0
    assert accounts.for_repo(w.a) == "main" and accounts.for_repo(w.b) == "main"
    new = w.repo("new")
    assert accounts.start_for(new) == "work"
    assert cli.main(["account", "use", "main", "--default"]) == 0
    assert accounts.for_repo(new) == "work"


def test_no_secret_in_what_is_written(w, logins, capsys):
    (logins / ".claude.json").write_text(json.dumps({"oauthAccount": {"emailAddress": "person@example.invalid"}}))
    w.pane(w.a), w.job(w.a)
    (logins / "projects").unlink()
    (logins / "projects").mkdir()
    texts = [str(e.value) for e in [pytest.raises(OrchestratorError, jobs.new_job, "x", "claude", cwd=w.a)]]
    for p in w.home.rglob("*"):
        if p.is_file() and not p.is_symlink() and not str(p).startswith(str(logins)):
            texts.append(p.read_text(errors="replace"))
    assert len(texts) > 3 and not [t[:200] for t in texts if MADE_UP in t or "refresh-" in t or "example.invalid" in t]


# --- P8: one source ----------------------------------------------------------------------------------------------------------------------------
# rightful texts, by module and name: deny rules and lists of hidden or protected places
TEXTS = {("box.py", "SECRET_HOME"), ("box_check.py", "leaks"), ("worker_sandbox.py", "relay_rules"), ("termguard.py", "protected")}
HOME_CALLS = re.compile(r"expanduser|\bhome\(\)|\busers\(\)|HOME\b")


def finds(source, module):
    """[(line, name of the function or constant, text)] of what reads the variable or builds the folder's path."""
    tree_, out = ast.parse(source), []

    def visit(node, name):
        body = getattr(node, "body", None)
        if isinstance(body, list) and body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
            node.body = body[1:]                                # a docstring
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            name = node.name
        elif isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name) and name == "":
            name = node.targets[0].id
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            v = node.value
            if "CLAUDE_CONFIG_DIR" in v or re.match(r"(~|\$HOME|\$\{HOME\})/\.claude(/|\.json|$)", v) or name == "SECRET_HOME" and v == ".claude":
                out.append((node.lineno, name, v))
        if isinstance(node, (ast.Call, ast.BinOp)):
            parts = [n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
            if any(re.match(r"\.claude(/|\.json|$)", p) for p in parts) and HOME_CALLS.search(ast.unparse(node)):
                out.append((node.lineno, name, "a path from the home folder"))
        for child in ast.iter_child_nodes(node):
            visit(child, name)
    visit(tree_, "")
    return out


def test_one_source():
    found = {}
    for p in sorted((ROOT / "ccbridge").glob("*.py")):
        if p.name != "accounts.py":
            for line, name, text in finds(p.read_text(encoding="utf-8"), p.name):
                found.setdefault((p.name, name), []).append((line, text))
    assert {k: v for k, v in found.items() if k not in TEXTS} == {}, "ask ccbridge/accounts.py for Claude Code's folder"


@pytest.mark.parametrize("bad", ['import os\ndef f():\n    return os.environ.get("CLAUDE_CONFIG_DIR")', 'X = os.path.expanduser("~/.claude")',
                                 'def f():\n    return Path.home() / ".claude" / "projects"', 'def f():\n    return os.path.join(os.path.expanduser("~"), ".claude.json")'])
def test_one_source_guard_sees(bad):
    assert finds(bad, "x.py")


def test_one_source_guard_lets_a_checkout_be():
    assert finds('def f(repo):\n    """CLAUDE_CONFIG_DIR"""\n    return os.path.join(repo, ".claude", "rules")', "x.py") == []
