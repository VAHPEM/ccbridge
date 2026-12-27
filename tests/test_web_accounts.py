# -*- coding: utf-8 -*-
"""The Claude account of each repository in the app (`webterm_accounts`, term_accounts.js): what a login may read, who may change it, the preview, the change,
and the pages. The world of tests/test_account_limits.py: invented accounts, folders and logins, a made-up Claude Code and beacon. The endpoint
is asked through a real board and terminal server on this test's own sockets; the pages run in node with tests' fake DOM."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from board_http import BoardConnection, serve
from eureka_page_js import PJS
from test_account_limits import Limits, ended, one, two, w  # noqa: F401 - fixtures
from test_account_panes import api
from test_accounts import ROOT, VAR, tmp_path, wait  # noqa: F401 - tmp_path: the short one
from test_web_terminal import run_node

from ccbridge import (accountlimit, accounts, boardsock, cli_account, config, deskapp, eureka_pane, machine_local, orch_base, orch_ident, proctree, repoid, stopall,
                      tasks, termaccount, termauth, termrestart, termsess, webask, webterm, webterm_eurekas)

WEB = Path(__file__).resolve().parent.parent / "ccbridge" / "web"
NODE = __import__("shutil").which("node")
EMAIL = "person@example.invalid"
node = pytest.mark.skipif(NODE is None, reason="node not installed")


class Page:
    """Requests to `/api/term/accounts` with the window's login (`login`), or another one."""

    def __init__(self, w, request):
        w.mp.setattr(orch_ident, "worker_above", lambda *a: False)
        w.mp.setattr(orch_base, "refuse_inside_worker", lambda: None)
        w.mp.setattr(webterm, "repos", lambda root: [{"key": repoid.pane_id(r), "name": os.path.basename(r), "path": os.path.realpath(r)}
                                                     for r in self.listed])
        self.listed = [w.a, w.b]
        (w.tmp / "runs").mkdir(exist_ok=True)
        serve(w.tmp / "runs", request.addfinalizer)
        self.w, self.login = w, termauth.new_login(accounts=True)

    def ask(self, body=None, login=True, path="/api/term/accounts"):
        c = BoardConnection(timeout=60)
        head = {boardsock.LOGIN: self.login if login is True else login} if login else {}
        c.request("GET" if body is None else "POST", path, None if body is None else json.dumps(body), head)
        r = c.getresponse()
        text = r.read().decode()
        c.close()
        return r.status, json.loads(text)

    def look(self):
        status, doc = self.ask()
        assert status == 200, doc
        return doc

    def key(self, repo):
        return repoid.pane_id(repo)

    def preview(self, name, *repos):
        status, doc = self.ask({"account": name, "repos": [self.key(r) for r in repos]})
        assert status == 200, doc
        return doc

    def press(self, name, *repos, **more):
        seen = self.preview(name, *repos)
        body = {"account": name, "repos": [r["key"] for r in seen["repos"]], "confirm": name, "id": seen["id"],
                "jobs": [j["id"] for r in seen["repos"] for j in r.get("waiting", ())]}
        status, doc = self.ask({**body, **more})
        assert status == 200, doc
        return doc["repos"]


@pytest.fixture
def page(w, request):  # noqa: F811
    return Page(w, request)


def state(w):  # noqa: F811
    return (w.home / "accounts.json").read_bytes()


# --- P1: GET -------------------------------------------------------------------------------------------------------------------
def test_get_needs_a_login(page):
    for login in (None, "0" * 64):
        assert page.ask(login=login) == (401, {"error": "locked"})
    assert page.ask(login=termauth.new_login())[0] == 200          # any login may read


def test_get_accounts_states_and_repositories(page):
    page.w.use("work", page.w.a)
    doc = page.look()
    assert doc["several"] is True and [(a["name"], a["repos"], a["default"]) for a in doc["accounts"]] == [("main", ["beta"], True), ("work", ["alpha"], False)]
    assert [(r["name"], r["account"], r["changing"]) for r in doc["repos"]] == [("alpha", "work", 0), ("beta", "main", 0)]
    assert [a["state"] for a in doc["accounts"]] == ["unknown", "unknown"]


def test_get_says_what_an_account_misses(page):
    w = page.w  # noqa: F811
    (w.work / ".credentials.json").unlink()
    work = page.look()["accounts"][1]
    assert work["state"] == "missing" and work["missing"] == [{"what": "not signed in", "command": accounts.sign_in("work")}]
    w.ready(w.work)
    w.use("work", w.a)
    p = w.work / ".claude.json"
    p.write_text(json.dumps({**json.loads(p.read_text()), "projects": {}}))
    work = page.look()["accounts"][1]
    assert work["state"] == "unknown" and work["missing"][0]["what"].startswith("alpha: ") and work["missing"][0]["command"].startswith(f"cd {w.a} && {VAR}=")


def test_get_says_the_limit_of_each_account(page):
    w = page.w  # noqa: F811
    t = w.at_limit(w.task(w.a))
    w.file(accounts={accounts.ident("work"): {"back": time.time() - 5}})
    main, work = page.look()["accounts"]
    assert main["state"] == "limit" and abs(main["until"] - w.until) < 1 and (work["state"], work["until"]) == ("ready", None)
    w.file(accounts={accounts.ident("work"): {"gone": time.time() - 5}})
    assert page.look()["accounts"][1]["state"] == "limit" and t


def test_get_counts_panes_that_still_change(page):
    w = page.w  # noqa: F811
    w.open(w.a)
    assert page.look()["repos"][0]["changing"] == 0
    w.use("work", w.a)
    row = page.look()["repos"][0]
    assert (row["changing"], row["held"]) == (1, "")
    (w.work / ".credentials.json").unlink()
    assert "not ready" in page.look()["repos"][0]["held"]


def test_get_with_a_broken_state(page):
    (page.w.home / "accounts.json").write_text("{")
    doc = page.look()
    assert "cannot be read" in doc["why"] and doc["accounts"] == [] and page.ask({"account": "main", "repos": ["x"]})[0] == 409


def test_get_with_one_account(one, request):  # noqa: F811
    one.ready(one.main)
    doc = Page(one, request).look()
    assert doc["several"] is False and [a["name"] for a in doc["accounts"]] == ["main"] and doc["accounts"][0]["email"] == EMAIL
    assert not (one.home / "accounts.json").exists()


