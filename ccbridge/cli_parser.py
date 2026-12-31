# -*- coding: utf-8 -*-
"""The argparse parser of every command; each command's handler lives in its group module."""
import argparse

from . import __version__, apikey, billing, cli_ab, cli_account, cli_approval, cli_ask, cli_factory, cli_find, cli_log, cli_merge, cli_names, cli_next, cli_orch, cli_parser_overview, cli_people, cli_read, cli_reader, cli_rules, cli_store, cli_test, desk, ext, model_table, orch_vlint, orchestrator, small_path, task_kinds, untrusted
from .cli_admin import cmd_cleanup, cmd_config, cmd_doctor, cmd_window_internal
from .cli_parser_eureka import add_eureka_parsers, add_task_req_args
from .cli_app import app_parser
from .cli_autostart import cmd_autostart, cmd_serve
from .cli_board import add_board_parsers, add_recover_parser, cmd_board, cmd_resources, cmd_tick
from .cli_frozen import cmd_refresh_frozen
from .cli_stray import cmd_stray
from .cli_term import cmd_term
from .cli_repo import add_more_parsers, add_repo_parsers, cmd_repo
from .cli_review import add_review_parsers
from .cli_watch import cmd_watch
from .cli_jobs import (cmd_beacon, cmd_digest, cmd_list, cmd_result, cmd_resume, cmd_run, cmd_status, cmd_stop,
                       cmd_tail, cmd_view, cmd_wait, cmd_window)
from .cli_ledger import (cmd_answer, cmd_lead, cmd_pick, cmd_problem_add, cmd_problem_set_verify, cmd_problems,
                         cmd_questions, cmd_reopen, cmd_review_problem, cmd_verify)
from .cli_plans import (add_plan_parsers, add_step_args, cmd_graph, cmd_plan_add, cmd_plan_close, cmd_plan_evidence, cmd_plan_new,
                        cmd_plan_propose, cmd_plan_start)
from .cli_tasks import (cmd_task_abandon, cmd_task_continue, cmd_task_finish, cmd_task_hold, cmd_task_list,
                        cmd_task_new, cmd_task_note, cmd_task_show, cmd_task_ask_ve)


def _add_audit_parser(sub):
    """`audit` is the token-audit plugin's; absent or broken: a stub that refuses whatever follows (exit 2)."""
    if ext.call("tokaudit", "add_parser", sub) is None:
        why = "not installed" if ext.absent("tokaudit") else "unavailable: " + (ext.status("tokaudit")[1] or "add_parser failed")
        refuse = lambda args: (_ for _ in ()).throw(orchestrator.OrchestratorError("ccbridge-tokaudit " + why))
        sub._name_parser_map.pop("audit", None)          # a hook that raised half way: no "conflicting subparser"
        p = sub.add_parser("audit", add_help=False, help="token audit (ccbridge-tokaudit " + why + ")")
        p.parse_known_args = lambda args=None, namespace=None: (argparse.Namespace(fn=refuse), [])

