# -*- coding: utf-8 -*-
"""Every place in the code that creates, changes or removes a file is behind the freeze of `store import` (`store_freeze.write`, or `jobs.locked`, which holds it),
or is named here with the reason why it need not be: a new write path cannot be forgotten (docs/design/STORE.md 4)."""
import ast
import fnmatch
import pathlib
import re

import pytest

from test_store_inventory import file_names, rows, sources, write_calls

BEHIND = re.compile(r"(^|\.)(store_freeze\.write|jobs\.locked)$|^locked$")
SAFE_CALLS = {"write_json", "put_text", "write_private"}                  # behind it themselves; `write_json` is found by the scan
REMOVE = {"unlink", "rmtree", "rmdir", "touch", "truncate", "ftruncate"}

# Whole modules: they write nothing a table holds.
MODULES = {
    "term/ goes on during a freeze": "term* ptyhost",
    "the desktop window's own folder `app/`, which goes on during a freeze": "cli_app deskapp",
    "what the board server says about itself (`graph-server.*`, `run/`), which goes on during a freeze": "boardserver store_door_end",
    "the way in and the freeze itself": "store_freeze store_import store_export store_files store_off",
    "outside CCBRIDGE_HOME: units, desktop files, browser pages, a login in memory": "autostart_linux autostart_timers cli_autostart cli_frozen cli_term deskapp_install box_login",
    "macOS windows: scripts that run and their answers": "macos/windows macos/winstart view",
    "a test run's own folders": "testenv testenv_broker testenv_files testenv_server testenv_setup",
    "the core in an account of its own (STORE.md 5.1): its programs, its pack, git's copies and bundles, `update.json`; `move` and `join` are the freeze's own steps":
        "factory_core factory_move factory_update factory_repo mergeq_bare mergeq_hand",
    "the store's own server, programs and spool (`store/`, `spool/`): they take rows, no old file": "cli_store store_spool store_intake store_brake store_public store_backup store_drill store_older store_spoolhand",
}
# `module.function`: each writes only a file whose fate is `file` or `dropped` (its names are checked against section 1), or a temporary one.
FUNCTIONS = {
    "a lock held for a process's life or across a start": """boardsock._lock boardsock.listen eureka_guard.guard_lock eureka_sched.lock jobkill.run
        mergeq.hold_runner_lock mergeq.runner_free mergeq_store.sign next_merge._slot next_step._open orch_headsup._locked_round overview_watch.lock
        recover._locked review_trees._alone resources.lock resources._race_hook stopall._flock""",
    "output of a child, a process's id, a log that must work without the store": """cli_read.read_command cli_read.cmd_read cli_read._failed graphserver.open_log helper_read.new_file helper_read.finish helper_read._drop
        jobbrake.note_start jobfind._spawn jobkill.log labside.start labside.stop mergeq.spawn mergeq.prune_runs mergeq_outside._tests mergeq_outside._run mergeq_patch._suite next_merge._spawn
        orch_base.run_steps pause_step.detach plan_rule._spawn recover.spawn_boot runner.run_claude runner.run_beacon stopall_bg.spawn stopall_safe.spawn_driver""",
    "what a child or a verify reads by its path": """cli_jobs.cmd_run cli_jobs.cmd_beacon cli_jobs.cmd_resume handoff_wrap.wrap jobunit._take_back
        jobunit._hand_over jobunit._clear orch_review._copy orch_review.stable_checker orch_review.review_new orch_tasks.start_task
        reqbg_proc.make_gate review_need.pre_tree review_snap.take review_snap.drop review_trees.keep worker_sandbox.write_worker_settings""",
    "a working tree or a temporary folder": """merge_checks._drop joinmerge._undo_half merge_own._merged mergeq_patch.drop_worktree mergetry._as_finish mergetry._with_rules
        next_back._start next_merge._start orch_finish.teardown orch_vlint._drop reader.run review_need._rebuild review_need.tree_of
        small_path.keep_and_reset small_path._open_nested review_trees._delete review_trees.again review_trees.take worktree.link worktree.unlink_links tasks.as_file""",
    "an API job's own folder with its relay's socket and token (fate `file`), gone with the job": "api_relay.sweep api_relay.stop api_relay_server.main",
    "`--out`: a new file the caller names, never one that is there (mode `x`)": "cli_reader.cmd_reader",
    "a server's own socket, taken away when it is told to end": "graphserver.finish",
    "a hook's own record":"launchlog._before launchlog._after launchlog.prune launchlog.append",
    "a worker's inbox file, moved into place after a write behind the freeze": "logs.set_now jobsays.put_idea jobhand.put",
    "its own temporary file, after a write that failed": "eureka_store.write_file",
    "a link in the folder of a Claude account, which goes on during a freeze": "accounts._link",
    "called only behind the freeze (`askq_file.unfrozen` in a pane's hook, which cannot import ccbridge; `store_freeze.write` elsewhere)": """askq_file.write
        askq_file.remove askq_file.locked""",
    "the freeze's own lock, for that hook": "askq_file.unfrozen",
    "the terminal": "askq._confirm",
    "this machine's id": "repoid_rows.keep_machine",
    "beacon's coach folder": "cli_ledger._drop_record",
    "called only under a write that is behind the freeze": "orch_comm._rotate",
    "takes back what it made itself when a start failed; the import looks again and says so": """orch_plans.create_plan orch_reqtasks.first_start
        tasks.drafting store_jobstart.begin_row store_jobs._given_up""",
}
UNDER = {"orch_comm._rotate"}


