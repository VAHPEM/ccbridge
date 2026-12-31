# -*- coding: utf-8 -*-
"""The argparse parsers of `goal`, `req`, `eureka` and the `task new` flags `--req` / `--after` / `--base`
(docs/design/EUREKA.md "CLI commands"); `cli_parser.build_parser` calls these."""
import argparse

from . import billing, orchestrator
from .eureka_owner import normalise
from .cli_ideas import cmd_idea_drop, cmd_idea_list, cmd_idea_park, cmd_idea_promote, cmd_idea_show
from .cli_reqbg import cmd_req_bg_control, cmd_req_bg_list, cmd_req_bg_start
from .cli_goals import cmd_goal_brief, cmd_goal_list, cmd_goal_lock, cmd_goal_new, cmd_goal_note, cmd_goal_show
from .cli_reqs import (
    cmd_eureka_analyze, cmd_eureka_close, cmd_eureka_open, cmd_eureka_restart, cmd_req_ack, cmd_req_ask,
    cmd_req_cancel, cmd_req_fail, cmd_req_list, cmd_req_new, cmd_req_observe, cmd_req_reject, cmd_req_reply,
    cmd_req_result, cmd_req_rule, cmd_req_show, cmd_req_sleep, cmd_req_take
)


def add_task_req_args(p):
    """`task new` flags (the next wave's `cli_tasks` passes them on)."""
    g = p.add_mutually_exclusive_group()
    g.add_argument("--req", metavar="REQ", help="an Eureka task of this open REQ (Eureka only; finishes --no-commit)")
    g.add_argument("--after", metavar="REQ", help="wait (status waiting_req) until REQ is finished and the Factory ran `req ack`, then queue")
    p.add_argument("--base", metavar="COMMIT", help="force a worktree created at this commit")


def _goal(gsub):
    p = gsub.add_parser("new", help="start a goal brief (drafting) for a repo")
    p.add_argument("--repo", required=True)
    p.add_argument("--title", required=True)
    p.add_argument("--supersedes", metavar="G", help="the goal this one replaces (it becomes superseded)")
    p.set_defaults(fn=cmd_goal_new)
    p = gsub.add_parser("note", help="record one brainstorm question and Ve's answer, verbatim")
    p.add_argument("goal")
    p.add_argument("--q", required=True, help="the question asked")
    p.add_argument("--a", required=True, help="Ve's answer, verbatim")
    p.set_defaults(fn=cmd_goal_note)
    p = gsub.add_parser("brief", help="replace the goal's brief.md (while drafting)")
    p.add_argument("goal")
    p.add_argument("--file", required=True, help="the brief (- = stdin)")
    p.set_defaults(fn=cmd_goal_brief)
    p = gsub.add_parser("lock", help="lock the brief after Ve approved it (every section, no Coverage Missing)")
    p.add_argument("goal")
    p.add_argument("--approved-by", required=True, choices=("ve",))
    p.add_argument("--words", required=True, help="Ve's approval, in his words")
    p.add_argument("--exit", required=True, choices=("research", "build"),
                   help="research: Eureka looks for the solution; build: straight to the Factory (testable criteria)")
    p.set_defaults(fn=cmd_goal_lock)
    p = gsub.add_parser("show")
    p.add_argument("goal")
    p.add_argument("--json", action="store_true")
    p.add_argument("--file", metavar="NAME", help="print one of its texts (brief.md, clarifications.md)")
    p.set_defaults(fn=cmd_goal_show)
    p = gsub.add_parser("list")
    p.add_argument("--repo")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_goal_list)


