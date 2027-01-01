# -*- coding: utf-8 -*-
"""What a caller of the store's door may call (`store_door`; docs/design/STORE.md 3.2): these functions of the store's modules and nothing else.

`CALLS`: module -> function -> `Call`. Its kind: `read`; `change` (one transaction, saved when the caller says so); `block` (a context manager:
one transaction that is held between the caller's calls); `look` (the same, it only reads); `round` (the core's own work, done now: no
arguments, each file a transaction of its own, twice does no harm); `runner` (a change that only a job's runner may ask for: `store_door_runner`). `checks`: what the core looks at in the arguments
before it runs (`store_door_rights`): `task` / `job` = rows of the caller's person, `key` = no key of another person, `person` = the caller's
own id, `name` = a name of that person, `label`, `message`, `draft`, `plan` = one to give or take back, `new_job`, `dead`, `beginning`. That is for the words of
a refusal: what is refused at last is decided by the database, for every row (`store_schema_door`).
`EXCEPT`: public functions that write and are not on the list, each with its reason (`tests/test_store_door_list.py` finds one that is in neither)."""
import collections

Call = collections.namedtuple("Call", "kind checks draft", defaults=({}, False))
READ, LOOK, BLOCK, ROUND = Call("read"), Call("look"), Call("block"), Call("round")


def change(draft=False, **checks):
    return Call("change", checks, draft)


T, J = {"task": ("t",)}, {"job": ("job",)}

CALLS = {
    "store": {"reader": LOOK},
    "store_approvals": {"there": READ, "of": READ, "recent": READ},
    "store_tasks": {
        "transaction": BLOCK, "lock": change(task=("ts",)), "read": READ, "exists": READ, "update": change(**T), "put": change(**T),
        "append": change(**T), "write": change(**T), "save": Call("change", {"draft": ("t",)}, True)},
    "store_taskrows": {"versions": READ, "documents": READ, "document": READ, "shown_ids": READ},
    "store_plans": {
        "marks": READ, "marked": READ, "need": READ, "stamp": READ, "logged_at": READ, "elsewhere": READ, "forgotten": READ,
        "mark": change(**T), "set_need": change(**T), "finding": change(task=("t", "rev")), "ask": change(**T), "hide": change(**T), "show": change(**T),
        "forget": change(task=("ts",)), "unforget": change(task=("ts",))},
    "store_kv": {
        "read": READ, "under": READ, "questions": READ, "cursor": READ, "change": change(key=("key",)), "delete": change(key=("key",)), "move": change(key=("reader",)),
        "drop_old": change(beginning=("beginning",))},
    "store_messages": {
        "put": change(message=("msgs",)), "read_all": READ, "find": READ, "thread": READ, "end": READ, "since": READ, "relayed": READ, "one_marker": BLOCK},
    "store_people": {
        "me": READ, "whose": READ, "several": READ, "people": READ, "person": READ, "authors": READ, "place": READ, "sees": READ, "nobody_elses": READ,
        "set_author": change(person=("pid", "by")), "give": change(person=("by",), plan=("plan",)), "share_repo": change(person=("by",)),
        "private_repo": change(person=("by",)), "move_repo": change(person=("by",)), "put_back": change(person=("by",))},
    "store_repos": {"rows": READ, "closed_to": READ, "change": change(), "meet": change()},
    "store_routes": {"open_attempt": READ, "again": change(**T), "started": change(**T)},
    "store_jobrows": {n: READ for n in ("documents", "listed", "known", "live", "by_meta", "since", "seen_since", "bare", "last_starts", "touched", "linked",
                                        "held", "away", "closed", "resources", "holds_of", "in_the_way", "up")},
    "store_jobs": {"update": change(**J), "change": change(**J), "end": change(**J), "ask_stop": change(**J), "name_runner": change(**J)},
    "store_jobstart": {"insert": change(new_job=("doc",), dead=("dead",))},
    "store_pagerows": {n: READ for n in ("of_run", "books", "marks", "needs", "whole_books", "newest_texts", "written", "merges", "said", "names",
                                         "names_stamp", "plan_states")},
    "store_names": {"works": READ, "repo_paths": READ, "changing": BLOCK, "save": change(task=("tid",)), "uncount": change(),
                    "finish_rename": change(name=("asked",))},
    "store_merge": {"queues": READ, "key_of": READ, "taken": READ, "lines": READ, "suite_of": READ, "update": change(), "log": change()},
    "store_eureka": {
        "versions": READ, "documents": READ, "there": READ, "stamps": READ, "find_by_key": READ, "text": READ, "texts": READ, "names": READ, "notes": READ,
        "bg_runs": READ, "transaction": BLOCK, "reqs_lock": BLOCK, "next_id": change(), "create": change(), "update": change(), "put_text": change(),
        "note": change(), "update_runs": change()},
    "store_intake": {"take": ROUND, "line": change(label=("by",)), "close": change(label=("by",))},
    "store_slots": {"move": change()},
    "store_spool": {"take": ROUND, "left_over": READ},
    "store_spoolhand": {"hand_in": change(), "too_large": change()},
    "store_starts": {"turn": change()},
    "store_sums": {"hand_in": change(), "notices": READ},
    "store_door_rights": {"change_row": change()},
}

RUNNER = {"store_door_runner": {n: Call("runner") for n in ("begin", "fields", "record", "slot")}}          # on a job's runner's line alone (`store_door_runner.may`)

DIRECT = ("store", "share", "doctor")          # commands that are the core's or the administrator's: the direct way (`cli.main`)

EXCEPT = {          # reason -> names; `module.*`: all of it
    "takes the transaction of a listed function, in the core":
        "store.Tx.event store_tasks.event store_holds.claim store_holds.release store_slots.owe store_slots.put store_people.authors_seen store_plans.put_marks "
        "store_repos.change_in store_repos.meet_in store_routes.end store_routes.first store_usage.write store_spool.apply store_eureka.moved store_door_rights.event",
    "runs at the caller and writes only through functions that are listed":
        "store_brake.update store_tasks.together store_people.writer store_people.renamed store_names.assign store_names.retitle store_jobs.again "
        "store_jobs.begin store_jobs.settle store_jobs.all_in store_jobstart.create store_jobstart.begin_row store_messages.mark_read "
        "store_intake.tick_lines store_intake.take_now store_intake.done store_spoolhand.send store_spoolhand.start store.Writer.change store.Writer.transaction",
    "administration, `ccbridge store ...`: the core's account, with the password":
        "store_paused.put store_import.* store_off.* store_again.* store_rows.* store_migrate.* store_load_more.* store_people.set_slots store_people.take_authors store_factory.*",
    "a job's runner, at the caller: with the door on they send what they write to `store_door_runner`":
        "store_jobwriter.* store_spool.Spool.save store_spool.Spool.store",
    "the merge queue's own process, one of the core's": "store_merge.claim store_merge.release store_merge.suite store_merge.suite_runs",
    "the core's side of a job's runner, for its line alone (`RUNNER`)": "store_door.start store_door_runner.fields store_door_runner.record store_door_runner.slot store_door_runner.greeted",
    "the board server's own thread": "store_live.* store_sums.tell",
    "the administrator's click, in the board's own server (`webapproval`)": "store_approvals.put",
}
