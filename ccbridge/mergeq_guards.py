# -*- coding: utf-8 -*-
"""The one list of guard tests (`GUARDS`, the default of config `merge_shortlist`): fast, stable tests that look at the
whole repository or at a list of it (tables of files, line caps, size limits of documents, texts that several files
quote), so a change anywhere can turn them red. The merge queue runs them before a whole suite
(`mergeq_patch.shortlist`), a worker before its last candidate (`tests/premerge.py`).

An entry is a test file, one class or test of it (`file::Class`, `file::[Class::]test`), or either of a plugin checkout, written with that repository's
name in front (`ccbridge-tokaudit/tests/...`). What a tree does not have is skipped. The queue runs the list in one
pytest, one test after the other: keep that under 30 s, and name single tests of a slow file."""
import os
import re
import shlex

from . import siblings

PLUGINS = {"ccbridge-mast": ("CCBRIDGE_MAST_SRC", "ccbridge_mast"),        # as tests/run_suite.sh finds them
           "ccbridge-tokaudit": ("CCBRIDGE_TOKAUDIT_SRC", "ccbridge_tokaudit")}
SUITE = "tests/run_suite.sh"        # only this suite takes a plugin checkout's tests

GUARDS = [ln for ln in """
# tables of files, modules, writers and commands
tests/test_store_inventory.py
tests/test_store_schema.py
tests/test_claude_md.py
tests/test_area_rules.py
tests/test_plugin_tokaudit.py
tests/test_run_suite.py
tests/test_stdlib_only.py
tests/test_ports.py
tests/test_public_text.py
tests/test_old_pages_gone.py
tests/test_core_spec.py
tests/test_store_freeze_guard.py::test_every_write_is_behind_the_freeze_or_named_here
tests/test_linux_port.py::TestLinuxTid::test_linux_tid_no_bare_liveness_kill_left
tests/test_mast_fail_closed.py::TestPluginGates::test_api_v1_plugin_imports_core_only_frozen
tests/test_mast_fail_closed.py::TestPluginGates::test_plugin_single_writer_no_state_files_no_start_lock
tests/test_mast_fail_closed.py::TestPluginGates::test_plugin_single_writer_updates_go_through_task_job_update
tests/test_pgstore_off.py::test_pgstore_off_no_other_module_uses_the_store
tests/test_store_client.py::test_store_client_only_store_modules_hold_sql_or_the_client
tests/test_store_migrate.py::test_store_migrate_schema_is_the_documents
tests/test_orch_identity.py::test_owner_one_place_every_dossier_goes_through_new_task
tests/test_orch_delivery.py::test_delivery_lives_in_cli_watch_and_cli_board_only
tests/test_next_step.py::TestLimits::test_next_step_limits_never_decides_answers_or_pushes
tests/test_products_place_files.py::TestClosedByDefault::test_products_place_no_private_data_in_a_public_repository
tests/test_web_board.py::Rail::test_rail_the_page_files_are_the_ones_on_disk

# line caps
tests/test_orch_headsup.py::test_hook_config_py_line_cap_and_env_table_unchanged
tests/test_overview_wake.py::OverviewNewKinds::test_kind_feed_module_within_cap
tests/test_board_split.py::BoardSplitFiles::test_board_split_files_small_and_all_listed
tests/test_term_split.py::TermSplitFiles::test_term_split_files_small_and_loaded_by_the_entry

# documents and rule packs, and the tests that quote them
tests/test_arbiter_default_docs.py
tests/test_lessons_orch_run.py
tests/test_log_docs.py
tests/test_role_texts.py
tests/test_rule_texts.py
tests/test_contract_subagents.py
tests/test_token_discipline.py
tests/test_overview_wake.py::OverviewNew::test_new_in_docs
tests/test_review_need.py::TestThreshold::test_threshold_risk_ccbridge_mast_repo
tests/test_term_layout_menu_restart.py::RestartButton::test_term_layout_texts_name_claude_code_only
tests/test_rulepack.py::Cards
tests/test_rulepack.py::Doctor
tests/test_rulepack.py::Handover
tests/test_rulepack.py::LostRules
tests/test_rulepack.py::Source
tests/test_worker_chrome.py::TestWorkerChromeFlag::test_worker_chrome_flag_contract_is_three_short_lines
tests/test_g11c.py::TestContract::test_g11c_contract_names_needless_proposals_and_keeps_missing_criteria
tests/test_review.py::TestContractPropose
tests/test_review.py::TestContractProposeSession
tests/test_review_base.py::TestReviewBase::test_base_reviewer_diff_from_the_wave_start
tests/test_review_base.py::TestReviewBase::test_since_review_gives_the_fix_round_delta
ccbridge-tokaudit/tests/test_token_audit_followup_docs.py
ccbridge-tokaudit/tests/test_token_audit_held.py::TestOwner::test_token_audit_followup_owner_in_the_skill_and_docs
""".splitlines() if ln and not ln.startswith("#")]


def checkout(name, tree, suite_cmd="", env=None):
    """The plugin checkout `name` whose tests the suite of `tree` runs: the variable set in the suite command
    (`env X=... tests/run_suite.sh --`), else in `env`, else the folder beside the main checkout of `tree` or of this
    ccbridge, else in home. None: that suite takes no plugin's tests, or there is no such checkout."""
    var, package = PLUGINS[name]
    if not os.path.isfile(os.path.join(str(tree), SUITE)):
        return None
    try:
        given = [w[len(var) + 1:] for w in shlex.split(suite_cmd) if w.startswith(var + "=")]
    except ValueError:
        given = []
    given = given[-1:] or [(os.environ if env is None else env).get(var)]
    if given[0]:
        places = given
    else:
        mains = [m for m in (siblings.main_checkout(str(tree)), siblings.main_checkout()) if m]
        places = [os.path.join(os.path.dirname(m), name) for m in mains] + [os.path.expanduser(f"~/{name}")]
    for p in places:
        p = os.path.realpath(p)
        if os.path.isfile(os.path.join(p, package, "__init__.py")) and os.path.isdir(os.path.join(p, "tests")):
            return p
    return None


def has_test(path, names):
    """Does the test file `path` define each of `names` (class, test; a parameter's `[...]` left out)?"""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return False
    return all(re.search(rf"^\s*(?:async\s+def|def|class)\s+{re.escape(n.split('[')[0])}\b", text, re.M)
               for n in names)


def present(entries, tree, suite_cmd="", env=None):
    """The `entries` that `tree` (or a plugin checkout) has, as the suite command takes them: relative ones of `tree`,
    absolute ones of a plugin checkout. One unknown id would make pytest run none of the others."""
    out = []
    for e in entries:
        file, *names = e.split("::")
        root, rel = str(tree), file
        if file.split("/")[0] in PLUGINS:
            name, _, rel = file.partition("/")
            root = checkout(name, tree, suite_cmd, env)
        if root and has_test(os.path.join(root, rel), names):
            out.append(e if rel == file else "::".join([os.path.join(root, rel), *names]))
    return out
