# -*- coding: utf-8 -*-
"""Ve's questions on the board (`webask`, `web/home.js`): the list, the answer in place, who may send, and what the counts say. A real
board and terminal server on threads of this process, the queue of a home of its own, Home in headless Chrome. This process
stands under a job at times, so `sender` gives the process table a request is judged by. Every text is made up."""
import base64
import contextlib
import json
import os
import subprocess
import sys
import threading
import time
import unicodedata
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
from board_http import BoardConnection, serve  # noqa: E402
from chrome_page import CHROME  # noqa: E402
from chrome_shell import page as shell_page  # noqa: E402
from term_helpers import wait_until  # noqa: E402
from test_askq import ME, OPTS, w  # noqa: E402,F401 - w: a fixture
from ccbridge import (askq, boarddial, boardfacts, boardsock, cli_app, orch_ident, procenv, proctree, tasks,  # noqa: E402
                      termauth, termwait, webask, webmachine, webplans, webruns)

EVIL = "<img src=x onerror=\"document.title='bad'\"> which one?"
KEY = "0123456789ab"
HOME = ("GET", "/api/home.json")
browser = pytest.mark.skipif(not CHROME, reason="no Chrome")
N = 2 ** 22                                                        # a made-up process is N + n: Linux gives no real one such a number
SHELL = {N + 40: (1, N + 40, "/usr/lib/systemd/systemd --user"), N + 50: (N + 40, N + 50, "bash")}
PANE = {**SHELL, N + 60: (N + 40, N + 60, "/usr/bin/python3 -m ccbridge.ptyhost /x/term/pane1"), N + 61: (N + 60, N + 61, "bash")}


def sender(mp, above=None, env=None):
    """The process table as the board sees it: this process (the other end of every socket here) under the last of `above`
    ({pid: (parent, group, command)}), else under a plain shell. No question about a made-up process reaches the real system."""
    rows = dict(above or SHELL)
    rows[os.getpid()] = (max(rows), os.getpid(), "python3 -m ccbridge app")
    table = {p: (pp, pg, "start", text) for p, (pp, pg, text) in rows.items()}
    real_ps, real_sid, real_hidden = proctree._ps, os.getsid, procenv.hidden
    mp.setattr(proctree, "_ps", lambda cmd, until=None: dict(table) if cmd is proctree.PS_NOENV else real_ps(cmd, until))
    mp.setattr(os, "getsid", lambda p: rows[p][1] if p in rows else real_sid(p))
    mp.setattr(procenv, "environs", lambda pids: {p: (env or {}).get(p, []) for p in pids})
    mp.setattr(procenv, "hidden", lambda p: p < N and real_hidden(p))


class Board:
    def __init__(self, w, mp, cleanup):  # noqa: F811
        self.w, self.runs = w, w.tmp / "runs"
        self.runs.mkdir()
        mp.setenv("CLAUDE_CONFIG_DIR", str(w.tmp / "claude"))
        mp.setattr(webmachine, "body", lambda *a: (200, b'{"ok": false, "error": "No numbers in this test."}'))      # nothing of the real machine
        serve(str(self.runs), cleanup)
        self.login = termauth.new_login()
        sender(mp)

    def ask(self, text="Which port?", options=OPTS, ago=60, **kw):
        """A question of pane 1, `ago` seconds old -> its id."""
        self.w.be(ME)
        qid = askq.add(text, options, **kw)[0]["id"]
        at = self.w.home / "askq" / f"{qid}.json"
        at.write_text(json.dumps(dict(json.loads(at.read_text()), asked_ts=time.time() - ago)))
        return qid

    def req(self, method, path, doc=None, head=None):
        c = BoardConnection()
        try:
            h = {boardsock.LOGIN: self.login, **({} if doc is None else {"Content-Type": "application/json"}), **(head or {})}
            c.request(method, path, None if doc is None else json.dumps(doc), {k: v for k, v in h.items() if v is not None})
            r = c.getresponse()
            return r.status, json.loads(r.read())
        finally:
            c.close()

    def send(self, qid, choice=(), words="", head=None):
        return self.req("POST", webask.PATH, {"id": qid, "choice": list(choice), "words": words}, head)

    def home(self):
        return self.req(*HOME)[1]

    @contextlib.contextmanager
    def page(self):
        with shell_page(self.login) as (shell, call, js):
            p = Page(shell, call, js)
            p.until("document.querySelector('.hp-needs .hrow') || document.querySelector('.hp-needs').innerText.includes('Nothing waits')")
            yield p


