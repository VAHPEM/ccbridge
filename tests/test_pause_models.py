# -*- coding: utf-8 -*-
"""A pause and the hold of an open app unload the local Ollama's models (`ccbridge/pause_ollama.py`). Every Ollama here is
a fake server on a free port, with Ollama's own rules (`server/sched.go`): an unload request is answered at once, a model
with a running request goes when that ends, `expires_at` moves when a request ends. Keywords: `begin`, `idle`, `status`,
`off`, `quiet`, `slow`, `nonsense`, `real_ollama`."""
import datetime
import json
import os
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import store_both
from ccbridge import cli, config, health, pause, pause_ollama as po, pause_step, tasks
from ports import closed_port
from test_pause import make
from test_pause_apps import EXE, GAME, OTHER
from test_stopall import env  # noqa: F401  (the fixture)

SPAWN = po._spawn                               # the real one: the fixture counts calls instead
BIG, SMALL = "gemma3:12b", "hf.co/org/Nomic-Embed_GGUF:Q4_K_M"


class Ollama:
    def __init__(self, clock):
        self.clock, self.models, self.asked, self.looks, self.mode = clock, {}, [], 0, None
        self.silent = set()                     # models whose unload request gets no answer
        me = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                me.looks += 1
                me.answer(self, "ps", lambda: {"models": [me.row(n) for n in list(me.models)]})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                assert self.path == "/api/generate" and set(body) == {"model", "keep_alive"} and body["keep_alive"] == 0
                me.asked.append(body["model"])
                me.answer(self, "ask" if body["model"] not in me.silent else "hang", lambda: me.expire(body["model"]))
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, args=(0.02,), daemon=True).start()

    def answer(self, h, what, fn):
        """`mode`: None, or {"ps" / "ask": bytes (a raw answer) | int (an HTTP error) | "hang" | "drip"}"""
        m = "hang" if what == "hang" else (self.mode or {}).get(what)
        if m == "hang":
            time.sleep(60)                      # far from every limit here: a loaded machine cannot take one for the other
            return
        if m == "drip":                         # a byte now and then: no single read ever times out
            h.wfile.write(b"HTTP/1.0 200 OK\r\n\r\n")
            for _ in range(1200):
                h.wfile.write(b" ")
                time.sleep(0.05)
            return
        data = m if isinstance(m, bytes) else json.dumps({"error": "x"} if isinstance(m, int) else fn()).encode()
        h.send_response(m if isinstance(m, int) else 200)
        h.send_header("Content-Length", str(len(data)))
        h.end_headers()
        h.wfile.write(data)

    def iso(self, ts):
        z = datetime.timezone(datetime.timedelta(hours=7))
        return datetime.datetime.fromtimestamp(ts, z).strftime("%Y-%m-%dT%H:%M:%S") + ".123456789+07:00"

    def load(self, name, size=8_100_000_000, busy=False, keep=86400):
        self.models[name] = {"size": size, "busy": busy, "exp": self.clock() + keep}

    def use(self, name):
        """A short request ended now."""
        self.models[name]["exp"] = self.clock() + 86400

    def row(self, n):
        m = self.models[n]
        return {"name": n, "model": n, "size": m["size"], "size_vram": m["size"], "expires_at": self.iso(m["exp"]),
                "details": {"family": "x"}}

    def expire(self, n):
        if n in self.models:
            self.models[n]["exp"] = self.clock() - 1
            if not self.models[n]["busy"]:
                del self.models[n]
        return {"model": n, "done": True, "done_reason": "unload"}


