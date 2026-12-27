# -*- coding: utf-8 -*-
"""`ccbridge store import` as a person runs it: the parser and `cmd_import`, down to the arguments `docker` gets (a stand-in notes them). The other tests
call `store_import.run`, which knows neither. And the guard: what a store module takes from another by name exists there."""
import ast
import importlib
import json
import os
import types
from pathlib import Path

import pytest

import ccbridge
from ccbridge import cli, config, store, store_freeze, store_import
from store_home import AT, T
from store_off_case import back, db, home, on, one  # noqa: F401 - three are fixtures

BOOK = f"tasks/{T}/decisions.md"
TASK = f"tasks/{T}/task.json"
SRC = Path(ccbridge.__file__).parent


@pytest.fixture
def docker(home, db, tmp_path, monkeypatch):  # noqa: F811
    """A `docker` that notes its arguments in `argv` and fails when `fail` is there; the home's stack is a folder of the test."""
    d = tmp_path / "fake-docker"
    d.mkdir()
    (d / "docker").write_text('#!/bin/sh\nD=$(dirname "$0"); echo "$*" >> "$D/argv"\n[ ! -f "$D/fail" ] || { echo "no container" >&2; exit 1; }\n')
    (d / "docker").chmod(0o755)
    monkeypatch.setenv("PATH", f"{d}{os.pathsep}{os.environ['PATH']}")
    at = home / "store" / "server.json"
    at.write_text(json.dumps(dict(json.loads(at.read_text()), stack=str(tmp_path / "stack"))))
    return d


def command(capsys, *argv):
    code = cli.main(["store", "import", *argv])
    got = capsys.readouterr()
    return code, got.out + got.err


def asked(docker):
    return (docker / "argv").read_text().splitlines() if (docker / "argv").exists() else []


def test_the_command_asks_for_the_restore_point_before_the_first_row(home, db, docker, capsys, monkeypatch):  # noqa: F811
    insert, before = store_import.insert, []

    def noted(tx, loaded):
        before.append(asked(docker))
        return insert(tx, loaded)
    monkeypatch.setattr(store_import, "insert", noted)
    code, out = command(capsys)
    assert code == 0, out
    (call,), = before                                           # one insert, one call of docker before it
    assert call.startswith("compose -p ccbridge-store-") and " exec -T -u postgres postgres psql " in call
    assert call.endswith("-c SELECT pg_create_restore_point('before_store_import') factory")
    assert store.enabled() and config.load()["store"] == "on" and store_freeze.marker() is None
    assert one(db, f"SELECT count(*) FROM tasks WHERE id = '{T}'")[0] == 1


def test_without_the_restore_point_nothing_is_imported(home, db, docker, capsys):  # noqa: F811
    (docker / "fail").touch()
    code, out = command(capsys)
    assert code == 1 and "the restore point before the import failed: no container" in out
    assert not store.enabled() and store_freeze.marker() is None and one(db, "SELECT count(*) FROM tasks")[0] == 0


def test_a_dry_run_asks_docker_for_nothing(home, db, docker, capsys):  # noqa: F811
    assert command(capsys, "--dry-run")[0] == 0
    assert not asked(docker) and not store.enabled()


def test_take_and_keep_reach_the_import_after_store_off(home, on, docker, capsys):  # noqa: F811
    back()
    (home / BOOK).write_text((home / BOOK).read_text().replace("yes", "perhaps") + f"\n## {AT} ve\nlater\n")
    (home / TASK).write_text(json.dumps(dict(json.loads((home / TASK).read_text()), title="By hand")))
    code, out = command(capsys)
    assert code == 1 and "a line in it changed" in out and not store.enabled()
    code, out = command(capsys, "--take", str(home / BOOK), "--keep", TASK)
    assert code == 0, out
    assert store.enabled()
    notes = " ".join(r[0] for r in on.admin(f"SELECT body FROM notes WHERE owner = '{T}' AND book = 'decisions'"))
    assert "perhaps" in notes and "yes" in notes and "later" in notes           # --take: added to what the store has
    assert one(on, f"SELECT title FROM tasks WHERE id = '{T}'")[0] != "By hand"  # --keep: the store's row stays


@pytest.mark.parametrize("more", (["--take", BOOK], ["--keep", BOOK], ["--leave", "x"], ["--from", "x"], ["--dry-run"]))
def test_abort_goes_alone(home, docker, capsys, monkeypatch, more):  # noqa: F811
    monkeypatch.setattr(store_import, "abort", lambda: pytest.fail("--abort was run"))
    code, out = command(capsys, "--abort", *more)
    assert code == 1 and "--abort goes alone" in out