class Page:
    def __init__(self, shell, call, js):
        self.shell, self.call, self.js = shell, call, js

    def until(self, expression):
        def there():
            try:
                return self.js(f"!!({expression})")
            except AssertionError as e:                            # the page is still being built: an element is not there yet
                if "TypeError" not in str(e):
                    raise
        assert wait_until(there, 20, 0.05), expression + "\n" + str(self.js("document.body.innerText"))[-1500:]

    def panel(self):
        return self.js("document.querySelector('.hp-needs').innerText")

    def rows(self):
        return self.js("[...document.querySelectorAll('.hp-needs .hrow')].map((e) => e.innerText)")

    def click(self, text):
        """A real click on the button that begins with `text`, once it takes one ("Send" waits a moment when a question opens)."""
        self.until("[...document.querySelectorAll('.hp-needs button')].some((e) => e.innerText.startsWith(%s) && !e.disabled)" % json.dumps(text))
        at = self.js("(() => { const b = [...document.querySelectorAll('.hp-needs button')].find((e) => e.innerText.startsWith(%s)); if (!b) return null;"
                     " b.scrollIntoView({block: 'center'}); const r = b.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; })()" % json.dumps(text))
        assert at, f"no button {text}: {self.rows()}"
        for kind in ("mousePressed", "mouseReleased"):
            self.call("Input.dispatchMouseEvent", type=kind, x=at[0], y=at[1], button="left", clickCount=1)

    def write(self, text):
        self.js("document.querySelector('.hopen textarea').focus()")
        self.call("Input.insertText", text=text)

    def words(self):
        return self.js("document.querySelector('.hopen textarea').value")

    def pressed(self):
        return self.js("[...document.querySelectorAll('.hopt[aria-pressed=\"true\"] > span')].map((e) => e.textContent)")

    def sent(self):
        return self.shell.asked.count(("POST", webask.PATH))

    def polled(self, n=1):
        """`n` more reads of Home's facts have begun and been drawn."""
        was = self.shell.asked.count(HOME)
        assert wait_until(lambda: self.shell.asked.count(HOME) >= was + n, 40, 0.1)
        time.sleep(0.4)


@pytest.fixture
def b(w, monkeypatch, request):  # noqa: F811
    return Board(w, monkeypatch, request.addfinalizer)


# --- P1: the list ---------------------------------------------------------------------------------------------------
@browser
def test_askq_ui_lists_open_questions_oldest_first(b):
    _p, t = b.w.plan(title="Move the lab")
    young = b.ask("Which colour?", ago=120, parks="the paint")
    old = b.ask("Which host?", ago=7200, parks="the copy", task=t.id)
    mid = b.ask("Which size?", [], ago=3600)
    done, gone = b.ask("Answered?", ago=9000), b.ask("Withdrawn?", ago=9000)
    askq.withdraw(gone, "not needed")
    assert b.send(done, ["Port 2"])[0] == 200
    rows = b.home()["needs_you"]
    assert [r["id"] for r in rows] == [old, mid, young]
    assert (rows[0]["title"], rows[0]["ask"]["parks"], bool(rows[0]["plan"])) == ("Which host?", "the copy", True)
    with b.page() as page:
        seen = page.rows()
        assert [next(x for x in ("host", "size", "colour") if f"Which {x}?" in r) for r in seen] == ["host", "size", "colour"]
        for text in ("Move the lab", "repoA", "2 h", "Waits for it: the copy", "Port 1", "recommended"):
            assert text in seen[0], (text, seen[0])
        assert "(Recommended)" not in seen[0]
        assert "waits for it: the paint" in seen[2] and "Send" not in seen[2]      # one is open at a time
        assert "3 questions" in page.panel()


def test_askq_ui_a_damaged_question_hides_no_other(b):
    b.w.plan()
    qid, bad = b.ask(), b.ask("Broken?")
    (b.w.home / "askq" / f"{bad}.json").write_text("{")
    rows = {r["id"]: r for r in b.home()["needs_you"]}
    assert set(rows) == {qid, bad} and rows[bad]["ask"]["broken"] and "cannot be read" in rows[bad]["title"]


def test_askq_ui_an_entry_of_a_wrong_shape_is_shown_as_damaged(b):
    b.w.plan()
    qid, bad = b.ask(), b.ask("Broken?")
    at = b.w.home / "askq" / f"{bad}.json"
    whole = json.loads(at.read_text())
    for doc in ({}, {k: v for k, v in whole.items() if k != "state"}, {**whole, "state": "new"}, {**whole, "text": 5}, {**whole, "id": "Q99"},
                {**whole, "options": [{}]}, {**whole, "options": ["Go"]}, {**whole, "options": 3}, {**whole, "plan": {"id": 1}}, {**whole, "asked_ts": "now"},
                {**whole, "asked_ts": float("nan")}, {**whole, "state": "answered", "task": ["x"]}):
        at.write_text(json.dumps(doc))
        st, home = b.req(*HOME)
        rows = {r["id"]: r for r in home.get("needs_you", ())}
        assert st == 200 and set(rows) == {qid, bad} and rows[bad]["ask"]["broken"] and not rows[qid]["ask"]["broken"], doc
        assert b.req("GET", "/api/plans.json")[0] == 200, doc
    for state in ("taken", "withdrawn"):                           # over: nobody has to see it, whatever its shape
        at.write_text(json.dumps({"state": state}))
        assert [r["id"] for r in b.home()["needs_you"]] == [qid]


