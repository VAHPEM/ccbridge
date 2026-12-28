# -*- coding: utf-8 -*-
"""For the tests of the store's door (`store_door`): a home whose config has it on, and the core's side of it in a thread of this process.

A second account cannot exist in the suite. `store_door._peer`, the one function that asks the kernel who calls, is replaced to stand for one
(`calls_as`); part 3 of step 10 repeats those tests with two real accounts in a throwaway machine."""
import contextlib
import functools
import inspect
import json
import os
import sys
from unittest import mock

from ccbridge import (mergeq, mergeq_run, orch_ident, store, store_door, store_door_client, store_door_switch, store_door_worker, store_jobrun, store_jobs,
                      store_merge, store_tasks)


_BREAKS = "it breaks the line to the server inside the core, which then settles it; `test_store_door_failures` breaks the door's own line"
_OTHERS = "it turns this process into another person's and changes what is not theirs: refused at the door, `test_store_door_rights`"
_SQL = "it runs SQL in the transaction of a caller: refused at the door, `test_store_door`"
_SAME = "it replaces a function of the store and counts or breaks it; here the core runs in the same process, so its calls are met too"
_FIRST = "it wants the caller's function to run once, under the row's lock; at the door it runs without one and again when the row changed, `test_store_door`"
_ELSE = "its doctor row asks nothing of the store: nothing would go through the door"
NOT_THROUGH_THE_DOOR = {            # tests that `STORE_TESTS_DOOR=1` leaves out, each with what covers it there
    "test_store_jobs_recover_recover_doctor_one_line_per_unchecked_hold": _ELSE,
    "test_store_person_service_a_stop_and_a_restart_leave_the_terminals": "it opens a door of its own, with the core's look for workers: it goes through the door in every setting",
    "test_store_open_an_undone_rename_puts_everything_back": _BREAKS,
    "test_store_people_a_rename_whose_commit_answer_is_lost": _BREAKS,
    "test_store_log_quiet_a_saved_line_is_not_reported_as_failed": _BREAKS,
    "test_store_tasks_core_done_closes_only_ones_own_plans_line": _OTHERS,
    "test_store_tasks_core_a_plans_task_belongs_to_the_plans_owner": _OTHERS,
    "test_store_tasks_core_anothers_private_repository_is_closed": _OTHERS,
    "test_with_the_store_on_a_job_without_a_task_is_its_rows_persons": _OTHERS,
    "test_store_messages_two_people_with_a_pane_of_the_same_number": _OTHERS,
    "test_store_messages_two_people_and_what_each_watch_printed": _OTHERS,
    "test_private_pages_answer_403_and_no_list_names_them": _OTHERS,
    "test_private_pages_while_the_store_is_away": _OTHERS,
    "test_store_delete_whose_hiding_was_saved_without_an_answer_shows_its_tasks": _SAME,
    "test_the_earliest_marker_names_the_plan_and_a_poll_reads_none": _SAME,
    "test_the_pane_waits_under_the_guards_lock_and_opens_once_the_wiring_is_gone": _SAME,
    "test_store_kv_a_new_key_is_locked_too": _FIRST,
    "test_adopt_race_one_winner": _SAME,
    "test_store_eureka_rows_a_number_is_never_given_again": "a folder's number moves the counter on: at the door a counter goes one step, `test_next_id`",
    "test_store_log_quiet_ccbridges_own_lines_are_events_of_ccbridge": "ccbridge speaks itself: at the door that is the caller's voice, `test_system_voice`",
    "test_person_sets_shows_and_clears": _OTHERS,
    "test_person_changes_only_its_own_record": _OTHERS,
    "test_person_refuses": _OTHERS,
    "test_author_is_the_person_of_the_plan": _OTHERS,
    "test_an_owners_pane_is_of_the_person_in_its_name": _OTHERS,
    "test_askq_given_plan_keeps_every_question": _OTHERS,
    "test_askq_plan_given_back_asks_nothing_twice": _OTHERS,
    "test_askq_plan_passed_on_twice_asks_nothing_again": _OTHERS,
    "test_store_holds_claim_other_code_cannot_pass_the_capacity_either": _SQL,
}

