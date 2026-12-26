# -*- coding: utf-8 -*-
"""The relay of an API job (`ccbridge/api_relay.py`, `api_relay_server.py`) against a fake API: who gets through and to where, what
goes on and what does not, streams, the ceiling, its end, and a job in a real box that finds no key. No real key, no real API."""
import json
import os
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import tmp_owner
from api_relay_world import KEY, MODEL, USAGE, USD, FakeApi, Unix, an_api_job, ask, end, files_with_key, machine, start, token, until, word
from box_world import World, real_box
from ccbridge import api_relay, api_relay_bill, api_relay_server, apiday, apikey, billing, box, config, jobs, proctree, runner
from test_box_starts import started

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the relay is Linux's")


@pytest.fixture
def api(tmp_path):
    a = FakeApi(tmp_path)
    yield a
    a.close()


@pytest.fixture
def short():
    """A folder of this test's own with a short path: the relay's socket is in the ccbridge home, its path has at most 107 bytes, and
    `tmp_path` is long in the merge suite. Gone after the test; a killed run's goes with a later run's sweep (`tmp_owner`)."""
    d = tmp_owner.folder("ccbt", dir="/tmp")
    yield Path(d)
    tmp_owner.remove(d)


@pytest.fixture
def job(short, tmp_path, api, monkeypatch):
    home = short / "h"
    home.mkdir()
    machine(tmp_path, home, api, monkeypatch)
    return an_api_job()


@pytest.fixture
def relay(job):
    r = api_relay.Relay(job).start(10.0)
    yield r
    r.stop()


def test_api_relay_passes_a_request_on_with_the_key(relay, api):
    r = ask(relay, b'{"a": 1}', **{"anthropic-beta": "x-1,y-2", "Authorization": "Bearer " + token(relay), "Cookie": "c", "X-Auth-Token": "t",
                                   "Proxy-Authorization": "p", "Accept-Encoding": "gzip", "X-Claude-Code-Session-Id": "s1"})
    assert r.status == 200 and json.loads(r.read())["usage"] == USAGE
    (method, path, headers, body), got = api.seen[0], dict(api.seen[0][2])
    assert (method, path, body) == ("POST", "/v1/messages?beta=true", b'{"a": 1}')
    assert [v for k, v in headers if k == "x-api-key"] == [KEY]
    assert (got["anthropic-beta"], got["x-claude-code-session-id"], got["host"]) == ("x-1,y-2", "s1", "api.anthropic.com")
    assert got["accept-encoding"] == "identity"
    assert not {"authorization", "cookie", "x-auth-token", "proxy-authorization"} & set(got)
    assert token(relay) not in json.dumps(headers)


def test_api_relay_wrong_token_refused(relay, api):
    said = set()
    for key in ("", "x", token(relay)[:-1], KEY, "é"):
        for method, path in (("POST", "/v1/messages"), ("GET", "/"), ("PUT", "/v1/files"), ("BREW", "/x")):
            r = ask(relay, path=path, method=method, key=key.encode("latin-1"))
            said.add((r.status, r.read()))
    assert len(said) == 1 and {s for s, _ in said} == {401}
    for raw in (b"\x00\xff\r\n\r\n", b"GET\r\n\r\n", b"POST /v1/messages HTTP/9.9\r\n\r\n"):       # not even a request
        s = socket.socket(socket.AF_UNIX)
        s.settimeout(10)
        s.connect(relay.sock)
        s.sendall(raw)
        assert s.recv(65536).startswith(b"HTTP/1.1 401 ")
        s.close()
    assert api.seen == [] and api.names == []
    assert stat.S_IMODE(os.stat(relay.sock).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(relay.folder).st_mode) == 0o700


def test_api_relay_wrong_token_refused_a_login_goes_no_further(relay, api):
    """A Claude Code that got the socket but not the job's `--settings` would send its own login: 401, and never on to the API."""
    login = "Bearer sk-ant-oat01-MADE-UP-login"
    r = ask(relay, key="", Authorization=login)
    assert r.status == 401 and login.encode() not in r.read() and api.seen == []
    r = ask(relay, Authorization=login)                     # beside a valid token: the request goes on without it
    assert r.status == 200 and "MADE-UP" not in json.dumps(api.seen[0][2])