def _req(rsub):
    p = rsub.add_parser("new", help="ask Eureka a question (discovery: needs a locked goal; experiment: an anchor "
                                    "and a default)")
    p.add_argument("--repo", required=True)
    p.add_argument("--kind", choices=("discovery", "experiment"), help="REQUIRED without --fast")
    p.add_argument("--fast", action="store_true", help="a small question that one run can answer: an experiment with a small budget "
                   "(config eureka_fast_sessions, eureka_fast_usd: also its limit), no anchor, default or locked rule, a short result")
    p.add_argument("--title", metavar="TEXT", help="REQUIRED: a short name, 1-60 characters (panes and lists show it)")
    p.add_argument("--question", required=True)
    p.add_argument("--decision", required=True, help="the decision the answer feeds")
    p.add_argument("--goal", metavar="G")
    p.add_argument("--from-task", metavar="T")
    p.add_argument("--plan", metavar="P", help="the plan this REQ belongs to (its name starts with it: P21: REQ-57: ..); "
                   "a follow-up inherits its REQ's plan")
    p.add_argument("--base", metavar="COMMIT", help="default: the repo's HEAD")
    p.add_argument("--budget-sessions", type=int, metavar="N", help="default: config eureka_budget_sessions (6)")
    p.add_argument("--budget-usd", type=float, metavar="X", help="default: config eureka_budget_usd (20.0)")
    p.add_argument("--default", metavar="D", help="what the Factory does when the answer is inconclusive")
    p.add_argument("--blocks", nargs="+", metavar="TASK", help="tasks that wait for the answer")
    p.add_argument("--follow-up", metavar="REQ", help="follow a finished REQ whose verdict is inconclusive: a chain "
                   "(a root REQ and its follow-ups, canceled ones not counted) opens up to config "
                   "eureka_followups_max (3) follow-ups; the next one, or a budget above the default, needs "
                   "--approved-by ve --words W")
    p.add_argument("--approved-by", choices=("ve",), help="Ve approved this follow-up")
    p.add_argument("--words", help="Ve's approval, in his words")
    p.add_argument("--owner", "--as", dest="as_name", type=normalise, metavar="NAME", default=argparse.SUPPRESS,
                   help="an app chat's own Eureka: app:NAME or NAME (= the global --as; refused under a pane, whose "
                   "owner is the pane); none: the shared Eureka")
    p.set_defaults(fn=cmd_req_new)
    p = rsub.add_parser("take", help="Eureka takes a submitted REQ (-> working)")
    p.add_argument("req")
    p.set_defaults(fn=cmd_req_take)
    p = rsub.add_parser("ask", help="Eureka asks the Factory (-> input_required)")
    p.add_argument("req")
    p.add_argument("--question", required=True)
    p.add_argument("--handoff-file", metavar="F", help="what a fresh Eureka needs to go on: unanswered for 10 minutes, the REQ "
                   "sleeps (as `req sleep`) and the answer wakes it; without: the pane stays")
    p.set_defaults(fn=cmd_req_ask)
    p = rsub.add_parser("sleep", help="Eureka's taken REQ only waits: its pane closes, an event (its run or task, the "
                        "budget, --until; else 24 h) opens a fresh Eureka with the handoff")
    p.add_argument("req")
    p.add_argument("--handoff-file", required=True, metavar="F", help="what a fresh Eureka needs to go on (at most 64 KB)")
    p.add_argument("--until", metavar="TIME", help="wake at this ISO time at the latest (2027-01-03T09:00: this Mac's time)")
    p.set_defaults(fn=cmd_req_sleep)
    p = rsub.add_parser("reply", help="the Factory answers Eureka's question (-> working)")
    p.add_argument("req")
    p.add_argument("--answer", required=True)
    p.set_defaults(fn=cmd_req_reply)
    p = rsub.add_parser("rule", help="lock a REQ's decision rule (once; experiments need one)")
    p.add_argument("req")
    p.add_argument("--file", required=True, help="rule.json (- = stdin)")
    p.set_defaults(fn=cmd_req_rule)
    p = rsub.add_parser("result", help="Eureka's answer (-> completed); a verdict other than the analysis's "
                                       "suggestion needs --override --why")
    p.add_argument("req")
    p.add_argument("--verdict", required=True, choices=("adopt", "adopt_conditional", "reject", "inconclusive"))
    p.add_argument("--file", required=True, help="result.md (- = stdin)")
    p.add_argument("--json", metavar="FILE", help="result.json")
    p.add_argument("--evidence", metavar="FILE", help="rule method judgment: what was shown, who judged, the choice "
                   "(copied to evidence/judgment.md)")
    p.add_argument("--override", action="store_true")
    p.add_argument("--why", help=f"why the verdict differs (at least {orchestrator.MIN_REASON} characters)")
    p.set_defaults(fn=cmd_req_result)
    for name, fn, hlp in (("fail", cmd_req_fail, "Eureka could not answer (-> failed)"),
                          ("reject", cmd_req_reject, "the question cannot be answered (submitted -> rejected)"),
                          ("cancel", cmd_req_cancel, "withdraw an open REQ (-> canceled) and abandon its own open "
                           "--req tasks (a running job stopped first; their worktrees and work kept)")):
        p = rsub.add_parser(name, help=hlp, description=hlp)
        p.add_argument("req")
        p.add_argument("--why", required=True)
        p.set_defaults(fn=fn)
    p = rsub.add_parser("ack", help="the Factory acts on a finished REQ: once, with the task or --none")
    p.add_argument("req")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--task", metavar="T")
    g.add_argument("--none", action="store_true")
    p.add_argument("--why", required=True)
    p.add_argument("--no-follow-up", metavar="WHY", help=f"with --none, inconclusive REQ: why no follow-up REQ "
                   f"opens (at least {orchestrator.MIN_REASON} characters; clears the req_follow_up warning; may be "
                   "added to a --none ack that lacks it)")
    p.set_defaults(fn=cmd_req_ack)
    p = rsub.add_parser("observe", help="record a measured value after a completed REQ (observations.jsonl)")
    p.add_argument("req")
    p.add_argument("--metric", required=True)
    p.add_argument("--value", required=True, type=float)
    p.add_argument("--task", metavar="T")
    p.set_defaults(fn=cmd_req_observe)
    p = rsub.add_parser("list")
    p.add_argument("--repo")
    p.add_argument("--open", action="store_true", help="only submitted / working / input_required")
    p.add_argument("--mine", action="store_true", help="only REQs owned by the caller's identity (pane or --as)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_req_list)
    p = rsub.add_parser("show")
    p.add_argument("req")
    p.add_argument("--json", action="store_true")
    p.add_argument("--file", metavar="NAME", help="print one of its texts (rule.json, analysis.json, result.md, handoffs/1.md, observations.jsonl ...)")
    p.add_argument("--full", action="store_true", help="the whole output")
    p.set_defaults(fn=cmd_req_show)
    _bg(rsub.add_parser("bg", help="background runs of a REQ: Eureka starts, the Factory pauses / resumes / stops")
        .add_subparsers(dest="bg_cmd", required=True))


def _bg(bsub):
    p = bsub.add_parser("start", help="Eureka: start ARGV detached for its working REQ (never launchd, never "
                        "respawned); prints the stdout / stderr files")
    p.add_argument("req")
    p.add_argument("--name", help="the run's name (required; a running name is refused)")
    p.add_argument("--cwd", help="its folder (default: the current one)")
    p.add_argument("argv", nargs=argparse.REMAINDER, help="-- ARGV... (`cli_reqbg.split`)")
    p.set_defaults(fn=cmd_req_bg_start)
    p = bsub.add_parser("list", help="the runs (one REQ's or all) and their state")
    p.add_argument("req", nargs="?")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_req_bg_list)
    for name, hlp in (("pause", "stop the run's process tree; resume starts it again from its record"),
                      ("resume", "start a paused run again from its record (same argv / folder / environment)"),
                      ("stop", "stop the run for good (never resumed)")):
        p = bsub.add_parser(name, help=f"the REQ's owner or its Eureka: {hlp}")
        p.add_argument("req")
        p.add_argument("--name", help="one run (default: every run of the REQ)")
        p.add_argument("--why", required=True)
        p.add_argument("--ve-words", help="Ve's own words when Ve asked for it")
        p.set_defaults(fn=cmd_req_bg_control)


