# -*- coding: utf-8 -*-
"""The Orchestrators stream as conversations (logorch.query via logread / weblogs): one row per thread (a root and
every reply under it however deep; a reply whose root is missing is a root), last activity, participants, subject
(`subject`, else the root's first line cut to 120), count, heads-up or message, "waiting for" from `needs_reply`
(answered once that identity replied in the thread), newest activity first; `?thread=` sends one thread oldest
first. Security (`orchlog_sec`): GET only, the Log tab's cookie / Host / Origin checks, 304 when unchanged, and a
poll of an unchanged store reads no message. Hermetic: scratch CCBRIDGE_HOME."""
import json

import pytest
from term_helpers import ServerBase

from test_log_orch_api import msg, now_ts, store
from ccbridge import logorch, logread, logwho


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "ccb"
    h.mkdir()
    monkeypatch.setenv("CCBRIDGE_HOME", str(h))
    monkeypatch.setenv("HOME", str(tmp_path / "userhome"))
    logorch._index.clear()
    logorch._threads.clear()
    logwho.forget()
    monkeypatch.setattr(logwho, "who_table", lambda now=None: [])
    return h


def mid(i):
    return f"m-20261210T000000-{i:06x}"


def rows(page):
    return [(r["id"], r["count"]) for r in page["lines"]]


def test_orchlog_threads_grouping_one_row_per_thread(home):
    store(home, [msg(1, frm="alpha/p1", to=["beta/p2"], ts=now_ts(50)),
                 msg(2, frm="beta/p2", to=["alpha/p1", "repo:gamma"], re=mid(1), ts=now_ts(40)),
                 msg(3, frm="ccbridge", to=["alpha/p1", "delta/p1"], kind="system", text="heads-up", ts=now_ts(30)),
                 msg(4, frm="alpha/p1", to=["beta/p2"], re=mid(1), ts=now_ts(20))])
    assert rows(logread.query("orch", "all")) == [(mid(1), 3)]          # the heads-up alone: a notice, hidden
    p = logread.query("orch", "all", notices=True)
    assert rows(p) == [(mid(1), 3), (mid(3), 1)] and p["total"] == 2 and p["view"] == "threads"
    a, b = p["lines"]
    assert a["at"] == json.loads(msg(4, ts=now_ts(20)))["ts"] and a["first_at"] == json.loads(msg(1, ts=now_ts(50)))["ts"]
    assert a["participants"] == ["alpha · pane 1", "beta · pane 2", "everyone on gamma"] and a["kind"] == "msg"
    assert b["kind"] == "system" and b["participants"] == ["alpha · pane 1", "delta · pane 1"]    # "System" left out
    assert not any(k.startswith("_") for r in p["lines"] for k in r)
    gamma = logorch.key_of("gamma")
    assert rows(logread.query("orch", gamma)) == [(mid(1), 3)]             # a thread shows under each repo it touches
    assert rows(logread.query("orch", logorch.key_of("delta"), notices=True)) == [(mid(3), 1)]


def test_orchlog_threads_nested_replies_one_root(home):
    store(home, [msg(1), msg(2, re=mid(1)), msg(3, re=mid(2)), msg(4, re=mid(3)), msg(5),
                 msg(6, re=mid(7)), msg(7, re=mid(6))])                       # 6 <-> 7: a cycle, its oldest roots it
    p = logread.query("orch", "all")
    assert rows(p) == [(mid(6), 2), (mid(5), 1), (mid(1), 4)]
    t = logread.query("orch", "all", thread=mid(1))["thread"]
    assert [m["id"] for m in t["messages"]] == [mid(1), mid(2), mid(3), mid(4)]   # oldest first
    assert [m["reply_to"] for m in t["messages"]] == ["", "", "", ""]             # each answers the one above
    assert t["more"] == 0 and t["count"] == 4


def test_orchlog_threads_missing_root_becomes_a_root(home):
    store(home, [msg(2, re=mid(1), text="answer to a message long gone"), msg(3, re=mid(2)), msg(4, re="m-x")])
    p = logread.query("orch", "all")
    assert rows(p) == [(mid(4), 1), (mid(2), 2)]
    assert p["lines"][1]["subject"] == "answer to a message long gone"


