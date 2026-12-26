# -*- coding: utf-8 -*-
"""config `store` is "off" unless somebody sets it, and then nothing of the store runs: no client, no server, no file."""
import ast
import json
import os
import subprocess
import sys

import pytest

import store_cluster
from ccbridge import cli_store, config, store


def test_pgstore_off_is_the_default_and_checked(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path))
    assert config.DEFAULTS["store"] == "off" and not store.enabled()
    for value, want in (("on", True), ("off", False), (True, True), (False, False)):
        (tmp_path / "config.json").write_text(json.dumps({"store": value}))
        assert store.enabled() is want
    for value in ("yes", 1, None, ["on"]):
        (tmp_path / "config.json").write_text(json.dumps({"store": value}))
        with pytest.raises(SystemExit, match="store must be on or off"):
            config.load()


def test_pgstore_off_commands_never_load_the_client(tmp_path):
    """Real commands in a new process: no client, no import path to it, no connection, no folder `store/`."""
    code = ("import socket, sys\n"
            "def no(*a): raise SystemExit('a socket was opened')\n"
            "from ccbridge import cli, store\nstore.open_connection = store.client = store.place = no\n"
            "for argv in (['config'], ['task', 'list'], ['resources'], ['list']):\n"
            "    assert cli.main(argv) in (0, None), argv\n"
            "assert not [m for m in sys.modules if 'psycopg' in m], 'the client is loaded'\n"
            "assert store.client_dir() not in sys.path\n")
    env = dict(os.environ, CCBRIDGE_HOME=str(tmp_path / "h"), PYTHONPATH=store_cluster.ROOT)
    (tmp_path / "h").mkdir()
    p = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=100)
    assert p.returncode == 0, p.stdout[-1500:] + p.stderr[-1500:]
    assert not (tmp_path / "h" / "store").exists()


def test_pgstore_off_doctor_says_so_and_looks_no_further(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path))

    def no(*a, **kw):
        raise AssertionError("looked at the store")
    for name in ("client", "open_connection", "password", "place"):
        monkeypatch.setattr(store, name, no)
    monkeypatch.setattr(cli_store, "_run", no)
    out = []
    cli_store.doctor_rows({"store": "off"}, lambda *a: out.append(a))
    assert out == [("INFO", "store", "off: ccbridge keeps its state in files")]
    (tmp_path / "store").mkdir()
    (tmp_path / "store" / "server.json").write_text("{}")
    cli_store.doctor_rows({"store": "off"}, lambda *a: out.append(a))
    assert out[1] == ("INFO", "store", out[0][2] + " (a server is set up: ccbridge store status)")


def test_pgstore_off_no_other_module_uses_the_store():
    """The modules that name it are the commands (`store`, `share`, `repo share` / `private`), `repo rename`, doctor,
    the parser and config's check; whose process and whose plan it is, and the author of its commits (only with store=on); the log, tasks, plans, jobs with what lies beside them, the merge queue, the board's pages (only with store=on)."""
    d = os.path.join(store_cluster.ROOT, "ccbridge")
    ours, found = {"store", "store_backup", "store_drill", "store_older", "store_jobstart", "store_holds", "store_usage", "store_migrate", "store_schema", "store_people", "cli_store", "store_spool", "store_intake",
                   "store_tasks", "store_plans", "store_names", "store_routes", "store_repos", "store_eureka", "store_board", "store_live", "store_limit",
                   "store_kv", "store_messages", "store_merge", "store_brake", "store_jobs", "store_jobrun"}, set()
    for f in os.listdir(d) + ["macos/" + x for x in os.listdir(os.path.join(d, "macos"))]:
        if f.endswith(".py"):
            with open(os.path.join(d, f), encoding="utf-8") as fh:
                tree = ast.parse(fh.read())
            for n in ast.walk(tree):
                if isinstance(n, ast.ImportFrom) and n.level and ((n.module or "") in ours or not n.module and ours & {a.name for a in n.names}):
                    found.add(f)
    assert found == {"store.py", "store_migrate.py", "store_people.py", "cli_store.py", "store_backup.py", "store_drill.py", "store_older.py", "cli_repo.py", "cli.py", "cli_parser.py", "cli_admin.py", "config.py",
                     "termrepos.py", "termrename.py", "store_spool.py", "store_intake.py", "logs.py", "cli_log.py", "store_tasks.py", "store_plans.py",
                     "tasks.py", "orch_decisions.py", "store_names.py", "names.py", "names_store.py", "logwho.py", "termalias.py", "termforget.py",
                     "termdelete.py", "termback.py", "store_routes.py", "orch_tasks.py", "localmodel.py", "box.py", "store_repos.py", "repoid.py",
                     "orch_ident.py", "orch_person.py", "store_eureka.py", "eureka_store.py", "reqbg_proc.py", "commit_author.py",
                     "store_kv.py", "store_messages.py", "orch_comm.py", "watch_cursor.py", "cli_watch.py", "overview_watch.py", "plan_notice.py", "cli_rules.py",
                     "orch_headsup.py", "store_merge.py", "stopall_merge.py", "mergeq_store.py", "store_brake.py", "pause.py", "pause_ollama.py", "pause_step.py", "stopall.py", "stopall_parts.py", "reqbg_stopall.py", "launchlog.py",
                     "jobstray.py", "ab_experiment.py", "eureka_docs.py",
                     "store_jobs.py", "store_jobrun.py", "store_jobstart.py", "store_holds.py", "jobtokens.py", "jobs.py", "jobfind.py", "resources.py", "recover_jobs.py", "traceon.py",
                     "store_board.py", "store_live.py", "store_public.py", "boardrows.py", "boardpages.py", "mapfacts.py", "graphserver.py", "webpeople.py",
                     # the door (config `door`), and what a caller of it asks
                     "store_door.py", "store_door_client.py", "store_door_rights.py", "store_door_switch.py", "store_door_wire.py",
                     "store_jobrows.py", "store_jobwriter.py", "store_taskrows.py", "store_pagerows.py",
                     # `store import` and `store export`
                     "cli_store_move.py", "store_import.py", "store_quiet.py", "store_load.py", "store_load_more.py", "store_export.py", "store_freeze.py"}