@browser
def test_askq_ui_unreadable_queue_is_said(b):
    b.w.plan()
    b.ask()
    d = b.w.home / "askq"
    d.chmod(0)
    try:
        with shell_page(b.login) as (shell, call, js):
            page = Page(shell, call, js)
            page.until("document.querySelector('.hp-needs').innerText.includes('could not read what waits for you')")
            assert "Loading" not in page.panel() and "Nothing waits" not in page.panel()
            d.chmod(0o700)
            page.until("document.querySelector('.hp-needs .hopen')")           # it tries again
    finally:
        d.chmod(0o700)


@browser
def test_askq_ui_direction_characters_are_not_shown(b):
    b.w.plan()
    raw = "\u202eti eteleD"
    qid = b.ask("Which\u2066 one?", options=[{"label": raw, "description": "a\u202eb"}, {"label": "Go"}, {"label": "Go\u200b"}, {"label": "Tiếng Việt 👩\u200d💻 ❤\ufe0f"}],
                parks="x\u202ey")
    with b.page() as page:
        text = page.js("document.querySelector('.hp-needs').textContent")
        assert not set(text) & set("\u202e\u2066\u200b")
        names = page.js("[...document.querySelectorAll('.hopt > span')].map((e) => e.textContent)")
        assert names == ["<U+202E>ti eteleD", "Go", "Go<U+200B>", "Tiếng Việt 👩\u200d💻 ❤\ufe0f"]
        page.click("<U+202E>ti")
        page.click("Send")
        page.until("document.querySelector('.hp-needs').innerText.includes('Nothing waits')")
    assert askq.get(qid)["choice"] == [raw]                        # the answer names the option as the queue has it


def test_askq_ui_a_lone_surrogate_hides_no_question(b):
    b.w.plan()
    qid = b.ask()
    new = b.ask("Which \udcff one?", [{"label": "Go \ud83d", "description": "a\ude00"}, {"label": "Stop"}], header="h\udcff", parks="p\udcff")
    st, home = b.req(*HOME)
    rows = {r["id"]: r for r in home["needs_you"]}
    assert st == 200 and set(rows) == {qid, new} and rows[new]["title"] == "Which \ufffd one?" and not rows[new]["ask"]["broken"]
    assert b.send(new, [rows[new]["ask"]["options"][0]["label"]], "so \ud83d")[0] == 200
    assert (askq.get(new)["choice"], askq.get(new)["words"]) == (["Go \ufffd"], "so \ufffd")
    assert askq.askq_file._answered({"tool_response": {"answers": {"Which \udcff one?": "Stop"}}}, askq.get(new)["text"])     # its dialog opened after all
    bad = b.ask("Broken?")                                         # a file from before, or one that was changed by hand
    at = b.w.home / "askq" / f"{bad}.json"
    whole = json.loads(at.read_text())
    for part in ({"text": "x\udcff"}, {"options": [{"label": "\ud83d"}]}, {"plan": "p" * 5000}):
        at.write_text(json.dumps({**whole, **part}))
        st, home = b.req(*HOME)
        rows = {r["id"]: r for r in home.get("needs_you", ())}
        assert st == 200 and set(rows) == {qid, bad} and rows[bad]["ask"]["broken"] and not rows[qid]["ask"]["broken"], part
        for path in ("/api/plans.json", "/api/runs.json"):
            assert b.req("GET", path)[0] == 200, (path, part)


PAIRS = [("Go\u200b", "Go\u200c"), ("Go \u2192 x", "Go \u2192\ufe0f x"), ("Go", "Go\u2800"), ("Go\u200b", "Go<U+200B>"), ("Go \u2764", "Go \u2764\ufe0f"),
         ("\U0001f469\U0001f4bb", "\U0001f469\u200d\U0001f4bb"), ("Ti\u1ebfng", "Tie\u0302\u0301ng"), ("Go (Recommended)", "Go (recommended)"),
         ("Go\ue000", "Go\ue001"), ("1\u20e3", "1\ufe0f\u20e3")]


