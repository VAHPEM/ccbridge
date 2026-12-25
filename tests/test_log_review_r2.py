# -*- coding: utf-8 -*-
"""The Log tab's independent review (round 2): provenance under a pane, rules.md kept word for word, junk repo folders,
lines json cannot parse, one writer's total per day. Hermetic: CCBRIDGE_HOME and HOME are temp folders."""
import json
import os
import re
import time
from pathlib import Path

import pytest

import plugin_checkouts
from ccbridge import config, jobs, logread, logs, orch_base

logmast = plugin_checkouts.mast("logmast")

RULES = Path(__file__).resolve().parent.parent / "ccbridge" / "orchestrator_rules" / "rules.md"
T0 = 1_700_000_000.0


@pytest.fixture(autouse=True)
def every_kind(monkeypatch):
    """Day files from before store.py's step 3 hold lines of every kind: `write` makes such files here."""
    monkeypatch.setattr(logs, "READ", logs.KINDS + (None,))


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("CCBRIDGE_HOME", str(h))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    return h


def folder(tmp_path, name):
    d = tmp_path / "work" / name
    d.mkdir(parents=True, exist_ok=True)
    return os.path.realpath(d)


def size(home):
    return sum(f.stat().st_size for f in (home / "logs").rglob("*.jsonl"))


def test_log_provenance_tagged_child_of_a_pane_is_a_worker(home, tmp_path, monkeypatch):
    me, host_tag, helper = os.getpid(), "33" * 16, "44" * 16
    pane_dir = tmp_path / "pane"
    pane_dir.mkdir()
    jobs.write_json(pane_dir / "started.json", {"pane": 1})
    monkeypatch.setattr(orch_base, "_known_pane_hosts", lambda: {40: (pane_dir, host_tag, "S40")})

    def table(mid, mine):
        return {40: (1, 40, "S40", (), "python"), 41: (40, 41, "S41", (host_tag,), "claude"),
                42: (41, 42, "S42", mid, "python"), me: (42, me, "Sme", mine, "python")}
    both = (host_tag, helper)
    # a ledger helper's / verify's tag on the parent, on the process itself, or both: worker code, not the pane
    for mid, mine in ((both, both), (both, ()), ((host_tag,), both), ((helper,), (helper,))):
        t = table(mid, mine)
        assert logs.writer(lambda: t) == "worker"
        assert orch_base.pane_host_ancestor(lambda: t) is None
    t = table((host_tag,), (host_tag,))                     # the pane's own command still logs as the pane
    assert logs.writer(lambda: t) == "pane 1"
    assert orch_base.pane_host_ancestor(lambda: t) == host_tag


def test_log_rules_md_intact():
    """Every instruction the Log tab's change once dropped is back, and the file holds exactly one log line."""
    text = RULES.read_text(encoding="utf-8")
    flat = re.sub(r"\s+", " ", text)
    for phrase in ("you run ccbridge, read digests / questions, verify, merge, write to Ve",
                   "never on files an open task touches (`ccbridge board`), never commit yourself",
                   "uses `--worktree yes` (per its notes)", "Fix known gaps; only ",
                   "hand a small worker task (`task new --model sonnet`) whose spec lists what this run taught",
                   "Against repo notes from Ve or an older `CLAUDE.md`, these rules win on any conflict"):
        assert phrase in flat, phrase
    assert len([ln for ln in text.splitlines() if "ccbridge log" in ln]) == 1


def test_log_junk_repo_dirs_cannot_hide_a_known_repo(home, tmp_path, monkeypatch):
    monkeypatch.setattr(logread, "REPOS_MAX", 5)
    monkeypatch.setattr(logread, "SCAN_MAX", 8)
    known, other = folder(tmp_path, "known"), folder(tmp_path, "other")
    (home / "term").mkdir()
    jobs.write_json(home / "term" / "repos.json", {"repos": [{"name": "known", "path": known}]})
    logs.write("kept the cache", repo=known, by="pane 1", now=T0)
    logs.write("another repo", repo=other, by="shell", now=T0)
    for i in range(40):
        logs.write("x", repo=folder(tmp_path, f"junk{i}"), by="t9/job9", now=T0 + 2 * i)
    old = T0 - 10 * 86400                                   # the least recent of all
    for k in (known, other):
        d = home / "logs" / logs.repo_key(k)
        for p in [*d.iterdir(), d]:
            os.utime(p, (old, old))
    repos = logread.index()["streams"][0]["repos"]
    assert len(repos) == 5 and repos[0]["key"] == logs.repo_key(known)
    for k, msg in ((known, "kept the cache"), (other, "another repo")):      # a page needs no place in the index
        assert [r["msg"] for r in logread.query("claude", logs.repo_key(k))["lines"]] == [msg]


def test_log_junk_repo_dirs_listing_by_activity_and_page_refusals(home, tmp_path):
    a, b = folder(tmp_path, "a"), folder(tmp_path, "b")
    for k, age in ((a, 500), (b, 100)):
        f = logs.write("m", repo=k, by="shell")
        t = f.stat().st_mtime - age
        os.utime(f, (t, t))
    assert [r["name"] for r in logread.index()["streams"][0]["repos"]] == ["b", "a"]
    (home / "logs" / ("e" * 12)).symlink_to(home / "logs" / logs.repo_key(a))
    (home / "logs" / ("d" * 12)).write_text("a file")
    for key in ("e" * 12, "d" * 12, "0" * 12, "../" + logs.repo_key(a), "", None):
        with pytest.raises(logread.BadRequest, match="unknown repo"):
            logread.query("claude", key)


