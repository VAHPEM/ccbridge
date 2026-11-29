"""webusage's windows: the current rate (messages by their own time), the burn alert's short window and the
Terminal tab's panes. Hermetic: temporary HOME / CLAUDE_CONFIG_DIR / CCBRIDGE_HOME."""
import datetime
import json
import os
import sys
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

from ccbridge import config, termctx, webusage
from test_web_board import NODE, app
from test_webapi import WebBase
from test_webusage import REAL_THRESHOLDS, TH, UsageBase, asst, result, usage


def iso(ts):
    """The UTC form Claude Code writes: 2026-01-02T03:04:05.123Z."""
    t = datetime.datetime.fromtimestamp(ts, datetime.timezone.utc)
    return t.strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond // 1000:03d}Z"


def at(ts, mid, **u):
    return dict(asst(mid, **u), timestamp=iso(ts))


class Windows(UsageBase):
    def annotate(self, *projects, now=None, running=False):
        runs = [{"id": f"{p}1", "project": p, "status": "running" if running else "done"} for p in projects]
        repos = [{"project": p} for p in projects]
        top = webusage.annotate(self.root, runs, repos, self.now if now is None else now)
        return {r["project"]: r for r in repos}, top, runs


class TestRate(Windows):
    def test_usage_rate_old_session_spending_now_counts_in_the_last_hour(self):
        now, start = self.now, self.now - 5 * 3600
        self.write("a1", [at(start, "m1", i=1000), at(now - 600, "m2", i=30)], ts=start)
        self.write("b1", [at(start, "m1", i=500), at(start + 60, "m2", i=7)], ts=start)
        repos, top, runs = self.annotate("a", "b")
        self.assertEqual((repos["a"]["tokens_1h"]["total"], repos["a"]["tokens_24h"]["total"]), (30, 1030))
        self.assertEqual((repos["b"]["tokens_1h"]["total"], repos["b"]["tokens_24h"]["total"]), (0, 507))
        self.assertEqual((repos["a"]["tokens_1h"]["sessions"], repos["b"]["tokens_1h"]["sessions"]), (1, 0))
        self.assertEqual((top["total_1h"]["total"], top["total_24h"]["total"], top["total_7d"]["total"]),
                         (30, 1537, 1537))
        self.assertEqual(runs[0]["tokens"]["total"], 1030)

    def test_usage_rate_message_time_not_file_name_for_the_week(self):
        old = self.now - 9 * 86400
        self.write("a1", [at(old, "m1", i=100), at(self.now - 2 * 86400, "m2", i=5)], ts=old)
        repos, _, _ = self.annotate("a")
        self.assertEqual((repos["a"]["tokens_7d"]["total"], repos["a"]["tokens"]["total"]), (5, 105))

    def test_usage_rate_no_timestamp_falls_back_to_the_file_name(self):
        self.write("a1", [asst("m1", i=3), dict(asst("m2", i=4), timestamp="yesterday"),
                          dict(asst("m3", i=5), timestamp=12)], ts=self.now - 600)
        self.write("b1", [asst("m1", i=9)], ts=self.now - 5 * 3600)
        repos, _, _ = self.annotate("a", "b")
        self.assertEqual((repos["a"]["tokens_1h"]["total"], repos["b"]["tokens_1h"]["total"]), (12, 0))

    def test_usage_rate_each_message_id_once_last_event_wins(self):
        self.write("a1", [at(self.now - 7200, "m1", o=1), at(self.now - 60, "m1", o=9)], ts=self.now - 7200)
        repos, _, _ = self.annotate("a")
        self.assertEqual((repos["a"]["tokens_1h"]["total"], repos["a"]["tokens_24h"]["total"]), (9, 9))

    def test_usage_rate_utc_timestamps_against_local_file_names(self):
        old = os.environ.get("TZ")

        def restore():
            os.environ.pop("TZ") if old is None else os.environ.__setitem__("TZ", old)
            time.tzset()
        self.addCleanup(restore)
        for n, zone in enumerate(("Asia/Ho_Chi_Minh", "America/Los_Angeles"), 1):
            os.environ["TZ"] = zone
            time.tzset()
            self.write(f"{n}1", [at(self.now - 60, "m1", i=2), asst("m2", i=1)], ts=self.now - 1800, n=n)
            repos, _, _ = self.annotate(str(n))
            self.assertEqual(repos[str(n)]["tokens_1h"]["total"], 3, zone)

    def test_usage_rate_result_shared_over_time_by_its_messages(self):
        """A finished session keeps its `result` total; the windows split it as its messages spread over time."""
        start = self.now - 5 * 3600
        self.write("a1", [at(start, "m1", i=30, o=9), at(self.now - 60, "m2", i=10, o=1),
                          result(usd=1.0, i=80, w=8, o=200)], ts=start)
        repos, _, runs = self.annotate("a")
        h, d = repos["a"]["tokens_1h"], repos["a"]["tokens_24h"]
        # a quarter of the input; output by input + cache (not the messages' stream-start output, 1 of 10)
        self.assertEqual((h["input"], h["output"]), (20, 50))
        self.assertEqual(h["cache_write"], 2)                                     # no message counter: the same share
        self.assertEqual([d[k] for k in ("input", "cache_write", "output", "total", "usd")], [80, 8, 200, 288, 1.0])
        self.assertEqual(runs[0]["tokens"]["total"], 288)
        self.assertAlmostEqual(h["usd"], h["total"] / 288, places=3)

    def test_usage_rate_result_shared_by_message_count_without_input_or_cache(self):
        start = self.now - 5 * 3600
        self.write("a1", [at(start, "m1", o=1), at(start + 1, "m2", o=1), at(self.now - 60, "m3", o=7),
                          result(i=9, o=300)], ts=start)
        repos, _, _ = self.annotate("a")
        self.assertEqual((repos["a"]["tokens_1h"]["input"], repos["a"]["tokens_1h"]["output"]), (3, 100))
        self.assertEqual(repos["a"]["tokens_24h"]["total"], 309)

    def test_usage_rate_growth_and_rewrite_update_the_windows(self):
        f = self.write("a1", [at(self.now - 7200, "m1", i=10)], ts=self.now - 7200)
        self.assertEqual(self.annotate("a")[0]["a"]["tokens_1h"]["total"], 0)
        with open(f, "ab") as fh:
            fh.write(json.dumps(at(self.now - 5, "m2", i=4)).encode() + b"\n")
        self.assertEqual(self.annotate("a")[0]["a"]["tokens_1h"]["total"], 4)
        new = f.with_name("swap")                                       # replaced by a longer file: another inode
        new.write_bytes(b"".join(json.dumps(at(self.now - 5, f"n{i}", i=1)).encode() + b"\n" for i in range(9)))
        os.replace(new, f)
        self.assertEqual(self.annotate("a")[0]["a"]["tokens"]["total"], 9)


