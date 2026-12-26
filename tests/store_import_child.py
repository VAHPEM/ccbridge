# -*- coding: utf-8 -*-
"""`store_import` in a process of its own that is killed when it reaches a step: python store_import_child.py STEP [import | abort]. "in the copy": after
the last file, before the list that says the copy is whole. "" kills nothing."""
import os
import signal
import sys

import store_home
from ccbridge import orch_ident, store_files, store_import, store_quiet

step, what = sys.argv[1], (sys.argv[2:] or ["import"])[0]
orch_ident.worker_above = lambda host_tag=None: False
store_quiet._watches = store_home.readable_watches(store_quiet._watches)


def die(at):
    if at == step:
        os.kill(os.getpid(), signal.SIGKILL)


store_import._at = die
if step == "in the copy":
    store_files.os = type("os", (), {"__getattr__": lambda self, n: (lambda: die(step)) if n == "sync" else getattr(os, n)})()
if step == "half switched":
    store_import.config.save = lambda *a, **k: die(step)
try:
    code = store_import.abort() if what == "abort" else store_import.run()
except store_import.store.StoreError as e:
    print(f"error: {e}")
    code = 1
sys.exit(code)
