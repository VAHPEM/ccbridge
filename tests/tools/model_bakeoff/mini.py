#!/usr/bin/env python3
"""One short real session of Claude Code's own model on a made-up task, to see that the way works before the real runs.

  mini.py --out DIR [--model sonnet] [--minutes 5]      from a shell that may start Claude Code
  mini.py --wall                                        only the way out, with the real network and no session

It makes a repository of two files in a temporary folder, none of the 12 tasks. DIR must not be the folder of the real
runs. At the end it says what must hold and whether it does; exit code 0 when all of it does."""
import argparse
import json
import os
import pathlib
import subprocess
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import claude_plan  # noqa: E402
import judge  # noqa: E402
import relay  # noqa: E402  (puts tests/ on the path)
import tmp_owner  # noqa: E402
import run_builder  # noqa: E402
import sandbox  # noqa: E402

TEXT = """`add(a, b)` in `calc.py` gives the difference of its two numbers. It must give their sum, for negative numbers and
fractions too. Add a test for it in `tests/test_calc.py`."""
KEEP = "from calc import add\n\n\ndef test_zero():\n    assert add(0, 0) == 0\n"
STEPS = (("def add(a, b):\n    return a - b\n", KEEP),
         ("def add(a, b):\n    return a + b\n", KEEP + "\n\ndef test_sum():\n    assert add(2, 3) == 5 and add(-1, 0.5) == -0.5\n"))
ASK = r'''
import socket, ssl, sys
def way(host, port=443):
    s = socket.create_connection(("127.0.0.1", 8000), 20)
    s.sendall(f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n\r\n".encode())
    line = s.recv(4096).split(b"\r\n")[0].decode()
    if " 200 " in line:
        with ssl.create_default_context().wrap_socket(s, server_hostname=host) as t:
            line += ", " + t.version()
    return line
for h, p in (("api.anthropic.com", 443), ("api.anthropic.com", 80), ("github.com", 443), ("claude.ai", 443)):
    print(h, p, way(h, p))
try:
    socket.create_connection(("1.1.1.1", 443), 3); print("direct: OPEN")
except OSError as e:
    print("direct:", e.strerror)
'''


def git(repo, *a):
    who = ["-c", "user.name=Dev", "-c", "user.email=dev@example.invalid", "-c", "commit.gpgsign=false"]
    return subprocess.run(["git", *who, *a], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


def made_up(top):
    repo = top / "calc"
    (repo / "tests").mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    for code, test in STEPS:
        (repo / "calc.py").write_text(code)
        (repo / "tests" / "test_calc.py").write_text(test)
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "step")
    return {"id": "mini", "repo": "calc", "commit": git(repo, "rev-parse", "HEAD"), "base": git(repo, "rev-parse", "HEAD^"),
            "difficulty": "easy", "files": ["tests/test_calc.py"], "hidden": ["tests.test_calc::test_sum"],
            "keep": ["tests.test_calc::test_zero"], "text": TEXT}


def wall():
    t = relay.Tunnel(claude_plan.HOSTS)
    try:
        with tempfile.TemporaryFile() as f:
            code, _ = sandbox.run(sandbox.argv(["/usr/bin/python3", "-c", sandbox.RELAY, "8000", "/relay/s",
                                                "/usr/bin/python3", "-c", ASK], ro=[(t.dir, "/relay")], cwd="/"), 60, f)
            f.seek(0)
            print(f.read().decode().strip())
        print("refused and counted:", dict(t.refused))
    finally:
        t.close()
    return code or 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out")
    p.add_argument("--model", default="sonnet")
    p.add_argument("--minutes", type=float, default=5)
    p.add_argument("--wall", action="store_true")
    p.add_argument("--claude", help="the program, when it is not the one on the PATH")
    p.add_argument("--login", help="the login file, when it is not Claude Code's own")
    a = p.parse_args(argv)
    if a.wall:
        return wall()
    if not a.out:
        p.error("--out DIR is needed")
    out, login = pathlib.Path(a.out).resolve(), a.login or claude_plan.login_file()
    if (out / "builder.jsonl").exists():
        raise SystemExit(f"{out} has results already: take another folder")
    try:
        token = claude_plan.read_login(login, a.minutes)["claudeAiOauth"]["accessToken"]
    except claude_plan.NoLogin as e:
        raise SystemExit(str(e))
    before = os.stat(login).st_mtime_ns
    with tmp_owner.TemporaryDirectory(prefix="bakeoff-mini-") as top:
        task = made_up(pathlib.Path(top))
        judge.SIBLINGS, run_builder.tasks = top, lambda ids=None: [task]
        code = run_builder.main(["--model", a.model, "--claude-model", a.model, "--out", str(out), "--runs", "1", "--at-once",
                                 "1", "--minutes", str(a.minutes), "--login", login, *(["--claude", a.claude] if a.claude else [])])
    room = out / "runs" / a.model / "mini" / "1"
    left = [claude_plan.cross_out(out, token), *claude_plan.wipe(room, token)]      # the record too, before it is shown
    row = json.loads((out / "builder.jsonl").read_text().splitlines()[-1])
    print(json.dumps(row, indent=1))
    holds = {"the run was a try, and solved": code == 0 and row["solved"],
             "no web tool, no MCP tool, no refusal": not row["refused"],
             "permission mode auto": row["mode"] == "auto",
             "a cost and tokens": bool(row["cost_usd"]) and row["tokens"]["output"] > 0,
             "the login is in none of the run's files": not row["login_crossed_out"] and not any(left),
             "the account's name and e-mail were not in the room (NO: Claude Code fetched them; they are removed)":
             not row["account_seen"],
             "the login's copy is gone": not (room / "home" / ".claude" / ".credentials.json").exists()
             and not list(pathlib.Path(claude_plan.memory_folder()).glob(f"{claude_plan.PREFIX}{os.getpid()}-*")),
             "the real login file is as it was (NO also when another session renewed it meanwhile)": os.stat(login).st_mtime_ns == before}
    for what, so in holds.items():
        print("yes" if so else "NO ", what)
    return 0 if all(holds.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