@browser
def test_askq_ui_no_two_labels_look_the_same(b):
    b.w.plan()
    drawn = "[...document.querySelectorAll('.hopt > span')].map((e) => e.textContent)"
    for i, pair in enumerate(PAIRS):
        qid = b.ask(f"Which {i}?", [{"label": x} for x in pair])
        names = [o["shown"] for o in b.home()["needs_you"][0]["ask"]["options"]]
        plain = [unicodedata.normalize("NFC", n.replace("\u200d", "").replace("\ufe0f", "")) for n in names]
        assert plain[0] != plain[1] and not set("".join(names)) & set("\u200b\u200c\u2800\ue000\ue001"), (pair, names)
        if i in (0, 7):
            with b.page() as page:
                assert page.js(drawn) == names
        assert b.send(qid, [pair[1]])[0] == 200
        assert askq.get(qid)["choice"] == [pair[1]]
    b.ask("Fine?", [{"label": x} for x in ("Go (Recommended)", "Go", "Ti\u1ebfng Vi\u1ec7t \U0001f469\u200d\U0001f4bb 1\ufe0f\u20e3")])
    assert [o["shown"] for o in b.home()["needs_you"][0]["ask"]["options"]] == ["Go", "Go", "Ti\u1ebfng Vi\u1ec7t \U0001f469\u200d\U0001f4bb 1\ufe0f\u20e3"]


@browser
def test_askq_ui_keeps_permission_and_dialog_entries(b, monkeypatch):
    b.w.plan()
    b.ask()
    f = boardfacts.Facts(str(b.runs), time.time())
    f.doc = dict(f.doc, terminal_waiting=2, repos=[{"repo": b.w.repo, "term_key": KEY}])
    waits = {KEY: [{"pane": n, "kind": k, "at": "2026-12-24T10:00:00+0700", "name": "repoA"} for n, k in ((1, "permission"), (2, "question"))]}
    with monkeypatch.context() as m:
        m.setattr(termwait, "all_waiting", lambda names=False: waits)
        rows = f.needs_you()
    assert [(r["kind"], r["action"], bool(r["ask"])) for r in rows] == [("decision", None, True), ("pane", "Answer", False), ("pane", "Answer", False)]
    monkeypatch.setattr(boardfacts.Facts, "needs_you", lambda self, person=None: rows)
    with b.page() as page:
        page.until("document.querySelectorAll('.hp-needs .hrow').length === 3")
        seen = page.rows()
        assert "it asks for a permission" in seen[1] and "it asked a question" in seen[2]
        assert page.js("[...document.querySelectorAll('.hp-needs .hrow a')].map((e) => e.getAttribute('href'))") == [f"#/terminal/{KEY}/1", f"#/terminal/{KEY}/2"]


@browser
def test_askq_ui_text_is_never_html(b):
    b.w.plan(title="<b>plan</b>")
    b.ask(EVIL, [{"label": "<i>one</i>", "description": "<u>d</u>"}, {"label": "two"}], header="<s>h</s>", parks="<em>p</em>")
    with b.page() as page:
        row, = page.rows()
        for text in (EVIL, "<i>one</i>", "<u>d</u>", "<s>h</s>", "<em>p</em>", "<b>plan</b>"):
            assert text in row, (text, row)
        assert page.js("document.querySelectorAll('.hp-needs .hrow :is(img, i, u, s, b, em)').length") == 0
        assert page.js("document.title") != "bad"


# --- P2: the answer in place ----------------------------------------------------------------------------------------
@browser
def test_askq_ui_answer_with_option_then_the_next_is_there(b):
    b.w.plan()
    first, second = b.ask("First?", ago=900), b.ask("Second?", ago=60)
    with b.page() as page:
        page.click("Port 2")
        page.click("Port 1")                                       # one choice: the later one
        assert page.pressed() == ["Port 1"] and not page.sent()    # a choice alone sends nothing
        page.click("Send")
        page.until("document.querySelector('.hopen').innerText.includes('Second?')")
        assert len(page.rows()) == 1 and page.pressed() == [] and page.sent() == 1
        e = askq.get(first)
        assert (e["state"], e["choice"], e["channel"]) == ("answered", ["Port 1 (Recommended)"], "app") and e["answered_by"]
        assert askq.get(second)["state"] == "open"


ANSWER = "[...document.querySelectorAll('.hp-needs .hrow button')].find((e) => e.innerText === 'Answer').click()"