def test_log_junk_repo_dirs_per_writer_folder_cap(home, tmp_path, monkeypatch):
    monkeypatch.setattr(logs, "NEW_DIRS_MAX", 3)
    dirs = [folder(tmp_path, f"d{i}") for i in range(4)]
    for d in dirs[:3]:
        logs.write("x", repo=d, by="A", now=T0)
    with pytest.raises(logs.LogError, match="3 new repos"):
        logs.write("x", repo=dirs[3], by="A", now=T0)
    assert not (home / "logs" / logs.repo_key(dirs[3])).exists()
    logs.write("x", repo=dirs[0], by="A", now=T0)           # a folder it already has
    logs.write("x", repo=dirs[3], by="B", now=T0)           # another writer


@pytest.mark.parametrize("bad", [b"[" * 40000, b'{"msg":' + b"[" * 40000, b'{"msg": "cut', b"\xff\xfe\x00", b"17"],
                         ids=["nested", "nested-field", "cut", "binary", "number"])
def test_log_nested_json_line_is_one_bad_row(home, tmp_path, bad):
    repo = folder(tmp_path, "r")
    path = logs.write("before", repo=repo, by="pane 1")
    with open(path, "ab") as fh:
        fh.write(bad + b"\n")
    logs.write("after", repo=repo, by="pane 1")
    rows = logread.query("claude", logs.repo_key(repo))["lines"]
    assert [r.get("msg", r.get("bad")) for r in rows] == ["after", True, "before"]
    assert logmast.row(bad)["bad"] is True
    json.dumps(rows).encode("utf-8")


def test_log_nested_json_line_that_parses_but_cannot_be_shown(monkeypatch):
    def deep(*_a, **_k):
        raise RecursionError
    monkeypatch.setattr(logmast, "_row", deep)
    assert logmast.row(b'{"event": "call"}') == {"bad": True, "text": '{"event": "call"}'}


def test_log_writer_day_cap_over_all_repos(home, tmp_path):
    cfg = dict(config.DEFAULTS, log_max_day_bytes=3000)
    n, t = 0, T0 - T0 % 86400 + 10
    with pytest.raises(logs.LogError, match="day's total over all repos"):
        while n < 100:
            logs.write("x" * 100, repo=folder(tmp_path, f"d{n % 6}"), cfg=cfg, by="t9/job9", now=t + 2 * n)
            n += 1
    assert 5 < n < 30 and 2000 < size(home) <= 3000
    with pytest.raises(logs.LogError):                      # still held later that day, in a new folder too
        logs.write("x" * 1000, repo=folder(tmp_path, "fresh"), cfg=cfg, by="t9/job9", now=t + 80000)
    assert size(home) <= 3000 and not (home / "logs" / logs.repo_key(folder(tmp_path, "fresh"))).exists()
    logs.write("y", repo=folder(tmp_path, "d0"), cfg=cfg, by="pane 1", now=t + 80000)      # others are not held
    logs.write("next day", repo=folder(tmp_path, "d0"), cfg=cfg, by="t9/job9", now=t + 86400)
    assert (home / "logs" / ".day.json").stat().st_mode & 0o777 == 0o600


def test_log_writer_day_cap_ignores_the_callers_time_zone(home, tmp_path, monkeypatch):
    cfg, t = dict(config.DEFAULTS, log_max_day_bytes=1000), T0 - T0 % 86400 + 43200
    total = 0
    try:
        for i, tz in enumerate(("UTC0", "AAA-14", "BBB12")):       # up to three local dates at one instant
            monkeypatch.setenv("TZ", tz)
            time.tzset()
            for _ in range(10):
                try:
                    logs.write("x" * 100, repo=folder(tmp_path, f"z{i}"), cfg=cfg, by="w", now=t)
                    total += 1
                except logs.LogError:
                    pass
    finally:
        monkeypatch.undo()
        time.tzset()
    mine = [ln for f in (home / "logs").rglob("*.jsonl") for ln in f.read_bytes().splitlines(True) if b'"by": "w"' in ln]
    assert total == len(mine) and 0 < sum(map(len, mine)) <= 1000        # ccbridge's own "log full" line is not "w"'s


def test_log_writer_day_cap_counts_the_escaped_line(home, tmp_path):
    msg = logs.cut_message("\x01" * logs.MAX_MSG)       # write() refuses over 200 characters; the cut is a backstop
    assert len(json.dumps(msg)) < logs.MAX_ENC + 1000
    kept = msg.split(" …(cut")[0]
    assert kept == "\x01" * (logs.MAX_ENC // 6) and f"cut, {logs.MAX_MSG - len(kept)} more bytes" in msg
    assert logs.cut_message("\n" * logs.MAX_MSG) == "\n" * logs.MAX_MSG      # plain text of 4 KB is never cut


def test_log_mast_worker_is_told_and_refused_cleanly(home, tmp_path, monkeypatch, capsys):
    """The --mast sandbox keeps denying writes to the log folder: the contract says so, and the command answers with
    one clear line and exit 2, not a traceback."""
    from ccbridge import cli, contract
    for text in (contract.CONTRACT, contract.beacon_prompt("t1", "spec", mast="policy")):
        assert "Not in a `--mast` task" in text
    assert "Not in a `--mast` task" not in contract.beacon_prompt("t1", "spec")      # a non-Mast worker never meets it

    def denied(*a, **k):                                # what Seatbelt answers to a denied write
        raise PermissionError(1, "Operation not permitted", "x")
    monkeypatch.setattr(logs.jobs, "locked", denied)
    assert cli.main(["log", "--kind", "milestone", "--repo", str(folder(tmp_path, "r")), "hello"]) == 2
    err = capsys.readouterr().err
    assert "cannot write the log (Operation not permitted" in err and "--mast" in err and "Traceback" not in err
    assert not list(home.rglob("*.jsonl"))
