# -*- coding: utf-8 -*-
"""What a bare `ccbridge watch` of a factory pane prints, so that an event wakes only the pane it concerns (every wake
is a paid model turn). A task or merge item follows its owner (`orch_quiet.Owners`): the caller's own is shown, another
live orchestrator's is not; a free one (no, unknown or gone owner) goes to the panes of the task's repository. Any
other item follows the tasks it names (`from_task`, `blocks`, `task`) by the same rule, else its `repo`, and a REQ
or goal then also reaches the pane that opened it. A pane name holds a folder's name: an owner that runs only in another
repository of that name is no owner of this one. Orphan plans are already the caller's. Whatever cannot be told is shown: an error never hides an event. Not shown is not told
(`cli_watch` keeps it on the board), so the line comes once the item becomes the caller's."""
import os

from . import orch_ident, orch_owner, orch_quiet, repoid, repoid_now


def filter_for(me, cfg, all_t):
    """-> shown(item) for the bare watch of `me` over the tasks `all_t` ({id: task}); None: `me` is no pane, it sees
    everything. One per round: hosts, statuses and each task's owner are read once."""
    if not orch_ident.is_pane(me):
        return None
    owners, known, live = orch_quiet.Owners(me, cfg), {}, []

    def at_home(repos):
        """Is the caller's repository one of `repos`? Yes too when either side cannot be told."""
        mine = orch_ident.whoami()[1]
        return not repos or not mine or repoid.main(mine) in repos

    def namesake(o, repos):
        """Is the live pane `o` another repository's? Its name carries a folder's name, which two repositories may
        share: `o` is named after one of `repos` and runs in none of them."""
        if not orch_ident.is_pane(o) or orch_ident.person_of(o) != orch_ident.person_of(me):
            return False
        folder = orch_ident.bare(o).rpartition("/")[0]
        if folder not in {os.path.basename(r) for r in repos}.union(*(repoid.folder_names(repoid.key(r)) for r in repos)):
            return False                                    # named after another folder: rule 1, any repository
        if not live:
            live.append(orch_owner.pane_repos())            # once per round
        return not repos & live[0].get(o, set())

    def of_task(tid):
        if tid not in known:
            t = all_t[tid]
            who, d = owners.whose(t), t.data
            repos = {repoid_now.of(dict(d, repo=d[k])) for k in ("repo", "workdir") if d.get(k)}
            # the caller's own becomes free only while a pane of the task's repository is open to be woken instead: a
            # pane may own a task of another repository of its folder's name, which no name can tell from a namesake
            if who != "free" and namesake(orch_owner.effective_owner(t), repos) \
                    and (who != "mine" or any(repos & r for r in live[0].values())):
                who = "free"
            known[tid] = who == "mine" or who == "free" and at_home(repos)
        return known[tid]

    def shown(item):
        if item.get("kind") == "orphan":
            return True
        try:
            if item.get("kind") in orch_quiet.TASK_KINDS and item["id"] in all_t:
                return of_task(item["id"])
            named = [item.get("from_task"), *(item.get("blocks") or ()), str(item.get("task") or "").split(":")[0]]
            named = [tid for tid in named if tid in all_t]
            if named:
                return any([of_task(tid) for tid in named])         # a list: one that raises shows the item
            if item.get("kind") in ("req", "goal") and item.get("owner") == me:
                return True                                         # its opener, wherever it works
            return at_home({repoid.main(item["repo"])} if item.get("repo") else set())
        except Exception:  # noqa: BLE001 - what we cannot read is shown
            return True
    return shown