class TestRateApi(WebBase):
    def test_usage_rate_runs_json(self):
        now = time.time()
        self.task("a-run", status="done", repo="/x/alpha")
        d = self.runs / "a-run" / "sessions"
        d.mkdir()
        name = time.strftime("%Y%m%d-%H%M%S", time.localtime(now - 5 * 3600)) + "-00001-001.jsonl"
        (d / name).write_text(json.dumps(at(now - 5 * 3600, "m1", i=100)) + "\n"
                              + json.dumps(at(now - 600, "m2", i=7)) + "\n")
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.tmp / "claude")}):
            doc = self.runs_json()
        al = doc["repos"][0]
        self.assertEqual((al["tokens_1h"]["total"], al["tokens_24h"]["total"], al["tokens_7d"]["total"]), (7, 107, 107))
        self.assertEqual((doc["usage"]["total_1h"]["total"], doc["usage"]["total_24h"]["total"]), (7, 107))


@unittest.skipIf(NODE is None, "node not installed")
class TestRatePage(unittest.TestCase):
    def test_usage_rate_box_shows_the_last_hour(self):
        out = app("""
          const body = JSON.parse(JSON.stringify(H.fixture("runs.json")));
          body.usage.total_1h = {input: 3400000, cache_write: 0, cache_read: 0, output: 0, total: 3400000, usd: 0,
                                 sessions: 1};
          const t = await H.boot({routes: {"/api/runs.json": {status: 200, body}}});
          const head = () => txt(cls(cls(t.$("page"), "usage")[0], "bh")[0]);
          const res = [head()];
          body.usage.total_1h = Object.assign({}, body.usage.total_1h, {input: 0, total: 0});
          await t.timers.fire();
          res.push(head());
          return res;
        """)
        self.assertEqual(out, ["Token usageLast 7 days · 4.0B · last hour 3.4M",
                               "Token usageLast 7 days · 4.0B · last hour 0"])


