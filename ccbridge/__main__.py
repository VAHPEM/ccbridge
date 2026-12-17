import os

if os.environ.get("PYTHONSAFEPATH") == "ccbridge":      # set by bin/ccbridge for this process only: no child gets it
    del os.environ["PYTHONSAFEPATH"]

from .cli import main

raise SystemExit(main())
