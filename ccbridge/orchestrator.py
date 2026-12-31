# -*- coding: utf-8 -*-
"""Tasks under beacon, driven by the orchestrator: create (with a worktree when needed), start, continue,
answer / verify through the ledger, finish (teardown, commit, merge), and the board / tick that tell the
orchestrator what needs it.

The code lives in the group modules (orch_base, orch_tasks, orch_finish, orch_plans, orch_board,
orch_problems, orch_review; Eureka: orch_goals, orch_reqs, eureka_role, eureka_store); this module re-exports every name, so `ccbridge.orchestrator.X` keeps working. The CLI
calls the orchestrator through this module (`orchestrator.X`), which is what tests patch."""
from . import config, digest, jobs, ledgerio, resources, stream, tasks, view, worktree  # noqa: F401
from .contract import beacon_prompt  # noqa: F401
from .runner import beacon_command, beacon_env, display_command, notify  # noqa: F401
from .orch_base import (  # noqa: F401
    WIRED_FILES, WORKER_OPEN, OrchestratorError, OperationFailed, refuse_inside_worker, refuse_mac_access, beacon_paths, inside, identity, run_steps,
    fail_job, NO_MODEL_SETS, APPROVAL_SETS, init_steps, write_graph, setup_step, ledger_state, ledger_op
)
from .orch_tasks import (  # noqa: F401
    create_task, _queue, _new_task_job, start_task, NOTE_SEP, continue_task, set_holds, mac_leak, ask_ve
)
from .orch_labback import give_back_lab  # noqa: F401
from .untrusted import check_mast  # noqa: F401,E402  (raises untrusted.MastRefused; Mast only through the plugin)
from .orch_finish import (  # noqa: F401
    is_wired, backups_in, backup_files, worktree_backups, redundant_backup, TRAILER_RE, _trailer_key,
    dedupe_trailers, _ends_in_trailer_block, with_trailers, _default_message, teardown, finish_task,
    _kept_worktree, abandon_task, commit_exclude, droppings_in,
    work_end, checkout_refusal, finish_checks, restart_board, finish_prepare, finish_close, merge_message
)
from .orch_plans import (  # noqa: F401
    PLAN_SETS, create_plan, _pairs, adopt_config, run_config, SLOT, board_open, plan_of, link_plan
)
from .plan_ties import plan_done  # noqa: F401
from .orch_plans import PRIORITIES, plan_priority, PLAN_TITLE_MAX, rename_dossier  # noqa: F401
from .orch_board import (  # noqa: F401
    STALL_WHYS, _ctx, task_view, attention, waits_for_finish, signals, board, board_items, tick, tick_items,
    usage_warning, usage_waits
)
from .orch_problems import (  # noqa: F401
    questions_text, problems_text, review_problem, MIN_REASON, MIN_TITLE, BEACON_API_URL, check_env, _check_where,
    check_verify_fails, _norm, _finish_hint, _state, add_problem, set_verify
)
from .merge_marks import hold as merge_hold  # noqa: F401,E402
from .next_shadow import report as merge_shadow  # noqa: F401,E402
from .joinmerge import bring as join_main  # noqa: F401,E402
from .merge_checks import verify_all_text as verify_all  # noqa: F401,E402
from .orch_merge import dequeue as merge_dequeue, enqueue as merge_enqueue, merge_items, merge_pending, merge_refusal, merge_status, merge_tick  # noqa: F401,E402,E501
from .orch_goals import (  # noqa: F401,E402
    BRIEF_SECTIONS, COVERAGE, COVERAGE_LEVELS, brief_problems, goal_new, goal_note, goal_brief, goal_lock, goal_show,
    goal_list
)
from .orch_reqs import (  # noqa: F401,E402
    KINDS as REQ_KINDS, VERDICTS, req_key, req_new, req_take, req_ask, req_reply, req_fail, req_reject, req_cancel,
    req_rule, check_rule, req_analyze, req_result, req_ack, req_observe, req_list, req_show, eureka_open, eureka_close,
    eureka_restart
)
from .eureka_sleep import req_sleep  # noqa: F401,E402
from .orch_reqchain import chain as req_chain, arm_lines as req_arm_lines, followup_line as req_followup_line  # noqa: F401,E402,E501
from .orch_ideas import idea_park, idea_list, idea_show, idea_promote, idea_drop  # noqa: F401,E402
from .eureka_role import caller_role, gate as role_gate, active as role_gate_active, require as role_require  # noqa: F401,E402,E501
from .eureka_store import (  # noqa: F401,E402
    resolve_goal, resolve_req, resolve_idea, OPEN as REQ_OPEN, TERMINAL as REQ_TERMINAL, TRANSITIONS as REQ_TRANSITIONS
)
from .orch_reqtasks import (  # noqa: F401,E402
    SETTLED_EXTRA, on_create, link_task, start_refusal, finish_refusal, release_waiting, usage, remaining, exhausted,
    eureka_items, req_sets, reap_panes, req_task_filter, nopane_reqs, pane_alive, caller as eureka_caller
)
from .orch_reqclose import abandon_req_tasks, abandon_canceled as abandon_canceled_reqs  # noqa: F401,E402
from .orch_board import token_audit_step, token_audit_items  # noqa: F401,E402
from .orch_decisions import (  # noqa: F401,E402
    DECISION_WORDS, decision_words, split_checklist, checklist_markers, decide as plan_decide,
    table as decisions_table, rows as decisions_rows, plan_warnings, new_step_lines, req_cancel_lines
)
from .orch_round import task_round  # noqa: F401,E402
from .orch_review import review_new, review_apply, review_skip, review_spec, review_checklist  # noqa: F401,E402
from .orch_vlint import lint as verify_lint  # noqa: F401,E402
from .orch_auto import auto_round, continue_ready  # noqa: F401,E402
from .orch_trigger import capture as continue_capture, trigger as continue_trigger  # noqa: F401,E402
from .orch_ident import identity as orch_identity, whoami as orch_whoami, HOW as ORCH_HOW  # noqa: F401,E402
from .orch_comm import (  # noqa: F401,E402
    post as orch_post, send as orch_send, inbox as orch_inbox, thread as orch_thread, unread as orch_unread,
    set_status as orch_set_status, touch as orch_touch, line_of as orch_msg_line, follow as orch_follow,
    reader as orch_reader, system_marked as orch_system_marked, ve_marked as orch_ve_marked
)
from .orch_aware import (  # noqa: F401,E402
    gather as orch_gather, text as orch_list_text, summary as orch_summary, pending as orch_pending,
    reply_line as orch_reply_line, named as orch_named, named_text as orch_named_text,
    unarmed as orch_unarmed, unarmed_line as orch_unarmed_line
)
from .orch_owner import (  # noqa: F401,E402
    adopt as plan_adopt, plan_next, show_lines as plan_show_lines, orphans as orphan_plans, refuse_not_owner,
    effective_owner, derived_owner
)
from .orch_person import give as plan_give  # noqa: F401,E402
from .orch_reqbg import start as req_bg_start, control as req_bg_control, listing as req_bg_list  # noqa: F401,E402
from .orch_handoff import orphans as handoff_orphans, handoff as plan_handoff  # noqa: F401,E402
from .recover import run as recover, board_items as recover_items  # noqa: F401,E402