class TestBurnWindow(Windows):
    def burn(self, now=None, th=None):
        with mock.patch.object(webusage, "_thresholds", lambda: dict(TH, **(th or {}))):
            repos, _, _ = self.annotate("a", now=now)
        return repos["a"], [a for a in repos["a"]["alerts"] if a["kind"] == "burn"]

    def week(self, per_day):
        for d in range(1, 8):
            t = self.now - d * 86400 - 3600
            self.write("a1", [at(t, f"w{d}", r=per_day)], ts=t, n=d + 1)

    def test_usage_burn_window_fires_in_a_burst_silent_three_hours_later(self):
        self.write("a1", [at(self.now - 1800, "m1", r=42_000_000)])
        self.week(41_000_000)                                          # 5.1M usual in 3 h
        repo, (a,) = self.burn()
        self.assertEqual((a["value"], a["text"]), (42_000_000, "42M tokens in 3 h, 8.2x its usual"))
        later, none = self.burn(now=self.now + 3 * 3600)
        self.assertEqual(none, [])
        self.assertEqual(later["tokens_24h"]["total"], repo["tokens_24h"]["total"])

    def test_usage_burn_window_min_and_factor(self):
        self.write("a1", [at(self.now - 60, "m1", r=14_999_999)])
        self.assertEqual(self.burn()[1], [])                                       # under usage_burn_min (15M)
        self.assertEqual(len(self.burn(th={"usage_burn_min": 14_999_999})[1]), 1)
        self.week(41_000_000)
        self.assertEqual(self.burn(th={"usage_burn_min": 1, "usage_burn_factor": 3})[1], [])     # 2.9x
        self.assertEqual(len(self.burn(th={"usage_burn_min": 1, "usage_burn_factor": 2.9})[1]), 1)

    def test_usage_burn_window_baseline_is_the_seven_days_before_the_window(self):
        now = self.now
        self.write("a1", [at(now - 60, "m1", r=20_000_000)])
        self.write("a1", [at(now - 3 * 3600 - 60, "b1", r=560_000_000)], n=2)          # just before: baseline
        self.write("a1", [at(now - 7 * 86400 - 3 * 3600 - 60, "b2", r=10**10)], n=3)   # older: not
        self.assertEqual(self.burn()[1], [])                                         # 10M usual: 2x
        (a,) = self.burn(th={"usage_burn_factor": 2})[1]
        self.assertEqual(a["text"], "20M tokens in 3 h, 2.0x its usual")

    def test_usage_burn_window_config_override_and_validation(self):
        home = Path(self.root, "home")
        home.mkdir()
        self.assertEqual((config.DEFAULTS["usage_burn_hours"], config.DEFAULTS["usage_burn_min"]), (3, 15_000_000))
        self.write("a1", [at(self.now - 5400, "m1", r=20_000_000)])
        with mock.patch.object(webusage, "_thresholds", REAL_THRESHOLDS):
            self.assertEqual(len(self.annotate("a")[0]["a"]["alerts"]), 1)
            (home / "config.json").write_text(json.dumps({"usage_burn_hours": 1}))
            self.assertEqual(self.annotate("a")[0]["a"]["alerts"], [])
            (home / "config.json").write_text(json.dumps({"usage_burn_hours": 2, "usage_burn_min": 100}))
            (a,) = self.annotate("a")[0]["a"]["alerts"]
            self.assertEqual(a["text"], "20M tokens in 2 h, nothing the 7 days before")
        for bad in (0, -3, 169, "nan", "inf", "soon", None):
            (home / "config.json").write_text(json.dumps({"usage_burn_hours": bad}))
            with self.assertRaises(SystemExit, msg=bad):
                config.load()
        (home / "config.json").unlink()
        with self.assertRaises(SystemExit):
            config.save({"usage_burn_hours": 0})
        self.assertFalse((home / "config.json").exists())


