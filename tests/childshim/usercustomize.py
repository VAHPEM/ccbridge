# -*- coding: utf-8 -*-
"""Tests only: the core suite's ccbridge loads its plugins from the plugin checkouts (`tests/plugin_checkouts.py`).

In the test process `tests/conftest.py` calls `install(paths)`. For the CHILD processes the tests start (`bin/ccbridge`,
the runner, a verify; each with a CCBRIDGE_HOME and often a HOME of its own) conftest copies this file into a user
site found through PYTHONUSERBASE, with `plugin_paths.json` beside it: Python imports it at start-up, it reads the
paths from that file (never from the environment) and patches `ccbridge.ext` / `ccbridge.siblings` at their import.

The patch: `ext.plugin_dir(name)` answers the checkout for a plugin whose config gives no path of its own (the
default would follow the test's temporary HOME); a configured path stays as it is. `siblings.main_checkout()` answers
None, so no test finds the real repositories beside this checkout (`~/<name>` in its own HOME instead).
`boardserver._spawn` starts no run board unless `CCBRIDGE_TEST_BOARD` is set: `req new`, `plan new`, a task's start and
`watch` start this home's board (and a board its terminal server: `term_start._spawn`) when none runs, and a test that does not look at it would leave it behind. A test that
wants one asks with `board_http.allow_board`, which also ends it. The child also
keeps the user site it would have had without PYTHONUSERBASE (pytest may live there)."""
import importlib.abc
import json
import os
import site
import sys
import threading

MARK = "_plugin_checkouts"
BOARD = "CCBRIDGE_TEST_BOARD"        # set: this test wants real boards (`board_http.allow_board`)
NO_BOARD = "not started: a test that wants a board asks for it (tests/board_http.py: allow_board)"
_BUSY = threading.local()


def patch(ext, paths):
    """Wrap `ext.plugin_dir` once; the original stays reachable as `ext.plugin_dir.real`."""
    mine = getattr(ext.plugin_dir, MARK, None)
    if mine is not None:                  # patched already (a user site's copy of this file): the newest paths win
        mine.clear()
        mine.update(paths)
        return
    real, mine = ext.plugin_dir, dict(paths)

    def plugin_dir(name, cfg=None):
        path, configured = real(name, cfg)
        return (mine[name], False) if not configured and name in mine else (path, configured)

    setattr(plugin_dir, MARK, mine)
    plugin_dir.real = real
    ext.plugin_dir = plugin_dir


def patch_siblings(mod):
    """No main checkout is known, so no sibling is found; the original: `siblings.main_checkout.real`."""
    if not hasattr(mod.main_checkout, "real"):
        real = mod.main_checkout
        mod.main_checkout = lambda root=None: None
        mod.main_checkout.real = real


def patch_board(mod, answer=NO_BOARD):
    """`_spawn` is asked last, after the running board and the service: every way to start one passes it. The same for the
    terminal server (`term_start._spawn`, `answer` None: no process)."""
    real = mod._spawn
    if hasattr(real, "real"):
        return

    def _spawn(*a, **kw):
        return real(*a, **kw) if os.environ.get(BOARD) else answer

    _spawn.real = real
    mod._spawn = _spawn


def patch_code(mod):
    """`boardserver.ensure_server` asks a fresh process for this checkout's code (`graphserver.current_code`), to compare it with a running
    board's. In a test's child without boards that process is spared: `fingerprint()`, the same number, as nobody changes the checkout."""
    real = mod.current_code
    if hasattr(real, "real"):
        return

    def current_code():
        return real() if os.environ.get(BOARD) else mod.fingerprint()

    current_code.real = real
    mod.current_code = current_code


class Finder(importlib.abc.MetaPathFinder):
    """Patches `ccbridge.ext` / `siblings` / `boardserver` right after it is executed, whichever path it is imported from."""

    def __init__(self, paths, child=False):
        paths = dict(paths)
        self.patches = {"ccbridge.ext": lambda mod: patch(mod, paths), "ccbridge.siblings": patch_siblings,
                        "ccbridge.boardserver": patch_board,
                        "ccbridge.term_start": lambda mod: patch_board(mod, None)}
        if child:
            self.patches["ccbridge.graphserver"] = patch_code
        setattr(self, MARK, True)

    def find_spec(self, fullname, path, target=None):
        if fullname not in self.patches or getattr(_BUSY, "on", False):     # re-entered by another such finder
            return None
        _BUSY.on = True
        try:
            return self._find(fullname, path, target)
        finally:
            _BUSY.on = False

    def _find(self, fullname, path, target):
        for f in sys.meta_path:
            if getattr(f, MARK, False) or not hasattr(f, "find_spec"):     # never another copy of this finder
                continue
            spec = f.find_spec(fullname, path, target)
            if spec is not None and spec.loader is not None:
                orig, then = spec.loader.exec_module, self.patches[fullname]

                def exec_module(module, _orig=orig):
                    _orig(module)
                    then(module)
                spec.loader.exec_module = exec_module
                return spec
        return None


def install(paths, child=False):
    ext = sys.modules.get("ccbridge.ext")
    if ext is not None:
        patch(ext, paths)
    if "ccbridge.siblings" in sys.modules:
        patch_siblings(sys.modules["ccbridge.siblings"])
    if "ccbridge.boardserver" in sys.modules:
        patch_board(sys.modules["ccbridge.boardserver"])
    if "ccbridge.term_start" in sys.modules:
        patch_board(sys.modules["ccbridge.term_start"], None)
    sys.meta_path[:] = [f for f in sys.meta_path if not getattr(f, MARK, False)]     # one finder: the newest paths
    sys.meta_path.insert(0, Finder(paths, child))


def keep_user_site():
    """Add the user site this process would have had without PYTHONUSERBASE (from its own HOME)."""
    saved = os.environ.pop("PYTHONUSERBASE", None)
    try:
        sp = site._get_path(site._getuserbase())
    except Exception:  # noqa: BLE001 - a private helper of site: without it, only this shim's site
        return
    finally:
        if saved is not None:
            os.environ["PYTHONUSERBASE"] = saved
    if os.path.isdir(sp) and sp not in sys.path:
        site.addsitedir(sp)


_JSON = os.path.join(os.path.dirname(os.path.abspath(__file__)), "plugin_paths.json")
if __name__ == "usercustomize" and os.path.isfile(_JSON):
    with open(_JSON, encoding="utf-8") as _fh:
        install(json.load(_fh), child=True)
    keep_user_site()
