# -*- coding: utf-8 -*-
"""The start of the detached check in the tests of a merge by rule with config `store` "on"."""
import test_next_merge
from timing_gate import sitecustomize

# in the detached check: the client is found, the box stays off (`timing_gate.sitecustomize._store_on`)
SITE = f"import os, sys\nsys.path.append(os.environ[{sitecustomize.STORE_ENV!r}])\n" + test_next_merge.SITE + (
    "from ccbridge import box\nbox.on = lambda cfg=None: False\n")
