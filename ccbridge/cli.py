# -*- coding: utf-8 -*-
"""ccbridge command line. Exit codes: 0 ok, 1 an operation failed (OperationFailed, git / timeout / file errors:
inspect the state), 2 usage or refused (UsageError, OrchestratorError, an unknown or ambiguous job / task id:
nothing was changed), 3 still running / nothing needs you yet (EXIT_RUNNING).

Each command's handler lives in its group module (cli_jobs, cli_tasks, cli_ledger, cli_plans, cli_board,
cli_admin, cli_frozen, cli_stray, cli_term, cli_autostart, cli_repo, cli_watch, cli_goals, cli_reqs, cli_ab, cli_account, cli_review; shared helpers in
cli_base), its parser in cli_parser (Eureka's in cli_parser_eureka). This module
re-exports every name (`ccbridge.cli.X`) and holds `main`."""
import subprocess
import sys

from . import __version__, config, digest, eureka_role, jobs, orchestrator, resources, tasks, view  # noqa: F401
from . import cli_next, cli_rules, orch_ident, orch_owner, repoid, store_door_switch, store_door_list, watch_round
from .orchestrator import OperationFailed, OrchestratorError
from .worktree import GitError
from .runner import beacon_command  # noqa: F401
from .cli_base import UsageError, find_claude, read_text_arg, wait_for, resolve_refs  # noqa: F401
from .cli_jobs import launch, cmd_run, cmd_resume, cmd_beacon  # noqa: F401
from .cli_tasks import _tail  # noqa: F401
from .cli_ledger import cmd_questions  # noqa: F401
from .cli_plans import _ledger  # noqa: F401
from .cli_board import cmd_tick, _tick_baseline  # noqa: F401
from .cli_admin import cmd_cleanup  # noqa: F401
from .cli_frozen import frozen_row  # noqa: F401
from .cli_stray import stray_rows  # noqa: F401
from .cli_term import (  # noqa: F401
    cmd_term
)
from .cli_repo import (  # noqa: F401
    cmd_repo
)
from .cli_watch import cmd_watch, watch  # noqa: F401
from .cli_overview import cmd_overview_watch  # noqa: F401
from .cli_reqs import cmd_eureka_restart  # noqa: F401
from .cli_log import (  # noqa: F401
    cmd_log
)
from . import cli_find
from .cli_read import cmd_read  # noqa: F401
from .cli_reader import cmd_reader  # noqa: F401
from .cli_orch import cmd_orch_inbox  # noqa: F401
from .cli_parser import (  # noqa: F401
    build_parser
)


def _never_fail_on_a_name():
    """A strict stdout / stderr escapes what it cannot encode (a file name that is not UTF-8): a print after a finished
    move must not raise (UnicodeEncodeError is a ValueError: it would end as "refused, nothing was changed")."""
    for out in (sys.stdout, sys.stderr):
        if getattr(out, "errors", None) == "strict" and hasattr(out, "reconfigure"):
            out.reconfigure(errors="backslashreplace")


def main(argv=None):
    _never_fail_on_a_name()
    ap = build_parser()
    args = ap.parse_args(argv)
    if args.command in store_door_list.DIRECT:
        return store_door_switch.as_core(_main)(args)
    return _main(args)


def _main(args):
    try:
        name = getattr(args, "as_name", None)
        orch_ident.set_as(name if isinstance(name, str) else None)   # `--as app:NAME`: an address, no privilege
        with watch_round.one(), cli_find.before(args):       # one look at the pane hosts for the gates
            resolve_refs(args)          # short names (P3.T2, S<n>, C<n>) -> ids, before any gate or handler
            eureka_role.gate(args)      # the role table (Ve's shell / Cowork: one glob): before any handler
            orch_owner.guard(args)      # an adopted plan: its old owner's write ops refused (nothing written)
        with cli_next.hand(args):       # a command on a task: no step by rule meanwhile
            code = args.fn(args) or 0
        if code == 0:
            orch_owner.after(args)      # an older plan's first plan op writes its owner once
        if not args.command.startswith("_") and args.command not in ("serve", "find"):   # not the runner / server, nor what writes nothing
            orchestrator.orch_touch()   # the caller's last_seen: at most one small write a minute, never fails
        cli_rules.after(args, code)     # the rules of the step this command belongs to, once per conversation
        return code
    except OperationFailed as e:        # before OrchestratorError, its base class
        print(f"ccbridge: {e}", file=sys.stderr)
        return 1
    except (UsageError, OrchestratorError, repoid.Ambiguous, repoid.RepositoryListUnreadable) as e:
        print(f"ccbridge: {e}", file=sys.stderr)
        return 2
    except LookupError as e:    # tasks / jobs .resolve: an unknown or ambiguous id, nothing attempted
        print(f"ccbridge: {e}", file=sys.stderr)
        return 2 if type(e) is LookupError else 1      # a stray KeyError / IndexError is a failure, not a refusal
    except BrokenPipeError:     # before OSError, its base class
        return 125 if args.command == "test" else 0     # never 0 without the tests' own 0
    except (GitError, subprocess.TimeoutExpired, OSError) as e:    # a git, timeout or file failure: no traceback
        msg = " ".join(str(e).split())
        print(f"ccbridge: {msg if isinstance(e, GitError) else type(e).__name__ + ': ' + msg}", file=sys.stderr)
        return 1