def test_email_only_in_the_answer(page, capsys):
    """It is read live; nothing under ccbridge's home, no other answer, no output and no error has it."""
    w = page.w  # noqa: F811
    assert [a["email"] for a in page.look()["accounts"]] == [EMAIL] * 2
    p = w.work / ".claude.json"
    p.write_text(p.read_text().replace(EMAIL, "other@example.invalid"))
    assert page.look()["accounts"][1]["email"] == "other@example.invalid"           # live, no cache
    page.press("work", w.a)
    w.items()
    w.mp.setattr(machine_local, "_out", lambda *a, **kw: "")        # no look at this machine's own services
    for path in ("/machine.json", "/home.json", "/api/home.json", "/api/machine.json", "/api/runs.json"):
        c = BoardConnection(timeout=60)
        c.request("GET", path)
        assert b"example.invalid" not in c.getresponse().read(), path
        c.close()
    own = {str(w.work / ".claude.json"), str(w.main / ".claude.json")}
    for f in w.home.rglob("*"):
        if f.is_file() and str(f) not in own:
            assert b"example.invalid" not in f.read_bytes(), f
    p.write_text('{"oauthAccount": {"emailAddress": ["x@example.invalid"')
    assert "example.invalid" not in json.dumps([page.look()["accounts"][1], page.ask({"account": "work", "repos": ["x"]})])
    assert "example.invalid" not in "".join(capsys.readouterr())


# --- P2: who may POST ----------------------------------------------------------------------------------------------------------
def refused(page, login):
    before = state(page.w)
    body = {"account": "work", "repos": [page.key(page.w.a)]}
    for more in ({}, {"confirm": "work", "id": accounts.ident("work"), "jobs": []}):
        status, doc = page.ask({**body, **more}, login=login)
        assert status == 403 and "window" in doc["error"] and state(page.w) == before
    assert page.ask(login=login)[0] == 200                        # it reads all the same


def test_login_of_the_window_alone_may_post(page):
    w = page.w  # noqa: F811
    refused(page, termauth.new_login())                           # as an older one: no mark
    refused(page, termauth.new_login(ttl=60))                     # `eureka_pane`, `app dial`
    refused(page, termauth.new_login(ttl=60, accounts=True))
    assert page.ask({"account": "work", "repos": [page.key(w.a)]})[0] == 200
    termauth.revoke(page.login)
    assert page.ask({"account": "work", "repos": [page.key(w.a)]})[0] == 401


def test_login_mark_outlives_a_renewal(page):
    p = w_logins(page.w)
    doc = json.loads(p.read_text())
    p.write_text(json.dumps({k: dict(v, exp=time.time() + 60) for k, v in doc.items()}))
    assert termauth.renew(page.login) and termauth.may_switch(page.login)
    doc = json.loads(p.read_text())
    p.write_text(json.dumps({k: dict(v, exp=time.time() - 1) for k, v in doc.items()}))
    assert not termauth.may_switch(page.login)


def w_logins(w):  # noqa: F811
    return w.home / "term" / "logins.json"


def test_login_of_eureka_and_dial_has_no_mark(page):
    """The two other makers do not ask for the mark, and what they make is refused."""
    for name in ("eureka_pane.py", "boarddial.py"):
        text = (Path(ROOT) / "ccbridge" / name).read_text()
        assert text.count("new_login(") == text.count("new_login(ttl=LOGIN_TTL)") + text.count("new_login(ttl=termauth.MAX_AGE)")
    refused(page, termauth.new_login(ttl=termauth.MAX_AGE))


@pytest.mark.parametrize("who", ["pane", "eureka", "worker", "reqbg", "chat"])
def test_login_made_by_another_has_no_mark(page, who):
    """The window's process with one of these above it: `refuse_inside_worker` lets some of them pass, the strict check none."""
    w = page.w  # noqa: F811
    w.mp.undo()
    for k, v in (("HOME", w.user), ("CCBRIDGE_HOME", w.home), (VAR, w.main)):
        w.mp.setenv(k, str(v))
    w.mp.delenv("CLAUDECODE", raising=False)
    orch_ident.forget()
    w.mp.setattr(orch_base, "refuse_inside_worker", lambda: None)
    w.mp.setattr(cli_account, "refuse_inside_worker", lambda: None)
    w.mp.setattr(deskapp.orchestrator, "refuse_inside_worker", lambda: None)
    w.mp.setattr(webask, "refusal", lambda pid: None)              # the check of `account use` alone
    w.mp.setattr(orch_ident, "worker_above", lambda *a: who in ("worker", "reqbg"))
    w.mp.setattr(orch_ident, "_workerish", lambda: False)
    w.mp.setattr(orch_ident, "_pane_caller", lambda: ("alpha/p1" if who == "pane" else "alpha/eureka", w.a, "t") if who in ("pane", "eureka") else None)
    if who == "chat":
        w.mp.setenv(orch_ident.ENV, "app:chat")
    assert deskapp.is_ve() is False
    login = deskapp.mint(None, True)                               # also when it says of itself that it is Ve's
    assert termauth.still_valid(login) and not termauth.may_switch(login)
    for v in (orch_ident.ENV,):
        w.mp.delenv(v, raising=False)
    orch_ident.forget()
    w.mp.setattr(orch_ident, "_pane_caller", lambda: None)
    w.mp.setattr(orch_ident, "worker_above", lambda *a: False)
    assert deskapp.is_ve() is True and termauth.may_switch(deskapp.mint(None, True)) and not termauth.may_switch(deskapp.mint())


MAKER = """import json, os, subprocess, sys
if len(sys.argv) > 1:                       # nothing above it but init, as a click on the icon
    if os.fork():
        os._exit(0)
    os.setsid()
    if os.fork():
        os._exit(0)
    env = {k: v for k, v in os.environ.items() if k != sys.argv[1]}
    subprocess.run([sys.executable, __file__], env=env)
    os._exit(0)
from ccbridge import deskapp
ve = deskapp.is_ve()
said = json.dumps([ve, deskapp.mint(None, ve)])
open(os.environ["SAID"] + ".new", "w").write(said)
os.replace(os.environ["SAID"] + ".new", os.environ["SAID"])
__import__("time").sleep(float(os.environ.get("STAY", 0)))
"""


