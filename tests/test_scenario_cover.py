# -*- coding: utf-8 -*-
"""Holds the black-box scenarios (`tests/scenarios/`) to the core's specification: every requirement id of a covered part is in the part's list, with
the scenarios that show it or an allowed reason; list and scenarios say the same; and no scenario knows the implementation.
The form of a list and of a scenario: docs/core/SCENARIOS.md. Every rule is seen red below on a small made-up tree."""
import ast
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests/scenarios"))
import cell  # noqa: E402

COVERED = ("queue", "control", "store", "door")                   # a part that has scenario files needs its list too, without standing here
FRAME = ("test_frame.py", "test_merge_gate.py")           # tests of the frame itself, no scenarios of a part
REASONS = ("differs", "not built", "outside", "slow")
COVERED += ("merge", "ledger")
DEFINES = re.compile(r"^- \*\*([A-Z]+-\d+)\*\* ", re.M)
NAME = re.compile(r"(test_\w+\.py)::(test_\w+)")
SOURCE = re.compile(r"(?<!bin/)(?<!\.)\bccbridge(/[\w{%$*]|\.\w+\b(?! ))"        # a file or a module of the product in a text
                    r"|\bfrom\s+ccbridge\b(?=[\w.]*\s+import\b)|\bimport\s+(?:[\w.]+(?:\s+as\s+\w+)?\s*,\s*)*ccbridge\b(?=\s*(?:[;,.\n'\")]|as\b|$))")
FOLDER = re.compile(r"(?<!bin)(?<!share)(?<!\.cache)/ccbridge/?$|^ccbridge/$")      # a text that ends in the product's folder, before the next part
HIDES = ("skip", "xfail", "skipif", "importorskip")
LOOSE = {"importlib", "imp", "runpy", "mock", "unittest"}
CALLS = {"__import__", "exec", "eval", "compile"}


def spec_ids(root):
    """{id: part}"""
    out = {}
    for p in sorted((root / "docs/core/spec").glob("*.md")):
        out.update(dict.fromkeys(DEFINES.findall(p.read_text(encoding="utf-8")), p.stem))
    overview = root / "docs/core/SPEC.md"
    if overview.exists():
        out.update(dict.fromkeys(DEFINES.findall(overview.read_text(encoding="utf-8")), "overview"))
    return out


def read_list(path, bad):
    """[(line number, id, reason or "", [scenario], text)]. A line: `ID [reason:] [file::test ...] [| text]`."""
    rows = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        head, _, text = line.partition("|")
        ident, _, rest = head.strip().partition(" ")
        reason, colon, names = rest.partition(":") if re.match(r"\s*[a-z ]+:(?!:)", rest) else ("", "", rest)
        reason, names = reason.strip(), names.split()
        where = f"{path.name}:{n}: {ident}"
        if colon and reason not in REASONS:
            bad.append(f"{where}: `{reason}` is no allowed reason ({', '.join(REASONS)})")
        if reason and not text.strip():
            bad.append(f"{where}: the reason `{reason}` says nothing after the |")
        if not names and (not reason or reason == "differs"):
            bad.append(f"{where}: names no scenario")
        bad += [f"{where}: `{x}` is not FILE.py::test_name" for x in names if not NAME.fullmatch(x)]
        rows.append((n, ident, reason, names, text.strip()))
    return rows


def _ids_of(deco):
    if isinstance(deco, ast.Call) and isinstance(deco.func, ast.Name) and deco.func.id in ("checks", "differs"):
        words = [a.value for a in deco.args if isinstance(a, ast.Constant)]
        return deco.func.id, words if deco.func.id == "checks" else words[:1]
    return None, []


def scenarios(tree):
    """{test name: (ids it checks, ids Python differs in)}"""
    out = {}
    for f in tree.body:
        if isinstance(f, ast.FunctionDef) and f.name.startswith("test_"):
            said = {"checks": [], "differs": []}
            for d in f.decorator_list:
                kind, ids = _ids_of(d)
                if kind:
                    said[kind] += ids
            out[f.name] = (said["checks"], said["differs"])
    return out


def restarts(tree):
    """The scenarios of a file that restart the machine, themselves or through a function of the file."""
    calls = {f.name: {c.func.attr if isinstance(c.func, ast.Attribute) else getattr(c.func, "id", "") for c in ast.walk(f) if isinstance(c, ast.Call)}
             for f in tree.body if isinstance(f, ast.FunctionDef)}
    found = set()
    while more := {f for f, called in calls.items() if called & {"reboot", *found}} - found:
        found |= more
    return sorted(f for f in found if f.startswith("test_"))


PATHS = ("join", "joinpath", "Path", "PurePath")


