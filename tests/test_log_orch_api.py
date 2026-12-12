# -*- coding: utf-8 -*-
"""Stream "orch" ("Orchestrators") of the Log tab (logorch.py via logread / weblogs): the message store
`<ccbridge home>/orch/messages.jsonl` + rotated `messages-<yyyymmdd>.jsonl` read newest first, repos from identities
and `repo:` recipients, `app:` senders under one key, today's counts, filters q / by / level=urgent, system messages
marked, malformed and v != 1 lines skipped and counted, a missing store = an empty stream, a parent's first words on
a reply (now: one row per conversation, test_log_orch_threads), and the HTTP side: same auth, ETag / 304, GET only, fixed key patterns. A page from a 10 000-line store
answers in under 50 ms."""
import datetime
import json
import statistics
import time

import pytest
from term_helpers import ServerBase

from ccbridge import logorch, logread


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "ccb"
    h.mkdir()
    monkeypatch.setenv("CCBRIDGE_HOME", str(h))
    monkeypatch.setenv("HOME", str(tmp_path / "userhome"))
    logorch._index.clear()
    return h


def now_ts(sec=0, day=None):
    t = datetime.datetime.now().astimezone().replace(microsecond=0)
    if day is not None:
        t = t.replace(year=day.year, month=day.month, day=day.day)
    return (t - datetime.timedelta(seconds=sec)).isoformat()


def msg(i, frm="alpha/p1", to=("beta/p2",), re=None, urgent=False, kind="msg", text=None, ts=None, **extra):
    rec = {"v": 1, "id": f"m-20261210T000000-{i:06x}", "ts": ts or now_ts(), "from": frm, "to": list(to), "re": re,
           "urgent": urgent, "kind": kind, "text": text if text is not None else f"hello {i}"}
    rec.update(extra)
    return json.dumps(rec)


def store(home, lines, name="messages.jsonl"):
    d = home / "orch"
    d.mkdir(exist_ok=True)
    (d / name).write_text("".join(x + "\n" for x in lines))
    return d / name


def ids(page):
    return [int(r["id"].rsplit("-", 1)[1], 16) for r in page["lines"] if "id" in r]


def orch(doc):
    return next(s for s in doc["streams"] if s["id"] == "orch")


def test_log_orch_api_missing_store_is_empty(home):
    s = orch(logread.index())
    assert s["name"] == "Orchestrators"
    assert s["repos"] == [{"key": "all", "name": "all messages", "today": 0, "more": False}]
    p = logread.query("orch", "all")
    assert (p["lines"], p["older"], p["skipped"]) == ([], None, 0)
    (home / "orch").mkdir()
    (home / "orch" / "messages.jsonl").write_text("")
    assert logread.query("orch", "all")["lines"] == []
    with pytest.raises(logread.BadRequest):
        logread.query("orch", "0" * 12)


def test_log_orch_api_index_repos_apps_and_today(home):
    yday = datetime.date.today() - datetime.timedelta(days=1)
    store(home, [msg(1, ts=now_ts(day=yday)),                                     # not today
                 msg(2, frm="alpha/eureka", to=["repo:gamma", "all"]),
                 msg(3, frm="app:shop", to=["alpha/p1"]),
                 msg(4, frm="app:other", to=["app:shop"]),
                 msg(5, frm="ccbridge", to=["all"], kind="system"),
                 msg(6, frm="repo:app", to=["x/y/p3"])])
    s = orch(logread.index())
    by = {r["name"]: r for r in s["repos"]}
    assert [r["key"] for r in s["repos"]][:2] == ["all", "app"]
    assert set(by) == {"all messages", "apps", "alpha", "beta", "gamma", "app"}       # "x/y": no repo name
    assert by["all messages"]["today"] == 5
    assert by["apps"]["today"] == 2
    assert by["alpha"]["today"] == 2 and by["beta"]["today"] == 0 and by["gamma"]["today"] == 1
    assert by["app"]["key"] != "app" and len(by["app"]["key"]) == 12            # a repo named "app" is no clash
    assert all(r["more"] is False for r in s["repos"])