@pytest.fixture
def m(env, monkeypatch):  # noqa: F811
    """The game's world of test_pause_apps plus a fake Ollama; rounds run here, not detached."""
    x = make(env, monkeypatch)
    x.comms = list(OTHER)
    monkeypatch.setattr(pause, "_ps", lambda: list(x.comms))
    x.setting = {"pause_apps": [{"name": "Teamfight Tactics", "path": GAME}]}
    base = config.load()
    monkeypatch.setattr(config, "load", lambda *a, **k: dict(base, **x.setting))
    x.o = Ollama(lambda: env["t"][0])
    monkeypatch.setenv(po.VAR, f"http://127.0.0.1:{x.o.port}")
    x.spawned = []
    monkeypatch.setattr(po, "_spawn", lambda: x.spawned.append(1))
    monkeypatch.setattr(po, "_spawned", {"t": None})
    monkeypatch.setattr(po, "_now", lambda: env["t"][0])
    monkeypatch.setattr(po, "_sleep", lambda s: time.sleep(0.01))
    for k, v in (("GET_S", 0.5), ("POST_S", 0.5), ("GONE_S", 0.15)):
        monkeypatch.setattr(po, k, v)

    def at(seconds, comms=None):
        """The board's loop `seconds` later: a round when one is due. -> its lines, None: none was due."""
        env["t"][0] += seconds
        monkeypatch.setattr(po, "_spawned", {"t": None})
        if comms is not None:
            x.comms = comms
        n = len(x.spawned)
        pause_step.nudge()
        return po.one_round() if len(x.spawned) > n else None
    x.at, x.game = at, OTHER + [EXE]
    x.said = lambda: [t for t in env["logs"] if "Ollama" in t]
    yield x
    x.o.srv.shutdown()
    x.o.srv.server_close()


# --- a hold begins --------------------------------------------------------------------------------------------------
def test_begin_game_unloads_every_model_once_one_line_each(m):
    m.o.load(BIG)
    m.o.load(SMALL, 300_000_000)
    assert m.at(0) is None and m.o.looks == 0                             # no hold: Ollama is not even asked
    lines = m.at(10, m.game)
    assert sorted(m.o.asked) == sorted([BIG, SMALL]) and m.o.models == {}
    assert len(lines) == 2 and m.said() == lines
    assert lines[0] == (f"Memory freed for Teamfight Tactics: Ollama unloaded the model {BIG} (8.1 GB); its next request "
                        "loads it again")
    assert "0.3 GB" in lines[1]
    assert m.at(10) is None and m.at(50) == [] and len(m.o.asked) == 2    # a look a minute, nothing to say


def test_begin_pause_on_starts_a_round_and_waits_for_nothing(m):
    m.o.load(BIG)
    m.o.mode = {"ps": "hang"}
    t = time.monotonic()
    pause.pause("cli")
    assert time.monotonic() - t < 30 and m.spawned == [1] and m.o.looks == 0       # not in the pause's own process
    m.o.mode = None
    lines = po.one_round()
    assert len(lines) == 1 and "for the pause: " in lines[0] and m.o.models == {}
    pause.resume("cli")
    m.o.load(BIG)
    pause.pause("cli")                                                    # the next pause: again at once
    assert m.spawned == [1, 1] and len(po.one_round()) == 1
    pause.resume("cli")
    m.o.load(BIG)
    assert po.one_round() == [] and BIG in m.o.models                     # free: nothing is unloaded


def test_begin_detached_process_does_it(m, monkeypatch):
    """The real start: a process of its own, with the scratch home and the fake server's address."""
    m.o.clock = time.time
    m.o.load(BIG)
    monkeypatch.setattr(pause, "_now", time.time)
    monkeypatch.setattr(po, "_spawn", SPAWN)
    pause.pause("cli")
    end = time.monotonic() + 30
    while time.monotonic() < end and "Memory freed" not in (config.home() / "pause-models.log").read_text():
        time.sleep(0.1)
    assert m.o.asked == [BIG] and m.o.models == {}
    assert "Memory freed for the pause" in (config.home() / "pause-models.log").read_text()


def test_begin_no_step_waits_for_the_round(m, monkeypatch):
    """The hold's own step (the merge batch's stop) does not touch Ollama, nor its lock."""
    from ccbridge import stopall
    m.o.load(BIG)
    m.comms = m.game
    with stopall._flock(po.LOCK):
        pause_step.step()
        assert po.one_round() == []                                       # another round runs: not a second one
    assert m.o.looks == 0


def test_begin_pause_during_a_round_is_seen_by_its_process(m, monkeypatch, capsys):
    m.comms = m.game
    m.o.load(BIG)
    real = po.one_round

    def first(cfg=None):
        out = real()
        monkeypatch.setattr(po, "one_round", real)
        m.o.load(SMALL)
        pause.pause("cli")                                                # its own round finds the lock taken
        return out
    monkeypatch.setattr(po, "one_round", first)
    assert po.main() == 0 and m.o.models == {} and m.o.asked == [BIG, SMALL]
    assert capsys.readouterr().out.count("Memory freed") == 2


