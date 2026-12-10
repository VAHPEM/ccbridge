# -*- coding: utf-8 -*-
"""Stream "mast" of the Log tab (logmast.py, logread.py): every `--mast` task's `<run>/mast/audit/*.jsonl` grouped
by repo, a standalone `~/.mast/audit`, events shown as fields (unknown keys as key=value, raw content cut), and the
reader: only bounded tails (READ_MAX bytes, FILES_MAX files per request), a huge line shown once as "too long",
paging newest first with a cursor that names only listed files."""
import datetime
import functools
import json
import os

import pytest

from ccbridge import logmast, logread, logs
from log_mast_fixture import ev, mast_task  # noqa: F401 (shared with the core Log tests)


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "ccb"
    h.mkdir()
    monkeypatch.setenv("CCBRIDGE_HOME", str(h))
    monkeypatch.setenv("HOME", str(tmp_path / "userhome"))      # ~/.mast/audit: never Ve's
    monkeypatch.delenv("CCBRIDGE_MAST_AUDIT", raising=False)
    return h


def test_log_mast_stream_sources_per_repo_and_standalone(home, tmp_path):
    r1, r2 = tmp_path / "r1", tmp_path / "r2"
    r1.mkdir(), r2.mkdir()
    a = mast_task(home, "t1-a", r1, tmp_path / "runs/t1-a", {"S1": [ev(1)]})
    mast_task(home, "t2-b", r1, tmp_path / "runs/t2-b", {"S2": [ev(2)], "S3": [ev(3)]})
    mast_task(home, "t3-c", r2, tmp_path / "runs/t3-c", {"S4": [ev(4)]}, mast_on=False)     # not --mast
    (a / "evil.jsonl").symlink_to(tmp_path / "r2")                                        # never followed
    (a / "../x.jsonl").write_text(ev(9) + "\n")                                            # outside the audit folder
    (a / "notes.txt").write_text("x")
    alone = tmp_path / "userhome/.mast/audit"
    alone.mkdir(parents=True)
    (alone / "S9.jsonl").write_text(ev(9) + "\n")
    src = logmast.sources()
    assert set(src) == {logs.repo_key(str(r1)), "standalone"}
    ids = sorted(f for f, _p, _m in src[logs.repo_key(str(r1))]["files"])
    assert ids == ["t1-a/S1.jsonl", "t2-b/S2.jsonl", "t2-b/S3.jsonl"]
    assert src["standalone"]["name"] == "(standalone)"
    idx = logread.index()
    mast_repos = {r["key"]: r for r in idx["streams"][1]["repos"]}
    assert mast_repos[logs.repo_key(str(r1))]["today"] == 3 and mast_repos["standalone"]["today"] == 1


def test_log_mast_stream_event_fields_unknown_keys_content(home):
    big = "A" * 9000
    lines = [
        ev(1, event="result", status="ok", chars=18, shown=[0, 18], truncated=False, mode="envelope",
           findings=[{"rule_id": "R1", "family": "instruction_to_ai", "offset": 6, "length": 28, "severity": "high"}],
           content=big, zz_new={"a": 1}, other="<script>alert(1)</script>"),
        ev(2, event="gate", gate={"action": "deny", "reason": "consequential"}, args_sha256="ab" * 32),
        ev(3, event="result", status="timeout"),
        ev(4),
    ]
    rows = [logmast.row(x.encode()) for x in lines]
    r = rows[0]
    assert (r["event"], r["where"], r["sizes"], r["findings"], r["session"]) == (
        "result", "labhand / run_cmd", "chars=18, shown=[0, 18], truncated=false", "R1 (high)", "S1")
    assert ["zz_new", '{"a": 1}'] in r["extra"] and ["other", "<script>alert(1)</script>"] in r["extra"]
    assert len(r["content"]) < 8100 and r["content"].startswith("A" * 8000) and "more chars" in r["content"]
    assert r["level"] == "warn"
    assert rows[1]["decision"] == "deny: consequential" and rows[1]["level"] == "warn"
    assert rows[2]["level"] == "error" and rows[3]["level"] == "info" and "content" not in rows[3]
    assert logmast.row(b"{not json")["bad"] and logmast.row(b"[1, 2]")["bad"]


