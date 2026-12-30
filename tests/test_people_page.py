# -*- coding: utf-8 -*-
"""The People page itself (`web/people.js`): fast with many runs and no transcript read in the request; and in headless Chrome against a real board with the
store on: what it says, that a click asks once, another person's view, nothing of it with one person."""
import base64
import builtins
import contextlib
import json
import os
import re
import time
from pathlib import Path

import pytest

from chrome_page import CHROME
from chrome_shell import page as shell_page
from test_approvals_who import world  # noqa: F401  (a fixture)
from test_askq_ui import Page
from test_people_numbers import run  # noqa: F401  (a fixture)
from test_people_who import slots, two  # noqa: F401  (a fixture)
from test_usage_person import w  # noqa: F401  (a fixture)
from ccbridge import people_act, people_doc, people_machine, store_paused, webmachine

WEB = Path(people_doc.__file__).parent / "web"
EVIL = "<img src=x onerror=\"document.title='bad'\">"
browser = pytest.mark.skipif(not CHROME, reason="no Chrome")


def test_a_thousand_runs_in_under_100_ms_and_no_transcript_is_read(run, monkeypatch):  # noqa: F811
    one = json.loads((run.home / "tasks" / "t-ve-0" / "task.json").read_text())
    line = next(iter((run.runs / "t-ve-0" / "sessions").iterdir())).read_text()
    for n in range(1000 - len(list((run.home / "tasks").iterdir()))):
        tid = f"m-{n}"
        s = run.runs / tid / "sessions"
        s.mkdir(parents=True)
        (s / "20261201-000000-00001-001.jsonl").write_text(line.replace("t-ve-0-", tid + "-"))
        (run.home / "tasks" / tid).mkdir()
        (run.home / "tasks" / tid / "task.json").write_text(json.dumps(dict(one, id=tid, beacon_run=str(run.runs / tid), owner="app:x" if n % 2 else "ana:app:x")))
    first = people_doc.build(str(run.runs), "ve", 30, run.now)
    opened, real = [], builtins.open

    def look(path, *a, **k):
        opened.append(str(path))
        return real(path, *a, **k)
    monkeypatch.setattr(builtins, "open", look)
    took = []
    for _ in range(7):
        t = time.thread_time()                                                  # its own processor time: a busy machine's neighbours do not count
        again = people_doc.build(str(run.runs), "ve", 30, run.now)
        took.append(time.thread_time() - t)
    assert again == first and {p["id"] for p in first["people"]} == {"ana", "ve"}
    assert not [p for p in opened if "/sessions/" in p or p.endswith("decisions.md")]
    print("ms:", [round(1000 * t, 1) for t in took])
    assert min(took) < 0.1, took


def test_no_sorting_by_an_amount_no_places_no_markup(run):  # noqa: F811
    js = (WEB / "people.js").read_text()
    assert ".sort(" not in js and not re.search(r"innerHTML|insertAdjacentHTML|outerHTML|document\.write", js)
    doc = people_doc.build(str(run.runs), "ve", 7, run.now)
    assert not re.search(r'"(rank|place|top|score)"', json.dumps(doc))
    for t in (p["tokens"] for p in doc["people"]):
        assert [m["model"] for m in t["models"]] == sorted((m["model"] for m in t["models"]), key=lambda m: "" if m == "not recorded" else m)
    assert ".ppl" in (WEB / "people.css").read_text() and "url(" not in (WEB / "people.css").read_text()


@contextlib.contextmanager
def at(w, route="#/people"):  # noqa: F811
    with shell_page(w.window) as (shell, call, js):
        p = Page(shell, call, js)
        p.until("document.querySelector('.rail a')")
        p.js(f"location.hash = '{route}'")
        yield p


def text(p):
    return p.js("document.querySelector('.ppl') ? document.querySelector('.ppl').innerText : ''")


def press(p, label):
    find = f"[...document.querySelectorAll('.ppl button')].find((b) => b.textContent.startsWith({json.dumps(label)}) && !b.className.includes('off'))"
    p.until(find)
    p.js(f"{find}.click()")


def picture(p, name):
    if d := os.environ.get("PEOPLE_PICTURES"):
        p.call("Emulation.setDeviceMetricsOverride", width=1600, height=1900, deviceScaleFactor=1, mobile=False)
        time.sleep(1.0)
        with open(os.path.join(d, name + ".png"), "wb") as f:
            f.write(base64.b64decode(p.call("Page.captureScreenshot", format="png")["data"]))


