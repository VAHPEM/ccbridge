# -*- coding: utf-8 -*-
"""The questions `store_board` and `store_names` ask of the tables, each a function: a page that a command or the terminal server builds behind
the door (`store_door`) keeps its looks there and asks the core for the rows. Nothing here writes."""
from . import store, store_door_client, store_people, store_tasks

NAMES = "names"                     # the row in `counters` that counts the changes of the names


# --- tasks and plans ---------------------------------------------------------------------------------------------------
def of_run(run):
    """The ids of the tasks whose beacon run has the folder's name `run`, or that are called so."""
    return [r["id"] for r in store_tasks.rows("SELECT id FROM tasks WHERE id = %(run)s OR right(beacon_run, length(%(run)s) + 1) = '/' || %(run)s",
                                              {"run": run})]


def books():
    return store_tasks.rows("SELECT owner, max(id) AS last, count(*) AS n, extract(epoch FROM max(at))::float8 AS at FROM notes WHERE book = 'decisions' "
                            "GROUP BY owner")


def marks():
    return store_tasks.rows("SELECT DISTINCT ON (task_id, step) task_id, step, doc FROM decisions ORDER BY task_id, step, rev DESC")


def needs():
    return store_tasks.rows("SELECT id, doc -> 'review_need' AS need FROM tasks WHERE doc ? 'review_need'")


def whole_books(book, owners):
    """[{owner, body}] of the books `book` ("decisions", "progress") of these tasks."""
    return store_tasks.rows("SELECT owner, string_agg(body, '' ORDER BY id) AS body FROM notes WHERE book = %(b)s AND owner = ANY(%(o)s) GROUP BY owner",
                            {"b": book, "o": owners})


def newest_texts(name, owners):
    return store_tasks.rows("SELECT DISTINCT ON (owner) owner, body FROM texts WHERE name = %(n)s AND owner = ANY(%(o)s) ORDER BY owner, rev DESC",
                            {"n": name, "o": owners})


def written():
    """[{owner, texts, notes}]: numbers that grow with each text and note."""
    return store_tasks.rows(
        "SELECT owner, max(n) FILTER (WHERE t) AS texts, max(n) FILTER (WHERE NOT t) AS notes FROM (SELECT owner, sum(rev) AS n, true AS t FROM texts "
        "GROUP BY owner UNION ALL SELECT owner, max(id), false FROM notes GROUP BY owner) x GROUP BY owner")


# --- events ------------------------------------------------------------------------------------------------------------
def merges(repos):
    return store_tasks.rows("SELECT repo, at, text FROM events WHERE kind = 'merge' AND from_role = 'merge_queue' AND repo = ANY(%(r)s) ORDER BY id", {"r": repos})


def said(since, kinds):
    """The `ccbridge log` lines of `kinds` (a task's own question, `ask-ve`, is in its document), oldest first; a line's time is whole seconds."""
    return store_tasks.rows(
        "SELECT e.id, e.kind, floor(extract(epoch FROM e.at))::float8 AS at, e.actor, e.text, e.closed_at IS NULL AS open, coalesce(e.task_id, e.plan_id) "
        "AS about, coalesce(r.path, e.repo) AS path FROM events e LEFT JOIN repos r ON r.key = e.repo WHERE e.kind = ANY(%(kinds)s) "
        "AND e.at >= to_timestamp(%(since)s) AND NOT starts_with(coalesce(e.ref, ''), 'ask:') "
        f"AND {store_people.sees_sql('e.repo')} AND (e.repo IS NOT NULL OR coalesce(e.person, %(person)s) = %(person)s) "
        "AND NOT EXISTS (SELECT 1 FROM tasks t WHERE t.id IN (e.task_id, e.plan_id) AND NOT "
        f"(t.hidden_at IS NULL AND {store_people.sees_sql('t.repo')})) ORDER BY e.id",
        {"kinds": kinds, "since": since, "person": store_people.viewer()})


# --- names -------------------------------------------------------------------------------------------------------------
def _me():
    return store_tasks._now.who or store_people.me(store_tasks._Rows())


def names(everybody):
    """[{item_id, doc}]; without the items of a private repository of somebody else, unless `everybody`."""
    mine = "true" if everybody else f"NOT EXISTS (SELECT 1 FROM tasks t WHERE t.id = names.item_id AND NOT ({store_people.sees_sql('t.repo')}))"
    return store_tasks.rows(f"SELECT item_id, doc::text AS doc FROM names WHERE {mine} ORDER BY item_id", None if everybody else {"person": _me()})


def names_stamp():
    """`store_names.stamp`."""
    at, who = store.place(), _me()
    r = store_tasks.rows("SELECT (SELECT next FROM counters WHERE name = %(n)s) AS n, (SELECT string_agg(key, ' ' ORDER BY key) FROM repos WHERE "
                         "person <> %(who)s) AS shut, (SELECT oid::text FROM pg_database WHERE datname = current_database()) AS db, "
                         "pg_postmaster_start_time()::text AS up", {"n": NAMES, "who": who})[0]
    return at["run"], at["db"], who, r["db"], r["up"], r["n"], r["shut"]


def plan_states(ids, keys):
    """[{id, a column for each key of the document}] of those of `ids` that are on this person's lists."""
    return store_tasks.rows("SELECT id, doc FROM (SELECT id, (SELECT jsonb_object_agg(k, doc ->> k) FROM unnest(%(keys)s::text[]) k) AS doc FROM tasks "
                            f"WHERE id = ANY(%(ids)s) AND {store_tasks.SHOWN}) x", {"ids": ids, "keys": keys, "person": _me()})


store_door_client.wrap(globals())