def test_begin_running_request_ends_first_then_one_line(m):
    m.o.load(BIG, busy=True)
    lines = m.at(0, m.game)
    assert len(lines) == 1 and "still has the model" in lines[0] and "a program uses it" in lines[0]
    for _ in range(5):
        assert m.at(60) == []                                             # not asked again, not said again
    assert m.o.asked == [BIG]
    del m.o.models[BIG]                                                   # the request ended: Ollama unloads it
    assert len(m.at(60)) == 1 and "Memory freed" in m.said()[-1] and len(m.said()) == 2


def test_begin_of_the_next_game_starts_afresh(m):
    m.o.mode = {"ask": 500}
    m.o.load(BIG)
    m.at(0, m.game)
    for _ in range(5):
        m.at(600)
    m.at(60, OTHER)
    assert m.at(700) is None                                              # over
    n = len(m.o.asked)
    assert len(m.at(60, m.game)) == 1 and len(m.said()) == 2 and len(m.o.asked) == n + 1       # its own line
    m.o.mode = None
    assert len(m.at(60)) == 1 and m.o.models == {}                        # and its wait is a minute again


# --- Ollama absent, slow, answering nonsense ---------------------------------------------------------------------------
def test_ollama_not_running_is_silent(m, monkeypatch, capsys, request):
    port = closed_port(request.addfinalizer)
    monkeypatch.setenv(po.VAR, f"http://127.0.0.1:{port}")
    assert m.at(0, m.game) == [] and m.at(60) == [] and m.said() == []
    assert cli.main(["pause", "status"]) == 0 and "Ollama" not in capsys.readouterr().out


@pytest.mark.parametrize("how", ["hang", "drip"])
def test_slow_ollama_is_given_up_and_asked_at_the_next_look(m, how):
    m.o.load(BIG)
    m.o.mode = {"ps": how}
    t = time.monotonic()
    assert m.at(0, m.game) == [] and time.monotonic() - t < 30 and m.o.asked == []
    m.o.mode = None
    assert len(m.at(15)) == 1                                             # the begin still counts, after 15 s


def test_slow_unload_request_one_line_and_the_truth_later(m):
    m.o.load(BIG)
    m.o.load(SMALL)
    m.o.mode = {"ask": "hang"}
    lines = m.at(0, m.game)
    assert m.o.asked == [BIG, SMALL] and len(lines) == 2 and all(x.endswith("loaded: it did not answer") for x in lines)
    assert m.at(60) is not None
    for _ in range(4):
        m.at(600)
    assert len(m.said()) == 2                                             # one line each, not one per round


@pytest.mark.parametrize("by", ["pause", "game"])
def test_slow_unload_of_one_model_does_not_spare_the_others(m, by):
    for n in ("loading:12b", BIG, SMALL):
        m.o.load(n)
    m.o.silent = {"loading:12b"}
    if by == "pause":
        pause.pause("cli")
        lines = po.one_round()
    else:
        lines = m.at(0, m.game)
    assert m.o.asked == ["loading:12b", BIG, SMALL] and list(m.o.models) == ["loading:12b"]
    assert len(lines) == 3 and [x for x in lines if "did not answer" in x] == [x for x in lines if "loading:12b" in x]


def test_slow_unload_requests_end_after_a_while_and_the_rest_is_named(m, monkeypatch):
    names = [f"m{i}:1b" for i in range(6)]
    for n in names:
        m.o.load(n)
    m.o.mode = {"ask": "hang"}
    monkeypatch.setattr(po, "ASK_S", 0.7)                                 # two requests of 0.5 s
    pause.pause("cli")
    lines = po.one_round()
    assert m.o.asked == names[:2] and len(lines) == 3
    assert lines[0] == ("Ollama is too slow: not asked to free memory for the pause: the model m2:1b (8.1 GB), m3:1b (8.1 GB), "
                        "m4:1b (8.1 GB) and 1 more")
    assert m.at(60) is None and po.one_round() == []
    m.o.mode = None                                                       # an open app: no such line, they go once idle
    m.at(0, m.game)
    for n in names:
        m.o.load(n)
    m.o.mode = {"ask": "hang"}
    m.at(60)
    m.o.asked.clear()
    assert not any("too slow" in x for x in m.at(60)) and m.o.asked == names[:2]
    m.o.mode, m.o.asked[:] = None, []
    m.at(60)
    assert set(names[2:]) <= set(m.o.asked)


