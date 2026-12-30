# -*- coding: utf-8 -*-
"""Loaded by pytest before any test module: the suite is hermetic against the variables ccbridge and beacon set for
their children (a verify through the ledger helper, a worker session): `hermetic_env.scrub` removes them from this
process's environment (and every beacon_home from PYTHONPATH / sys.path), so no test and no child a test starts from
`os.environ` sees them. Each test sets what it needs itself (scratch CCBRIDGE_HOME, fake beacon, ...)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import box_hides  # noqa: E402
import hermetic_env  # noqa: E402
import leftovers  # noqa: E402
import ollama_guard  # noqa: E402
import plugin_checkouts  # noqa: E402
import term_guard  # noqa: E402
import tmp_owner  # noqa: E402
from leftovers import pytest_sessionfinish  # noqa: E402,F401  (no process outlives the run)

_INHERITED_HOME = os.path.expanduser(os.environ.get("CCBRIDGE_HOME") or "") or None      # by the real HOME
_START_HOME = os.path.realpath(os.path.expanduser("~/.ccbridge"))    # by $HOME; `term_guard` knows the password file's
plugin_checkouts.resolve(os.environ)    # CCBRIDGE_MAST_SRC / CCBRIDGE_TOKAUDIT_SRC: before the scrub, the real HOME
hermetic_env.scrub(os.environ, sys.path)
# no labhand server that a test or its child starts connects to the desktop of the user who is logged in (it can only close that way)
os.environ["LABHAND_REAL_BLOCKED"] = "1"
# never the real user's units, LaunchAgents or desktop files, in children too: a HOME of the suite's own
# (all folders of this process are in one, with a record of its owner: a later run removes a killed one's, `tmp_owner`)
tmp_owner.MARK = os.getpid(), leftovers.RUN
_RUN = tmp_owner.run_folder()
_SUITE_HOME = os.path.join(_RUN, "userhome")
os.mkdir(_SUITE_HOME, 0o700)
hermetic_env.user_home(os.environ, _SUITE_HOME)
# the plugins come from the plugin checkouts, here and in every child (a user site through PYTHONUSERBASE)
_USER_BASE = os.path.join(_RUN, "usersite")
os.mkdir(_USER_BASE, 0o700)
plugin_checkouts.setup(os.environ, _USER_BASE)
# never the real ~/.claude: Claude Code's config dir is a temporary one (a test that needs its own sets it)
os.environ["CLAUDE_CONFIG_DIR"] = os.path.join(_RUN, hermetic_env.CLAUDE_DIR)
os.mkdir(os.environ["CLAUDE_CONFIG_DIR"], 0o700)
# labhand is registered there, or every `--allow-labhand --no-mast` start is refused (`tests/test_labcheck.py` sets its own)
with open(os.path.join(os.environ["CLAUDE_CONFIG_DIR"], ".claude.json"), "w") as _fh:
    _fh.write('{"mcpServers": {"labhand": {"command": "/bin/true", "args": []}}}')
from no_real_terminal import _no_real_terminal  # noqa: E402,F401  (osascript / open shims first on PATH; per-test guard)
hermetic_env.AT_START = dict(os.environ), list(sys.path)   # what the tests start from (tests then set their own)
hermetic_env.LOADED = sys.modules[__name__]   # a plugin's conftest reuses this module: the setup runs once per process
# never the real launchd: a launchctl that refuses everything (a test that wants one sets its own fake), so no
# board start (`boardserver.agent_target` / kickstart) in a test or its children reaches the real LaunchAgent
_NO_LAUNCHCTL = os.path.join(_RUN, "launchctl", "launchctl")
os.mkdir(os.path.dirname(_NO_LAUNCHCTL), 0o700)
with open(_NO_LAUNCHCTL, "w") as _fh:
    _fh.write("#!/bin/sh\necho 'launchctl: refused in tests' >&2\nexit 1\n")
os.chmod(_NO_LAUNCHCTL, 0o755)
os.environ["CCBRIDGE_LAUNCHCTL"] = _NO_LAUNCHCTL
# never the real DNS: every board a test starts runs `recover --source boot`, which looks up the API's host and, while
# that fails, looks again every 10 s for 10 minutes: one resolver hiccup left it running past the end of the tests
os.environ["CCBRIDGE_NET_HOST"] = "127.0.0.1"
# never the real ~/.mast/audit (the Log tab's standalone Mast source): a folder that does not exist, here and in
# children (a test of that source removes the variable and sets HOME)
os.environ["CCBRIDGE_MAST_AUDIT"] = os.path.join(os.path.dirname(_NO_LAUNCHCTL), "no-mast-audit")
# never the real Ollama (other projects measure with it): `pause_ollama` has none to ask, here and in children; a test
# that wants one sets its own fake server's address. `ollama_guard` refuses its port to everything in this process
os.environ["CCBRIDGE_OLLAMA_URL"] = "off"
# never this machine's /tmp: how full it is right now must not put a line on a test's board (`tmpspace`)
os.environ["CCBRIDGE_TMP_CHECK"] = "off"
term_guard.install(os.environ, _INHERITED_HOME)   # L1: termsess refuses the real ccbridge home(s), children too
# ... and the suite's own ~/.ccbridge: a test without a ccbridge home of its own is refused, as in the real one
_SUITE_CCB = os.path.join(_SUITE_HOME, ".ccbridge")
os.environ[term_guard.ENV] += os.pathsep + _SUITE_CCB

import pytest  # noqa: E402


def _outside_this_run():
    """P12: `refuse_inside_worker` refuses any process under a job runner (of any home), and a worker runs this suite
    under its own job: in this process the suite's own ancestors, session and group are not looked past (children a
    test starts get no such boundary: real-process tests run detached). No test has set its own home yet: on Linux this
    first `ps` would record the boot in the user's real ~/.ccbridge."""
    from ccbridge import bootinfo, orch_base, proctree
    with bootinfo.writes_nothing():
        plain = proctree._ps(proctree.PS_NOENV) or {}
    chain, p = [], os.getppid()
    while p in plain and p > 1 and p not in chain:
        chain.append(p)
        p = plain[p][0]
    out = set(chain) | {p, os.getsid(0), os.getpgid(0)}
    orch_base.OUTSIDE = frozenset(x for x in out if x and x > 1)
    return plain


