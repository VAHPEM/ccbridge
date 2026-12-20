# -*- coding: utf-8 -*-
"""Cheap Log tab polls (G-6 fix B): the index's task scan kept (`logread.kept`: tasks folder / Terminal files' stat,
TTL), and conditional GETs on `/api/term/logs*` (weblogs.send: strong ETag of path, query and body, 304 only after
the cookie and Origin checks, gzip from 1 KB when accepted) with logs.js sending back the last ETag of each URL.
Names: "cache" = P1, "etag" = P2. Hermetic (CCBRIDGE_HOME, HOME and the standalone Mast folder in a temp dir)."""
import gzip
import json
import os
import time
import unittest
from unittest import mock

import pytest

from term_helpers import ServerBase
from test_web_board import NODE, run_node

from ccbridge import logread, logs, tasks

CFG = {"log_max_per_min": 100000, "log_max_day_bytes": 50_000_000, "log_keep_days": 14}
LOGS_JS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ccbridge", "web", "logs.js")


def today_of(doc, key):
    return {r["key"]: r["today"] for r in doc["streams"][0]["repos"]}.get(key)


def fresh_index():
    """The index made without anything kept: what main answers."""
    logread._kept.clear()
    return logread.index()


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "ccb"
    (h / "tasks").mkdir(parents=True)
    monkeypatch.setenv("CCBRIDGE_HOME", str(h))
    monkeypatch.setenv("HOME", str(tmp_path / "userhome"))
    monkeypatch.setenv("CCBRIDGE_MAST_AUDIT", str(tmp_path / "noaudit"))
    logread._kept.clear()
    yield h
    logread._kept.clear()


def add_task(h, tid, repo, **more):
    d = {"id": tid, "title": tid, "status": "new", "jobs": [], "created_ts": 1_700_000_010, "repo": str(repo), **more}
    (h / "tasks" / tid).mkdir(parents=True, exist_ok=True)
    (h / "tasks" / tid / "task.json").write_text(json.dumps(d))


def repo_dir(tmp_path, name):
    p = tmp_path / name
    p.mkdir()
    return p


def counted(monkeypatch):
    """Counts `tasks.all_tasks` calls (the slow part: one task.json read per task)."""
    calls = [0]
    real = tasks.all_tasks

    def all_tasks():
        calls[0] += 1
        return real()
    monkeypatch.setattr(tasks, "all_tasks", all_tasks)
    return calls


def test_logs_cache_hit_reads_no_task_twice_same_json(home, tmp_path, monkeypatch):
    repo = repo_dir(tmp_path, "r1")
    add_task(home, "t-1", repo)
    logs.write("one", repo=str(repo), cfg=CFG, by="shell")
    calls = counted(monkeypatch)
    first = logread.index()
    assert calls[0] == 2                                   # known keys and the Mast tasks: once each
    second = logread.index()
    assert calls[0] == 2                                   # a hit: no task.json read again
    assert first == second == fresh_index()
    assert today_of(second, logs.repo_key(str(repo))) == 1


def test_logs_cache_changed_log_file_shows_at_once(home, tmp_path):
    repo = repo_dir(tmp_path, "r1")
    add_task(home, "t-1", repo)
    key = logs.repo_key(str(repo))
    logs.write("one", repo=str(repo), cfg=CFG, by="shell")
    assert today_of(logread.index(), key) == 1
    logs.write("two", repo=str(repo), cfg=CFG, by="shell")
    got = logread.index()
    assert today_of(got, key) == 2
    assert got == fresh_index()


def test_logs_cache_new_log_file_shows_at_once(home, tmp_path):
    a, b = repo_dir(tmp_path, "ra"), repo_dir(tmp_path, "rb")
    add_task(home, "t-1", a)
    logs.write("one", repo=str(a), cfg=CFG, by="shell")
    before = logread.index()
    assert today_of(before, logs.repo_key(str(b))) is None
    logs.write("b1", repo=str(b), cfg=CFG, by="shell")     # a new repo folder and day file
    got = logread.index()
    assert today_of(got, logs.repo_key(str(b))) == 1
    assert got == fresh_index()


def test_logs_cache_removed_log_file_shows_at_once(home, tmp_path):
    repo = repo_dir(tmp_path, "r1")
    add_task(home, "t-1", repo)
    key = logs.repo_key(str(repo))
    day = logs.write("one", repo=str(repo), cfg=CFG, by="shell")
    assert today_of(logread.index(), key) == 1
    os.unlink(day)
    got = logread.index()
    assert today_of(got, key) == 0
    assert got == fresh_index()