def test_orchlog_threads_subject_and_fallback(home):
    long = "x" * 200
    store(home, [msg(1, text="\n  first line here  \nsecond line"),
                 msg(2, text=long),
                 msg(3, text="body", subject="  Who merges first:\tshop P3 or web P1?  "),
                 msg(4, text="reply", re=mid(3), subject="ignored: not the root"),
                 msg(5, text="t", subject=42, color="blue")])                 # a non-string subject: fallback; unknown key ignored
    by = {r["id"]: r for r in logread.query("orch", "all")["lines"]}
    assert by[mid(1)]["subject"] == "first line here"
    assert len(by[mid(2)]["subject"]) == 120 and by[mid(2)]["subject"].endswith("…")
    assert by[mid(3)]["subject"] == "Who merges first: shop P3 or web P1?"
    assert by[mid(5)]["subject"] == "t" and mid(4) not in by


def test_orchlog_threads_needs_reply_answered_and_not(home):
    store(home, [msg(1, frm="ccbridge", kind="system", to=["shop/p1", "web/p2"], needs_reply=["shop/p1", "web/p2"],
                     text="you both change shop/a.py: agree who goes first"),
                 msg(2, frm="shop/p1", to=["web/p2"], re=mid(1), text="I merge first"),
                 msg(3, frm="web/p2", to=["shop/p1"], needs_reply=["shop/p1"], text="unrelated"),
                 msg(4, frm="app:x", to=["web/p2"], needs_reply="web/p2", text="not a list: ignored")])
    by = {r["id"]: r for r in logread.query("orch", "all")["lines"]}
    assert by[mid(1)]["waiting"] == ["web · pane 2"]                               # shop/p1 replied, web/p2 not yet
    assert by[mid(3)]["waiting"] == ["shop · pane 1"] and by[mid(4)]["waiting"] == []
    with open(home / "orch" / "messages.jsonl", "a") as f:
        f.write(msg(5, frm="web/p2", to=["shop/p1"], re=mid(2), text="ok, after you") + "\n")
    by = {r["id"]: r for r in logread.query("orch", "all")["lines"]}
    assert by[mid(1)]["waiting"] == [] and by[mid(1)]["count"] == 3


def test_orchlog_threads_newest_activity_first_pages_filters(home):
    lines = [msg(i, frm=f"r{i % 3}/p1", to=["x/p1"], urgent=i == 7, ts=now_ts(1000 - i)) for i in range(120)]
    lines.append(msg(500, frm="r0/p1", to=["x/p1"], re=mid(3), text="late reply", ts=now_ts(0)))
    store(home, lines)
    p1 = logread.query("orch", "all")
    assert p1["lines"][0]["id"] == mid(3) and p1["lines"][1]["id"] == mid(119)   # a late reply lifts its thread
    assert (p1["pages"], p1["total"], p1["per_page"], len(p1["lines"])) == (3, 120, 50, 50)
    p3 = logread.query("orch", "all", number=3)
    assert len(p3["lines"]) == 20 and p3["lines"][-1]["id"] == mid(0) and p3["page"] == 3
    assert rows(logread.query("orch", "all", level="urgent")) == [(mid(7), 1)]
    assert rows(logread.query("orch", "all", q="late reply")) == [(mid(3), 2)]
    assert len(logread.query("orch", "all", by="r1/")["lines"]) == 40
    for bad in ({"level": "warn"}, {"cursor": "messages@1|0|0"}, {"number": 21}, {"thread": mid(999)}):
        with pytest.raises(logread.BadRequest):
            logread.query("orch", "all", **bad)
    with pytest.raises(logread.BadRequest):
        logread.query("orch", logorch.key_of("r1"), thread=mid(3))          # r0's thread is not r1's
    with pytest.raises(logread.BadRequest):
        logread.query("claude", "all", thread=mid(3))


