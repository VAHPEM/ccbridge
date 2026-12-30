# -*- coding: utf-8 -*-
"""The questions `store_jobs`, `store_holds` and `store_jobstart` ask of the tables: each is one function here, so that behind the door
(`store_door`) a caller keeps its round's looks and asks the core only for what changed. Nothing here writes."""
from . import orch_ident, store, store_door_client, store_door_rights, store_people, store_tasks

# whose a job is says its row: the document of one that went along with a plan (`give`) still names who made it
DOC = ("j.id, j.version, j.ended IS NOT NULL AS over, (j.doc || jsonb_build_object('status', j.state) || CASE WHEN j.doc ? 'person' "
       "THEN jsonb_build_object('person', j.person) ELSE '{}' END)::text AS doc, j.result::text AS result")
# its task is hidden, or its repository is another person's private one
AWAY = "(t.hidden_at IS NOT NULL OR NOT " + store_people.sees_sql("coalesce(t.repo, j.doc->>'repo_id')") + ")"
OWN = store_people.sees_sql("j.doc->>'repo_id'")
HELD = ("SELECT h.resource, h.job_id, h.amount, coalesce(j.task_id, j.doc->>'task') AS task_id, j.host, " + AWAY + " AS away "
        "FROM holds h JOIN jobs j ON j.id = h.job_id LEFT JOIN tasks t ON t.id = j.task_id WHERE j.ended IS NULL ORDER BY h.resource, h.at, h.job_id")
RESOURCES = "SELECT name, capacity, unit, grp FROM resources ORDER BY name"
# the live rows of a machine that hold the tree or a wanted resource, or all of them once no slot is left
IN_THE_WAY = """SELECT j.id, j.version FROM jobs j WHERE j.host = %(host)s AND j.ended IS NULL AND j.state <> 'queued' AND (j.cwd = %(cwd)s
  OR EXISTS (SELECT 1 FROM holds h JOIN resources r ON r.name = h.resource WHERE h.job_id = j.id AND (r.name = ANY(%(names)s) OR r.grp = ANY(%(names)s)))
  OR (SELECT count(*) FROM jobs a WHERE a.ended IS NULL AND a.state <> 'queued') >= (SELECT sum(slots) FROM people))"""


def _viewed(sql, **more):
    return store_tasks.rows(sql, dict(more, person=store_people.viewer()))


def documents(ids):
    return store_tasks.rows(f"SELECT {DOC} FROM jobs j WHERE j.id = ANY(%(ids)s)", {"ids": ids})


def listed():
    """[{id, version, over, near, away}] of the jobs on the caller's lists, and of each that runs, whoever's: it takes its slot and its holds.
    `near`: a round will ask for it. `away`: on none of the caller's lists all the same (`store_holds.away`)."""
    return _viewed("SELECT j.id, j.version, j.ended IS NOT NULL AS over, (j.ended IS NULL OR t.id IS NOT NULL AND t.ended IS NULL OR "
                   f"j.ended > now() - interval '2 days') AS near, (j.ended IS NULL OR t.id IS NULL) AND {AWAY} AS away FROM jobs j LEFT JOIN tasks t ON t.id = j.task_id "
                   f"WHERE (j.ended IS NULL OR t.id IS NULL OR t.hidden_at IS NULL AND {store_people.sees_sql('t.repo')}) ORDER BY j.id COLLATE \"C\"")


def known(ids):
    return store_tasks.rows("SELECT id FROM jobs WHERE id = ANY(%(ids)s)", {"ids": ids})


def live():
    return store_tasks.rows(f"SELECT {DOC} FROM jobs j WHERE j.ended IS NULL AND j.state <> 'queued' ORDER BY j.id COLLATE \"C\"")


def by_meta(key, value):
    return store_tasks.rows(f"SELECT {DOC} FROM jobs j WHERE {'j.state' if key == 'status' else 'j.doc->>%(k)s'} = %(v)s ORDER BY j.id COLLATE \"C\"",
                            {"k": key, "v": value})


