# -*- coding: utf-8 -*-
"""What the test suite removes from its own environment before any test runs (`tests/conftest.py` calls `scrub`).

The suite is run as a beacon verify through ccbridge's ledger helper and inside worker sessions, so it inherits the
variables ccbridge and beacon set for their children; a test that copies `os.environ` would pass them on:
- `CCBRIDGE_KILL_TAG` (`ledgerio._popen_tagged`: proctree appends its tags to an inherited one),
- the worker guard `BEACON_RUN` / `BEACON_WATCHDOG` / `CLAUDECODE` (`refuse_inside_worker`),
- the rest of a verify's environment (`orch_problems.check_env`, `ledgerio.run_check` / `helper_env`, beacon's MCP
  config env block): `BEACON_CANDIDATE`, `BEACON_API_URL`, `BEACON_API_KEY`, `BEACON_API_KEY_FILE`, and PYTHONPATH =
  beacon_home (an entry that holds a `beacon` package is dropped, the rest of PYTHONPATH stays),
- the API keys `runner.child_env` strips (`runner.API_KEYS`),
- every `CCBRIDGE_*` variable: ccbridge's own configuration (`config._ENV`, `CCBRIDGE_HOME`, `CCBRIDGE_NO_WINDOW`,
  `CCBRIDGE_MAX_PARALLEL`, `CCBRIDGE_GRAPH_PORT`, `CCBRIDGE_LEDGER_TIMEOUT`, ...) and the test seams
  (`CCBRIDGE_TEST_RACE_DIR`, `timing_gate`'s `CCBRIDGE_TEST_*`); each test sets the ones it needs itself,
- `XPC_SERVICE_NAME` (launchd's job label: equal to the board agent's, `boardserver.under_launchd` would hold).
Standard library only, no ccbridge import (conftest runs before the tests put ccbridge on sys.path)."""
import os

PREFIXES = ("CCBRIDGE_",)
NAMES = ("BEACON_RUN", "BEACON_WATCHDOG", "CLAUDECODE",
         "BEACON_CANDIDATE", "BEACON_API_URL", "BEACON_API_KEY", "BEACON_API_KEY_FILE",
         "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "XPC_SERVICE_NAME")
CLAUDE_PREFIX = "ccbridge-test-config-"     # conftest: the suite's CLAUDE_CONFIG_DIR, a temporary directory
AT_START = None     # conftest: (os.environ, sys.path) right after the scrub, before any test (tests then set their own)


def is_beacon_home(entry):
    return bool(entry) and os.path.isfile(os.path.join(entry, "beacon", "__init__.py"))


def scrubbed(name):
    return name in NAMES or name.startswith(PREFIXES)


def scrub(environ=None, path=None):
    """Remove those variables from `environ` (os.environ) and every beacon_home entry from its PYTHONPATH and from
    `path` (sys.path, when given). -> the names removed (PYTHONPATH counts when an entry was dropped)."""
    environ = os.environ if environ is None else environ
    gone = sorted(k for k in environ if scrubbed(k))
    for k in gone:
        del environ[k]
    pp = environ.get("PYTHONPATH")
    if pp is not None:
        keep = [e for e in pp.split(os.pathsep) if not is_beacon_home(e)]
        if len(keep) != len(pp.split(os.pathsep)):
            gone.append("PYTHONPATH")
            if any(keep):
                environ["PYTHONPATH"] = os.pathsep.join(keep)
            else:
                del environ["PYTHONPATH"]
    if path is not None:
        path[:] = [e for e in path if not is_beacon_home(e)]
    return gone