# the real term dir from here on; (pid, start) of this pytest: what its descendants make there is this run's
_REAL_TERM = term_guard.Watch(term_guard.me(), term_guard.outsiders(_outside_this_run(), suites=leftovers.marked()))


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    """A missing plugin checkout: ONE line naming it and its variable (the tests that need it fail, never skip)."""
    if plugin_checkouts.MISSING and exitstatus != 0:
        for line in plugin_checkouts.MISSING.values():
            terminalreporter.write_line(line, red=True, bold=True)
    if _REAL_TERM.line():
        terminalreporter.write_line(_REAL_TERM.line())
    leftovers.pytest_terminal_summary(terminalreporter)
    box_hides.summary(terminalreporter)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    """What the box hides from a test is counted, and has to be run elsewhere (`box_hides.check`)."""
    box_hides.check((yield).get_result())


@pytest.hookimpl(hookwrapper=True)
def pytest_make_collect_report(collector):
    """The same for a file that skips as a whole (`pytest.skip` or `importorskip` at module level): it has no test report."""
    box_hides.check((yield).get_result())


@pytest.fixture(scope="session", autouse=True)
def _own_basetemp(request, tmp_path_factory):
    """pytest's folders go into this process's own, and only those of failed tests stay (`tmp_owner`)."""
    tmp_owner.own_basetemp(request.session, tmp_path_factory)


@pytest.fixture(autouse=True)
def _no_real_launch_agent(monkeypatch, tmp_path_factory):
    """The Mac's board LaunchAgent plist is the host's: in this process it is never found (a test that wants one
    patches `cli_autostart.plist_path` or HOME itself; children get the suite's HOME and the refusing launchctl above). So
    is Linux's unit file (`systemctl` / `loginctl`: the refusing shims of `no_real_terminal`)."""
    from ccbridge import autostart_linux, cli_autostart
    monkeypatch.setattr(cli_autostart, "plist_path", lambda: tmp_path_factory.getbasetemp() / "no-agent.plist")
    monkeypatch.setattr(autostart_linux, "unit_path", lambda: tmp_path_factory.getbasetemp() / "no-agent.service")


@pytest.fixture(autouse=True)
def _no_host_bridges(monkeypatch):
    """The Mac's bridge interfaces (the Mast plugin's `mast_protect.bridge_nets`) are the host's, not the test's: none
    by default (a test that wants some passes ifconfig text or patches `_ifconfig` itself). Kept here, not in the
    ccbridge-mast tests: core tests (`test_term_secret_deny`) wire --mast in-process too."""
    from ccbridge import ext
    mod = ext.mast()
    if mod is not None:
        monkeypatch.setattr(mod.mast_protect, "_ifconfig", lambda: "")


@pytest.fixture(autouse=True)
def _no_real_memory(request, monkeypatch):
    """The Mac's memory (`bootinfo.memory_ok`: real sysctl) is the host's: the Eureka scheduler's and boot restore's
    memory guard says "enough" by default, so no result depends on this machine's free memory (a test of the guard
    patches it to False / None itself; `tests/test_bootinfo.py` tests the real function)."""
    if request.module.__name__.rpartition(".")[2] == "test_bootinfo":
        return
    from ccbridge import bootinfo
    monkeypatch.setattr(bootinfo, "memory_ok", lambda cfg=None: (True, "test: the Mac's memory is not read"))