def since(at, billing):
    return store_tasks.rows(f"SELECT {DOC} FROM jobs j WHERE (j.ended IS NULL OR j.ended >= to_timestamp(%(at)s)) "
                            "AND (%(b)s::text IS NULL OR j.doc->>'billing' = %(b)s) ORDER BY j.id COLLATE \"C\"", {"at": at, "b": billing})


def seen_since(at):
    """`since` for the reader's lists, and whose each job is: none of a hidden task or in a private repository of somebody else, by its task's
    repository, its own `repo_id`, or, when it names neither, its folder."""
    return _viewed(f"SELECT {DOC}, j.person FROM jobs j LEFT JOIN tasks t ON t.id = j.task_id WHERE (j.ended IS NULL OR j.ended >= to_timestamp(%(at)s)) "
                   f"AND NOT {AWAY} AND {OWN} AND (coalesce(t.repo, j.doc->>'repo_id') IS NOT NULL OR NOT EXISTS ("
                   "SELECT 1 FROM repos p WHERE p.person <> %(person)s AND (j.cwd = p.path OR starts_with(j.cwd, p.path || '/')))) "
                   "ORDER BY j.id COLLATE \"C\"", at=at)


def bare(at):
    return _viewed(store_people.bare_sql(), at=at, host=store.host())


def last_starts(ids):
    return store_tasks.rows("SELECT task_id, extract(epoch FROM max(claimed))::float8 AS at FROM jobs WHERE task_id = ANY(%(ids)s) AND claimed IS NOT NULL "
                            "GROUP BY 1", {"ids": ids})


def touched(jid):
    return store_tasks.rows("SELECT extract(epoch FROM greatest(created, claimed, now_at, ended))::float8 AS at FROM jobs WHERE id = %(id)s", {"id": jid})


def linked(runs):
    """The jobs of these beacon runs, and those of a run or session that has a job without an end."""
    keys = "beacon_run", "session_id"
    without_end = "j.doc->>'{0}' IN (SELECT o.doc->>'{0}' FROM jobs o WHERE o.doc->>'ended_ts' IS NULL)".format
    return store_tasks.rows(f"SELECT {DOC} FROM jobs j WHERE j.doc->>'beacon_run' = ANY(%(runs)s) OR {' OR '.join(map(without_end, keys))} "
                            "ORDER BY j.id COLLATE \"C\"", {"runs": runs})


# --- holds -------------------------------------------------------------------------------------------------------------
def held():
    return _viewed(HELD)


def away():
    """For a caller or a core of the version before, whose `listed` does not say it."""
    return _viewed(f"SELECT j.id FROM jobs j LEFT JOIN tasks t ON t.id = j.task_id WHERE (j.ended IS NULL OR t.id IS NULL) AND {AWAY}")


def closed():
    """`store_people.CLOSED` for whom this thread reads."""
    return _viewed(f"SELECT {store_people.CLOSED} AS closed")[0]["closed"]


def resources():
    return store_tasks.rows(RESOURCES)


def holds_of(jid):
    return store_tasks.rows("SELECT resource, amount FROM holds WHERE job_id = %(id)s ORDER BY 1", {"id": jid})


def in_the_way(cwd, names):
    """[{id, version}] of those that keep a new job from its tree, its holds or a slot; only the caller's own: whether another
    person's job is dead is for that person to say."""
    who = store_door_rights.acting() or orch_ident.person()
    return store_tasks.rows(IN_THE_WAY + " AND j.person = %(person)s",
                            {"host": store.host(), "cwd": cwd, "names": names, "person": who})


def up(wait):
    """The server answers, within `wait` s; else StoreError."""
    with store.reader(min(wait, store.WAIT) if store_door_rights.acting() else wait) as r:
        return bool(r.one("SELECT 1 AS up"))


store_door_client.wrap(globals())