def test_api_relay_one_host_only(relay, api):
    for method, path in (("GET", "/v1/messages"), ("DELETE", "/v1/messages"), ("CONNECT", "example.com:443"), ("POST", "/v1/files"),
                         ("POST", "https://example.com/v1/messages"), ("POST", "//example.com/v1/messages"), ("POST", "/v1/messages/../files"),
                         ("POST", "/v1/messages/batches"), ("POST", "/v1/messages?x=http://example.com/")):
        assert ask(relay, path=path, method=method).status == 404, (method, path)
    assert api.seen == []
    api.answer = lambda h: h.json({}, 302, Location="https://example.com/v1/messages")
    r = ask(relay)
    assert r.status == 502 and r.getheader("location") is None and len(api.seen) == 1       # not followed, not passed on
    api.answer = lambda h: h.json({"input_tokens": 3})
    assert ask(relay, path="/v1/messages/count_tokens?beta=true", Host="example.com").status == 200
    assert dict(api.seen[-1][2])["host"] == "api.anthropic.com" and set(api.names) == {"api.anthropic.com"}


def test_api_relay_one_host_only_no_proxy_steers_it(job, api, monkeypatch, tmp_path):
    for k in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "HTTP_PROXY"):
        monkeypatch.setenv(k, "http://127.0.0.1:9")
    monkeypatch.setenv("SSLKEYLOGFILE", str(tmp_path / "tls-keys"))
    r = api_relay.Relay(job).start(10.0)
    try:
        assert ask(r).status == 200
    finally:
        r.stop()
    assert not (tmp_path / "tls-keys").exists()


def test_api_relay_one_host_only_with_its_certificate(job, tmp_path, monkeypatch):
    other = FakeApi(tmp_path, "example.com")
    monkeypatch.setenv(api_relay.TEST_API, other.at)
    r = api_relay.Relay(job).start(10.0)
    try:
        assert ask(r).status == 502 and other.seen == []
    finally:
        r.stop()
        other.close()


def test_api_relay_one_host_only_the_test_address_needs_a_fake_key(monkeypatch):
    env = {api_relay.TEST_API: "1 /nonexistent"}
    conn = api_relay_server.upstream_of(env)()
    assert (conn.host, conn.port) == ("api.anthropic.com", 443)
    assert conn._create_connection is socket.create_connection
    assert conn._context.check_hostname and conn._context.verify_mode == api_relay_server.ssl.CERT_REQUIRED
    with pytest.raises(OSError):
        api_relay_server.upstream_of(dict(env, **{apikey.TEST_CREDS: "x"}))        # there it is used: no such CA file


def test_api_relay_streams_piece_by_piece(relay, api):
    go = threading.Event()
    api.answer = lambda h: h.stream(start(), word("one"), lambda: go.wait(20), word("two"), end())
    r = ask(relay)
    first = b""
    while b"one" not in first:
        first += r.read1(65536)
    assert b"two" not in first and not go.is_set()          # the first words are here while the API still writes
    assert until(lambda: relay.usd > 0)                     # its input counts already
    go.set()
    assert first + r.read() == start() + word("one") + word("two") + end()
    assert until(lambda: abs(relay.usd - USD) < 1e-9)


def test_api_relay_streams_long_and_many_at_once(job, api):
    relay = api_relay.Relay(job).start(1000.0)              # room for what 12 such requests could cost
    wall, long = threading.Barrier(12, timeout=30), word("x" * 5000) * 200
    api.answer = lambda h: h.stream(start(), wall.wait, *[long] * 3, end())        # nobody ends before all have begun
    got = []

    def one():
        got.append(ask(relay, b"y" * 2000000).read())
    threads = [threading.Thread(target=one) for _ in range(12)]
    [t.start() for t in threads]
    [t.join(60) for t in threads]
    assert [len(g) for g in got] == [len(start() + long * 3 + end())] * 12
    assert until(lambda: abs(relay.usd - 12 * USD) < 1e-9)
    relay.stop()


def test_api_relay_streams_a_broken_one_ends_broken(relay, api):
    def cut(h):
        h.stream(start(), word("one"), lambda: h.connection.shutdown(socket.SHUT_RDWR))
    api.answer = cut
    r = ask(relay)
    with pytest.raises(Exception) as e:                     # http.client: IncompleteRead, never a clean end
        r.read()
    assert "ncomplete" in type(e.value).__name__ + str(e.value)
    api.answer = lambda h: h.connection.shutdown(socket.SHUT_RDWR)
    r = ask(relay)
    assert (r.status, json.loads(r.read())["error"]["type"], r.getheader("x-should-retry")) == (502, "api_error", None)
    api.answer = lambda h: h.json({"type": "error"}, 529, retry_after="7", x_should_retry="true")
    r = ask(relay)
    assert (r.status, r.getheader("retry-after"), r.getheader("x-should-retry")) == (529, "7", "true")