def test_login_made_in_a_real_pane(page):
    """Real processes: the same program makes its login in a pane's shell, and as a program of the desktop. Only the second may change an account."""
    w = page.w  # noqa: F811
    script = w.tmp / "maker.py"
    script.write_text(MAKER)
    env = {"PATH": os.environ["PATH"], "HOME": str(w.user), "CCBRIDGE_HOME": str(w.home), VAR: str(w.main), "PYTHONPATH": str(ROOT)}
    in_pane, outside = w.tmp / "in-pane", w.tmp / "outside"
    termsess.start(page.key(w.a), w.a, 0, command=lambda repo, pane, **kw: {
        "argv": [sys.executable, str(script)], "cwd": repo, "env": {**env, "SAID": str(in_pane), "STAY": "30"}})
    subprocess.run([sys.executable, str(script), proctree.TAG_VAR], env={**env, "SAID": str(outside)}, check=True, timeout=30)
    try:
        wait(in_pane.exists)
        wait(outside.exists)
        ve, login = json.loads(in_pane.read_text())
        assert ve is False and termauth.still_valid(login)
        refused(page, login)
        ve, login = json.loads(outside.read_text())
        assert ve is True and page.ask({"account": "work", "repos": [page.key(w.a)]}, login=login)[0] == 200
    finally:
        termsess.stop(page.key(w.a), 0)


def test_login_of_a_window_that_a_pane_opened(page, monkeypatch):
    """`desktop_env` takes a pane's marks away and `ccbridge app` ends soon: what it saw goes with the window, which can only lose by it."""
    seen = {}
    with monkeypatch.context() as mp:
        mp.setattr(deskapp, "python", lambda: sys.executable)
        mp.setattr(deskapp, "desktop_env", lambda: {})
        mp.setattr(deskapp.subprocess, "Popen", lambda argv, env=None, **kw: seen.update(env=env))
        for ve in (False, True):
            mp.setattr(deskapp, "is_ve", lambda ve=ve: ve)
            deskapp.start_window()
            assert (deskapp.NOT_VE in seen["env"]) is not ve
    monkeypatch.setattr(cli_account, "_is_ve", lambda: True)
    monkeypatch.setattr(webask, "refusal", lambda pid: None)
    assert deskapp.is_ve() is True
    monkeypatch.setenv(deskapp.NOT_VE, "1")
    assert deskapp.is_ve() is False


# --- P3: the preview and the change ----------------------------------------------------------------------------------------------
def test_preview_tells_what_will_happen(page):
    w = page.w  # noqa: F811
    waits, works = w.at_limit(w.task(w.a, "Waits")), w.task(w.a, "Works")
    w.open(w.a, 1)
    w.open(w.a, 2)
    w.act(w.a, 2, state="working", event="prompt")
    w.open(w.a, 7)
    api(w)
    before = state(w)
    doc = page.preview("work", w.a, w.b)
    a, b = doc["repos"]
    assert doc["preview"] is True and doc["id"] == accounts.ident("work") and state(w) == before
    assert (a["name"], a["from"], a["refused"], a["also"], a["stay"]) == ("alpha", "main", "", [], "")
    assert a["panes"] == {"idle": 1, "busy": 1, "api": 1}
    assert a["waiting"] == [{"id": waits.last_job.id, "title": "Waits"}] and a["working"] == [{"title": "Works"}]
    assert (b["panes"], b["waiting"], b["working"]) == ({"idle": 0, "busy": 0, "api": 0}, [], [])
    assert not ended(waits.last_job) and not ended(works.last_job)


def test_preview_says_when_waiting_jobs_stay(page):
    w = page.w  # noqa: F811
    w.at_limit(w.task(w.a))
    w.mp.setattr(stopall, "stopped", lambda: True)
    w.mp.setattr(stopall, "line", lambda *a, **kw: "Stop all is on")
    assert page.preview("work", w.a)["repos"][0]["stay"] == "Stop all is on"


def test_preview_names_a_second_folder_of_the_repository(page):
    """Two clones of one origin are one repository: the other one changes too, and the question says so."""
    w = page.w  # noqa: F811
    w.mp.setattr(accounts, "key", lambda repo: "same")
    assert [r["also"] for r in page.preview("work", w.a)["repos"]] == [["beta"]]


def test_preview_names_a_second_folder_whose_panes_stay(page):
    """The other folder is not trusted on the new account: `termaccount.look` holds its panes, so the question does not say that they go over."""
    w = page.w  # noqa: F811
    repoid.meet(w.a)
    repoid.meet(w.b)
    repoid.join(w.b, w.a)
    user = w.work / ".claude.json"
    doc = json.loads(user.read_text())
    doc["projects"].pop(os.path.realpath(w.b))
    user.write_text(json.dumps(doc))
    w.open(w.a, 1)
    w.open(w.b, 1)
    w.open(w.b, 2)
    row, = page.preview("work", w.a)["repos"]
    assert row["panes"] == {"idle": 1, "busy": 0, "api": 0} and row["refused"] == ""
    held, = row["held"]
    assert (held["name"], held["panes"]) == ("beta", 2) and "trust" in held["why"]
    page.press("work", w.a)
    d = w.d(w.b, 1)
    assert termaccount.look(d, json.loads((d / "started.json").read_text()))[1] == "stays on its account: " + held["why"]      # what then happens


@node
def test_terminal_question_names_the_panes_that_stay():
    held = [{"name": "beta", "panes": 2, "why": "no trust"}, {"name": "gamma", "panes": 1, "why": "no trust"}]
    out = run_node(f"return require({json.dumps(os.path.join(WEB, 'accounts.js'))}).facts({json.dumps(facts(held=held))}, 'work');")
    assert "2 panes of beta stay on their account: no trust." in out and "1 pane of gamma stays on its account: no trust." in out


def test_post_changes_the_named_repositories_alone(page):
    w = page.w  # noqa: F811
    waits, works, other = w.at_limit(w.task(w.a, "Waits")), w.task(w.a, "Works"), w.at_limit(w.task(w.b, "Other"))
    old = waits.last_job
    got, = page.press("work", w.a)
    assert (got["name"], got["done"], got["moved"], got["notes"]) == ("alpha", True, 1, [])
    assert accounts.for_repo(w.a) == "work" and accounts.for_repo(w.b) == "main"
    assert ended(old) and not ended(works.last_job) and not ended(other.last_job)
    now = tasks.resolve(waits.id).last_job
    assert now.id != old.id and now.meta["account"] == "work"