def test_logs_cache_new_task_and_terminal_files_rebuild(home, tmp_path, monkeypatch):
    a = repo_dir(tmp_path, "ra")
    add_task(home, "t-1", a)
    calls = counted(monkeypatch)
    logread.index()
    n = calls[0]
    add_task(home, "t-2", repo_dir(tmp_path, "rb"))       # a task came: the tasks folder's mtime changed
    logread.index()
    assert calls[0] == n + 2
    (home / "term").mkdir()
    (home / "term" / "repos.json").write_text(json.dumps({"repos": []}))
    logread.index()
    assert calls[0] == n + 4                               # a Terminal input changed


def test_logs_cache_new_task_in_the_same_tick_rebuilds(home, tmp_path, monkeypatch):
    """Linux: a file time moves every 4-10 ms only, and a folder's size stays when it gets one more entry."""
    add_task(home, "t-1", repo_dir(tmp_path, "ra"))
    calls, mtime = counted(monkeypatch), os.stat(home / "tasks").st_mtime_ns
    logread.index()
    n = calls[0]
    add_task(home, "t-2", repo_dir(tmp_path, "rb"))
    os.utime(home / "tasks", ns=(mtime, mtime))
    logread.index()
    assert calls[0] == n + 2


def test_logs_cache_ttl(home, tmp_path, monkeypatch):
    """A task.json rewritten in place changes no folder: it shows after TTL (<= 15 s), not before."""
    assert 0 < logread.TTL <= 15
    repo, run = repo_dir(tmp_path, "mrepo"), tmp_path / "run"
    add_task(home, "t-1", repo)
    calls = counted(monkeypatch)
    now = [1000.0]
    monkeypatch.setattr(logread.time, "monotonic", lambda: now[0])
    first = logread.index()
    assert first["streams"][1]["repos"] == []
    tasks_mtime = os.stat(home / "tasks").st_mtime_ns
    add_task(home, "t-1", repo, mast=True, beacon_run=str(run))      # in place: same folder
    audit = run / "mast" / "audit"
    audit.mkdir(parents=True)
    (audit / "s1.jsonl").write_text(json.dumps({"v": 1, "ts": "2026-12-05T10:00:00Z", "event": "call"}) + "\n")
    os.utime(home / "tasks", ns=(tasks_mtime, tasks_mtime))
    n = calls[0]
    now[0] += logread.TTL - 0.5
    assert logread.index() == first and calls[0] == n       # kept: inside the TTL
    now[0] += 1.0
    got = logread.index()                                   # past the TTL: read again
    assert calls[0] == n + 2
    assert [r["key"] for r in got["streams"][1]["repos"]] == [logs.repo_key(str(repo))]
    now[0] -= 100.0                                         # a clock going back never keeps a value
    logread.index()
    assert calls[0] == n + 4


