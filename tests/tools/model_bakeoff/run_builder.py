#!/usr/bin/env python3
"""Builder runs: Claude Code against a local model server on the frozen tasks, each in a closed room, judged by the
finished commit's own tests.

  run_builder.py --model LABEL --url http://127.0.0.1:8000 --out DIR [--runs 2] [--at-once 4] [--task ID ...]

Start it from a shell that may start Claude Code (not from a worker). It can be stopped and started again: a run with a
line in DIR/builder.jsonl is not repeated, except one that ended because the server went away. One line per run."""
import argparse
import concurrent.futures as cf
import json
import os
import pathlib
import shutil
import socket
import sys
import tempfile
import threading
import time
import urllib.request
import uuid

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import judge  # noqa: E402
import sandbox  # noqa: E402

HERE = pathlib.Path(__file__).resolve().parent
MINUTES, TURNS, MAX_OUTPUT, CONTEXT = 20, 40, 16_000, 131_072      # `--model local`: 40 turns a session, 16,000, 131,072
TURNS_ALL, OUTPUT_ALL = 200, 200_000        # per run, the same for every model; looked at after each session
DIFF_MAX = 20_000_000       # bytes kept of what a run changed
PORT = 8000                 # inside the room
SAY = """You work alone in this repository ({where}). Nobody answers questions: decide and finish.
Change the code so that everything below holds, keep the rest of its behaviour, and add or adapt tests for it.
Run the related tests only (`python3 -m pytest -q tests/test_x.py`), not the whole suite. Do not commit.

{text}"""
GO_ON = "Go on with the task until everything in it holds and the related tests pass."
LOCK = threading.Lock()


class Stopped(Exception):
    """Told to stop: this run gets no line and is done again."""


def tasks(ids=None):
    rows = json.loads((HERE / "tasks.json").read_text())
    if ids and (gone := set(ids) - {r["id"] for r in rows}):
        raise SystemExit(f"no such task: {', '.join(sorted(gone))}")
    return [dict(r, text=(HERE / "tasks" / f"{r['id']}.md").read_text()) for r in rows if not ids or r["id"] in ids]


def served(url):
    with urllib.request.urlopen(url + "/v1/models", timeout=10) as r:
        row = json.load(r)["data"][0]
    return row["id"], int(row.get("max_model_len") or CONTEXT)


def up(url):
    try:
        return bool(served(url))
    except (OSError, ValueError, LookupError):
        return False


def values(name, size):
    """The environment ccbridge gives a `--model local` job (`localmodel.env_values`)."""
    size = min(size, CONTEXT)
    out = {"ANTHROPIC_BASE_URL": f"http://127.0.0.1:{PORT}", "ANTHROPIC_AUTH_TOKEN": "local", "ANTHROPIC_API_KEY": "",
           "CLAUDE_CODE_SUBAGENT_MODEL": name, "CLAUDE_CODE_MAX_CONTEXT_TOKENS": str(size),
           "CLAUDE_CODE_MAX_OUTPUT_TOKENS": str(MAX_OUTPUT),
           "CLAUDE_CODE_AUTO_COMPACT_WINDOW": str(size - MAX_OUTPUT - 4000), "CLAUDE_CODE_MAX_RETRIES": "2",
           "API_TIMEOUT_MS": "300000", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "DISABLE_TELEMETRY": "1",
           "DISABLE_ERROR_REPORTING": "1", "DISABLE_AUTOUPDATER": "1", "CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS": "1",
           "ENABLE_TOOL_SEARCH": "false", "ENABLE_CLAUDEAI_MCP_SERVERS": "false", "CLAUDE_CODE_ATTRIBUTION_HEADER": "0"}
    out.update({f"ANTHROPIC_{k}MODEL": name for k in ("", "SMALL_FAST_", "DEFAULT_OPUS_", "DEFAULT_SONNET_",
                                                      "DEFAULT_HAIKU_", "DEFAULT_FABLE_")})
    return out


class Relay:
    """A unix socket in a folder of ours that leads to the model server: the room has no other way out."""

    def __init__(self, url):
        host, port = url.split("//", 1)[1].rstrip("/").split(":")
        if host not in ("127.0.0.1", "localhost"):
            raise SystemExit("the model server must be on this machine (http://127.0.0.1:PORT)")
        self.to, self.dir = ("127.0.0.1", int(port)), tempfile.mkdtemp(prefix="bakeoff-relay-")
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.bind(os.path.join(self.dir, "s"))
        self.sock.listen(64)
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    def _serve(self, c):
        try:
            u = socket.create_connection(self.to, 10)
            u.settimeout(None)
        except OSError:
            return c.close()
        t = threading.Thread(target=self._pump, args=(c, u), daemon=True)
        t.start()
        self._pump(u, c)
        t.join()
        c.close()
        u.close()

    @staticmethod
    def _pump(a, b):
        try:
            while d := a.recv(65536):
                b.sendall(d)
        except OSError:
            pass
        for s, how in ((b, socket.SHUT_WR), (a, socket.SHUT_RD)):
            try:
                s.shutdown(how)
            except OSError:
                pass

    def close(self):
        self.sock.close()
        shutil.rmtree(self.dir, ignore_errors=True)


