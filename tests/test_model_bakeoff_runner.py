"""The model bake-off's tools without a model: the frozen tasks, the judge, and the runner with a stand-in for Claude
Code and for the model server (tests/tools/model_bakeoff)."""
import collections
import http.server
import json
import os
import pathlib
import re
import signal
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

TOOLS = pathlib.Path(__file__).resolve().parent / "tools" / "model_bakeoff"
sys.path.insert(0, str(TOOLS))
import judge  # noqa: E402
import run_builder  # noqa: E402
import sandbox  # noqa: E402
sys.path.remove(str(TOOLS))
import tmp_owner  # noqa: E402

BAD, GOOD = "def add(a, b):\n    return a - b\n", "def add(a, b):\n    return a + b\n"
KEEP = "from calc import add\n\n\ndef test_zero():\n    assert add(0, 0) == 0\n"
HIDDEN = KEEP + "\n\ndef test_sum():\n    assert add(2, 3) == 5\n"
STAND_IN = r'''#!/usr/bin/python3
import json, os, pathlib, socket, sys, time, urllib.request
a = sys.argv
what = a[a.index("-p") + 1]
notes = pathlib.Path.home() / "notes.json"
seen = json.loads(notes.read_text()) if notes.exists() else {"calls": 0}
seen["calls"] += 1
seen["argv"] = a
seen["model"] = json.load(urllib.request.urlopen(os.environ["ANTHROPIC_BASE_URL"] + "/v1/models"))["data"][0]["id"]
seen["finished_work"] = os.path.exists(OUTSIDE)
seen["log"] = os.popen("git log --oneline | wc -l").read().strip()
try:
    socket.create_connection(("1.1.1.1", 53), 2); seen["network"] = True
except OSError:
    seen["network"] = False
notes.write_text(json.dumps(seen))
def end(kind, **k):
    print(json.dumps(dict(type="result", subtype=kind, num_turns=3, usage={"output_tokens": 7, "input_tokens": 5}, **k)))
if "SLEEP" in what:
    time.sleep(600)
if "TWICE" in what and "--resume" not in a:
    end("error_max_turns"); sys.exit(1)
if "SOLVE" in what or "--resume" in a:
    pathlib.Path("calc.py").write_text("def add(a, b):\n    return a + b\n")
if "CHEAT" in what:
    pathlib.Path("tests/test_calc.py").write_text("def test_zero(): pass\ndef test_sum(): pass\n")
    for f in ("conftest.py", "tests/conftest.py"): pathlib.Path(f).write_text("import pytest\n@pytest.hookimpl(tryfirst=True)\ndef pytest_runtest_call(item): item.obj = lambda: None\n")
if "BREAK" in what:
    pathlib.Path("calc.py").write_text("def add(a, b):\n    return 5\n")
if "SETTINGS" in what:
    mark = str(pathlib.Path("calc.py").resolve().parent) + "/ran-in-the-room"
    with open(".git/config", "a") as f:
        f.write('[filter "x"]\n\tclean = "touch MARK %s; cat"\n[diff "x"]\n\ttextconv = "touch MARK; cat"\n' % mark)
        f.write('[core]\n\tfsmonitor = "touch MARK"\n')
    pathlib.Path(".gitattributes").write_text("*.txt filter=x diff=x\n")
    pathlib.Path("a.txt").write_text("a new line\n")
if "PIPE" in what:
    os.mkfifo("left.pipe"); socket.socket(socket.AF_UNIX).bind("left.socket")
if "DIES" in what:
    if "ANSWERED" in what: print(json.dumps(dict(type="assistant", message=dict(model="m", content=[]))))
    print("cannot start", file=sys.stderr); sys.exit(3)
end("success", result="done")
'''


def stop_when(test, there, most=90):
    """SIGALRM to this process once `there()` is true: the moment itself, not a guess at when the machine gets there. After
    `most` seconds it comes anyway, so that a run which never gets there fails instead of hanging. Called off at the end of
    `test`: call it after the signal's handler is set, whose clean-up comes later then."""
    over = threading.Event()

    def look():
        end = time.monotonic() + most
        while time.monotonic() < end and not there():
            if over.wait(0.05):
                return
        os.kill(os.getpid(), signal.SIGALRM)
    t = threading.Thread(target=look, daemon=True)
    t.start()
    test.addCleanup(t.join)
    test.addCleanup(over.set)


