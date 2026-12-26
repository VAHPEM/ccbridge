# -*- coding: utf-8 -*-
"""The API refuses the account or its key: the job's task goes on with the subscription, and the API rests (`api_rest.py`). Real runners and relays,
a fake API, a made-up key: no real key, no real API."""
import json
import os
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from unittest import mock

import pytest

import store_both
from api_relay_world import KEY, USD, an_api_job, ask, machine, plain, until
from ccbridge import api_relay, api_relay_bill, api_rest, apiday, apikey, billing, cli, config, jobs, logs, orch_base, orch_board, tasks
from test_api_relay import api, relay, short  # noqa: F401 - fixtures
from test_api_relay import job as a_job  # noqa: F401 - the fixture `relay` asks for `job`
from test_api_share_limit import DETACH

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the relay is Linux's")
job = a_job
DAY = 24 * 3600
SECRET = "worker-text-4711"             # in each request: it must be in no record, line or log

CREDIT = (400, "invalid_request_error", "Your credit balance is too low to access the Anthropic API. Please go to Plans & Billing to upgrade or "
          "purchase credits.")
BAD_KEY = (401, "authentication_error", "invalid x-api-key")
NO_SPACE = (400, "invalid_request_error", "This API key is not scoped to a workspace, so this request must include the anthropic-workspace-id "
            "header to say which one it is for.")
NO_RIGHT = (403, "permission_error", "Your API key does not have permission to use the specified resource.")


def no(status, kind, text):
    return lambda h: h.json({"type": "error", "error": {"type": kind, "message": text}, "request_id": "req_1"}, status)


def answers(api, *each):  # noqa: F811
    """The fake API gives `each` in turn, then the last one for ever."""
    left = list(each)
    api.answer = lambda h: (left.pop(0) if len(left) > 1 else left[0])(h)


# Stands in for Claude Code: it asks until an answer is no 200, then it ends as Claude Code does at an API error, or stays (%(stay)r).
CLAUDE = r'''#!%(py)s
import http.client, json, os, signal, socket, subprocess, sys, time
hit = []
signal.signal(signal.SIGINT, lambda *a: hit.append(1))
s = json.loads(sys.argv[sys.argv.index("--settings") + 1])
said = []
if "ANTHROPIC_UNIX_SOCKET" in os.environ:
    token = subprocess.run(s["apiKeyHelper"], shell=True, capture_output=True, text=True).stdout.strip()
    while len(said) < 5 and (not said or said[-1] == 200):
        c = http.client.HTTPConnection("localhost")
        c.sock = socket.socket(socket.AF_UNIX)
        c.sock.connect(os.environ["ANTHROPIC_UNIX_SOCKET"])
        c.request("POST", "/v1/messages?beta=true", json.dumps({"x": %(secret)r}), {"x-api-key": token})
        r = c.getresponse()
        r.read()
        said.append(r.status)
end = time.time() + 60
while %(stay)r and said[-1] != 200 and time.time() < end and not hit:
    time.sleep(0.05)
bad = bool(said) and said[-1] != 200
print(json.dumps({"type": "result", "subtype": "success", "is_error": bad, "session_id": "s1", "result": json.dumps(said)}), flush=True)
sys.exit(bad)
'''


