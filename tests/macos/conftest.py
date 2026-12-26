# -*- coding: utf-8 -*-
"""The tests of `ccbridge/macos/`. They are left out of a run that does not name this folder (plain pytest,
`tests/run_suite.sh`, `tests/run_parallel.py`), except on a Mac. To run them anywhere:

    python3 -m pytest -q -p no:cacheprovider tests/macos"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def named(args, cwd):
    """Does one of pytest's paths or test ids lie in this folder?"""
    for a in args:
        p = os.path.realpath(os.path.join(cwd, str(a).split("::")[0]))
        if p == os.path.realpath(HERE) or p.startswith(os.path.realpath(HERE) + os.sep):
            return True
    return False


def pytest_ignore_collect(collection_path, config):
    if sys.platform == "darwin" or named(config.args, str(config.invocation_params.dir)):
        return None
    return True
