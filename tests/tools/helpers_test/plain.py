"""Baseline (b) for the reader: what plain code says about the output of a command. No model.

The code moved to `ccbridge/helper_read.py` (`ccbridge read` uses it). Here it runs with the patterns that were frozen before the trial
(`forms=False`), so `reader.py score` gives the numbers of docs/design/HELPERS.md."""
import functools
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))

from ccbridge import helper_read  # noqa: E402
from ccbridge.helper_read import RAISED, cut  # noqa: E402,F401

facts = functools.partial(helper_read.facts, forms=False)
frame = functools.partial(helper_read.frame, forms=False)
answer = functools.partial(helper_read.answer, forms=False)
short = functools.partial(helper_read.short, forms=False)