class TestOrchlogSec(ServerBase):
    def setUp(self):
        super().setUp()
        logorch._index.clear()
        logorch._threads.clear()
        logwho.forget()
        d = self.home / "orch"
        d.mkdir()
        (d / "messages.jsonl").write_text("".join(x + "\n" for x in [
            msg(1, text='<img src=x onerror="alert(1)">'), msg(2, frm="ccbridge", to=["all"], kind="system"),
            msg(3, re=mid(1), text="reply")]))
        self.page = "/api/term/logs/orch/all"

    def get(self, path, cookie=True, origin=None, host=None, **headers):
        h = dict(headers)
        if cookie:
            h["Cookie"] = self.cookie
        if origin:
            h["Origin"] = origin
        return self.req(path, "GET", host=host, headers=h)

    def test_orchlog_sec_cookie_host_origin_get_only(self):
        for path in (self.page, self.page + "?thread=" + mid(1)):
            st, _h, b = self.get(path)
            self.assertEqual(st, 200, b)
            st, _h, b = self.get(path, cookie=False)
            self.assertEqual(st, 401, b)
            self.assertNotIn(b"alert", b)
            st, _h, b = self.get(path, origin="http://evil.example")
            self.assertEqual(st, 403, b)
            st, _h, b = self.get(path, host=f"evil.example:{self.port}")
            self.assertEqual(st, 403, b)
            self.assertNotIn(b"alert", b)
        before = (self.home / "orch" / "messages.jsonl").read_bytes()
        hdr = {"X-CCB-Token": self.token, "Origin": self.origin, "Cookie": self.cookie}
        for method in ("POST", "PUT", "DELETE", "PATCH"):
            st, _h, _b = self.req(self.page + "?thread=" + mid(1), method, headers=hdr, body={"text": "x"})
            self.assertEqual(st, 405, method)
        self.assertEqual((self.home / "orch" / "messages.jsonl").read_bytes(), before)
        st, _h, b = self.get(self.page + "?thread=" + mid(1))
        t = json.loads(b)["thread"]
        self.assertEqual([m["id"] for m in t["messages"]], [mid(1), mid(3)])
        self.assertEqual(t["messages"][0]["text"], '<img src=x onerror="alert(1)">')    # data as JSON text, escaped by the page
        for qs, code in (("?thread=" + mid(99), 404), ("?thread=" + "x" * 201, 400), ("?cursor=a|1|0", 400)):
            st, _h, b = self.get(self.page + qs)
            self.assertEqual(st, code, (qs, b))

    def test_orchlog_sec_304_when_unchanged(self):
        for path in (self.page, self.page + "?thread=" + mid(1)):
            st, h, b = self.get(path)
            self.assertEqual(st, 200, b)
            st2, _h2, b2 = self.get(path, **{"If-None-Match": h["etag"]})
            self.assertEqual((st2, b2), (304, b""))
        _st, h, _b = self.get(self.page)
        with open(self.home / "orch" / "messages.jsonl", "a") as f:
            f.write(msg(4, text="new") + "\n")
        st3, _h3, b3 = self.get(self.page, **{"If-None-Match": h["etag"]})
        self.assertEqual(st3, 200)
        self.assertEqual(json.loads(b3)["lines"][0]["id"], mid(4))

    def test_orchlog_sec_poll_does_not_reread_an_unchanged_store(self):
        reads = []
        real = logread.read_back

        def counted(p, *a, **kw):
            reads.append(str(p))
            return real(p, *a, **kw)
        logread.read_back = counted
        try:
            for _ in range(3):
                st, _h, _b = self.get(self.page)
                self.assertEqual(st, 200)
                st, _h, _b = self.get(self.page + "?thread=" + mid(1))
                self.assertEqual(st, 200)
            n = len([r for r in reads if r.endswith("messages.jsonl")])
            self.assertLessEqual(n, 2)               # one build of the threads (+ one index read), never per poll
            with open(self.home / "orch" / "messages.jsonl", "a") as f:
                f.write(msg(4, text="new") + "\n")
            self.get(self.page)
            self.assertGreater(len([r for r in reads if r.endswith("messages.jsonl")]), n)   # size / mtime changed
        finally:
            logread.read_back = real


def test_orchlog_threads_budget_spent_counts_nothing_skipped(home, monkeypatch):
    """The newest STORE_MAX bytes fill exactly one file: the older file is not read and no phantom line is counted
    as skipped (a zero-byte read_back answers one "too long" item)."""
    store(home, [msg(i) for i in range(5)], "messages-20261209.jsonl")
    cur = store(home, [msg(i) for i in range(5, 10)])
    monkeypatch.setattr(logorch, "STORE_MAX", cur.stat().st_size)
    p = logread.query("orch", "all")
    assert (p["total"], p["skipped"], p["more"]) == (5, 0, True)