class PaneBase(UsageBase):
    def setUp(self):
        super().setUp()
        tmp = Path(self.root)
        self.addCleanup(webusage._panes.clear)
        self.addCleanup(webusage._series.clear)
        env = mock.patch.dict(os.environ, {"HOME": str(tmp / "user"), "CCBRIDGE_HOME": str(tmp / "home"),
                                           "CLAUDE_CONFIG_DIR": str(tmp / "claude")})
        env.start()
        self.addCleanup(env.stop)
        self.repo = os.path.realpath(str(tmp / "alpha"))
        os.makedirs(self.repo)
        self.sessions = {}

    def pane(self, pane, lines, sid=None, repo=None, sub=None):
        repo = repo or self.repo
        sid = sid or str(uuid.uuid4())
        term = Path(os.environ["CCBRIDGE_HOME"], "term")
        term.mkdir(parents=True, exist_ok=True)
        self.sessions[f"{repo}#{pane}"] = sid
        (term / "sessions.json").write_text(json.dumps(self.sessions))
        d = Path(os.environ["CLAUDE_CONFIG_DIR"], "projects", "".join(c if c.isalnum() else "-" for c in repo))
        f = d / sid / "subagents" / f"agent-{sub}.jsonl" if sub else d / f"{sid}.jsonl"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("".join(json.dumps(e) + "\n" for e in lines))
        return sid, f

    def line(self, ago, mid, **u):
        return {"type": "assistant", "timestamp": iso(self.now - ago),
                "message": {"id": mid, "model": "claude-x", "usage": usage(**u)}}

    def annotate(self, runs=None):
        runs = [{"id": "a1", "project": "alpha", "status": "done", "repo": self.repo}] if runs is None else runs
        repos = [{"project": "alpha"}]
        top = webusage.annotate(self.root, runs, repos, self.now)
        return repos[0], top


