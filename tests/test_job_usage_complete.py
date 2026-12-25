# -*- coding: utf-8 -*-
"""A job's usage counts every session and subagent, de-duplicated per message id (test_usage_*): a `result`'s
`modelUsage` (all turns, subagents) not its last-turn `usage`; a session whose last `result` has zero `usage` still
counts; transcripts (main + `subagents/`) give each message's final counters, model and cache-write TTL; a resumed
session's messages count in the job whose time they fall in; a stopped / lost job is priced from what its files record;
cache writes are priced by their recorded TTL. Synthetic files only."""
import json
import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ccbridge import Base  # noqa: E402

from ccbridge import jobs, jobscan, jobtokens, tasks, termctx  # noqa: E402

OPUS = "claude-opus-5-5"
T0 = 1796000000.0                 # a job's start (epoch seconds)


def iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(ts))


def usage(inp=0, cw=0, cr=0, out=0, w1h=None):
    u = {"input_tokens": inp, "cache_creation_input_tokens": cw, "cache_read_input_tokens": cr, "output_tokens": out}
    if w1h is not None:
        u["cache_creation"] = {"ephemeral_1h_input_tokens": w1h, "ephemeral_5m_input_tokens": cw - w1h}
    return u


def msg(mid, u, model=OPUS, sid=None, sub=False, ts=None):
    e = {"type": "assistant", "message": {"id": mid, "model": model, "usage": u}}
    if sid:
        e["session_id"] = sid
    if sub:
        e["parent_tool_use_id"] = "toolu_1"
    if ts is not None:
        e["timestamp"] = iso(ts)
    return json.dumps(e) + "\n"


def result(usd, u, mu=None, sid=None):
    e = {"type": "result", "total_cost_usd": usd, "usage": u}
    if sid:
        e["session_id"] = sid
    if mu is not None:
        e["modelUsage"] = {OPUS: {"inputTokens": mu[0], "cacheCreationInputTokens": mu[1],
                                  "cacheReadInputTokens": mu[2], "outputTokens": mu[3], "costUSD": usd}}
    return json.dumps(e) + "\n"


def init(sid):
    return json.dumps({"type": "system", "subtype": "init", "session_id": sid}) + "\n"


def tot(u):
    return (u["input"], u["cache_write"], u["cache_read"], u["output"])