def test_post_says_that_a_stopped_task_only_waits_in_the_queue(page):
    """Another job has the only slot: the freed task is queued. It is not counted as continued, and the answer says why."""
    w = page.w  # noqa: F811
    t = w.at_limit(w.task(w.a, "Waits"))
    w.task(w.b, "Works")
    old, cfg = t.last_job, config.load()
    w.mp.setattr(config, "load", lambda *a, **kw: dict(cfg, max_parallel=1))
    got, = page.press("work", w.a)
    now = tasks.resolve(t.id)
    assert ended(old) and now.status() == "queued" and now.last_job.id == old.id
    note, = got["notes"]
    assert got["done"] and got["moved"] == 0 and "waits in the queue" in note and "1 job(s) running" in note


def test_post_leaves_a_job_ve_has_not_seen(page):
    w = page.w  # noqa: F811
    late = w.at_limit(w.task(w.a))
    got, = page.press("work", w.a, jobs=[])
    assert got["done"] and got["moved"] == 0 and "was not on the list" in got["notes"][0] and not ended(late.last_job)


def test_post_one_refusal_undoes_no_other(page):
    w = page.w  # noqa: F811
    p = w.work / ".claude.json"
    doc = json.loads(p.read_text())
    doc["projects"].pop(os.path.realpath(w.a))
    p.write_text(json.dumps(doc))
    status, doc = page.ask({"account": "work", "repos": ["nowhere", page.key(w.a), page.key(w.b)], "confirm": "work", "id": accounts.ident("work"), "jobs": []})
    assert status == 200 and [(r["name"], r["done"]) for r in doc["repos"]] == [("", False), ("alpha", False), ("beta", True)]
    assert "not on the list" in doc["repos"][0]["refused"] and "trust" in doc["repos"][1]["refused"]
    assert accounts.for_repo(w.a) == "main" and accounts.for_repo(w.b) == "work"


def test_post_after_the_choice_is_written_says_what_failed(page):
    w = page.w  # noqa: F811

    def away(*a, **kw):
        raise RuntimeError("secret words")
    w.mp.setattr(accountlimit, "free", away)
    got, = page.press("work", w.a)
    assert got["done"] and "RuntimeError" in got["notes"][0] and "secret" not in json.dumps(got) and accounts.for_repo(w.a) == "work"


def test_post_for_a_name_that_was_used_again(page):
    """The account Ve was shown was removed and another one has its name now: compared by the id."""
    got, = page.press("work", page.w.a, id="0" * 16)
    assert not got["done"] and "another one" in got["refused"] and accounts.for_repo(page.w.a) == "main"


def test_post_takes_no_path_and_no_odd_body(page):
    w = page.w  # noqa: F811
    before, good = state(w), {"account": "work", "repos": [page.key(w.a)], "confirm": "work", "id": accounts.ident("work"), "jobs": []}
    for more in ({"account": "../work"}, {"account": "gone"}, {"account": None}, {"repos": []}, {"repos": w.a}, {"repos": [1]}, {"confirm": True},
                 {"confirm": "main"}, {"jobs": None}, {"id": None}, {"repos": [page.key(w.a)] * 2}):
        assert page.ask({**good, **more})[0] == 400, more
    assert page.ask({**good, "repos": [w.a]})[1]["repos"][0]["done"] is False           # a path is no key
    assert page.ask([])[0] == 400 and state(w) == before


def test_post_and_the_command_are_one_function(page, capsys):
    w, seen = page.w, []  # noqa: F811
    was = cli_account.switch
    w.mp.setattr(cli_account, "switch", lambda *a, **kw: seen.append(a[1:3]) or was(*a, **kw))
    page.press("work", w.a)
    out = w.switch("work", w.b, capsys)
    assert [n for _r, n in seen] == ["work"] * 2 and out.startswith(f"{w.b} uses work from its next start on")


# --- P6: what a restart began ----------------------------------------------------------------------------------------------------
def last(w, pane=1):  # noqa: F811
    return termrestart.last_restart(os.path.realpath(w.a), pane)


def shown_line(w, pane):  # noqa: F811
    termsess.stop(repoid.pane_id(w.a), pane)                       # its host then leaves what it showed
    text = termsess.replay(repoid.pane_id(w.a), pane)
    text = text if isinstance(text, bytes) else str(text).encode()
    return text[text.rfind(b"--- ccbridge "):]


def test_same_conversation_is_not_said_of_a_eureka_on_the_api(w):  # noqa: F811
    """It keeps its place at the switch; its later restart for new rules begins a new conversation, and log, pane and page say so."""
    w.open(pane=7)
    api(w)
    w.use("work", w.a)
    assert termrestart.marker(repoid.pane_id(w.a), 7)["moves"] is True             # the page's question before it
    w.label(pane=7, rules="0123456789abcdef")
    w.over(pane=7)
    e = last(w, 7)
    assert e["reason"].startswith("rules updated") and e["mode"] == "new"
    assert termrestart.marker(repoid.pane_id(w.a), 7)["moves"] is False
    line = shown_line(w, 7)
    assert b"new conversation" in line and b"same conversation" not in line


@pytest.mark.parametrize("pane", [1, 7])
def test_same_conversation_is_said_when_it_is(w, pane):  # noqa: F811
    w.open(pane=pane)
    w.label(pane=pane, rules="0123456789abcdef")
    w.over(pane=pane)
    assert last(w, pane)["mode"] == "resume" and b"same conversation" in shown_line(w, pane)


def test_same_conversation_is_not_said_when_it_had_gone(w):  # noqa: F811
    """No switch at all: the conversation is not there any more, so Claude Code begins one."""
    w.open(said=False)
    w.label(rules="0123456789abcdef")
    w.over()
    assert last(w)["mode"] == "new" and b"new conversation" in shown_line(w, 1)


def test_same_conversation_is_kept_when_the_start_failed(w):  # noqa: F811
    """started.json is still that of the pane's FIRST start, which says "new": the failed restart began nothing."""
    w.open()
    d, rec = w.d(w.a, 1), w.rec(w.a, 1)

    def refused(*a, **kw):
        raise termsess.TermError("not started: `ps` failed")
    w.mp.setattr(termsess, "start", refused)
    with pytest.raises(termsess.TermError):
        termrestart.restart(d, rec, "resume", "rules updated", 5)
    assert last(w)["mode"] == "resume"
    key = repoid.pane_id(w.a)
    termrestart.after_rename([(key, 1)], [w.a], w.a)
    assert last(w)["reason"] == "repo renamed" and last(w)["mode"] == "resume"


