# -*- coding: utf-8 -*-
"""Stream "mast" of the Log tab (logmast.py, logread.py): every `--mast` task's `<run>/mast/audit/*.jsonl` grouped
by repo, a standalone `~/.mast/audit`, events shown as fields (unknown keys as key=value, raw content cut), and the
reader: only bounded tails (READ_MAX bytes, FILES_MAX files per request), a huge line shown once as "too long",
paging newest first with a cursor that names only listed files."""
import datetime
import json
import os
from pathlib import Path

import pytest

from ccbridge import jobs, logmast, logread, logs, mast


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "ccb"
    h.mkdir()
    monkeypatch.setenv("CCBRIDGE_HOME", str(h))
    monkeypatch.setenv("HOME", str(tmp_path / "userhome"))      # ~/.mast/audit: never Ve's
    monkeypatch.delenv("CCBRIDGE_MAST_AUDIT", raising=False)
    return h


def ev(i, **kw):
    rec = {"v": 1, "ts": f"2026-12-02T10:00:{i % 60:02d}.000+00:00", "session": "S1", "event": "call",
           "call": f"c{i}", "upstream": "labhand", "tool": "run_cmd", "channel": "untrusted"}
    rec.update(kw)
    return json.dumps(rec)


def mast_task(home, tid, repo, run, lines_by_session, mast_on=True):
    d = home / "tasks" / tid
    d.mkdir(parents=True)
    jobs.write_json(d / "task.json", {"id": tid, "repo": str(repo), "beacon_run": str(run),
                                      **({"mast": {"policy": "p"}} if mast_on else {})})
    a = Path(mast.audit_dir(str(run)))
    a.mkdir(parents=True, exist_ok=True)
    for sess, lines in lines_by_session.items():
        (a / f"{sess}.jsonl").write_text("".join(x + "\n" for x in lines))
    return a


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
    while True:
        p = logread.query("mast", key, cursor)
        assert p["read"] <= logread.READ_MAX and len(p["lines"]) <= logread.PAGE
        got += p["lines"]
        pages += 1
        cursor = p["older"]
        if not cursor:
            break
        assert pages < 20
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


def test_log_mast_stream_claude_stream_pages_too(home, tmp_path):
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
    assert [r["msg"] for r in p1["lines"][:2]] == ["m449", "m448"] and len(p1["lines"]) == 200
    p3 = logread.query("claude", key, logread.query("claude", key, p1["older"])["older"])
    assert p3["lines"][-1]["msg"] == "yesterday" and p3["older"] is None
    assert all(r["level"] == "warn" for r in logread.query("claude", key, level="warn")["lines"])
    assert [r["msg"] for r in logread.query("claude", key, q="M44")["lines"]][:2] == ["m449", "m448"]
    [r] = logread.index()["streams"][0]["repos"]
    assert (r["key"], r["name"], r["today"], r["more"]) == (key, "r", 450, False)
