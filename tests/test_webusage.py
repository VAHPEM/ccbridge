"""webusage: session / run / repo token usage, the per-file cache and the cache / burn alerts."""
import datetime
import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from ccbridge import config, webusage

REAL_THRESHOLDS = webusage._thresholds
TH = {k: float(v) for k, v in config.DEFAULTS.items() if k.startswith("usage_")}


def name_at(ts, n=1):
    return datetime.datetime.fromtimestamp(ts).strftime("%Y%m%d-%H%M%S") + f"-1{n:04d}-001.jsonl"


def usage(i=0, w=0, r=0, o=0):
    return {"input_tokens": i, "cache_creation_input_tokens": w, "cache_read_input_tokens": r, "output_tokens": o}


def asst(mid, **u):
    return {"type": "assistant", "message": {"id": mid, "role": "assistant", "usage": usage(**u)}}


def result(usd=0.5, **u):
    return {"type": "result", "subtype": "success", "usage": usage(**u), "total_cost_usd": usd}


def tok(i=0, w=0, r=0, o=0, usd=0.0, sessions=1):
    return {"input": i, "cache_write": w, "cache_read": r, "output": o, "total": i + w + r + o, "usd": usd,
            "sessions": sessions}


class UsageBase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ccbridge-usage-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.addCleanup(webusage._cache.clear)
        self.now = time.time()
        env = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": os.path.join(self.root, "home"),   # no real panes
                                           "CLAUDE_CONFIG_DIR": os.path.join(self.root, "claude")})
        env.start()
        self.addCleanup(env.stop)
        p = mock.patch.object(webusage, "_thresholds", lambda: dict(TH))
        p.start()
        self.addCleanup(p.stop)

    def write(self, rid, events, ts=None, n=1, raw=b""):
        d = Path(self.root, rid, "sessions")
        d.mkdir(parents=True, exist_ok=True)
        f = d / name_at(self.now - 3600 if ts is None else ts, n)
        f.write_bytes(b"".join(json.dumps(e).encode() + b"\n" for e in events) + raw)
        return f