# --- the guard ----------------------------------------------------------------------------------------------------------
SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)


def _scope(node):
    """The nodes of a scope without what lies inside the scopes in it. -> (nodes, inner scopes)"""
    body = node.body if isinstance(node.body, list) else [node.body]
    todo, own, inner = list(body), [], []
    while todo:
        n = todo.pop()
        own.append(n)
        if isinstance(n, SCOPES):
            inner.append(n)
            todo += n.decorator_list if hasattr(n, "decorator_list") else []
            if isinstance(n, ast.ClassDef):
                todo += n.bases
            else:
                todo += n.args.defaults + [d for d in n.args.kw_defaults if d]
        else:
            todo += ast.iter_child_nodes(n)
    return own, inner


def _imported(n):
    """{name: module, or None for something else} that the import statement `n` binds, and what does not exist."""
    out, bad = {}, []
    if isinstance(n, ast.Import):
        return {a.asname or a.name.split(".")[0]: None for a in n.names}, bad
    ours = n.level == 1 or (n.module or "").split(".")[0] == "ccbridge"
    base = ".".join(x for x in ("ccbridge" if n.level else "", n.module) if x)
    for a in n.names:
        out[a.asname or a.name] = None
        if ours:
            m = importlib.import_module(base)
            if not hasattr(m, a.name):
                try:
                    importlib.import_module(f"{base}.{a.name}")
                except ModuleNotFoundError:
                    bad.append((n.lineno, f"{base}.{a.name}"))
                    continue
            got = getattr(m, a.name)
            out[a.asname or a.name] = got if isinstance(got, types.ModuleType) and got.__name__.startswith("ccbridge") else None
    return out, bad


def missing(source):
    """[(line, "module.NAME")] that `source` takes from a module of the package and that is not there. A name bound otherwise hides the module."""
    bad = []

    def look(node, outer):
        own, inner = _scope(node)
        names, hidden = dict(outer), set()
        for n in own:
            if isinstance(n, ast.Name) and not isinstance(n.ctx, ast.Load):
                hidden.add(n.id)
            elif isinstance(n, ast.ExceptHandler) and n.name:
                hidden.add(n.name)
            elif isinstance(n, (ast.Import, ast.ImportFrom)):
                got, lost = _imported(n)
                names.update(got)
                bad.extend(lost)
        if isinstance(node, SCOPES) and not isinstance(node, ast.ClassDef):
            a = node.args
            hidden.update(x.arg for x in [*getattr(a, "posonlyargs", []), *a.args, *a.kwonlyargs, a.vararg, a.kwarg] if x)
        names.update(dict.fromkeys(hidden))
        for n in own:
            if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Load) and isinstance(n.value, ast.Name):
                m = names.get(n.value.id)
                if m is not None and not hasattr(m, n.attr):
                    bad.append((n.lineno, f"{m.__name__}.{n.attr}"))
        for n in inner:
            look(n, names)
    look(ast.parse(source), {})
    return sorted(bad)


@pytest.mark.parametrize("source, found", [
    ("from . import cli_store\ndef f():\n    def go():\n        return [*cli_store.SUPER]", ["ccbridge.cli_store.SUPER"]),    # the defect itself
    ("def f():\n    from . import store_backup as b\n    return b.SUPER, b.NOT_THERE", ["ccbridge.store_backup.NOT_THERE"]),
    ("def f():\n    from .store_backup import SUPER, NOT_THERE", ["ccbridge.store_backup.NOT_THERE"]),
    ("def f():\n    from . import no_such_module", ["ccbridge.no_such_module"]),
    ("from . import store\ndef f(store):\n    return store.anything\ndef g():\n    return store.nothing", ["ccbridge.store.nothing"]),
    ("import os\nfrom . import store\nos.nothing\nstore.StoreError", [])])
def test_the_guard_finds_a_name_of_the_wrong_module(source, found):
    assert [what for _, what in missing(source)] == found


def test_what_a_store_module_takes_from_another_exists_there():
    files = sorted({*SRC.glob("store*.py"), *SRC.glob("cli_store*.py")})
    assert len(files) > 40
    assert [f"{f.name}:{line} {what}" for f in files for line, what in missing(f.read_text(encoding="utf-8"))] == []