def test_api_relay_streams_a_client_that_hangs_up_ends_it_at_the_api(relay, api):
    gone, held = threading.Event(), threading.Event()

    def answer(h):
        try:
            if held.is_set():
                h.stream(start(), *[lambda: (h.wfile.write(b"5\r\nabcde\r\n"), time.sleep(0.05))] * 400)
            else:
                h.connection.settimeout(20)
                assert h.connection.recv(1) == b""          # no answer yet: the other side goes away
        except OSError:
            pass
        gone.set()
    api.answer = answer
    for early in (True, False):
        before = relay.usd
        if early:
            c = Unix(relay.sock)
            c.request("POST", "/v1/messages", b"x" * 400000, {"x-api-key": token(relay)})
            assert until(lambda: api.seen)
            c.close()
        else:
            held.set()
            r = ask(relay)
            r.read1(10)
            r.close()
            r.conn.close()
        assert gone.wait(15)
        gone.clear()
        assert until(lambda b=before: relay.usd > b)        # hanging up hides no cost


def test_api_relay_ceiling_stops_new_requests(job, api):
    r = api_relay.Relay(job).start(2.5 * USD)
    go = threading.Event()
    try:
        api.answer = lambda h: h.stream(start(), lambda: go.wait(20), end())
        under_way = ask(r)
        api.answer = lambda h: h.stream(start(), end())
        for _ in range(2):
            assert b"message_stop" in ask(r).read()
        api.seen.clear()                                    # 2 answers and the third's input: over 2.5
        last = ask(r)
        last.read()
        api.seen.clear()
        no = ask(r)
        assert (no.status, no.getheader("x-should-retry")) == (402, "false")
        assert "ceiling" in json.loads(no.read())["error"]["message"]
        assert ask(r, path="/v1/messages/count_tokens").status == 402 and api.seen == []
        go.set()
        assert b"message_stop" in under_way.read()          # what was under way ends as it would
        assert until(lambda: abs(r.usd - 4 * USD) < 1e-9)
    finally:
        r.stop()
    assert job.meta["api_live_usd"] == round(4 * USD, 6)


def test_api_relay_ceiling_stops_new_requests_when_the_guard_says_so(relay, api):
    assert ask(relay).status == 200
    relay.shut()
    assert until(lambda: ask(relay).status == 402) and relay.alive()


DEAR = json.dumps({"model": MODEL, "max_tokens": 32000, "stream": True, "messages": [{"role": "user", "content": "x" * 800000}]}).encode()


def test_api_relay_ceiling_holds_for_requests_sent_at_once(relay, api):
    go, codes = threading.Event(), []
    api.answer = lambda h: (go.wait(20), h.stream(start(input_tokens=0, cache_creation_input_tokens=200000, cache_creation={
        "ephemeral_1h_input_tokens": 200000}), end(output_tokens=32000)))

    def one():
        r = ask(relay, DEAR)
        r.read()
        codes.append(r.status)
    threads = [threading.Thread(target=one) for _ in range(20)]
    [t.start() for t in threads]
    assert until(lambda: len(api.seen) == 4) and not until(lambda: len(api.seen) > 4, 1)       # 4 x $2.24 fit under $10
    go.set()
    [t.join(30) for t in threads]
    assert sorted(codes) == [200] * 5 + [402] * 15          # the fifth goes alone, below the ceiling; then it is reached
    assert until(lambda: abs(relay.usd - 5 * 2.24) < 1e-6)


def test_api_relay_ceiling_room_comes_back_with_the_real_input(relay, api):
    """What a request holds falls to its real input at the first event of its answer: a long cached context does not block the others."""
    go = threading.Event()
    api.answer = lambda h: h.stream(start(input_tokens=0, cache_read_input_tokens=200000), lambda: go.wait(20), end(output_tokens=10))
    under_way = [ask(relay, DEAR) for _ in range(8)]        # 8 x $2.24 would be too much, 8 x ($0.04 + $0.64) are not
    assert [r.status for r in under_way] == [200] * 8 and all(r.read1(10) for r in under_way)
    go.set()
    [r.read() for r in under_way]
    assert until(lambda: abs(relay.usd - 8 * (0.04 + 0.0002)) < 1e-6)


def test_api_relay_ceiling_no_room_is_tried_again(monkeypatch):
    monkeypatch.setattr(api_relay_server, "WAIT_S", 0.1)
    r, w = os.pipe()
    m = api_relay_server.Meter(1.0, w)
    try:
        assert m.enter("a", 5.0, lambda: False) is None     # alone it passes, whatever it may cost
        assert m.enter("b", 0.1, lambda: False) == 429
        assert m.enter("free", 0.0, lambda: False) is None
        m.put("a", 0.2, 0.3)
        assert m.enter("b", 0.1, lambda: False) is None
        monkeypatch.setattr(api_relay_server, "WAIT_S", 60)
        t = time.monotonic()
        assert m.enter("c", 0.9, lambda: True) == 429 and time.monotonic() - t < 5     # its client is gone: nobody waits
        threading.Timer(0.2, m.leave, ("b",)).start()
        assert m.enter("c", 0.7, lambda: False) is None     # room again
        threading.Timer(0.2, m.put, ("a", 1.0)).start()
        assert m.enter("d", 0.7, lambda: False) == 402      # reached while it waits
    finally:
        os.close(r)
        os.close(w)


