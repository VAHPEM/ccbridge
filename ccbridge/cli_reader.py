# -*- coding: utf-8 -*-
"""CLI: `ccbridge reader --kind KIND --ticket FILE [--out FILE] [--model sonnet|opus]`: one session that only reads the web (`reader`) answers one ticket.

For an orchestrator pane and Eureka; refused inside a worker. Exit code 0: the answer has the form of its template; 1: it has not, or the
session ended without one (the output says so, first of all); 2: refused, nothing was started. `--out` never replaces a file."""
import os
import sys

from . import config, reader, reader_text, stopall
from .cli_base import UsageError, find_claude
from .orch_base import OrchestratorError, refuse_inside_worker


def _ticket(path):
    """The ticket's text, at most a little more than may be sent."""
    try:
        with open(config.expand(path), encoding="utf-8") as fh:
            return fh.read(reader_text.TICKET_MAX * 4)
    except (OSError, UnicodeDecodeError) as e:
        raise UsageError(f"cannot read the ticket: {type(e).__name__}")


def _place(path):
    """Where the answer goes, looked at before anything is spent."""
    at = os.path.abspath(config.expand(path))
    if os.path.lexists(at):
        raise UsageError(f"--out: {path} is there already; name a new file")
    if not os.path.isdir(os.path.dirname(at)) or not os.access(os.path.dirname(at), os.W_OK):
        raise UsageError(f"--out: the folder of {path} is not there, or cannot be written")
    return at


def cmd_reader(args):
    refuse_inside_worker()
    stopall.refuse(bare=True)
    form = reader.template(args.kind)
    ticket = _ticket(args.ticket)
    bad = reader_text.faults(ticket)
    if bad:
        raise OrchestratorError("refused: this ticket may not go to a session that reads the web; nothing was started:\n"
                                + "\n".join(f"- {b}" for b in bad))
    out = _place(args.out) if args.out else None
    command = reader.argv(find_claude(config.load()), args.model, reader.system_prompt(form))
    mail = reader.account_mail(os.getcwd())
    got = reader.run(command, reader.environment(os.getcwd()), ticket, mail)
    broken = [got["why"]] if got["why"] else reader_text.answer_faults(got["answer"], form)
    text = reader_text.frame(got["answer"], broken, reader.facts(got) + ("" if mail else "; the account's mail address is not known here, so nothing looked for it"),
                             reader.noted(got))
    if out:
        try:
            with open(out, "x", encoding="utf-8") as fh:
                fh.write(text)
            # no reason here: reasons quote the session's text, which stands only under the untrusted-data line
            print(f"written: {out}" + (f" (CHECK FAILED, {len(broken)} fault(s): see the file)" if broken else ""))
        except OSError as e:            # the answer was paid for: print it instead
            print(f"ccbridge: --out: {type(e).__name__}; the answer follows", file=sys.stderr)
            print(text, end="")
            return 1
    else:
        print(text, end="")
    return 1 if broken else 0


def add_parser(sub):
    p = sub.add_parser("reader", help="one session that only reads the web answers one ticket; prints its answer, checked for its form and "
                       "marked as untrusted data (for orchestrator panes and Eureka). Up to 10 minutes: run it in the background")
    p.add_argument("--kind", required=True, metavar="KIND", help="the answer template: a name in orchestrator_rules/roles/templates/")
    p.add_argument("--ticket", required=True, metavar="FILE", help="the question, in public terms: no home path, host name, address or secret")
    p.add_argument("--out", metavar="FILE", help="write the output to this new file instead of printing it")
    p.add_argument("--model", choices=reader.MODELS, default="sonnet")
    p.set_defaults(fn=cmd_reader)
