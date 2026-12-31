# -*- coding: utf-8 -*-
"""The files that guard the approval itself (docs/design/STORE.md 3.2, "Approvals, as built").

Who may change what decides about approvals could take the approval away with one merge. So `approvals.risk_files` adds `GUARDS` to the risk paths of
every repository that has approvals on, whatever `review_risk_paths` says: that setting can be replaced, this list only by a change that waits itself.
It is read for approvals alone: which reviews a task needs, and what they cost, does not depend on it (`review_need`, `merge_rule`).

Python can load other code instead of a guarded module, or before it: a package folder or an extension module of the same name, a link, a bytecode file,
and from the repository's root, which `bin/ccbridge` puts before the standard library. `SHADOWS` and `ROOT_NAME` hold those paths; most of them do not exist.

A new module that the approval, the check of the caller or the window's program import belongs here, or with a reason into `NOT_GUARDS`:
`tests/test_approvals_guard.py` names the modules it reads (`READ`).

The limit: another module that the board or the window loads could write or send an approval itself. The list does not stop that, the review of the
change has to see it (STORE.md 3.2)."""
import re

# In ccbridge/, one group a line
_MODULES = (
    # the approval: what waits, the row, the click, the window
    "approval_paths.py approvals.py webapproval.py store_approvals.py cli_approval.py webask.py webterm.py boardforward.py",
    # the page: the click is judged by the window's process, so any script in it could send one
    "web/index.html web/**/*.js",
    # what is a risk path, and the settings
    "review_need.py workflow_file.py config.py people_config.py repoid*.py repoaddr.py",
    # who is asking: accounts, people, sockets
    "accounts.py boardsock.py boardvouch.py boardpeople.py orch_ident.py orch_person.py webpeople.py store_people.py termauth.py proctree.py "
    "procenv.py bootinfo.py cli_account.py orchestrator.py people_act.py store_paused.py term_server.py term_start.py boardserver.py",
    # the program of the window that approves: it holds the login, sends the page's requests and says what code it loads
    "deskapp*.py termws.py termlaunch.py",
    # the door, the store's rights and schema
    "store.py store_door*.py store_schema*.py store_migrate.py store_merge.py store_repos.py store_tasks.py",
    # the core, and what runs before any module
    "__init__.py __main__.py corehome.py factory_*.py store_factory.py cli_factory.py person_runner.py graphserver.py",
    # the queue, which asks for the approval, and every other way into main
    "mergeq*.py merge_*.py cli_merge.py orch_merge.py orch_finish.py orch_base.py next_back.py tasks.py worktree.py")
FILES = (*(f"ccbridge/{x}" for x in " ".join(_MODULES).split()),
          # root's helper, the switch, the server's own settings; the program that starts all of it; the tests that hold this list
          "deploy/**", "bin/**", "tests/test_approval*.py", "WORKFLOW.md")
# X (a link to a folder), X/ (a package) and X.<any end> beside each module X.py; the same in the root for every name; bytecode that Python may take unchecked
SHADOWS = (*(g[:-3] + end for g in FILES if g.startswith("ccbridge/") and g.endswith(".py") for end in ("", "/**", ".*")),
           "*.py", "*.pyc", "*.so", "*/__init__.*", "**/__pycache__/**")
GUARDS = FILES + SHADOWS
ROOT_NAME = re.compile(r"[^/.]+\Z")       # a name without an end in the root can be a link to a package; no glob says "without a dot"

NOT_GUARDS = {"termnotify": "shows a notice on the desktop: what it says decides nothing",
              "askq": "the questions for the administrator: an answer there is no approval",
              "askq_file": "the questions' files, as askq",
              "store_kv": "copies of the questions for the page",
              "webparts": "reads times for the page",
              "jobs": "the window writes its size and place with it; it gets no login and answers no check",
              "termrestart": "starts panes again whose rules changed: a pane cannot approve",
              "termrestore": "starts panes again after a restart of the machine, as termrestart",
              "webterm_control": "stops and restarts runs; `boardvouch` takes the list of running people from it, after its checks"}