@browser
@pytest.mark.parametrize("opened", ["sent", "withdrawn"])
def test_askq_ui_double_click_sends_one_answer(b, opened):
    b.w.plan()
    first, second = b.ask("First?", ago=900), b.ask("Second?", ago=60)
    with b.page() as page:
        page.js(ANSWER)                                            # the second one, left half written
        page.until("document.querySelector('.hopen').innerText.includes('Second?')")
        page.write("no, unless")
        page.js(ANSWER)
        page.until("document.querySelector('.hopen').innerText.includes('First?')")
        page.click("Port 2")
        page.until("!document.querySelector('.hqa > button:last-child').disabled")
        x, y = page.js("(() => { const r = document.querySelector('.hqa > button:last-child').getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; })()")
        if opened == "withdrawn":                                  # the next one opens by itself, just before the click
            askq.withdraw(first, "not needed")
            page.until("document.querySelector('.hopen').innerText.includes('Second?')")
        for n in (1, 2):                                           # one double click, the pointer does not move
            for kind in ("mousePressed", "mouseReleased"):
                page.call("Input.dispatchMouseEvent", type=kind, x=x, y=y, button="left", clickCount=n)
            time.sleep(0.2)
        page.until("document.querySelector('.hopen').innerText.includes('Second?')")
        page.until("!document.querySelector('.hqa > button:last-child').disabled")             # the moment is over
        assert page.sent() == (opened == "sent") and still_open(second) and page.words() == "no, unless"
        page.click("Send")
        page.until("document.querySelector('.hp-needs').innerText.includes('Nothing waits')")
    assert askq.get(second)["words"] == "no, unless" and askq.get(first)["state"] == ("answered" if opened == "sent" else "withdrawn")


@browser
def test_askq_ui_double_click_on_answer_sends_nothing(b):
    b.w.plan()
    b.ask("First?", ago=900)
    second = b.ask("Second?", ago=60)
    with b.page() as page:
        page.js(ANSWER)
        page.until("document.querySelector('.hopen').innerText.includes('Second?')")
        page.write("no, unless")
        page.js(ANSWER)
        page.until("document.querySelector('.hopen').innerText.includes('First?')")
        rest = "document.querySelector('.hqa > button:last-child').dispatchEvent(new MouseEvent('click', {bubbles: true, detail: %d}))"
        page.js(ANSWER + "; " + rest % 2)                          # the second click of the double click lands on Send
        time.sleep(0.4)
        assert not page.sent() and still_open(second)
        page.js(rest % 1)                                          # a click of its own does send, at once
        page.until("document.querySelector('.hopen').innerText.includes('First?')")
    assert askq.get(second)["words"] == "no, unless"


@browser
def test_askq_ui_answer_with_words_only_and_beside_an_option(b):
    b.w.plan()
    first, second = b.ask("First?", ago=900), b.ask("Second?", ago=60)
    words = "Cổng 8080, nhưng chỉ sau 18 giờ."
    with b.page() as page:
        assert page.js("document.querySelector('.hqa > button:last-child').disabled")
        page.write(words)
        page.click("Send")
        page.until("document.querySelector('.hopen').innerText.includes('Second?')")
        assert page.words() == ""
        page.click("Port 2")
        page.write("only at night")
        page.click("Send")
        page.until("document.querySelector('.hp-needs').innerText.includes('Nothing waits for you.')")
    assert [(askq.get(q)["choice"], askq.get(q)["words"]) for q in (first, second)] == [([], words), (["Port 2"], "only at night")]


@browser
def test_askq_ui_answer_with_several_options(b):
    b.w.plan()
    qid = b.ask("Which ones?", [{"label": x} for x in ("a1", "b2", "c3")], multi=True)
    with b.page() as page:
        for x in ("c3", "b2", "a1", "b2"):
            page.click(x)
        assert page.pressed() == ["a1", "c3"]
        page.click("Send")
        page.until("document.querySelector('.hp-needs').innerText.includes('Nothing waits for you.')")
    assert askq.get(qid)["choice"] == ["a1", "c3"]


@browser
def test_askq_ui_draft_survives_refresh(b):
    b.w.plan()
    b.ask("First?", ago=900)
    with b.page() as page:
        page.write("half wri")
        page.click("Port 2")
        b.ask("Older?", ago=5000)                                  # the list changes under the hand
        page.until("document.querySelectorAll('.hp-needs .hrow').length === 2")
        assert "First?" in page.js("document.querySelector('.hopen').innerText") and page.words() == "half wri"
        page.js("window.ccbOld = true")
        page.call("Page.reload")
        page.until("!window.ccbOld && document.querySelectorAll('.hp-needs .hrow').length === 2")
        page.until("document.querySelector('.hopen').innerText.includes('First?')")
        assert (page.words(), page.pressed(), page.sent()) == ("half wri", ["Port 2"], 0)


@browser
def test_askq_ui_composition_enter_sends_nothing_and_text_stays_whole(b):
    b.w.plan()
    qid = b.ask()
    with b.page() as page:
        page.write("Cổng ")
        page.js("void (window.ccbField = document.querySelector('.hopen textarea'))")
        for text in ("v", "vi", "việ", "việt"):
            page.call("Input.imeSetComposition", text=text, selectionStart=len(text), selectionEnd=len(text))
        page.js("void window.ccbField.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', keyCode: 229, isComposing: true, bubbles: true, cancelable: true}))")
        b.ask("Older?", ago=5000)                                  # a redraw is due while the word is being composed
        page.polled(2)
        assert page.js("document.activeElement === window.ccbField && window.ccbField.value") == "Cổng việt"
        page.call("Input.insertText", text="việt")
        for kind in ("keyDown", "keyUp"):                          # a plain Enter is a new line
            page.call("Input.dispatchKeyEvent", type=kind, key="Enter", code="Enter", windowsVirtualKeyCode=13, **({"text": "\r"} if kind == "keyDown" else {}))
        page.until("document.querySelectorAll('.hp-needs .hrow').length === 2")
        assert page.words() == "Cổng việt\n" and not page.sent() and askq.get(qid)["state"] == "open"


