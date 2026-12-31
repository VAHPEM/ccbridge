# -*- coding: utf-8 -*-
"""A repository's questions, read and answered from its row in the Terminal tab: `term_key` in runs.json and home.json, the box, the
order of the rows, the dialog, the counts, a notice's click. A real board and terminal server on threads of this process with a home
of its own, the page in headless Chrome; no pane is ever opened. Every text is made up."""
import base64
import contextlib
import json
import os
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
from chrome_shell import page as shell_page  # noqa: E402
from term_helpers import wait_until  # noqa: E402
from test_askq import ME, w  # noqa: E402,F401 - w: a fixture
from test_askq_ui import HOME, Board, Page, browser  # noqa: E402
from ccbridge import askq, boardfacts, deskapp, orch_ident, plan_notice, tasks, termguard, webask, webparts  # noqa: E402

RUNS = ("GET", "/api/runs.json")
DLG = "document.querySelector('.dplans')"
AREA = DLG + ".querySelector('.dask textarea')"
SINCE = "2026-12-26T10:00:00+0700"


# The page's long pauses (its polls: 2.5 s and more) are a fifth as long, so a test waits less; the short ones (a held "Send", a press) are as they are.
QUICK = "{ const real = window.setTimeout; window.quick = true; window.setTimeout = (f, ms, ...a) => real.call(window, f, ms >= 2400 ? ms / 5 : ms, ...a); }"


class Repos(Board):
    """Three repositories, two of them in folders of the same name; each has a plan with one task."""

    def __init__(self, world, mp, cleanup):
        super().__init__(world, mp, cleanup)
        self.path, self.plan, self.task = {}, {}, {}
        for name, folder in (("a", "one/shop"), ("b", "two/shop"), ("c", "garden")):
            d = world.tmp / folder
            (d / ".git").mkdir(parents=True)
            self.path[name] = str(d)
            p = tasks.new_task(f"plan {name}", mode="plan", repo=str(d), workdir=str(d), owner=ME)
            p.update(status="active")
            t = tasks.new_task(f"task {name}", repo=str(d), plan=p.id, owner=ME)
            t.update(status="active")
            self.plan[name], self.task[name] = p, t

    def key(self, name):
        return termguard.repo_key(self.path[name])

    def of(self, name, text, ago=60, **kw):
        return self.ask(text, ago=ago, task=self.task[name].id, **kw)

    def mine(self):
        """runs.json's questions: [(text, key)]"""
        return [(n["text"], n["term_key"]) for n in self.req(*RUNS)[1]["needs"] if n["who"] == "ve"]

    @contextlib.contextmanager
    def terminal(self, route="#/terminal"):
        with shell_page(self.login, "/favicon.ico") as (shell, call, js):                # any page of the board, until its clock is in place
            call("Page.enable")
            call("Page.addScriptToEvaluateOnNewDocument", source=QUICK)
            call("Page.navigate", url=shell.url.rstrip("/") + "/")
            p = Term(shell, call, js, self)
            call("Emulation.setDeviceMetricsOverride", width=1500, height=900, deviceScaleFactor=1, mobile=False)      # the header stays one line
            js(f"location.hash = {json.dumps(route)}")
            p.until("document.querySelectorAll('.trepow').length === 3 && document.body.innerText.includes('CPU')")      # the header's last line is there: nothing moves down any more
            assert js("window.quick") is True
            yield p
            assert js("ccbErrors") == []
            assert not [x for x in shell.asked if x[0] != "GET" and x[1] != webask.PATH], shell.asked       # nothing was started


