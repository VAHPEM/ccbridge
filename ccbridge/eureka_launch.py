# -*- coding: utf-8 -*-
"""What a Eureka pane runs (the shared pane `termsess.EUREKA_PANE` = 7 of a repo, or the Eureka of one owner, pid
`e:<owner>`: `eureka_ids`, `owner` below): an interactive CLI session, the Eureka orchestrator (EUREKA.md "Pane plan").

argv = [claude, "--permission-mode", "auto", "--autocompact", "183k" (`autocompact.pane_args`), "--disallowedTools", "AskUserQuestion" (it asks only its orchestrator, with
`req ask`; with `lean_starts` also `leanstart.PANE_TOOLS`, in the same option), "--settings", <settings()>, "--append-system-prompt", build_prompt(repo, cfg), "--session-id", <a fresh uuid: termlaunch.session_for(repo, pid,
fresh=True)>: one conversation per owner, initial_prompt(repo)]. The initial prompt is the positional argument
(interactive mode starts with it), so the page never types into the pane. No `--resume` (every open is a new conversation: the state lives in the
REQs), no `--chrome`, no `--model`.
- `build_prompt`: Eureka's pack (`rulepack.rules`, read at every launch) + facts (repo,
  pane, ccbridge, board link, notes file `scratch/eureka/<name>/notes.md`, an owner's `<owner-slug>.md`). Without a pack:
  the built-in fallback text, and both prompts say so.
- `settings`: edits allowed without asking under `~/.ccbridge/scratch/eureka/`; Edit denied under
  `~/.ccbridge/eureka/` (the REQ store: written by ccbridge commands only) and `~/.ccbridge/term/` (pane state, the
  login secret), Bash command lines naming them too (best effort). Edit rules match every file write.
The env is `termlaunch.pane_env()` (no secret, no API key, no job marker) + `CCBRIDGE_TERM_PANE=<name>:eureka[:<owner>]`,
added by `termlaunch.describe`. Standard library only."""
import json

from . import accounts, autocompact, config, eureka_ids, leanstart, rulepack, termlaunch


def notes_dir(name):
    return config.home() / "scratch" / "eureka" / name


def notes_path(name, owner=None):
    """The shared Eureka's notes.md, or `<owner-slug>.md` of an owner's (validated: `eureka_ids.slug`)."""
    return notes_dir(name) / ((eureka_ids.slug(owner) + ".md") if owner is not None else "notes.md")


def _whose(owner):
    if owner is None:
        return (f"- You are the shared Eureka pane (pane {termlaunch.EUREKA_PANE}) of this repo's Terminal tab: "
                "opened and closed by ccbridge (Ve cannot start or close it from the page).")
    return (f"- You are the Eureka of owner `{owner}` of this repo (pane `{eureka_ids.of_owner(owner)}`): only REQs "
            f"with owner `{owner}` are yours (the shared Eureka takes REQs without an owner). Several Eurekas may run "
            "on this repo; ccbridge opens and closes each (Ve cannot start or close it from the page).")


def facts(repo, cfg, packed=True, owner=None):
    name = termlaunch.files_name(repo)
    lines = [
        "# Facts for this session (generated at launch)",
        f"- Repository: **{name}** at `{repo}` (your working directory).",
        _whose(owner),
        f"- Run board for this repo: `{termlaunch.board_open(cfg, name)}`.",
        f"- ccbridge: `{termlaunch.ccbridge_bin()}`.",
        f"- Your notes file (REQ ids, state, next actions): `{notes_path(name, owner)}` (edits allowed under "
        f"`{config.home() / 'scratch' / 'eureka'}/`).",
    ]
    lines += [] if packed else [rulepack.missing("eureka")]
    return "\n".join(lines)


def build_prompt(repo, cfg=None, owner=None):
    cfg = cfg if cfg is not None else config.load()
    text, packed = rulepack.rules("eureka")
    return f"{text}\n\n{facts(repo, cfg, packed, owner)}\n"