def _product(x):
    """Is this part of a path the product's own folder."""
    return isinstance(x, ast.Constant) and isinstance(x.value, str) and x.value.strip("/") == "ccbridge"


def _joined(x):
    """The parts of a text that is put together here: with `+`, `+=` or an f-string."""
    if isinstance(x, ast.BinOp) and isinstance(x.op, ast.Add):
        return [x.left, x.right]
    if isinstance(x, ast.AugAssign) and isinstance(x.op, ast.Add):
        return [x.value]
    return x.values if isinstance(x, ast.JoinedStr) else []


def knows(tree, siblings, story):
    """What in a file of the suite knows the implementation, or hides a result; `story`: a part's scenarios, not the frame."""
    for x in ast.walk(tree):
        line = getattr(x, "lineno", 0)
        for mod in [a.name for a in x.names] if isinstance(x, ast.Import) else [x.module or "."] if isinstance(x, ast.ImportFrom) else []:
            top = mod.partition(".")[0]
            if top in LOOSE or not (top in sys.stdlib_module_names or top == "pytest" or top in siblings):
                yield line, f"imports `{mod}`: only the standard library, pytest and the frame"
        if isinstance(x, ast.Call):
            f = x.func
            name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""
            owner = f.value.id if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) else ""
            if isinstance(f, ast.Name) and name in CALLS or owner == "monkeypatch" and name not in ("setenv", "delenv"):
                yield line, f"`{name}` patches or loads code"
            if story and owner == "time" and name == "sleep":
                yield line, "a fixed sleep: wait with `until`"
            parts = [e for a in x.args for e in (a.elts if isinstance(a, (ast.List, ast.Tuple)) else [a])]
            if name in PATHS and any(map(_product, parts)):
                yield line, "puts a path into ccbridge together"
        if isinstance(x, ast.BinOp) and isinstance(x.op, ast.Div) and (_product(x.left) or _product(x.right)):
            yield line, "puts a path into ccbridge together"
        if any(isinstance(e, ast.Constant) and isinstance(e.value, str) and FOLDER.search(e.value) for e in _joined(x)):
            yield line, "puts a path into ccbridge together"
        named = [a.name for a in x.names] if isinstance(x, ast.ImportFrom) else [getattr(x, "attr", "") or getattr(x, "id", "")]
        for name in set(named) & set(HIDES) if story else ():
            yield line, f"`{name}` hides a result: the list has the reasons"
        if isinstance(x, (ast.List, ast.Tuple)):
            words = [e.value if isinstance(e, ast.Constant) else None for e in x.elts]
            if any(a == "-m" and isinstance(b, str) and b.partition(".")[0] == "ccbridge" for a, b in zip(words, words[1:])):
                yield line, "starts a module of ccbridge: call `bin/ccbridge`"
        if isinstance(x, ast.Constant) and isinstance(x.value, str) and SOURCE.search(x.value):
            yield line, f"names a source file or module of ccbridge: {SOURCE.search(x.value).group(0)}"


def faults(root, covered=COVERED):
    bad, ids, there = [], spec_ids(root), root / "tests/scenarios"
    trees = {p.name: ast.parse(p.read_text(encoding="utf-8")) for p in sorted(there.glob("*.py"))}
    siblings = {n[:-3] for n in trees}
    parts = sorted(set(ids.values()))
    of = {n: next((p for p in parts if n not in FRAME and re.match(rf"test_{p}(_|\.)", n)), None) for n in trees if n.startswith("test_")}
    marks = {f"{n}::{t}": said for n, part in of.items() if part for t, said in scenarios(trees[n]).items()}
    for n, tree in trees.items():
        bad += [f"{n}:{line}: {what}" for line, what in knows(tree, siblings, of.get(n))]
        if n in of and not of[n] and n not in FRAME:
            bad.append(f"{n}: no part of the specification has this name")
        if n in of and (root / "tests" / n).exists():
            bad.append(f"{n}: tests/ has a file of this name, pytest cannot load both")
    listed = {}                                             # (scenario, differs or not) -> ids
    for part in sorted({*covered, *filter(None, of.values())}):
        path = there / f"{part}.list"
        if not path.exists():
            bad.append(f"{part}: has no list {path.name}")
            continue
        rows = read_list(path, bad)
        for n, ident, reason, names, _ in rows:
            if ids.get(ident) != part:
                bad.append(f"{path.name}:{n}: {ident} is no requirement of the part {part}")
            for x in names:
                if x not in marks and NAME.fullmatch(x):
                    if not (reason == "outside" and NAME.fullmatch(x) and (root / "tests" / x.partition("::")[0]).exists()):
                        bad.append(f"{path.name}:{n}: {ident}: there is no scenario {x}")
                listed.setdefault((x, reason == "differs"), set()).add(ident)
        bad += [f"{path.name}: {i} is missing" for i, p in ids.items() if p == part and i not in {r[1] for r in rows}]
    for x, (checks, differs) in marks.items():
        if not checks and not differs:
            bad.append(f"{x}: names no requirement")
        for kind, said in ((False, checks), (True, differs)):
            word = "differs" if kind else "checks"
            bad += [f"{x}: {word} {i}, which the specification does not have" for i in said if i not in ids]
            own = {i for i in said if (there / f"{ids.get(i)}.list").exists()}
            bad += [f"{x}: {word} {i}, but the list does not say so" for i in sorted(own - listed.get((x, kind), set()))]
            bad += [f"{x}: the list says it {word} {i}, the scenario does not" for i in sorted(listed.get((x, kind), set()) - set(said))]
    return bad