class Term(Page):
    def __init__(self, shell, call, js, board):
        super().__init__(shell, call, js)
        self.b = board

    def order(self):
        keys = {self.b.key(n): n for n in "abc"}
        return "".join(keys[k.partition(":")[2]] for k in self.js("[...document.querySelectorAll('a.trepo')].map((e) => e.getAttribute('data-k'))"))

    def box(self, name):
        return f"document.querySelector('[data-k=\"tplans:{self.b.key(name)}\"]')"

    def row(self, name):
        return self.js(f"document.querySelector('[data-k=\"trepo:{self.b.key(name)}\"]').innerText")

    def mouse(self, target, kinds=("mouseMoved", "mousePressed", "mouseReleased")):
        """The real pointer on the element `target` (an expression), or at a point. The page may still be settling, so the press
        waits until the pointer is on the element."""
        def move():
            at = target if isinstance(target, list) else self.js(
                f"(() => {{ const e = {target}; e.scrollIntoView({{block: 'nearest'}}); const r = e.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; }})()")
            self.call("Input.dispatchMouseEvent", type="mouseMoved", x=at[0], y=at[1], button="none", clickCount=0)
            return at
        at = move()
        for _ in range(20):
            if isinstance(target, list) or self.js(f"{target}.contains(document.elementFromPoint({at[0]}, {at[1]}))"):
                break
            at = move()
        for kind in kinds:
            if kind != "mouseMoved":
                self.call("Input.dispatchMouseEvent", type=kind, x=at[0], y=at[1], button="left", clickCount=1)

    def away(self):
        self.mouse([1000, 5], ("mouseMoved",))

    def open(self, name):
        self.mouse(self.box(name))
        self.until(f"{DLG} && !{DLG}.innerText.includes('Loading')")

    def dialog(self):
        return self.js(f"{DLG} ? {DLG}.innerText : ''")

    def key_press(self, key, code):
        for kind in ("keyDown", "keyUp"):
            self.call("Input.dispatchKeyEvent", type=kind, key=key, code=key, windowsVirtualKeyCode=code)

    def send(self):
        """A real click on the dialog's "Send", once it takes one."""
        go = f"[...{DLG}.querySelectorAll('.dask button')].find((e) => e.innerText === 'Send')"
        self.until(f"{go} && !{go}.disabled")
        self.mouse(go)

    def nav(self, name):
        return self.js(f"(document.querySelector('#nav [data-k=\"tab:{name}\"] .c') || {{innerText: ''}}).innerText")


@pytest.fixture
def b(w, monkeypatch, request):  # noqa: F811
    return Repos(w, monkeypatch, request.addfinalizer)


# --- the data -------------------------------------------------------------------------------------------------------
def test_ask_repo_key_is_data_and_same_names_stay_apart(b):
    b.of("a", "One?", ago=900)
    b.of("b", "Two?", ago=600)
    b.task["c"].update(needs_ve={"question": "Three?", "since": SINCE})                  # flagged by `task ask-ve` alone
    want = {"One?": b.key("a"), "Two?": b.key("b"), "Three?": b.key("c")}
    assert len(set(want.values())) == 3
    assert dict(b.mine()) == want
    assert {x["title"]: x["term_key"] for x in b.home()["needs_you"] if x["kind"] == "decision"} == want
    listed = {r["key"] for r in b.req("GET", "/api/term/repos")[1]["repos"]}
    assert set(want.values()) <= listed                                                  # the very keys of the Terminal's list
    since = {n["text"]: n["since"] for n in b.req(*RUNS)[1]["needs"] if n["who"] == "ve"}
    assert since["One?"] < since["Two?"] and since["Three?"] == round(webparts.parse_ts(SINCE))


def test_ask_repo_unknown_repository_has_no_key(b, monkeypatch):
    b.of("a", "One?")
    monkeypatch.setattr(termguard, "listable", lambda path: False)                       # the Terminal lists none of them
    assert b.mine() == [("One?", None)]
    assert [x["term_key"] for x in b.home()["needs_you"] if x["kind"] == "decision"] == [None]
    assert webask.term_key("", []) is None


def test_ask_repo_key_for_the_person_who_looks(b):
    """A question in another person's queue is in neither body for this reader."""
    b.of("a", "Mine?")
    b.of("b", "Theirs?")
    for t in (b.plan["b"], b.task["b"]):
        t.update(owner="ana:shop:1")
    assert "Theirs?" not in [t for t, _k in b.mine()] and "Theirs?" not in [x["title"] for x in b.home()["needs_you"]]
    assert ("Mine?", b.key("a")) in b.mine()


# --- the box, the line, the counts, the order -----------------------------------------------------------------------
@browser
def test_ask_repo_signs_order_and_counts(b):
    b.of("c", "Old?", ago=900)
    b.of("b", "New?", ago=300)
    b.of("b", "Newer?", ago=100)
    with b.terminal() as p:
        p.until(f"{p.box('b')}.className.includes('need')")
        assert p.order() == "cba"                                                        # the oldest question first, who asks nothing last
        assert p.js(f"[{p.box('b')}.innerText, {p.box('b')}.title]") == ["2", "2 questions for you, 1 open plan"]
        assert p.js(f"{p.box('b')}.getAttribute('aria-label')") == "shop: 2 questions for you, 1 open plan"
        assert p.js(f"[{p.box('a')}.innerText, {p.box('a')}.title, {p.box('a')}.className]") == ["1", "1 open plan", "tplans"]
        assert "2 questions for you" in p.row("b") and "1 question for you" in p.row("c") and "for you" not in p.row("a")
        assert p.nav("terminal") == p.nav("plans") == "3"
        assert p.js("document.title").endswith("(3) ccbridge")
        p.js("location.hash = '#/machine'")                                              # the number is there on every page
        p.until("location.hash === '#/machine'")
        assert p.nav("terminal") == "3"


