# -*- coding: utf-8 -*-
"""Shim until W4-T8: `mast_repotest` moved to the Mast plugin (`plugins/mast/ccbridge_mast/mast_repotest.py`)."""
# This name IS that module (tests patching `ccbridge.mast_repotest.X` reach it); no core module imports it. Plugin absent or
# broken: the import raises `ext.MastUnavailable` (fail closed). No `python -m` entry point ever ran this module.
import importlib
import sys

from . import ext

ext.require_mast("ccbridge.mast_repotest (moved to the Mast plugin)")
sys.modules[__name__] = importlib.import_module("ccbridge_mast.mast_repotest")