RAIL = "[...document.querySelectorAll('.rail a')].map((a) => a.getAttribute('href')).includes('#/people')"


def figures(who, days, cfg):
    known, no = people_machine.known, people_machine.unknown
    row = {k: known(3 * 2 ** 30) for k in ("memory_now", "memory_peak", "read", "write")}
    return {p: dict(row, cpu_now=known(1.25), cpu=known(7200.0), home=no("the host does not tell the size of the home (metric person_home_bytes)"), limit=no("not looked for"),
                    cards=known([{"card": 0, "name": "Card", "ram": 2 ** 30}])) for p, _ in who}


@pytest.fixture
def page(two, monkeypatch):  # noqa: F811
    monkeypatch.setattr(people_doc, "_machines", figures)
    monkeypatch.setattr(webmachine, "body", lambda *a: (200, b'{"ok": false, "error": "No numbers in this test."}'))
    two.db.admin("UPDATE people SET name = %(n)s WHERE id = 'bo'", {"n": "Bo " + EVIL})
    two.posts, real = [], people_act.route

    def route(h, method, person, head=False):
        two.posts.append(method)
        return real(h, method, person, head)
    monkeypatch.setattr(people_act, "route", route)
    return two


@browser
def test_the_page_says_what_is_known_and_a_click_asks_once(page):
    with at(page) as p:
        p.until("document.querySelectorAll('.ppl-c').length === 2")
        p.until(RAIL)                                                           # the link comes with runs.json, the page with people.json
        assert p.js("document.title") != "bad" and p.js("document.querySelectorAll('.ppl img').length") == 0
        t = text(p)
        for want in ("Tokens and list price", "1.25 cores", "not known: the host does not tell the size of the home", "Graphics memory now", "no text of a prompt or an answer",
                     "Sign-ins and administrator grants", "not known: no file of sign-ins", "No merged change in this time.", "4 worker slots"):
            assert want in t, want
        assert p.js("[...document.querySelectorAll('.ppl-h h2')].map((h) => h.textContent)")[0] == "Bo " + EVIL
        picture(p, "people")
        press(p, "Pause")
        p.until("document.querySelector('.ppl-ask')")
        assert "ends their terminals" in text(p) and page.posts == [] and store_paused.now(fresh=True) == frozenset()
        picture(p, "asks")
        press(p, "Cancel")
        p.until("!document.querySelector('.ppl-ask')")
        press(p, "Pause")
        press(p, "Pause Bo")
        p.until("document.querySelector('.ppl-ok')")
        assert page.posts == ["POST"] and store_paused.now(fresh=True) == {"bo"}
        press(p, "Let continue")
        press(p, "Let Bo")
        p.until("document.querySelector('.ppl-ok') && document.querySelector('.ppl-ok').textContent.includes('not paused')")
        press(p, "Change worker slots")
        press(p, "+")
        press(p, "+")
        press(p, "Set Bo")
        p.until("document.querySelector('.ppl-ok') && document.querySelector('.ppl-ok').textContent.includes('worker slots')")
        assert slots(page) == {"ve": 4, "bo": 2}
        press(p, "24 hours")
        p.until("document.querySelector('.ppl').innerText.includes('Processor time in 24 hours')")


@browser
def test_another_person_sees_themselves_and_no_button(page):
    page.who = "bo"
    with at(page) as p:
        p.until("document.querySelectorAll('.ppl-c').length === 1")
        assert p.js("[...document.querySelectorAll('.ppl button')].map((b) => b.textContent)") == ["24 hours", "7 days", "30 days"]
        assert "You see your own numbers" in text(p)


@browser
def test_with_one_person_no_link_and_the_same_document(world, monkeypatch):  # noqa: F811
    asked = []
    monkeypatch.setattr(webmachine, "body", lambda *a: (200, b'{"ok": false, "error": "No numbers in this test."}'))
    monkeypatch.setattr(people_doc, "page", lambda *a: asked.append(a) or (404, b"{}", ()))
    with at(world, "#/") as p:
        p.until("document.querySelector('.hp-needs')")
        assert not p.js(RAIL) and asked == []
    assert "me" not in world.ask("GET", "/api/runs.json")[1] and not (world.home / "run" / "people-alerts.json").exists()