@pytest.mark.parametrize("bad", [
    {"holds": [{}]}, {"holds": [[], None, 3]}, {"holds": 3}, {"t": 10 ** 400}, {"t": True}, {"t": float("nan")}, [], 3,
    {"models": [1]}, {"models": {BIG: 3}}, {"models": {BIG: {}}}, {"models": {BIG: {"n": 0}}},
    {"models": {BIG: {"since": "x", "n": 0}}}, {"models": {BIG: {"since": 10 ** 400, "n": 0}}},
    {"models": {BIG: {"since": 1, "n": "1"}}}, {"models": {BIG: {"since": 1, "n": -1}}},
    {"models": {BIG: {"since": 1, "n": 0, "asked": 3}}}, {"models": {BIG: {"since": 1, "n": 0, "asked": {"size": "9"}}}},
    {"models": {"a\nb": {"since": 1, "n": 0, "asked": {"size": 9}}}}])
def test_damaged_state_counts_as_a_missing_one(m, bad):
    if tasks.on() and "nan" in str(bad):
        pytest.skip("no row can say that")
    m.at(0, m.game)
    key = po._read()["holds"]
    f = config.home() / po.NAME
    m.o.load(BIG)
    store_both.put_doc(f, bad)                                         # in a hold: nothing it says is believed
    assert len(m.at(60)) == 1 and m.o.asked == [BIG]
    assert po._read()["holds"] == key
    m.o.load(BIG)
    bad = dict(bad, holds=key) if isinstance(bad, dict) else bad          # its hold is known: the idle rule
    if isinstance(bad, dict) and isinstance(bad.get("models"), dict) and isinstance(bad["models"].get(BIG), dict):
        bad["models"][BIG]["exp"] = m.o.row(BIG)["expires_at"]
    store_both.put_doc(f, bad)
    for _ in range(3):
        m.at(70)
    assert m.o.asked == [BIG, BIG] and m.o.models == {} and len(m.said()) == 2


def test_refused_unload_request_one_line_in_a_hold(m):
    m.o.load(BIG)
    m.o.mode = {"ask": 500}
    assert m.at(0, m.game)[0].endswith("loaded: it answered HTTP 500")
    for _ in range(10):
        assert m.at(600) == []
    assert len(m.said()) == 1 and len(m.o.asked) < 9


@pytest.mark.parametrize("raw", [b"", b"<html>", b"[]", b"{}", b'{"models": 3}', b'{"models": null}', b"\xff\xfe", b"[" * 99999,
                                 b'{"models": [' + b" " * po.BODY_MAX + b"]}", 404, 500])
def test_nonsense_instead_of_the_list(m, raw, capsys):
    m.o.mode = {"ps": raw}
    assert m.at(0, m.game) == [] and m.o.asked == [] and m.said() == []
    assert cli.main(["pause", "status"]) == 0 and "Ollama does not answer" in capsys.readouterr().out


def test_nonsense_rows_are_checked_before_they_reach_a_line(m):
    bad = [None, 3, [], {}, {"name": 5}, {"name": ""}, {"name": "a b"}, {"name": "x\ny"}, {"name": "\x1b[31m"}, {"name": "-x"},
           {"name": "n" * 300}]
    rows = bad + [{"name": "ok:1", "size": "9", "expires_at": 4}, {"name": "ok:2", "size": -1, "size_vram": True},
                  {"name": "ok:3", "size": 1e400}]
    m.o.mode = {"ps": json.dumps({"models": rows}).encode()}
    m.at(0, m.game)
    assert m.o.asked == ["ok:1", "ok:2", "ok:3"] and all("an unknown amount of memory" in t for t in m.said())
    m.o.mode = {"ps": json.dumps({"models": [{"name": f"m{i}"} for i in range(500)]}).encode()}
    assert len(po.look()) == po.MODELS_MAX