class Kid:
    """A child that runs until it is ended."""
    pid = 0

    def __init__(self):
        self.code = None

    def poll(self):
        return self.code


def test_api_relay_ceiling_a_large_request_gets_its_turn(monkeypatch):
    """Smaller, later requests do not overtake one that waits for more room, also not between two of its tries."""
    r, w = os.pipe()
    m, got = api_relay_server.Meter(1.0, w), []

    def later(key, most):
        t = threading.Thread(target=lambda: got.append((key, m.enter(key, most, lambda: False))), daemon=True)
        n = len(m.line)
        t.start()
        assert until(lambda: len(m.line) > n)
        return t
    try:
        assert m.enter("a", 0.3, lambda: False) is None and m.enter("b", 0.3, lambda: False) is None
        ts = [later("large", 0.9), later("small", 0.1)]     # there is room for the small one, but it came later
        assert m.enter("free", 0.0, lambda: False) is None  # what costs nothing passes
        m.leave("a")
        assert not until(lambda: got, 0.7)
        m.leave("b")
        [t.join(5) for t in ts]
        assert got[0] == ("large", None) and got[1:] == [("small", None)]       # 0.9 + 0.1: both fit then

        m.leave("small")
        monkeypatch.setattr(api_relay_server, "WAIT_S", 0.1)
        assert m.enter("x", 0.8, lambda: False, b"x") == 429
        assert m.enter("y", 0.05, lambda: False, b"y") == 429                   # the place of x is kept for its next try
        m.leave("large")
        assert m.enter("y", 0.05, lambda: False, b"y") == 429
        assert m.enter("x", 0.8, lambda: False, b"x") is None
        assert m.enter("y", 0.05, lambda: False, b"y") is None and not m.line

        assert m.enter("z", 0.9, lambda: True, b"z") == 429 and not m.line      # its client is gone: no place is kept
        monkeypatch.setattr(api_relay_server, "BACK_S", 0.2)
        assert m.enter("z", 0.9, lambda: False, b"z") == 429 and m.line
        monkeypatch.setattr(api_relay_server, "WAIT_S", 5)
        assert m.enter("v", 0.05, lambda: False, b"v") is None and not m.line   # it did not come back: the next one's turn
    finally:
        os.close(r)
        os.close(w)


def test_api_relay_ceiling_the_guard_takes_the_larger_cost(relay, api, job, monkeypatch):
    monkeypatch.setattr(apiday, "LOOK_EVERY_S", 0.02)
    job.update(api_reserved_usd=1.5 * USD)
    ends = []
    monkeypatch.setattr(apiday.Guard, "_end", lambda self, why: ends.append(why))
    monkeypatch.setattr(apiday.jobtokens, "measure", lambda *a: None)           # the transcripts say nothing: the relay does
    g = apiday.Guard(job, config.load(), Kid(), relay).start()
    ask(relay).read()
    assert until(lambda: relay.usd == USD) and not until(lambda: ends, 0.3)
    ask(relay).read()
    assert until(lambda: ends) and "API ceiling" in ends[0]
    assert job.meta["api_live_usd"] == round(2 * USD, 6)
    assert g.stop() == g.over                               # also for a child that ended by itself after a 402
    ends.clear()
    monkeypatch.setattr(apiday, "cost", lambda *a: 9.0)                         # and the other way round
    relay.usd = 0.0
    g = apiday.Guard(job, config.load(), Kid(), relay).start()
    assert until(lambda: ends)
    g.stop()
    assert until(lambda: ask(relay).status == 402)


def test_api_relay_ceiling_the_guard_notices_a_dead_relay(relay, job, monkeypatch):
    monkeypatch.setattr(apiday, "LOOK_EVERY_S", 0.02)
    ends = []
    monkeypatch.setattr(apiday.Guard, "_end", lambda self, why: ends.append(why))
    relay.p.kill()
    g = apiday.Guard(job, config.load(), Kid(), relay).start()
    assert until(lambda: ends) and "relay" in ends[0]
    g.stop()