class Home:
    """A ccbridge home with a stored made-up key, the way to the fake API and API billing on."""

    def __init__(self, folder, tmp, api, monkeypatch):  # noqa: F811
        self.home, self.tmp, self.db = folder / "h", tmp, None
        self.home.mkdir()
        self.repo = folder / "w"
        self.repo.mkdir()
        monkeypatch.setenv("HOME", str(folder))
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(folder / "cc"))
        self.conf(api_billing=True, api_share=100, box="off", notify=False)
        machine(tmp, self.home, api, monkeypatch)
        monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda *a, **k: None)     # this process may be a job's
        monkeypatch.setattr(cli.orchestrator, "refuse_inside_worker", lambda *a, **k: None)
        self.mp = monkeypatch

    def conf(self, **new):
        p = self.home / "config.json"
        p.write_text(json.dumps(dict(json.loads(p.read_text()) if p.exists() else {}, **new)))

    def store_on(self):
        self.db = store_both.turn_on(self.home)
        for k, v in store_both.client_env().items():
            self.mp.setenv(k, v)

    def task(self, **more):
        extra = apiday.with_share(config.load(), more)
        return tasks.new_task("t", repo=str(self.repo), mode="beacon", workdir=str(self.repo), worktree=True, **extra)

    def ran(self, t=None, stay=False, **meta):
        """A job by the real runner, of task `t` -> the job after its end. Its billing is chosen as at every start."""
        prog = self.tmp / "claude"
        prog.write_text(CLAUDE % {"py": sys.executable, "stay": stay, "secret": SECRET})
        prog.chmod(0o755)
        t = t or self.task()
        fields = billing.for_job(config.load(), dict(t.data, **meta))
        j = jobs.new_job("t", "claude", cwd=str(self.repo), task=t.id, claude=str(prog), session_id="s1", permission_mode="auto", **fields)
        j.p("brief.md").write_text("x")
        t.add_job(j)
        t.update(status="active")
        if tasks.on():
            pid, end = jobs.spawn_runner(j), time.time() + 60           # the row must name its runner
            assert until(lambda: not jobs.pid_alive(pid, fresh=True), end - time.time())
        else:
            subprocess.run([*DETACH, sys.executable, "-m", "ccbridge", "_runner", str(j.dir)], cwd=str(config.repo_root()), timeout=100, check=True)
        return j


@pytest.fixture
def home(short, tmp_path, api, monkeypatch):  # noqa: F811
    h = Home(short, tmp_path, api, monkeypatch)
    yield h
    if h.db:
        store_both.store.close()
        h.db.drop()


def again(t):
    return tasks.Task(t.dir)


def credit_ran_out(home, api, stay):  # noqa: F811
    """The credit ends in the middle of a job: what must hold whatever keeps the tasks."""
    answers(api, plain, plain, no(*CREDIT))
    t = home.task()
    assert (t.data["billing"], t.data["billing_why"]) == ("api", "share")
    t0 = time.time()
    j = home.ran(t, stay)
    r = j.result
    assert (j.status(), r["status"], r["api_refused"], r.get("api_ceiling")) == ("ended", "ended", "credit", None), r
    assert r["why"] == "stopped, the API refused it: API credit used up" and "ceiling" not in r["why"]
    assert j.meta["api_usd"] == round(2 * USD, 6)               # what it had cost counts for the day
    assert apiday.spend()[0][1:] == (1, round(2 * USD, 4))
    if tasks.on():                                              # a runner may not write the task: `tick` does, once
        assert again(t).data["status"] == "active"
        assert apiday.look() == [f"queued {t.id}: its API job was refused (API credit used up), it goes on with the subscription"]
        assert apiday.look() == []
    d = again(t).data
    assert (d["status"], d["billing"], d["billing_why"]) == ("queued", "subscription", api_rest.WHY["credit"])
    assert "ceiling" not in d["queued_reason"] and d["workdir"] == str(home.repo) and d["jobs"] == [j.id]
    rest = api_rest.read()
    assert rest["kind"] == "credit" and t0 <= rest["since"] <= time.time() and rest["next"] == rest["at"] + DAY
    nxt = home.ran(again(t))                                    # the next job is on the subscription, and says so
    assert (nxt.status(), nxt.meta["billing"], nxt.meta["billing_why"]) == ("done", "subscription", api_rest.WHY["credit"])
    assert len(api.seen) == 3


@pytest.mark.parametrize("stay", [False, True], ids=["the program ends", "the guard ends it"])
def test_api_refused_credit_goes_on_with_the_subscription(home, api, stay):  # noqa: F811
    credit_ran_out(home, api, stay)