def test_only_the_local_address_no_redirect(m, monkeypatch):
    for url in ("http://10.0.0.5:11434", "https://127.0.0.1:1", "http://ollama.com", "file:///etc/passwd", "off", "http://[",
                "http://127.0.0.1:99999"):
        monkeypatch.setenv(po.VAR, url)
        assert po.address() is None, url
    monkeypatch.delenv(po.VAR)
    assert po.address() == ("127.0.0.1", 11434) and health.OLLAMA_URL.startswith("http://127.0.0.1:11434/")


# --- loaded again in the same hold ------------------------------------------------------------------------------------
def test_idle_model_that_came_back_is_unloaded_again(m):
    m.at(0, m.game)
    m.o.load(BIG)
    assert m.at(60) == [] and m.o.asked == []                             # the first look at it
    assert m.at(59) is None and len(m.at(1)) == 1 and m.o.models == {}    # unused for 60 s


def test_idle_never_while_short_requests_go_on(m):
    m.at(0, m.game)
    m.o.load(BIG)
    for _ in range(30):
        m.at(60)
        m.o.use(BIG)
    assert m.o.asked == [] and m.said() == []


def test_idle_wait_doubles_for_a_job_with_long_requests(m):
    """Each request takes 3 min, so `expires_at` stands still meanwhile; the job loads the model again every time."""
    m.o.load(BIG)
    m.at(0, m.game)
    for i in range(120):                                                  # two hours, a look a minute
        if BIG not in m.o.models:
            m.o.load(BIG)
        elif i % 3 == 0:
            m.o.use(BIG)
        m.at(60)
    assert len(m.o.asked) <= 4                                            # the begin's, then after 1 and 2 min


def test_idle_no_look_at_a_request_that_runs_past_its_expiry(m):
    m.at(0, m.game)
    m.o.load(BIG, busy=True, keep=90)
    for _ in range(10):
        m.at(60)
    assert len(m.o.asked) <= 1                                            # 60 s unused at most once, never past the 90 s


def test_idle_rule_survives_the_pause_ending_during_the_game(m):
    m.comms = m.game
    pause.line()
    pause.pause("cli")
    po.one_round()
    m.o.load(BIG)
    pause.resume("cli")
    assert m.at(60) == [] and m.o.asked == []                             # the game's hold is no new one
    assert len(m.at(60)) == 1


# --- never Ve's own model: the quiet time, a pause by hand -----------------------------------------------------------------
def test_pause_models_quiet_time_leaves_a_model_alone(m):
    """20 Dec: the game closed at 13:19, Ve opened a page that uses the 12B model at 13:22, the hold lasts until 13:29."""
    m.at(0, m.game)
    assert m.at(60, OTHER) is None and pause.app_hold() and m.spawned == [1]
    looks = m.o.looks
    m.o.load(BIG)
    for _ in range(8):
        assert m.at(60) is None and po.one_round() == []                  # a round started by anything does nothing either
    assert pause.app_hold() and m.o.asked == [] and m.o.looks == looks and m.spawned == [1]


def test_pause_models_quiet_time_opened_again_is_a_new_beginning(m):
    m.at(0, m.game)
    since = pause.read()["app"]["since_ts"]
    for n in (1, 2):
        m.at(120, OTHER)
        m.o.load(BIG)
        lines = m.at(60, m.game)                                          # at once, not after a minute unused
        assert len(lines) == 1 and "Memory freed for Teamfight Tactics" in lines[0] and m.o.asked == [BIG] * n
        assert pause.read()["app"]["since_ts"] == since                   # one hold
    opened = pause.read()["app"]["open_ts"]
    m.at(60)
    assert pause.read()["app"]["open_ts"] == opened > since