class TestPanes(PaneBase):
    def test_usage_panes_added_to_totals_and_windows_workers_not_twice(self):
        self.write("a1", [at(self.now - 60, "w1", i=1000)])
        sid, f = self.pane(1, [self.line(60, "p1", i=5, o=1), self.line(60, "p1", i=5, o=2),   # one per block
                               self.line(2 * 86400, "p2", r=100), self.line(30 * 86400, "p3", w=50)])
        self.pane(2, [self.line(7200, "q1", o=20)])
        (f.parent / f"{uuid.uuid4()}.jsonl").write_text(json.dumps(self.line(1, "w1", i=1000)) + "\n")  # a worker's
        repo, top = self.annotate()
        self.assertEqual(repo["panes"]["total"], 7 + 100 + 50 + 20)
        self.assertEqual((repo["panes"]["sessions"], repo["panes"]["usd"], repo["panes_7d"]["total"]), (2, 0.0, 127))
        self.assertEqual(repo["tokens"]["total"], 1000 + 177)
        self.assertEqual((repo["tokens_1h"]["total"], repo["tokens_24h"]["total"], repo["tokens_7d"]["total"]),
                         (1007, 1027, 1127))
        self.assertEqual((top["total_1h"]["total"], top["total_24h"]["total"]), (1007, 1027))

    def test_usage_panes_burn_alert_and_other_repos(self):
        self.pane(1, [self.line(60, "p1", r=20_000_000)])
        self.pane(1, [self.line(60, "z1", r=99)], repo=self.repo + "-elsewhere")        # no run: no repo row
        repo, top = self.annotate()
        self.assertEqual([a["kind"] for a in repo["alerts"]], ["burn"])
        self.assertEqual(top["total_1h"]["total"], 20_000_000)

    def test_usage_panes_subagents_counted_each_id_once(self):
        sid, _ = self.pane(1, [self.line(60, "p1", i=5)])
        self.pane(1, [self.line(60, "s1", i=11), self.line(60, "p1", i=5)], sid=sid, sub="x1")
        repo, _ = self.annotate()
        self.assertEqual((repo["panes"]["total"], repo["panes"]["sessions"]), (16, 1))

    def test_usage_panes_incremental_malformed_shrunk_and_forgotten(self):
        sid, f = self.pane(1, [self.line(60, "p1", i=5)])
        with open(f, "a") as fh:
            fh.write('{"usage": broken\n{"type": "user", "usage": 1}\n{"type":"assist')
        self.assertEqual(self.annotate()[0]["panes"]["total"], 5)
        s = webusage._panes[str(f)]
        real_open, opened = open, []

        def counting(p, *a, **k):
            opened.append(str(p))
            return real_open(p, *a, **k)
        with mock.patch("builtins.open", counting):
            self.annotate()
        self.assertNotIn(str(f), opened)                                    # unchanged: not read again
        off = s.offset
        with open(f, "a") as fh:
            fh.write('ant"}\n' + json.dumps(self.line(30, "p2", i=7)) + "\n")
        self.assertEqual(self.annotate()[0]["panes"]["total"], 12)
        self.assertIs(webusage._panes[str(f)], s)                           # read on, not parsed again
        self.assertGreater(s.offset, off)
        f.write_text(json.dumps(self.line(30, "p3", i=2)) + "\n")           # shrunk: read again
        self.assertEqual(self.annotate()[0]["panes"]["total"], 2)
        Path(os.environ["CCBRIDGE_HOME"], "term", "sessions.json").write_text("{}")
        self.assertEqual(self.annotate()[0]["panes"]["total"], 0)
        self.assertEqual((webusage._panes, webusage._series), ({}, {}))

    def test_usage_panes_first_read_of_a_huge_transcript_starts_at_its_tail(self):
        lines = [self.line(60, f"m{i}", i=1) for i in range(100)]
        self.pane(1, lines)
        size = len(json.dumps(lines[-1])) + 1
        with mock.patch.object(webusage, "PANE_TAIL", size * 10 + 5):
            self.assertEqual(self.annotate()[0]["panes"]["total"], 10)

    def test_usage_panes_broken_launcher_counts_no_panes_and_keeps_the_board(self):
        import ccbridge
        self.write("a1", [at(self.now - 60, "w1", i=3)])
        self.pane(1, [self.line(60, "p1", i=5)])
        with mock.patch.dict(sys.modules, {"ccbridge.termlaunch": None}), mock.patch.dict(ccbridge.__dict__):
            ccbridge.__dict__.pop("termlaunch", None)
            repo, _ = self.annotate()
        self.assertEqual((repo["tokens"]["total"], repo["panes"]["total"]), (3, 0))

    def test_usage_panes_absent_or_broken_state_reads_and_creates_nothing(self):
        self.assertEqual(self.annotate()[0]["panes"]["total"], 0)
        self.assertFalse(Path(os.environ["CCBRIDGE_HOME"]).exists())
        term = Path(os.environ["CCBRIDGE_HOME"], "term")
        term.mkdir(parents=True)
        for body in ("nonsense", "[1]", json.dumps({f"{self.repo}#1": 7, "nokey": str(uuid.uuid4()),
                                                    f"{self.repo}#2": "../../x", f"{self.repo}#3": str(uuid.uuid4())})):
            (term / "sessions.json").write_text(body)
            self.assertEqual(self.annotate()[0]["panes"]["total"], 0, body)
        self.assertIsNone(termctx.session_id(self.repo, 2))


