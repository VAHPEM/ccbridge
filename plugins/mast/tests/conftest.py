# -*- coding: utf-8 -*-
"""The Mast plugin's tests run in ccbridge's hermetic environment: this loads `tests/conftest.py` of the
checkout (scrubbed env, temporary Claude config, no real Terminal / launchd, its autouse fixtures) and puts the
checkout, its test helpers and these tests (they import each other) on sys.path; the plugin itself is loaded
by `ccbridge.ext` from the config's `plugins.mast` (default: this checkout's `plugins/mast`). Run: `python3 -m pytest -q plugins/mast/tests`.
(A later wave, when the plugin has its own repo, makes this standalone.)"""
import importlib.util
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
for _p in (os.path.join(_ROOT, "plugins", "mast", "tests"), os.path.join(_ROOT, "tests"), _ROOT):
    sys.path.insert(0, _p)

import hermetic_env  # noqa: E402

_core = getattr(hermetic_env, "LOADED", None)   # `pytest tests plugins`: tests/conftest.py already ran, never twice
if _core is None:
    _spec = importlib.util.spec_from_file_location("ccbridge_tests_conftest",
                                                   os.path.join(_ROOT, "tests", "conftest.py"))
    _core = importlib.util.module_from_spec(_spec)
    sys.modules[_spec.name] = _core
    _spec.loader.exec_module(_core)
# its fixtures (all named `_...`) count for the tests here too
globals().update({k: v for k, v in vars(_core).items() if k.startswith("_") and not k.startswith("__")
                  and k not in globals()})