@browser
def test_ask_repo_unknown_repository_counts_without_a_sign(b, monkeypatch):
    b.of("a", "One?")
    real = webask.term_key
    monkeypatch.setattr(webask, "term_key", lambda path, repos: None if path == b.path["b"] else real(path, repos))
    b.of("b", "Nowhere?")
    with b.terminal() as p:
        p.until(f"{p.box('a')}.className.includes('need')")
        assert p.nav("terminal") == "2" and p.js("document.querySelectorAll('.tplans.need').length") == 1
        assert "for you" not in p.row("b")


@browser
def test_ask_repo_no_row_moves_under_the_hand(b):
    with b.terminal() as p:
        was = p.order()
        last = was[-1]
        p.mouse(p.box(was[0]), ("mouseMoved",))
        b.of(last, "Which?")
        p.until(f"{p.box(last)}.className.includes('need')")                             # colour and count at once
        assert p.order() == was
        p.away()
        p.until(f"document.querySelector('a.trepo').getAttribute('data-k') === 'trepo:{b.key(last)}'")
        assert p.order() == last + was[:-1]
        focused = was[1]
        p.js(f"{p.box(focused)}.focus()")
        os.remove(b.w.home / "askq" / "Q1.json")
        b.task[last].update(needs_ve=None)
        b.of(focused, "And this?")
        p.until(f"{p.box(focused)}.className.includes('need') && !{p.box(last)}.className.includes('need')")
        assert p.order() == last + was[:-1]
        assert p.js(f"document.activeElement === {p.box(focused)}")
        p.js("document.activeElement.blur()")
        p.until(f"document.querySelector('a.trepo').getAttribute('data-k') === 'trepo:{b.key(focused)}'")


@browser
def test_ask_repo_order_waits_for_a_press_and_goes_with_the_filter(b):
    with b.terminal() as p:
        was = p.order()
        last = was[-1]
        p.mouse(p.box(was[0]), ("mouseMoved", "mousePressed"))
        assert p.js(f"document.activeElement === {p.box(was[0])}")
        b.of(last, "Which?")
        p.until("document.querySelector('#nav [data-k=\"tab:terminal\"] .c')")             # the page knows of it
        assert p.order() == was
        p.mouse([1000, 500], ("mouseMoved", "mouseReleased"))
        p.until(f"{p.box(last)}.className.includes('need')")
        assert p.order() == was                                                          # the press left the focus on its button
        p.js("document.activeElement.blur()")
        p.until(f"document.querySelector('a.trepo').getAttribute('data-k') === 'trepo:{b.key(last)}'")
        assert not p.js(f"!!{DLG}") and p.order() == last + was[:-1]
        p.js("document.querySelector('.term input').focus()")
        p.call("Input.insertText", text="shop")
        p.until("document.querySelectorAll('.trepow').length === 2")
        assert p.order() == "".join(n for n in last + was[:-1] if n != "c")


# --- the dialog -----------------------------------------------------------------------------------------------------
@browser
def test_ask_repo_answer_from_the_dialog(b):
    b.of("a", "First?", ago=900)
    b.of("a", "Second?", ago=600)
    b.of("b", "Other shop?", ago=300)
    with b.terminal() as p:
        p.until(f"{p.box('a')}.className.includes('need')")
        p.open("a")
        text = p.dialog()
        assert text.index("First?") < text.index("Second?") < text.index("Running / open") and "Other shop?" not in text
        p.js(AREA + ".focus()")
        p.call("Input.insertText", text="Yes, that one.")
        p.send()
        p.until(f"!{DLG}.innerText.includes('First?')")
        assert (askq.get("Q1")["state"], p.nav("terminal")) == ("answered", "2")
        assert p.js(p.box("a") + ".innerText") == "1"
        p.js(AREA + ".focus()")
        p.call("Input.insertText", text="No.")
        p.send()
        p.until(f"!{DLG}.querySelector('.dask')")                                        # the last one: the section goes, the plans stay
        assert "plan a" in p.dialog() and p.js(f"{DLG}.contains(document.activeElement)")
        assert askq.get("Q2")["state"] == "answered" and askq.get("Q3")["state"] == "open"
        p.key_press("Escape", 27)
        p.until(f"!{DLG}")
        assert p.js(f"document.activeElement === {p.box('a')}")