_PAGES = "a page's build: the board is the core and goes to the server itself"
_IMPORT = "`store import` and what it reads: the administrator's, with the password"
_OFF = "`store off` and the way back: the administrator's, with the password; that it closes the door: `test_store_door_off`"
_BACKUP = "the backup and its trial: the administrator's, with the password"
CORE_FILES = {                      # files whose code under test is the core's own work, so they stay on the direct way with `STORE_TESTS_DOOR=1`
    "test_store_backup": _BACKUP, "test_store_import_command": _IMPORT, "test_store_import_crash": _IMPORT, "test_store_import_load": _IMPORT, "test_store_import_people": _IMPORT,
    "test_store_import_rules": _IMPORT, "test_store_import_trip": _IMPORT, "test_store_import_unlisted": _IMPORT,
    "test_store_jobs_units": "a job's runner in its unit: its process goes both ways: `test_store_door_runner_*`",
    "test_pgstore_cli": "`ccbridge store ...`: the administrator's, with the password",
    "test_store_client": "the connections, transactions and roles of the core itself",
    "test_store_holds_migrate": "`store migrate`: the administrator's, with the password",
    **{f"test_store_off_{n}": _OFF for n in ("again", "crash", "flow", "refuse", "review", "review2")},
    "test_store_spool": "a runner's spool and how the core takes it in: part 2 of step 10",
    "test_store_migrate": "`store migrate`: the administrator's, with the password",
    "test_approvals_schema": "`store migrate`: the administrator's, with the password",
    "test_approvals_queue": "the queue's own process and the core's rows",
    "test_approvals_command": "the command as a process of its own",
    "test_approvals_page": "the page and the board's click, in its own server",
    "test_approvals_who": "the board's click, in its own server; the door has tests of its own there",
    "test_people_act": "the administrator's click, answered by the board itself: the board is the core",
    "test_people_edges": "the board's own work: the click under the lock, the host's file and /sys",
    "test_people_page": _PAGES, "test_people_who": _PAGES,
    "test_store_pages_cost": _PAGES, "test_store_pages_live": _PAGES, "test_store_pages_same": _PAGES, "test_store_pages_same_rows": _PAGES,
    "test_store_pages_seen": _PAGES, "test_web_clicks": _PAGES,
}
WENT = {}                           # a caller's test file -> the calls that came to the door from its tests, once one of them has a database


def file_now():
    """The file of the test that runs now, by pytest's own variable."""
    return os.path.basename(os.environ.get("PYTEST_CURRENT_TEST", "").partition("::")[0]).removesuffix(".py")


def wanted():
    """This test's flows go through the door: the setting asks for it, and its file is a caller's."""
    f = file_now()
    return os.environ.get("STORE_TESTS_DOOR") == "1" and f.startswith("test_") and not f.startswith("test_store_door") and f not in CORE_FILES


def has_database():
    """A test makes a database (`store_cluster.Database`): from now on its file has to send something to the door."""
    if wanted():
        WENT.setdefault(file_now(), 0)


def left_out(name):
    """Skips the test `name` when it is one that means nothing at the door."""
    if wanted() and name in NOT_THROUGH_THE_DOOR:
        import pytest
        pytest.skip(f"door: {NOT_THROUGH_THE_DOOR[name]}")


def cut():
    """The core has no idle connection left: a test that closes its own means the server went away."""
    while store_door._pool:
        for c in store_door._pool.pop().values():
            c.close()


def restarted():
    """The database's server was away (`store_both.down`): what comes back counts as started anew."""
    cut()
    _starts[0] += 1


_starts = [0]


def never_went():
    """Files of a caller's tests that had a database and sent nothing to the door: they fell back to the direct way."""
    return sorted(f for f, n in WENT.items() if not n)


@contextlib.contextmanager
def counted(f):
    """What comes to the door is counted for the test file `f`."""
    real, epoch = store_door._listed, store_door._epoch_of

    def listed(*args):
        WENT[f] += 1
        return real(*args)

    def epoch_of(connections):
        return {k: f"{v} {_starts[0]}" for k, v in epoch(connections).items()}
    WENT.setdefault(f, 0)
    with mock.patch.object(store_door, "_listed", listed), mock.patch.object(store_door, "_epoch_of", epoch_of):
        yield


def through(db, home):
    """`db`, whose home `home` has the store on: the door is open for this process and its children until `db.drop()`."""
    set_door(home, "on")
    way = everywhere(home)
    way.__enter__()
    drop = db.drop

    def closes():
        db.drop = drop
        try:
            way.__exit__(None, None, None)
        finally:
            drop()
    db.drop = closes
    return db


def set_door(home, value):
    p = os.path.join(str(home), "config.json")
    with open(p, encoding="utf-8") as fh:
        cfg = json.load(fh)
    with open(p + ".new", "w", encoding="utf-8") as fh:
        json.dump(dict(cfg, door=value), fh)
    os.replace(p + ".new", p)


def name_self(job):
    """The row of `job` names this process as its runner, as whoever starts one names it. A command at the door cannot name itself."""
    with store_door_switch.core_thread():
        store_jobs.name_runner(job)


def second(db, pid="bo", name="Bo", account="bo"):
    """A second active person beside the first, whose row names this account."""
    import pwd
    me = pwd.getpwuid(os.getuid()).pw_name
    db.admin("UPDATE people SET account = %(a)s WHERE id = 've'", {"a": me})
    db.admin("INSERT INTO people (id, name, account, slots) VALUES (%(i)s, %(n)s, %(a)s, 0)", {"i": pid, "n": name, "a": account})