class TestJobUsageComplete(Base):
    def setUp(self):
        super().setUp()
        self.cfg = self.tmp / "claude-config"
        p = mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.cfg)})
        p.start()
        self.addCleanup(p.stop)
        jobscan._cache.clear()

    def job(self, text, **meta):
        j = jobs.new_job("x", "claude", cwd=str(self.project))
        j.update(started_ts=T0, **meta)
        Path(j.p("stream.jsonl")).write_text(text)
        return j

    def transcript(self, sid, main_lines, subagents=()):
        d = termctx.project_dir(str(self.project), str(self.cfg))
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{sid}.jsonl").write_text("".join(main_lines))
        if subagents:
            (d / sid / "subagents").mkdir(parents=True)
            for i, lines in enumerate(subagents):
                (d / sid / "subagents" / f"agent-{i}.jsonl").write_text("".join(lines))

    # --- P1: every turn, every subagent, every session ---------------------------------------------------------
    def test_usage_sessions_result_model_usage_counts_all_turns_and_subagents(self):
        # two turns (a Stop-gate continuation) and a subagent; the last result's `usage` is its last turn only
        j = self.job(init("s1") + msg("m1", usage(10, 1000, 50000, 1)) + msg("a1", usage(5, 500, 9000, 1), sub=True)
                     + result(0.5, usage(15, 1500, 59000, 300), mu=(15, 1500, 59000, 300))
                     + msg("m2", usage(1, 100, 60000, 1))
                     + result(0.8, usage(1, 100, 60000, 40), mu=(16, 1600, 119000, 340)))
        u = jobtokens.measure(j)
        self.assertEqual(tot(u), (16, 1600, 119000, 340))            # modelUsage, not the last turn's 60,141
        self.assertEqual(u["total"], 16 + 1600 + 119000 + 340)
        self.assertAlmostEqual(u["usd"], 0.8)
        self.assertEqual(u["ctx"], 1 + 100 + 60000)                  # the main thread's last turn

    def test_usage_sessions_zero_last_result_still_counted(self):
        # a session whose last result reports zero `usage` (a continuation with no call) is not dropped, nor its cost
        run = self.tmp / "run"
        (run / "sessions").mkdir(parents=True)
        j = jobs.new_job("b", "beacon", cwd=str(self.project), beacon_run=str(run))
        j.update(**{jobtokens.BEFORE_KEY: [], "started_ts": T0})
        (run / "sessions" / "20261204-014335-1-001.jsonl").write_text(
            init("s-a") + msg("m1", usage(50, 163042, 3073810, 1))
            + result(2.6, usage(46, 162214, 2899754, 36988), mu=(46, 162214, 2899754, 36988))
            + result(2.659218, usage(), mu=(50, 163042, 3073810, 36996)))
        (run / "sessions" / "20261204-021234-1-002.jsonl").write_text(
            init("s-b") + msg("n1", usage(30, 50331, 728917, 2))
            + result(0.6477114, usage(30, 50331, 728917, 4958), mu=(30, 50331, 728917, 4958)))
        u = jobtokens.measure(j)
        self.assertEqual(u["sessions"], 2)
        self.assertEqual(u["total"], 3273898 + 784236)
        self.assertAlmostEqual(u["usd"], 2.659218 + 0.6477114)
        self.assertEqual(sorted(u["usd_by_session"]), ["sid:s-a", "sid:s-b"])

    def test_usage_subagent_transcripts_counted_once_per_message(self):
        # the stream's output counts are stream-start values; the transcripts (main + subagents) hold the final ones
        j = self.job(init("s2") + msg("m1", usage(10, 2000, 0, 1)) + msg("a1", usage(5, 300, 1000, 1), sub=True)
                     + msg("m2", usage(2, 100, 2000, 1))
                     + result(0.01, usage(2, 100, 2000, 9), mu=(17, 2400, 3000, 711)))
        self.transcript("s2", [msg("m1", usage(10, 2000, 0, 1), ts=T0 + 1), msg("m1", usage(10, 2000, 0, 400),
                                                                                  ts=T0 + 1),
                               msg("m2", usage(2, 100, 2000, 9), ts=T0 + 9)],
                        subagents=[[msg("a1", usage(5, 300, 1000, 300), ts=T0 + 3),
                                    msg("a2", usage(4, 0, 1300, 2), ts=T0 + 4)],      # not in the stream
                                   [msg("a1", usage(5, 300, 1000, 300), ts=T0 + 3)]])  # the same id: once
        u = jobtokens.measure(j)
        self.assertEqual(tot(u), (10 + 5 + 4 + 2, 2000 + 300 + 100, 0 + 1000 + 1300 + 2000, 400 + 300 + 2 + 9))
        self.assertEqual(u["sessions"], 1)
        priced = sum(jobscan.price([0, OPUS, c, 0, None, True, None]) for c in
                     ((10, 2000, 0, 400), (5, 300, 1000, 300), (4, 0, 1300, 2), (2, 100, 2000, 9)))
        self.assertAlmostEqual(u["usd"], priced)                    # more than the 0.01 reported: the larger counts

    def test_usage_sessions_resumed_session_split_by_job_time(self):
        # one session resumed by a second job: its transcript holds both; each job counts the messages of its time
        self.transcript("s3", [msg("m1", usage(1, 0, 1000, 10), ts=T0 + 10),
                               msg("m2", usage(1, 0, 2000, 20), ts=T0 + 5000)])
        first = self.job(init("s3") + msg("m1", usage(1, 0, 1000, 1)), ended_ts=T0 + 100)
        second = self.job(init("s3") + msg("m2", usage(1, 0, 2000, 1)))
        second.update(started_ts=T0 + 4000, ended_ts=T0 + 6000)
        self.assertEqual(jobtokens.measure(first)["cache_read"], 1000)
        self.assertEqual(jobtokens.measure(second)["cache_read"], 2000)
        a, b = jobtokens.measure(first), jobtokens.measure(second)
        self.assertEqual(jobtokens.add(a, b)["cache_read"], 3000)
        self.assertEqual(jobtokens.add(a, b)["sessions"], 1)

    def test_usage_sessions_later_jobs_files_not_counted(self):
        # an ended beacon job: session files the run added after its end are a later job's
        run = self.tmp / "run2"
        (run / "sessions").mkdir(parents=True)
        end = time.mktime(time.strptime("20261204-120000", "%Y%m%d-%H%M%S"))
        j = jobs.new_job("b", "beacon", cwd=str(self.project), beacon_run=str(run))
        j.update(**{jobtokens.BEFORE_KEY: [], "started_ts": end - 3600, "ended_ts": end})
        (run / "sessions" / "20261204-113000-1-001.jsonl").write_text(
            init("own") + msg("m1", usage(1, 0, 100, 1)) + result(0.1, usage(1, 0, 100, 5)))
        (run / "sessions" / "20261204-130000-2-001.jsonl").write_text(
            init("later") + msg("m2", usage(1, 0, 900, 1)) + result(0.9, usage(1, 0, 900, 5)))
        u = jobtokens.measure(j)
        self.assertEqual((u["sessions"], u["cache_read"]), (1, 100))
        self.assertAlmostEqual(u["usd"], 0.1)

    def test_usage_sessions_truncated_line_read_once(self):
        # a last line without its newline is read now; once complete it is not counted twice; junk lines skipped
        line = msg("m1", usage(1, 0, 100, 3))
        j = self.job(init("s4") + "{not json\n" + line[:20])
        self.assertIsNone(jobtokens.measure(j))
        with open(j.p("stream.jsonl"), "a") as f:
            f.write(line[20:-1])                        # the whole line, still without its newline
        self.assertEqual(jobtokens.measure(j)["cache_read"], 100)
        with open(j.p("stream.jsonl"), "a") as f:
            f.write("\n" + msg("m2", usage(1, 0, 50, 3)))
        u = jobtokens.measure(j)
        self.assertEqual((u["cache_read"], u["input"]), (150, 2))
        Path(j.p("stream.jsonl")).write_text(init("s4") + msg("m9", usage(7, 0, 0, 0)) + " " * 200 + "\n")
        self.assertEqual(jobtokens.measure(j)["input"], 7)          # rewritten in place, longer: read anew

    # --- P2: stopped, lost, failed jobs --------------------------------------------------------------------------
    def test_usage_stopped_job_priced_from_transcript(self):
        # stopped mid-turn: no result after its last messages; the transcript's final counts are priced
        j = self.job(init("s5") + msg("m1", usage(10, 1000, 0, 1)) + result(0.00904, usage(10, 1000, 0, 50),
                                                                            mu=(10, 1000, 0, 50))
                     + msg("m2", usage(5, 2000, 1000, 1)), status="stopped")
        self.transcript("s5", [msg("m1", usage(10, 1000, 0, 50, w1h=1000), ts=T0 + 1),
                               msg("m2", usage(5, 2000, 1000, 700, w1h=2000), ts=T0 + 2)])
        u = jobtokens.stored(j)["usage"]
        want = (10 * 4 + 50 * 20 + 1000 * 8 + 5 * 4 + 700 * 20 + 1000 * 0.2 + 2000 * 8) / 1e6
        self.assertAlmostEqual(u["usd"], want)
        self.assertEqual(tot(u), (15, 3000, 1000, 750))
        self.assertNotIn("usd_note", u)

    def test_usage_stopped_job_without_transcript_priced_from_stream(self):
        # no transcript: the last result plus the messages after it, priced; no result at all: the messages, priced
        j = self.job(init("s6") + msg("m1", usage(10, 1000, 0, 1)) + result(0.25, usage(10, 1000, 0, 50),
                                                                             mu=(10, 1000, 0, 50))
                     + msg("m2", usage(5, 2000, 1000, 30)), status="stopped")
        u = jobtokens.measure(j)
        self.assertEqual(tot(u), (15, 3000, 1000, 80))
        self.assertAlmostEqual(u["usd"], 0.25 + (5 * 4 + 2000 * 5 + 1000 * 0.2 + 30 * 20) / 1e6)
        k = self.job(init("s7") + msg("m1", usage(10, 1000, 0, 5)), status="failed")
        self.assertAlmostEqual(jobtokens.measure(k)["usd"], (10 * 4 + 1000 * 5 + 5 * 20) / 1e6)

    def test_usage_stopped_lost_and_empty_jobs(self):
        # a lost job (no result.json) is measured; a job with no session: no usage, and the reason why
        lost = self.job(init("s8") + msg("m1", usage(1, 0, 1000, 2)), status="running", runner_pid=2 ** 22 + 7)
        u = jobtokens.of_job(lost, "lost")                # no result.json: measured from its files
        self.assertAlmostEqual(u["usd"], (4 + 1000 * 0.2 + 2 * 20) / 1e6)
        empty = jobs.new_job("e", "claude", cwd=str(self.project))
        out = jobtokens.stored(empty)
        self.assertNotIn("usage", out)
        self.assertIn("no session file", out["usage_note"])
        odd = self.job(init("s9") + msg("m1", usage(1, 0, 1000, 2), model="claude-unknown-9"), status="stopped")
        u = jobtokens.measure(odd)
        self.assertIsNone(u["usd"])
        self.assertIn("claude-unknown-9", u["usd_note"])

    def test_usage_stopped_unpriced_model_keeps_reported_cost(self):
        # transcripts whose model has no price: the session's own reported cost counts, and the note says why
        j = self.job(init("s11") + msg("m1", usage(1, 0, 1000, 2), model="claude-unknown-9")
                     + result(0.42, usage(1, 0, 1000, 2)), status="stopped")
        self.transcript("s11", [msg("m1", usage(1, 0, 1000, 9), model="claude-unknown-9", ts=T0 + 1)])
        u = jobtokens.measure(j)
        self.assertAlmostEqual(u["usd"], 0.42)
        self.assertEqual(u["output"], 9)
        self.assertIn("claude-unknown-9", u["usd_note"])

    # --- P3: cache writes by TTL ---------------------------------------------------------------------------------
    def test_usage_ttl_prices_by_recorded_ttl(self):
        m = [0, OPUS, (0, 1000000, 0, 0), 1000000, None, True, None]
        self.assertAlmostEqual(jobscan.price(m), 8.0)                 # 1 hour: 2x input
        m[3] = 0
        self.assertAlmostEqual(jobscan.price(m), 5.0)                 # 5 minutes: 1.25x input
        m[3] = 400000
        self.assertAlmostEqual(jobscan.price(m), 0.4 * 8 + 0.6 * 5)
        m[4] = "fast"
        self.assertAlmostEqual(jobscan.price(m), 2 * (0.4 * 8 + 0.6 * 5))
        self.assertAlmostEqual(jobscan.price([0, "claude-sonnet-5-5[1m]", (0, 1000000, 0, 0), 1000000, None, 1, 0]),
                               4.0)
        self.assertIsNone(jobscan.price([0, "claude-unknown", (1, 0, 0, 0), 0, None, True, None]))

    def test_usage_ttl_in_a_stopped_jobs_usd(self):
        # the same tokens: 1-hour writes cost more than 5-minute ones in a job's usd
        a = self.job(init("t1") + msg("m1", usage(0, 1000000, 0, 0, w1h=1000000)), status="stopped")
        b = self.job(init("t2") + msg("m1", usage(0, 1000000, 0, 0, w1h=0)), status="stopped")
        self.assertAlmostEqual(jobtokens.measure(a)["usd"], 8.0)
        self.assertAlmostEqual(jobtokens.measure(b)["usd"], 5.0)

    def test_usage_sessions_task_sum_and_show(self):
        # consumers: a task sums its jobs; the stored usage prints in `task show`'s line
        j = self.job(init("s10") + msg("m1", usage(1, 0, 1000, 2)) + result(0.5, usage(1, 0, 1000, 2)))
        j.update(status="done", ended_ts=T0 + 10)
        jobs.write_json(j.p("result.json"), {"status": "done", **jobtokens.stored(j)})
        t = tasks.new_task("usage task")
        t.update(jobs=[j.id])
        u = jobtokens.of_task(tasks.Task(t.dir))
        self.assertEqual(u["cache_read"], 1000)
        self.assertIn("$0.50", jobtokens.line(u))

    # --- round 2: resumed sessions, Haiku, lost jobs ------------------------------------------------------------
    def test_usage_resumed_session_stopped_later_job_cost_added(self):
        # job 1 ends with a result; job 2 resumes the session and is stopped: the task pays both jobs' turns
        self.transcript("r1", [msg("m1", usage(1000, 0, 0, 1000), ts=T0 + 10),
                               msg("m2", usage(1000, 0, 0, 1000), ts=T0 + 5000)])
        one = (1000 * 4 + 1000 * 20) / 1e6
        a = self.job(init("r1") + msg("m1", usage(1000, 0, 0, 1000)) + result(one, usage(1000, 0, 0, 1000)),
                     ended_ts=T0 + 100)
        b = self.job(init("r1") + msg("m2", usage(1000, 0, 0, 1)), status="stopped")
        b.update(started_ts=T0 + 4000, ended_ts=T0 + 6000)
        s = jobtokens.add(jobtokens.measure(a), jobtokens.measure(b))
        self.assertAlmostEqual(s["usd"], 2 * one)
        self.assertEqual((s["sessions"], s["total"]), (1, 4000))
        # job 2 with its result: Claude Code's running total covers both jobs; still counted once
        c = self.job(init("r1") + msg("m2", usage(1000, 0, 0, 1)) + result(2 * one, usage(1000, 0, 0, 1000)))
        c.update(started_ts=T0 + 4000, ended_ts=T0 + 6000)
        self.assertAlmostEqual(jobtokens.add(jobtokens.measure(a), jobtokens.measure(c))["usd"], 2 * one)
        # a stored usage from before `usd_own_by_session`: the largest running total, as before
        old = {k: v for k, v in jobtokens.measure(b).items() if k != "usd_own_by_session"}
        self.assertAlmostEqual(jobtokens.add(jobtokens.clean(old), jobtokens.clean(old))["usd"], one)

    def test_usage_resume_right_after_the_last_message_counts_only_its_own(self):
        # measured on a real session (25 Dec 2026): resumed 1 s after its last message, the second job had counted all three
        self.transcript("r2", [msg("m1", usage(2, 20636, 11901, 92), ts=T0 + 2), msg("m2", usage(2, 150, 32537, 144), ts=T0 + 4),
                               msg("m3", usage(2, 204, 32687, 5), ts=T0 + 7)])
        a = self.job(init("r2") + msg("m1", usage(2, 20636, 11901, 1)) + msg("m2", usage(2, 150, 32537, 1)), ended_ts=T0 + 4.5)
        b = self.job(init("r2") + msg("m3", usage(2, 204, 32687, 1)))
        b.update(started_ts=T0 + 5, ended_ts=T0 + 8)
        ua, ub = jobtokens.measure(a), jobtokens.measure(b)
        self.assertEqual((ua["total"], ub["total"]), (32631 + 32833, 32898))
        self.assertEqual(jobtokens.add(ua, ub)["total"], 98362)

    def test_usage_sessions_fallback_resumed_session_counted_once(self):
        # no transcripts: `modelUsage` / `total_cost_usd` are running totals that `--resume` restores (measured on
        # real resumed sessions); the resuming job counts only what it added
        a = self.job(init("q1") + msg("m1", usage(1, 0, 100, 1))
                     + result(0.5, usage(1, 0, 100, 9), mu=(1, 0, 100, 9)), ended_ts=T0 + 100)
        b = self.job(init("q1") + msg("m2", usage(1, 0, 300, 1))
                     + result(0.8, usage(1, 0, 300, 20), mu=(2, 0, 400, 29)), resume=True, parent=a.id)
        b.update(started_ts=T0 + 4000, ended_ts=T0 + 6000)
        ua, ub = jobtokens.measure(a), jobtokens.measure(b)
        self.assertEqual(tot(ub), (1, 0, 300, 20))
        s = jobtokens.add(ua, ub)
        self.assertEqual(tot(s), (2, 0, 400, 29))
        self.assertAlmostEqual(s["usd"], 0.8)
        # results without `modelUsage` (an older Claude Code): the cost is still a running total
        a2 = self.job(init("q3") + msg("m1", usage(1, 0, 100, 1)) + result(0.5, usage(1, 0, 100, 9)), ended_ts=T0 + 9)
        b2 = self.job(init("q3") + msg("m2", usage(1, 0, 300, 1)) + result(0.8, usage(1, 0, 300, 20)), resume=True,
                      parent=a2.id, ended_ts=T0 + 6000)
        self.assertAlmostEqual(jobtokens.add(jobtokens.measure(a2), jobtokens.measure(b2))["usd"], 0.8)
        # a beacon run: the session's earlier file (before the job) is the base; a rotation inside the job counts once
        run = self.tmp / "runq"
        (run / "sessions").mkdir(parents=True)
        (run / "sessions" / "20261204-100000-1-001.jsonl").write_text(
            init("q2") + msg("n1", usage(1, 0, 100, 1)) + result(0.5, usage(), mu=(1, 0, 100, 9)))
        j = jobs.new_job("b", "beacon", cwd=str(self.project), beacon_run=str(run))
        j.update(**{jobtokens.BEFORE_KEY: jobtokens.session_names(str(run)), "started_ts": T0})
        (run / "sessions" / "20261204-110000-2-001.jsonl").write_text(
            init("q2") + msg("n2", usage(1, 0, 200, 1)) + result(0.7, usage(), mu=(2, 0, 300, 19)))
        (run / "sessions" / "20261204-113000-2-002.jsonl").write_text(
            init("q2") + msg("n3", usage(1, 0, 300, 1)) + result(0.9, usage(), mu=(3, 0, 600, 29)))
        u = jobtokens.measure(j)
        self.assertEqual(tot(u), (2, 0, 500, 20))
        self.assertAlmostEqual(u["usd_own_by_session"]["sid:q2"], 0.4)

    def test_usage_sessions_fallback_resume_chain_stopped_parent(self):
        # A -> B (stopped, no result) -> C, no transcripts: C's running total includes A's; the base comes from the
        # whole resume chain, not only the direct parent (review t1210-021338 F1)
        a = self.job(init("q1") + msg("m1", usage(1, 0, 100, 1))
                     + result(0.5, usage(1, 0, 100, 9), mu=(1, 0, 100, 9)), ended_ts=T0 + 100, session_id="q1")
        b = self.job(init("q1") + msg("m2", usage(1, 0, 300, 1)), resume=True, parent=a.id, session_id="q1",
                     status="stopped")
        b.update(started_ts=T0 + 1000, ended_ts=T0 + 2000)
        c = self.job(init("q1") + msg("m3", usage(1, 0, 300, 1))
                     + result(0.9, usage(1, 0, 300, 20), mu=(3, 0, 700, 30)), resume=True, parent=b.id, session_id="q1")
        c.update(started_ts=T0 + 3000, ended_ts=T0 + 4000)
        uc = jobtokens.measure(c)
        self.assertEqual(tot(uc), (2, 0, 600, 21))
        self.assertAlmostEqual(uc["usd_own_by_session"]["sid:q1"], 0.4)
        s = jobtokens.add(jobtokens.add(jobtokens.measure(a), jobtokens.measure(b)), uc)
        self.assertLessEqual(s["cache_read"], 1000)
        self.assertLess(s["usd"], 0.901)
        # a parent loop in meta.json (corrupt) ends the walk
        a.update(resume=True, parent=c.id)
        self.assertIsNotNone(jobtokens.measure(c))

    def test_usage_stopped_job_haiku_subagent_priced(self):
        # a stopped job (no result) whose subagent ran on Haiku 5.5: priced, at its long-prompt rate above 100K
        self.transcript("h1", [msg("m1", usage(1000, 0, 0, 1000), ts=T0 + 10)],
                        subagents=[[msg("a1", usage(100000, 0, 0, 10000), model="claude-haiku-5-5", ts=T0 + 20),
                                    msg("a2", usage(1000, 0, 200000, 1000), model="claude-haiku-5-5", ts=T0 + 30)]])
        j = self.job(init("h1") + msg("m1", usage(1000, 0, 0, 1)), ended_ts=T0 + 100, status="stopped")
        u = jobtokens.measure(j)
        want = (1000 * 4 + 1000 * 20 + 100000 * 0.1 + 10000 * 0.5 + 5 * (1000 * 0.1 + 200000 * 0.01 + 1000 * 0.5)) / 1e6
        self.assertAlmostEqual(u["usd"], want)
        self.assertNotIn("usd_note", u)

    def test_usage_price_table_matches_the_official_list(self):
        # P10: the rows agent-usage-coach's prices.py took from the official pricing page (2026-12-03), (in, out, read,
        # write 5 min, write 1 h); Fable / Mythos 5.1 cache read 0.25, not 0.1x input
        for m in ("claude-fable-5-1", "claude-mythos-5-1"):
            self.assertEqual(jobscan.PRICES[m], (10.0, 50.0, 0.25, 12.5, 20.0))
        self.assertEqual(jobscan.PRICES["claude-opus-4-1"], (15.0, 75.0, 1.50, 18.75, 30.0))
        self.assertEqual(jobscan.PRICES["claude-sonnet-4-5"], (3.0, 15.0, 0.30, 3.75, 6.0))
        rec = [0, "claude-fable-5-1-20261001", (0, 0, 1000000, 0), 0, None, True, None]
        self.assertAlmostEqual(jobscan.price(rec), 0.25)

    def test_usage_lost_job_excludes_next_jobs_sessions(self):
        # a lost beacon job (no ended_ts): the next job on its run found its files at its start; later ones are not its
        run = self.tmp / "run3"
        (run / "sessions").mkdir(parents=True)
        lost = jobs.new_job("b", "beacon", cwd=str(self.project), beacon_run=str(run))
        lost.update(**{jobtokens.BEFORE_KEY: [], "started_ts": T0, "status": "running", "runner_pid": 2 ** 22 + 7})
        (run / "sessions" / "20261204-113000-1-001.jsonl").write_text(init("own") + msg("m1", usage(1, 0, 100, 1)))
        nxt = jobs.new_job("b", "beacon", cwd=str(self.project), beacon_run=str(run))
        nxt.update(**{jobtokens.BEFORE_KEY: jobtokens.session_names(str(run)), "started_ts": T0 + 7200})
        (run / "sessions" / "20261204-133000-2-001.jsonl").write_text(
            init("later") + msg("m2", usage(1, 0, 900, 1)) + result(0.9, usage(1, 0, 900, 5)))
        ul, un = jobtokens.of_job(lost, "lost"), jobtokens.measure(nxt)
        self.assertEqual((ul["sessions"], ul["cache_read"]), (1, 100))
        self.assertEqual(jobtokens.add(ul, un)["cache_read"], 1000)
        # a lost claude job: the transcript window ends where the job resuming its session started
        self.transcript("c1", [msg("k1", usage(1, 0, 10, 1), ts=T0 + 10), msg("k2", usage(1, 0, 20, 1), ts=T0 + 5000)])
        a = self.job(init("c1") + msg("k1", usage(1, 0, 10, 1)), session_id="c1")
        b = self.job(init("c1") + msg("k2", usage(1, 0, 20, 1)), session_id="c1", resume=True, parent=a.id)
        b.update(started_ts=T0 + 4000, ended_ts=T0 + 6000)
        self.assertEqual(jobtokens.measure(a)["cache_read"], 10)

    def test_board_session_counts_every_turn_and_subagent(self):
        """The board's session counters (webusage): the result's `modelUsage`, not its last-turn `usage`."""
        from ccbridge import webusage
        mu = (300, 4000, 50000, 900)
        f = self.tmp / "20261209-230059-1-001.jsonl"
        f.write_text(init("s1") + msg("m1", usage(100, 1000, 20000, 1), ts=T0) + msg("m2", usage(100, 2000, 0, 1), sub=True,
                     ts=T0 + 5) + msg("m3", usage(100, 1000, 30000, 1), ts=T0 + 9) + result(1.5, usage(1, 10, 100, 5), mu))
        s = webusage.session(str(f), {})
        self.assertEqual(s.counters(), mu)
        c, usd = s.series.window(T0 - 1)
        self.assertEqual(c, mu)                       # a window holding the whole session: all of it
        self.assertAlmostEqual(usd, 1.5, places=3)
        self.assertEqual(s.series.window(T0 + 1)[0][:3], (200, 3000, 30000))   # m2 + m3: their share
        g = self.tmp / "20261209-230059-1-002.jsonl"       # killed: no result, every message (subagents') once
        g.write_text(init("s2") + msg("m1", usage(1, 2, 3, 4), ts=T0) + msg("m2", usage(5, 6, 7, 8), sub=True, ts=T0)
                     + msg("m2", usage(5, 6, 7, 9), sub=True, ts=T0))
        self.assertEqual(webusage.session(str(g), {}).counters(), (6, 8, 10, 13))

    def test_board_run_resumed_session_counted_once(self):
        """A run's later file resuming a session: its result (a running total) less the earlier file's, so the run counts
        the session once; a killed file (no result) is no base, another session is left alone, and a grown file keeps it."""
        from ccbridge import webusage
        d = self.tmp / "runs" / "r1" / "sessions"
        d.mkdir(parents=True)
        (d / "20261209-230000-1-001.jsonl").write_text(msg("a1", usage(100, 1000, 10000, 5), sid="s1", ts=T0)
                                                       + result(1.0, usage(1, 1, 1, 1), (100, 1000, 10000, 50), "s1"))
        (d / "20261209-230100-1-002.jsonl").write_text(msg("k1", usage(7, 7, 7, 7), sid="s9", ts=T0 + 30))   # killed
        later = d / "20261209-230200-1-003.jsonl"
        later.write_text(msg("a2", usage(50, 500, 5000, 5), sid="s1", ts=T0 + 60)
                         + result(1.6, usage(1, 1, 1, 1), (150, 1500, 15000, 80), "s1"))
        (d / "20261209-230300-1-004.jsonl").write_text(msg("b1", usage(10, 20, 30, 5), sid="s2", ts=T0 + 90)
                                                       + result(0.1, usage(1, 1, 1, 1), (10, 20, 30, 40), "s2"))
        (d / "20261209-230400-1-005.jsonl").write_text(msg("k2", usage(1, 1, 1, 1), sid="s9", ts=T0 + 95)
                                                       + result(0.2, usage(1, 1, 1, 1), (2, 2, 2, 2), "s9"))

        def run():
            sess = webusage.run_sessions(str(self.tmp / "runs"), "r1")
            return [s.counters() for s in sess], round(sum(s.series.usd for s in sess), 6)
        got, usd = run()
        self.assertEqual(got, [(100, 1000, 10000, 50), (7, 7, 7, 7), (50, 500, 5000, 30), (10, 20, 30, 40), (2, 2, 2, 2)])
        self.assertEqual(usd, round(1.0 + 0.6 + 0.1 + 0.2, 6))          # not 1.0 + 1.6 + ...: s1 once
        with open(later, "a") as f:                                      # the resumed file grows: still less the first
            f.write(msg("a3", usage(10, 10, 10, 1), sid="s1", ts=T0 + 70)
                    + result(2.0, usage(1, 1, 1, 1), (160, 1510, 15010, 90), "s1"))
        got, usd = run()
        self.assertEqual(got[2], (60, 510, 5010, 40))
        self.assertEqual(usd, round(1.0 + 1.0 + 0.1 + 0.2, 6))


if __name__ == "__main__":
    unittest.main()