@node
def test_same_conversation_is_not_promised_by_the_question():
    """Restart, a new model and the Eureka page's Restart: each asks with what the server's `moves` says."""
    out = run_node("""
      const ask = async (moves, press) => {
        const rules = {stale: true, auto: false, waiting: null, busy: "", last: null, moves};
        const t = await H.boot({hash: "#/terminal/mast", panes: {mast: [null, {state: "running", exit_code: null, started: {model: null, effort: null}, rules}]}});
        await t.openAll();
        const c = t.cards()[0];
        press(t, c); await t.settle();
        return txt(t.dialog().findAll((e) => e.tagName === "P")[0]);
      };
      const restart = (t, c) => t.btn(c, "Restart").click();
      const model = (t, c) => { const s = c.findAll((e) => e.tagName === "SELECT")[0]; s.value = "fable"; s.dispatch("change"); };
      return {no: [await ask(false, restart), await ask(false, model)], yes: [await ask(true, restart), await ask(true, model)]};
    """)
    for text in out["no"]:
        assert "he conversation continues." in text and "new conversation" not in text
    for text in out["yes"]:
        assert "new conversation begins, on its repository's Claude account." in text and "continues" not in text


@node
def test_same_conversation_is_asked_again_when_the_account_changed_meanwhile():
    out = run_node("""
      const pane = (moves) => ({state: "running", exit_code: null, started: {model: null, effort: null},
        rules: {stale: true, auto: false, waiting: null, busy: "", last: null, moves}});
      const go = async (press) => {
      const t = await H.boot({hash: "#/terminal/mast", panes: {mast: [null, pane(false)]}});
      await t.openAll();
      const said = () => (t.dialog() ? txt(t.dialog().findAll((e) => e.tagName === "P")[0]) : null);
      const stops = () => t.ts.log.filter((l) => l.path === "/api/term/stop").length;
      press(t, t.cards()[0]); await t.settle();
      const r = {first: said()};
      t.ts.panes.mast[1] = pane(true);
      await t.answerDialog(true);
      r.second = said(); r.before = stops();
      await t.answerDialog(true); await t.openAll();
      r.after = stops();
      return r;
      };
      const model = (t, c) => { const s = c.findAll((e) => e.tagName === "SELECT")[0]; s.value = "fable"; s.dispatch("change"); };
      return [await go((t, c) => t.btn(c, "Restart").click()), await go(model)];
    """)
    for r in out:
        assert "he conversation continues." in r["first"] and "new conversation begins" in (r["second"] or "")
        assert (r["before"], r["after"]) == (0, 1)


@node
def test_same_conversation_of_a_new_model_is_left_alone_when_the_pane_changed_meanwhile():
    """After the yes to a new model: restarted with it already, ended, or no rules to read -> nothing is stopped, and it says so."""
    out = run_node("""
      const pane = (o) => Object.assign({state: "running", exit_code: null, started: {model: null, effort: null},
        rules: {stale: false, auto: false, waiting: null, busy: "", last: null, moves: false}}, o);
      const go = async (after) => {
        const t = await H.boot({hash: "#/terminal/mast", panes: {mast: [null, pane({})]}});
        await t.openAll();
        const c = t.cards()[0], s = c.findAll((e) => e.tagName === "SELECT")[0];
        s.value = "fable"; s.dispatch("change"); await t.settle();
        t.ts.panes.mast[1] = pane(after);
        await t.answerDialog(true); await t.settle();
        return {open: !!t.dialog(), stops: t.ts.log.filter((l) => l.path === "/api/term/stop").length, text: txt(c)};
      };
      return [await go({started: {model: "fable", effort: null}}), await go({state: "exited", exit_code: 0}), await go({rules: null}), await go({})];
    """)
    assert [(r["open"], r["stops"]) for r in out] == [(False, 0), (False, 0), (False, 0), (False, 1)]
    assert "already runs with it" in out[0]["text"] and "applies at the next start" in out[1]["text"]
    assert "Not restarted: its state could not be read" in out[2]["text"]
    assert not any("Restarting" in r["text"] for r in out[:3])


@node
def test_same_conversation_is_not_promised_on_the_eureka_page(w):  # noqa: F811
    w.open(pane=7)
    api(w)
    key = repoid.pane_id(w.a)

    def moves():
        return [r["moves"] for r in webterm_eurekas.rows(config.load(), key, w.a, {})]
    assert moves() == [False]
    w.use("work", w.a)
    assert moves() == [True]
    out = run_node(PJS + """
      const ask = async (o) => {
        const t = await boot([Object.assign({}, ROWS.p2, o)]);
        t.btn(t.card("pane 2"), "Restart").click(); await H.settle();
        return txt(t.by("tconfirm")[0]);
      };
      const meanwhile = async (rows) => {                      // the question is open; then the server says something else
        const t = await boot([Object.assign({}, ROWS.p2, {moves: false})]);
        const restarts = () => t.posts().filter((p) => p[0] === "/api/term/eureka").length;
        t.btn(t.card("pane 2"), "Restart").click(); await H.settle();
        t.rows = rows; t.v = "2";
        await t.answer(true); await H.settle();
        const r = {second: t.by("tconfirm").length ? txt(t.by("tconfirm")[0]) : "", before: restarts()};
        if (r.second) { await t.answer(true); await H.settle(); }
        return Object.assign(r, {after: restarts()});
      };
      return {asked: [await ask({moves: false}), await ask({moves: true}), await ask({moves: true, state: "exited"})],
        changed: await meanwhile([Object.assign({}, ROWS.p2, {moves: true})]), same: await meanwhile([Object.assign({}, ROWS.p2, {moves: false})]),
        gone: await meanwhile([])};
    """)
    assert "a new conversation begins" in out["changed"]["second"] and (out["changed"]["before"], out["changed"]["after"]) == (0, 1)
    assert out["same"] == {"second": "", "before": 1, "after": 1}
    assert out["gone"] == {"second": "", "before": 0, "after": 0}
    out = out["asked"]
    assert "the conversation continues." in out[0]
    for text in out[1:]:
        assert "a new conversation begins" in text and "continues" not in text and "same conversation" not in text


def test_same_conversation_of_the_eureka_restart_button(w):  # noqa: F811
    w.open(pane=7)
    api(w)
    w.use("work", w.a)
    w.mp.setattr(eureka_pane, "wait_reason", lambda real: None)
    n = len(w.starts())
    eureka_pane.server_restart(repoid.pane_id(w.a), w.a)
    wait(lambda: len(w.starts()) > n)
    assert last(w, 7)["mode"] == "new"