def test_log_orch_api_page_newest_first_filters_and_keys(home):
    store(home, [msg(1), msg(2, frm="beta/p2", to=["alpha/p1"], urgent=True, text="Merge queue BLOCKED"),
                 msg(3, frm="ccbridge", to=["all"], kind="system", text="lock granted to alpha/p1"),
                 msg(4, frm="app:shop", to=["repo:gamma"], text="price feed ready", zz_unknown={"a": 1})])
    assert ids(logread.query("orch", "all")) == [4, 2, 1]               # a notice-only conversation: hidden
    p = logread.query("orch", "all", notices=True)
    assert ids(p) == [4, 3, 2, 1]
    r4 = p["lines"][0]
    assert set(r4) == {"id", "at", "first_at", "count", "kind", "urgent", "subject", "participants", "more_people",
                       "waiting", "preview"}                      # one row per conversation (test_log_orch_threads)
    assert (r4["participants"], r4["subject"], r4["kind"]) == (["app chat · shop", "everyone on gamma"],
                                                               "price feed ready", "msg")
    assert p["lines"][1]["kind"] == "system" and p["lines"][1]["preview"] is None
    assert ids(logread.query("orch", "all", level="urgent")) == [2]
    assert ids(logread.query("orch", "all", by="BETA")) == [2]
    assert ids(logread.query("orch", "all", by="ccbridge", notices=True)) == [3]
    assert ids(logread.query("orch", "all", by="system", notices=True)) == [3]      # its label matches too
    assert ids(logread.query("orch", "all", q="blocked")) == [2]
    assert ids(logread.query("orch", "all", q="repo:gamma")) == [4]
    assert ids(logread.query("orch", "app")) == [4]
    keys = {r["name"]: r["key"] for r in orch(logread.index())["repos"]}
    assert ids(logread.query("orch", keys["alpha"])) == [2, 1]
    assert ids(logread.query("orch", keys["gamma"])) == [4]
    assert logread.query("orch", keys["gamma"])["name"] == "gamma"
    with pytest.raises(logread.BadRequest, match="bad level"):
        logread.query("orch", "all", level="warn")
    for bad in ("x", "standalone", "ALL", "0" * 12):
        with pytest.raises(logread.BadRequest):
            logread.query("orch", bad)


def test_log_orch_api_malformed_and_other_versions_skipped_and_counted(home):
    bad = ["not json", "[1, 2]", json.dumps({"v": 2, "id": "m-x", "ts": now_ts(), "from": "a/p1", "to": [],
                                              "text": "future"}),
           msg(90).replace('"v": 1', '"v": true'), msg(91).replace('"to": ["beta/p2"]', '"to": "beta/p2"'),
           msg(92, kind="weird"), msg(93).replace('"text": "hello 93"', '"text": 5'), "{" * 5000]
    store(home, [msg(1)] + bad + [msg(2)])
    p = logread.query("orch", "all")
    assert ids(p) == [2, 1]
    assert p["skipped"] == len(bad)
    assert not any(r.get("bad") or r.get("too_long") for r in p["lines"])
    assert orch(logread.index())["repos"][0]["today"] == 2


def test_log_orch_api_rotated_files_and_cursor(home):
    store(home, [msg(i) for i in range(0, 150)], "messages-20261208.jsonl")
    store(home, [msg(i) for i in range(150, 300)], "messages-20261209.jsonl")
    store(home, [msg(i) for i in range(300, 330)])
    (home / "orch" / "messages-old.jsonl").write_text(msg(999) + "\n")         # not a rotated name: never read
    (home / "orch" / "messages-20261201.jsonl").symlink_to(home / "orch" / "messages.jsonl")  # never followed
    assert [f.split("@")[0] for f, _p in logorch.files()] == ["messages", "messages-20261209", "messages-20261208",
                                                "messages-20261201"]
    got, cur = [], None
    for _ in range(5):                                         # every window, every numbered page of it
        p = logread.query("orch", "all", cur)
        for n in range(1, p["pages"] + 1):
            got += ids(logread.query("orch", "all", cur, number=n))
        cur = p["older"]
        if not cur:
            break
    assert got == list(range(329, -1, -1))
    with pytest.raises(logread.BadRequest, match="cursor"):
        logread.query("orch", "all", "../../etc/passwd|0|0")


def test_log_orch_api_reads_a_days_numbered_rotations_in_order(home):
    """F1: `messages-<day>-N.jsonl` (a day's 2nd... rotation) is read, ordered by N numerically (-10 after -2)."""
    for n, name in enumerate(["messages-20261210.jsonl", "messages-20261210-1.jsonl", "messages-20261210-2.jsonl",
                              "messages-20261210-10.jsonl"]):
        store(home, [msg(n * 10 + i) for i in range(10)], name)
    store(home, [msg(100 + i) for i in range(5)])
    assert [f.split("@")[0] for f, _p in logorch.files()] == ["messages", "messages-20261210-10",
                                                              "messages-20261210-2", "messages-20261210-1",
                                                              "messages-20261210"]
    assert ids(logread.query("orch", "all")) == list(range(104, 99, -1)) + list(range(39, -1, -1))


def test_log_orch_api_thread_spans_a_rotation(home):
    """A conversation whose root the store rotated away into `messages-<day>.jsonl` is still one row; a cursor is
    refused (conversations page by number, never by a file cursor)."""
    store(home, [msg(1, text="root before the rotation"), msg(2)], "messages-20261210.jsonl")
    store(home, [msg(3, re="m-20261210T000000-000001", text="reply after it"), msg(4)])
    p = logread.query("orch", "all")
    assert [(r["id"][-1], r["count"]) for r in p["lines"]] == [("4", 1), ("1", 2), ("2", 1)]
    t = logread.query("orch", "all", thread="m-20261210T000000-000001")["thread"]
    assert [m["text"] for m in t["messages"]] == ["root before the rotation", "reply after it"]
    with pytest.raises(logread.BadRequest, match="cursor"):
        logread.query("orch", "all", "messages-20261210|10|0")