def _idea(isub):
    p = isub.add_parser("park", help="park an out-of-scope idea for later")
    p.add_argument("--repo", required=True)
    p.add_argument("--from-task", metavar="T", help="the task it came up in")
    p.add_argument("--text", required=True)
    p.set_defaults(fn=cmd_idea_park)
    p = isub.add_parser("list")
    p.add_argument("--repo")
    p.add_argument("--open", action="store_true", help="only parked ideas")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_idea_list)
    p = isub.add_parser("show")
    p.add_argument("idea")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_idea_show)
    p = isub.add_parser("promote", help="record the REQ created from a parked idea")
    p.add_argument("idea")
    p.add_argument("--req", required=True, metavar="REQ")
    p.set_defaults(fn=cmd_idea_promote)
    p = isub.add_parser("drop", help="drop a parked idea, saying why")
    p.add_argument("idea")
    p.add_argument("--why", required=True)
    p.set_defaults(fn=cmd_idea_drop)


def _owner(p):
    """`eureka open|close|restart --owner X | --shared` (default: shared). Passed on; pane 7 until W2-T5."""
    g = p.add_mutually_exclusive_group()
    g.add_argument("--owner", type=normalise, metavar="NAME", help="the Eureka of this owner (app:NAME, NAME, "
                   "<repo>/p<N>)")
    g.add_argument("--shared", action="store_true", help="the shared Eureka (REQs with no owner; the default)")


def add_eureka_parsers(sub):
    """`goal`, `req`, `eureka` (help order: after `resources`)."""
    gp = sub.add_parser("goal", help="goal briefs: the brainstorm with Ve, locked before discovery REQs")
    _goal(gp.add_subparsers(dest="goal_cmd", required=True))
    rp = sub.add_parser("req", help="requests to Eureka (the research / experiment orchestrator)")
    _req(rp.add_subparsers(dest="req_cmd", required=True))
    ep = sub.add_parser("eureka", help="the repo's Eureka pane and the analysis of an experiment's runs")
    esub = ep.add_subparsers(dest="eureka_cmd", required=True)
    p = esub.add_parser("open", help="open the repo's Eureka pane in its Terminal tab (idempotent)")
    p.add_argument("--repo", required=True)
    billing.add_arg(p, "this Eureka pane from its next start (config: back to config api_billing, which bills panes only while api_share is 100; below, a pane needs its own choice)",
                    choices=billing.CHOICES + ("config",))
    _owner(p)
    p.set_defaults(fn=cmd_eureka_open)
    p = esub.add_parser("close", help="close the repo's Eureka pane")
    p.add_argument("--repo", required=True)
    p.add_argument("--force", action="store_true", help="even while REQs of the repo are open")
    _owner(p)
    p.set_defaults(fn=cmd_eureka_close)
    p = esub.add_parser("restart", help="restart the repo's open Eureka pane, same conversation (the page's Restart)")
    p.add_argument("--repo", required=True)
    _owner(p)
    p.set_defaults(fn=cmd_eureka_restart)
    p = esub.add_parser("analyze", help="analyse runs.jsonl against the REQ's locked rule (analysis.json)")
    p.add_argument("req")
    p.add_argument("--runs", required=True, help="runs.jsonl (- = stdin)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_eureka_analyze)
    ip = sub.add_parser("idea", help="ideas parked for later (Factory only): park, promote to a REQ, drop")
    _idea(ip.add_subparsers(dest="idea_cmd", required=True))