@pytest.mark.parametrize("comms", [OTHER, None])
def test_pause_models_quiet_begins_during_a_round(m, monkeypatch, comms):
    """The app is closed (or `ps` fails) after the first request: the second model is not asked, the 10 s old look is not used."""
    m.o.load(BIG)
    m.o.load(SMALL)
    real = po._unload

    def unload(name):
        m.comms = comms
        m.env["t"][0] += 1
        return real(name)
    monkeypatch.setattr(po, "_unload", unload)
    monkeypatch.setattr(pause, "_ps", lambda: None if m.comms is None else list(m.comms))
    m.at(0, m.game)
    assert m.o.asked == [BIG] and SMALL in m.o.models


def test_pause_models_quiet_idle_model_is_looked_at_again_too(m, monkeypatch):
    """Not a begin: the model is due as idle, with a pause by hand on; the app closes while Ollama answers the look."""
    pause.pause("cli")
    po.one_round()
    assert m.at(10, m.game) == []
    m.o.load(BIG)
    assert m.at(60) == [] and m.o.asked == []                             # the first look at it
    real = po.look

    def look():
        m.comms = OTHER
        m.env["t"][0] += 1
        return real()
    monkeypatch.setattr(po, "look", look)
    assert m.at(60) == [] and m.o.asked == []


def test_pause_models_quiet_pause_by_hand_asks_once(m):
    m.o.load(BIG)
    pause.pause("cli")
    assert len(po.one_round()) == 1 and m.o.asked == [BIG]
    m.o.load(BIG)                                                         # everything of ccbridge stands still: this is Ve
    looks = m.o.looks
    for _ in range(10):
        assert m.at(60) is None and po.one_round() == []
    assert m.o.asked == [BIG] and m.o.looks == looks and m.spawned == [1]
    assert len(m.at(60, m.game)) == 1 and m.o.asked == [BIG, BIG]         # a game under the pause: its own begin
    m.at(60, OTHER)
    m.o.load(BIG)
    assert m.at(60) is None and po.one_round() == [] and BIG in m.o.models


def test_pause_models_quiet_second_pause_on_leaves_a_model_alone(m, capsys):
    m.o.load(BIG)
    pause.pause("board")
    assert len(po.one_round()) == 1
    m.o.load(BIG)
    assert pause.pause("cli")["note"] == "paused already"
    assert m.spawned == [1] and po.one_round() == [] and po.main() == 0 and m.o.asked == [BIG]
    capsys.readouterr()
    assert cli.main(["pause", "on", "--dry-run"]) == 0 and "Ollama" not in capsys.readouterr().out
    m.at(60, m.game)                                                      # a game's round under the pause
    m.o.load(BIG)
    pause.pause("cli")
    assert po.one_round() == [] and m.o.asked == [BIG, BIG]               # the idle rule decides, not the call
    m.at(60, OTHER)
    pause.resume("cli")
    pause.pause("cli")
    assert len(po.one_round()) == 1 and m.o.asked == [BIG] * 3            # the next pause is a new beginning


def test_pause_models_quiet_pause_of_an_older_ccbridge(m):
    """Its record has no `on_seq`: `since_ts`, the same beginning at every call."""
    pause.pause("cli")
    pause.update(lambda d: d.pop("on_seq"))
    assert po.one_round() == []
    m.o.load(BIG)
    pause.pause("cli")
    assert po.one_round() == [] and m.o.asked == []


@pytest.mark.parametrize("answers_at", [3, None])
def test_pause_models_quiet_pause_begins_while_ollama_is_slow(m, monkeypatch, answers_at):
    """Three looks, then the begin is over: a later round would take a model Ve loaded since."""
    m.o.load(BIG)
    m.o.mode = {"ps": 500}
    real, n = po.look, []

    def look():
        n.append(1)
        if len(n) == answers_at:
            m.o.mode = None
        return real()
    monkeypatch.setattr(po, "look", look)
    pause.pause("cli")
    assert len(po.one_round()) == (1 if answers_at else 0)
    if not answers_at:
        m.o.mode = None
        assert len(n) == po.TRIES and m.at(60) is None and po.main() == 0 and m.o.asked == []