def test_log_orch_api_thread_reply_names_its_parent(home):
    lines = [msg(1, text="please hold the mac-desktop resource")] + [msg(i, frm="gamma/p1", to=["delta/p1"])
                                                                      for i in range(2, 1000)]
    lines += [msg(5000, frm="beta/p2", re="m-20261210T000000-000001", text="ok"),
              msg(5002, re="m-nowhere", text="orphan")]
    store(home, lines)
    t = logread.query("orch", "all", thread="m-20261210T000000-000001")["thread"]
    ok = t["messages"][1]
    assert (ok["text"], ok["reply_to"], ok["from_label"], ok["to_labels"]) == ("ok", "", "beta · pane 2", ["beta · pane 2"])
    o = logread.query("orch", "all", thread="m-20261210T000000-00138a")["thread"]["messages"][0]
    assert o["reply_to"] == "" and o["re"] == "m-nowhere"


def test_log_orch_api_page_of_10000_under_50ms(home):
    names = ["alpha", "beta", "gamma", "delta"]
    store(home, [msg(i, frm=f"{names[i % 4]}/p{i % 6 + 1}", to=[f"{names[(i + 1) % 4]}/p1"], urgent=i % 97 == 0,
                     text=f"message {i} " + "word " * 30) for i in range(10000)])
    keys = {r["name"]: r["key"] for r in orch(logread.index())["repos"]}

    def timed(*a, **kw):
        out = []
        for _ in range(5):
            t = time.perf_counter()
            p = logread.query("orch", *a, **kw)
            out.append(time.perf_counter() - t)
        return statistics.median(out), p
    for args, kw in ((("all",), {}), ((keys["gamma"],), {}), (("all",), {"level": "urgent"})):
        took, p = timed(*args, **kw)
        assert len(p["lines"]) == logread.PAGE or kw, (args, kw)
        assert took < 0.05, (args, kw, took)
    t = time.perf_counter()
    logorch._index.clear()
    logread.index()
    assert time.perf_counter() - t < 0.5


class TestLogOrchHttp(ServerBase):
    def setUp(self):
        super().setUp()
        logorch._index.clear()
        d = self.home / "orch"
        d.mkdir()
        (d / "messages.jsonl").write_text("".join(x + "\n" for x in [
            msg(1, text='<img src=x onerror="alert(1)">'), msg(2, frm="ccbridge", to=["all"], kind="system")]))
        self.page = "/api/term/logs/orch/all"

    def get(self, path, method="GET", cookie=True, origin=None, **headers):
        h = dict(headers)
        if cookie:
            h["Cookie"] = self.cookie
        if origin:
            h["Origin"] = origin
        return self.req(path, method, headers=h)

    def test_log_orch_api_http_reads_auth_etag_get_only(self):
        st, _h, b = self.get("/api/term/logs")
        self.assertEqual(st, 200, b)
        self.assertEqual([s["id"] for s in json.loads(b)["streams"]], ["claude", "mast", "orch"])
        st, h, b = self.get(self.page + "?level=urgent")
        self.assertEqual((st, json.loads(b)["lines"]), (200, []))
        st, h, b = self.get(self.page)
        self.assertEqual(st, 200, b)
        self.assertEqual([r["kind"] for r in json.loads(b)["lines"]], ["msg"])          # notices hidden by default
        stn, _hn, bn = self.get(self.page + "?notices=1")
        self.assertEqual((stn, [r["kind"] for r in json.loads(bn)["lines"]]), (200, ["system", "msg"]))
        self.assertEqual(self.get(self.page + "?notices=2")[0], 400)
        self.assertEqual(h["cache-control"], "no-store")
        st2, _h2, b2 = self.get(self.page, **{"If-None-Match": h["etag"]})
        self.assertEqual((st2, b2), (304, b""))
        st3, _h3, b3 = self.get(self.page, cookie=False, **{"If-None-Match": h["etag"]})
        self.assertEqual(st3, 401)
        self.assertNotIn(b"alert", b3)
        st4, _h4, _b4 = self.get(self.page, origin="http://evil.example")
        self.assertEqual(st4, 403)
        hdr = {"X-CCB-Token": self.token, "Origin": self.origin, "Cookie": self.cookie}
        before = (self.home / "orch" / "messages.jsonl").read_bytes()
        for method in ("POST", "PUT", "DELETE", "PATCH"):
            st, _h, _b = self.req(self.page, method, headers=hdr, body={"text": "x"})
            self.assertEqual(st, 405, method)
        self.assertEqual((self.home / "orch" / "messages.jsonl").read_bytes(), before)
        for path in ("/api/term/logs/orch/ALL", "/api/term/logs/orch/../claude", "/api/term/logs/orch/standalone",
                     "/api/term/logs/orch/" + "0" * 12, "/api/term/logs/orch/all/x", "/api/term/logs/orch"):
            st, _h, b = self.get(path)
            self.assertEqual(st, 404, (path, b))
        for qs in ("?level=warn", "?cursor=x|1|0", "?evil=1"):
            st, _h, b = self.get(self.page + qs)
            self.assertEqual(st, 400, (qs, b))
