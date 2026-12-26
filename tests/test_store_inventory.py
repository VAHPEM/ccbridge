# -*- coding: utf-8 -*-
"""docs/design/STORE.md section 1 names every state file: the code is parsed, each module that writes and each file name in
it must be in the document. A new state file without a row there fails here."""
import ast
import fnmatch
import os
import re

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CODE = os.path.join(ROOT, "ccbridge")
DOC = os.path.join(ROOT, "docs", "design", "STORE.md")
EXT = r"\.(?:json|jsonl|md|log|lock|out|err|txt|pid|sock|secret|key|db|plist|patch|py|sh|html|js|css|ts|cast|bin|tmp|csv|flag)"
FILE_NAME = re.compile(r"[\w.*-]*" + EXT + r"$")
WRITERS = {"write_json", "write_text", "write_bytes", "atomic_write", "replace", "rename", "mkstemp", "copyfile", "copy2",
           "copytree", "move", "symlink"}
MODULES_OF = {"os", "shutil", "tempfile"}
FATES = re.compile(r"(table `[a-z_]+`|file\b|dropped\b)")


def write_calls(tree):
    """Line numbers of the calls that create or change a file."""
    out = []
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        f = n.func
        name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
        base = getattr(f.value, "id", "") if isinstance(f, ast.Attribute) else None
        if name in ("open", "fdopen"):
            at = 1 if base in (None, "io", "os", "codecs") else 0             # Path.open(mode)
            modes = [a for a in n.args[at:at + 1]] + [k.value for k in n.keywords if k.arg == "mode"]
            if any(isinstance(m, ast.Constant) and isinstance(m.value, str) and re.search("[wax+]", m.value) for m in modes) \
                    or "O_CREAT" in "".join(x.attr for m in modes for x in ast.walk(m) if isinstance(x, ast.Attribute)):
                out.append(n.lineno)
        elif name in WRITERS and (name not in ("replace", "rename", "move") or base in MODULES_OF):
            out.append(n.lineno)                                            # str.replace is no write
    return out


def file_names(tree):
    """{file name: line} from the literals; an f-string's or `x + ".log"`'s unknown part is `*`."""
    docs = {id(n.body[0].value) for n in ast.walk(tree)
            if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and n.body and isinstance(n.body[0], ast.Expr)}
    inside, out = set(), {}

    def add(text, line):
        m = FILE_NAME.search(text)
        if m and not re.search(r"[\s()|\\^]", text) and not text.startswith(".claude/"):     # a checkout's wiring: `<repo>/*`
            name = m.group(0)
            out.setdefault("*" + name if name.startswith(".") and name.count(".") == 1 else name, line)
    for n in ast.walk(tree):
        if isinstance(n, ast.JoinedStr):
            inside.update(id(v) for v in n.values)
            add("".join(v.value if isinstance(v, ast.Constant) else "*" for v in n.values), n.lineno)
    for n in ast.walk(tree):
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs and id(n) not in inside:
            add(n.value, n.lineno)
    return out


def section():
    with open(DOC, encoding="utf-8") as fh:
        text = fh.read()
    return text[text.index("## 1. Inventory"):text.index("## 2. Schema")]


def rows():
    """The table rows of section 1: [path, writer, readers, how often, size, kept, fate]."""
    out = []
    for ln in section().splitlines():
        if ln.startswith("|") and not re.match(r"\|(---|\s*path)", ln):
            out.append([c.strip() for c in re.split(r"(?<!\\)\|", ln)[1:-1]])
    return out


def named():
    """Every file name (with `*` for what varies) and every word the section names."""
    names, words = set(), set(re.findall(r"macos/\w+|\w+", section()))
    for tok in re.findall(r"`([^`]+)`", section()):
        names.add(re.sub(r"<[^>]*>", "*", tok).rstrip("/").split("/")[-1])
    return names, words


def bare(name):
    """Nothing but a suffix is known (`*.json`): such a name in the document vouches only for such a name in the code."""
    return not re.sub(EXT + "$", "", name).strip("*.-_")


def known(name, names):
    if name.endswith(".tmp"):                                               # an atomic write's own file, gone at the rename
        return True
    if bare(name):
        return name in names
    return any(fnmatch.fnmatchcase(name, n) or (("*" in name) and fnmatch.fnmatchcase(n, name)) for n in names if not bare(n))


def problems(sources, names, words):
    out = []
    for mod, text in sorted(sources.items()):
        tree = ast.parse(text)
        calls = write_calls(tree)
        if calls and mod not in words:
            out.append(f"{mod}.py:{calls[0]} writes a file, but STORE.md section 1 does not name `{mod}`")
        for name, line in sorted(file_names(tree).items()):
            if not known(name, names):
                out.append(f"{mod}.py:{line}: STORE.md section 1 has no `{name}`")
    return out


def sources():
    """{module by its path in ccbridge/ without `.py` (`macos/windows`): text}."""
    out = {}
    for d in ("", "macos/"):
        for f in os.listdir(os.path.join(CODE, d)):
            if f.endswith(".py"):
                with open(os.path.join(CODE, d, f), encoding="utf-8") as fh:
                    out[d + f[:-3]] = fh.read()
    return out


def test_store_inventory_names_every_file_and_writer():
    found = problems(sources(), *named())
    assert not found, "\n".join(found)


def test_store_inventory_rows_are_complete():
    table = rows()
    assert len(table) > 100
    for r in table:
        assert len(r) == 7 and all(r), r
        assert FATES.match(r[6]), r
        assert not r[6].startswith("file") or len(r[6]) > 4 or "secret" in r[6] or r[0].startswith("`term/"), r


def test_store_inventory_tables_exist_in_the_schema():
    with open(DOC, encoding="utf-8") as fh:
        have = set(re.findall(r"^CREATE TABLE (\w+)", fh.read(), re.M))
    want = {t for r in rows() for t in re.findall(r"table `([a-z_]+)`", r[6])}
    assert want and want <= have, want - have


@pytest.mark.parametrize("text, hit", [
    ("import os\ndef f(d):\n    write_json(os.path.join(d, 'brand-new-state.json'), {})\n", "brand-new-state.json"),
    ("def f(d, i):\n    open(f'{d}/brand-new-{i}.jsonl', 'a').write('x')\n", "brand-new-*.jsonl"),
    ("def f(p):\n    with open(p, mode='w') as fh:\n        fh.write('x')\n", "brand_new_module"),
    ("import os\ndef f(p):\n    os.open(p, os.O_WRONLY | os.O_CREAT, 0o600)\n", "brand_new_module"),
])
def test_store_inventory_sees_a_new_state_file(text, hit):
    assert any(hit in p for p in problems({"brand_new_module": text}, *named()))


def test_store_inventory_reading_is_no_writing():
    assert write_calls(ast.parse("open(p)\nopen(p, 'rb')\n'a'.replace('b', 'c')\nos.open(p, os.O_RDONLY)\n")) == []
