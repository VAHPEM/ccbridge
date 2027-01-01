"""Nothing in `ccbridge/` is there for nobody: `tests/tools/dead_code.py` over this tree, and what the tool tells apart."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools"))
import dead_code  # noqa: E402


@pytest.fixture(scope="module")
def graph():
    return dead_code.Graph()


def test_dead_code_none_in_this_tree(graph):
    found = [f"{d.key} (line {d.line}, {d.kind})" for d in graph.dead(dead_code.ALIVE)]
    assert not found, ("nothing uses these: remove them, or, when something the tool cannot see reaches one, name it in `ALIVE` of "
                       "tests/tools/dead_code.py with who does and how")


def test_dead_code_every_exception_is_needed_and_has_a_reason(graph):
    assert graph.stale(dead_code.ALIVE) == [], "gone, or used without the exception: take it out of `ALIVE`"
    assert all(len(why) > 20 for why in dead_code.ALIVE.values())


def _tree(tmp_path, **files):
    for name, text in {"ccbridge/__init__.py": "", "ccbridge/__main__.py": "from . import a\na.main()\n", **files}.items():
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return dead_code.Graph(str(tmp_path))


def _keys(graph, alive=()):
    return [d.key for d in graph.dead(alive)]


def test_dead_code_planted_names_are_found(tmp_path):
    g = _tree(tmp_path, **{
        "ccbridge/a.py": "import os\nfrom .b import used, unused\nLEFT = 1\n\ndef main():\n    used()\n\ndef again(n):\n    return again(n - 1)\n",
        "ccbridge/b.py": "def used():\n    return K().on()\n\ndef unused():\n    return only_from_unused()\n\ndef only_from_unused():\n    '''used()'''\n\n"
                         "class K:\n    def on(self):\n        pass\n\n    def off(self):\n        pass\n",
        "ccbridge/c.py": "X = 1\n",
        "tests/test_b.py": "from ccbridge import b\nb.unused()\n"})
    assert sorted(_keys(g)) == ["a.LEFT", "a.again", "a.os", "a.unused", "b.K.off", "b.only_from_unused", "b.unused", "c"]
    assert "b.unused" not in _keys(g, {"b.unused": ""}) and "b.only_from_unused" not in _keys(g, {"b.unused": ""})
    assert g.stale({"b.unused": "", "b.used": "", "b.never_was": ""}) == ["b.never_was", "b.used"]


def test_dead_code_names_reached_by_words_are_alive(tmp_path):
    g = _tree(tmp_path, **{
        "ccbridge/a.py": "from . import b\nfrom .b import shown\n\ndef main():\n    getattr(b, f'cmd_{1}')()\n    getattr(b, 'by_text')()\n",
        "ccbridge/b.py": "def cmd_x():\n    shown()\n\ndef by_text():\n    pass\n\ndef by_hook():\n    pass\n\ndef shown():\n    pass\n",
        "bin/hook.sh": "python3 -c 'from ccbridge import b; b.by_hook()'\n",
        "tests/test_a.py": "from ccbridge import a\na.shown()\n"})
    assert _keys(g) == []