@contextlib.contextmanager
def opened(home, worker=False):
    """The door of `home`, open. `worker`: with the core's look for workers (this process may be one itself: a suite in the merge queue)."""
    set_door(home, "on")
    with contextlib.ExitStack() as stack:
        if not worker:
            stack.enter_context(mock.patch.object(store_door_worker, "check", lambda pid, person: None))
        door = store_door.start()
        assert door is not None
        try:
            yield door
        finally:
            store_door_client.drop()
            door.close()
            store.close()
            orch_ident.forget()


@contextlib.contextmanager
def calls_as(uid):
    """The kernel says that whoever connects from now on is the account `uid`."""
    store_door_client.drop()
    real = store_door._peer
    with mock.patch.object(store_door, "_peer", lambda sock: (real(sock)[0], uid)):
        try:
            yield
        finally:
            store_door_client.drop()


def _as_core(fn):
    @functools.wraps(fn)
    def run(*args, **kw):
        with store_door_switch.core_thread():
            return fn(*args, **kw)
    return run


@contextlib.contextmanager
def runners_are_core():
    """A job's runner and the merge queue's are processes of the core's in this part; the suite calls their functions in a process that is none."""
    with contextlib.ExitStack() as stack:
        for name, fn in list(vars(store_jobrun.Own).items()):
            if callable(fn):
                stack.enter_context(mock.patch.object(store_jobrun.Own, name, _as_core(fn)))
        stack.enter_context(mock.patch.object(store_jobrun, "begin", _as_core(store_jobrun.begin)))
        stack.enter_context(mock.patch.object(store_door_client, "as_runner", lambda job_id: None))      # the same process is the commands' too: `test_store_door_runner_*`
        for name in ("update", "change", "end"):
            fn = getattr(store_jobs, name)
            stack.enter_context(mock.patch.object(store_jobs, name, lambda job, *a, _fn=fn, **kw: (_as_core(_fn) if job.id in store_jobs._own else _fn)(job, *a, **kw)))
        for mod, names in ((mergeq_run, ("_work", "take")), (mergeq, ("claim_runner",)), (store_merge, ("claim", "release", "suite", "suite_runs"))):
            for name in names:
                stack.enter_context(mock.patch.object(mod, name, _as_core(getattr(mod, name))))
        writer = store.JobWriter
        for name in ("__init__", "job", "task", "event"):
            stack.enter_context(mock.patch.object(writer, name, _as_core(getattr(writer, name))))
        yield


def _by_a_test(real):
    """SQL that a test runs itself, to prepare or to look, is the administrator's; what ccbridge's code asks goes through the door."""
    def mine():
        if getattr(store_tasks._now.tx, "stands_for_tx", False):          # inside a block at the door: the test only stands in the way of ccbridge's call
            return False
        return os.path.dirname(sys._getframe(2).f_code.co_filename) == os.path.dirname(os.path.abspath(__file__))

    if inspect.isgeneratorfunction(real) or real is store.reader or real is store.Writer.transaction:
        @contextlib.contextmanager
        def direct(*args, **kw):
            with store_door_switch.core_thread(), real(*args, **kw) as tx:
                yield tx
    else:
        direct = _as_core(real)

    @functools.wraps(real)
    def run(*args, **kw):
        return (direct if mine() else real)(*args, **kw)
    return run


def _closes(real):
    @functools.wraps(real)
    def close():
        real()
        if os.path.dirname(sys._getframe(1).f_code.co_filename) == os.path.dirname(os.path.abspath(__file__)):
            cut()
    return close


@contextlib.contextmanager
def tests_are_core():
    with mock.patch.object(store, "close", _closes(store.close)), mock.patch.object(store, "reader", _by_a_test(store.reader)), mock.patch.object(store.Writer, "transaction", _by_a_test(store.Writer.transaction)), \
            mock.patch.object(store.Writer, "change", _by_a_test(store.Writer.change)), \
            mock.patch.object(store_tasks, "rows", _by_a_test(store_tasks.rows)), mock.patch.object(mergeq, "update", _by_a_test(mergeq.update)):
        yield


@contextlib.contextmanager
def everywhere(home):
    """For `STORE_TESTS_DOOR=1` (`conftest.store_db`): the door of `home` is open, and config `store` on means `door` on."""
    with mock.patch.object(store_door_worker, "check", lambda pid, person: None), \
            runners_are_core(), tests_are_core(), \
            mock.patch.object(store_door_switch, "switched", lambda cfg: cfg.get("store") == "on"), counted(file_now()):
        door = store_door.Door()
        try:
            yield
        finally:
            store_door_client.drop()
            door.close()
            orch_ident.forget()