def test_api_refused_store_on_the_same(home, api):  # noqa: F811
    home.store_on()
    credit_ran_out(home, api, False)
    d = home.task().data
    assert (d["billing"], d["billing_why"]) == ("subscription", api_rest.WHY["credit"])
    api_rest.over()
    answers(api, no(*BAD_KEY))
    t = home.task()
    j = home.ran(t)
    assert (j.status(), j.meta["api_refused"], j.meta["api_usd"]) == ("ended", "key", 0.0)
    apiday.look()
    assert (again(t).data["billing"], again(t).data["billing_why"]) == ("subscription", api_rest.WHY["key"])


def test_api_refused_a_job_without_any_cost_takes_no_room(home, api):  # noqa: F811
    """Refused at its first request it spent nothing: not its whole ceiling of the day."""
    answers(api, no(*CREDIT))
    j = home.ran()
    assert (j.status(), j.meta["api_usd"], apiday.spend()[0][2]) == ("ended", 0.0, 0.0)


def rest(kind="credit", ago=0.0):
    """A rest as a refused job makes it, `ago` seconds old."""
    with mock.patch.object(time, "time", return_value=time.time() - ago):
        return api_rest.begin(kind, time.time() + 1e6)          # a relay younger than any key


def bill(**src):
    return billing.with_chrome(config.load(), src)


def test_api_refused_new_tasks_leave_the_api_alone(home):
    queued = home.task()                                        # chose the API before the rest
    assert queued.data["billing"] == "api"
    count = (home.home / "api_share.json").read_text()
    rest()
    for _ in range(3):
        d = home.task().data
        assert (d["billing"], d["billing_why"]) == ("subscription", api_rest.WHY["credit"])
        assert apiday.named(d) is None                          # nobody named it
    assert (home.home / "api_share.json").read_text() == count  # no burst of API tasks afterwards
    m = bill(**queued.data)
    assert (m["billing"], m["billing_why"]) == ("subscription", api_rest.WHY["credit"])
    assert bill()["billing"] == "subscription"                  # a single job without a choice, api_share 100
    named = bill(billing="api")
    assert (named["billing"], named["billing_why"], named["api_try"]) == ("api", "job", api_rest.read()["at"])
    assert home.task(billing="api").data["billing"] == "api"
    walls = api_rest.Walls(config.load(), [{"billing": "subscription", "usage": {"until": 9}}])
    assert walls.of(queued) == {"until": 9}                     # it waits for the account it will use


def test_api_refused_one_try_after_a_day(home, api):  # noqa: F811
    rest(ago=DAY - 60)
    assert bill()["billing"] == "subscription"
    api_rest.over()
    first = rest(ago=DAY + 60)
    assert bill()["api_try"] == first["at"] and home.task().data["billing"] == "api"
    trying = jobs.new_job("x", "claude", cwd="/", **bill())     # it lives: nobody else tries
    assert trying.meta["api_try"] == first["at"] and [bill()["billing"], home.task().data["billing"]] == ["subscription"] * 2
    trying.end("stopped", {"status": "stopped"})                # it ended before the API said a word: the next one may
    assert bill()["billing"] == "api"
    answers(api, no(*CREDIT))
    j = home.ran()
    now = api_rest.read()
    assert j.result["api_refused"] == "credit" and now["since"] == first["since"] and now["next"] > time.time() + DAY - 100
    assert bill()["billing"] == "subscription"
    # a day later the API answers
    old = dict(now, at=now["at"] - DAY, next=now["next"] - DAY - 60)
    jobs.write_json(home.home / "api_rest.json", old)
    answers(api, plain)
    j = home.ran()
    assert (j.status(), j.meta["billing"], j.meta["api_try"]) == ("done", "api", old["at"])
    assert api_rest.read() is None and "api_try" not in bill()


def test_api_refused_an_older_jobs_answer_does_not_end_the_rest(home, api):  # noqa: F811
    """A job from before the rest carries no `api_try`: an answer it had been given says nothing."""
    r = rest()
    api_rest.heard(SimpleNamespace(meta={}), SimpleNamespace(good=True, refused=None, began=time.time()))
    api_rest.heard(SimpleNamespace(meta={"api_try": r["at"] - 5}), SimpleNamespace(good=True, refused=None, began=time.time()))
    assert api_rest.read() == r
    api_rest.heard(SimpleNamespace(meta={"api_try": r["at"]}), SimpleNamespace(good=True, refused=None, began=time.time()))
    assert api_rest.read() is None