def command(name, size, prompt, session, resume, turns=TURNS):
    settings = {"env": values(name, size), "permissions": {"deny": ["WebSearch", "WebFetch"]}}
    return ["/opt/claude", "-p", prompt, "--output-format", "stream-json", "--verbose", "--permission-prompts", "none",
            "--permission-mode", "auto", "--resume" if resume else "--session-id", session, "--model", name,
            "--max-turns", str(turns), "--strict-mcp-config", "--setting-sources", "project", "--no-chrome",
            "--settings", json.dumps(settings, separators=(",", ":"))]


def read_stream(path):
    """-> turns, tokens and how the session ended, from Claude Code's stream."""
    out = {"turns": 0, "output_tokens": 0, "input_tokens": 0, "denied": 0, "answers": 0, "end": "", "said": ""}
    for line in path.read_text(errors="replace").splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict) and e.get("type") == "assistant":        # "<synthetic>": Claude Code's own error text
            out["answers"] += (e.get("message") or {}).get("model") != "<synthetic>"
        if isinstance(e, dict) and e.get("type") == "result":
            u = e.get("usage") or {}
            out["turns"] += e.get("num_turns") or 0
            out["output_tokens"] += u.get("output_tokens") or 0
            out["input_tokens"] += sum(u.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens",
                                                               "cache_creation_input_tokens"))
            out["denied"] += len(e.get("permission_denials") or [])
            out["end"] = e.get("subtype") or ""
            if e.get("is_error") and out["end"] == "success":
                out["end"] = "error"
            out["said"] = str(e.get("result") or "")[:300]
    return out


def changes(repo, tree, room):
    """What the model changed, as a patch in the run's folder. The clone's git settings are the model's: git may run
    commands they name, so it works in the closed room as well, with an end to its time and its output."""
    where = f"{sandbox.WORK}/{repo}"
    cmd = ["/bin/sh", "-c", f"git add -A && git diff --cached --no-ext-diff HEAD | head -c {DIFF_MAX}"]
    with (room / "diff.patch").open("wb") as f, (room / "stderr.log").open("ab") as err:
        sandbox.run(sandbox.argv(cmd, [(tree, where)], cwd=where), 120, f, err)
    return (room / "diff.patch").read_bytes()


def verdict_on(task, tree, room):
    """The judge's verdict. A tree that cannot be judged is not solved, unless the judge fails on the untouched base
    too: then it is this machine's fault, and the run gets no line."""
    try:
        return judge.judge(task, tree, room / "judge.log")
    except Exception as e:
        if sandbox.STOP.is_set():
            raise Stopped(task["id"])
        judge.tests_on(task["repo"], task["commit"], task["files"], base=task["base"])
        return {"solved": False, "hidden": len(task["hidden"]), "hidden_passed": 0, "wrong": task["hidden"][:20],
                "broken": [], "ran": 0, "judge_error": repr(e)[:300]}


