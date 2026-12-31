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
    # both lists sorted, one name on a line: two branches that add a name do not meet
    ours = {
        "cli_store",
        "store",
        "store_backup",
        "store_board",
        "store_brake",
        "store_drill",
        "store_eureka",
        "store_holds",
        "store_intake",
        "store_jobrun",
        "store_jobs",
        "store_jobstart",
        "store_kv",
        "store_limit",
        "store_live",
        "store_merge",
        "store_messages",
        "store_migrate",
        "store_names",
        "store_older",
        "store_people",
        "store_plans",
        "store_repos",
        "store_routes",
        "store_schema",
        "store_slots",
        "store_spool",
        "store_tasks",
        "store_usage",
    }
    found = set()
    for f in os.listdir(d) + ["macos/" + x for x in os.listdir(os.path.join(d, "macos"))]:
        if f.endswith(".py"):
            with open(os.path.join(d, f), encoding="utf-8") as fh:
                tree = ast.parse(fh.read())
            for n in ast.walk(tree):
                if isinstance(n, ast.ImportFrom) and n.level and ((n.module or "") in ours or not n.module and ours & {a.name for a in n.names}):
                    found.add(f)
    assert found == {
        "ab_experiment.py",
        "approvals.py",
        "askq_mark.py",
        "askq_wait.py",
        "boardpages.py",
        "boardrows.py",
        "box.py",
        "boardpeople.py",
        "boardvouch.py",
        "brake_people.py",
        "card_slot.py",
        "cli.py",
        "cli_admin.py",
        "cli_log.py",
        "cli_parser.py",
        "cli_repo.py",
        "cli_rules.py",
        "cli_store.py",
        "cli_store_move.py",
        "cli_watch.py",
        "commit_author.py",
        "config.py",
        "eureka_docs.py",
        "eureka_store.py",
        "cli_factory.py",
        "factory_core.py",
        "factory_loops.py",
        "factory_move.py",
        "factory_repo.py",
        "factory_update.py",
        "graphserver.py",
        "jobfind.py",
        "jobs.py",
        "jobstray.py",
        "jobtokens.py",
        "launchlog.py",
        "localmodel.py",
        "logs.py",
        "logwho.py",
        "mapfacts.py",
        "mergeq_bare.py",
        "mergeq_hand.py",
        "mergeq_store.py",
        "store_factory.py",
        "names.py",
        "names_store.py",
        "orch_comm.py",
        "orch_decisions.py",
        "orch_headsup.py",
        "orch_ident.py",
        "orch_person.py",
        "orch_tasks.py",
        "overview_watch.py",
        "pause.py",
        "pause_ollama.py",
        "pause_step.py",
        "people_act.py",
        "people_card.py",
        "people_doc.py",
        "plan_notice.py",
        "queue_round.py",
        "recover_jobs.py",
        "repoid.py",
        "reqbg_proc.py",
        "reqbg_stopall.py",
        "resources.py",
        "stopall.py",
        "stopall_merge.py",
        "stopall_parts.py",
        "store.py",
        "store_again.py",
        "store_rootcopy.py",
        "store_approvals.py",
        "store_back.py",
        "store_backup.py",
        "store_board.py",
        "store_brake.py",
        "store_door.py",
        "store_door_client.py",
        "store_door_panes.py",
        "store_door_rights.py",
        "store_door_runner.py",
        "store_door_switch.py",
        "store_door_wire.py",
        "store_drill.py",
        "store_eureka.py",
        "store_export.py",
        "store_freeze.py",
        "store_holds.py",
        "store_import.py",
        "store_intake.py",
        "store_jobrows.py",
        "store_jobrun.py",
        "store_jobs.py",
        "store_jobstart.py",
        "store_jobwriter.py",
        "store_kv.py",
        "store_live.py",
        "store_load.py",
        "store_load_more.py",
        "store_merge.py",
        "store_messages.py",
        "store_migrate.py",
        "store_names.py",
        "store_off.py",
        "store_older.py",
        "store_pagerows.py",
        "store_paused.py",
        "store_people.py",
        "store_plans.py",
        "store_public.py",
        "store_quiet.py",
        "store_repos.py",
        "store_routes.py",
        "store_slots.py",
        "store_spool.py",
        "store_spoolhand.py",
        "store_starts.py",
        "store_sums.py",
        "store_taskrows.py",
        "store_tasks.py",
        "store_version.py",
        "tasks.py",
        "termalias.py",
        "termback.py",
        "termdelete.py",
        "termforget.py",
        "termrename.py",
        "termrepos.py",
        "traceon.py",
        "watch_cursor.py",
        "webapproval.py",
        "webask.py",
        "webpeople.py",
        "webterm_control.py",
    }