@browser
def test_askq_ui_withdrawn_question_sends_nothing(b):
    b.w.plan()
    gone, twice = b.ask("Gone?", ago=900), b.ask("Twice?", ago=60)
    with b.page() as page:
        page.click("Port 2")
        askq.withdraw(gone, "the plan changed")
        page.click("Send")
        page.until("document.querySelector('.hp-needs').innerText.includes('was withdrawn: the plan changed. Nothing was sent.')")
        page.until("document.querySelector('.hopen').innerText.includes('Twice?')")
    e = askq.get(gone)
    assert e["state"] == "withdrawn" and not e.get("choice")
    assert b.send(twice, ["Port 1 (Recommended)"])[0] == 200
    st, doc = b.send(twice, ["Port 2"])
    assert (st, doc["state"]) == (409, "answered") and "already answered. Nothing was sent." in doc["error"]
    assert askq.get(twice)["choice"] == ["Port 1 (Recommended)"]


# --- P3: only Ve ----------------------------------------------------------------------------------------------------
def still_open(qid):
    e = askq.get(qid)
    return e["state"] == "open" and not e.get("choice") and not e.get("words")


def test_askq_ui_answer_without_login_is_refused(b):
    b.w.plan()
    qid = b.ask()
    for login in (None, "", "0" * 64):
        assert b.send(qid, ["Port 2"], head={boardsock.LOGIN: login})[0] == 401
    assert still_open(qid)
    assert b.send(qid, ["Port 2"])[0] == 200                       # the same request with a login


@pytest.mark.parametrize("above, env", [
    (PANE, None),
    ({**SHELL, N + 60: (N + 40, N + 60, "python3 -m ccbridge _runner /x/jobs/j1"), N + 61: (N + 60, N + 61, "bash")}, None),
    ({**SHELL, N + 60: (N + 50, N + 60, "python3 -m ccbridge.reqbg_proc R1")}, None),
    ({**SHELL, N + 60: (N + 50, N + 60, "claude --resume x")}, None),
    ({**SHELL, N + 60: (N + 50, N + 60, "/x/share/claude/versions/2.1.0 -p")}, None),
    ({**SHELL, N + 60: (N + 50, N + 60, "node /x/node_modules/@anthropic-ai/claude-code/cli.js")}, None),
    ({**PANE, N + 70: (1, N + 61, "sh -c left")}, None),                    # left behind: its parent is gone, its group's leader is the pane's
    (SHELL, {N + 50: [orch_ident._WORKER_VARS[0].encode() + b"=x"]}),
], ids=["pane", "job", "background", "claude", "version", "node", "left-behind", "environment"])
def test_askq_ui_pane_with_a_valid_login_is_refused(b, monkeypatch, above, env):
    b.w.plan()
    qid = b.ask()
    sender(monkeypatch, above, env)
    st, doc = b.send(qid, ["Port 2"])
    assert st == 403 and "this comes from" in doc["error"] and still_open(qid)


HIDE = "import ctypes, time\nif %d: ctypes.CDLL(None).prctl(4, 0, 0, 0, 0)\nprint('up', flush=True)\ntime.sleep(60)"     # 4: PR_SET_DUMPABLE


@pytest.mark.skipif(sys.platform != "linux", reason="/proc")
def test_askq_ui_hidden_environment_is_refused(monkeypatch):
    mark, sshd = orch_ident._WORKER_VARS[0], N + 30
    ours, hidden, environs, getsid = procenv.ours, procenv.hidden, procenv.environs, os.getsid

    def told(hide, parent=1, uid=None):
        """`refusal` of a real process with a worker's mark, its place in the table made up; `uid`: is the parent this account's?"""
        p = subprocess.Popen([sys.executable, "-c", HIDE % hide], env={"PATH": os.environ["PATH"], mark: "1"}, stdout=subprocess.PIPE, start_new_session=True)
        try:
            p.stdout.readline()
            table = {p.pid: (parent, p.pid, "start", "sshd: x@notty"), sshd: (1, sshd, "start", "sshd")}
            with monkeypatch.context() as m:
                m.setattr(proctree, "_ps", lambda cmd, until=None: table)
                m.setattr(procenv, "ours", lambda pid: uid if pid == sshd else ours(pid))
                m.setattr(procenv, "hidden", lambda pid: pid != sshd and hidden(pid))
                m.setattr(procenv, "environs", lambda pids: {**environs([x for x in pids if x != sshd]), **{x: [] for x in pids if x == sshd}})
                m.setattr(os, "getsid", lambda pid: sshd if pid == sshd else getsid(pid))
                assert procenv.hidden(p.pid) is bool(hide)
                return webask.refusal(p.pid)
        finally:
            p.kill()
            p.wait()
            p.stdout.close()
    assert "worker's or a pane's" in told(0)
    assert told(1) == told(1, sshd, True) == told(1, sshd, None) == webask.UNKNOWN      # whatever it calls itself
    assert told(1, sshd, False) is None                              # root's sshd started it: Ve's login over SSH


