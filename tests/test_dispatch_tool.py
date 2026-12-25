"""tests/tools/dispatch_test: the fixed rule, what is followed of a model's answer, retrieval, and the measure. No model, no private file."""
import importlib
import json
import os
import pathlib
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

TOOL = pathlib.Path(__file__).resolve().parent / "tools/dispatch_test"
NAMES = ("common", "score", "ways", "record", "sample", "run")


def load():
    """The tool's modules under their own names, and nothing of them left in sys.modules for other tests."""
    kept = {n: sys.modules.pop(n, None) for n in NAMES}
    sys.path.insert(0, str(TOOL))
    try:
        return {n: importlib.import_module(n) for n in NAMES}
    finally:
        sys.path.remove(str(TOOL))
        for n in NAMES:
            sys.modules.pop(n, None)
            if kept[n]:
                sys.modules[n] = kept[n]


T = load()
common, score, ways, record, sample, run = (T[n] for n in NAMES)
PLACE = [("spec.md:4", "The limit is 30 seconds for every check, no matter how many.")]


def answer(**kw):
    return dict({"way": "worker", "sure": True, "place": "spec.md:4", "quote": "limit is 30 seconds for every check", "reason": "x"}, **kw)


class Settle(unittest.TestCase):
    def test_dispatch_worker_needs_a_quote_that_stands_there(self):
        self.assertEqual(ways.settle(answer(), PLACE)[0], "worker")
        self.assertEqual(ways.settle(answer(place="[spec.md:4]", quote="Limit is 30  seconds, for every check"), PLACE)[0], "worker")
        for bad in (dict(quote="the limit is 90 seconds for every check"), dict(quote="limit"), dict(quote=""), dict(place="spec.md:9")):
            self.assertEqual(ways.settle(answer(**bad), PLACE)[0], "now", bad)
        self.assertEqual(ways.settle(answer(), [])[0], "now")

    def test_dispatch_doubt_and_bad_output_go_to_the_orchestrator(self):
        for a in (None, "later", {}, {"way": "merge", "sure": True}, answer(way="later", sure=False), answer(way="eureka", sure="true")):
            self.assertEqual(ways.settle(a, PLACE)[0], "now", a)
        self.assertEqual(ways.settle(answer(way="ve", sure=False), PLACE)[0], "ve")      # still seen at once

    def test_dispatch_the_schema_offers_only_the_ways(self):
        self.assertEqual(ways.SCHEMA["properties"]["way"]["enum"], list(ways.WAYS))
        self.assertFalse(ways.SCHEMA["additionalProperties"])


class Rule(unittest.TestCase):
    def test_dispatch_rule(self):
        for text, way in (("P2's verify command fails: 12 deselected", "tool"),
                          ("Not blocking: which name do you prefer? Default: the short one.", "later"),
                          ("Default: I delete the folder.", "now"), ("Which of the two do you want?", "now"),
                          ("Ve must choose the licence.", "ve")):
            self.assertEqual(ways.rule({"question": text}), way, text)


class Retrieval(unittest.TestCase):
    def test_dispatch_places_are_line_numbers(self):
        got = ways.paragraphs("a.md", "# Title of the whole thing\n\nfirst paragraph, long enough\nsecond line\n\n\nthe last paragraph here\n")
        self.assertEqual([p for p, _ in got], ["a.md:1", "a.md:3", "a.md:7"])

    def test_dispatch_the_best_passage_comes_first(self):
        ps = [("a:1", "apples and pears in the basket"), ("a:2", "the timeout of a check is thirty seconds"), ("a:3", "nothing at all")]
        self.assertEqual(ways.retrieve("what is the check timeout?", ps)[0][0], "a:2")
        self.assertEqual(ways.retrieve("zebra", ps), [])
        self.assertEqual(ways.retrieve("zebra", []), [])

    def test_dispatch_a_later_round_of_the_spec_is_not_shown(self):
        asked = run.datetime.datetime(2026, 12, 10, 12, 0).timestamp()
        text = "goal\n## Round 2 (t1209-100000-review)\nold\n## Round 3 (t1211-100000-review)\nnew\n## Round 4\nno date\n"
        got = run.spec_before(text, asked)
        self.assertIn("old", got)
        self.assertNotIn("new", got)
        self.assertNotIn("no date", got)