class TestInteractive(PaneBase):
    def transcript(self, entrypoint, lines, name=None, head=()):
        d = Path(os.environ["CLAUDE_CONFIG_DIR"], "projects", "".join(c if c.isalnum() else "-" for c in self.repo))
        d.mkdir(parents=True, exist_ok=True)
        f = d / f"{name or uuid.uuid4()}.jsonl"
        rows = [*head, {"type": "user", "entrypoint": entrypoint}, *lines]
        f.write_text("".join(json.dumps(e) + "\n" for e in rows))
        return f

    def setUp(self):
        super().setUp()
        self.addCleanup(termctx._kinds.clear)

    def test_usage_interactive_cli_counted_without_sessions_json_sdk_cli_not(self):
        self.write("a1", [at(self.now - 60, "w1", i=1000)])
        f = self.transcript("cli", [self.line(60, "c1", i=5)], head=[{"type": "mode"}])
        self.transcript("sdk-cli", [self.line(60, "w1", i=1000), self.line(60, "w2", i=9)])
        self.transcript("claude-vscode", [self.line(60, "v1", i=9)])
        sub = f.with_suffix("") / "subagents" / "agent-1.jsonl"
        sub.parent.mkdir(parents=True)
        sub.write_text(json.dumps(self.line(60, "s1", i=2)) + "\n")
        self.assertFalse(Path(os.environ["CCBRIDGE_HOME"], "term").exists())
        repo, top = self.annotate()
        self.assertEqual((repo["panes"]["total"], repo["panes"]["sessions"]), (7, 1))
        self.assertEqual((repo["tokens"]["total"], top["total_1h"]["total"]), (1007, 1007))

    def test_usage_interactive_second_file_after_clear_and_repeated_history_once(self):
        self.transcript("cli", [self.line(7200, "c1", i=5)], name="a")
        self.assertEqual(self.annotate()[0]["panes"]["total"], 5)
        self.transcript("cli", [self.line(60, "c2", i=7)], name="b")                      # /clear: a second file
        self.assertEqual(self.annotate()[0]["panes"]["total"], 12)
        self.transcript("cli", [self.line(7200, "c1", i=5), self.line(30, "c3", i=1)], name="c")     # a fork
        repo, _ = self.annotate()
        self.assertEqual((repo["panes"]["total"], repo["panes"]["sessions"], repo["tokens_1h"]["total"]), (13, 3, 8))

    def test_usage_fork_dedup_worker_history_in_an_interactive_file_counted_once(self):
        self.write("a1", [at(self.now - 7200, "w1", i=1000)])
        self.transcript("cli", [self.line(7200, "w1", i=1000), self.line(60, "c1", i=1)])      # a fork of the worker
        repo, top = self.annotate()
        self.assertEqual((repo["panes"]["total"], repo["tokens"]["total"], top["total_7d"]["total"]), (1, 1001, 1001))

    def test_usage_fork_dedup_follows_the_run_session_as_it_grows(self):
        f = self.write("a1", [at(self.now - 600, "w1", i=1000)])
        self.transcript("cli", [self.line(600, "w1", i=1000), self.line(60, "w2", i=30)])
        self.assertEqual(self.annotate()[0]["tokens"]["total"], 1030)
        with open(f, "ab") as fh:                                          # the worker's own file now has w2 too
            fh.write(json.dumps(at(self.now - 60, "w2", i=30)).encode() + b"\n")
        repo, _ = self.annotate()
        self.assertEqual((repo["tokens"]["total"], repo["panes"]["total"], repo["panes"]["sessions"]), (1030, 0, 0))

    def test_usage_interactive_pane_id_and_folder_once_sdk_cli_pane_id_skipped(self):
        sid, _ = self.pane(1, [self.line(60, "p1", i=5)])
        self.transcript("cli", [self.line(60, "p1", i=5)], name=sid)
        worker = str(uuid.uuid4())
        self.pane(2, [], sid=worker)
        self.transcript("sdk-cli", [self.line(60, "w9", i=100)], name=worker)
        repo, _ = self.annotate()
        self.assertEqual((repo["panes"]["total"], repo["panes"]["sessions"]), (5, 1))

    def test_usage_interactive_pane_id_without_a_transcript_is_not_searched_everywhere_each_poll(self):
        self.addCleanup(termctx._elsewhere.clear)
        sid = str(uuid.uuid4())
        self.pane(1, [], sid=sid)[1].unlink()
        with mock.patch.object(termctx, "transcript", wraps=termctx.transcript) as search:
            self.annotate()
            self.annotate()
            self.assertEqual(search.call_count, 1)
            other = Path(os.environ["CLAUDE_CONFIG_DIR"], "projects", "-moved", f"{sid}.jsonl")
            other.parent.mkdir(parents=True)
            other.write_text(json.dumps(self.line(60, "m1", i=4)) + "\n")
            with mock.patch.object(termctx, "RESCAN", 0):
                self.assertEqual(self.annotate()[0]["panes"]["total"], 4)
            self.assertEqual(self.annotate()[0]["panes"]["total"], 4)                       # found: remembered
            self.assertEqual(search.call_count, 2)

    def test_usage_interactive_entrypoint_from_first_lines_only_and_found_later(self):
        late = [{"type": "mode"}] * termctx.HEAD_LINES
        self.transcript("cli", [self.line(60, "z1", i=9)], head=late)
        f = self.transcript("cli", [])
        f.write_text('{"type": "mode"}\n{"type": "user", "entry')                         # not written yet
        self.assertEqual(self.annotate()[0]["panes"]["total"], 0)
        with open(f, "a") as fh:
            fh.write('point": "cli"}\n' + json.dumps(self.line(60, "c1", i=3)) + "\n")
        self.assertEqual(self.annotate()[0]["panes"]["total"], 3)
        real_open, opened = open, []

        def counting(p, *a, **k):
            opened.append(str(p))
            return real_open(p, *a, **k)
        with mock.patch("builtins.open", counting):
            self.annotate()
        self.assertEqual([p for p in opened if p.endswith(".jsonl") and "projects" in p], [])  # unchanged: not read
        f.unlink()
        self.assertEqual(self.annotate()[0]["panes"]["total"], 0)
        self.assertNotIn(str(f), termctx._kinds)


