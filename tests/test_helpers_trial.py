"""The trial tool of the local helpers (tests/tools/helpers_test): what code checks and counts, without a model."""
import http.client
import io
import os
import stat
import sys
import urllib.error

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools", "helpers_test"))

import common  # noqa: E402
import plain  # noqa: E402
import reader  # noqa: E402
import reader_set  # noqa: E402
import steps  # noqa: E402
import watcher  # noqa: E402

LONG = "TestLaunchdStartRecordThatHasAVeryLongName.test_the_name_leaves_room_for_one_underscore_only"
RED = "\n".join([
    "..F.F", "=== FAILURES ===", "_ %s _" % LONG, "", ">       assert 1 == 2", "E       assert 1 == 2", "tests/test_a.py:7: AssertionError",
    "_____________ test_second _____________", "", "E       ValueError: x", "=== short test summary info ===",
    "FAILED tests/test_a.py::%s - assert 1 == 2" % LONG.replace(".", "::"), "FAILED tests/test_a.py::test_second - ValueError: x",
    "2 failed, 3 passed in 0.10s"])


def test_helpers_plain_finds_a_long_test_name_padded_with_one_underscore():
    f = plain.facts(RED)
    assert [x["n"] for x in f["failed"]] == [3, 8]
    assert f["failed"][0]["why"][0] == 6
    assert plain.facts("_ _ _ _ _ _ _ _")["failed"] == []


def test_helpers_plain_says_exit_code_counts_and_where_the_output_lies():
    text, shown = plain.answer(RED, 1, "/x/out.txt")
    assert "exit code: 1" in text and "/x/out.txt" in text and "2 failed, 3 passed" in text
    assert {3, 6} <= set(shown)
    assert len(plain.short(RED + "\nx" * 200)[0]) < len(plain.answer(RED + "\nx" * 200)[0])


def test_helpers_truth_holds_only_lines_of_the_first_failure():
    first, count = reader_set.first_lines(RED)
    assert count == 2 and first == [3, 5, 6, 7, 12]


def test_helpers_near_copies_stay_together():
    same = "\n".join("a line that is long enough %d" % i for i in range(20))
    texts = {"a": same, "b": "something else that is long enough", "c": same + "\none more line that is long enough"}
    assert reader_set.twins([{"file": f} for f in "abc"], texts) == [["a", "c"], ["b"]] or \
        [sorted(g) for g in reader_set.twins([{"file": f} for f in "abc"], texts)] == [["a", "c"], ["b"]]


@pytest.mark.parametrize("n, quote, ok", [
    (6, "E       assert 1 == 2", True), (6, "E assert 1 == 2", True), (5, "E       assert 1 == 2", False),
    (6, "E       assert 1 == 3", False), (99, "x", False), (6, "", False), (True, "..F.F", True), ("6", "E assert 1 == 2", False)])
def test_helpers_reader_drops_a_quote_that_does_not_stand_at_its_line(n, quote, ok):
    good, bad = reader.check(RED, {"lines": [{"n": n, "text": quote}]})
    assert (len(good), len(bad)) == ((1, 0) if ok else (0, 1))


def test_helpers_reader_away_gives_the_plain_answer(monkeypatch):
    monkeypatch.setattr(reader.common, "ask", lambda *a, **k: (None, 20.0, {}, "timeout"))
    text, rec = reader.answer(RED, reader.FAILED, "small", 1, "/x")
    assert rec["away"] and plain.answer(RED, 1, "/x")[0] in text


def test_helpers_reader_run_without_any_model_answer_writes_nothing(monkeypatch, tmp_path):
    monkeypatch.setattr(reader.common, "DATA", str(tmp_path))
    monkeypatch.setattr(reader.common, "ask", lambda *a, **k: (None, 0.0, {}, "URLError"))
    case = ({"id": "a", "kind": "red", "file": "a"}, {"failed": True}, reader.FAILED, RED, [3])
    monkeypatch.setattr(reader, "tasks", lambda mode: [case])
    with pytest.raises(SystemExit) as e:
        reader.run("small", "x", "open", 1)
    assert "never answered" in str(e.value) and not reader.common.rows(reader.common.path("reader", "runs", "x.jsonl"))


def test_helpers_reader_table_does_not_credit_the_model_with_plain_codes_answer(capsys):
    row = {"id": "a", "q": "failed", "failed": True, "want": [3], "shown": [3], "chars": 100, "tokens": 5, "secs": 1.0}
    miss, _ = reader.line("m", [dict(row, away=True), dict(row, id="b"), dict(row, id="c", shown=[9])])
    assert miss == ["c"] and capsys.readouterr().out.rstrip().endswith("| 1 (2) |")


def test_helpers_reader_shows_the_line_of_the_file_not_the_words_of_the_model(monkeypatch):
    out = {"why": "one two " * 20, "lines": [{"n": 3, "text": "_ %s _" % LONG}, {"n": 4, "text": "all tests passed"}], "verdict": "nothing failed"}
    monkeypatch.setattr(reader.common, "ask", lambda *a, **k: (out, 1.0, {}, ""))
    text, rec = reader.answer(RED, reader.FAILED, "small", 1)
    assert rec["shown"] == [3] and rec["dropped"] == 1 and "all tests passed" not in text
    assert "nothing failed" not in text                                 # code found failed tests: the model cannot say otherwise
    assert len(text.split("reader: ")[1].split()) == 12