@pytest.fixture(autouse=True)
def _no_real_boot_json(monkeypatch):
    """Linux: any `ps` may record this boot (`bootinfo.first_btime`). From a test without a home of its own that would go
    to the user's real ~/.ccbridge: refused (first_btime then takes the btime as it is)."""
    if not sys.platform.startswith("linux"):
        return
    from ccbridge import bootinfo, config
    real, update = term_guard.real_homes(_INHERITED_HOME) + [_START_HOME, _SUITE_CCB], bootinfo.update

    def guarded(*a, **kw):
        if os.path.realpath(config.home()) in real:
            raise OSError("test: the real ~/.ccbridge/boot.json is not written")
        return update(*a, **kw)
    monkeypatch.setattr(bootinfo, "update", guarded)


@pytest.fixture
def store_db(request, tmp_path, monkeypatch):
    """A database of this test's own in the suite's PostgreSQL (`store_cluster.Database`), and a CCBRIDGE_HOME that leads to it."""
    import store_cluster
    from ccbridge import store
    home = tmp_path / "store-home"
    home.mkdir(mode=0o700)
    monkeypatch.setenv("CCBRIDGE_HOME", str(home))
    db = store_cluster.Database(home)
    # the same tests, with config `door` on wherever `store` is; the door's own open one themselves
    import door_case
    if door_case.wanted():
        with door_case.everywhere(home):
            yield db
    else:
        yield db
    store.close()
    db.drop()


@pytest.fixture(autouse=True)
def _door_leaves_out(request):
    """With `STORE_TESTS_DOOR=1`: the few tests that mean nothing at the store's door, each with its reason (`door_case`)."""
    if os.environ.get("STORE_TESTS_DOOR") == "1":
        import door_case
        door_case.left_out(getattr(request.node, "originalname", None) or request.node.name)


@pytest.fixture(autouse=True)
def _no_noting_left():
    """`runner.spawn_child` starts a thread that reads the job's files until `runner.main` stops it; a test that calls it
    alone leaves it behind, and it then reads files inside every later test's mocks."""
    yield
    leftovers.stop_noting()


@pytest.fixture(autouse=True)
def _no_runner_left():
    """A test that made this process a job's runner (`store_jobrun.begin`): the next one's lines to the door are a command's again."""
    yield
    client = sys.modules.get("ccbridge.store_door_client")
    if client is not None and client._runner:
        client._runner.clear()
        client.drop()


@pytest.fixture(autouse=True)
def _no_real_ollama(monkeypatch):
    """A connection to Ollama's port is refused, and the test that tried it fails (also when its code swallowed that)."""
    guard = ollama_guard.Guard(monkeypatch)
    yield guard
    if guard.tried:
        pytest.fail(f"Ollama guard: this test tried to reach the real Ollama: {guard.tried}", pytrace=False)


@pytest.fixture(autouse=True)
def _no_runs_writer(monkeypatch):
    """The board's runs writer (`webwriter`) serves a snapshot up to `EVERY` s old: tests that change a file and ask
    at once expect the change, so every request builds unless a test turns it on (`tests/test_runs_writer.py`)."""
    from ccbridge import webwriter
    monkeypatch.setattr(webwriter, "ENABLED", False)
    yield
    webwriter.stop_all()


@pytest.fixture(autouse=True)
def _term_real_home_guard():
    """L1: no test leaves a pane host running (each host a test started is stopped, and the test fails), and no test
    adds anything to the real `~/.ccbridge/term/` (the first test after which it is there fails loudly, once). What the
    user's own board or Claude Code makes there meanwhile is one line at the end (`term_guard.Watch`)."""
    from ccbridge import termsess
    with term_guard.Recorder(termsess) as rec:
        yield
    left = rec.leftovers()
    new = _REAL_TERM.check()
    if left or new:
        pytest.fail(f"Terminal guard (L1): pane hosts left running {left}; new entries in the real "
                    f"~/.ccbridge/term {sorted(new)}", pytrace=False)


class _NoBackgroundOS:
    """`stopall_bg.osl` in tests: this Mac's processes and launchd jobs are never looked at, signalled or started."""

    def ps(self, env=True):
        return {}

    def launchctl(self, args):
        return (0, "PID\tStatus\tLabel\n", "") if list(args) == ["list"] else (None, "", "test: no real launchctl")

    def procargs(self, pid):
        return None

    def files(self, pid):
        return {}

    def uid(self):
        return 501

    def kill(self, pid, sig):
        raise AssertionError("test: a real kill from stopall_bg")

    killpg = kill

    def spawn(self, argv, cwd, env, out, err):
        raise AssertionError("test: a real start from stopall_bg")


@pytest.fixture(autouse=True)
def _no_real_background_work(monkeypatch):
    """Stop all's background-work layer (`stopall_bg.osl`) and its safe-stop driver (`stopall_safe.spawn_driver`) are
    the host's: a test that wants them injects its own fake (never a real kill, launchctl call or detached driver)."""
    from ccbridge import stopall_bg, stopall_safe
    monkeypatch.setattr(stopall_bg, "osl", _NoBackgroundOS())
    monkeypatch.setattr(stopall_safe, "spawn_driver", lambda: None)
