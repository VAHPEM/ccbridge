# -*- coding: utf-8 -*-
"""With store=off (the default) nothing of the spool, the inbox and the intake runs: not loaded, no file, no folder, no connection."""
import json
import os
import subprocess
import sys

import store_cluster
from ccbridge import logs

CODE = r"""
import socket, sys
from ccbridge import cli, logs, config, orch_board
def no(*a, **k): raise SystemExit('the store was asked for')
socket.socket.connect = no
logs.set_now = no
logs.identity = lambda snapshot=None: (sys.argv[2], sys.argv[3] or None)
for argv in (['log', '--repo', sys.argv[1], '--kind', 'milestone', 'Stage one is done'], ['log', '--repo', sys.argv[1], 'x'],
             ['task', 'list'], ['resources'], ['board']):
    assert cli.main(argv) in (0, None), argv
assert cli.main(['log', '--done', '1']) == 2
orch_board.tick_items(config.load(), window=False)
assert logs.intake(config.load()) == []
bad = [m for m in sys.modules if 'psycopg' in m or m in ('ccbridge.store_spool', 'ccbridge.store_intake')]
assert not bad, bad
"""


def run(tmp_path, by, job):
    h, repo = tmp_path / "h", tmp_path / "repo"
    h.mkdir()
    repo.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("BEACON", "CCBRIDGE", "CLAUDE"))}
    env.update(CCBRIDGE_HOME=str(h), PYTHONPATH=store_cluster.ROOT, CCBRIDGE_NO_NOTIFY="1", CCBRIDGE_NO_WINDOW="1")
    p = subprocess.run([sys.executable, "-c", CODE, str(repo), by, job], env=env, cwd=str(repo), capture_output=True, text=True, timeout=100)
    assert p.returncode == 0, p.stdout[-1500:] + p.stderr[-1500:]
    return h, repo


def test_store_spool_off_commands_load_and_write_nothing_of_it(tmp_path):
    h, _ = run(tmp_path, "shell", "")
    assert not [x for x in ("spool", "logs/inbox") if (h / x).exists()]
    assert {x.name for x in (h / "store").glob("*")} <= {"freeze.lock"}       # each write takes it (`store_freeze`)


def test_store_spool_off_a_line_is_the_line_of_today_also_a_workers(tmp_path):
    h, repo = run(tmp_path, "t9-demo/j1", "j1")
    [day] = (h / "logs").glob("*/*.jsonl")
    [line] = [json.loads(x) for x in day.read_text().splitlines()]
    assert line.pop("at") and day.parent.name == logs.repo_key(str(repo))
    assert line == {"repo": os.path.realpath(repo), "level": "info", "source": "claude", "msg": "Stage one is done", "by": "t9-demo/j1",
                    "kind": "milestone"}
    assert not (h / "logs" / "inbox").exists()