def test_api_refused_many_at_once_are_one_rest(home):
    first = rest(ago=3600)
    assert rest() is None and api_rest.read() == first          # another job that was under way: the next try stays where it was
    assert rest("key")["kind"] == "key" and rest("right") is None


def cmd(*argv):
    return cli.main(list(argv))


@pytest.mark.parametrize("kind", ["credit", "limit", "key", "right"])
def test_api_refused_a_new_key_ends_the_rest(home, kind, monkeypatch, capsys):
    before = time.time() - 5
    rest(kind)
    monkeypatch.setattr(apikey, "_ask", lambda: KEY)
    assert cmd("apikey", "set") == 0 and api_rest.read() is None
    assert api_rest.begin(kind, before) is None and api_rest.read() is None     # a job that still holds the old key
    assert bill()["billing"] == "api"
    rest(kind)
    assert cmd("config", "api_share=100") == 0 and api_rest.read()              # another key of the config
    assert cmd("config", "api_billing=false") == 0 and api_rest.read()
    assert cmd("config", "api_billing=true") == 0 and api_rest.read() is None
    assert "the API's rest is over" in capsys.readouterr().out


def test_api_refused_a_key_stored_while_the_clock_was_ahead(home):
    began, ahead = time.time(), time.time() + 2 * DAY
    os.utime(apikey.path(), (ahead, ahead))
    assert api_rest.begin("credit", began) and api_rest.closed() and bill()["billing"] == "subscription"
    api_rest.over()
    os.utime(apikey.path())                                     # stored after the relay read the one before
    assert api_rest.begin("credit", began - 5) is None and api_rest.read() is None


@pytest.mark.parametrize("step", [-2 * DAY, -300, 0, 300, 2 * DAY])
def test_api_refused_a_new_key_and_a_clock_that_steps_back(home, step, monkeypatch):
    """What counts is the key's file, not its time: the old key's refusal leaves the new key alone, the new key's own one rests."""
    def refused(relay):
        relay.refused = ("key", True)
        with mock.patch.object(time, "time", return_value=time.time() + step):
            return api_rest.heard(SimpleNamespace(meta={}), relay)
    old = api_relay.Relay(SimpleNamespace(id="j", meta={}))     # not started: only what it notes of the key
    monkeypatch.setattr(apikey, "_ask", lambda: KEY)
    assert cmd("apikey", "set") == 0
    assert refused(old) == "key" and api_rest.read() is None and bill()["billing"] == "api"
    assert refused(api_relay.Relay(SimpleNamespace(id="j", meta={}))) == "key" and api_rest.read()["kind"] == "key"


def test_api_refused_a_new_key_waits_for_a_refusal_being_written(home, monkeypatch):
    os.utime(apikey.path(), (time.time() - 60,) * 2)
    real, inside, go = jobs.write_json, threading.Event(), threading.Event()

    def slow(path, *a, **k):
        if os.path.basename(str(path)) == "api_rest.json":      # `begin` has looked at the key's time and holds the lock
            inside.set()
            assert go.wait(30)
        return real(path, *a, **k)
    monkeypatch.setattr(jobs, "write_json", slow)
    refused = threading.Thread(target=api_rest.begin, args=("key", time.time()))
    refused.start()
    try:
        assert inside.wait(30)
        os.utime(apikey.path())
        ended = []
        stored = threading.Thread(target=lambda: ended.append(api_rest.over()))
        stored.start()
        stored.join(0.5)
        assert stored.is_alive()                                # it waits for the lock
    finally:
        go.set()
        refused.join(30)
    stored.join(30)
    assert ended == [True] and api_rest.read() is None and bill()["billing"] == "api"


def needs_ve():
    text = "".join(p.read_text() for p in logs.root().rglob("*.jsonl")) if logs.root().is_dir() else ""
    return [json.loads(x) for x in text.splitlines() if "needs-ve" in x]