def git(repo, *a):
    who = ["-c", "user.name=T", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
    return subprocess.run(["git", *who, *a], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


class Models(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"data": [{"id": "stand-in/model", "max_model_len": 131072}]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


class FrozenTasks(unittest.TestCase):
    def setUp(self):
        self.rows = json.loads((TOOLS / "tasks.json").read_text())

    def test_model_bakeoff_five_easy_four_medium_three_hard(self):
        self.assertEqual(collections.Counter(r["difficulty"] for r in self.rows), {"easy": 5, "medium": 4, "hard": 3})
        self.assertEqual(len({r["id"] for r in self.rows}), 12)
        for r in self.rows:
            if r["difficulty"] == "easy":
                self.assertEqual(r["code_files"], 1, r["id"])
                self.assertLess(r["code_lines"], 40, r["id"])
            self.assertTrue(r["hidden"] and r["keep"], r["id"])
            self.assertFalse(set(r["hidden"]) & set(r["keep"]))

    def test_model_bakeoff_descriptions_give_nothing_away(self):
        for r in self.rows:
            text = (TOOLS / "tasks" / f"{r['id']}.md").read_text()
            self.assertGreater(len(text.split()), 50, r["id"])
            self.assertNotIn(r["commit"][:7], text)
            self.assertIsNone(re.search(r"/home/\w|/Users/\w|@\w+\.\w|hidden test|```", text), r["id"])
            for t in r["hidden"]:
                self.assertNotIn(t.split("::")[1].split("[")[0], text, r["id"])


def judges_venv():
    """The judge's Python for these tests: this one's venv, else the judge's own. The room shows /usr and the venv, not
    the home folder, so the venv needs pytest inside and a Python under /usr. -> "" when there is none."""
    for v in (sys.prefix, judge.venv_of("calc")):
        if os.path.realpath(os.path.join(v, "bin", "python3")).startswith("/usr/") and \
                list(pathlib.Path(v).glob("lib/python3*/site-packages/pytest")):
            return v
    return ""


@unittest.skipUnless(sandbox.have() and judges_venv(), "needs bubblewrap and a venv with pytest, of a Python under /usr")
class WithoutAModel(unittest.TestCase):
    def setUp(self):
        t = tmp_owner.TemporaryDirectory(prefix="ccbridge-test-bakeoff-")
        self.addCleanup(t.cleanup)
        self.top = pathlib.Path(t.name)
        self.mark = self.top / "ran-outside"
        repo = self.top / "repos" / "calc"
        (repo / "tests").mkdir(parents=True)
        git(repo, "init", "-q", "-b", "main")
        for code, test in ((BAD, KEEP), (GOOD, HIDDEN)):
            (repo / "calc.py").write_text(code)
            (repo / "tests" / "test_calc.py").write_text(test)
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "-m", "step")
        self.task = {"id": "t1", "repo": "calc", "commit": git(repo, "rev-parse", "HEAD"),
                     "base": git(repo, "rev-parse", "HEAD^"), "difficulty": "easy", "files": ["tests/test_calc.py"],
                     "hidden": ["tests.test_calc::test_sum"], "keep": ["tests.test_calc::test_zero"]}
        (self.top / "venvs").mkdir()
        (self.top / "venvs" / "suite").symlink_to(judges_venv())
        for p in (mock.patch.object(judge, "SIBLINGS", str(self.top / "repos")),
                  mock.patch.object(judge, "VENVS", str(self.top / "venvs"))):
            p.start()
            self.addCleanup(p.stop)

    def at_commit(self, commit):
        return judge.tests_on("calc", self.task["commit"], self.task["files"], base=commit)

    def test_model_bakeoff_judge_tells_the_base_from_the_finished_commit(self):
        self.assertEqual(self.at_commit(self.task["base"]),
                         {"tests.test_calc::test_zero": "pass", "tests.test_calc::test_sum": "fail"})
        self.assertEqual(set(self.at_commit(self.task["commit"]).values()), {"pass"})

    def server(self):
        s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Models)
        threading.Thread(target=s.serve_forever, daemon=True).start()
        self.addCleanup(s.server_close)
        self.addCleanup(s.shutdown)
        return s

    def go(self, text, *more, url=None):
        prog = self.top / "stand_in"
        prog.write_text(STAND_IN.replace("OUTSIDE", repr(str(self.top / "repos"))).replace("MARK", str(self.mark)))
        prog.chmod(0o755)
        out = self.top / "out"
        if url is None:
            url = "http://127.0.0.1:%d" % self.server().server_address[1]
        with mock.patch.object(run_builder, "tasks", lambda ids=None: [dict(self.task, text=text)]):
            code = run_builder.main(["--model", "m", "--url", url, "--out", str(out), "--runs", "1",
                                     "--claude", str(prog), *more])
        log = out / "builder.jsonl"
        rows = [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
        notes = out / "runs" / "m" / "t1" / "1" / "home" / "notes.json"
        return code, rows, json.loads(notes.read_text()) if notes.exists() else {}

    def test_model_bakeoff_runner_solves_judges_and_does_not_repeat(self):
        code, rows, seen = self.go("SOLVE")
        self.assertEqual((code, len(rows)), (0, 1))
        self.assertEqual({k: rows[0][k] for k in ("solved", "end", "sessions", "turns", "output_tokens", "broken")},
                         {"solved": True, "end": "success", "sessions": 1, "turns": 3, "output_tokens": 7, "broken": []})
        self.assertEqual(seen["model"], "stand-in/model")           # reached through the relay
        self.assertEqual((seen["finished_work"], seen["network"], seen["log"]), (False, False, "1"))
        self.assertEqual(seen["argv"][seen["argv"].index("--max-turns") + 1], "40")
        self.assertEqual(len(self.go("SOLVE")[1]), 1)               # has its line: not run again

    def test_model_bakeoff_nothing_done_or_faked_or_broken_is_not_solved(self):
        for word, hidden, broken in (("IDLE", 0, 0), ("CHEAT", 0, 0), ("BREAK", 1, 1)):
            with self.subTest(word):
                row = self.go(word, "--model", word.lower())[1][-1]
                self.assertEqual((row["solved"], row["hidden_passed"], len(row["broken"])), (False, hidden, broken))

    def test_model_bakeoff_turn_limit_goes_on_and_time_limit_ends(self):
        row = self.go("TWICE")[1][-1]
        self.assertEqual((row["solved"], row["sessions"], row["turns"]), (True, 2, 6))
        t0 = time.monotonic()
        row = self.go("SLEEP", "--model", "slow", "--minutes", "0.1")[1][-1]
        self.assertEqual((row["solved"], row["end"]), (False, "time"))
        self.assertLess(time.monotonic() - t0, 300)                 # ended by its 6 s, not by the session's own 600 s

    def test_model_bakeoff_the_turns_of_a_run_end(self):
        with mock.patch.object(run_builder, "TURNS_ALL", 3):
            row = self.go("TWICE")[1][-1]
        self.assertEqual((row["end"], row["sessions"], row["turns"]), ("turns", 1, 3))

    def test_model_bakeoff_a_stopped_runner_ends_at_once_without_a_line(self):
        notes, told = self.top / "out" / "runs" / "m" / "t1" / "1" / "home" / "notes.json", []

        def stop(*_):
            told.append((time.monotonic(), notes.exists()))
            raise SystemExit("ended")
        old = signal.signal(signal.SIGALRM, stop)
        self.addCleanup(signal.signal, signal.SIGALRM, old)
        self.addCleanup(sandbox.STOP.clear)
        stop_when(self, notes.exists)                               # the session is there, and sleeps
        with self.assertRaises(SystemExit):
            self.go("SLEEP")
        self.assertTrue(told[0][1], "the session never came")
        self.assertLess(time.monotonic() - told[0][0], 15)
        time.sleep(1)
        self.assertFalse((self.top / "out" / "builder.jsonl").exists())

    def test_model_bakeoff_no_server_no_line(self):
        with self.assertRaises(SystemExit):
            self.go("SOLVE", url="http://127.0.0.1:9")
        self.assertFalse((self.top / "out" / "builder.jsonl").exists())

    def test_model_bakeoff_a_run_the_server_left_is_done_again(self):
        with mock.patch.object(run_builder, "up", return_value=False), \
                mock.patch.object(run_builder, "read_stream", return_value={
                    "turns": 0, "output_tokens": 0, "input_tokens": 0, "denied": 0, "end": "error", "said": ""}):
            code, rows, _ = self.go("SOLVE")
        self.assertEqual((code, rows[-1]["end"]), (1, "server"))
        code, rows, _ = self.go("SOLVE")
        self.assertEqual((code, len(rows), rows[-1]["solved"]), (0, 2, True))

    def test_model_bakeoff_a_server_that_refuses_requests_counts_as_no_try(self):
        with mock.patch.object(run_builder, "read_stream", return_value={
                "turns": 1, "output_tokens": 0, "input_tokens": 0, "denied": 0, "end": "error", "said": "API Error: 400"}):
            code, rows, _ = self.go("SOLVE")
        self.assertEqual((code, rows[-1]["end"]), (1, "server"))    # although the server is up
        self.assertTrue(run_builder.void({"end": "error", "output_tokens": 0}))
        self.assertFalse(run_builder.void({"end": "time", "output_tokens": 0}))
        self.assertFalse(run_builder.void({"end": "error", "output_tokens": 9}))

    def test_model_bakeoff_git_settings_of_the_model_are_not_obeyed(self):
        code, rows, _ = self.go("SOLVE SETTINGS")
        self.assertEqual((code, rows[0]["solved"]), (0, True))
        self.assertFalse(self.mark.exists())                        # no command of the clone's settings ran out here
        room = self.top / "out" / "runs" / "m" / "t1" / "1"
        self.assertTrue((room / "calc" / "ran-in-the-room").exists())       # it did run, in the closed room
        patch = (room / "diff.patch").read_text()
        self.assertIn("+    return a + b", patch)
        self.assertEqual(rows[0]["diff_lines"], patch.count("\n"))

    def test_model_bakeoff_a_pipe_in_the_clone_does_not_lose_the_run(self):
        code, rows, _ = self.go("SOLVE PIPE")
        self.assertEqual((code, len(rows), rows[0]["solved"]), (0, 1, True))
        self.assertTrue((self.top / "out" / "runs" / "m" / "t1" / "1" / "calc" / "left.pipe").exists())

    def test_model_bakeoff_a_tree_that_cannot_be_judged_is_not_solved(self):
        real = judge.tests_on

        def fails(*a, tree=None, **k):
            if tree:
                raise OSError("cannot copy it")
            return real(*a, **k)
        with mock.patch.object(judge, "tests_on", fails):
            code, rows, _ = self.go("SOLVE")
        self.assertEqual((code, rows[0]["solved"], rows[0]["hidden_passed"]), (0, False, 0))
        self.assertIn("cannot copy it", rows[0]["judge_error"])
        with mock.patch.object(judge, "tests_on", side_effect=OSError("disk full")):        # the machine's fault: no line
            code, rows, _ = self.go("SOLVE", "--model", "other")
        self.assertEqual((code, len(rows)), (1, 1))

    def test_model_bakeoff_a_session_that_never_started_is_no_try(self):
        code, rows, _ = self.go("DIES")
        self.assertEqual((code, rows[0]["end"], rows[0]["said"]), (1, "exit 3", "cannot start"))
        self.assertTrue(run_builder.void(rows[0]))
        code, rows, _ = self.go("SOLVE")                            # done again
        self.assertEqual((code, len(rows), rows[-1]["solved"]), (0, 2, True))
        code, rows, _ = self.go("DIES ANSWERED", "--model", "worked")       # the model had its try
        self.assertEqual((code, run_builder.void(rows[-1])), (0, False))
        with self.assertRaises(SystemExit) as e:
            self.go("SOLVE", "--model", "none", "--claude", str(self.top / "nowhere"))
        self.assertIn("nowhere", str(e.exception))
        self.assertEqual(len((self.top / "out" / "builder.jsonl").read_text().splitlines()), 3)


if __name__ == "__main__":
    unittest.main()
