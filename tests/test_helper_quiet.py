# -*- coding: utf-8 -*-
"""The mark "quiet for n min" (`helper_quiet`): counted from the last record, every reason for no mark, gone with a new
record, 0 = off, a broken or missing file; where it stands (the board's row, runs.json, the Plans page) and where not
(NEEDS YOU, signals, what `watch` tells). Hermetic: scratch homes, no beacon, no process."""
import json
import os
import sys
import time
import unittest
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_web_plans_page as plans_page  # noqa: E402
from store_both import BOTH, setting  # noqa: E402
from test_board_quiet import home  # noqa: E402, F401 - a scratch home whose caller is no worker

from ccbridge import cli, config, helper_quiet, jobs, orch_board, orch_owner, tasks, webread, webruns  # noqa: E402

NOW = 1_798_200_000.0
CFG = {"helpers_quiet_min": 20}
SID = "0a1b2c3d-1111-2222-3333-444455556666"
OLD_SID = "ffffffff" + SID[8:]


def ago(minutes):
    return NOW - minutes * 60


def write(path, doc, minutes=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(doc if isinstance(doc, str) else json.dumps(doc))
    if minutes is not None:
        os.utime(path, (ago(minutes),) * 2)
    return path


def graph(records=(), problems=("in_progress",), **k):
    """`records`: [(op or "evidence", minutes ago)]."""
    nodes = [{"id": f"P{i}", "kind": "problem", "status": st, "title": f"Problem {i}", "evidence": []} for i, st in enumerate(problems, 1)]
    nodes.append({"id": "P1.S1", "kind": "solution", "status": "in_progress", "title": "Build the thing",
                  "evidence": [{"id": 1, "ts": ago(m)} for op, m in records if op == "evidence"]})
    return dict({"schema": "beacon.graph/1", "nodes": nodes, "questions": [], "paused": False, "next": "P1.S1",
                 "events": [{"op": op, "ts": ago(m)} for op, m in records if op != "evidence"]}, **k)


class Run:
    """A job of 60 minutes and its run, whose session wrote just now."""

    def __init__(self, tmp):
        self.job, self.run, self.cwd = tmp / "jobs" / "j1", tmp / "runs" / "r1", tmp / "work_tree.1"
        self.meta = {"kind": "beacon", "started_ts": ago(60), "cwd": str(self.cwd)}
        for name in helper_quiet.OWN:
            write(self.job / name, "x", 0)
        write(self.run / "sessions" / "20261225-100000-1-001.jsonl", '{"session_id":"%s"}\n' % OLD_SID, 50)
        write(self.run / "sessions" / "20261225-110000-1-002.jsonl",
              '{"type":"system","session_id":"%s"}\n{"type":"tool_progress","heartbeat":true}\n' % SID, 0)
        write(self.run / "activity.jsonl", "{}\n", 0)
        self.graph()

    def graph(self, *a, **k):
        write(self.run / "graph.json", graph(*a, **k))

    def mark(self, cfg=None, now=NOW):
        return helper_quiet.mark(cfg or CFG, self.job, self.meta, str(self.run), now=now)

    def output(self, sid=SID):
        slug = "".join(c if c.isascii() and c.isalnum() else "-" for c in os.path.realpath(self.cwd))
        return Path(os.environ["CLAUDE_CODE_TMPDIR"]) / f"claude-{os.getuid()}" / slug / sid / "tasks" / "b1.output"


@pytest.fixture
def r(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_TMPDIR", str(tmp_path / "tmp"))
    return Run(tmp_path)


# --- the count
def test_counts_from_the_jobs_start_without_a_record(r):
    assert r.mark() == {"min": 60, "step": "Build the thing"}


def test_a_session_file_that_grows_alone_keeps_the_mark(r):
    for p in [r.run / "activity.jsonl", *(r.run / "sessions").iterdir()]:
        os.utime(p, (NOW, NOW))
    assert r.mark()["min"] == 60


@pytest.mark.parametrize("op", ["evidence", "propose_done", "verify", "verify_forced", "status"])
def test_counts_from_the_last_record(r, op):
    r.graph([("evidence", 50), ("verify", 45), (op, 34)])
    assert r.mark()["min"] == 34
    r.graph([(op, 19)])
    assert r.mark() is None


def test_what_is_no_record_does_not_count(r):
    r.graph([("evidence", 40), ("config", 1), ("add_node", 1), ("answer", 1), ("watch_end", 1)])
    assert r.mark()["min"] == 40


def test_a_record_of_an_earlier_job_does_not_count(r):
    r.graph([("evidence", 300)])
    r.meta["started_ts"] = ago(25)
    assert r.mark()["min"] == 25
    r.meta["started_ts"] = ago(5)
    assert r.mark() is None


def test_the_limit_is_exact_and_the_mark_goes_with_a_record(r):
    r.graph([("evidence", 20)])
    assert r.mark(now=NOW - 1) is None
    assert r.mark()["min"] == 20
    r.graph([("evidence", 20), ("evidence", 0)])
    assert r.mark() is None


def test_zero_is_off_and_the_limit_is_config(r):
    assert r.mark({"helpers_quiet_min": 0}) is None
    assert r.mark({"helpers_quiet_min": 61}) is None
    assert r.mark({"helpers_quiet_min": 59.5})["min"] == 60


@pytest.mark.parametrize("bad", [-1, True, "20", None, float("nan"), float("inf")])
def test_config_refuses_what_is_no_number_of_minutes(bad):
    assert config.DEFAULTS["helpers_quiet_min"] == 20
    with pytest.raises(SystemExit, match="helpers_quiet_min"):
        config.validate(dict(config.DEFAULTS, helpers_quiet_min=bad))
    config.validate(dict(config.DEFAULTS, helpers_quiet_min=0))


# --- no mark
def test_a_background_commands_growing_output(r):
    p = write(r.output(), "line\n", 4)
    assert r.mark() is None
    write(p, "line\n", 6)
    assert r.mark()["min"] == 60
    write(r.output(OLD_SID), "x", 0)                       # of an earlier session: no longer this job's
    assert r.mark()


def test_a_subagents_conversation_is_no_output_of_a_command(r, tmp_path):
    p = r.output()
    p.parent.mkdir(parents=True)
    p.symlink_to(write(tmp_path / "agent.jsonl", "{}", 0))
    assert r.mark()


@pytest.mark.parametrize("name", ["round2.txt", "read/out.log", "out/logs/run.log", "a/b/c/d/run.log"])
def test_a_commands_file_in_the_jobs_folder(r, name):
    write(r.job / name, "x", 1)
    assert r.mark() is None
    write(r.job / name, "x", 10)
    assert r.mark()


def test_the_look_into_the_jobs_folder_is_bounded_and_begins_at_its_top(r, monkeypatch):
    monkeypatch.setattr(helper_quiet, "FILES_MAX", len(helper_quiet.OWN) + 6)
    for i in range(9):
        write(r.job / "big" / "deep" / f"{i}.txt", "x", 10)
    assert len(list(helper_quiet._files(r.job, helper_quiet.FILES_MAX))) == len(helper_quiet.OWN) + 4      # + 2 folders
    assert r.mark()
    write(r.job / "new.log", "x", 1)
    assert r.mark() is None


def test_a_wait_for_the_usage_limit_has_its_own_note(r):
    wait = {"event": "wait", "kind": "rate_limit", "ts": ago(30), "until": NOW + 600}
    write(r.run / "watch.jsonl", json.dumps(wait) + "\n")
    assert r.mark() is None
    write(r.run / "watch.jsonl", json.dumps(dict(wait, until=ago(5))) + "\n")
    assert r.mark()


@pytest.mark.parametrize("k", [{"questions": [{"id": 1, "node": "P1"}]}, {"problems": ("todo", "pending_verification")},
                               {"paused": True}, {"problems": ("done", "proposed")}, {"problems": ("blocked",)}])
def test_a_job_that_waits_or_is_paused(r, k):
    r.graph(**k)
    assert r.mark() is None


def test_a_proposed_problem_beside_open_work_is_no_wait(r):
    r.graph(problems=("in_progress", "proposed"))
    assert r.mark()


@pytest.mark.parametrize("kind", ["claude", None])
def test_no_beacon_job(r, kind):
    r.meta["kind"] = kind
    assert r.mark() is None


@pytest.mark.parametrize("text", [None, "", '{"nodes": [', "[]", "null"])
def test_a_broken_or_missing_graph(r, text):
    (r.run / "graph.json").unlink()
    if text is not None:
        write(r.run / "graph.json", text)
    assert r.mark() is None


def test_garbled_values(r):
    r.meta["started_ts"] = r.meta["created_ts"] = "soon"
    assert r.mark() is None
    r.meta["started_ts"] = ago(60)
    write(r.run / "graph.json", {"nodes": [3, {"evidence": [None, {"ts": "x"}, {"ts": True}]}], "events": {"a": 1}, "questions": None})
    assert r.mark() == {"min": 60, "step": ""}
    for p in (r.run / "sessions").iterdir():
        p.unlink()
    assert r.mark()                                        # no session file yet: nothing of a command to see


def test_the_step_is_one_short_printable_line(r):
    g = graph()
    g["nodes"][-1]["title"] = "a\x1b[31m\nb\u202e" + "c" * 200
    write(r.run / "graph.json", g)
    step = r.mark()["step"]
    assert step.startswith("a [31m b c") and len(step) == helper_quiet.STEP_MAX and step.isprintable()
    r.graph()
    assert helper_quiet.text(r.mark()) == "quiet for 60 min at: Build the thing"
    assert helper_quiet.text(None) == "" and helper_quiet.text({"min": 21, "step": ""}) == "quiet for 21 min"


def test_a_job_inside_the_limit_costs_no_look_at_its_output(r, monkeypatch):
    r.graph([("evidence", 3)])
    monkeypatch.setattr(helper_quiet, "grew", lambda *a: pytest.fail("looked"))
    assert r.mark() is None


# --- where it stands
@pytest.fixture(params=BOTH)
def board(request, home, monkeypatch):  # noqa: F811
    """One running task whose job started an hour ago, on the real clock; config `store` off and on."""
    monkeypatch.setenv("CLAUDE_CODE_TMPDIR", str(home / "tmp"))
    monkeypatch.setattr(orch_owner, "board_items", lambda cfg: [])
    monkeypatch.setattr(jobs.Job, "status", lambda self, m=None: self.meta.get("status"))
    with setting(request.param, str(config.path().parent)):
        run, repo, now = home / "runs" / "r1", str(home / "repo"), time.time()
        write(run / "graph.json", {"nodes": [{"id": "P1", "kind": "problem", "status": "in_progress", "title": "Write it"}]})
        t = tasks.new_task("Quiet one", repo=repo, workdir=repo, beacon_run=str(run), owner="app:me")
        t.update(status="active", jobs=["j1"])
        write(config.jobs_dir() / "j1" / "meta.json", {"id": "j1", "kind": "beacon", "task": t.id, "status": "running", "title": "Quiet one",
                                                       "cwd": repo, "created_ts": now - 3630, "started_ts": now - 3630})
        yield t, run


def test_helper_quiet_shown_on_the_board_row_only_never_an_item_or_a_signal(board):
    t, run = board
    text, items = orch_board.board_items(config.load())
    row = [ln for ln in text.splitlines() if "quiet for" in ln]
    assert len(row) == 1 and t.id in row[0] and row[0].endswith("quiet for 60 min at: Write it")
    assert items == [] and "Nothing needs the orchestrator" in text
    v = orch_board.task_view(config.load(), t)
    assert v["quiet"]["min"] == 60
    rows = webruns.runs_doc(str(run.parent), time.time())["runs"]
    assert [x["quiet"] for x in rows] == ([] if tasks.on() else [v["quiet"]])       # runs.json lists no task of the tables yet
    assert orch_board.attention(v) is None and orch_board.signals(v) == []       # watch, tick's wake-up and notices go by these
    write(run / "graph.json", {"nodes": [{"id": "P1", "kind": "problem", "status": "in_progress", "evidence": [{"ts": time.time()}]}]})
    assert "quiet for" not in orch_board.board_items(config.load())[0]


@pytest.mark.parametrize("argv,times", [(["tick", "--rows"], 1), (["tick"], 0), (["board"], 1), (["board", "--all"], 1)])
def test_helper_quiet_shown_once_on_the_row_of_board_and_tick(board, capsys, argv, times):
    cli.main(["--as", "app:me"] + argv)
    assert capsys.readouterr().out.count("quiet for 60 min") == times      # a bare `tick` prints no rows at all


def test_an_ended_job_has_none(board):
    p = config.jobs_dir() / "j1" / "meta.json"
    write(p, dict(json.loads(p.read_text()), status="failed"))
    assert orch_board.task_view(config.load(), board[0])["quiet"] is None


def test_helper_quiet_shown_by_the_board_and_the_page_only():
    """No notice, no watch line, no automatic step: whoever imports it shows it (`webread` keeps the graph's last record)."""
    src = Path(helper_quiet.__file__).parent
    users = {p.name for p in src.glob("*.py") if "helper_quiet" in p.read_text(encoding="utf-8")}
    assert users == {"config.py", "orch_board.py", "webread.py", "webruns.py", "webplans.py"}


class QuietPage(plans_page.PlansBase):
    routes, page, remeta = plans_page.PlansPage.routes, plans_page.PlansPage.page, plans_page.PlansPage.remeta

    def quiet(self, minutes=34):
        now = time.time()
        write(self.runs / "t-a" / "graph.json", {"nodes": [
            {"id": "P1", "kind": "problem", "status": "in_progress", "title": "It <b>shows</b>", "evidence": [{"ts": now - minutes * 60 - 5}]}]})
        self.remeta("j1", kind="beacon", status="running", started_ts=now - 7200, ended_ts=None)

    def run_of(self):
        return next(x for x in self.get("/api/runs.json")["runs"] if x["id"] == "t-a")

    def test_helper_quiet_shown_in_runs_json_only_while_marked(self):
        self.assertNotIn("quiet", self.run_of())
        self.quiet()
        self.assertEqual(self.run_of()["quiet"], {"min": 34, "step": "It <b>shows</b>"})
        doc = self.get("/api/runs.json")
        self.assertEqual([n for n in doc["needs"] if n["run"] == "t-a"], [])
        self.assertEqual([x["id"] for x in doc["runs"] if "quiet" in x], ["t-a"])
        self.quiet(minutes=3)
        self.assertNotIn("quiet", self.run_of())
        self.quiet()
        write(self.home / "config.json", {"helpers_quiet_min": 0})
        self.assertNotIn("quiet", self.run_of())

    @unittest.skipUnless(plans_page.NODE, "node is not installed")
    def test_helper_quiet_shown_on_the_plans_page(self):
        look = """return {task: w.panel("Selected task"), marks: w.all((e) => e.hasClass("pl-quiet")).map((e) => e.textContent),
          bold: w.all((e) => e.tagName === "B" && e.textContent === "shows").length};"""
        out = self.page(look, "#/r/$P/plan/t-plan")
        self.assertEqual(out["marks"], [])
        self.assertNotIn("quiet for", out["task"])
        self.quiet()
        out = self.page(look, "#/r/$P/plan/t-plan")
        self.assertEqual((out["marks"], out["bold"]), (["quiet for 34 min"], 0))
        self.assertIn("Nothing recorded: quiet for 34 min, at: It <b>shows</b>", out["task"])


def test_the_reduced_graph_keeps_the_last_record_only():
    g = webread.slim_graph(graph([("evidence", 9), ("verify", 5)]))
    assert g["last"] == {"ts": ago(5), "step": "Build the thing", "waits": False}
    assert "evidence" not in json.dumps(g)
    assert webruns.graph_counts(g)["total"] == 1
