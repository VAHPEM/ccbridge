# -*- coding: utf-8 -*-
"""A/B feature handoff: the verify wrapper (G-9 T2b, short form G-9 I-5). A task's wrapper logic lives in one script in
its dossier (`coach_script`, written by `orch_problems.wrap_verify`); each wrapped verify is a short call to it
(`coach_verify`) that checks the script's sha256 first. Standard library only."""
import hashlib
import os
import re
import shlex

q = shlex.quote
SCRIPT = "handoff-verify.sh"   # in the task dossier: a task's first script; one of another text: handoff-<12 hex>.sh
_NAME = re.compile(r"/handoff-(verify|[0-9a-f]{12})\.sh")


# Run by the verify wrapper with the coach's python (-I: no module planted in the worktree): with dir and problem only
# -> the highest round of its records (0: none); with the round before and the coach's exit code -> the exit code a
# newer record holds (the coach ran the command), nothing without one (the coach failed).
_REC = ("import json,os,re,sys\na=sys.argv[1:]\ntry:\n r=[int(m.group(1)) for m in (re.fullmatch(re.escape(a[1])+r'-("
        "\\d+)\\.json',n) for n in os.listdir(a[0])) if m]\nexcept OSError:\n r=[]\nif len(a)<4:\n print(max(r+[0]))\n"
        " sys.exit()\nn=[x for x in r if x>int(a[2])]\ne=json.load(open(os.path.join(a[0],'%s-%d.json'%(a[1],max(n)))))"
        ".get('exit_code') if n else None\nif type(e) is int:\n print(e if 0<=e<256 else int(a[3]))\n")


def coach_script(co, d, base):
    """The handoff verify wrapper script of a task (records in `d`, the task's `base` commit), run as `sh -c
    "$(cat script)" <problem> <command>` by `coach_verify`: the coach's `handoff verify` exit code counts only when the
    coach left a new record holding one (it ran the command); otherwise (the coach's folder or interpreter gone, an
    older coach, a crash, coach_home not writable) the original runs as is: the coach never changes a verify's outcome
    (the command may run twice when the coach fails after running it). Before G-9 I-5 this was inlined into every verify."""
    rec = f'{q(co["python"])} -I -c "$r" {q(d)} "$p"'
    coach = " ".join(q(x) for x in [co["python"], co["pkg"], "handoff", "verify", "--dir", d, "--base", base])
    return (f"# ccbridge: A/B feature handoff verify wrapper (sh -c \"$(cat SCRIPT)\" PROBLEM COMMAND); sha256-checked\n"
            f"p=$0; c=$1\nif [ -f {q(co['main'])} ] && [ -x {q(co['python'])} ]; then r={q(_REC)}; b=$({rec} 2>/dev/null)"
            f'; {coach} --problem "$p" -- sh -c "$c"; x=$?; e=$({rec} "$b" "$x" 2>/dev/null); case "$e" in ""|*[!0-9]*) '
            f';; *) exit "$e";; esac; fi\nexec sh -c "$c"\n')


def quote(cmd):
    """`cmd` as one sh word, verbatim where it can be: single quotes, else double quotes (a `'` but none of `"$\\``),
    else None (`coach_verify` passes it through a here-document)."""
    if "'" not in cmd:
        return f"'{cmd}'"
    if not any(ch in cmd for ch in '"$\\`'):
        return f'"{cmd}"'
    return None


def coach_verify(script, digest, pid, cmd):
    """The short verify of problem `pid`: reads `script` once and runs that text (`coach_script`'s) only while the
    first 80 bits of its sha256 match `digest` (taken without trailing newlines, as `$(cat)` leaves it); a changed,
    missing or non-regular script (a FIFO or device is never read; a swap just between the test and the read can at
    worst time out the worker's own verify), or no `shasum`: `cmd` runs as is (the worker cannot change a verify's
    outcome through the wrapper, nor swap the file between the check and the run). `cmd` appears once, verbatim; one
    holding both `'` and one of `"$\\`` goes in a here-document on fd 3 (bash 3.2, macOS's sh, cannot parse one inside
    `$( )`; trailing newlines dropped)."""
    def run(c):
        return (f';t=$(f={q(script)};[ -f "$f" ]&&cat "$f");case $(printf %s "$t"|shasum -a256) in {digest[:20]}*)'
                f'exec sh -c "$t" {q(pid)} "{c}";;esac;sh -c "{c}"')
    w = quote(cmd)
    if w is not None:
        return f"set -- {w}{run('$1')}"
    lines, tag = cmd.split("\n"), "E"
    while tag in lines:
        tag += "E"
    return f"{{ c=$(cat<&3){run('$c')};}} 3<<'{tag}'\n{cmd.rstrip(chr(10))}\n{tag}\n"


def wrap(co, d, t, pid, cmd):
    """Write task `t`'s script for this coach config into its dossier (`coach_script`, atomically, never through a link
    planted at the temp name; rewritten each time, which also replaces anything planted at its name) -> the short
    verify of `pid` running `cmd` through it. One file per script text, named in task.json `handoff_scripts` (never
    read from the folder): the first `SCRIPT`, a later text (another coach python on PATH, a coach_root edit)
    `handoff-<digest[:12]>.sh`, so older verifies keep the text they pinned."""
    text = coach_script(co, d, t.data["base_commit"])
    digest = hashlib.sha256(text.rstrip("\n").encode()).hexdigest()

    def name(data):
        known = data.get("handoff_scripts")
        known = data["handoff_scripts"] = {k: v for k, v in (known if isinstance(known, dict) else {}).items()
                                           if isinstance(v, str) and _NAME.fullmatch("/" + v)}   # no planted paths
        known.setdefault(digest[:12], SCRIPT if not known else f"handoff-{digest[:12]}.sh")
    path = str(t.p(t.update(name)["handoff_scripts"][digest[:12]]))
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        os.unlink(tmp)
    except FileNotFoundError:
        pass
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)
    return coach_verify(path, digest, pid, cmd)


def is_wrapped(cmd):
    """True for a verify `coach_verify` made, or the long inline form before G-9 I-5 (open ledgers keep it)."""
    return " handoff verify " in cmd or ("shasum -a256" in cmd and bool(_NAME.search(cmd)))