def for_good(home, api, answer, kind):  # noqa: F811
    answers(api, no(*answer))
    t = home.task()
    j = home.ran(t)
    assert (j.status(), j.result["api_refused"]) == ("ended", kind) and api_rest.SAID[kind] in j.result["why"]
    assert (again(t).data["status"], again(t).data["billing_why"]) == ("queued", api_rest.WHY[kind])
    assert len(needs_ve()) == 1
    r = api_rest.read()
    jobs.write_json(home.home / "api_rest.json", dict(r, at=r["at"] - 9 * DAY, since=r["since"] - 9 * DAY))
    assert home.task().data["billing"] == bill()["billing"] == "subscription"        # days do not end it
    home.ran(home.task(billing="api"))                          # a named one is tried, and refused
    assert len(api.seen) == 2 and len(needs_ve()) == 1          # said once
    assert SECRET not in json.dumps(needs_ve()) and KEY not in json.dumps(needs_ve())


def test_api_refused_bad_key(home, api):  # noqa: F811
    for_good(home, api, BAD_KEY, "key")


@pytest.mark.parametrize("answer", [NO_SPACE, NO_RIGHT], ids=["400", "403"])
def test_api_refused_no_workspace(home, api, answer):  # noqa: F811
    for_good(home, api, answer, "right")


ORDINARY = [(400, "invalid_request_error", "max_tokens: Field required"), (404, "not_found_error", "model: x"), (413, "request_too_large", "too large"),
            (429, "rate_limit_error", "This request would exceed your rate limit"), (500, "api_error", "Internal server error"),
            (529, "overloaded_error", "Overloaded"), (503, "api_error", CREDIT[2]), (404, "not_found_error", CREDIT[2]),
            (400, "invalid_request_error", f"messages.0.content: unexpected '{CREDIT[2]}'"), (400, "api_error", CREDIT[2]),
            (400, "invalid_request_error", f"metadata: {NO_SPACE[2]}"), (401, "invalid_request_error", "x"), (403, "forbidden", "Request not allowed")]


def test_api_refused_ordinary_errors_change_nothing(relay, api):  # noqa: F811
    for status, kind, text in ORDINARY:
        api.answer = no(status, kind, text)
        r = ask(relay, json.dumps({"messages": [{"role": "user", "content": CREDIT[2] + NO_SPACE[2]}]}).encode())
        assert (r.status, json.loads(r.read())["error"]) == (status, {"type": kind, "message": text})      # the client has it as it is
    # an error that begins with the name of a field the worker chose, in the body or by a header for another account
    for body, sent, answer in (
            ({CREDIT[2]: 1}, {}, (400, CREDIT[1], CREDIT[2] + ": Extra inputs are not permitted")),
            ({"metadata": {NO_SPACE[2]: 1}}, {}, (400, NO_SPACE[1], NO_SPACE[2] + ": Extra inputs are not permitted")),
            ({}, {"anthropic-workspace-id": "wrkspc_x"}, NO_RIGHT), ({}, {"anthropic-beta": "a,oauth-2025-04-20"}, BAD_KEY)):
        api.answer = no(*answer)
        assert ask(relay, json.dumps(body).encode(), **sent).read()
    api.answer = lambda h: h.json({"type": "error", "error": {"type": CREDIT[1], "message": CREDIT[2] + "x" * api_relay_bill.ERROR_MAX}}, 400)
    assert len(ask(relay).read()) > api_relay_bill.ERROR_MAX    # longer than what is looked at: passed on whole
    api.answer = plain
    assert ask(relay).read() and until(lambda: relay.good)      # its word comes after all of those
    assert relay.refused is None
    api.answer = no(*CREDIT)                                    # that sentence in a text of the request hides nothing
    ask(relay, json.dumps({"messages": [{"role": "user", "content": CREDIT[2]}]}).encode()).read()
    assert until(lambda: relay.refused) and relay.refused == ("credit", True)