def initial_prompt(repo, owner=None, woken=True):
    """The first message; a pane opened for a REQ that slept (`woken`: not asked after a handoff) goes on with that one."""
    from . import eureka_sleep
    name = termlaunch.repo_name(repo)
    who = "" if owner is None else f" of owner {owner}"
    mine = "" if owner is None else " --mine"
    cont = eureka_sleep.first_message(repo, owner) if woken else ""
    start = f"{cont} Then" if cont else f"Start with `ccbridge req list --repo {repo} --open{mine}`, then"
    text = (f"You are the Eureka orchestrator{who} for {name} ({repo}). {start} start `ccbridge watch --once` in the "
            "background.")
    if not rulepack.rules("eureka")[1]:
        text += " Note: your rule texts were missing at launch; you run on the built-in fallback rules: tell Ve."
    return text


def settings(cfg=None):
    """The `--settings` object: Edit allowed under scratch/eureka, denied under eureka/ and term/ (both path forms)."""
    home = config.home()
    allow = termlaunch._forms(home / "scratch" / "eureka")
    deny = [p for d in (home / "eureka", home / "term") for p in termlaunch._forms(d)]
    return {**leanstart.pane_settings("eureka", cfg),
            "permissions": {"allow": termlaunch._rules(("Edit",), allow),
                            "deny": termlaunch._rules(("Edit",), deny) + bash_deny()}, "hooks": termlaunch.hooks()}


def bash_deny():
    """Best effort (the command text only; the proof of a Eureka's owner is its pane dir's name): no Bash command
    line naming the REQ store `~/.ccbridge/eureka` or the pane state `~/.ccbridge/term` (`worker_sandbox`'s rules),
    nor starting a launchd job (`launchd_deny`)."""
    import os
    from . import worker_sandbox
    store, user = str(config.home() / "eureka"), os.path.expanduser("~")
    pats = list(dict.fromkeys([store, os.path.realpath(store)]))
    pats += [f"{p}/{os.path.relpath(store, user)}" for p in ("~", "$HOME", "${HOME}")
             if os.path.realpath(store).startswith(os.path.realpath(user) + os.sep)] + [".ccbridge/eureka/"]
    return worker_sandbox.term_bash_rules() + [f"Bash(*{p}*)" for p in pats] + launchd_deny()


LAUNCHD_SUBS = ("submit", "bootstrap", "load")     # `launchctl remove` / `list` stay: old jobs can be cleaned up


def launchd_deny():
    """No launchd job from the Eureka pane: what must outlive a turn is `ccbridge req bg start` (`orch_reqbg`), which
    the Factory can pause / resume / stop; a launchd job it cannot, and launchd respawns it after a kill."""
    return [r for sub in LAUNCHD_SUBS for r in (f"Bash(launchctl {sub}:*)", f"Bash(*launchctl {sub} *)")]


def command(repo, cfg=None, resume=False, first=None, owner=None):
    """The Eureka pane's argv (a fresh conversation every time; see the module docstring). A restart
    (`termrestart`): `resume` keeps the stored conversation (`--resume`, its next message `first`; a fresh one when
    Claude Code stored none), else a fresh one; a fresh one's initial prompt ends with `first` (handoff, message)."""
    from .cli_base import find_claude
    cfg = cfg if cfg is not None else config.load()
    notes_dir(termlaunch.files_name(repo)).mkdir(parents=True, exist_ok=True)
    sid, stored = termlaunch.session_for(repo, eureka_ids.of_owner(owner), fresh=not resume)   # its own conversation
    head = [find_claude(cfg), "--permission-mode", termlaunch.PERMISSION_MODE,
            *autocompact.pane_args(find_claude(cfg), cfg),
            # NO_TOOLS: it asks its orchestrator (`req ask`), never Ve; plus what an orchestrator never uses
            *leanstart.pane_args("eureka", [termlaunch.NO_TOOLS], cfg),
            "--settings", json.dumps(accounts.denied(settings(cfg), repo), separators=(",", ":")),
            "--append-system-prompt", build_prompt(repo, cfg, owner)]
    if resume and stored:
        return head + ["--resume", sid] + ([first] if first else [])
    return head + ["--session-id", sid, initial_prompt(repo, owner, resume or not first) + (f"\n\n{first}" if first else "")]
