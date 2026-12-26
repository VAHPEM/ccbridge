# -*- coding: utf-8 -*-
"""`store_off` or the import after it, in a process of its own that is killed the N-th time it reaches a step: python store_off_child.py STEP [N] [off | import].
The tests start it through `detach`, as the suite may run below a job."""
import os
import signal
import sys

import store_home
from ccbridge import store_import, store_off, store_quiet

step, left, what = sys.argv[1], int((sys.argv[2:] or ["1"])[0]), (sys.argv[3:] or ["off"])[0]
store_quiet._watches = store_home.readable_watches(store_quiet._watches)


def die(at):
    global left
    if at == step:
        left -= 1
        if not left:
            os.kill(os.getpid(), signal.SIGKILL)


store_off._at = store_import._at = die
try:
    code = store_off.run() if what == "off" else store_import.run()
except store_off.store.StoreError as e:
    print(f"error: {e}")
    code = 1
sys.exit(code)