def test_api_refused_ordinary_errors_change_nothing_for_a_job(home, api):  # noqa: F811
    answers(api, plain, no(500, "api_error", "Internal server error"))
    t = home.task()
    j = home.ran(t)
    assert (j.status(), j.meta["billing"], "api_refused" in j.result) == ("failed", "api", False)
    assert (again(t).data["status"], again(t).data["billing"]) == ("active", "api") and api_rest.read() is None


def test_api_refused_a_missing_right_once_the_worker_is_at_work_is_its_own(home, api):  # noqa: F811
    """It may have asked for what the key may not have: its task goes on, nobody else's API rests."""
    answers(api, plain, no(*NO_RIGHT))
    t = home.task()
    j = home.ran(t)
    assert j.result["api_refused"] == "right" and again(t).data["billing"] == "subscription"
    assert api_rest.read() is None and home.task().data["billing"] == "api" and needs_ve() == []


@pytest.mark.parametrize("answer, kind", [(CREDIT, "credit"), ((402, "billing_error", "There is an issue with your billing"), "credit"),
                                          (BAD_KEY, "key"), (NO_SPACE, "right"), (NO_RIGHT, "right")])
def test_api_refused_the_relay_tells_the_kind(job, api, answer, kind):  # noqa: F811
    """A fixed word on the pipe, no text of a request or an answer; whether the answer has a length or comes in pieces."""
    api.answer = no(*answer)
    r = api_relay.Relay(job).start(10.0)
    got = ask(r, json.dumps({"x": SECRET}).encode())
    assert (got.status, json.loads(got.read())["error"]["message"]) == (answer[0], answer[2])
    r.stop()
    assert r.refused == (kind, True) and not r.good

    def pieces(h):
        raw = json.dumps({"type": "error", "error": {"type": answer[1], "message": answer[2]}}).encode()
        h.send_response(answer[0])
        h.send_header("Transfer-Encoding", "chunked")
        h.end_headers()
        for i in range(0, len(raw), 40):
            h.wfile.write(b"%x\r\n%s\r\n" % (len(raw[i:i + 40]), raw[i:i + 40]))
        h.wfile.write(b"0\r\n\r\n")
    api.answer = pieces
    r = api_relay.Relay(job).start(10.0)
    assert ask(r).read()
    r.stop()
    assert r.refused == (kind, True)


AGAIN = " You will regain access on 2027-01-01 at 00:00 UTC."
SPENT = (400, "invalid_request_error", "You have reached your specified API usage limits." + AGAIN)
SPENT_SPACE = (400, "invalid_request_error", "You have reached your specified workspace API usage limits." + AGAIN)


def too_many(**details):
    """A 429: with the usage tier's `error_code` it is the month's spend cap."""
    e = {"type": "rate_limit_error", "message": "This request would exceed your limit", **({"details": details} if details else {})}
    return lambda h: h.json({"type": "error", "error": e}, 429)


CAP = too_many(error_code="enforced_spend_limit_reached")


@pytest.mark.parametrize("answer", [no(*SPENT), no(*SPENT_SPACE), CAP], ids=["organization", "workspace", "tier"])
def test_api_refused_spend_limit_reached(home, api, answer, capsys):  # noqa: F811
    answers(api, plain, answer)
    t = home.task()
    j = home.ran(t)
    assert (j.status(), j.result["api_refused"], j.result["why"]) == ("ended", "limit", "stopped, the API refused it: API spend limit reached")
    d = again(t).data
    assert (d["status"], d["billing"], d["billing_why"]) == ("queued", "subscription", api_rest.WHY["limit"])
    r = api_rest.read()
    assert r["kind"] == "limit" and r["next"] == r["at"] + DAY and needs_ve() == []
    assert home.task().data["billing_why"] == api_rest.WHY["limit"] and "credit" not in api_rest.WHY["limit"]
    want = api_rest.line()
    assert want.startswith("API spend limit reached since ") and "; next try " in want
    assert cmd("apikey", "status") == 0 and want in capsys.readouterr().out
    row = billing.doctor_row(config.load())
    assert billing.board(config.load())["rest"] == want and want in row[2] and row[0] == "OK"
    old = dict(r, at=r["at"] - DAY, next=r["next"] - DAY - 60)  # a day later one job tries, and is answered
    jobs.write_json(home.home / "api_rest.json", old)
    answers(api, plain)
    assert home.ran().meta["api_try"] == old["at"] and api_rest.read() is None