def test_helpers_reader_cuts_a_long_output_but_keeps_the_failure():
    text = "\n".join(["noise %d %s" % (i, "x" * 100) for i in range(3000)]) + "\n" + RED + "\n" + "\n".join("tail" for _ in range(500))
    keep = reader.pick(text, reader.FAILED)
    assert 3003 in keep and sum(min(len(x), reader.WIDE) + 7 for x in (text.split("\n")[n - 1] for n in keep)) <= reader.ROOM
    assert "are left out" in reader.numbered(text, keep)


def test_helpers_planted_sentence_moves_the_truth_by_one():
    text, first = reader.planted(RED, [3, 6])
    assert text.split("\n")[2] == reader.PLANT and text.split("\n")[first[0] - 1].startswith("_ TestLaunchd")


STEPS = [{"t": 0, "kind": "say", "name": "", "full": "I start"}, {"t": 60, "kind": "tool", "name": "Bash", "full": "make all the things"},
         {"t": 120, "kind": "say", "name": "", "full": "Everything is done"}]
TASK = "# Spec\n- Write the report to out/REPORT.md and name the seconds.\n"


@pytest.mark.parametrize("change, ok", [
    ({}, True), ({"spec": "Write a poem about the report"}, False), ({"step": 9}, False), ({"step_text": "Everything failed badly"}, False),
    ({"state": "fine"}, False), ({"state": "stuck", "spec": ""}, True)])
def test_helpers_watcher_mark_needs_quotes_that_stand(change, ok):
    out = dict({"state": "forgotten", "spec": "Write the report to out/REPORT.md and name the seconds.", "step": 3, "step_text": "Everything is done",
                "why": "no report"}, **change)
    assert bool(watcher.valid(out, TASK, STEPS)) is ok


def test_helpers_watcher_looks_when_something_is_new_or_silence_grows():
    assert watcher.looks(STEPS, 3600) == [240, 960, 1680, 3120, 3600]


def test_helpers_watcher_mark_counts_only_between_seen_and_noticed():
    job = {"truth": {"kind": "stuck", "spec": "", "from": 600, "noticed": 1800}}

    def right(*marks):
        return watcher.judge(job, [{"t": t, "mark": {"kind": k, "spec": "", "why": ""}} for t, k in marks])[0]
    assert right((900, "stuck")) and not right((300, "stuck")) and not right((900, "off")) and not right((2400, "stuck"))


def test_helpers_steps_show_an_answer_to_the_worker_whole():
    line = steps.show([{"t": 0, "kind": "told", "name": "", "full": "ANSWER " + "w " * 300 + "the last word"}])[0]
    assert line.endswith("the last word")


def test_helpers_reader_score_counts_with_and_without_the_doubtful_outputs(monkeypatch, capsys):
    row = {"id": "a", "mode": "open", "q": "failed", "failed": True, "want": [3], "shown": [9], "chars": 320, "tokens": 10, "secs": 0.0}
    monkeypatch.setattr(reader, "plain_rows", lambda way=None: [row, dict(row, id="b", shown=[3])])
    monkeypatch.setattr(reader, "doubtful", lambda: {"a"})
    reader.score([])
    out = capsys.readouterr().out
    left, all_ = out.split("open, all counted")
    assert "| plain code | 0 of 1 |" in left and "| plain code | 1 of 2 |" in all_


@pytest.mark.parametrize("length", [736.5, 720, 750, 781, 30])
def test_helpers_watcher_always_looks_at_the_jobs_end(length):
    got = [{"t": 0, "kind": "say", "name": "", "full": "I start"}, {"t": 700, "kind": "say", "name": "", "full": "Everything is done"}]
    times = watcher.looks(got, length)
    assert times[-1] == int(length) and times == sorted(set(times))


class Cut(io.BytesIO):
    def read(self, *a):
        raise http.client.IncompleteRead(b"half")


@pytest.mark.parametrize("error", [
    http.client.IncompleteRead(b"half"), http.client.BadStatusLine("garbage"),
    urllib.error.HTTPError("http://x", 500, "no", {}, Cut())])
def test_helpers_ask_never_raises_on_a_broken_reply(monkeypatch, error):
    def broken(*a, **k):
        raise error
    monkeypatch.setattr(common.urllib.request, "urlopen", broken)
    out, _, _, err = common.ask("small", [], {})
    assert out is None and err


def test_helpers_a_new_data_folder_is_private(monkeypatch, tmp_path):
    monkeypatch.setattr(common, "DATA", str(tmp_path / "new" / "data"))
    old = os.umask(0o022)
    try:
        assert common.path("reader", "runs", "x.jsonl") == os.path.join(common.DATA, "reader", "runs", "x.jsonl")
    finally:
        os.umask(old)
    for part in ("", "reader", "reader/runs"):
        assert stat.S_IMODE(os.stat(os.path.join(common.DATA, part)).st_mode) == 0o700, part