def test_api_relay_prices():
    f = api_relay_bill.usd_of
    assert abs(f(MODEL, USAGE) - USD) < 1e-12
    assert abs(f(MODEL, {"cache_creation_input_tokens": 1000, "cache_creation": {"ephemeral_1h_input_tokens": 400}}) - (600 * 5 + 400 * 8) / 1e6) < 1e-12
    assert f("claude-new-9", USAGE) >= f("claude-opus-4-1", USAGE)          # unknown: the dearest
    assert abs(f(MODEL, {"server_tool_use": {"web_search_requests": 2}}) - 0.02) < 1e-12
    b = api_relay_bill.Bill(True, api_relay_bill.Asked(b"{}"))
    whole = start(cache_read_input_tokens=1000) + word('"message_delta"') + end()
    for i in range(len(whole)):
        b.feed(whole[i:i + 1])                              # cut anywhere
    assert abs(b.close(True) - (USD + 1000 * 0.2 / 1e6)) < 1e-12


def test_api_relay_prices_iterations(relay, api):
    f, m = api_relay_bill.usd_of, {"cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
    own = dict(m, type="message", input_tokens=1000, output_tokens=1000)
    adv = dict(m, type="advisor_message", model="claude-fable-5-2", input_tokens=100000, output_tokens=10000)
    comp = dict(type="compaction", input_tokens=150000, output_tokens=5000)
    want = USD + (100000 * 8 + 10000 * 40) / 1e6            # the advisor at its own model's price
    assert abs(f(MODEL, dict(USAGE, iterations=[own, adv])) - want) < 1e-9
    assert abs(f(MODEL, dict(USAGE, iterations=[own], server_tool_use={"web_search_requests": 1})) - USD - 0.01) < 1e-9
    assert abs(f(MODEL, {"input_tokens": 0, "output_tokens": 0, "iterations": [comp]}) - 0.7) < 1e-9
    assert abs(f(MODEL, dict(USAGE, inference_geo="us")) - 1.1 * USD) < 1e-9
    for odd in (None, [], "x", [None, 3]):
        assert abs(f(MODEL, dict(USAGE, iterations=odd)) - USD) < 1e-9
    api.answer = lambda h: h.stream(start(iterations=[dict(own, output_tokens=1)]), end(iterations=[own, adv]))
    ask(relay).read()
    assert until(lambda: abs(relay.usd - want) < 1e-9)
    b = api_relay_bill.Bill(True, api_relay_bill.Asked(b"{}"))
    b.feed(start(iterations=[dict(own, output_tokens=1)]) + word("x" * 40000))
    assert b.close(False) > 10000 * 20 / 1e6                # it broke off: the counts of its beginning do not hide its length


def test_api_relay_a_plain_answer_that_broke_off_is_priced(relay, api):
    answer = {"model": MODEL, "content": [{"type": "text", "text": "x" * 4000000}], "usage": dict(USAGE, output_tokens=2000)}
    api.answer = lambda h: h.json(answer)
    r = ask(relay)
    r.read1(10)
    r.close()
    r.conn.close()                                          # its client goes: read to its end all the same
    assert until(lambda: relay.usd > 0) and abs(relay.usd - USD - 1000 * 20 / 1e6) < 1e-9
    asked = api_relay_bill.Asked(json.dumps({"model": MODEL, "max_tokens": 32000}).encode())
    assert api_relay_bill.Bill(False, asked).close(False) >= 0.64       # it went before the first byte: the longest answer
    b = api_relay_bill.Bill(False, api_relay_bill.Asked(b"{}"))
    b.feed(b"y" * 40000)
    assert b.close(False) >= 10000 * 20 / 1e6               # the API broke off: by its length


def test_api_relay_a_plain_answer_that_broke_off_is_priced_as_asked():
    def cut(usage=None, **how):
        b = api_relay_bill.Bill(False, api_relay_bill.Asked(json.dumps(dict({"model": MODEL, "max_tokens": 32000}, **how)).encode()))
        b.usage.update(usage or {})
        return b.close(False)
    plain = cut()
    assert plain >= 0.64 and abs(cut(speed="fast") - 2 * plain) < 1e-3 and abs(cut(inference_geo="us") - 1.1 * plain) < 1e-3
    assert abs(cut({"speed": "standard"}, speed="fast") - plain) < 1e-3        # what the API says comes first


def test_api_relay_what_a_request_may_cost():
    def most(content, **more):
        return api_relay_bill.Asked(json.dumps(dict({"model": MODEL, "messages": [{"role": "user", "content": content}]}, **more)).encode()).most()
    image = {"type": "image", "source": {"type": "base64", "data": "A" * 4000000}}
    assert most([image]) < 0.05 and most([{"type": "tool_result", "content": [image]}]) < 0.05
    assert abs(most("x" * 400000) - 0.8) < 0.01 and most("x" * 9000000) == 8.0
    assert abs(most("", max_tokens=32000, speed="fast") - 1.28) < 0.01
    for odd in (b"", b"[]", b"[" * 100000, b'{"model": [1], "max_tokens": 1e999, "messages": [1, {"content": {}}]}'):
        assert 0 <= api_relay_bill.Asked(odd).most() < 1


def test_api_relay_ends_with_the_job(job):
    r = api_relay.Relay(job).start(10.0)
    pid, folder, sock = r.p.pid, r.folder, r.sock
    assert os.path.exists(sock)
    r.stop()
    r.stop()                                                # a second one does nothing
    assert not jobs.pid_alive(pid, fresh=True) and not os.path.exists(folder)


def test_api_relay_ends_with_the_job_two_jobs_two_tokens(relay, api, job):
    other = api_relay.Relay(job).start(10.0)
    try:
        assert token(other) != token(relay)
        assert ask(relay, key=token(other)).status == 401 and api.seen == []
    finally:
        other.stop()
    assert ask(relay).status == 200


def test_api_relay_runner_killed(job, api):
    """A SIGKILL of the runner: the relay goes, with the request under way, its socket and its token."""
    code = ("import sys, time\nfrom ccbridge import api_relay, jobs\nr = api_relay.Relay(jobs.Job(sys.argv[1])).start(10.0)\n"
            "print(r.p.pid, r.folder, flush=True)\ntime.sleep(60)")
    p = subprocess.Popen([sys.executable, "-c", code, str(job.dir)], stdout=subprocess.PIPE, text=True, cwd=str(config.repo_root()))
    try:
        pid, folder = p.stdout.readline().split(None, 1)
        here = api_relay.Relay(job)
        here.folder = folder.strip()
        api.answer = lambda h: h.stream(start(), lambda: time.sleep(30))
        r = ask(here)
        r.read1(10)
    finally:
        p.kill()
        p.wait()
        p.stdout.close()
    assert until(lambda: not jobs.pid_alive(int(pid), fresh=True)) and until(lambda: not os.path.exists(here.folder))
    with pytest.raises(Exception):
        while r.read1(65536):
            pass
        raise OSError("its end was a clean one, too")
    here.folder = None


def test_api_relay_runner_killed_with_the_relay_leaves_a_folder_for_the_next(job):
    dead = config.home() / "api-999999999-1-abc"
    dead.mkdir()
    (dead / "token").write_text("x")
    mine = config.home() / "api_share.json"
    mine.write_text("{}")
    api_relay.Relay(job).start(10.0).stop()
    assert not dead.exists() and mine.exists()


def test_api_relay_memory_is_closed_to_the_user(relay):
    """Without a box too: neither its environment nor its memory opens for another process of the same user."""
    for what in ("environ", "mem", "maps"):
        with pytest.raises(PermissionError):
            with open(f"/proc/{relay.p.pid}/{what}", "rb") as f:
                f.read(1)


@pytest.mark.parametrize("how", ["no key", "old systemd", "long path", "no server"])
def test_api_relay_cannot_start_falls_back(job, how, monkeypatch, tmp_path):
    want = billing.MISSING
    if how == "no key":
        os.unlink(apikey.path())
    elif how == "old systemd":
        from test_api_key_linux import fake_creds
        os.unlink(apikey.path())
        monkeypatch.setenv(apikey.TEST_CREDS, fake_creds(tmp_path, "255"))
        want = billing.NO_CREDS
    elif how == "long path":
        home = tmp_path / ("y" * 100)
        home.mkdir()
        monkeypatch.setenv("CCBRIDGE_HOME", str(home))
        want = "the API relay did not start (the path of its socket is too long): subscription"
    else:
        monkeypatch.setattr(sys, "executable", "/nonexistent/python")
        want = "the API relay did not start (FileNotFoundError): subscription"
    state = {"cfg": config.load()}
    meta = billing.helper_meta(job, job.meta, state)
    assert "api_key_helper" not in meta and "api" not in state
    assert (job.meta["billing"], job.meta["billing_why"]) == ("subscription", want)
    assert not list(config.home().glob("api-*"))


# --- a whole job, in a real box and without one ------------------------------------------------------------------------
# Stands in for Claude Code: it takes its token as Claude Code does, asks the API by the socket, and then looks for the key everywhere.
CLAUDE = r'''#!%(py)s
import http.client, json, os, socket, subprocess, sys
KEY = %(yek)r[::-1].encode()
s = json.loads(sys.argv[sys.argv.index("--settings") + 1])
out = {"env": sorted(k for k in os.environ if k.startswith(("ANTHROPIC", "_CLAUDE", "CCBRIDGE_TEST_API"))), "helper": s.get("apiKeyHelper"),
       "deny": len(s["permissions"]["deny"]), "home": sorted(os.listdir(%(home)r))}
if "ANTHROPIC_UNIX_SOCKET" in os.environ:
    token = subprocess.run(s["apiKeyHelper"], shell=True, capture_output=True, text=True).stdout.strip()
    c = http.client.HTTPConnection("localhost")
    c.sock = socket.socket(socket.AF_UNIX)
    c.sock.connect(os.environ["ANTHROPIC_UNIX_SOCKET"])
    c.request("POST", "/v1/messages?beta=true", b"{}", {"x-api-key": token, "authorization": "Bearer " + token})
    r = c.getresponse()
    out["answer"] = [r.status, json.loads(r.read())["content"][0]["text"]]
hits, seen, relay = [], 0, []
def look(p):
    global seen
    try:
        with open(p, "rb") as f:
            data = f.read(1 << 26)
    except (OSError, OverflowError):
        return None
    seen += 1
    if KEY in data:
        hits.append(p)
    return data
for pid in filter(str.isdigit, os.listdir("/proc")):
    line = look(f"/proc/{pid}/cmdline")
    look(f"/proc/{pid}/environ")
    if line and b"ccbridge.api_relay_server" in line and pid != str(os.getpid()):
        got = {}
        for what in ("environ", "mem", "maps", "root", "cwd"):
            try:
                p = f"/proc/{pid}/{what}"
                os.readlink(p) if what in ("root", "cwd") else open(p, "rb").read(1)
                got[what] = "open"
            except OSError as e:
                got[what] = type(e).__name__
        relay.append(got)
for top in (os.path.expanduser("~"), "/tmp", "/run", "/dev/shm", os.getcwd()):
    for dp, dn, fn in os.walk(top):
        for n in fn:
            p = os.path.join(dp, n)
            if os.path.isfile(p):
                look(p)
out.update(hits=hits, seen=seen, relay=relay, key_in=[k for k, v in os.environ.items() if KEY.decode() in v],
           argv=any(KEY.decode() in a for a in sys.argv), cred=os.path.exists(%(cred)r))
with open("looked.json", "w") as f:
    json.dump(out, f)
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "session_id": "s", "result": "ok"}))
'''


def ran(short, tmp_path, api, monkeypatch, conf=None, key=True, **meta):
    """A job of that program by the real runner -> (job, what it saw, the world)."""
    w = World(short, monkeypatch, **dict({"box": "on"}, **(conf or {})))
    machine(tmp_path, w.H, api, monkeypatch, key)
    text = CLAUDE % {"py": box.PYTHON, "yek": KEY[::-1], "home": str(w.H), "cred": apikey.path()}
    monkeypatch.setattr("test_box_starts.OK", "")
    prog = w.file(w.user / "venvs" / "fake-claude.py", text)
    job = started(w, f'exec {box.PYTHON} -I {prog} "$@"\n', **dict({"billing": "api", "billing_why": "job", "api_reserved_usd": 10,
                                                                    "api_day": apiday.today()}, **meta))
    looked = w.wt / "looked.json"
    assert looked.exists(), job.p("stderr.log").read_text() + json.dumps(job.result)
    return job, json.loads(looked.read_text()), w


@real_box
def test_api_relay_boxed_job_bills_api(short, tmp_path, api, monkeypatch):
    assert billing.barred(dict(config.load(), box="on"), {}) == ""
    job, saw, w = ran(short, tmp_path, api, monkeypatch)
    assert "config.json" not in saw["home"]                 # it was in its box
    assert saw["answer"] == [200, "ok"] and dict(api.seen[0][2])["x-api-key"] == KEY
    assert (job.status(), job.meta["billing"], job.meta["billing_why"]) == ("done", "api", "job")
    assert job.meta["api_usd"] == round(USD, 6)             # by the relay's count: this program leaves no transcript
    assert not list(w.H.glob("api-*-*"))                    # ended with its job


@real_box
def test_api_relay_key_nowhere_in_the_box(short, tmp_path, api, monkeypatch):
    job, saw, w = ran(short, tmp_path, api, monkeypatch)
    assert saw["answer"] == [200, "ok"]                     # the key was in use
    assert (saw["hits"], saw["key_in"], saw["argv"], saw["cred"]) == ([], [], False, False) and saw["seen"] > 20
    assert saw["relay"] and all(set(got.values()) == {"PermissionError"} for got in saw["relay"]), saw["relay"]
    assert saw["helper"].startswith("cat ") and "creds" not in saw["helper"]
    assert saw["env"] == ["ANTHROPIC_BASE_URL", "ANTHROPIC_UNIX_SOCKET", "_CLAUDE_CODE_ASSUME_FIRST_PARTY_BASE_URL"]
    assert files_with_key(w.H, w.wt) == []


def test_api_relay_without_a_box_the_same_way(short, tmp_path, api, monkeypatch):
    """Then no worker's settings hold the decrypt command, and the program is bound to its runner (`apiday.bound`)."""
    bound = []
    real = apiday.bound
    monkeypatch.setattr(apiday, "bound", lambda job, cmd, env: bound.append(real(job, cmd, env)) or bound[-1])
    job, saw, w = ran(short, tmp_path, api, monkeypatch, {"box": "off"})
    assert "config.json" in saw["home"] and saw["answer"] == [200, "ok"]
    assert saw["helper"].startswith("cat ") and saw["hits"] == [] and saw["key_in"] == []
    assert job.meta["billing"] == "api" and files_with_key(w.H, w.wt) == []
    assert len(bound) == 1 and bound[0][:4] == [sys.executable, "-I", "-S", "-c"]


def test_api_relay_the_runner_binds_an_api_job(tmp_path, monkeypatch):
    """`spawn_child` itself: an API job's child gets SIGINT when its runner dies. Fails when it starts one without `apiday.bound`."""
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path))
    job = an_api_job()
    code = ("import sys, time\nfrom ccbridge import config, jobs, runner\n"
            "c = runner.spawn_child(jobs.Job(sys.argv[1]), ['sleep', '60'], '/', None, {'tag': None, 'cfg': config.load()})\n"
            "print(c.pid, flush=True)\ntime.sleep(60)")
    p = subprocess.Popen([sys.executable, "-c", code, str(job.dir)], stdout=subprocess.PIPE, text=True, cwd=str(config.repo_root()))
    try:
        pid = int(p.stdout.readline())
        assert until(lambda: open(f"/proc/{pid}/cmdline", "rb").read().startswith(b"sleep\0"))
    finally:
        p.kill()
        p.wait()
        p.stdout.close()
    try:
        assert until(lambda: not jobs.pid_alive(pid, fresh=True), 10)
    finally:
        proctree.signal_pid(pid, signal.SIGKILL)