@browser
def test_ask_repo_poll_while_typing_loses_nothing(b):
    b.of("a", "First?", ago=900)
    with b.terminal() as p:
        p.until(f"{p.box('a')}.className.includes('need')")
        p.open("a")
        p.js(AREA + ".focus()")
        p.call("Emulation.setDeviceMetricsOverride", width=1500, height=420, deviceScaleFactor=1, mobile=False)      # so low that the dialog scrolls
        p.call("Input.insertText", text="\n".join(f"line {i}" for i in range(30)))
        p.js(f"(() => {{ const t = {AREA}; window.kept = t; t.setSelectionRange(7, 12); t.scrollTop = 40; {DLG}.scrollTop = 15; }})()")
        look = f"(() => {{ const t = {AREA}; return [t === window.kept, document.activeElement === t, t.selectionStart, t.selectionEnd, t.scrollTop, t.value.length, Math.round(t.getBoundingClientRect().top)]; }})()"      # the last: where it is on the screen
        was = p.js(look)
        assert was[:4] == [True, True, 7, 12] and was[4] > 0
        b.of("a", "Older?", ago=5000)                                                    # does not push the open one away either
        p.until(f"{DLG}.innerText.includes('Older?')")
        p.polled(1)
        got = p.js(look)
        assert got[:-1] == was[:-1] and abs(got[-1] - was[-1]) <= 1                       # the page scrolls by whole pixels


@browser
def test_ask_repo_draft_is_common_with_home(b):
    b.of("a", "First?")
    with b.terminal() as p:
        p.until(f"{p.box('a')}.className.includes('need')")
        p.open("a")
        p.js(AREA + ".focus()")
        p.call("Input.insertText", text="begun here")
        p.key_press("Escape", 27)
        p.js("location.hash = '#/'")
        p.until("document.querySelector('.hp-needs textarea')")
        assert p.js("document.querySelector('.hp-needs textarea').value") == "begun here"
        p.js("document.querySelector('.hp-needs textarea').focus()")
        p.js("document.querySelector('.hp-needs textarea').setSelectionRange(99, 99)")
        p.call("Input.insertText", text=", ended there")
        p.js("location.hash = '#/terminal'")
        p.until(p.box("a"))
        p.open("a")
        p.until(AREA)
        assert p.js(AREA + ".value") == "begun here, ended there"
        p.send()
        p.until(f"!{DLG}.querySelector('.dask')")
        p.key_press("Escape", 27)
        p.js("location.hash = '#/'")
        p.until("document.querySelector('.hp-needs').innerText.includes('Nothing waits for you')")
    assert "begun here, ended there" in json.dumps(askq.get("Q1"))


@browser
def test_ask_repo_without_a_question_the_dialog_is_as_before(b):
    b.of("b", "Other shop?")
    b.task["c"].update(needs_ve={"question": "Run `ccbridge status` first?", "since": SINCE})
    with b.terminal() as p:
        p.until(f"{p.box('b')}.className.includes('need')")
        p.open("a")
        assert not p.js(f"!!{DLG}.querySelector('.dask')") and p.js("document.activeElement.className").startswith("dplan")
        time.sleep(1)
        was = p.shell.asked.count(HOME)
        time.sleep(1.5)                                                                  # more than two reads of it at this page's pace
        assert p.shell.asked.count(HOME) == was                                          # no question here: home.json is not read
        p.js(f"{DLG}.querySelector('.dplan').click()")
        p.until(f"{DLG}.querySelector('.dback')")
        p.js(f"{DLG}.querySelector('.dback').click()")
        p.until(f"{DLG}.querySelector('.dplan')")
        p.key_press("Escape", 27)
        p.until(f"!{DLG}")
        p.open("c")                                                                      # a mark without the queue: its text and link, no form
        assert "ccbridge status" in p.dialog() and not p.js(f"!!{AREA}")
        assert p.js(f"[...{DLG}.querySelectorAll('.dask .hbtn')].map((e) => e.innerText)")[-1] in ("Open", "Answer")