def build_parser():
    ap = argparse.ArgumentParser(prog="ccbridge", description="Drive Claude Code (claude -p) from an orchestrator.")
    ap.add_argument("--version", action="version", version=f"ccbridge {__version__}")
    sub = ap.add_subparsers(dest="command", required=True)

    def task_args(p, *model_help):
        g = p.add_mutually_exclusive_group()
        g.add_argument("--brief", help="file with the task brief (- = stdin)")
        g.add_argument("--prompt", help="the task as text")
        p.add_argument("--title")
        model_table.add_args(p, *model_help)
        p.add_argument("--permission-mode")
        p.add_argument("--max-budget-usd", type=float)
        p.add_argument("--no-contract", action="store_true", help="do not append the report contract")
        p.add_argument("--no-window", action="store_true")
        billing.add_arg(p, "this job")
        p.add_argument("--wait", type=float, metavar="SECONDS", help="block up to SECONDS for the job to end")

    p = sub.add_parser("run", help="start Claude Code on a brief (no beacon)")
    p.add_argument("--cwd", required=True, help="the project directory Claude Code works in")
    p.add_argument("--add-dir", action="append", help="another directory Claude Code may use")
    task_args(p)
    p.set_defaults(fn=cmd_run)

    p = sub.add_parser("resume", help="send a follow-up to a finished job's session (keeps its context)")
    p.add_argument("job")
    task_args(p, "another model than the job had (then with --model-why); default: the same", "why another model")
    p.set_defaults(fn=cmd_resume)

    p = sub.add_parser("beacon", help="a bare beacon job without a task dossier")
    p.add_argument("--cwd", required=True, help="the worker project directory")
    p.add_argument("--checklist", help="checklist file for a new run")
    p.add_argument("--run", help="run directory (default: <beacon_runs>/<job id>); an existing run continues")
    p.add_argument("--title")
    model_table.add_args(p)
    p.add_argument("--permission-mode")
    p.add_argument("--set", action="append", metavar="KEY=VALUE", help="beacon config for a new run")
    p.add_argument("--no-setup", action="store_true", help="the project is already wired (skip setup-project)")
    p.add_argument("--allow-labhand", action="store_true", help="setup-project --allow-labhand")
    untrusted.auto_args(p, bare=True)
    p.add_argument("--allow-mac", action="store_true", help="setup-project --allow-mac: the labhand-mac MCP server (this Mac's "
                   "mouse, keyboard, screen); the job holds mac-desktop (refused while another live job holds it)")
    desk.add_arg(p, bare=True)
    p.add_argument("--no-window", action="store_true")
    p.add_argument("--wait", type=float, metavar="SECONDS")
    p.set_defaults(fn=cmd_beacon)

    # tasks
    tp = sub.add_parser("task", help="tasks: a request from Ve, its dossier, its beacon run")
    tsub = tp.add_subparsers(dest="task_cmd", required=True)
    p = tsub.add_parser("new", help="create a task and start it under beacon (or queue it)")
    p.add_argument("--repo", required=True)
    small_path.add_args(p)          # --spec, --checklist; or --small, --do, --verify
    p.add_argument("--title")
    p.add_argument("--worktree", choices=("auto", "yes", "no"), default="auto",
                   help="auto: a worktree when another task is open on the repo or the checkout is not clean")
    p.add_argument("--link", action="append", help="another untracked path the worktree gets as a symlink")
    model_table.add_args(p), model_table.add_opus_arg(p)
    p.add_argument("--no-ab", action="store_true", help="keep it out of the A/B experiment: "
                   "independent / security reviews, research, docs, REQ work")
    p.add_argument("--permission-mode")
    p.add_argument("--set", action="append", metavar="KEY=VALUE", help="beacon config for the run")
    p.add_argument("--allow-labhand", action="store_true", help="setup-project --allow-labhand (the lab VMs)")
    untrusted.auto_args(p)
    p.add_argument("--allow-mac", action="store_true", help="setup-project --allow-mac: the labhand-mac MCP server (this Mac's "
                   "own mouse, keyboard, screen); implies --hold mac-desktop")
    desk.add_arg(p)
    p.add_argument("--hold", action="append", metavar="R[,R...]",
                   help="exclusive lab resource(s) its jobs hold (repeatable): kali, windows-desktop, ubuntu-desktop (free lab mode: "
                        "all three), utm, mac-desktop, desktop, or any [a-z0-9][a-z0-9-]* name (store on: R=AMOUNT for a part of a shared one); "
                        "the task is queued while another task's live job holds one")
    add_step_args(p)
    add_task_req_args(p)
    orch_vlint.add_args(p), task_kinds.add_args(p)
    p.add_argument("--chrome", action=argparse.BooleanOptionalAction, help="browser for its workers (default: config worker_chrome; lab never)")
    billing.add_arg(p, "its jobs")
    p.add_argument("--no-window", action="store_true")
    p.add_argument("--wait", type=float, metavar="SECONDS", help="then wait like `tick --wait`")
    cli_next.add_args(p).set_defaults(fn=cmd_task_new)
    p = tsub.add_parser("list")
    p.add_argument("--all", action="store_true")
    p.set_defaults(fn=cmd_task_list)
    p = tsub.add_parser("show")
    p.add_argument("task", nargs="?")
    p.add_argument("--tail", type=int), p.add_argument("--spec-lines", type=int)
    p.add_argument("--full", action="store_true", help="the whole output")
    p.set_defaults(fn=cmd_task_show)
    p = tsub.add_parser("continue", help="relaunch the task's beacon run after answering")
    p.add_argument("task")
    p.add_argument("--note")
    p.add_argument("--no-window", action="store_true")
    p.add_argument("--accept-policy", action="store_true", help="--mast: approve the source policy as it is now")
    billing.add_arg(p, "its next jobs")
    model_table.add_args(p, "another model for its next jobs (then with --model-why); default: the same", "why another model")
    model_table.add_opus_arg(p), p.set_defaults(fn=cmd_task_continue)
    p = tsub.add_parser("finish", help="teardown beacon, commit (as configured), merge a worktree, close")
    p.add_argument("task")
    p.add_argument("--message")
    p.add_argument("--message-file")
    p.add_argument("--trailer", action="append", help="extra commit trailer line")
    p.add_argument("--no-commit", action="store_true", help="create no commit (no merge either): the changes stay uncommitted in the checkout, "
                   "or in the worktree, which is kept with its branch (removed with it when nothing is uncommitted and the branch has no commits of its own)")
    p.add_argument("--in", dest="into", metavar="COMMIT", help="with --no-commit: the commit on the base branch that already holds the content")
    p.add_argument("--force", action="store_true", help="finish although problems are not done")
    p.add_argument("--no-queue", action="store_true", help="merge directly on a repo whose merge queue is on (--why)")
    p.add_argument("--why", help="the reason for --no-queue (noted in the task)")
    p.set_defaults(fn=cmd_task_finish)
    p = tsub.add_parser("abandon")
    p.add_argument("task")
    p.add_argument("--why", required=True)
    p.set_defaults(fn=cmd_task_abandon)
    cli_merge.add_join(tsub)
    p = tsub.add_parser("hold", help="change the exclusive resources a task holds (from its next job on)")
    p.add_argument("task")
    p.add_argument("resources", nargs="*", metavar="R")
    p.add_argument("--clear", action="store_true", help="hold nothing")
    p.add_argument("--no-lab", action="store_true", help="with --clear and --why: the task gives back its lab access (--allow-labhand without Mast) "
                   "from its next job on; refused while a job of it runs. It cannot get it again: lab work then needs a new task")
    p.add_argument("--why", help="the reason, recorded in the task's decisions")
    p.add_argument("--no-mast", action="store_true", help="add a lab hold to a task without Mast; needs --why (recorded)")
    p.set_defaults(fn=cmd_task_hold)
    p = tsub.add_parser("ask-ve", help="put a decision only Ve can make into Ve's queue (`ccbridge ask list`), or withdraw it with --clear")
    p.add_argument("task")
    p.add_argument("question", nargs="?")
    p.add_argument("--clear", action="store_true", help="Ve decided: remove the flag")
    p.set_defaults(fn=cmd_task_ask_ve)
    p = tsub.add_parser("note", help="append to the task's progress.md")
    p.add_argument("task")
    p.add_argument("text")
    p.set_defaults(fn=cmd_task_note)

    p = sub.add_parser("questions", help="open questions and candidates to verify (all open tasks by default)")
    p.add_argument("task", nargs="?")
    p.add_argument("--full", action="store_true", help="the whole output")
    p.set_defaults(fn=cmd_questions)
    p = sub.add_parser("answer", help="answer a run's question as the orchestrator")
    p.add_argument("task")
    p.add_argument("qid", type=int)
    p.add_argument("text")
    p.add_argument("--why", required=True, help="why this answer (spec section, Ve's answer, evidence)")
    p.set_defaults(fn=cmd_answer)
    p = sub.add_parser("verify", help="accept or reject a candidate as the orchestrator")
    p.add_argument("task")
    p.add_argument("problem")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--accept", action="store_true")
    g.add_argument("--reject", metavar="REASON", help="with --failing-test (repeatable) --expected --actual --repro")
    for name in ("note", "failing-test", "expected", "actual", "repro", "why"):
        p.add_argument("--" + name, required=name == "why", action="append" if name == "failing-test" else None)
    p.set_defaults(fn=cmd_verify)
    p = sub.add_parser("problems", help="problems the workers proposed, waiting for accept / reject (all open tasks "
                                        "by default)")
    p.add_argument("task", nargs="?")
    p.set_defaults(fn=cmd_problems)
    for name, hlp in (("accept", "accept a proposed problem as the orchestrator: it becomes part of the run"),
                      ("reject", "reject a proposed problem as the orchestrator (--why: at least "
                                 f"{orchestrator.MIN_REASON} characters)")):
        p = sub.add_parser(name, help=hlp)
        p.add_argument("task")
        p.add_argument("problem")
        p.add_argument("--why", required=True, help="why (spec section, Ve's answer, evidence)")
        p.set_defaults(fn=cmd_review_problem, review=name)
    pr = sub.add_parser("problem", help="the orchestrator's own problems (a review round's findings) and their "
                                        "verify commands; a verify must fail on the current code")
    prsub = pr.add_subparsers(dest="problem_cmd", required=True)
    p = prsub.add_parser("add", help="add a problem as the orchestrator (accepted at once), with a verify command "
                                     "that fails on the current code")
    p.add_argument("task", help="task or plan id")
    p.add_argument("title", help="the done criterion")
    p.add_argument("--rationale", required=True, help="why it is a problem of its own and how it was found")
    p.add_argument("--verify", metavar="CMD", help="its verify command (run through sh from the task's working "
                                                   "directory, as beacon runs it); checked now: must fail")
    p.add_argument("--allow-passing", action="store_true", help="accept a verify that already passes today")
    p.add_argument("--why", required=True, help="why (the review finding, spec section, Ve's answer)")
    p.set_defaults(fn=cmd_problem_add)
    p = prsub.add_parser("set-verify", help="replace a problem's verify command (it must fail on the current code)")
    p.add_argument("task", help="task or plan id")
    p.add_argument("problem")
    p.add_argument("cmd", metavar="CMD"), p.add_argument("--proposed", action="store_true", help="CMD is the number of the question in which the worker proposed the command (`check: worker`)")
    p.add_argument("--allow-passing", action="store_true", help="accept a verify that already passes today")
    p.add_argument("--why", required=True)
    p.set_defaults(fn=cmd_problem_set_verify)
    add_review_parsers(sub, tsub)     # review new / apply, task round
    p = sub.add_parser("pick", help="choose which open node goes next")
    p.add_argument("task")
    p.add_argument("node")
    p.add_argument("--why", required=True)
    p.set_defaults(fn=cmd_pick)
    p = sub.add_parser("reopen")
    p.add_argument("task")
    p.add_argument("node")
    p.add_argument("--note")
    p.add_argument("--why", required=True)
    p.set_defaults(fn=cmd_reopen)
    p = sub.add_parser("lead", help="add a solution / approach of the orchestrator's own")
    p.add_argument("task")
    p.add_argument("parent")
    p.add_argument("title")
    p.add_argument("--rationale")
    p.add_argument("--kind", choices=("solution", "approach"))
    p.add_argument("--pick", action="store_true")
    p.add_argument("--why", required=True)
    p.set_defaults(fn=cmd_lead)

    pp = sub.add_parser("plan", help="the orchestrator's own work tracked like a beacon run (ledger + graph)")
    psub = pp.add_subparsers(dest="plan_cmd", required=True)
    p = psub.add_parser("new", help="create a plan from a checklist (or adopt an existing run) and its graph")
    p.add_argument("--title")
    p.add_argument("--checklist")
    p.add_argument("--workdir", help="cwd for the checklist's verify commands (default: here)")
    p.add_argument("--run", help="adopt this existing beacon run instead of creating one")
    p.add_argument("--goal", metavar="G", help="the locked goal it is made for: no free pane is offered that one any more")
    p.add_argument("--set", action="append", metavar="KEY=VALUE")
    p.set_defaults(fn=cmd_plan_new)
    p = psub.add_parser("start", help="mark a todo solution / approach in progress")
    p.add_argument("task")
    p.add_argument("node")
    p.set_defaults(fn=cmd_plan_start)
    p = psub.add_parser("add", help="add a solution (under a problem) or an approach")
    p.add_argument("task")
    p.add_argument("parent")
    p.add_argument("title")
    p.add_argument("--rationale")
    p.add_argument("--kind", choices=("solution", "approach"))
    p.set_defaults(fn=cmd_plan_add)
    p = psub.add_parser("evidence", help="record what a step produced")
    p.add_argument("task")
    p.add_argument("node")
    p.add_argument("summary")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--content")
    g.add_argument("--content-file")
    p.add_argument("--ref")
    p.add_argument("--kind", default="output", choices=("output", "file", "flag_candidate", "note"))
    p.set_defaults(fn=cmd_plan_evidence)
    p = psub.add_parser("close", help="close a solution / approach")
    p.add_argument("task")
    p.add_argument("node")
    p.add_argument("status", choices=("done", "dead_end", "blocked", "superseded", "abandoned"))
    p.add_argument("--reason")
    p.add_argument("--assumption")
    p.add_argument("--evidence", type=int, nargs="*")
    p.set_defaults(fn=cmd_plan_close)
    p = psub.add_parser("propose", help="submit a problem's result; its verify command runs now")
    p.add_argument("task")
    p.add_argument("problem")
    p.add_argument("candidate")
    p.add_argument("--evidence", type=int, nargs="+", required=True)
    p.add_argument("--summary")
    p.set_defaults(fn=cmd_plan_propose)
    add_plan_parsers(psub)      # link, decide, decisions, priority

    p = sub.add_parser("graph", help="rewrite a task's / plan's run graph, serve the run board, print its link")
    p.add_argument("task", nargs="?")
    p.set_defaults(fn=cmd_graph)

    p = sub.add_parser("resources", help="exclusive lab resources: who holds each (task, job, since), who waits")
    p.set_defaults(fn=cmd_resources)
    add_eureka_parsers(sub)
    add_board_parsers(sub)                  # `board`, `tick`
    add_recover_parser(sub)
    _add_audit_parser(sub)
    for name, fn, hlp in (("status", cmd_status, "one status line (default: the newest job)"),
                          ("result", cmd_result, "result.json of a finished job"),
                          ("view", cmd_view, "print the job as the Terminal window shows it"),
                          ("window", cmd_window, "open a Terminal window following the job"), ("stop", cmd_stop, "stop a running job")):
        p = sub.add_parser(name, help=hlp)
        p.add_argument("job", nargs="?")
        if name == "status":
            p.add_argument("--json", action="store_true")
        if name == "view":
            p.add_argument("-f", "--follow", action="store_true")
        p.set_defaults(fn=fn)

    p = sub.add_parser("wait", help="block until the job ends or the timeout passes (exit 3 = still running)")
    p.add_argument("job", nargs="?")
    p.add_argument("--timeout", type=float, default=170)
    p.add_argument("--interval", type=float, default=3)
    p.set_defaults(fn=cmd_wait)

    p = sub.add_parser("digest", help="summary + timeline + final message, for the orchestrator")
    p.add_argument("job", nargs="?")
    p.add_argument("--full", action="store_true"), p.add_argument("--max-chars", type=int)
    p.set_defaults(fn=cmd_digest)

    p = sub.add_parser("tail", help="the last N timeline lines")
    p.add_argument("job", nargs="?")
    p.add_argument("-n", type=int, default=30)
    p.add_argument("--width", type=int, default=160)
    p.set_defaults(fn=cmd_tail)

    p = sub.add_parser("list", help="recent jobs")
    p.add_argument("-n", type=int, default=15)
    p.set_defaults(fn=cmd_list)

    p = sub.add_parser("config", help="show / create / change ~/.ccbridge/config.json; with a task first, show / "
                                      "change that task's (or plan's) beacon run config (e.g. verify_timeout=900)")
    p.add_argument("--init", action="store_true", help="write the file with the defaults if it is missing")
    p.add_argument("--why", help="with a task: why the run's config changes (logged in decisions.md)")
    p.add_argument("pairs", nargs="*", metavar="[TASK] KEY=VALUE",
                   help="ccbridge's file: JSON values (true, 3, [\"a\"]) or plain strings; a task's run: beacon's "
                        "keys and values, checked by beacon")
    p.set_defaults(fn=cmd_config)

    sub.add_parser("doctor", help="check claude, login, paths, beacon").set_defaults(fn=cmd_doctor)

    p = sub.add_parser("stray", help="processes left after a job ended (not killed: outside its dir): list them, "
                       "acknowledge yours")
    ssub = p.add_subparsers(dest="op", required=True)
    s = ssub.add_parser("list", help="one line per process: pid, start, jobs it overlapped, kill-tag attribution")
    s.add_argument("--all", action="store_true", help="also the acknowledged ones")
    s = ssub.add_parser("ack", help="mark listed processes as yours (pid + start time): not warned about while they live")
    s.add_argument("pids", nargs="*", type=int, metavar="PID")
    s.add_argument("--all", action="store_true", help="every listed process")
    s.add_argument("--force", action="store_true", help="also one with a job's kill tag or unreadable attribution (refused without)")
    p.set_defaults(fn=cmd_stray)

    p = sub.add_parser("term", help="the run board Terminal tab: end its logins, orchestrator prompt, pane argv")
    tsub = p.add_subparsers(dest="op", required=True)
    t = tsub.add_parser("prompt", help="print the orchestrator instructions generated for a repo's pane (1-3)")
    t.add_argument("repo", metavar="REPO_PATH")
    t.add_argument("--pane", type=int, default=1, choices=(1, 2, 3), help="orchestrator pane (default 1)")
    t = tsub.add_parser("argv", help="print a pane's argv and cwd (JSON) and the env keys removed / added "
                        "(never values); pane 0 = login shell, 1-3 = claude orchestrators")
    t.add_argument("repo", metavar="REPO_PATH")
    t.add_argument("pane", type=int, choices=(0, 1, 2, 3))
    t.add_argument("--fresh", action="store_true", help="a new conversation instead of resuming the pane's")
    tsub.add_parser("logout", help="revoke every Terminal tab login and close every open terminal connection")
    g = tsub.add_parser("restore", help="the panes that come back after a computer restart").add_mutually_exclusive_group(required=True)
    for f in ("--dry-run", "--status", "--hold", "--go"):      # writes nothing / this boot's state / keep stopped / now
        g.add_argument(f, dest="how", action="store_const", const=f[2:])
    p.set_defaults(fn=cmd_term)

    p = sub.add_parser("serve", help="start the run board once (on this home's private socket, restarted when the main "
                       "checkout's code changed) and exit (Linux); what the systemd user service runs")
    p.set_defaults(fn=cmd_serve)

    p = sub.add_parser("autostart", help="run `ccbridge serve` at every login: a systemd user "
                       "service (ccbridge-board.service); Linux only (a Mac: `uninstall` removes an old LaunchAgent)")
    asub = p.add_subparsers(dest="op", required=True)
    asub.add_parser("install", help="write ~/.config/systemd/user/ccbridge-board.service and enable it; starts the board now "
                    "(Linux only)")
    asub.add_parser("uninstall", help="disable it (a Mac: unload the old LaunchAgent) and remove the file; "
                    "the board keeps running")
    asub.add_parser("status", help="whether the file exists, is loaded, whether the board answers; Linux: whether "
                    "it starts without a login (lingering)")
    p.set_defaults(fn=cmd_autostart)

    app_parser(sub)
    p = sub.add_parser("cleanup", help="close the Terminal windows of jobs that are no longer running")
    p.add_argument("--dry-run", action="store_true", help="only list what would be closed")
    p.set_defaults(fn=cmd_cleanup)

    p = sub.add_parser("refresh-frozen", help="copy the source repo's beacon/ and labhand/ into beacon_home "
                       "(rsync, no --delete) and write FROZEN.json; refused while any job is live")
    p.add_argument("--dry-run", action="store_true", help="only show what would change")
    p.add_argument("--source", help="the repo to copy from (default: config key frozen_source, the labhand checkout)")
    p.set_defaults(fn=cmd_refresh_frozen)

    p = sub.add_parser("_window", help=argparse.SUPPRESS)
    wsub = p.add_subparsers(dest="op", required=True)
    w = wsub.add_parser("close")
    w.add_argument("--job", required=True)
    w.add_argument("--tty", default="")
    w = wsub.add_parser("wait")
    w.add_argument("window", type=int)
    w.add_argument("tty")
    w.add_argument("--log", default="")
    w = wsub.add_parser("cleanup")
    w.add_argument("--out", required=True)
    w.add_argument("--dry-run", action="store_true")
    w.add_argument("--tty", default="")
    p.set_defaults(fn=cmd_window_internal)

    p = sub.add_parser("_runner", help=argparse.SUPPRESS)
    p.add_argument("job_dir")
    p.set_defaults(fn=lambda a: __import__("ccbridge.runner", fromlist=["main"]).main(a.job_dir))

    p = sub.add_parser("repo", help="Terminal tab repos: new (new-repository[-N], git init, Ve's empty commit), add (existing repositories), list, "
                       "rename (once Ve agreed the product's name), delete (to the Trash)")
    rsub, one = p.add_subparsers(dest="op", required=True), "its path, or the name of a registered repo"
    rsub.add_parser("new", help="create the first free DIR/new-repository[-N] and register it").add_argument(
        "--parent", default="~", help="the folder to create it in (default: ~)")
    rsub.add_parser("list", help="the registered repos whose folder exists").add_argument(
        "--json", action="store_true", help="as JSON: [{name, path}]")
    r = rsub.add_parser("rename", help="rename a registered / known repo (kebab-case; refused while an open task or "
                        "a live job uses it); from its own pane the move runs detached after the command returns")
    r.add_argument("repo", help=one)
    r.add_argument("new_name", help="the new kebab-case name (same parent folder)")
    r = rsub.add_parser("delete", help="move a known repo to the macOS Trash (stops its panes; refusals: README)")
    r.add_argument("repo", help=one)
    r.add_argument("--confirm", required=True, metavar="NAME", help="the folder's name, typed again")
    r = rsub.add_parser("forget", help="move the task history of a repo whose folder is gone to the macOS Trash "
                        "(no --confirm: only shows what would move)")
    r.add_argument("path", help="the repo path as runs.json gives it")
    r.add_argument("--confirm", metavar="NAME", help="the folder's name, typed again")
    add_repo_parsers(rsub), add_more_parsers(rsub, one), p.set_defaults(fn=cmd_repo)

    p = sub.add_parser("watch", help="one line per event that needs the orchestrator, silent otherwise, "
                       "never twice; starts queued tasks like tick; exits when everything watched is over")
    p.add_argument("--all", action="store_true", help="every item; else a pane's bare watch prints only what concerns it")
    p.add_argument("--task", action="append", help="watch only this task (repeatable)")
    p.add_argument("--plan", action="append", help="watch this plan and its tasks (repeatable)")
    p.add_argument("--req", action="append", metavar="REQ-<n>", help="print no other REQ's lines (repeatable); alone: "
                   "no task items, ends once each is acked or canceled")
    p.add_argument("--interval", type=float, default=10, metavar="SECONDS")
    p.add_argument("--once", action="store_true", help="exit 0 after the first round that prints (a pane: Bash "
                   "run_in_background, started again after each wake; its cursor: no line twice per conversation)")
    p.add_argument("--rounds", type=int, default=None, help=argparse.SUPPRESS)
    p.add_argument("--no-window", action="store_true"), p.set_defaults(fn=cmd_watch)
    cli_parser_overview.add_overview_parsers(sub)    # `overview`, `overview watch` (docs/overview.md)
    cli_account.add_parser(sub), cli_ab.add_parser(sub), cli_ab.add_advise_parser(sub)     # `ab`; `advise`: the coach's `pretask split`
    apikey.add_parser(sub), cli_log.add_parser(sub), cli_read.add_parser(sub), cli_find.add_parser(sub), cli_reader.add_parser(sub)   # `log`, `read`, `find` (workers may run them)
    cli_merge.add_parser(sub), cli_approval.add_parser(sub), cli_names.add_parser(sub), cli_store.add_parser(sub), cli_factory.add_parser(sub), cli_rules.add_parser(sub), cli_test.add_parser(sub), cli_people.add_parser(sub), cli_ask.add_parser(sub)   # `merge enqueue|dequeue|status`; `rename`, `names show|backfill`; `store`; `rules`; `test`
    return cli_orch.add_parser(sub, ap)    # `orch list|status|msg|inbox|thread`, global `--as`; returns ap