def test_askq_ui_dialled_login_from_a_pane_is_refused(b, monkeypatch, capsys):
    b.w.plan()
    qid, dialled = b.ask(), []
    monkeypatch.setattr(boarddial, "main", lambda *a: dialled.append(1) or 0)
    monkeypatch.setattr(cli_app.orchestrator, "refuse_inside_worker", lambda *a, **k: None)      # a pane passes it
    sender(monkeypatch, PANE)
    assert cli_app.dial() == 1 and "under a pane" in capsys.readouterr().err and not dialled
    dial = {boardsock.LOGIN: termauth.new_login(ttl=600)}          # what `app dial` makes, however the pane came by it
    assert b.send(qid, ["Port 2"], head=dial)[0] == 403 and still_open(qid)
    # Ve's own client on another machine: sshd, a shell, the dial
    sender(monkeypatch, {N + 30: (1, N + 30, "sshd: /usr/sbin/sshd -D"), N + 31: (N + 30, N + 31, "sshd: x@notty"),
                         N + 32: (N + 31, N + 32, "bash -c ccbridge app dial")})
    assert cli_app.dial() == 0 and dialled == [1]
    assert b.send(qid, ["Port 2"], head=dial)[0] == 200


@pytest.mark.parametrize("at, name, value", [
    (boardsock, "peer", None), (proctree, "_ps", lambda *a, **k: None), (procenv, "environs", lambda pids: {p: None for p in pids}),
    (procenv, "over", lambda pid: True)], ids=["pid", "table", "environment", "gone"])
def test_askq_ui_unknown_peer_is_refused(b, monkeypatch, at, name, value):
    b.w.plan()
    qid = b.ask()
    if name == "peer":                                             # 0: of another pid namespace; the other is in no table
        assert webask.refusal(0) == webask.refusal(2 ** 22 + 1) == webask.UNKNOWN
        real, me = boardsock.peer, threading.get_ident()           # the client of this test asks who answers it, too
        value = lambda sock: real(sock) if threading.get_ident() == me else (0, os.getuid())  # noqa: E731
    with monkeypatch.context() as m:
        m.setattr(at, name, value)
        st, doc = b.send(qid, ["Port 2"])
    assert st == 403 and webask.UNKNOWN in doc["error"] and still_open(qid)


def test_askq_ui_answer_from_another_origin_is_refused(b):
    b.w.plan()
    qid = b.ask()
    for head in ({"Origin": "https://evil.example"}, {"Origin": "null"}, {"Sec-Fetch-Site": "cross-site"}):
        assert b.send(qid, ["Port 2"], head=head)[0] == 403
    assert b.send(qid, ["Port 2"], head={"Content-Type": "text/plain"})[0] == 400       # what a foreign page may send unasked
    assert b.req("GET", webask.PATH)[0] == 405
    assert still_open(qid)
    assert b.send(qid, ["Port 2"], head={"Origin": "ccbridge://board"})[0] == 200


def test_askq_ui_a_wrong_answer_is_said_and_not_written(b):
    b.w.plan()
    qid = b.ask()
    for choice in ([], ["no such option"], ["Port 2", "Port 1 (Recommended)"]):
        assert b.send(qid, choice)[0] == 409, choice
    assert b.send("Q99", ["Port 2"])[0] == 409 and b.req("POST", webask.PATH, {"id": 1})[0] == 400
    assert b.send(qid, [], "x" * (webask.BODY_MAX + 1))[0] == 413
    assert still_open(qid)


# --- P4: plans and counts -------------------------------------------------------------------------------------------
def shown(b, pid):
    """(state, its open questions) of the plan on Home, and whether the Plans page says that it goes on."""
    f = boardfacts.Facts(str(b.runs), time.time())
    run = f.of_task[pid]["id"]
    p = next(p for p in f.plans() if p["id"] == run)
    row = next(p for p in webplans.Facts(str(b.runs), time.time()).plans()["plans"] if p["id"] == run)
    return p["state"], p["asks"], row["goes_on"]