@browser
def test_ask_repo_fix_a_refused_last_answer_is_said_in_its_dialog_alone(b, monkeypatch):
    b.of("a", "First?")
    b.of("b", "Other shop?")
    real = webask._json

    def withdrawn_first(h):
        doc = real(h)
        askq.withdraw("Q1", "asked twice")
        return doc
    monkeypatch.setattr(webask, "_json", withdrawn_first)
    with b.terminal() as p:
        p.until(f"{p.box('a')}.className.includes('need')")
        p.open("a")
        p.until(AREA)
        p.js(AREA + ".focus()")
        p.call("Input.insertText", text="my answer")
        p.send()
        p.until(f"!{AREA} && !{p.box('a')}.className.includes('need')")
        assert "Nothing was sent" in p.dialog()
        p.polled(1)
        assert "Nothing was sent" in p.dialog() and "plan a" in p.dialog()               # it stays to be read, over a poll too
        p.key_press("Escape", 27)
        p.until(f"!{DLG}")
        p.open("b")
        p.until(AREA)
        assert "Other shop?" in p.dialog() and "Nothing was sent" not in p.dialog()
        p.key_press("Escape", 27)
        p.until(f"!{DLG}")
        p.open("a")
        assert not p.js(f"!!{DLG}.querySelector('.dask')")


@browser
def test_ask_repo_refused_last_answer_is_said(b, monkeypatch):
    b.of("a", "First?")
    real = webask._json

    def answered_first(h):
        doc = real(h)
        askq.board_answer("Q1", (), "said elsewhere", orch_ident.person())                          # in another window
        return doc
    monkeypatch.setattr(webask, "_json", answered_first)
    with b.terminal() as p:
        p.until(f"{p.box('a')}.className.includes('need')")
        p.open("a")
        p.until(AREA)
        p.js(AREA + ".focus()")
        p.call("Input.insertText", text="my answer")
        p.send()
        p.until(f"!{AREA} && !{p.box('a')}.className.includes('need')")
        assert "already answered. Nothing was sent" in p.dialog() and p.js(f"{DLG}.contains(document.activeElement)")
    assert "said elsewhere" in json.dumps(askq.get("Q1")) and "my answer" not in json.dumps(askq.get("Q1"))


# No pane may start in the tests of a pane's link: sockets are dummies, and the request that starts one never leaves the page.
NOTHING = """window.WebSocket = class { constructor() { this.readyState = 0; } addEventListener() {} removeEventListener() {} send() {} close() {} };
{ const real = window.fetch; window.fetch = (u, o) => (String(u).includes('/api/term/start') ? new Promise(() => {}) : real.call(window, u, o)); }"""


def follow_link(b, monkeypatch, there):
    """A click on "Answer" in the dialog of a question that has only a link; `there`: the page is at that pane already."""
    monkeypatch.setattr(sys.modules[__name__], "QUICK", QUICK + NOTHING)
    route = f"#/terminal/{b.key('c')}/1"
    monkeypatch.setattr(boardfacts.Facts, "_answer_at", lambda self, run: ("Answer", route))
    b.task["c"].update(needs_ve={"question": "Three?", "since": SINCE})
    link = f"[...{DLG}.querySelectorAll('.dask a')].find((e) => e.innerText === 'Answer')"
    with b.terminal(route if there else "#/terminal") as p:
        if there:
            p.until("document.querySelector('.tcard')")                                  # it moves the list down: only then a click
        p.until(f"{p.box('c')}.className.includes('need')")
        p.open("c")
        p.until(link)
        assert p.js("location.hash") == (route if there else "#/terminal")
        p.mouse(link)
        p.until(f"location.hash === '{route}' && !document.querySelector('.dlgbk')")


@browser
def test_ask_repo_fix_the_link_to_a_pane_leaves_the_dialog(b, monkeypatch):
    follow_link(b, monkeypatch, there=False)


@browser
def test_ask_repo_answer_link_closes_the_dialog(b, monkeypatch):
    follow_link(b, monkeypatch, there=True)


@browser
def test_ask_repo_fix_escape_of_an_input_method_keeps_the_dialog(b):
    b.of("a", "First?")
    with b.terminal() as p:
        p.until(f"{p.box('a')}.className.includes('need')")
        p.open("a")
        p.until(AREA)
        p.js(AREA + ".focus()")
        p.call("Input.imeSetComposition", text="vie", selectionStart=3, selectionEnd=3)
        press = AREA + ".dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true, cancelable: true, isComposing: %s}))"
        p.js(press % "true")
        assert p.js(f"!!{DLG} && {AREA}.value") == "vie"
        p.call("Input.insertText", text="viet")
        p.js(press % "false")
        p.until(f"!{DLG}")