@unittest.skipIf(NODE is None, "node not installed")
class TestPanesPage(unittest.TestCase):
    def test_usage_panes_line_in_the_repo_detail(self):
        out = app("""
          const body = JSON.parse(JSON.stringify(H.fixture("runs.json")));
          const n = (total) => ({input: total, cache_write: 0, cache_read: 0, output: 0, total, usd: 0, sessions: 1});
          const cc = body.repos.find((r) => r.project === "ccbridge");
          cc.panes = n(12000000); cc.panes_7d = n(3400000);
          const t = await H.boot({routes: {"/api/runs.json": {status: 200, body}}});
          const open = (k) => cls(t.$("page"), "tokb").find((b) => b.getAttribute("data-k") === k).click();
          const lines = () => cls(t.doc.body, "dpanes").map((e) => txt(e));
          open("tk:repo:ccbridge");
          const first = lines();
          cls(t.doc.body, "dclose")[0].click();
          open("tk:repo:mast");
          return [first, lines()];
        """)
        self.assertEqual(out, [["Interactive (Terminal panes and other Claude Code sessions in this repo): 12M · 3.4M in the last 7 days"],
                               []])


if __name__ == "__main__":
    unittest.main()


class TestRegistryRepos(PaneBase):
    """A repo the Terminal tab knows, with interactive usage and no runs."""

    def setUp(self):
        super().setUp()
        self.addCleanup(termctx._kinds.clear)
        self.other = os.path.realpath(os.path.join(self.root, "scratch"))
        os.makedirs(self.other)

    def register(self, *paths):
        term = Path(os.environ["CCBRIDGE_HOME"], "term")
        term.mkdir(parents=True, exist_ok=True)
        rows = [{"name": os.path.basename(p), "path": p} for p in paths]
        (term / "repos.json").write_text(json.dumps({"repos": rows}))

    def chat(self, repo, ago=60, kind="cli", **u):
        d = Path(os.environ["CLAUDE_CONFIG_DIR"], "projects", "".join(c if c.isalnum() else "-" for c in repo))
        d.mkdir(parents=True, exist_ok=True)
        rows = [{"type": "user", "entrypoint": kind}, self.line(ago, str(uuid.uuid4()), **u)]
        (d / f"{uuid.uuid4()}.jsonl").write_text("".join(json.dumps(e) + "\n" for e in rows))

    def test_usage_registry_repos_without_runs_listed_apart_and_in_the_totals(self):
        self.register(self.other)
        self.chat(self.other, i=5)
        self.chat(self.other, ago=7200, i=40_000_000)
        runs = [{"id": "a1", "project": "alpha", "status": "done", "repo": self.repo}]
        repo, top = self.annotate(runs)
        (o,) = top["other_repos"]
        self.assertEqual((o["project"], o["repo"], o["runs"]), ("scratch", self.other, 0))
        self.assertEqual((o["tokens_1h"]["total"], o["tokens_24h"]["total"], o["tokens_7d"]["total"],
                          o["panes"]["total"]), (5, 40_000_005, 40_000_005, 40_000_005))
        self.assertEqual([a["kind"] for a in o["alerts"]], ["cache", "burn"])     # judged like any repo
        self.assertEqual((top["total_7d"]["total"], top["total_1h"]["total"]), (40_000_005, 5))
        self.assertEqual(top["by_repo"], [{"project": "alpha", "total_7d": 0},
                                          {"project": "scratch", "total_7d": 40_000_005}])
        self.assertEqual(repo["tokens"]["total"], 0)

    def test_usage_registry_repos_pane_conversation_counts_without_the_registry(self):
        self.pane(1, [self.line(60, "p1", i=5)], repo=self.other)
        repo, top = self.annotate([])
        self.assertEqual([(o["project"], o["panes"]["total"]) for o in top["other_repos"]], [("scratch", 5)])

    def test_usage_registry_repos_without_interactive_usage_or_folder_not_listed(self):
        gone = os.path.join(self.root, "gone")
        self.register(self.other, gone)
        self.chat(gone, i=5)
        self.chat(self.other, kind="sdk-cli", i=5)
        self.assertEqual(self.annotate([])[1]["other_repos"], [])
        for body in ("nonsense", "[1]", '{"repos": 3}', '{"repos": [1, {"path": 7}, {"path": "rel"}]}'):
            Path(os.environ["CCBRIDGE_HOME"], "term", "repos.json").write_text(body)
            self.assertEqual(self.annotate([])[1]["other_repos"], [], body)

    def test_usage_registry_repos_named_like_a_run_repo_adds_to_it(self):
        twin = os.path.join(self.other, "alpha")
        os.makedirs(twin)
        self.register(twin, self.repo)
        self.chat(twin, i=5)
        self.chat(self.repo, i=2)
        repo, top = self.annotate()
        self.assertEqual((repo["tokens"]["total"], top["other_repos"]), (7, []))