class TestSession(UsageBase):
    def test_result_usage_wins(self):
        f = self.write("r1", [asst("m1", i=1, w=2, r=3, o=4), result(usd=0.25, i=10, w=20, r=300, o=40)])
        s = webusage.session(str(f))
        self.assertEqual(s.counters(), (10, 20, 300, 40))
        self.assertEqual(s.usd, 0.25)

    def test_killed_session_sums_messages_once_per_id(self):
        f = self.write("r1", [asst("m1", i=1, w=100, r=0, o=1), asst("m1", i=1, w=100, r=0, o=7),
                              asst("m2", i=2, w=10, r=100, o=5)])
        self.assertEqual(webusage.session(str(f)).counters(), (3, 110, 100, 12))

    def test_malformed_lines_skipped(self):
        f = self.write("r1", [asst("m1", i=1, o=1), "not a dict", {"type": "assistant", "message": "x"},
                              {"type": "assistant", "message": {"id": "m9", "usage": {"input_tokens": "lots"}}}],
                       raw=b'{"usage": broken\n\xff\xfe"usage"\n{"type":"result","usage":')
        self.assertEqual(webusage.session(str(f)).counters(), (1, 0, 0, 1))

    def test_time_from_file_name_not_mtime(self):
        ts = self.now - 5 * 86400
        f = self.write("r1", [result(i=1)], ts=ts)
        os.utime(f, (self.now, self.now))
        self.assertAlmostEqual(webusage.session(str(f)).ts, int(ts), delta=1)

    def test_cache_unchanged_file_not_reread_and_growth_read_on(self):
        f = self.write("r1", [asst("m1", i=1, r=10, o=1)])
        s = webusage.session(str(f))
        real_open, opened = open, []

        def counting(p, *a, **k):
            opened.append(str(p))
            return real_open(p, *a, **k)
        with mock.patch("builtins.open", counting):
            self.assertIs(webusage.session(str(f)), s)
        self.assertEqual(opened, [])
        off = s.offset
        with open(f, "ab") as fh:
            fh.write(json.dumps(asst("m2", i=2, r=20, o=2)).encode() + b"\n" + b'{"type":"assist')  # partial line
        s2 = webusage.session(str(f))
        self.assertEqual(s2.counters(), (3, 0, 30, 3))
        self.assertGreater(s2.offset, off)
        with open(f, "ab") as fh:
            fh.write(json.dumps({"x": 1})[1:].encode() + b"\n")       # completes the partial (garbage) line
            fh.write(json.dumps(result(i=9, w=9, r=9, o=9)).encode() + b"\n")
        self.assertEqual(webusage.session(str(f)).counters(), (9, 9, 9, 9))

    def test_last_line_without_newline_counted_once(self):
        f = self.write("r1", [asst("m1", i=1)], raw=json.dumps(result(i=7, o=1)).encode())
        self.assertEqual(webusage.session(str(f)).counters(), (7, 0, 0, 1))
        with open(f, "ab") as fh:
            fh.write(b"\n" + json.dumps(asst("m2", i=5)).encode())
        self.assertEqual(webusage.session(str(f)).counters(), (7, 0, 0, 1))
        g = self.write("r2", [asst("m1", i=1)], raw=json.dumps(asst("m2", i=2)).encode())
        self.assertEqual(webusage.session(str(g)).counters(), (3, 0, 0, 0))
        with open(g, "ab") as fh:
            fh.write(b"\n")
        self.assertEqual(webusage.session(str(g)).counters(), (3, 0, 0, 0))

    def test_cache_truncated_file_reparsed(self):
        f = self.write("r1", [asst("m1", i=100), asst("m2", i=100)])
        webusage.session(str(f))
        f.write_bytes(json.dumps(asst("m3", i=5)).encode() + b"\n")
        self.assertEqual(webusage.session(str(f)).counters(), (5, 0, 0, 0))

    def test_grown_file_rewritten_in_place_is_read_again(self):
        def lines(*events):
            return b"".join(json.dumps(e).encode() + b"\n" for e in events)
        first = lines(asst("m1", i=100), asst("m2", i=1))
        longer = lines(asst("m3", i=5), asst("m4", i=2), asst("m5", i=3))
        cases = [(first, longer, 10),
                 (first[:-1], longer, 10),                            # its last line had no newline yet
                 (lines(asst("m1", i=100))[:-1], longer, 10),         # so no whole line was read before
                 (first, first.replace(b"100", b"200") + lines(asst("m6", i=4)), 205)]     # an early line only
        for n, (old, new, want) in enumerate(cases):
            with self.subTest(n):
                f = self.write(f"r{n}", [], raw=old)
                ino = f.stat().st_ino
                webusage.session(str(f))
                self.assertGreater(len(new), len(old))
                f.write_bytes(new)
                self.assertEqual(f.stat().st_ino, ino)
                self.assertEqual(webusage.session(str(f)).counters()[0], want)

    def test_rewritten_in_place_check_is_bounded_and_keeps_appends(self):
        """Appends in odd pieces are still read on (the same object), also past `CHECK`; then a rewrite shows."""
        with mock.patch.object(webusage, "CHECK", 300):
            data = b"".join(json.dumps(asst(f"m{i}", i=1)).encode() + b"\n" for i in range(40))
            f = self.write("r1", [], raw=data[:50])
            s = webusage.session(str(f))
            for at in range(50, len(data), 77):
                with open(f, "ab") as fh:
                    fh.write(data[at:at + 77])
                self.assertIs(webusage.session(str(f)), s)
                self.assertLessEqual(s.mark[1], 300)
            self.assertEqual(s.counters(), (40, 0, 0, 0))
            f.write_bytes(data.replace(b'"input_tokens": 1', b'"input_tokens": 3') + json.dumps(asst("z", i=2)).encode())
            self.assertEqual(webusage.session(str(f)).counters(), (122, 0, 0, 0))

    def test_compact_format(self):
        cases = {0: "0", 950: "950", 8200: "8.2k", 12_345: "12k", 404_000_000: "404M", 1_400_000_000: "1.4B",
                 9_960: "10k", 999_960: "1.0M", 999.6: "1.0k", 9_960_000_000: "10B", 84_000_000: "84M", 310_000: "310k"}
        for n, want in cases.items():
            self.assertEqual(webusage.compact(n), want, n)


