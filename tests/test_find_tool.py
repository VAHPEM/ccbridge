# -*- coding: utf-8 -*-
"""The measuring tool tests/tools/find_test: both ways on three toy cases, resumed, scored. A fake model server and a fake Claude Code."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "tools" / "find_test"))
import find_test  # noqa: E402
from find_world import Model, address, command, place, put, repo, seats  # noqa: E402

CLAUDE = """#!%s
import json, os, sys
with open(%r, "a") as f:
    f.write(json.dumps({"argv": sys.argv[1:], "env": dict(os.environ), "cwd": os.getcwd()}) + "\\n")
q = sys.argv[sys.argv.index("-p") + 1]
if os.path.exists(%r) and "horn" in q:
    sys.exit("login expired")
said = "Here it is:\\n- `cart.py:10: def other(wheel):`\\ncart.py:4: def pull_brake(wheel):" if "brake" in q else "not found"
print(json.dumps({"type": "result", "is_error": False, "result": said, "num_turns": 3, "usage": {"input_tokens": 1}, "modelUsage": {
    "claude-haiku-4-5": {"inputTokens": 10, "outputTokens": 5, "cacheReadInputTokens": 100, "cacheCreationInputTokens": 20}}}))
"""


@pytest.fixture
def w(tmp_path, monkeypatch):
    r = repo(tmp_path / "r")
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(r), capture_output=True, text=True).stdout.strip()
    put(r / "cart.py", "def later():\n    'the brake is somewhere else now'\n")
    toy = [("brake", "Where is the brake pulled?", 4, 8), ("other", "Which function gives the wheel back as it is?", 10, 11),
           ("horn", "Where does the cart sound its horn?", 1, 1)]
    put(tmp_path / "p" / "set.jsonl", "".join(json.dumps({"id": i, "repo": str(r), "commit": commit, "question": q, "truth": [
        {"file": "cart.py", "from": a, "to": b}]}) + "\n" for i, q, a, b in toy))
    monkeypatch.setattr(find_test, "FORBIDDEN", ("/nonexistent",))      # the suite's own folders are under /tmp
    monkeypatch.setattr(find_test, "CLAUDE", str(put(tmp_path / "claude", CLAUDE % (sys.executable, str(tmp_path / "log"), str(tmp_path / "down")))))
    os.chmod(tmp_path / "claude", 0o755)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-made-up")
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "the plan's login")
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(find_test, "FIND", [*command(seats(tmp_path / "seats")), "--stats", "--"])
    return tmp_path


def run(w, way, *more, op="run"):
    args = [op, "--cases", str(w / "p/set.jsonl"), "--out", str(w / "p/out")]
    return find_test.main(args + (["--way", way, "--checkouts", str(w / "trees"), *more] if op == "run" else []))


def lines(p):
    return [json.loads(x) for x in p.read_text().splitlines()]


KEYS = ("way", "cases", "first", "first5", "not_found", "wrong", "tokens_in", "tokens_out")


def by_find(w, monkeypatch, m, *more):
    """Each case is a process of its own: it takes the address from the variable, as in a job (a verify counts as a worker)."""
    real = find_test.ask_find
    with monkeypatch.context() as mp:
        mp.setenv("CCBRIDGE_FIND", "")
        mp.setattr(find_test, "ask_find", lambda c, t: (os.environ.update(CCBRIDGE_FIND=address(m, t)), real(c, t))[1])
        return run(w, "find", *more)


def say(prompt):
    return [place(), place(line=10, quote="def other(wheel):")] if "gives the wheel" in prompt else [place()]


def test_find_tool_runs_find(w, monkeypatch):
    with Model(say) as m:
        assert by_find(w, monkeypatch, m, "--parallel", "3") == 0 and len(m.seen) == 3
        assert by_find(w, monkeypatch, m) == 0 and len(m.seen) == 3        # all have a record: nothing asked again
    got = {r["id"]: r for r in lines(w / "p/out/find.jsonl")}
    assert {k: r["places"] for k, r in got.items()} == {"brake": [["cart.py", 4]], "other": [["cart.py", 4], ["cart.py", 10]], "horn": [["cart.py", 4]]}
    assert all((r["way"], r["tokens_in"], r["tokens_out"]) == ("find", 100, 9) and r["seconds"] > 0 for r in got.values())
    trees = list((w / "trees").iterdir())
    assert len(trees) == 1 and "pull_brake" in (trees[0] / "cart.py").read_text()          # the case's commit, once


def test_find_tool_runs_haiku_with_a_fake_claude(w):
    assert run(w, "haiku", "--parallel", "2") == 0
    assert {r["id"]: r["places"] for r in lines(w / "p/out/haiku.jsonl")} == {"brake": [["cart.py", 10], ["cart.py", 4]], "other": [], "horn": []}
    asked = lines(w / "log")
    assert len(asked) == 3
    for c in asked:
        assert c["argv"][c["argv"].index("--model") + 1] == "haiku" and c["argv"][c["argv"].index("--tools") + 1] == "Read,Grep,Glob"
        assert "ANTHROPIC_API_KEY" not in c["env"] and "CLAUDECODE" not in c["env"] and c["env"]["CLAUDE_CODE_OAUTH_TOKEN"]
        assert os.path.dirname(c["cwd"]) == str(w / "trees")


def test_find_tool_score_table(w, monkeypatch, capsys):
    with Model(say) as m:
        assert by_find(w, monkeypatch, m) == 0 == run(w, "haiku")
    capsys.readouterr()
    assert run(w, "", op="score") == 0
    head, a, b = [x.split() for x in capsys.readouterr().out.splitlines()]
    a, b = dict(zip(head, a)), dict(zip(head, b))
    assert [a[k] for k in KEYS] == ["find", "3", "1", "2", "0", "1", "300", "27"]
    assert [b[k] for k in KEYS] == ["haiku", "3", "0", "1", "2", "0", "390", "15"]
    assert 0 < float(a["median_s"]) <= float(a["p95_s"])


def test_find_tool_resumes(w, capsys):
    out = w / "p/out/haiku.jsonl"
    put(w / "down", "")
    assert run(w, "haiku") == 1 and [r["id"] for r in lines(out)] == ["brake", "other"]       # the broken one has no record
    with open(out, "a") as f:
        f.write('{"id": "horn", "pla')                  # a kill in the middle of a write
    (w / "down").unlink()
    assert run(w, "haiku") == 0 and [r["id"] for r in lines(out)] == ["brake", "other", "horn"] and len(lines(w / "log")) == 4
    text = (w / "p/set.jsonl").read_text()
    put(w / "p/set.jsonl", text.replace("sound its horn", "sound the horn"))        # another question is another case
    assert run(w, "haiku") == 0 and len(lines(w / "log")) == 5 and len(lines(out)) == 3


def test_find_tool_keeps_the_set_private(w, monkeypatch):
    monkeypatch.setattr(find_test, "FORBIDDEN", (str(w),))
    with pytest.raises(SystemExit, match="temporary"):
        run(w, "haiku")
    monkeypatch.undo()
    assert "/tmp" in find_test.FORBIDDEN
    put(w / "r" / "set.jsonl", "")
    with pytest.raises(SystemExit, match="private"):
        find_test.main(["score", "--cases", str(w / "r/set.jsonl"), "--out", str(w / "p")])
    put(w / "p/set.jsonl", '{"id": "a"}\n')
    with pytest.raises(SystemExit, match="line 1"):
        run(w, "", op="score")


def test_find_tool_places_and_percentiles():
    got = find_test.places("1. `a/b.py:12: x`\n**c.md:3:** y\n* ./d.py:4\nnot found\nsee http://x\n/t/e.py:5: z", "/t")
    assert got == [["a/b.py", 12], ["c.md", 3], ["d.py", 4], ["e.py", 5]]
    assert [find_test.percentile(range(1, 21), s) for s in (0.5, 0.95)] == [10, 19] and find_test.percentile([], 0.5) == 0