@pytest.mark.parametrize("status", ["running", "queued", "needs_orchestrator"])
def test_askq_ui_plan_with_other_work_runs_with_a_mark(b, monkeypatch, status):
    p, t = b.w.plan()
    t.update(status="active")
    other = tasks.new_task("other", repo=b.w.repo, plan=p.id, owner=ME)
    other.update(status="active")
    b.ask(task=t.id)
    real = webruns.runs_doc

    def doc(*a, **kw):
        d = real(*a, **kw)
        return dict(d, runs=[dict(r, status=status) if r["title"] == "other" else r for r in d["runs"]])
    monkeypatch.setattr(webruns, "runs_doc", doc)
    assert shown(b, p.id) == ("running", 1, True)


def test_askq_ui_plan_with_nothing_else_needs_you(b):
    p, t = b.w.plan()
    b.ask("Which port?", ago=500, task=t.id)
    t.update(status="active")
    tasks.new_task("other", repo=b.w.repo, plan=p.id, owner=ME).update(status="done", merged="abc", finished="2026-12-26T10:00:00+0700")
    assert shown(b, p.id) == ("needs_you", 1, False)
    assert [x["now"] for x in b.home()["plans"]] == ["Which port?"]


@browser
def test_askq_ui_counts_agree(b):
    _p, t = b.w.plan()
    t.update(status="active")
    b.ask("One?", ago=900, task=t.id)
    b.ask("Two?", ago=600)
    b.ask("Three?", ago=300)
    t.update(needs_ve={"question": "One?", "since": "2026-12-26T10:00:00+0700"})      # the task's mark of the same question
    home, runs = b.home(), b.req("GET", "/api/runs.json")[1]
    mine = [n for n in runs["needs"] if n["who"] == "ve"]
    assert len(home["needs_you"]) == len(mine) == sum(x["asks"] for x in home["plans"]) == 3
    with b.page() as page:
        assert "3 questions" in page.panel()
        page.js("location.hash = '#/plans'")
        page.until("document.querySelector('a.pl-prow') && document.querySelector('a.pl-prow').innerText.includes('3 need you')")
        assert page.js("[...document.querySelectorAll('a.pl-line')].filter((e) => e.innerText.includes('answer it on Home')).length") == 3


@pytest.mark.parametrize("here", (True, False), ids=("in the queue", "its entry elsewhere"))
def test_askq_ui_answered_marks_the_task_but_asks_nobody(b, here):
    """Answered and not taken: the task keeps its mark, and no page or count shows it as a question, also when the queue here lacks it."""
    p, t = b.w.plan()
    t.update(status="active")
    qid = b.ask("One?", ago=900, task=t.id)
    assert b.req("POST", webask.PATH, {"id": qid, "choice": [], "words": "Yes."})[0] == 200
    mark = tasks.resolve(t.id).data["needs_ve"]
    assert mark["answered"] and mark["ids"] == [qid]
    if not here:
        os.remove(b.w.home / "askq" / f"{qid}.json")
    home, runs = b.home(), b.req("GET", "/api/runs.json")[1]
    assert (home["needs_you"], [n for n in runs["needs"] if n["who"] == "ve"], [x["asks"] for x in home["plans"]]) == ([], [], [0])
    assert webplans.Facts(b.runs).asks.asked({"open": True}, t.id, tasks.resolve(t.id).data) is None
    assert b.req("POST", webask.PATH, {"id": qid, "choice": [], "words": "No."})[0] != 200


# --- the pictures for Ve: CCB_ASK_SHOTS names their folder ----------------------------------------------------------
@browser
@pytest.mark.skipif(not os.environ.get("CCB_ASK_SHOTS"), reason="CCB_ASK_SHOTS names no folder")
def test_askq_ui_shots(b, monkeypatch):
    monkeypatch.setattr(boardfacts.socket, "gethostname", lambda: "lab")
    b.w.plan(title="Move the lab")
    b.ask("Which port shall the new service use?", ago=5400, header="Port", parks="the start of the new service")

    def shoot(page, name):
        for tail, width, height in (("", 1920, 1080), ("-small", 900, 700)):
            page.call("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=1, mobile=False)
            time.sleep(0.4)
            page.js("document.querySelector('.hp-needs').scrollIntoView({block: 'start'})")
            data = page.call("Page.captureScreenshot", format="png")["data"]
            Path(os.environ["CCB_ASK_SHOTS"], name + tail + ".png").write_bytes(base64.b64decode(data))
    with b.page() as page:
        shoot(page, "one-question")
    b.ask("Which backups may go?", [{"label": x} for x in ("October", "November", "December")], ago=3000, multi=True, parks="the clean-up")
    b.ask("What shall the new page be called?", [], ago=600)
    with b.page() as page:
        shoot(page, "three-questions")
