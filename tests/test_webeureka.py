# -*- coding: utf-8 -*-
"""`GET /api/eureka.json` (ccbridge.webeureka behind ccbridge.webapi) and the runs.json fields `req` / `after_req`:
a real board server on a thread, a temp CCBRIDGE_HOME with the eureka files and task.json fixtures written by hand
(docs/design/EUREKA.md schemas)."""
import json
import time
import subprocess
import unittest
from unittest import mock

import test_webapi

from ccbridge import webeureka

REPO = "/x/trial-repo"


class EurekaBase(test_webapi.WebBase):
    def put(self, rel, doc):
        p = self.home / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(doc if isinstance(doc, str) else json.dumps(doc))
        return p

    def goal(self, gid, **d):
        d = dict({"id": gid, "repo": REPO, "title": "goal " + gid, "state": "locked",
                  "created": "2026-11-30T10:00:00+0100", "locked_at": "2026-11-30T11:00:00+0100",
                  "approved_by": "ve", "approval_words": "ok", "brief_sha256": "a" * 64}, **d)
        self.put(f"eureka/goals/{gid}/goal.json", d)

    def reqdoc(self, rid, **d):
        d = dict({"id": rid, "key": "k", "kind": "experiment", "repo": REPO, "question": "which is faster?",
                  "decision": "pick", "state": "working", "created": "2026-11-30T10:00:00+0100",
                  "updated": "2026-11-30T10:00:00+0100", "budget": {"sessions": 6, "usd": 20.0}, "verdict": None,
                  "ack": None, "tasks": []}, **d)
        self.put(f"eureka/reqs/{rid}/req.json", d)

    def run_files(self, tid, session_costs):
        d = self.runs / tid / "sessions"
        d.mkdir(parents=True, exist_ok=True)
        for i, cost in enumerate(session_costs):
            lines = [{"type": "assistant", "message": {"id": f"m{tid}{i}", "usage": {"input_tokens": 1}}}]
            if cost is not None:                       # None: a session still running, no result yet
                lines.append({"type": "result", "usage": {"input_tokens": 1}, "total_cost_usd": cost})
            (d / f"20261130-10000{i}-1-001.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))

    def result(self, jid, cost):
        self.put(f"jobs/{jid}/result.json", {"status": "done", "cost_usd": cost, "sessions": 1})

    def eureka(self):
        st, h, body = self.req("/api/eureka.json")
        self.assertEqual(st, 200, body)
        self.assertEqual(h["content-type"], "application/json; charset=utf-8")
        # strict JSON: the browser's parser refuses NaN / Infinity
        return json.loads(body, parse_constant=lambda c: self.fail("not JSON: " + c))

    def reqs(self):
        return {r["id"]: r for r in self.eureka()["reqs"]}


class TestDoc(EurekaBase):
    def test_no_eureka_dir_is_empty(self):
        doc = self.eureka()
        self.assertEqual(set(doc), {"generated", "goals", "reqs", "ideas"})
        self.assertEqual((doc["goals"], doc["reqs"]), ([], []))
        self.assertRegex(doc["generated"], r"^\d{4}-\d\d-\d\dT")
        self.assertFalse((self.home / "eureka").exists(), "a read creates nothing")

    def test_goal_and_req_fields(self):
        self.goal("G-2")
        self.goal("G-10", state="drafting", locked_at=None)
        self.reqdoc("REQ-3", question="q" * 500, state="completed", verdict="adopt",
                    ack={"task": "t-x", "none": False, "at": "2026-11-30T12:00:00+0100", "why": "secret why"})
        doc = self.eureka()
        self.assertEqual([g["id"] for g in doc["goals"]], ["G-10", "G-2"])          # newest first, by number
        self.assertEqual(doc["goals"][1], {"id": "G-2", "repo": REPO, "project": "trial-repo", "title": "goal G-2",
                                           "state": "locked", "created": "2026-11-30T10:00:00+0100",
                                           "locked_at": "2026-11-30T11:00:00+0100", "exit": None})
        r = doc["reqs"][0]
        self.assertEqual(set(r), {"id", "repo", "project", "kind", "question", "state", "verdict", "created", "updated",
                                  "budget", "usage", "tasks", "waiting_tasks", "ack", "needs_ack", "owner", "title", "sleep", "plan", "name", "detail"})
        self.assertEqual(len(r["question"]), 200)
        self.assertEqual((r["project"], r["state"], r["verdict"], r["needs_ack"]), ("trial-repo", "completed", "adopt", False))
        self.assertEqual(r["ack"], {"task": "t-x", "none": False, "at": "2026-11-30T12:00:00+0100"})
        self.assertEqual((r["budget"], r["usage"], r["tasks"], r["waiting_tasks"]),
                         ({"sessions": 6, "usd": 20.0}, {"sessions": 0, "usd": 0.0}, [], []))

    def test_project_names_match_runs_json(self):
        self.reqdoc("REQ-1", repo=REPO + "/")
        self.task("t-a", repo=REPO + "/")
        self.assertEqual(self.reqs()["REQ-1"]["project"], self.runs_json()["runs"][0]["project"])

    def test_needs_ack_only_for_unacked_terminal_reqs(self):
        for i, state in enumerate(webeureka.OPEN_STATES + webeureka.TERMINAL_STATES, 1):
            self.reqdoc(f"REQ-{i}", state=state)
        self.reqdoc("REQ-20", state="failed", ack={"task": None, "none": True, "at": "x", "why": "w"})
        got = {r["state"] for r in self.eureka()["reqs"] if r["needs_ack"]}
        self.assertEqual(got, {"completed", "failed", "canceled", "rejected"})
        self.assertFalse(self.reqs()["REQ-20"]["needs_ack"])

    def test_usage_of_req_tasks_only(self):
        self.reqdoc("REQ-1")
        self.reqdoc("REQ-2")
        # two ended sessions, the job's result.json says what they cost
        self.task("t-a", req="REQ-1", jobs=["j-a"])
        self.run_files("t-a", [0.5, 0.25])
        self.result("j-a", 0.75)
        # one ended job, then a live one (no result.json) whose first session has finished and second still runs
        self.task("t-b", req="REQ-1", jobs=["j-b1", "j-b2"])
        self.run_files("t-b", [1.0, 2.0, None])
        self.result("j-b1", 1.0)
        # result.json knows more than the session files (a cost beacon spent outside them): the larger wins
        self.task("t-c", req="REQ-2", jobs=["j-c"])
        self.run_files("t-c", [0.5])
        self.result("j-c", 0.9)
        # no `req` field (a Factory task, and one only waiting): never counted
        self.task("t-d", jobs=["j-d"])
        self.run_files("t-d", [9.0])
        self.result("j-d", 9.0)
        self.task("t-e", after_req="REQ-1", status="waiting_req")
        r = self.reqs()
        self.assertEqual(r["REQ-1"]["usage"], {"sessions": 5, "usd": 3.75})
        self.assertEqual(r["REQ-1"]["tasks"], ["t-a", "t-b"])
        self.assertEqual(r["REQ-2"]["usage"], {"sessions": 1, "usd": 0.9})

    def test_waiting_tasks_need_the_status(self):
        self.reqdoc("REQ-1")
        self.task("t-w2", after_req="REQ-1", status="waiting_req")
        self.task("t-w1", after_req="REQ-1", status="waiting_req")
        self.task("t-released", after_req="REQ-1", status="queued")
        self.task("t-other", after_req="REQ-9", status="waiting_req")
        self.assertEqual(self.reqs()["REQ-1"]["waiting_tasks"], ["t-w2", "t-w1"])        # oldest first

    def test_changed_files_are_read_again(self):
        self.reqdoc("REQ-1")
        self.assertEqual(self.reqs()["REQ-1"]["state"], "working")
        self.reqdoc("REQ-1", state="completed", verdict="reject")
        self.assertEqual(self.reqs()["REQ-1"]["state"], "completed")

    def test_malformed_files_are_skipped_never_raise(self):
        self.goal("G-1")
        self.reqdoc("REQ-1")
        self.put("eureka/goals/G-2/goal.json", '{"id": "G-2", ')          # half written
        self.put("eureka/goals/G-3/goal.json", "[1]")
        self.put("eureka/goals/G-4/goal.json", {"id": "G-9", "repo": REPO, "state": "locked"})   # not its folder
        self.goal("G-5", state=["locked"])
        self.goal("G-6", repo=7)
        (self.home / "eureka" / "goals" / "G-7").mkdir()                    # no goal.json yet
        self.put("eureka/goals/notes/goal.json", {"id": "notes", "repo": REPO, "state": "locked"})
        self.put("eureka/reqs/REQ-2/req.json", "\x00\x01")
        self.reqdoc("REQ-3", state="paused")
        self.reqdoc("REQ-4", kind=None)
        self.put("eureka/reqs/ids.json", "{}")
        self.put("tasks/t-bad/task.json", "{")
        self.task("t-odd", req=["REQ-1"], after_req={"a": 1}, status="waiting_req")
        doc = self.eureka()
        self.assertEqual([g["id"] for g in doc["goals"]], ["G-1"])
        self.assertEqual([r["id"] for r in doc["reqs"]], ["REQ-1"])
        self.assertEqual(doc["reqs"][0]["tasks"], [])

    def test_garbled_fields_stay_valid_json(self):
        self.put("eureka/reqs/REQ-1/req.json",
                 '{"id": "REQ-1", "repo": "/x/r", "kind": "experiment", "state": "working", "question": "a\\ud800b",'
                 ' "budget": {"sessions": NaN, "usd": Infinity}, "verdict": 5, "ack": "yes", "created": 1}')
        self.task("t-a", req="REQ-1", jobs=["j-a", "../x", 3], beacon_run="a\x00b")
        self.put("jobs/j-a/result.json", '{"cost_usd": NaN}')
        r = self.reqs()["REQ-1"]
        self.assertEqual(r["budget"], {"sessions": None, "usd": None})
        self.assertEqual((r["verdict"], r["ack"], r["created"], r["usage"]),
                         (None, None, None, {"sessions": 0, "usd": 0.0}))
        self.assertIn("a", r["question"])

    def test_no_subprocess(self):
        self.goal("G-1")
        self.reqdoc("REQ-1")
        self.task("t-a", req="REQ-1", jobs=["j-a"])
        self.run_files("t-a", [0.5])
        with mock.patch.object(subprocess.Popen, "_execute_child", side_effect=AssertionError("subprocess")) as spawn, \
                mock.patch("os.posix_spawn", side_effect=AssertionError("spawn")), \
                mock.patch("os.fork", side_effect=AssertionError("fork")):
            doc = webeureka.eureka_doc(str(self.runs))
        spawn.assert_not_called()
        self.assertEqual(doc["reqs"][0]["usage"], {"sessions": 1, "usd": 0.5})


class TestUsageCounting(EurekaBase):
    """A REQ's usage counted the way beacon's budget counts it."""

    def session_file(self, n, sid, cost, **result):
        d = self.runs / "t-a" / "sessions"
        d.mkdir(parents=True, exist_ok=True)
        lines = [{"type": "system", "subtype": "init", "session_id": sid}]
        if cost is not None:
            lines.append(dict({"type": "result", "session_id": sid, "usage": {"input_tokens": 1},
                               "total_cost_usd": cost}, **result))
        path =d / f"20261130-1000{n:02d}-1-{n:03d}.jsonl"
        path.write_text("".join(json.dumps(x) + "\n" for x in lines))
        return path

    def one_req(self, *job_costs):
        jids = [f"j-{i}" for i in range(len(job_costs))]
        self.reqdoc("REQ-1")
        self.task("t-a", req="REQ-1", beacon_run=str(self.runs / "t-a"), jobs=jids)
        for jid, cost in zip(jids, job_costs):
            self.result(jid, cost)

    def usage(self):
        return self.reqs()["REQ-1"]["usage"]

    def test_resumed_session_cost_counts_once(self):
        self.one_req(1.5)
        self.session_file(1, "S1", 1.0)
        self.session_file(2, "S1", 1.5)                  # --resume: the conversation's running total
        self.assertEqual(self.usage(), {"sessions": 2, "usd": 1.5})

    def test_session_resumed_by_a_second_job_counts_once(self):
        self.one_req(1.0, 1.5)                           # each job's watch reports the running total
        self.session_file(1, "S1", 1.0)
        self.session_file(2, "S1", 1.5)
        self.assertEqual(self.usage(), {"sessions": 2, "usd": 1.5})

    def test_a_growing_session_file_is_read_on(self):
        self.one_req()
        path = self.session_file(1, "S1", None)
        self.assertEqual(self.usage(), {"sessions": 1, "usd": 0.0})
        line = json.dumps({"type": "result", "session_id": "S1", "total_cost_usd": 0.75})
        with open(path, "a") as fh:
            fh.write(line[:20])                          # half a line: not counted yet
        self.assertEqual(self.usage(), {"sessions": 1, "usd": 0.0})
        with open(path, "a") as fh:
            fh.write(line[20:] + "\n")
        self.assertEqual(self.usage(), {"sessions": 1, "usd": 0.75})

    def test_rate_limited_sessions_do_not_count(self):
        self.one_req()
        self.session_file(1, "S1", 1.0)
        limits = ({"result": "Claude AI usage limit reached|1764510000"},
                  {"result": "You've hit your session limit · resets 3pm"},
                  {"result": "API Error", "api_error_status": 429})
        for n, extra in enumerate(limits, 2):
            self.session_file(n, f"S{n}", 0, is_error=True, **extra)
        self.assertEqual(self.usage(), {"sessions": 1, "usd": 1.0})

    def test_a_rate_limited_session_still_costs(self):
        self.one_req()
        self.session_file(1, "S1", 2.0, is_error=True, result="You've hit your limit")
        self.assertEqual(self.usage(), {"sessions": 0, "usd": 2.0})

    def test_other_errors_and_talk_of_limits_count(self):
        self.one_req()
        self.session_file(1, "S1", 1.0, is_error=True, subtype="error_max_turns")
        self.session_file(2, "S2", 1.0, is_error=False, result="Fixed the usage limit message")
        self.assertEqual(self.usage(), {"sessions": 2, "usd": 2.0})


class TestIdeas(EurekaBase):
    def idea(self, iid, **d):
        d = dict({"id": iid, "repo": REPO, "from_task": None, "text": "try " + iid, "state": "parked",
                  "created": "2026-11-30T10:00:00+0100", "updated": "2026-11-30T10:00:00+0100", "req": None,
                  "why": None}, **d)
        self.put(f"eureka/ideas/{iid}/idea.json", d)

    def test_eureka_ideas_fields_newest_first_and_text_cut(self):
        self.idea("I-2", why="secret why")
        self.idea("I-10", state="promoted", req="REQ-3", from_task="t-x", text="x" * 500)
        self.idea("I-3", state="dropped")
        ideas = self.eureka()["ideas"]
        self.assertEqual([i["id"] for i in ideas], ["I-10", "I-3", "I-2"])
        self.assertEqual(ideas[2], {"id": "I-2", "repo": REPO, "project": "trial-repo", "text": "try I-2",
                                    "state": "parked", "created": "2026-11-30T10:00:00+0100", "from_task": None,
                                    "req": None})
        self.assertEqual((len(ideas[0]["text"]), ideas[0]["text"][-1], ideas[0]["req"], ideas[0]["from_task"]),
                         (200, "…", "REQ-3", "t-x"))

    def test_eureka_ideas_malformed_files_are_skipped(self):
        self.idea("I-1", req="../x", from_task=5, created=7)
        self.put("eureka/ideas/I-2/idea.json", '{"id": "I-2", ')
        self.put("eureka/ideas/I-3/idea.json", "[1]")
        self.idea("I-4", state=["parked"])
        self.idea("I-5", state="maybe")
        self.idea("I-6", repo=None)
        self.idea("I-7", text="")
        self.put("eureka/ideas/I-8/idea.json", {"id": "I-9", "repo": REPO, "text": "t", "state": "parked"})
        self.put("eureka/ideas/notes/idea.json", {"id": "notes", "repo": REPO, "text": "t", "state": "parked"})
        (self.home / "eureka" / "ideas" / "I-11").mkdir()
        ideas = self.eureka()["ideas"]
        self.assertEqual([(i["id"], i["req"], i["from_task"], i["created"]) for i in ideas],
                         [("I-1", None, None, None)])

    def test_eureka_ideas_goal_exit(self):
        self.goal("G-1", exit="research")
        self.goal("G-2", exit="build")
        self.goal("G-3", exit=None)
        self.goal("G-4", exit="ship")
        self.goal("G-5", exit=["build"])
        self.goal("G-6")
        self.assertEqual({g["id"]: g["exit"] for g in self.eureka()["goals"]},
                         {"G-1": "research", "G-2": "build", "G-3": None, "G-4": None, "G-5": None, "G-6": None})

    def test_eureka_ideas_change_the_etag(self):
        self.idea("I-1")
        _, h1, _ = self.req("/api/eureka.json")
        self.idea("I-1", state="dropped", why="no")
        _, h2, _ = self.req("/api/eureka.json")
        self.assertNotEqual(h1["etag"], h2["etag"])


class TestHttp(EurekaBase):
    def test_etag_stable_until_content_changes(self):
        self.reqdoc("REQ-1")
        st, h, body = self.req("/api/eureka.json")
        self.assertEqual(st, 200)
        tag = h["etag"]
        with mock.patch("ccbridge.jobs.now_iso", return_value="2031-01-01T00:00:00+0000"):   # later, nothing changed
            st2, h2, body2 = self.req("/api/eureka.json", headers={"If-None-Match": tag})
        self.assertEqual((st2, h2["etag"], body2), (304, tag, b""))
        self.reqdoc("REQ-1", state="completed")
        st3, h3, _ = self.req("/api/eureka.json", headers={"If-None-Match": tag})
        self.assertEqual(st3, 200)
        self.assertNotEqual(h3["etag"], tag)

    def test_runs_and_eureka_bodies_do_not_share_a_cache(self):
        self.reqdoc("REQ-1")
        self.assertEqual(set(self.eureka()), {"generated", "goals", "reqs", "ideas"})
        self.assertIn("runs", self.runs_json())
        self.assertEqual(set(self.eureka()), {"generated", "goals", "reqs", "ideas"})

    def test_a_failure_is_a_json_500_without_detail(self):
        with mock.patch.object(webeureka, "eureka_doc", side_effect=RuntimeError("/secret/path")):
            st, _, body = self.req("/api/eureka.json")
        self.assertEqual((st, json.loads(body)), (500, {"error": "eureka.json failed: RuntimeError"}))

    def test_run_rows_carry_req_and_after_req(self):
        self.task("t-plain")
        self.task("t-req", req="REQ-1")
        self.task("t-wait", after_req="REQ-2", status="waiting_req")
        self.task("t-odd", req=5, after_req="")
        rows = {r["id"]: r for r in self.runs_json()["runs"]}
        self.assertEqual({k: (v["req"], v["after_req"]) for k, v in rows.items()},
                         {"t-plain": (None, None), "t-req": ("REQ-1", None), "t-wait": (None, "REQ-2"),
                          "t-odd": (None, None)})
        self.assertEqual((rows["t-wait"]["status"], rows["t-wait"]["open"], rows["t-wait"]["job"]),
                         ("waiting_req", True, None))

    def test_waiting_req_status_is_not_replaced_by_a_job_state(self):
        self.job("j-old", "done")
        self.task("t-wait", after_req="REQ-2", status="waiting_req", jobs=["j-old"])
        self.assertEqual(self.runs_json()["runs"][0]["status"], "waiting_req")

class TestSleepAsleepLabel(EurekaBase):
    def sleep(self, **kw):
        s = {"at": "2026-12-17T10:00:00+0100", "ts": time.time() - 60, "until": None, "until_ts": None, "why": "ci green",
             "handoff": "handoffs/1.md", "by": "req sleep", "seen": [], "seen_ts": None, "woke": None, "resumed": None}
        s.update(kw)
        return s

    def test_asleep_label_with_a_time(self):
        until = "2026-12-19T06:10:00+0100"
        self.reqdoc("REQ-1", sleep=self.sleep(until=until, until_ts=time.time() + 3600))
        r = self.reqs()["REQ-1"]
        self.assertEqual(r["state"], "working")
        self.assertEqual(r["sleep"]["until"], until)
        self.assertTrue(r["sleep"]["text"].startswith("asleep since "), r["sleep"])

    def test_asleep_label_without_a_time(self):
        self.reqdoc("REQ-1", sleep=self.sleep())
        r = self.reqs()["REQ-1"]
        self.assertIsNone(r["sleep"]["until"])
        self.assertIn("ci green", r["sleep"]["text"])

    def test_asleep_label_gone_when_awake_by_time_and_etag_moves(self):
        now = [time.time()]                           # the sleep's clock: held, however long a request takes
        with mock.patch.object(webeureka.eureka_sleep, "time", mock.Mock(wraps=time, time=lambda: now[0])):
            self.awake_by_time(now)

    def awake_by_time(self, now):
        self.reqdoc("REQ-1", sleep=self.sleep(until="x", until_ts=now[0] + 2))
        st, h, _ = self.req("/api/eureka.json")
        self.assertIsNotNone(self.reqs()["REQ-1"]["sleep"])
        now[0] += 1.9
        self.assertIsNotNone(self.reqs()["REQ-1"]["sleep"])
        now[0] += 0.2                                 # no file changed
        st2, h2, _ = self.req("/api/eureka.json")
        self.assertIsNone(self.reqs()["REQ-1"]["sleep"])
        self.assertNotEqual(h.get("etag"), h2.get("etag"))

    def test_live_work_marks_a_sleeping_req_whose_worker_runs_or_is_queued(self):
        import types
        from unittest import mock
        from ccbridge import tasks
        self.reqdoc("REQ-1", sleep=self.sleep())
        self.reqdoc("REQ-2", sleep=self.sleep())
        self.reqdoc("REQ-3", sleep=self.sleep())
        self.reqdoc("REQ-4")
        from ccbridge import config
        for rid, st, tid in (("REQ-1", "running", "t-1"), ("REQ-2", "queued", "t-2"), ("REQ-4", "running", "t-4")):
            self.reqdoc(rid, sleep=self.sleep() if rid != "REQ-4" else None, tasks=[tid])
            (config.tasks_dir() / tid).mkdir(parents=True, exist_ok=True)
            (config.tasks_dir() / tid / "task.json").write_text(json.dumps({"id": tid, "req": rid, "want": st}))
        with mock.patch.object(tasks.Task, "status", lambda t: t.data["want"]), \
                mock.patch.object(tasks, "all_tasks", side_effect=AssertionError("all_tasks")):
            got = self.reqs()
            (config.tasks_dir() / "t-1" / "task.json").write_text(json.dumps({"id": "t-1", "req": "REQ-1", "want": "done"}))
            again = self.reqs()                       # the job ends between two reads
        self.assertEqual([got[r]["sleep"]["live"] for r in ("REQ-1", "REQ-2", "REQ-3")], ["working", "queued", None])
        self.assertEqual(got["REQ-1"]["sleep"]["running"], ["REQ-1 · t-1"])
        self.assertIsNone(got["REQ-4"]["sleep"])
        self.assertIsNone(again["REQ-1"]["sleep"]["live"])

    def test_asleep_label_null_never_slept_unreadable_or_closed(self):
        self.reqdoc("REQ-1")
        self.reqdoc("REQ-2", sleep="junk")
        self.reqdoc("REQ-3", sleep=self.sleep(handoff="../x"))
        self.reqdoc("REQ-4", state="completed", sleep=self.sleep())
        got = self.reqs()
        for rid in got:
            self.assertIn("sleep", got[rid])
            self.assertIsNone(got[rid]["sleep"], rid)


if __name__ == "__main__":
    unittest.main()
