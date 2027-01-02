# -*- coding: utf-8 -*-
"""Store: what the database itself refuses, to whom, and who may read its passwords (docs/core/spec/store.md, "Rules of the data", "Security")."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import storekit  # noqa: E402
import world  # noqa: E402
from marks import checks, differs  # noqa: E402

CORE = "factory"


def working(w, title="Alpha", *options):
    t, _ = w.new(title, *options)
    w.working(t)
    return t, w.jobs_of(t)[0]["id"]


def refused(w, statement, role=CORE):
    said = storekit.as_role(w, role, statement)
    assert said is not None, f"taken with the rights of {role}: {statement}"
    return said


@checks("STORE-14", "STORE-15", "STORE-17")
def test_what_was_written_stays_and_a_job_stays_its_person():
    with world.World(config={"queue_round": "off"}) as w:
        t, job = working(w)
        w.sql(f"INSERT INTO notes (owner, book, at, actor, body) VALUES ('{t}', 'b', now(), 've', 'as written')")
        for statement in ("UPDATE notes SET body = 'other'", "DELETE FROM notes", "UPDATE texts SET body = 'other'", "DELETE FROM texts"):
            refused(w, statement)
        assert w.sql("SELECT body FROM notes WHERE book = 'b'") == [{"body": "as written"}]
        refused(w, "UPDATE events SET text = 'other'")
        w.person("bo")
        refused(w, f"UPDATE jobs SET person = 'bo' WHERE id = '{job}'")
        assert w.sql(f"SELECT person FROM jobs WHERE id = '{job}'") == [{"person": "ve"}]


@differs("STORE-15", "store", "taken with the rights of")
def test_an_event_is_closed_only_once():
    with world.World(config={"queue_round": "off"}) as w:
        working(w)
        first = w.sql("SELECT min(id) AS id FROM events WHERE closed_at IS NULL")[0]["id"]
        assert storekit.as_role(w, CORE, f"UPDATE events SET closed_at = now(), closed_by = 'one' WHERE id = {first}") is None
        refused(w, f"UPDATE events SET closed_by = 'another' WHERE id = {first}")


@checks("STORE-16", "STORE-10")
def test_the_end_of_a_task_closes_what_was_open_for_it():
    with world.World(config={"max_parallel": 1, "queue_round": "off"}) as w:
        working(w)
        b, _ = w.queued("Beta")
        w.cc("task", "ask-ve", b, "which way?")
        w.cc("task", "ask-ve", b, "which colour?")
        asked = f"SELECT count(*) FILTER (WHERE closed_by IS NULL) AS open, count(*) AS all FROM events WHERE task_id = '{b}' AND kind IN ('question', 'needs-ve', 'proposal')"
        assert w.sql(asked) == [{"open": 2, "all": 2}]
        w.cc("task", "abandon", b, "--why", "not needed")
        assert w.sql(asked) == [{"open": 0, "all": 2}]
        odd = w.sql("SELECT id FROM tasks WHERE (state IN ('done', 'abandoned')) <> (ended IS NOT NULL) UNION "
                    "SELECT id FROM jobs WHERE (state IN ('queued', 'starting', 'running')) = (ended IS NOT NULL)")
        assert odd == []


@differs("STORE-10", "store", "taken with the rights of")
def test_an_end_that_does_not_fit_the_state_is_refused():
    with world.World(config={"max_parallel": 1, "queue_round": "off"}) as w:
        t, job = working(w)
        refused(w, f"UPDATE tasks SET ended = now() WHERE id = '{t}'")
        refused(w, f"UPDATE jobs SET ended = now() WHERE id = '{job}'")


@differs("STORE-9", "store", "taken with the rights of")
def test_a_state_that_no_table_knows_is_refused():
    with world.World(config={"queue_round": "off"}) as w:
        t, _ = working(w)
        refused(w, f"UPDATE tasks SET state = 'runing' WHERE id = '{t}'")


@checks("STORE-53")
def test_the_role_for_reading_sees_no_key_and_no_runner():
    with world.World(config={"queue_round": "off"}) as w:
        working(w)
        for column in ("spool_key", "runner_pid", "runner_start"):
            assert "permission denied" in refused(w, f"SELECT {column} FROM jobs", "factory_read")
        assert storekit.as_role(w, "factory_read", "DO $$ BEGIN PERFORM id, state FROM jobs; END $$") is None


@checks("STORE-54")
def test_the_roles_for_reading_and_for_the_door_change_no_rule():
    with world.World(config={"queue_round": "off"}) as w:
        for role in ("factory_read", "factory_door"):
            refused(w, "ALTER TABLE tasks DISABLE TRIGGER task_over", role)
            refused(w, "DROP TRIGGER task_over ON tasks", role)
        refused(w, "DROP TRIGGER task_over ON tasks", CORE)


@differs("STORE-54", "store", "taken with the rights of")
def test_the_core_s_role_changes_no_rule():
    with world.World(config={"queue_round": "off"}) as w:
        refused(w, "SET ROLE factory_owner; ALTER TABLE tasks DISABLE TRIGGER task_over")


@checks("STORE-51")
def test_a_password_file_that_others_may_read_is_refused_by_its_name():
    with world.World(config={"max_parallel": 1, "queue_round": "off"}) as w:
        working(w)
        b, _ = w.queued("Beta")
        p = w.path(world.STATE + "/store/factory.pass")
        secret = p.read_text().strip()
        p.chmod(0o644)
        r = w.cc("task", "hold", b, "card", code=1)
        assert "factory.pass" in r.err + r.out and secret not in r.err + r.out, r
        p.chmod(0o600)
        w.cc("task", "hold", b, "card")


@checks("STORE-52")
def test_a_copied_state_folder_is_refused():
    with world.World(config={"max_parallel": 1, "queue_round": "off"}) as w:
        working(w)
        t, _ = w.queued("Beta")
        w.sh(f"cp -a {world.STATE} {world.TOP}/copy")
        before = w.sql("SELECT count(*) AS n FROM events")
        r = w.cc("task", "abandon", t, "--why", "in the copy", code=1, env={"CCBRIDGE_HOME": world.TOP + "/copy"})
        assert "server.json" in r.err, r
        w.cc("log", "--kind", "decision", "from the copy", code=None, env={"CCBRIDGE_HOME": world.TOP + "/copy"})
        assert w.sql("SELECT count(*) AS n FROM events") == before