class TestLogsEtag(ServerBase):
    def setUp(self):
        super().setUp()
        logread._kept.clear()
        self.addCleanup(logread._kept.clear)
        p = mock.patch.dict(os.environ, {"HOME": str(self.tmp / "userhome"),
                                         "CCBRIDGE_MAST_AUDIT": str(self.tmp / "noaudit")})
        p.start()
        self.addCleanup(p.stop)
        for i in range(40):
            logs.write(f"line {i} " + "x" * 60, repo=str(self.repo), cfg=CFG, by="shell")
        self.lkey = logs.repo_key(str(self.repo))
        self.page = f"/api/term/logs/claude/{self.lkey}"
        self.other = self.tmp / "other"
        self.other.mkdir()
        for i in range(40):
            logs.write(f"line {i} " + "x" * 60, repo=str(self.other), cfg=CFG, by="shell")
        self.okey = logs.repo_key(str(self.other))

    def get(self, path, cookie=True, origin=None, **headers):
        h = dict(headers)
        if cookie:
            h["Cookie"] = self.cookie if cookie is True else cookie
        if origin:
            h["Origin"] = origin
        return self.req(path, headers=h)

    def test_logs_etag_304_without_body_then_same_content(self):
        for path in ("/api/term/logs", self.page, self.page + "?level=info"):
            st, h, body = self.get(path)
            self.assertEqual(st, 200, body)
            tag = h["etag"]
            self.assertRegex(tag, r'^"[0-9a-f]{32}"$')         # strong
            st2, h2, b2 = self.get(path, **{"If-None-Match": tag})
            self.assertEqual((st2, b2), (304, b""), path)
            self.assertEqual(h2["etag"], tag)
            self.assertNotIn("content-length", h2)
            self.assertEqual(h2["cache-control"], "no-store")
            st3, _h3, b3 = self.get(path, **{"If-None-Match": f'"nope", {tag}'})    # one of a list
            self.assertEqual(st3, 304)
            st4, h4, b4 = self.get(path, **{"If-None-Match": '"nope"'})
            self.assertEqual((st4, h4["etag"], b4), (200, tag, body))
            raw = len(b"HTTP/1.0 304 Not Modified\r\n") + sum(len(k) + len(v) + 4 for k, v in h2.items()) + 2
            self.assertLess(raw, 1024)                         # an unchanged poll: headers only

    def test_logs_etag_changed_page_answers_200_new_tag(self):
        _st, h, body = self.get(self.page)
        _st, hi, _bi = self.get("/api/term/logs")
        logs.write("a new line", repo=str(self.repo), cfg=CFG, by="shell")
        st, h2, b2 = self.get(self.page, **{"If-None-Match": h["etag"]})
        self.assertEqual(st, 200)
        self.assertNotEqual(h2["etag"], h["etag"])
        self.assertIn("a new line", json.loads(b2)["lines"][0]["msg"])
        st, hi2, _ = self.get("/api/term/logs", **{"If-None-Match": hi["etag"]})
        self.assertEqual(st, 200)                              # the index counts it at once
        self.assertNotEqual(hi2["etag"], hi["etag"])

    def test_logs_etag_needs_cookie_and_own_origin_first(self):
        _st, h, _b = self.get(self.page)
        tag = h["etag"]
        bad_cookie = self.cookie.split("=", 1)[0] + "=" + "A" * 43
        for kw in ({"cookie": False}, {"cookie": bad_cookie}, {"origin": "http://evil.example"},
                   {"origin": f"http://127.0.0.1:{self.port + 1}"}, {"Sec-Fetch-Site": "cross-site"}):
            for path in (self.page, "/api/term/logs"):
                st, hh, b = self.get(path, **kw, **{"If-None-Match": tag})
                self.assertIn(st, (401, 403), (kw, path))
                self.assertNotIn("etag", hh, (kw, path))
                self.assertNotIn(b"line 1", b)

    def test_logs_etag_other_key_or_query_never_matches(self):
        _st, h, b = self.get(self.page)
        _st, ho, bo = self.get(f"/api/term/logs/claude/{self.okey}")
        self.assertNotEqual(h["etag"], ho["etag"])
        st, h2, _ = self.get(f"/api/term/logs/claude/{self.okey}", **{"If-None-Match": h["etag"]})
        self.assertEqual(st, 200)
        st, _h, _b = self.get(self.page + "?level=warn", **{"If-None-Match": h["etag"]})
        self.assertEqual(st, 200)
        st, _h, _b = self.get(f"/api/term/logs/mast/{self.lkey}", **{"If-None-Match": h["etag"]})
        self.assertEqual(st, 404)
        st, _h, _b = self.get("/api/term/logs", **{"If-None-Match": h["etag"]})
        self.assertEqual(st, 200)

    def test_logs_etag_gzip_from_1kb_when_accepted(self):
        _st, h, plain = self.get(self.page)
        self.assertGreater(len(plain), 1024)
        self.assertNotIn("content-encoding", h)
        self.assertEqual(h["vary"], "Accept-Encoding")
        st, hz, bz = self.get(self.page, **{"Accept-Encoding": "gzip, deflate, br"})
        self.assertEqual((st, hz["content-encoding"]), (200, "gzip"))
        self.assertEqual(gzip.decompress(bz), plain)
        self.assertEqual(int(hz["content-length"]), len(bz))
        self.assertLess(len(bz), len(plain))
        self.assertEqual(hz["etag"], h["etag"][:-1] + '-gz"')
        for tag in (hz["etag"], h["etag"]):                    # either form means "I have this content"
            st, h3, b3 = self.get(self.page, **{"Accept-Encoding": "gzip", "If-None-Match": tag})
            self.assertEqual((st, b3, h3["etag"]), (304, b"", hz["etag"]))
        st, h4, _ = self.get(self.page, **{"Accept-Encoding": "gzip;q=0"})
        self.assertNotIn("content-encoding", h4)
        _st, hi, bi = self.get("/api/term/logs", **{"Accept-Encoding": "gzip"})   # a small body: never gzipped
        self.assertLess(len(bi), 1024)
        self.assertNotIn("content-encoding", hi)

    def test_logs_etag_head(self):
        st, h, b = self.req(self.page, "HEAD", headers={"Cookie": self.cookie})
        self.assertEqual((st, b), (200, b""))
        st, _h, b = self.req(self.page, "HEAD", headers={"Cookie": self.cookie, "If-None-Match": h["etag"]})
        self.assertEqual((st, b), (304, b""))

    def test_logs_etag_weak_form_matches(self):
        # RFC 9110 13.1.2: If-None-Match uses weak comparison, so W/"<tag>" names the same content (review F1)
        for path in ("/api/term/logs", self.page):
            _st, h, _b = self.get(path)
            for given in ("W/" + h["etag"], f'"nope", W/{h["etag"]}'):
                st, h2, b2 = self.get(path, **{"If-None-Match": given})
                self.assertEqual((st, b2, h2["etag"]), (304, b"", h["etag"]), (path, given))
            st, _h, _b = self.get(path, **{"If-None-Match": 'W/"nope"'})
            self.assertEqual(st, 200)

    def test_logs_etag_star_matches_only_after_auth(self):
        for path in ("/api/term/logs", self.page):
            _st, h, _b = self.get(path)
            st, h2, b2 = self.get(path, **{"If-None-Match": "*"})
            self.assertEqual((st, b2, h2["etag"]), (304, b"", h["etag"]), path)
            for kw in ({"cookie": False}, {"origin": "http://evil.example"}):
                st, hh, b = self.get(path, **kw, **{"If-None-Match": "*"})
                self.assertIn(st, (401, 403), (kw, path))
                self.assertNotIn("etag", hh)