# --- P4: the Terminal tab --------------------------------------------------------------------------------------------------------
def accounts_doc(**more):
    """GET's answer for the harness' repositories ccbridge, mast and labhand."""
    rows = [{"key": k, "name": k, "path": f"/w/{k}", "account": "main", "changing": 0, "held": ""} for k in ("ccbridge", "mast", "labhand")]
    rows[1].update(account="work", changing=2)
    return {"several": True, "repos": rows, "accounts": [
        {"name": "main", "default": True, "email": EMAIL, "state": "limit", "missing": [], "until": None, "repos": ["ccbridge", "labhand"]},
        {"name": "work", "default": False, "email": "<b>x</b>", "state": "unknown", "missing": [], "until": None, "repos": ["mast"]},
        {"name": "spare", "default": False, "state": "missing", "missing": [{"what": "not signed in", "command": "claude auth login"}], "until": None, "repos": []}],
        **more}


def facts(name="ccbridge", **more):
    return {"key": name, "name": name, "path": f"/w/{name}", "from": "main", "refused": "", "also": [], "panes": {"idle": 1, "busy": 2, "api": 0},
            "waiting": [{"id": "j1", "title": "Waits"}], "stay": "", "working": [{"title": "Works"}], **more}


SERVER = """
  const DOC = %s, FACTS = %s, asked = [];
  const answer = {post: (b) => b.confirm ? {account: b.account, repos: b.repos.map((key) => ({key, name: key, done: true, moved: 1, notes: []}))}
    : {preview: true, account: b.account, id: "id-" + b.account, repos: b.repos.map((k) => Object.assign({}, FACTS, {key: k, name: k}))}, status: 200};
  const reply = (status, v) => ({status, ok: status === 200, headers: {get: () => null}, text: async () => JSON.stringify(v), json: async () => v});
  const accountsFetch = async (p, o) => {
    const body = o && o.body ? JSON.parse(o.body) : null;
    asked.push([(o && o.method) || "GET", p, body]);
    if (!body) return reply(DOC ? 200 : 404, DOC || {error: "no such path"});
    const v = answer.post(body);
    return reply(answer.status, v);
  };
  const posts = () => asked.filter((x) => x[0] === "POST").map((x) => x[2]);
"""

TERM = """
  const boot = (o) => H.boot(Object.assign({hash: "#/terminal/ccbridge"}, o));
  let t = null;
  const row = (name) => t.page().byClass("trepow").find((w) => txt(w.byClass("tn")[0]) === name);
  const acct = (name) => row(name).byClass("tacct")[0] || null;
  const menu = () => t.page().byClass("tacctm")[0] || null;
  const items = () => menu().byClass("tmi").map((b) => [b.textContent, !!b.disabled, b.getAttribute("aria-checked")]);
  const dlg = () => t.page().byClass("tacctd")[0] || null;
  const says = () => dlg().findAll((e) => e.tagName === "P" && !e.hasClass("hidden")).map(txt);
  const btn = (w) => dlg().findAll((e) => e.tagName === "BUTTON").find((b) => b.textContent === w);
"""


def term(body, doc, fact=None):
    return run_node(SERVER % (json.dumps(doc), json.dumps(fact or facts())) + TERM + body.replace("BOOT", "t = await boot({accounts: accountsFetch});"))




@node
def test_terminal_names_the_account_beside_the_repository():
    out = term("""BOOT
      return {names: ["ccbridge", "mast", "labhand"].map((n) => acct(n).textContent), title: acct("mast").getAttribute("title"),
        label: acct("mast").getAttribute("aria-label"), inLink: row("mast").byClass("trepo")[0].byClass("tacct").length, email: t.page().textContent.includes("@")};""", accounts_doc())
    assert out == {"names": ["main", "workchanging", "main"], "title": "Claude account: 2 panes still change to it",
                   "label": "Claude account of mast: work, 2 panes still change to it", "inLink": 0, "email": False}


@node
@pytest.mark.parametrize("doc", [accounts_doc(several=False), None, {"several": True}, {"several": False, "why": "x", "accounts": [], "repos": []}])
def test_terminal_with_one_account_shows_nothing_of_it(doc):
    assert term("BOOT return [t.page().byClass('tacct').length, t.page().byClass('trepow').length];", doc) == [0, 3]


@node
def test_terminal_menu_states_and_keys():
    out = term("""BOOT
      const o = {};
      acct("ccbridge").focus(); await t.key("ArrowDown");
      o.items = items(); o.open = acct("ccbridge").getAttribute("aria-expanded"); o.at = txt(t.doc.activeElement.childNodes[0]);
      o.asked = asked[asked.length - 1][1];
      await t.key("ArrowDown"); o.next = txt(t.doc.activeElement.childNodes[0]);
      await t.key("ArrowDown"); o.round = txt(t.doc.activeElement.childNodes[0]);
      await t.key("Escape"); o.gone = menu(); o.back = t.doc.activeElement === acct("ccbridge"); o.shut = acct("ccbridge").getAttribute("aria-expanded");
      acct("mast").click(); acct("labhand").click(); await t.settle();
      o.one = t.page().byClass("tacctm").length;
      acct("labhand").click(); await t.settle(); o.toggled = menu(); o.posts = posts().length;
      return o;""", accounts_doc())
    assert out["items"] == [["✓ mainat its limit, reset time not known", False, "true"], ["workready, limit not known", False, "false"],
                            ["sparenot ready: not signed in", True, "false"]]
    assert (out["open"], out["at"], out["next"], out["round"]) == ("true", "✓ main", "work", "✓ main")       # the one that cannot start is passed over
    assert out["asked"] == "/api/term/accounts?repo=ccbridge"
    assert (out["gone"], out["back"], out["shut"], out["one"], out["toggled"], out["posts"]) == (None, True, "false", 1, None, 0)


@node
def test_terminal_menu_disables_an_account_that_misses_this_repository():
    doc = accounts_doc()
    doc["repos"][0]["cannot"] = {"work": "ccbridge: start claude there once and trust the folder"}
    out = term("""BOOT acct("ccbridge").click(); await t.settle(); return items()[1];""", doc)
    assert out == ["worknot ready here: ccbridge: start claude there once and trust the folder", True, "false"]