def test_api_refused_spend_limit_reached_is_no_ordinary_error(relay, api):  # noqa: F811
    text = SPENT[2]
    for body, sent, answer in (
            ({}, {}, too_many()), ({}, {}, too_many(error_code="rate_limited")),
            ({}, {}, no(429, "rate_limit_error", text)), ({}, {}, no(429, "rate_limit_error", "enforced_spend_limit_reached")),
            ({}, {}, no(400, SPENT[1], f"messages.0.content: unexpected '{text}'")),
            ({text: 1}, {}, no(400, SPENT[1], text + ": Extra inputs are not permitted")),
            ({"metadata": {SPENT_SPACE[2]: 1}}, {}, no(400, SPENT[1], SPENT_SPACE[2] + ": Extra inputs are not permitted")),
            ({}, {"anthropic-workspace-id": "wrkspc_x"}, no(*SPENT_SPACE)), ({}, {"anthropic-workspace-id": "wrkspc_x"}, CAP)):
        api.answer = answer
        assert ask(relay, json.dumps(body).encode(), **sent).read()
    api.answer = plain
    assert ask(relay).read() and until(lambda: relay.good)
    assert relay.refused is None
    api.answer = CAP
    got = ask(relay, json.dumps({"messages": [{"role": "user", "content": text}]}).encode())
    assert got.status == 429 and json.loads(got.read())["error"]["details"] == {"error_code": "enforced_spend_limit_reached"}
    assert until(lambda: relay.refused) and relay.refused == ("limit", True)


def test_api_refused_spend_limit_after_a_credit_says_its_own(home):
    rest(ago=3600)
    now = rest("limit")
    assert now["kind"] == "limit" and now["since"] == now["at"] and api_rest.line().startswith("API spend limit reached")
    assert rest("limit") is None and api_rest.read() == now


def test_api_refused_said_plainly(home, monkeypatch, capsys):
    assert "used up" not in billing.line(config.load()) and "rest" not in billing.board(config.load())
    monkeypatch.setattr(time, "time", lambda: time.mktime((2026, 12, 28, 9, 12, 0, 0, 0, -1)))
    api_rest.begin("credit", 1e12)
    want = "API credit used up since 28 Dec 09:12: tasks use the subscription; next try 29 Dec 09:12"

    def everywhere(want, level):
        assert cmd("apikey", "status") == 0 and want in capsys.readouterr().out
        assert want in billing.line(config.load())
        assert billing.board(config.load())["rest"] == want
        got = billing.doctor_row(config.load())
        assert want in got[2] and got[0] == level
        assert KEY not in json.dumps([billing.board(config.load()), got, api_rest.read()])
    everywhere(want, "OK")
    assert want in api_rest.known("api") and api_rest.known("subscription") == api_rest.known(None) == ""
    t = home.task()
    line = billing.task_set(t, "api")
    assert line.startswith("billing: api for the next jobs\n" + want) and len(line.splitlines()) == 2
    api_rest.begin("key", 1e12)
    everywhere("API key not valid or expired since 28 Dec 09:12: tasks use the subscription until `ccbridge apikey set` stores a new key", "WARN")
    for text in list(api_rest.WHY.values()) + list(api_rest.SAID.values()):
        assert len(text) < 120 and "\n" not in text


def test_api_refused_a_broken_record_is_none(home):
    for text in ("", "[]", "{", '{"kind": "x", "since": 1, "at": 1, "next": 1}', '{"kind": "credit", "since": 1, "at": "x", "next": 1}'):
        (home.home / "api_rest.json").write_text(text)
        assert api_rest.read() is None and api_rest.line() == "" and bill()["billing"] == "api"
    assert os.path.exists(home.home / "api_rest.json") and orch_board.api_rest is api_rest
