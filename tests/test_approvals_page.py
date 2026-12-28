# -*- coding: utf-8 -*-
"""What waits for an approval, on Home (`web/approvals.js`), against a real board in headless Chrome (docs/design/STORE.md 3.2, "Approvals, as built"): the list, the
whole change, the click with the version that is drawn, a list that changed under it, another person's view, and nothing at all while approvals are off."""
import contextlib
import json
import os
import time

import pytest

import door_case
from chrome_page import CHROME
from chrome_shell import page as shell_page
from test_approvals_who import HOST, commit, git, world  # noqa: F401 - the fixture
from test_askq_ui import Page
from ccbridge import approvals, boardsock, config, orch_ident, plan_notice, repoid, webapproval, webmachine

pytestmark = pytest.mark.skipif(not CHROME, reason="no Chrome")
P = "document.querySelector('.hp-approve')"
EVIL = "<img src=x onerror=\"document.title='bad'\">"


@pytest.fixture
def board(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(webmachine, "body", lambda *a: (200, b'{"ok": false, "error": "No numbers in this test."}'))
    world.posts = []
    real = webapproval.route

    def route(h, method, person, head=False):
        world.posts.append((method, h.path))
        return real(h, method, person, head)
    monkeypatch.setattr(webapproval, "route", route)
    return world


@contextlib.contextmanager
def home(w):
    with shell_page(w.window) as (shell, call, js):
        p = Page(shell, call, js)
        p.until("document.querySelector('.hp-needs')")
        yield p


def click(p, text, root=P):
    """A real click of the button of `root` whose text starts with `text`."""
    find = f"[...{root}.querySelectorAll('button')].find((b) => b.textContent.startsWith({json.dumps(text)}) && !b.disabled)"
    p.until(find)
    p.js(f"{find}.click()")


def picture(p, name):
    if d := os.environ.get("APPROVALS_PICTURES"):
        import base64
        p.call("Emulation.setDeviceMetricsOverride", width=1600, height=1000, deviceScaleFactor=1, mobile=False)
        time.sleep(1.2)
        with open(os.path.join(d, name + ".png"), "wb") as f:
            f.write(base64.b64decode(p.call("Page.captureScreenshot", format="png")["data"]))


def test_approvals_page_the_change_then_the_click(board):
    commit(board.repo, "net.conf", "port 2\n<b>x</b>\n")
    (board.repo / "deploy").mkdir()
    head = commit(board.repo, "deploy/run.sh", "echo 1\n")
    with home(board) as p:
        p.until(f"{P} && {P}.innerText.includes('Waits for your approval')")
        p.until(f"{P}.innerText.includes({json.dumps(head)})")
        text = p.js(f"{P}.innerText")
        assert "Host configuration infra: change deploy/run.sh" in text and "deploy/run.sh, net.conf" in text and f"Approve {head[:12]}" in text
        picture(p, "list")
        click(p, "Show the change")
        p.until("document.querySelector('.ap-diff').innerText.includes('+echo 1')")
        assert "+<b>x</b>" in p.js("document.querySelector('.ap-diff').innerText") and p.js("document.querySelector('.ap-diff b') === null")
        p.until("[...document.querySelectorAll('.ap-box button')].length === 3")
        picture(p, "change")
        assert board.rows() == []
        click(p, f"Approve {head[:12]}", "document.querySelector('.ap-box')")
        p.until(f"{P}.innerText.includes('Approved: {HOST}')")
        assert board.rows() == [(HOST, head, "ve")]
        p.until(f"{P}.innerText.includes('Nothing waits.') && !document.querySelector('.ap-box')")


def test_approvals_page_a_list_that_changed_under_the_click(board):
    with home(board) as p:
        p.until(f"{P} && {P}.innerText.includes({json.dumps(board.first)})")
        p.until(f"!{P}.querySelector('.ap-yes').disabled")
        second = commit(board.repo, "net.conf", "port 2\n")
        click(p, f"Approve {board.first[:12]}")                      # the page still draws the first version
        p.until(f"{P}.innerText.includes('the list changed. Nothing was approved.')")
        assert board.rows() == []
        p.until(f"{P}.innerText.includes({json.dumps(second)})")
        assert p.js(f"{P}.innerText.includes({json.dumps(board.first)})") is False


def test_approvals_page_a_new_row_takes_no_click_at_once(board):
    """The next version slides under a pointer that is about to press: its button waits a moment."""
    with home(board) as p:
        p.until(f"{P} && {P}.querySelector('.ap-yes')")
        p.js("window.seen = []; new MutationObserver(() => { const b = document.querySelector('.hp-approve .ap-yes'); if (b) window.seen.push([b.textContent, b.disabled]); })"
             f".observe({P}, {{childList: true, subtree: true, attributes: true}})")
        second = commit(board.repo, "net.conf", "port 2\n")
        p.until(f"window.seen.some(([t, d]) => t === 'Approve {second[:12]}' && !d)")
        first = p.js(f"window.seen.find(([t]) => t === 'Approve {second[:12]}')")
        assert first[1] is True


def test_approvals_page_an_open_change_that_waits_no_more(board):
    with home(board) as p:
        click_ready = f"{P} && {P}.querySelector('.ap-yes')"
        p.until(click_ready)
        click(p, "Show the change")
        p.until("document.querySelectorAll('.ap-box button').length === 3")
        commit(board.repo, "net.conf", "port 2\n")
        p.until("document.querySelector('.ap-say').innerText.includes('does not wait any more')")
        assert p.js("[...document.querySelectorAll('.ap-box button')].map((b) => b.textContent)") == ["Close"]
        p.js("document.querySelector('.ap-back').dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}))")
        assert p.js("document.querySelector('.ap-back') === null")


def test_approvals_page_not_now_sends_nothing_and_comes_back(board):
    with home(board) as p:
        p.until(f"{P} && {P}.querySelector('.ap-yes')")
        click(p, "Not now")
        p.until(f"{P}.innerText.includes('1 put off: show') && !{P}.querySelector('.ap-yes')")
        click(p, "1 put off")
        p.until(f"{P}.querySelector('.ap-yes')")
        click(p, "Hide what")
        second = commit(board.repo, "net.conf", "port 2\n")           # another version is another question
        p.until(f"{P}.innerText.includes({json.dumps(second)})")
    assert board.rows() == [] and {m for m, _ in board.posts} == {"GET"}


def test_approvals_page_a_hostile_text_is_text(board, monkeypatch):
    real = approvals.pending
    monkeypatch.setattr(approvals, "pending", lambda states=None: [dict(x, title=EVIL, files=[EVIL], review=EVIL) for x in real(states)])
    with home(board) as p:
        p.until(f"{P} && {P}.innerText.includes('<img src=x')")
        assert p.js(f"{P}.querySelector('img') === null && document.title !== 'bad'")


def test_approvals_page_another_person_sees_that_it_waits_and_whose(board, monkeypatch):
    door_case.second(board.db)
    monkeypatch.setattr(boardsock, "person", lambda uid: "bo")
    with home(board) as p:
        p.until(f"{P} && {P}.innerText.includes(\"waits for the administrator's approval\")")
        assert "ve's" in p.js(f"{P}.innerText") and p.js(f"{P}.querySelectorAll('button').length") == 0
        assert board.first not in p.js(f"{P}.innerText")


def test_approvals_page_nothing_while_approvals_are_off(board):
    config.save({"store": "on", "approvals_host": []})
    assert "approvals" not in board.ask("GET", "/api/home.json")[1]
    with home(board) as p:
        time.sleep(1)
        assert p.js(f"{P} === null")
    assert board.posts == []


def test_approvals_page_the_notice_of_a_host_comes_once_per_commit(board, monkeypatch):
    monkeypatch.setattr(orch_ident, "person", lambda: "ve")
    sent, one = [], lambda: plan_notice.notify_round(post=lambda run, msg, route: sent.append((msg, route)))
    config.save({"store": "on", "approvals_host": []})
    assert one() == []
    config.save({"store": "on", "approvals_host": ["infra"]})
    said = "infra: a change of the host waits for your approval"
    assert (one(), one()) == ([said], [])
    commit(board.repo, "net.conf", "port 2\n")
    assert (one(), one()) == ([said], []) and sent == [(said, "#/")] * 2
    assert board.click(approvals.pending()[0]["version"])[0] == 200
    assert (one(), approvals.hosts_new()) == ([], [])


def test_approvals_page_a_host_that_cannot_be_read_hides_no_other(board, monkeypatch):
    monkeypatch.setattr(orch_ident, "person", lambda: "ve")
    empty = board.repo.parent / "blank"
    empty.mkdir()
    git(empty, "init", "-q", "-b", "main")
    repoid.meet(str(empty))
    config.save({"store": "on", "approvals_host": ["blank", "nowhere", "infra"]})
    st, doc = board.ask("GET")
    assert st == 200 and [(r["repo"], r["version"], bool(r["why"])) for r in doc["rows"]] == [("blank", "", True), ("nowhere", "", True), ("infra", board.first, False)]
    assert [n for _, n in approvals.hosts_new()] == ["infra"]
    assert board.click()[0] == 200