def test_the_scenarios_cover_the_specification_and_do_not_know_the_implementation():
    bad = faults(ROOT)
    assert not bad, "\n" + "\n".join(bad)


RESTARTS = [f"{p.name}::{t}" for p in sorted((ROOT / "tests/scenarios").glob("test_*.py")) if p.name not in FRAME     # a part's, not the frame's
            for t in restarts(ast.parse(p.read_text(encoding="utf-8")))]


@pytest.mark.parametrize("scenario", RESTARTS)
def test_a_scenario_that_restarts_the_machine_can_run_here(scenario):
    """Where the system allows no restart, the scenario is skipped, and here stands which ones those are (`pytest -rs`)."""
    if cell.no_restart():
        pytest.skip(f"{scenario}: {cell.no_restart()}")


def test_a_restart_is_found_also_through_a_helper():
    text = "def a(w):\n    w.reboot()\ndef b(w):\n    a(w)\ndef test_x():\n    b(1)\ndef test_y():\n    w.tick()\ndef test_z():\n    w.reboot()\n"
    assert restarts(ast.parse(text)) == ["test_x", "test_z"]
    assert "test_queue_away.py" in " ".join(RESTARTS)


# --- each rule, seen red ---------------------------------------------------------------------------------------------------
GOOD = {"docs/core/spec/queue.md": "- **QUEUE-1** A.\n- **QUEUE-2** B.\n- **QUEUE-3** C.\nWithdrawn: QUEUE-4\n",
        "tests/scenarios/queue.list": "# a list\nQUEUE-1 test_queue_a.py::test_one\nQUEUE-2 differs: test_queue_a.py::test_two | Python waits\n"
                                      "QUEUE-3 outside: | needs Docker\n",
        "tests/scenarios/world.py": "import os\nimport time\n",
        "tests/scenarios/test_queue_a.py": "import pytest\nimport world\nfrom marks import checks, differs\n\n"
                                           "@checks('QUEUE-1')\ndef test_one():\n    world.x(['bin/ccbridge'])\n\n"
                                           "@differs('QUEUE-2', 'queue', 'waits')\ndef test_two():\n    pass\n",
        "tests/scenarios/marks.py": ""}
LIST, TEST = "tests/scenarios/queue.list", "tests/scenarios/test_queue_a.py"


def made(tmp_path, **_):
    for name, text in GOOD.items():
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return tmp_path


def test_the_made_up_tree_is_green(tmp_path):
    assert faults(made(tmp_path), ("queue",)) == []


