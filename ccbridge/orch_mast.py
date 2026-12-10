# -*- coding: utf-8 -*-
"""Shim until W4-T8: `orch_mast` moved to the Mast plugin (`plugins/mast/ccbridge_mast/orch_mast.py`)."""
# This name IS that module (tests patching `ccbridge.orch_mast.X` reach it); no core module imports it. Plugin absent or
# broken: the import raises `ext.MastUnavailable` (fail closed). No `python -m` entry point ever ran this module.
import importlib
import sys

from . import ext

ext.require_mast("ccbridge.orch_mast (moved to the Mast plugin)")
sys.modules[__name__] = importlib.import_module("ccbridge_mast.orch_mast")
