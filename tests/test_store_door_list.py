# -*- coding: utf-8 -*-
"""The list of the store's door (`store_door_list`, docs/design/STORE.md 3.2): every public function of a store module that writes is on it or among
its exceptions with a reason, what is listed as a read writes nothing, and each name is a function that is there."""
import ast
import importlib
import inspect
import pathlib
import re

import pytest

from ccbridge import store_door_list

CODE = pathlib.Path(__file__).resolve().parent.parent / "ccbridge"
SQL = re.compile(r"\s*(INSERT INTO|UPDATE\s*$|UPDATE \w+ SET|DELETE FROM|TRUNCATE|CREATE |ALTER |DROP |GRANT |REVOKE |COPY )")
OPENS = {"writer", "job_writer", "transaction"}         # what gives a transaction that can write


def sources():
    return {p.stem: p.read_text(encoding="utf-8") for p in sorted(CODE.glob("store*.py"))}


def functions(tree):
    """{"name" or "Class.name": node} of a module's functions."""
    out = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    for c in (n for n in tree.body if isinstance(n, ast.ClassDef)):
        out.update({f"{c.name}.{n.name}": n for n in c.body if isinstance(n, ast.FunctionDef)})
    return out


def direct(node):
    """This function writes a row itself, or opens a transaction to do it."""
    for n in ast.walk(node):
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and SQL.match(n.value):
            return True
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in OPENS | {"event"}:
            return True
        if isinstance(n, ast.Call) and ast.unparse(n.func).split(".")[-1] == "_transaction" and n.args and ast.unparse(n.args[0]) == "'factory'":
            return True
    return False


def writing(texts):
    """{(module, function)} that write, by themselves or through another function of the store."""
    trees = {m: ast.parse(t) for m, t in texts.items()}
    nodes = {(m, f): n for m, tree in trees.items() for f, n in functions(tree).items()}
    found = {k for k, n in nodes.items() if direct(n)}
    calls = {}
    for (m, f), node in nodes.items():
        out = calls[m, f] = set()
        own = {n.arg for n in ast.walk(node) if isinstance(n, ast.arg)} | {n.id for n in ast.walk(node) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
        alias = {a.asname or a.name: a.name for n in ast.walk(trees[m]) if isinstance(n, ast.ImportFrom) for a in n.names}
        for n in ast.walk(node):
            if isinstance(n, ast.Name) and n.id not in own:         # called, or handed on
                out.add((m, n.id))
                out |= {(m, f"{n.id}.{x}") for x in ("__init__", "__enter__")}
            elif isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name):
                out.add((alias.get(n.value.id, n.value.id), n.attr))
                if n.value.id in ("self", "cls") and "." in f:
                    out |= {(m, f"{c.name}.{n.attr}") for c in trees[m].body if isinstance(c, ast.ClassDef)}       # its own, or of a class it is made from
    while True:
        more = {k for k, to in calls.items() if k not in found and to & found}
        if not more:
            return found
        found |= more


def public(texts):
    return {(m, f) for m, f in writing(texts) if not any(p.startswith("_") for p in f.split("."))}


def listed():
    return {(m, f): spec for m, names in store_door_list.CALLS.items() for f, spec in names.items()}


def excepted():
    out = {}
    for reason, names in store_door_list.EXCEPT.items():
        for name in names.split():
            m, _, f = name.partition(".")
            assert (m, f) not in out, f"{name} has two reasons"
            out[m, f] = reason
    return out


def missing(texts):
    have = listed()
    return {".".join(k) for k in public(texts) if k not in excepted() and (k[0], "*") not in excepted() and (k not in have or have[k].kind in ("read", "look"))}


def test_store_door_list_every_public_function_that_writes_is_listed_or_excepted():
    left = missing(sources())
    assert not left, f"writes, and is neither in `store_door_list.CALLS` as a change nor in EXCEPT: {sorted(left)}"


@pytest.mark.parametrize("text", [
    "def new_one(tx, i):\n    tx.run('DELETE FROM kv WHERE key = %(i)s', {'i': i})\n",
    "def new_one(i):\n    with store_tasks.transaction() as tx:\n        tx.all('SELECT 1')\n",
    "def _in(tx):\n    tx.event('state', 'ccbridge', 'x')\n\n\ndef new_one(tx):\n    _in(tx)\n",
    "def new_one(k):\n    return store_kv.change(k, dict)\n",
    "def new_one(ks):\n    return [store_kv.delete for k in ks]\n",
])
def test_store_door_list_finds_a_new_one(text):
    texts = sources()
    texts["store_plans"] += "\n\n" + text
    assert missing(texts) == {"store_plans.new_one"}


def test_store_door_list_an_exception_has_a_reason_and_writes():
    writes, texts = public(sources()), sources()
    for (m, f), reason in excepted().items():
        assert len(reason) > 20 and m in texts, (m, f)
        if f == "*":
            assert any(k[0] == m for k in writes), f"{m}: nothing in it writes"
            assert m not in store_door_list.CALLS, f"{m}: excepted whole, and on the list"
        else:
            assert (m, f) in writes, f"{m}.{f} writes nothing, or is gone"
            assert (m, f) not in listed(), f"{m}.{f} is on the list and among the exceptions"