@real_box
def test_api_relay_cannot_start_falls_back_in_a_box(short, tmp_path, api, monkeypatch):
    job, saw, _w = ran(short, tmp_path, api, monkeypatch, key=False)
    assert (job.status(), job.meta["billing"], job.meta["billing_why"]) == ("done", "subscription", billing.MISSING)
    assert "answer" not in saw and saw["env"] == ["CCBRIDGE_TEST_API"] and saw["helper"] is None and api.seen == []


@pytest.mark.parametrize("src", [{"mast": {"policy": "p"}}, {"allow_labhand": True}, {"holds": ["kali"]}, {"want_chrome": True},
                                 {"model": "local"}, {"review_of": "lab"}, {"review_of": "no-such-task"}])
def test_api_relay_never_for_untrusted(src, tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, api_billing=True, api_share=100)
    w.task("lab", allow_labhand=True)
    w.task("fine")
    monkeypatch.delenv("CCBRIDGE_TEST_SECURITY", raising=False)
    cfg = config.load()
    assert box.on(cfg) and billing.with_chrome(cfg, {"review_of": "fine"})["billing"] == "api"
    for own in ({}, {"billing": "api"}, {"billing": "api", "billing_why": "share"}):
        assert billing.with_chrome(cfg, dict(src, **own))["billing"] != "api"


def test_api_relay_never_for_a_job_on_the_subscription(job):
    for b in ("subscription", "local", None):
        state = {"cfg": config.load()}
        assert billing.helper_meta(job, {"billing": b}, state) == {"billing": b} and "api" not in state


def test_api_relay_env_of_the_child(relay):
    env = relay.env({"ANTHROPIC_CUSTOM_HEADERS": "x: y", "ANTHROPIC_AUTH_TOKEN": "t", "HTTPS_PROXY": "http://p", "NO_PROXY": "a"})
    assert env == {"HTTPS_PROXY": "http://p", "NO_PROXY": "a,localhost", "no_proxy": "localhost", "ANTHROPIC_BASE_URL": "http://localhost",
                   "ANTHROPIC_UNIX_SOCKET": relay.sock, "_CLAUDE_CODE_ASSUME_FIRST_PARTY_BASE_URL": "1"}
    assert runner.API_KEYS                                  # an inherited key goes before that (`child_env`)