@unittest.skipIf(NODE is None, "node not installed")
class TestRegistryReposPage(unittest.TestCase):
    def test_usage_registry_repos_in_the_box_and_the_dialog(self):
        out = app("""
          const body = JSON.parse(JSON.stringify(H.fixture("runs.json")));
          const n = (total) => ({input: total, cache_write: 0, cache_read: 0, output: 0, total, usd: 0, sessions: 1});
          body.usage.other_repos = [{project: "scratch-repo", repo: "/x/scratch-repo", runs: 0, tokens: n(9e11),
            tokens_7d: n(9e11), tokens_24h: n(5000), tokens_1h: n(77), panes: n(9e11), panes_7d: n(9e11),
            alerts: [{kind: "burn", level: "warn", value: 1, text: "20M tokens in 3 h"}]}, {project: "../x"}];
          const t = await H.boot({routes: {"/api/runs.json": {status: 200, body}}});
          const box = cls(t.$("page"), "usage")[0];
          const row = cls(box, "urow")[0];
          const res = [txt(cls(row, "un")[0]), txt(cls(box, "ualert").slice(-1)[0]), cls(t.$("page"), "repo").length];
          cls(row, "tokb")[0].click();
          res.push(txt(cls(t.doc.body, "dlg")[0]));
          return res;
        """)
        self.assertEqual(out[0], "scratch-repo")
        self.assertIn("scratch-repo", out[1])
        for part in ("scratch-repo", "Last 7 days", "Last 24 hours", "Last hour",
                     "Interactive (Terminal panes"):
            self.assertIn(part, out[3])
