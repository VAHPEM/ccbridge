# -*- coding: utf-8 -*-
"""What a scenario says about itself: the requirement ids it checks, and whether Python is known to do otherwise there.
`tests/test_scenario_cover.py` reads both from the file and compares them with the part's list."""
import functools
import re

import world


def checks(*ids):
    """The requirements of docs/core/spec/ that this scenario shows."""
    def mark(f):
        f.checks = ids
        return f
    return mark


def differs(ident, part, sees):
    """Python does otherwise than requirement `ident`: with `part` on Python the scenario has to fail with an assertion whose text matches `sees`.
    It is red when it passes there, and when it fails for anything else. With the part on Rust it has to pass like every other."""
    def mark(f):
        @functools.wraps(f)
        def scenario(*args, **kw):
            if world.parts().get(part, "python") == "rust":
                return f(*args, **kw)
            try:
                f(*args, **kw)
            except AssertionError as e:
                if re.search(sees, str(e).partition(world.NOW)[0]):      # not in the state told behind it
                    return None
                raise
            raise AssertionError(f"{ident} holds on Python now: take `differs` from the scenario, the list and the specification")
        scenario.differs = ident
        return scenario
    return mark