def test_store_door_list_names_what_is_there():
    for (m, f), spec in listed().items():
        fn = getattr(importlib.import_module(f"ccbridge.{m}"), f)
        assert callable(fn) and not f.startswith("_") and spec.kind in ("read", "change", "block", "look", "round"), (m, f)
        names = set(inspect.signature(fn).parameters)
        for how, args in spec.checks.items():
            assert set(args) <= names, f"{m}.{f}: {how} looks at {args}, it takes {sorted(names)}"
        assert spec.kind in ("change", "block") or not spec.checks, (m, f)
        if spec.kind in ("block", "look"):
            assert hasattr(inspect.unwrap(fn), "__wrapped__") or inspect.isgeneratorfunction(inspect.unwrap(fn)) or f == "reader", (m, f)


def test_store_door_list_every_listed_module_sends():
    """Else a listed function would run at the caller, whose process has no password."""
    texts = sources()
    for m in store_door_list.CALLS:
        if m not in ("store", "store_door_rights"):                 # `store.reader` and `Writer.change` ask `away` themselves
            assert "store_door_client.wrap(globals())" in texts[m].rstrip().splitlines()[-1], m


# the core's own processes and the administrator's commands: they have the password (`store_door_switch`)
DIRECT = {"store_door", "store_backup", "store_drill", "store_older", "store_quiet", "store_import", "store_load", "store_load_more", "store_foreign",
          "store_export", "store_migrate", "store_setup", "store_live", "store_jobrun", "store_jobwriter", "store_schema", "store_version",
          "store_factory"}


def round_the_list(texts):
    """The public functions that ask the database themselves and are on no list: with the door on they fail at the caller."""
    trees = {m: ast.parse(t) for m, t in texts.items() if m not in DIRECT}
    nodes = {(m, f): n for m, tree in trees.items() for f, n in functions(tree).items()}
    found, have = {("store_tasks", "rows"), ("store", "open_connection"), ("store", "_connection"), ("store", "password")}, {**listed(), **excepted()}
    while True:
        more = set()
        for (m, f), n in nodes.items():
            if (m, f) not in found and (m, f) not in have:
                calls = {(m, c.id) if isinstance(c, ast.Name) else (c.value.id, c.attr) for c in ast.walk(n)
                         if isinstance(c, ast.Name) or isinstance(c, ast.Attribute) and isinstance(c.value, ast.Name)}
                more |= {(m, f)} if calls & found else set()
        if not more:
            return {".".join(k) for k in found if not any(p.startswith("_") for p in k[1].split("."))} - {"store_tasks.rows", "store.open_connection", "store.password"}
        found |= more


def test_store_door_list_nothing_public_asks_the_database_past_the_list():
    texts = sources()
    assert round_the_list(texts) == set()
    texts["store_plans"] += "\n\ndef new_one(i):\n    return store_tasks.rows('SELECT 1')\n"
    assert round_the_list(texts) == {"store_plans.new_one"}


# who opens the store outside `store*.py`: each only runs listed functions in what it opens
OUTSIDE = {"commit_author": "reads and sets one's own git name (`store_people.authors`, `set_author`)", "orch_person": "`plan give`: `store_people.give`",
           "cli_repo": "`repo share`, `repo private`: `store_people.share_repo` and `private_repo`", "names_store": "the names' own reader, no database",
           "cli_store": "`ccbridge store ...`, `ccbridge share`: the administrator's, `store_door_list.DIRECT`",
           "boardpeople": "the core's: whose account connects (`store_people.people`)",
           "boardvouch": "the core's: worker slots by the administrator's hand (`store_people.set_slots`)",
           "factory_core": "the core's own steps: who has which account, whose tasks close the way back (`store_factory`)",
           "factory_repo": "the core's: may this person hand over that repository (`store_factory.may_hand`)",
           "mergeq_bare": "the core's: whose address a commit names (`store_people.authors`)",
           "brake_people": "who works here, before a merge runner starts (`store_people.people`)",
           "people_act": "the administrator's click for worker slots, on the board: `store_people.set_slots`, as `ccbridge share`",
           "people_doc": "who works here, for the board's People page (`store_people.people`)",
           "webterm_control": "whom the administrator may pause, on that person's board (`store_people.people`)"}


def test_store_door_list_who_opens_the_store_outside_its_modules():
    opens = re.compile(r"\b(?:store|store_people|_store\(\))\.(?:writer|reader|job_writer|open_connection|password)\(|\bjob_writer\(")
    found = {p.stem for p in CODE.glob("*.py") if not p.stem.startswith("store") and opens.search(p.read_text(encoding="utf-8"))}
    assert found == set(OUTSIDE)