@node
def test_terminal_asks_once_and_sends_what_it_showed():
    out = term("""BOOT
      const o = {};
      const pick = async (n) => { acct("ccbridge").click(); await t.settle(); menu().byClass("tmi")[n].click(); await t.settle(); };
      await pick(0); o.current = [dlg(), posts().length];
      await pick(1);
      o.says = says(); o.focus = txt(t.doc.activeElement); o.before = posts();
      await t.key("Escape"); o.cancelled = [dlg(), posts().length, t.doc.activeElement === acct("ccbridge")];
      await pick(1); btn("Use work").click(); btn("Changing…").click(); await t.settle();
      o.posts = posts().slice(2); o.closed = dlg(); o.confirms = t.confirms.length;
      return o;""", accounts_doc(), facts(also=["other"]))
    assert out["current"] == [None, 0]                              # the one it has: nothing to ask
    assert out["says"] == ["Use work for “ccbridge”?", "It uses main now.", "1 idle pane goes over within minutes, with a new conversation.",
                           "2 busy panes go over after their turn, with a new conversation.", "1 working job ends on the old account: Works.",
                           "1 waiting job is stopped and its task continued on work: Waits.", "Another folder of the same repository changes with it: other."]
    assert out["focus"] == "Cancel" and out["before"] == [{"account": "work", "repos": ["ccbridge"]}] and out["cancelled"] == [None, 1, True]
    assert out["posts"] == [{"account": "work", "repos": ["ccbridge"], "confirm": "work", "id": "id-work", "jobs": ["j1"]}]
    assert out["closed"] is None and out["confirms"] == 0


@node
def test_terminal_account_after_a_change_to_a_kept_repository_and_back():
    """A repository that comes back from the kept ones (term_keep.js) has its name, menu and question as before, and no old question with it."""
    out = term("""BOOT await t.openAll();
      const o = {}, to = async (k) => { await t.go("#/terminal/" + k); await t.openAll(); await t.settle(); };
      const pick = async (n) => { acct(n).click(); await t.settle(); menu().byClass("tmi")[1].click(); await t.settle(); };
      const all = () => t.page().byClass("tacctd").length, socks = () => t.WS.all.filter((w) => w.url.includes("repo=ccbridge&")).length;
      const first = socks();
      await pick("ccbridge"); o.asked = all();
      await to("mast"); o.away = [all(), acct("ccbridge").textContent, acct("mast").textContent];
      acct("mast").click(); await t.settle(); o.open = !!menu();
      await to("ccbridge"); o.back = [all(), menu(), socks() === first && first > 0, acct("ccbridge").textContent];
      await pick("ccbridge"); o.again = [all(), says()[0], txt(t.doc.activeElement)];
      btn("Use work").click(); await t.settle(); o.sent = posts().filter((b) => b.confirm).map((b) => b.repos); o.end = all();
      return o;""", accounts_doc())
    assert out == {"asked": 1, "away": [0, "main", "workchanging"], "open": True, "back": [0, None, True, "main"],
                   "again": [1, "Use work for “ccbridge”?", "Cancel"], "sent": [["ccbridge"]], "end": 0}


@node
def test_terminal_says_a_refusal_and_draws_no_markup():
    out = term("""BOOT
      const o = {}, pick = async () => { acct("ccbridge").click(); await t.settle(); menu().byClass("tmi")[1].click(); await t.settle(); };
      answer.post = (b) => ({preview: true, account: "work", id: "i", repos: [Object.assign({}, FACTS, {refused: "<img src=x>"})]});
      await pick(); o.refused = [says(), dlg().findAll((e) => e.tagName === "BUTTON").map(txt), dlg().findAll((e) => e.tagName === "IMG").length];
      btn("Close").click();
      const ok = {preview: true, account: "work", id: "i", repos: [FACTS]};
      answer.post = (b) => (b.confirm ? {account: "work", repos: [{key: "ccbridge", name: "ccbridge", done: false, refused: "it went away"}]} : ok);
      await pick(); btn("Use work").click(); await t.settle(); o.failed = [says(), dlg().findAll((e) => e.tagName === "BUTTON").map(txt)];
      btn("Close").click();
      answer.post = (b) => { if (b.confirm) { answer.status = 403; return {error: "Only the window"}; } return ok; };
      await pick(); btn("Use work").click(); await t.settle(); o.denied = says().slice(-1);
      return o;""", accounts_doc())
    assert out["refused"] == [["Use work for “ccbridge”?", "It cannot use work now: <img src=x>"], ["Close"], 0]
    assert out["failed"] == [["Use work for “ccbridge”?", "ccbridge: not changed: it went away"], ["Close"]] and out["denied"] == ["Only the window"]


def test_terminal_menu_gets_what_an_account_misses_in_one_repository(page):
    w = page.w  # noqa: F811
    p = w.work / ".claude.json"
    p.write_text(json.dumps({**json.loads(p.read_text()), "projects": {}}))
    rows = page.ask(path=f"/api/term/accounts?repo={page.key(w.a)}")[1]["repos"]
    assert list(rows[0]["cannot"]) == ["work"] and "trust the folder" in rows[0]["cannot"]["work"] and "cannot" not in rows[1]


# --- P5: "Needs you" and the Machine page ------------------------------------------------------------------------------------------
HOME = """
  const LIMIT = {id: "account_limit:1", kind: "account_limit", title: "The Claude account main is at its usage limit", why: "waiting", since: null, link: null, action: null,
    command: "ccbridge account use work", account: "main", until: null, repositories: [{name: "ccbridge", path: "/w/ccbridge", panes: 1, jobs: 1},
      {name: "mast", path: "/w/mast", panes: 0, jobs: 1}, {name: "gone", path: "/w/gone", panes: 0, jobs: 1}],
    accounts: [{name: "work", at_limit: null}, {name: "free", at_limit: false}, {name: "full", at_limit: true}]};
  const BROKEN = {id: "account_broken:1", kind: "account_broken", title: "broken", why: "x", since: null, link: null, command: "claude auth login", account: "work", repositories: ["/w/a"]};
  const A = require(W + "/accounts.js"), api = require(W + "/board_repo_dialog.js").makeApi(accountsFetch);
  t0.home = Object.assign(home(), {needs_you: [LIMIT, BROKEN]});
  const t = await boot({boot: {accounts: A, accountsApi: api}});
  const words = () => part(t, "needs").byClass("hbtn").map((b) => b.textContent);
  const btn = (w) => t.doc.body.findAll((e) => e.tagName === "BUTTON" && e.textContent === w)[0];
  const dlg = () => t.doc.body.byClass("tacctd")[0] || null;
  const ticks = () => dlg().findAll((e) => e.tagName === "INPUT");
"""


