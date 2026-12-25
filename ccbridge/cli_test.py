# -*- coding: utf-8 -*-
"""CLI: `ccbridge test` (testenv.py): a repository's tests in a container. Every line of ours starts with `ccbridge test:`;
the exit code is the test command's own, else 2 (usage, no setup), 124 (timeout), 125 (Docker, refused, no broker), or
128 + the signal that stopped it."""
import subprocess

from . import logs, orchestrator, testenv


def cmd_test(args):
    try:
        if logs.identity()[1] is not None:          # a job: only through its broker, never Docker from here
            raise testenv.SetupError("no broker yet: a job cannot run its repository's tests in a container")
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
                       "tests/container/ on main); the exit code is the tests' own")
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