class TestAnnotate(UsageBase):
    def runs(self, *spec):
        return [{"id": rid, "project": proj, "status": st} for rid, proj, st in spec]

    def test_run_and_repo_windows(self):
        now = self.now
        self.write("a1", [result(usd=1.0, i=1, w=2, r=3, o=4)], ts=now - 3600)
        self.write("a1", [result(usd=2.0, i=10, w=20, r=30, o=40)], ts=now - 3 * 86400, n=2)
        self.write("a2", [result(usd=0.5, i=100, w=0, r=0, o=0)], ts=now - 30 * 86400)
        runs = self.runs(("a1", "proj", "done"), ("a2", "proj", "done"), ("b1", "other", "done"))
        repos = [{"project": "proj"}, {"project": "other"}]
        usage = webusage.annotate(self.root, runs, repos, now)
        self.assertEqual(runs[0]["tokens"], tok(11, 22, 33, 44, 3.0, 2))
        self.assertEqual(runs[2]["tokens"], tok(sessions=0))
        self.assertEqual(repos[0]["tokens"], tok(111, 22, 33, 44, 3.5, 3))
        self.assertEqual(repos[0]["tokens_7d"], tok(11, 22, 33, 44, 3.0, 2))
        self.assertEqual(repos[0]["tokens_24h"], tok(1, 2, 3, 4, 1.0, 1))
        self.assertEqual(repos[0]["alerts"], [])
        self.assertEqual(usage["total_7d"]["total"], 110)
        self.assertEqual(usage["by_repo"], [{"project": "proj", "total_7d": 110}, {"project": "other", "total_7d": 0}])

    def test_cache_alert_low_hit(self):
        self.write("a1", [result(i=1_000_000, w=200_000, r=8_800_000, o=10)])
        repos = [{"project": "p"}]
        webusage.annotate(self.root, self.runs(("a1", "p", "done")), repos, self.now)
        (a,) = repos[0]["alerts"]
        self.assertEqual((a["kind"], a["level"], a["value"]), ("cache", "warn", 0.88))
        self.assertEqual(a["text"], "cache hit 88% (7 d), below 90%")

    def test_cache_alert_write_share_and_quiet_cases(self):
        self.write("a1", [result(i=0, w=1_200_000, r=10_000_000, o=0)])         # hit 89%? no: 10/11.2 = 89.3%
        self.write("b1", [result(i=0, w=600_000, r=5_400_000, o=0)])             # hit 90%, writes 10%: quiet
        self.write("c1", [result(i=0, w=1_000_000, r=1_000_000, o=0)])           # under usage_min_tokens: quiet
        self.write("d1", [result(i=0, w=1_100_000, r=9_900_000, o=0)], ts=self.now - 9 * 86400)   # old: quiet
        self.write("e1", [result(i=0, w=550_000, r=4_950_000, o=0)])
        self.write("e1", [result(i=0, w=1_000_000, r=0, o=0)], n=2)              # write share 26%, hit 76%
        repos = [{"project": p} for p in "abcde"]
        webusage.annotate(self.root, self.runs(*((f"{p}1", p, "done") for p in "abcde")), repos, self.now)
        self.assertEqual([a["kind"] for a in repos[0]["alerts"]], ["cache"])
        self.assertEqual(repos[1]["alerts"], [])
        self.assertEqual(repos[2]["alerts"], [])
        self.assertEqual(repos[3]["alerts"], [])
        self.assertIn("cache hit 76%", repos[4]["alerts"][0]["text"])
        th = dict(TH, usage_cache_hit_min=0.5)
        t7 = tok(0, 2_000_000, 8_000_000)
        (a,) = webusage.alerts_of(t7, 0, 0, 0, th)
        self.assertEqual(a["text"], "cache writes 20% of input (7 d), above 10%")

    def test_burn_alert_factor_and_minimum(self):
        now = self.now
        self.write("a1", [result(r=84_000_000)], ts=now - 3600)
        for d in range(1, 8):
            self.write("a1", [result(r=20_000_000)], ts=now - d * 86400 - 3600, n=d + 1)      # 20M a day
        self.write("b1", [result(r=14_000_000)], ts=now - 3600)                                # < usage_burn_min
        self.write("c1", [result(r=60_000_000)], ts=now - 3600)
        for d in range(1, 8):
            self.write("c1", [result(r=200_000_000)], ts=now - d * 86400 - 3600, n=d + 1)      # 25M usual in 3 h: 2.4x, quiet
        self.write("d1", [result(r=60_000_000)], ts=now - 3600)                                # no history
        repos = [{"project": p} for p in "abcd"]
        webusage.annotate(self.root, self.runs(*((f"{p}1", p, "done") for p in "abcd")), repos, now)
        (a,) = repos[0]["alerts"]
        self.assertEqual((a["kind"], a["value"]), ("burn", 84_000_000))
        self.assertEqual(a["text"], "84M tokens in 3 h, 33.6x its usual")
        self.assertEqual(repos[1]["alerts"], [])
        self.assertEqual(repos[2]["alerts"], [])
        self.assertEqual(repos[3]["alerts"][0]["text"], "60M tokens in 3 h, nothing the 7 days before")

    def test_burn_alert_running_job_context(self):
        big = [asst(f"m{i}", i=1, w=10_000 if i == 0 else 0, r=310_000 - 1) for i in range(30)]
        self.write("a1", [asst("old", r=900_000)], ts=self.now - 7200, n=1)          # earlier session: ignored
        self.write("a1", big, ts=self.now - 60, n=2)
        self.write("b1", big, ts=self.now - 60)                                       # same, but not running
        repos = [{"project": "a"}, {"project": "b"}]
        webusage.annotate(self.root, self.runs(("a1", "a", "running"), ("b1", "b", "done")), repos, self.now)
        (a,) = repos[0]["alerts"]
        self.assertEqual((a["kind"], a["value"]), ("burn", 310_000))
        self.assertEqual(a["text"], "job context 310k per turn")
        self.assertEqual(repos[1]["alerts"], [])

    def test_thresholds_from_config(self):
        self.write("a1", [result(i=1_000_000, w=200_000, r=8_800_000)])
        repos = [{"project": "p"}]
        with mock.patch.object(webusage, "_thresholds", lambda: dict(TH, usage_cache_hit_min=0.8)):
            webusage.annotate(self.root, self.runs(("a1", "p", "done")), repos, self.now)
        self.assertEqual(repos[0]["alerts"], [])

    def test_config_usage_keys_validated(self):
        home = Path(self.root, "home")
        home.mkdir(exist_ok=True)
        with mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(home)}):
            (home / "config.json").write_text(json.dumps({"usage_ctx_max": 100_000}))
            self.assertEqual(config.load()["usage_ctx_max"], 100_000.0)
            self.assertEqual(REAL_THRESHOLDS()["usage_ctx_max"], 100_000.0)
            (home / "config.json").write_text(json.dumps({"usage_burn_min": "lots"}))
            with self.assertRaises(SystemExit):
                config.load()

    def test_removed_run_dir_forgotten(self):
        f = self.write("a1", [result(i=1)])
        webusage.annotate(self.root, self.runs(("a1", "p", "done")), [{"project": "p"}], self.now)
        self.assertIn(str(f), webusage._cache)
        shutil.rmtree(Path(self.root, "a1"))
        webusage.annotate(self.root, self.runs(("a1", "p", "done")), [{"project": "p"}], self.now)
        self.assertNotIn(str(f), webusage._cache)


if __name__ == "__main__":
    unittest.main()