@pytest.mark.parametrize("file,old,new,says", [
    (LIST, "QUEUE-3 outside: | needs Docker\n", "", "QUEUE-3 is missing"),
    (LIST, "QUEUE-3 ", "QUEUE-9 ", "QUEUE-9 is no requirement of the part queue"),
    (LIST, "QUEUE-3 ", "QUEUE-4 ", "QUEUE-4 is no requirement of the part queue"),
    (LIST, "::test_one", "::test_none", "there is no scenario test_queue_a.py::test_none"),
    (LIST, "| needs Docker", "|  ", "says nothing after the |"),
    (LIST, "| needs Docker", "", "says nothing after the |"),
    (LIST, "outside:", "later:", "`later` is no allowed reason"),
    (LIST, "outside: | needs Docker", "", "names no scenario"),
    (LIST, "differs: test_queue_a.py::test_two", "differs:", "names no scenario"),
    (LIST, "test_queue_a.py::test_one", "test_one", "is not FILE.py::test_name"),
    (LIST, "QUEUE-2 differs: ", "QUEUE-2 ", "differs QUEUE-2, but the list does not say so"),
    (TEST, "@checks('QUEUE-1')\n", "", "names no requirement"),
    (TEST, "@checks('QUEUE-1')", "@checks('QUEUE-1', 'QUEUE-7')", "which the specification does not have"),
    (TEST, "@checks('QUEUE-1')", "@checks('QUEUE-1', 'QUEUE-3')", "checks QUEUE-3, but the list does not say so"),
    (TEST, "@checks('QUEUE-1')", "@checks('QUEUE-3')", "the list says it checks QUEUE-1, the scenario does not"),
    (TEST, "import pytest", "import ccbridge.jobs", "imports `ccbridge.jobs`"),
    (TEST, "import pytest", "from ccbridge import jobs", "imports `ccbridge`"),
    (TEST, "import pytest", "from unittest import mock", "imports `unittest`"),
    (TEST, "import pytest", "import importlib", "imports `importlib`"),
    (TEST, "    pass", "    __import__('x')", "patches or loads code"),
    (TEST, "    pass", "    monkeypatch.setattr(world, 'x', 1)", "`setattr` patches"),
    (TEST, "    pass", "    time.sleep(1)", "a fixed sleep"),
    (TEST, "    pass", "    pytest.skip('no')", "hides a result"),
    (TEST, "@differs", "@pytest.mark.xfail()\n@differs", "hides a result"),
    (TEST, "@differs", "@pytest.mark.skip\n@differs", "`skip` hides a result"),
    (TEST, "import pytest", "import pytest\npytestmark = pytest.mark.skip", "`skip` hides a result"),
    (TEST, "import pytest", "from pytest import skip as s", "`skip` hides a result"),
    (TEST, "    pass", "    world.x(['python3', '-c', 'from ccbridge import jobs'])", "names a source file or module"),
    (TEST, "    pass", "    world.x(['python3', '-c', 'import os, ccbridge as c; c'])", "names a source file or module"),
    (TEST, "    pass", "    open(world.os.path.join('/t', 'ccbridge', 'jobs.py'))", "puts a path into ccbridge together"),
    (TEST, "    pass", "    (world.TREE / 'ccbridge' / 'jobs.py').read_text()", "puts a path into ccbridge together"),
    (TEST, "    pass", """    world.x("python3 -c 'import ccbridge'")""", "names a source file or module"),
    (TEST, "    pass", """    world.x('python3 -c "import ccbridge"')""", "names a source file or module"),
    (TEST, "    pass", """    world.x("python3 -c 'import sys, ccbridge'")""", "names a source file or module"),
    (TEST, "    pass", "    open(world.tree + '/ccbridge/' + 'jobs.py')", "puts a path into ccbridge together"),
    (TEST, "    pass", "    open(world.tree + '/ccbridge' + '/jobs.py')", "puts a path into ccbridge together"),
    (TEST, "    pass", "    p = world.tree\n    p += '/ccbridge/'", "puts a path into ccbridge together"),
    (TEST, "    pass", "    open(f'{world.tree}/ccbridge/{world.n}.py')", "puts a path into ccbridge together"),
    (TEST, "    pass", "    open('%s/ccbridge/%s.py' % (world.tree, world.n))", "names a source file or module"),
    (TEST, "    pass", "    open('/'.join([world.tree, 'ccbridge', 'jobs.py']))", "puts a path into ccbridge together"),
    (TEST, "    pass", "    world.x(['-m', 'ccbridge'])", "starts a module of ccbridge"),
    (TEST, "    pass", "    open('ccbridge/jobs.py')", "names a source file or module"),
    (TEST, "    pass", "    world.x('import x; ccbridge.jobs')", "names a source file or module"),
    ("tests/scenarios/world.py", "import os", "import ccbridge", "imports `ccbridge`"),
])
def test_each_rule_is_red(tmp_path, file, old, new, says):
    root = made(tmp_path)
    text = (root / file).read_text()
    assert old in text
    (root / file).write_text(text.replace(old, new, 1))
    bad = faults(root, ("queue",))
    assert any(says in b for b in bad), bad


@pytest.mark.parametrize("line", ["world.x(world.tree + '/bin/ccbridge', 'tick')", "world.x(f'{world.tree}/bin/ccbridge tick')",
                                  "world.x(world.HOME + '/.cache/ccbridge')", "world.x(f'{world.HOME}/.local/share/ccbridge/')",
                                  "print(f'ccbridge {world.n}: exit code')"])
def test_the_command_and_the_data_folders_are_no_source(line):
    assert not list(knows(ast.parse(line), set(), "queue"))


def test_files_that_are_missing_or_named_wrongly_are_red(tmp_path):
    root = made(tmp_path)
    (root / TEST).with_name("test_quue_a.py").write_text("")
    (root / "tests/test_queue_a.py").write_text("")
    bad = "\n".join(faults(root, ("queue", "control")))
    assert "control: has no list control.list" in bad and "test_quue_a.py: no part" in bad and "pytest cannot load both" in bad
    (root / LIST).unlink()
    assert "queue: has no list queue.list" in "\n".join(faults(root, ()))