def one(task, label, n, a, name, size, relay):
    room = pathlib.Path(a.out) / "runs" / label / task["id"] / str(n)
    shutil.rmtree(room, ignore_errors=True)
    tree, home = room / task["repo"], room / "home"
    home.mkdir(parents=True)
    judge.export(task["repo"], task["base"], tree)
    judge.init_git(tree)
    where = f"{sandbox.WORK}/{task['repo']}"
    session, t0, sessions, said = str(uuid.uuid4()), time.monotonic(), 0, ""
    prompt = SAY.format(where=where, text=task["text"])
    total = {"turns": 0, "output_tokens": 0, "input_tokens": 0, "denied": 0, "answers": 0}
    while True:
        left = a.minutes * 60 - (time.monotonic() - t0)
        if left < 1:
            end = "time"
            break
        part = room / f"session{sessions + 1}.jsonl"
        cmd = ["/usr/bin/python3", "-c", sandbox.RELAY, str(PORT), "/relay/s",
               *command(name, size, prompt, session, bool(sessions), min(TURNS, TURNS_ALL - total["turns"]))]
        args = sandbox.argv(cmd, [(tree, where), (home, sandbox.HOME)],
                            [(relay.dir, "/relay"), (os.path.realpath(a.claude), "/opt/claude")],
                            judge.venv_of(task["repo"]), dict(values(name, size), PYTHONPATH=where), where)
        with part.open("wb") as f, (room / "stderr.log").open("ab") as err:
            code, _ = sandbox.run(args, left, f, err)
        if sandbox.STOP.is_set():
            raise Stopped(task["id"])
        sessions += 1
        got = read_stream(part)
        said = got["said"] or said
        for k in total:
            total[k] += got.get(k, 0)
        end = "time" if code is None else got["end"] or f"exit {code}"
        if end != "error_max_turns":
            break
        if total["turns"] >= TURNS_ALL or total["output_tokens"] >= OUTPUT_ALL:
            end = "turns" if total["turns"] >= TURNS_ALL else "tokens"
            break
        prompt = GO_ON
    minutes = (time.monotonic() - t0) / 60
    if end not in ("success", "time", "turns", "tokens") and not up(a.url) or end == "error" and void({"end": end, **total}):
        end = "server"
    no_try = void({"end": end, **total})
    if no_try and not said:
        said = (room / "stderr.log").read_text(errors="replace").strip()[-300:]
    diff = changes(task["repo"], tree, room)
    verdict = {"solved": False} if no_try else verdict_on(task, tree, room)
    if sandbox.STOP.is_set():
        raise Stopped(task["id"])
    row = {"model": label, "card": a.card, "served": name, "task": task["id"], "difficulty": task["difficulty"], "run": n, **verdict,
           "minutes": round(minutes, 2), "end": end, "sessions": sessions, **total, "diff_lines": diff.count(b"\n"),
           "at_once": a.at_once, "limit_min": a.minutes, "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "said": said}
    with LOCK, open(pathlib.Path(a.out) / "builder.jsonl", "a") as f:
        f.write(json.dumps(row) + "\n")
    print(f"{label} {task['id']} run {n}: {'solved' if row['solved'] else 'not solved'} "
          f"({verdict.get('hidden_passed', 0)}/{verdict.get('hidden', 0)} hidden, {len(verdict.get('broken', []))} "
          f"broken), {row['minutes']} min, {end}", flush=True)
    return row


def void(row):
    """Not a try of the model: its server was gone or refused the first request, or Claude Code ended without a result
    before the model had answered once (`exit N`: the program or the room did not start)."""
    return row["end"] == "server" or not row["output_tokens"] and (
        row["end"] == "error" or row["end"].startswith("exit ") and not row.get("answers"))


def done_rows(path):
    if not path.exists():
        return set()
    rows = (json.loads(x) for x in path.read_text().splitlines() if x.strip())
    return {(r["model"], r["task"], r["run"]) for r in rows if not void(r)}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--model", required=True, help="the label in the results, e.g. glimmer-1.5")
    p.add_argument("--url", default="http://127.0.0.1:8000")
    p.add_argument("--out", required=True)
    p.add_argument("--runs", type=int, default=2)
    p.add_argument("--at-once", type=int, default=4)
    p.add_argument("--minutes", type=float, default=MINUTES)
    p.add_argument("--card", default="", help="the card it runs on, for the results")
    p.add_argument("--task", action="append")
    p.add_argument("--claude", default=shutil.which("claude") or "claude")
    a = p.parse_args(argv)
    a.url, a.out = a.url.rstrip("/"), os.path.abspath(a.out)
    if not sandbox.have():
        raise SystemExit("bubblewrap (bwrap) is needed: without it the model could read the finished work")
    if not (found := shutil.which(a.claude)):
        raise SystemExit(f"no Claude Code program at {a.claude} (--claude)")
    a.claude = found
    pathlib.Path(a.out).mkdir(parents=True, exist_ok=True)
    try:
        name, size = served(a.url)
    except (OSError, ValueError, LookupError) as e:
        raise SystemExit(f"no model server at {a.url}: {e}")
    done = done_rows(pathlib.Path(a.out) / "builder.jsonl")
    todo = [(t, n) for n in range(1, a.runs + 1) for t in tasks(a.task) if (a.model, t["id"], n) not in done]
    print(f"{a.model}: {name}, {len(todo)} runs to do, {a.at_once} at once", flush=True)
    relay, away = Relay(a.url), 0
    sandbox.STOP.clear()
    try:
        with cf.ThreadPoolExecutor(a.at_once) as ex:
            futures = [ex.submit(one, t, a.model, n, a, name, size, relay) for t, n in todo]
            try:
                for f in cf.as_completed(futures):
                    if f.exception():
                        print("run failed:", repr(f.exception())[:300], file=sys.stderr, flush=True)
                        away += 1
                    elif void(f.result()):
                        for x in futures:
                            x.cancel()
                        print(("the model server went away or refuses requests; start this again when it answers. "
                               if f.result()["end"] == "server" else
                               "Claude Code did not start in its room; start this again when that is repaired. ")
                              + f.result()["said"], file=sys.stderr, flush=True)
                        away += 1
                        break
            except BaseException:                   # a signal: do not wait for the rooms
                ex.shutdown(wait=False, cancel_futures=True)
                sandbox.stop()
                raise
    finally:
        relay.close()
    return 1 if away else 0


if __name__ == "__main__":
    raise SystemExit(main())