def test_pause_models_quiet_status_says_nothing_is_unloaded(m, capsys):
    m.at(0, m.game)
    m.o.load(BIG)

    def status():
        assert cli.main(["pause", "status"]) == 0
        return capsys.readouterr().out
    assert f"unloaded once it is idle: the Ollama model {BIG}" in status()
    m.at(60, OTHER)
    out = status()
    assert f"not asked to unload now (only when a pause begins and while an app of pause_apps is open): the Ollama model {BIG}" in out
    assert "once it is idle" not in out and "would unload" not in out
    pause.pause("cli")
    assert "not asked to unload now" in status()
    m.at(60, m.game)
    m.o.load(BIG)
    assert "unloaded once it is idle" in status()


def test_pause_models_quiet_record_of_an_older_ccbridge(m):
    """Its app record has no `open_ts`: the open app counts from `since_ts`, the same beginning at every look."""
    m.at(0, m.game)
    pause.update(lambda d: d["app"].pop("open_ts"))
    assert m.at(60) == [] and m.at(10) is None
    assert pause.read()["app"]["open_ts"] == pause.read()["app"]["since_ts"]


# --- shown, and switched off -------------------------------------------------------------------------------------------
def test_status_and_dry_run_name_the_models(m, capsys):
    m.o.load(BIG)
    assert cli.main(["pause", "status"]) == 0
    out = capsys.readouterr().out
    assert "free: new work may start" in out and f"would unload the Ollama model {BIG} (8.1 GB)" in out
    assert cli.main(["pause", "on", "--dry-run"]) == 0
    assert f"would unload: the Ollama model {BIG} (8.1 GB)" in capsys.readouterr().out
    m.comms = m.game
    m.env["t"][0] += 20
    assert cli.main(["pause", "status"]) == 0
    assert f"unloaded once it is idle: the Ollama model {BIG} (8.1 GB)" in capsys.readouterr().out
    assert m.o.asked == [] and m.spawned == []


def test_status_for_the_board_never_asks_ollama(m):
    m.o.load(BIG)
    pause.status()
    pause.pause("board", dry_run=True)
    assert m.o.looks == 0


def test_off_is_as_before(m, capsys):
    m.setting["pause_unload_models"] = False
    assert config.DEFAULTS["pause_unload_models"] is True
    m.o.load(BIG)
    assert m.at(0, m.game) is None and po.one_round() == []
    pause.pause("cli")
    cli.main(["pause", "status"])
    cli.main(["pause", "on", "--dry-run"])
    assert m.spawned == [] and m.o.looks == 0 and "Ollama" not in capsys.readouterr().out
    assert not (config.home() / po.NAME).exists()


# --- the real thing is out of reach ------------------------------------------------------------------------------------
def test_real_ollama_is_out_of_reach_of_every_test(_no_real_ollama, monkeypatch):
    assert os.environ[po.VAR] == "off" and po.address() is None and po.look() == {}
    child = subprocess.run([sys.executable, "-c", "from ccbridge import pause_ollama as p; print(p.address())"],
                           cwd=str(config.repo_root()), stdout=subprocess.PIPE, timeout=60)
    assert child.stdout.strip() == b"None" and _no_real_ollama.tried == []          # a test's children neither
    monkeypatch.delenv(po.VAR)                                            # a test that forgets: the guard sees it
    assert po.look() == {} and _no_real_ollama.tried == [("127.0.0.1", 11434)]
    assert health.check("ollama", {})[0] is False and len(_no_real_ollama.tried) == 2
    with pytest.raises(ConnectionRefusedError, match="test: no connection"):
        socket.create_connection(("localhost", 11434), timeout=1)
    _no_real_ollama.tried.clear()                                         # or this test would fail, as the next one shows


def test_real_ollama_guard_fails_the_test_that_tried(tmp_path):
    f = tmp_path / "test_bad.py"
    f.write_text("import pytest\nfrom conftest import _no_real_ollama\nfrom ccbridge import health\n\n"
                 "def test_bad():\n    health.check('ollama', {})\n")      # swallows the refusal
    tests = os.path.dirname(os.path.abspath(__file__))
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "conftest", "--rootdir",
                        str(tmp_path), str(f)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120, cwd=str(tmp_path),
                       env=dict(os.environ, PYTHONPATH=os.pathsep.join([tests, os.path.dirname(tests)])))
    assert r.returncode == 1 and b"tried to reach the real Ollama" in r.stdout, r.stdout[-2000:]
