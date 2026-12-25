import os

if os.environ.get("PYTHONSAFEPATH") == "ccbridge":      # set by bin/ccbridge for this process only: no child gets it
    del os.environ["PYTHONSAFEPATH"]
    from . import cli_read
    cli_read.LAUNCHED = True                            # `ccbridge read -- CMD`: CMD gets the PYTHONPATH from before bin/ccbridge

from .cli import main  # noqa: E402

raise SystemExit(main())
