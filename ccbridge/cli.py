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
from .runner import beacon_command, beacon_env, claude_command, display_command  # noqa: F401
from .cli_base import (  # noqa: F401
    EXIT_RUNNING, UsageError, find_claude, _executable, read_text_arg, read_brief, title_of, check_mode, wait_for,
    resolve_refs
)
from .cli_names import cmd_rename, cmd_names  # noqa: F401
from .cli_jobs import (  # noqa: F401
    launch, cmd_run, cmd_resume, cmd_beacon, cmd_status, cmd_wait, cmd_digest, cmd_result, cmd_tail, cmd_view,
    cmd_window, cmd_stop, cmd_list
)
from .cli_tasks import (  # noqa: F401
    _holds_arg, cmd_task_new, cmd_task_list, _tail, cmd_task_show, cmd_task_continue, cmd_task_finish,
    cmd_task_abandon, cmd_task_hold, cmd_task_ask_ve, cmd_task_note
)
from .cli_ledger import (  # noqa: F401
    cmd_questions, cmd_answer, cmd_verify, cmd_problems, cmd_review_problem, cmd_problem_add,
    cmd_problem_set_verify, cmd_pick, cmd_reopen, cmd_lead
)
from .cli_plans import (  # noqa: F401
    cmd_plan_new, _ledger, cmd_plan_start, cmd_plan_add, cmd_plan_evidence, cmd_plan_close, cmd_plan_propose,
    stream_one_line, cmd_graph, cmd_plan_link, cmd_plan_done, cmd_plan_decide, cmd_plan_decisions
)
from .cli_plans import cmd_plan_priority, cmd_plan_show, cmd_plan_adopt, cmd_plan_next  # noqa: F401
from .cli_plans import cmd_plan_orphans, cmd_plan_handoff  # noqa: F401
from .cli_board import (  # noqa: F401
    cmd_resources, cmd_board, cmd_tick, _tick_baseline, cmd_recover
)
from .cli_stopall import cmd_stop_all, cmd_restart_all  # noqa: F401
from .cli_pause import cmd_pause  # noqa: F401
from .cli_admin import (  # noqa: F401
    cmd_cleanup, cmd_window_internal, cmd_run_config, cmd_config, cmd_doctor
)
from .cli_frozen import (  # noqa: F401
    cmd_refresh_frozen, frozen_row, source_state
)
from .cli_stray import (  # noqa: F401
    cmd_stray, stray_rows
)
from .cli_term import (  # noqa: F401
    cmd_term
)
from .cli_app import cmd_app  # noqa: F401
from .cli_autostart import (  # noqa: F401
    cmd_autostart, cmd_serve
)
from .cli_repo import (  # noqa: F401
    cmd_repo
)
from .cli_watch import (  # noqa: F401
    cmd_watch, watch, event_line
)
from .cli_overview import cmd_overview, cmd_overview_restart, cmd_overview_watch  # noqa: F401
from .cli_goals import (  # noqa: F401
    cmd_goal_new, cmd_goal_note, cmd_goal_brief, cmd_goal_lock, cmd_goal_show, cmd_goal_list
)
from .cli_reqs import (  # noqa: F401
    cmd_req_new, cmd_req_take, cmd_req_ask, cmd_req_reply, cmd_req_rule, cmd_req_result, cmd_req_fail,
    cmd_req_reject, cmd_req_cancel, cmd_req_ack, cmd_req_observe, cmd_req_list, cmd_req_show, cmd_eureka_open,
    cmd_eureka_close, cmd_eureka_analyze, cmd_eureka_restart, cmd_req_sleep
)
from .cli_reqbg import cmd_req_bg_control, cmd_req_bg_list, cmd_req_bg_start  # noqa: F401
from .cli_ideas import (  # noqa: F401
    cmd_idea_park, cmd_idea_list, cmd_idea_show, cmd_idea_promote, cmd_idea_drop
)
from .cli_ab import cmd_ab, cmd_advise  # noqa: F401
from .cli_account import cmd_add as cmd_account_add, cmd_list as cmd_account_list, cmd_remove as cmd_account_remove, cmd_use as cmd_account_use  # noqa: F401
from .cli_merge import cmd_merge_dequeue, cmd_merge_enqueue, cmd_merge_hold, cmd_merge_shadow, cmd_merge_status, cmd_task_join_main, cmd_verify_all  # noqa: F401
from .cli_review import cmd_review_new, cmd_review_apply, cmd_task_round  # noqa: F401
from .cli_factory import cmd_factory  # noqa: F401
from .cli_store import cmd_share, cmd_store  # noqa: F401
from .cli_log import (  # noqa: F401
    cmd_log
)
from . import cli_find
from .cli_find import cmd_find  # noqa: F401
from .cli_read import cmd_read  # noqa: F401
from .cli_reader import cmd_reader  # noqa: F401
from .cli_people import cmd_person, cmd_usage  # noqa: F401
from .cli_rules import cmd_rules  # noqa: F401
from .cli_test import cmd_test  # noqa: F401
from .cli_orch import cmd_orch_list, cmd_orch_status, cmd_orch_msg, cmd_orch_inbox, cmd_orch_thread  # noqa: F401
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
        if not args.command.startswith("_") and args.command not in ("serve", "find"):   # not the runner / window / server, nor what writes nothing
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
