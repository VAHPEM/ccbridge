# -*- coding: utf-8 -*-
"""CLI: `ccbridge test` (testenv.py): a repository's tests in a container. Every line of ours starts with `ccbridge test:`;
the exit code is the test command's own, else 2 (usage, no setup), 124 (timeout), 125 (Docker, refused, no broker), or
128 + the signal that stopped it."""
import argparse
import os
import subprocess

from . import config, jobs, logs, orchestrator, testenv, testenv_broker, testenv_wire

HELP = """\
The copy holds the tracked files as they are now, uncommitted edits included, and untracked source files that git does
not ignore ("new" in env.json adds endings of untracked files); files named like secrets stay out.
What follows -- is a whole command: env.json's "command" is a pass-through (["env"]), "default" the whole test command.
The image and env.json are main's: a branch that changes a pin is tested against main's image. --env-from-tree takes the
tree's instead: for the orchestrator only, refused in a job or a verify.
Exit code: the test command's own; else 2 (usage, no setup), 124 (timeout), 125 (Docker, refused, no broker), or
128 + the signal that stopped it.
"""


def cmd_test(args):
    try:
        sock = os.environ.get(testenv_wire.VAR)     # a job's process or a verify: only through its broker, never Docker
        if sock:
            return testenv_wire.ask(sock, args.args, args.repo, args.env_from_tree)
        job = logs.identity()[1]
        if job is not None:
            try:
                meta = jobs.Job(config.jobs_dir() / job).meta
            except orchestrator.OrchestratorError:          # in the box there is no store
                meta = {}
            raise testenv.SetupError(testenv_broker.why_none(meta))
        orchestrator.refuse_inside_worker()
        return testenv.run(args.repo, args.args, args.env_from_tree)
    except testenv.SetupError as e:
        testenv.say(str(e))
        return e.code
    except orchestrator.OrchestratorError as e:
        testenv.say(str(e))
        return testenv.REFUSED
    except SystemExit as e:                         # config.load: a bad config file
        testenv.say(str(e))
        return testenv.USAGE
    except (OSError, subprocess.SubprocessError) as e:
        testenv.say(f"{type(e).__name__}: {' '.join(str(e).split())}")
        return testenv.REFUSED


def add_parser(sub):
    p = sub.add_parser("test", help="run a repository's tests in a container without a network (config test_env, its "
                       "tests/container/ on main); the exit code is the tests' own", epilog=HELP,
                       formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--repo", metavar="DIR", help="the git tree to test (default: the current folder's)")
    p.add_argument("--env-from-tree", action="store_true", help="the image and env.json of the tree instead of main's: "
                   "only after reading that change")
    p.usage = "ccbridge test [--repo DIR] [--env-from-tree] [-- ARGS...]"
    p.set_defaults(fn=cmd_test, args=[])
    known = p.parse_known_args

    def parse_known_args(args=None, namespace=None):
        """Everything after the first `--` is the test command's, as it is (argparse would drop a second `--`)."""
        args = list(args or ())
        at = args.index("--") if "--" in args else len(args)
        ns, extra = known(args[:at], namespace)
        if extra:
            p.error(f"put the test command's arguments after `--`: {' '.join(extra)}")
        ns.args = args[at + 1:]
        return ns, []
    p.parse_known_args = parse_known_args
    return p