def sites(text):
    """{function: [lines]} of the writes in a module that are not behind the freeze."""
    tree, out = ast.parse(text), {}
    behind = [(n.lineno, n.end_lineno) for n in ast.walk(tree) if isinstance(n, ast.With)
              and any(isinstance(i.context_expr, ast.Call) and BEHIND.search(ast.unparse(i.context_expr.func)) for i in n.items)]
    functions = [(n.lineno, n.end_lineno, n.name) for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    safe, found = set(), set(write_calls(tree))
    for n in ast.walk(tree):
        if isinstance(n, ast.Call):
            name = n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")
            if name in SAFE_CALLS:
                safe.add(n.lineno)
            elif name in REMOVE or name == "remove" and getattr(getattr(n.func, "value", None), "id", "") == "os":
                found.add(n.lineno)
    for line in sorted(found - safe):
        if not any(a <= line <= b for a, b in behind):
            out.setdefault(max((f for f in functions if f[0] <= line <= f[1]), default=(0, 0, "-"))[2], []).append(line)
    return out


def allowed():
    return {name for names in FUNCTIONS.values() for name in names.split()}


def whole(module):
    return any(fnmatch.fnmatchcase(module, m) for names in MODULES.values() for m in names.split())


def test_every_write_is_behind_the_freeze_or_named_here():
    found = {f"{m}.{f}": lines for m, text in sources().items() if not whole(m) for f, lines in sites(text).items()}
    missing = {k: v for k, v in found.items() if k not in allowed()}
    assert not missing, f"not behind `store_freeze.write`: {missing}"
    assert not allowed() - set(found), f"named here, but there is no such write: {allowed() - set(found)}"


def test_the_guard_sees_every_module_of_both_folders():
    code = pathlib.Path(__file__).resolve().parent.parent / "ccbridge"
    assert set(sources()) == {p.relative_to(code).with_suffix("").as_posix() for d in (code, code / "macos") for p in d.glob("*.py")}
    assert not list(code.glob("*/*/*.py")) and {p.parent.name for p in code.glob("*/*.py")} <= {"macos"}, "a new folder of code: `sources` does not see it"
    for names in MODULES.values():
        for m in names.split():
            assert any(fnmatch.fnmatchcase(k, m) for k in sources()), f"{m}: no such module"


def test_no_exception_names_a_file_that_a_table_holds():
    names = {"table": set(), "file": set()}
    for r in rows():
        for p in re.findall(r"`([^`]+)`", r[0]):
            names["table" if r[6].startswith("table") else "file"].add(re.sub(r"<[^>]*>", "*", p).split("/")[-1])
    tables = names["table"] - names["file"]
    # they name it to read or to copy it: a review's copies, a folder's reports
    reads = {"cli_jobs.cmd_run", "cli_jobs.cmd_resume", "cli_jobs.cmd_beacon", "orch_tasks.start_task", "orch_review.review_new", "handoff_wrap.wrap", "orch_review._copy", "review_snap.take", "review_need.pre_tree", "eureka_store.write_file"}
    for m, text in sources().items():
        for n in ast.walk(ast.parse(text)):
            if isinstance(n, ast.FunctionDef) and f"{m}.{n.name}" in allowed() - UNDER - reads:
                assert not set(file_names(n)) & tables, (m, n.name, set(file_names(n)) & tables)


@pytest.mark.parametrize("text", [
    "def f(p):\n    p.write_text('x')\n",
    "def f(p):\n    with open(p, 'a') as fh:\n        fh.write('x')\n",
    "import os\ndef f(p):\n    os.unlink(p)\n",
    "import os\ndef f(p, q):\n    with something.else_():\n        os.replace(p, q)\n",
    "def f(p):\n    with store_freeze.write(p):\n        pass\n    p.write_text('x')\n",
])
def test_the_guard_finds_a_new_write(text):
    assert list(sites(text)) == ["f"]


def test_the_guard_passes_what_is_behind():
    assert not sites("import os\ndef f(p):\n    with store_freeze.write(p), open(p, 'a') as fh:\n        fh.write('x')\n")
    assert not sites("def f(p):\n    with jobs.locked(p):\n        p.unlink()\n")
    assert not sites("def f(p):\n    jobs.write_json(p, {})\n    store_freeze.put_text(p, 'x')\n")


def test_a_store_transaction_that_writes_is_behind_the_freeze():
    """A transaction of the writing role is opened in two places, both behind it: `store.py` and the runners' writer. The door looks up who runs a job in one that the server lets write nothing."""
    def calls(text):
        return [n for n in ast.walk(ast.parse(text)) if isinstance(n, ast.Call) and ast.unparse(n.func).split(".")[-1] == "_transaction"
                and n.args and ast.unparse(n.args[0]) == "'factory'"]
    found = {m: len(calls(text)) for m, text in sources().items() if calls(text)}
    assert found == {"store": 1, "store_jobwriter": 1, "store_door_runner": 1}
    assert re.search(r'_transaction\("factory"\) as tx:[^\n]*\n +tx\.run\("SET TRANSACTION READ ONLY"\)', sources()["store_door_runner"])
    assert "store_freeze.around(_transaction(" in sources()["store"]
    assert "with store_freeze.write(), store._transaction(" in sources()["store_jobwriter"]