def test_log_mast_stream_huge_line_and_paging(home, tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    lines = [ev(i, n=i) for i in range(500)]
    lines.insert(250, ev(999, event="note", note="H" * (300 * 1024)))          # one 300 KB line
    mast_task(home, "t1-a", repo, tmp_path / "run", {"S1": lines[:300]})
    newer = tmp_path / "run/mast/audit/S2.jsonl"
    newer.write_text("".join(x + "\n" for x in lines[300:]))
    os.utime(newer, (2e9, 2e9))                                                   # newest file first
    key = logs.repo_key(str(repo))
    got, cursor, pages = [], None, 0
    while True:                                                    # every window, every numbered page of it
        p = logread.query("mast", key, cursor)
        for n in range(1, p["pages"] + 1):
            pn = logread.query("mast", key, cursor, number=n)
            assert pn["read"] <= logread.READ_MAX and len(pn["lines"]) <= logread.PAGE and pn["pages"] == p["pages"]
            got += pn["lines"]
            pages += 1
        cursor = p["older"]
        if not cursor:
            break
        assert pages < 40
    ns = [json.loads(dict(r["extra"])["n"]) for r in got if not r.get("too_long")]
    assert ns == list(range(499, -1, -1))                                       # every line once, newest first
    assert sum(1 for r in got if r.get("too_long")) == 1
    p = logread.query("mast", key, None, q="H" * 10)                             # a filter hides the marker
    assert not any(r.get("too_long") for r in p["lines"])


def test_log_mast_stream_reads_only_a_tail(home, tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    a = mast_task(home, "t1-a", repo, tmp_path / "run", {})
    with open(a / "S1.jsonl", "w") as fh:
        for i in range(60000):
            fh.write(ev(i, n=i, pad="x" * 300) + "\n")                            # ~ 25 MB
    assert (a / "S1.jsonl").stat().st_size > 20 * 1024 * 1024
    p = logread.query("mast", logs.repo_key(str(repo)))
    assert p["read"] <= logread.READ_MAX and len(p["lines"]) == logread.PAGE
    assert json.loads(dict(p["lines"][0]["extra"])["n"]) == 59999
    idx = logread.index()
    [r] = idx["streams"][1]["repos"]
    assert r["more"] is True and r["today"] <= logread.COUNT_MAX // 300


def test_log_mast_stream_cursor_and_key_refusals(home, tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    mast_task(home, "t1-a", repo, tmp_path / "run", {"S1": [ev(i) for i in range(5)]})
    key = logs.repo_key(str(repo))
    for bad in ("../../etc/passwd|0|0", "t1-a/S1.jsonl|x|0", "t1-a/S1.jsonl|5|2", "t1-a/S1.jsonl|-5|0", "nope"):
        with pytest.raises(logread.BadRequest):
            logread.query("mast", key, bad)
    for stream, k in (("mast", "0" * 12), ("mast", "../x"), ("other", key), ("claude", "../../x"),
                      ("claude", key)):
        with pytest.raises(logread.BadRequest):
            logread.query(stream, k)
    assert len(logread.query("mast", key, "t1-a/S1.jsonl|-1|0")["lines"]) == 5


def test_log_mast_stream_claude_stream_pages_too(home, tmp_path, monkeypatch):
    monkeypatch.setattr(logs, "resolve_repo", functools.lru_cache(maxsize=None)(logs.resolve_repo))  # git once a repo
    repo = tmp_path / "r"
    repo.mkdir()
    cfg = {"log_max_per_min": 10000, "log_max_day_bytes": 5_000_000, "log_keep_days": 14}
    for i in range(450):
        logs.write(f"m{i}", repo=str(repo), cfg=cfg, by="shell", level="warn" if i % 3 == 0 else "info")
    d = logs.root() / logs.repo_key(str(repo))
    old = d / f"{(datetime.date.today() - datetime.timedelta(days=1)).isoformat()}.jsonl"
    old.write_text(json.dumps({"at": "y", "level": "error", "source": "s", "msg": "yesterday", "by": "x"}) + "\n")
    key = logs.repo_key(str(repo))
    p1 = logread.query("claude", key)
    assert [r["msg"] for r in p1["lines"][:2]] == ["m449", "m448"] and len(p1["lines"]) == logread.PAGE
    assert (p1["pages"], p1["total"], p1["older"]) == (10, 451, None)         # 50 a page, numbered by the server
    p10 = logread.query("claude", key, number=10)
    assert p10["lines"][-1]["msg"] == "yesterday" and len(p10["lines"]) == 1
    assert all(r["level"] == "warn" for r in logread.query("claude", key, level="warn")["lines"])
    assert [r["msg"] for r in logread.query("claude", key, q="M44")["lines"]][:2] == ["m449", "m448"]
    [r] = logread.index()["streams"][0]["repos"]
    assert (r["key"], r["name"], r["today"], r["more"]) == (key, "r", 450, False)


def test_log_mast_stream_older_keeps_reordered_files(home, tmp_path):
    """Review P10: "older" freezes the rest of the window's file order and ends too: a line logged to an audit file the
    window had not reached moves it ahead by mtime, yet the "Older" window still holds that file's lines."""
    alone = tmp_path / "userhome/.mast/audit"
    alone.mkdir(parents=True)
    now = datetime.datetime.now().timestamp()

    def write(name, tag, n, mt):
        with open(alone / name, "a") as h:
            h.write("".join(ev(i, tool=f"{tag}{i}") + "\n" for i in range(n)))
        os.utime(alone / name, (mt, mt))
    write("b.jsonl", "B", 60, now - 100)
    write("a.jsonl", "A", logread.WINDOW + 100, now - 50)                     # window 1 ends inside a.jsonl
    w1 = logread.query("mast", "standalone")
    assert w1["total"] == logread.WINDOW and "@" in w1["older"]
    before = logread.query("mast", "standalone", w1["older"])
    write("b.jsonl", "Bnew", 1, now)                                          # b.jsonl moves ahead of a.jsonl
    after = logread.query("mast", "standalone", w1["older"])
    assert before["total"] == after["total"] == 160 and after["older"] is None
    assert [r["lines"] for r in (before, after)][0] == after["lines"]
    last = logread.query("mast", "standalone", w1["older"], number=after["pages"])
    assert last["lines"][-1]["where"] == "labhand / B0"                       # b.jsonl still closes the stream
    plain = logread.query("mast", "standalone", w1["older"].split("@")[0])    # no token: the live order, as before
    assert plain["total"] == 100


def test_log_mast_stream_pages_anchored_while_logging(home, tmp_path):
    """Review P8: "start" freezes the whole window (every file's end, in page 1's order), not just its first file: a
    line logged to an older audit file moves it ahead by mtime, yet pages 2..N keep their lines and count."""
    alone = tmp_path / "userhome/.mast/audit"
    alone.mkdir(parents=True)
    now = datetime.datetime.now().timestamp()

    def write(name, tag, n, mt):
        with open(alone / name, "a") as h:
            h.write("".join(ev(i, tool=f"{tag}{i}") + "\n" for i in range(n)))
        os.utime(alone / name, (mt, mt))
    write("b.jsonl", "B", 60, now - 100)
    write("a.jsonl", "A", 60, now - 50)
    p1 = logread.query("mast", "standalone")
    assert (p1["total"], p1["pages"]) == (120, 3) and "@" in p1["start"]
    assert logread.query("mast", "standalone")["start"] == p1["start"]        # an unchanged window: same token (ETag)
    before = [logread.query("mast", "standalone", p1["start"], number=n) for n in (2, 3)]
    write("b.jsonl", "Bnew", 1, now)                                          # another session logs while Ve pages
    write("a.jsonl", "Anew", 1, now - 10)
    after = [logread.query("mast", "standalone", p1["start"], number=n) for n in (2, 3)]
    sig = lambda rs: [(r["total"], r["pages"], r["lines"]) for r in rs]
    assert sig(after) == sig(before)
    assert after[1]["lines"][-1]["where"] == "labhand / B0"                   # b.jsonl still closes the window
    assert logread.query("mast", "standalone")["total"] == 122                # page 1 again: a new window with both
    with pytest.raises(logread.BadRequest):
        logread.query("mast", "standalone", p1["start"].split("@")[0] + "@nothex!", number=2)
    gone = logread.query("mast", "standalone", p1["start"].split("@")[0] + "@" + "0" * 16, number=2)
    assert gone["total"] >= 60                                                 # an unknown token: first file anchored