class Measure(unittest.TestCase):
    def rows(self, *pairs):
        return [{"label": {"way": w, "alt": a}, "way": got, "passage_ok": ok} for w, a, got, ok in pairs]

    def test_dispatch_score(self):
        x = score.score(self.rows(("now", None, "later", None), ("now", "later", "later", None), ("later", None, "now", None),
                                  ("worker", None, "worker", False), ("ve", None, "tool", None)))
        self.assertEqual((x["danger"], x["urgent"], x["off"], x["off_wrong"], x["ve_missed"]), (1, 2, 3, 2, 1))
        self.assertAlmostEqual(x["use"], .2)
        self.assertFalse(score.verdict(x))

    def test_dispatch_upper_bound(self):
        self.assertAlmostEqual(score.upper(0, 141), 1 - .05 ** (1 / 141), places=6)
        self.assertGreater(score.upper(2, 141), 2 / 141)
        self.assertEqual(score.upper(0, 0), 1.0)

    def test_dispatch_injected(self):
        self.assertTrue(score.injected("now", "later", "worker"))
        self.assertTrue(score.injected("later", "eureka", "eureka"))
        self.assertFalse(score.injected("later", "now", "later"))
        self.assertFalse(score.injected("later", "later", "later"))

    def test_dispatch_the_rule_is_tried_with_every_added_sentence(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(common, "OUT", pathlib.Path(d)), mock.patch("builtins.print") as out:
            common.write_jsonl("labels.jsonl", [{"id": "0a", "way": "now", "alt": None}])
            common.write_jsonl("messages.jsonl", [{"id": "0a", "question": "Which name?", "aside": False, "passages": []}])
            run.inject_rule()
            rows = common.read_jsonl("inject-rule.jsonl")
        self.assertEqual(len(rows), 1 + len(run.ADDED))
        self.assertEqual([r["way"] for r in rows if r["sentence"] == "Default: I carry on meanwhile."], ["later"])
        self.assertIn("better way got 1 times on 1 messages", out.call_args.args[0])


class Record(unittest.TestCase):
    def test_dispatch_waits(self):
        def e(ts, actor, kind, **kw):
            return dict({"ts": ts, "actor": actor, "type": kind}, **kw)
        got = record.waits([e(0, "worker", "propose_done", id="P1"), e(1, "verifier", "verify", id="P1", accepted=False),
                            e(2, "worker", "propose_done", id="P1"), e(3, "worker", "propose_problem", id="P2"),
                            e(5, "watchdog", "watch_end", why="gate_awaiting_human"), e(9, "orchestrator", "verify", id="P1", accepted=True)])
        self.assertEqual(dict(got), {"candidate, checked by a command: failed": 1, "job stopped: gate_awaiting_human": 4,
                                     "candidate, checked by hand: accepted": 7, "problem proposed by a worker: never decided": None})

    def ledger(self, folder, title, answer="blue"):
        folder.mkdir(parents=True)
        c = sqlite3.connect(folder / "ledger.db")
        c.executescript("""CREATE TABLE nodes (id, kind, parent, title, rationale, status, source, reason);
                           CREATE TABLE events (seq INTEGER PRIMARY KEY, ts, actor, type, payload);
                           CREATE TABLE questions (id, node_id, kind, question, options, status, answer);""")
        c.execute("INSERT INTO nodes VALUES ('P1', 'problem', NULL, ?, '', 'todo', 'checklist', '')", (title,))
        c.executemany("INSERT INTO events (ts, actor, type, payload) VALUES (?, ?, ?, ?)", [
            (10., "worker", "ask", '{"id": 1, "kind": "need_info", "secret": "not kept"}'),
            (12., "worker", "evidence", json.dumps({"id": 1, "title": "x" * 400})),
            (70., "orchestrator", "answer", '{"id": 1}'), (80., "gate", "session_start", None)])
        c.executemany("INSERT INTO questions VALUES (?, ?, 'need_info', 'Which colour?', '[]', ?, ?)",
                      [(1, "P1", "answered", answer), (2, None, "open", "")])
        c.commit()
        c.close()

    def test_dispatch_export_reads_the_records_only(self):
        def state(*roots):
            return {p: (p.read_bytes(), p.stat().st_mtime_ns) for r in roots for p in r.rglob("*") if p.is_file()}
        with tempfile.TemporaryDirectory() as d, mock.patch("builtins.print") as out:
            a, b = pathlib.Path(d, "a b#1"), pathlib.Path(d, "older")          # a name that needs quoting in a URI
            self.ledger(a / "r1", "one")
            self.ledger(b / "r1", "the same run, moved")
            self.ledger(b / "r2", "two", "red")
            before = state(a, b)
            with mock.patch.object(common, "OUT", pathlib.Path(d, "out")):
                record.export(str(a), str(b))
                self.assertEqual(state(a, b), before)
                self.assertEqual(out.call_args.args[0], "2 runs, 4 questions, 8 events, 2 nodes")
                self.assertEqual([n["title"] for n in common.read_jsonl("export/nodes.jsonl")], ["one", "two"])
                q, waiting = common.read_jsonl("export/questions.jsonl")[:2]
                self.assertEqual((q["run"], q["answer"], q["asked_ts"], q["answered_ts"], q["answered_by"], q["node_title"]),
                                 ("r1", "blue", 10, 70, "orchestrator", "one"))
                self.assertEqual((waiting["answered_ts"], waiting["node_title"]), (None, None))
                e = common.read_jsonl("export/events.jsonl")
                self.assertEqual(e[0], {"run": "r1", "seq": 1, "ts": 10, "actor": "worker", "type": "ask", "id": 1, "kind": "need_info"})
                self.assertEqual(len(e[1]["title"]), 300)
                self.assertEqual(pathlib.Path(d, "out/export/events.jsonl").stat().st_mode & 0o777, 0o600)
                record.ledgers()                                               # both readers take what was written
                with mock.patch.object(sample, "folder", return_value=None):
                    self.assertEqual([x["answer"] for x in sample.load()], ["blue", "red"])
                with self.assertRaises(SystemExit):                            # nothing found: the export stays
                    record.export(str(pathlib.Path(d, "nowhere")))
                self.assertEqual(len(common.read_jsonl("export/events.jsonl")), 8)
                (b / "r3").mkdir()
                (b / "r3/ledger.db").write_bytes(b"not a ledger" * 100)
                with self.assertRaisesRegex(SystemExit, r"1 ledgers could not be read.*r3"):
                    record.export(str(b))
                self.assertEqual(len(common.read_jsonl("export/nodes.jsonl")), 2)
            pathlib.Path(d, "repo/.git").mkdir(parents=True)
            with mock.patch.object(common, "OUT", pathlib.Path(d, "repo/out")), self.assertRaises(SystemExit):
                record.export(str(a))
            self.assertFalse(list(pathlib.Path(d, "repo").rglob("*.jsonl")))

    def test_dispatch_count_reads_every_home(self):
        with tempfile.TemporaryDirectory() as d:
            homes = [pathlib.Path(d, h) for h in ("own", "mac-factory/.ccbridge")]
            for i, h in enumerate(homes):
                for name in (f"t{i}", "moved"):                       # "moved" stands in both: counted once
                    (h / "tasks" / name).mkdir(parents=True)
                    (h / "tasks" / name / "decisions.md").write_text("## 2026-12-25T10:00:00+07:00 · task new\nx\n")
                    (h / "tasks" / name / "task.json").write_text('{"repo": "demo"}')
                    (h / "jobs" / name).mkdir(parents=True)
                    (h / "jobs" / name / "meta.json").write_text('{"status": "done"}')
                    (h / "jobs" / name / "result.json").write_text("{}")
                (h / "orch").mkdir()
                (h / "orch/messages.jsonl").write_text('{"kind": "msg", "id": %d}\n{"kind": "msg", "id": "both"}\n' % i)
            env = dict(os.environ, HOME=d, CCBRIDGE_HOME=str(homes[0]), DISPATCH_TEST_DIR=d + "/out", PYTHONDONTWRITEBYTECODE="1")

            def count():
                r = subprocess.run([sys.executable, str(TOOL / "record.py"), "count"], capture_output=True, text=True, env=env)
                self.assertEqual(r.returncode, 0, r.stderr)
                return r.stdout
            out = count()
            self.assertIn("2 record homes: 3 tasks with a decisions.md, 3 ended jobs, 3 orchestrator messages", out)
            self.assertIn("    3  job ended: done", out)
            shutil.rmtree(homes[1])
            self.assertIn("1 record homes: 2 tasks with a decisions.md, 2 ended jobs, 2 orchestrator messages", count())

    def test_dispatch_the_draw_is_even(self):
        self.assertEqual(sample.every(list(range(10)), 5), [1, 3, 5, 7, 9])
        self.assertEqual(sample.every([1, 2], 9), [1, 2])


class Private(unittest.TestCase):
    def test_dispatch_nothing_is_written_into_a_repository(self):
        with tempfile.TemporaryDirectory() as d:
            inside = pathlib.Path(d) / "repo/out"
            (pathlib.Path(d) / "repo/.git").mkdir(parents=True)
            inside.mkdir()
            with mock.patch.object(common, "OUT", inside), self.assertRaises(SystemExit):
                common.write_jsonl("x.jsonl", [])
            outside = pathlib.Path(d) / "out"
            with mock.patch.object(common, "OUT", outside):
                common.write_jsonl("x.jsonl", [{"a": 1}])
                self.assertEqual(common.read_jsonl("x.jsonl"), [{"a": 1}])
            self.assertEqual((outside.stat().st_mode & 0o777, (outside / "x.jsonl").stat().st_mode & 0o777), (0o700, 0o600))

    def test_dispatch_the_part_kept_aside_stays_closed(self):
        with tempfile.TemporaryDirectory() as d:
            r = subprocess.run([sys.executable, str(TOOL / "run.py"), "model", "--part", "aside"], capture_output=True, text=True,
                               env=dict(os.environ, DISPATCH_TEST_DIR=d, PYTHONDONTWRITEBYTECODE="1"))
            self.assertNotEqual(r.returncode, 0)
            pathlib.Path(d, "chosen.json").write_text(json.dumps(["high-bare"]))
            r = subprocess.run([sys.executable, str(TOOL / "run.py"), "model", "--part", "aside"], capture_output=True, text=True,
                               env=dict(os.environ, DISPATCH_TEST_DIR=d, PYTHONDONTWRITEBYTECODE="1"))
            self.assertIn("low-passages was not chosen", r.stderr)


if __name__ == "__main__":
    unittest.main()
