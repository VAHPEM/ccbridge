# -*- coding: utf-8 -*-
"""The shell a test runs for real where any login shell will do: `/bin/zsh` (a Mac's), else `/bin/bash`, else `/bin/sh`.
No test may need zsh (a plain Linux has none). `tests/fake_claude.py` is copied away from here: it has the same rule."""
import os

SHELL = next(s for s in ("/bin/zsh", "/bin/bash", "/bin/sh") if os.access(s, os.X_OK))
NAME = os.path.basename(SHELL)