JS = """
  const L = require(%s);
  const doc = H.makeDoc();
  const timers = H.makeTimers();
  const sent = [];
  let version = 1;
  const bodies = () => ({
    "/api/term/logs": { streams: [{ id: "claude", name: "Claude", repos: [{ key: "aaaaaaaaaaaa", name: "r", today: version, more: false }] },
                                   { id: "mast", name: "Mast", repos: [] }], page: 200 },
    "/api/term/logs/claude/aaaaaaaaaaaa": { lines: [{ at: "2026-12-05T10:00:0" + version + "+00:00", level: "info", source: "claude",
                                              by: "shell", msg: "v" + version }], older: null, stream: "claude", key: "aaaaaaaaaaaa", name: "r" } });
  const fetch = async (url, opts) => {
    const inm = opts && opts.headers ? opts.headers["If-None-Match"] : undefined;
    sent.push([url, inm === undefined ? null : inm, opts.cache, opts.credentials]);
    const tag = '"' + url.length + "-" + version + '"';
    if (inm === tag) return { status: 304, ok: false, headers: { get: (k) => k.toLowerCase() === "etag" ? tag : null },
                              text: async () => "" };
    const text = JSON.stringify(bodies()[url]);
    return { status: 200, ok: true, headers: { get: (k) => k.toLowerCase() === "etag" ? tag : null }, text: async () => text };
  };
  const lg = L.createLogs({ document: doc, fetch, setTimeout: timers.setTimeout, clearTimeout: timers.clearTimeout });
  doc.body.append(lg.host);
  const shot = () => lg.host.textContent;
  lg.show("claude", "aaaaaaaaaaaa");
  await H.settle();
  const first = shot();
  const n1 = sent.length;
  await timers.fire();
  const second = shot();
  const unchanged = sent.slice(n1);
  version = 2;
  await timers.fire();
  const third = shot();
  const changed = sent.slice(n1 + unchanged.length);
  return { first, second, third, opening: sent.slice(0, n1), unchanged, changed, kept: lg.state.etags.size };
""" % json.dumps(LOGS_JS)


@unittest.skipIf(NODE is None, "node not installed")
def test_logs_etag_logs_js_sends_if_none_match_and_shows_the_same():
    out = run_node(JS)
    assert [s[1] for s in out["opening"]] == [None, None]                       # nothing kept yet
    assert all(s[2] == "no-store" and s[3] == "same-origin" for s in out["opening"] + out["unchanged"])
    assert sorted(s[0] for s in out["unchanged"]) == ["/api/term/logs", "/api/term/logs/claude/aaaaaaaaaaaa"]
    assert all(s[1] and s[1].endswith('-1"') for s in out["unchanged"])         # the last ETag of each URL
    assert out["second"] == out["first"]                                        # 304: exactly what it showed
    assert "v1" in out["first"]
    assert "v2" in out["third"] and "v1" not in out["third"]                    # a change is shown
    assert all(s[1].endswith('-1"') for s in out["changed"])
    assert out["kept"] == 2