# --- a notice's click -----------------------------------------------------------------------------------------------
def test_ask_repo_notice_names_the_dialog_route(b, monkeypatch):
    monkeypatch.setattr(plan_notice.approvals, "hosts_new", lambda: [])
    monkeypatch.setattr(plan_notice.approvals, "merges_new", lambda: [])
    sent = []
    look = lambda: plan_notice.notify_round(str(b.runs), post=lambda run, msg, route: sent.append((msg, route)))  # noqa: E731
    look()                                                                               # the first look only marks what is there
    b.of("b", "Secret text?")
    b.task["b"].update(needs_ve={"question": "Secret text?", "since": SINCE})
    look()
    (msg, route), = sent
    assert route == f"#/terminal/{b.key('b')}/plans" and deskapp.is_route(route) and "Secret" not in msg
    assert look() == [] and len(sent) == 1
    assert plan_notice.question_route("") == plan_notice.question_route(str(b.w.tmp / "gone")) == "#/"


@browser
def test_ask_repo_notice_opens_the_dialog_and_starts_no_pane(b):
    b.of("c", "Which?")
    route = f"#/terminal/{b.key('c')}/plans"
    with b.terminal(route) as p:                                                         # `terminal` checks that nothing was started
        p.until(f"{DLG} && {DLG}.innerText.includes('Which?')")
        assert "plan c" in p.dialog()
        assert p.js("[location.hash, document.querySelectorAll('.trepo.on').length, document.querySelectorAll('.tcard').length]") == ["#/terminal", 0, 0]
        assert not [m for m in p.shell.said if "open" in json.dumps(m) and "pane" in json.dumps(m)]
        p.js(AREA + ".focus()")
        p.call("Input.insertText", text="This.")
        p.send()
        p.until(f"!{DLG}.querySelector('.dask')")
        p.key_press("Escape", 27)
        p.until(f"!{DLG}")
        p.js(f"location.hash = {json.dumps(route)}")                                     # already answered: the plans alone
        p.until(f"{DLG} && {DLG}.innerText.includes('plan c')")
        assert not p.js(f"!!{DLG}.querySelector('.dask')")
        p.key_press("Escape", 27)
        for bad in ("#/terminal/0123456789ab/plans", "#/terminal/..%2Fx/plans", "#/terminal/%/plans"):
            p.js(f"location.hash = {json.dumps(bad)}")
            p.until("location.hash === '#/terminal'")
            time.sleep(0.3)
            assert not p.js(f"!!{DLG}") and p.js("document.querySelectorAll('.trepow').length") == 3


@browser
def test_ask_repo_older_server_shows_no_signs(b, monkeypatch):
    b.of("a", "One?")
    monkeypatch.setattr(webask.Asks, "place", lambda self, needs, runs, repos: [n.pop("term_key", None) for n in needs] and None)
    with b.terminal() as p:
        p.until("document.querySelector('#nav [data-k=\"tab:plans\"] .c')")
        assert p.nav("terminal") == "" and not p.js("!!document.querySelector('.tplans.need')")


# --- the pictures: CCB_ASK_SHOTS names their folder -----------------------------------------------------------------
@browser
@pytest.mark.skipif(not os.environ.get("CCB_ASK_SHOTS"), reason="CCB_ASK_SHOTS names no folder")
def test_ask_repo_shots(b, monkeypatch):
    monkeypatch.setattr(boardfacts.socket, "gethostname", lambda: "lab")
    b.of("b", "Which port shall the new service use?", ago=5400, header="Port", parks="the start of the new service")
    b.of("b", "What shall the new page be called?", ago=600, options=[])
    with b.terminal() as p:
        p.until(f"{p.box('b')}.className.includes('need')")
        for tail, width, height in (("", 1500, 900), ("-narrow", 620, 800)):
            p.call("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=1, mobile=False)

            def shoot(name):
                time.sleep(1.2)
                data = p.call("Page.captureScreenshot", format="png")["data"]
                Path(os.environ["CCB_ASK_SHOTS"], f"{name}{tail}.png").write_bytes(base64.b64decode(data))
            p.away()
            shoot("list")
            p.open("b")
            p.until(AREA)
            shoot("dialog")
            p.key_press("Escape", 27)
            p.until(f"!{DLG}")