def home(body, doc=None):
    from test_web_home import PRELUDE
    js = PRELUDE + SERVER % (json.dumps(doc or accounts_doc()), json.dumps(facts())) + "(async () => {" + HOME + body + \
        "})().then((o) => { process.stdout.write(JSON.stringify(o)); process.exit(0); }, (e) => { console.error(e.stack); process.exit(1); });"
    r = subprocess.run([NODE, "-e", js], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-3000:]
    return json.loads(r.stdout)


@node
def test_needs_you_has_a_button_per_account_that_may_have_usage():
    assert home("return words();") == ["Use work", "Use free", "Copy command", "Copy command"]


@node
def test_needs_you_asks_with_a_tick_per_repository():
    out = home("""const o = {};
      btn("Use work").click(); await t.settle();
      o.ticks = ticks().map((x) => [x.type, x.checked, x.disabled]); o.names = dlg().byClass("tacctn").map((e) => e.textContent);
      o.gone = dlg().byClass("tderr").map((e) => e.textContent); o.focus = t.doc.activeElement.textContent; o.first = posts();
      const use = dlg().findAll((e) => e.textContent === "Use work" && e.tagName === "BUTTON")[0];
      for (const x of ticks()) { x.checked = false; x.dispatch("change"); }
      o.none = use.disabled; use.click(); await t.settle(); o.still = posts().length;
      ticks()[1].checked = true; ticks()[1].dispatch("change"); o.some = use.disabled;
      use.click(); await t.settle(); o.sent = posts().slice(1); o.closed = dlg();
      o.paths = JSON.stringify(posts()).includes("/w/");
      return o;""")
    assert out["ticks"] == [["checkbox", True, False]] * 2 and out["names"] == ["ccbridge", "mast"] and out["focus"] == "Cancel"
    assert out["gone"] == ["gone is not on the Terminal's list: use the command for it.", ""]
    assert out["first"] == [{"account": "work", "repos": ["ccbridge", "mast"]}] and (out["none"], out["still"], out["some"]) == (True, 1, False)
    assert out["sent"] == [{"account": "work", "repos": ["mast"], "confirm": "work", "id": "id-work", "jobs": ["j1"]}]
    assert out["closed"] is None and out["paths"] is False


@node
def test_needs_you_says_each_answer_and_keeps_one_refusal():
    out = home("""answer.post = ((was) => (b) => { const a = was(b); if (b.confirm) Object.assign(a.repos[0], {done: false, refused: "no trust"}); return a; })(answer.post);
      btn("Use free").click(); await t.settle();
      dlg().findAll((e) => e.textContent === "Use free" && e.tagName === "BUTTON")[0].click(); await t.settle();
      return dlg().byClass("tacctb")[0].childNodes.map((e) => e.textContent);""")
    assert out == ["ccbridge: not changed: no trust", "mast: changed, 1 task continued"]


@node
def test_needs_you_question_keys_and_leaving():
    out = home("""const o = {}, press = (k, more) => dlg().dispatch("keydown", Object.assign({key: k, target: t.doc.activeElement}, more || {}));
      btn("Use work").click(); await t.settle();
      press("Tab"); o.first = t.doc.activeElement === ticks()[0];
      press("Tab", {shiftKey: true}); o.last = t.doc.activeElement.textContent;
      press("Escape"); o.gone = dlg(); o.back = t.doc.activeElement.textContent;
      btn("Use work").click(); await t.settle(); await t.go("#/plans"); o.left = dlg();
      return o;""")
    assert out == {"first": True, "last": "Cancel", "gone": None, "back": "Use work", "left": None}


def test_needs_you_item_and_list_name_the_same_paths(page):
    """The page finds an item's repositories in GET's list by their paths."""
    w = page.w  # noqa: F811
    w.at_limit(w.task(w.a))
    item = next(x for x in w.items() if x["kind"] == "account_limit")
    assert {r["path"] for r in item["repositories"]} <= {r["path"] for r in page.look()["repos"]} and item["repositories"]


def machine(body, doc):
    from test_web_board import run_node
    from test_web_machine import PAGE
    return run_node(SERVER % (json.dumps(doc), json.dumps(facts())) + PAGE.replace("const DOC", "const MDOC").replace("clone(DOC)", "clone(MDOC)") + """
      const A = require(%s), api = require(%s).makeApi(accountsFetch);
      const t = await page(undefined, {accounts: A, accountsApi: api});
      const card = () => t.host.byClass("mach-svc")[1], rows = () => card().byClass("mach-s").map((r) => [r.getAttribute("data-state"), r.childNodes.slice(1, 4).map((e) => e.textContent), r.findAll((e) => e.tagName === "CODE").map((e) => e.textContent)]);
      """ % (json.dumps(str(WEB / "accounts.js")), json.dumps(str(WEB / "board_repo_dialog.js"))) + body)


@node
def test_machine_page_lists_the_accounts():
    doc = accounts_doc()
    doc["accounts"][0]["until"] = 1_800_000_000
    out = machine("""const o = {rows: rows(), head: card().childNodes[0].textContent, bold: card().findAll((e) => e.tagName === "B").length};
      const c = card().findAll((e) => e.tagName === "BUTTON"); c[0].click(); c[1].click(); await H.settle(); o.copied = t.copied; o.posts = posts().length;
      return o;""", doc)
    assert out["head"] == "Claude accounts" and out["posts"] == 0 and out["copied"] == ["claude auth login", "ccbridge account add NAME"]
    main, work, spare, step, add = out["rows"]
    assert main[0] == "warn" and main[1][0] == "main (default)" and main[1][1].startswith("at its limit until ") and main[1][2] == f"{EMAIL} · used by ccbridge, labhand"
    assert work == ["unknown", ["work", "ready, limit not known", "<b>x</b> · used by mast"], []] and out["bold"] == 5           # no markup from an email
    assert spare == ["down", ["spare", "not ready", "no repository uses it"], []] and step == [None, ["", "missing", "not signed in"], ["claude auth login"]]
    assert add == [None, ["Add account", "", "Run it in your own shell, with a name you choose."], ["ccbridge account add NAME"]]


@node
def test_machine_page_asks_only_while_it_is_seen():
    out = machine("""const o = {n: asked.length};
      await t.visibility(true); o.hidden = asked.length;
      await t.visibility(false); o.seen = asked.length;
      t.p.unmount(); await t.visibility(false); o.left = asked.length; return o;""", accounts_doc(several=False))
    assert out == {"n": 1, "hidden": 1, "seen": 2, "left": 2}


@node
def test_machine_page_without_a_login():
    out = machine("""await H.settle(); return card().byClass("mach-note")[0].textContent;""", None)
    assert out == "The accounts could not be read. Trying again."
