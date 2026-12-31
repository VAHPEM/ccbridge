# -*- coding: utf-8 -*-
"""Which instructions, which Claude Code and which model a job really ran with: kept in its meta.json for every job, with or
without Langfuse, because none of it can be found out later.

`instructions`: sha256 over all the text the job was given that is not the task's own: the contract with its rules and the
template around the specification, and the CLAUDE.md / rules files Claude Code loads. The specification, notes and hand-overs
are left out: with them every job would have a version of its own and no two could be compared."""
import hashlib
import os
import re
import threading
from pathlib import Path

from . import config, contract, jobscan, jobtokens

FILE_MAX = 1 << 20
IMPORTS_MAX = 5                         # Claude Code follows `@path` in a CLAUDE.md this deep
_IMPORT = re.compile(r"(?:^|(?<=\s))@((?:~/|\.{0,2}/)?[\w./-]*\w)")
NOTE_S = 0.5                            # how often `Noting` looks until the model is known
AGAIN_S = 3                             # and from then on: a session can change its model
OWN = ("ADVICE_HEADING", "HANDOFF_HEADING", "LEFT_HEADING", "NOTE_HEADING")       # `contract.beacon_prompt` puts these last


def template(append, task_id, spec):
    """`append_prompt.txt` without what belongs to the one task: its specification, id, advice, handoff and note."""
    out = append.replace(contract.spec_text(spec), "{spec}", 1)
    cuts = [out.find(f"\n\n{getattr(contract, h)}\n") for h in OWN]
    out = out[:min([c for c in cuts if c >= 0], default=len(out))]
    return (out.replace(task_id, "{task_id}") if task_id else out).rstrip("\n")


def _read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read(FILE_MAX)
    except (OSError, ValueError):
        return None


def rule_files(cwd):
    """The text files Claude Code loads by itself for a session in `cwd`: its own folder's, then each parent's and the user's."""
    cwd, user = Path(os.path.realpath(cwd)), jobscan.config_dir()
    out = []
    for d in (cwd, *cwd.parents):
        out += [d / "CLAUDE.md", d / ".claude" / "CLAUDE.md", d / "CLAUDE.local.md", *sorted((d / ".claude" / "rules").rglob("*.md"))]
    out += [Path(user) / "CLAUDE.md", *sorted((Path(user) / "rules").rglob("*.md"))]
    return list(dict.fromkeys(out))


def _with_imports(path, seen, depth=0):
    text = None if path in seen else _read(path)
    if text is None:
        return []
    seen.add(path)
    out = [f"{path.name}\n{text}"] if text.strip() else []
    for ref in _IMPORT.findall(text) if depth < IMPORTS_MAX else ():
        out += _with_imports(Path(os.path.normpath(path.parent / os.path.expanduser(ref))), seen, depth + 1)
    return out


def instructions(job, cwd):
    """The hash, 64 hex digits; None when the job was given no text, or it cannot be made (never costs a job its start)."""
    try:
        meta, parts = job.meta, []
        append = _read(job.p("append_prompt.txt"))
        if append:
            tid = str(meta.get("task") or "")
            parts.append(template(append, tid, _read(config.tasks_dir() / tid / "spec.md") if tid else ""))
        elif meta.get("kind") != "beacon" and meta.get("contract", True):
            parts.append(contract.job_contract())
        if meta.get("setting_sources") is None:             # "" = the job loads no such file
            seen = set()
            for path in rule_files(cwd):
                parts += _with_imports(path, seen)
        if not parts:
            return None
        h = hashlib.sha256()
        for p in parts:
            b = p.encode("utf-8", "surrogatepass")
            h.update(b"%d\n" % len(b) + b)
        return h.hexdigest()
    except Exception:  # noqa: BLE001
        return None


def ran(job):
    """{"claude_version", "model_ran"} from the job's own session files; {} for what they do not say. The model is the one
    that wrote most of the main thread's output: subagents and small helper calls use others."""
    try:
        version, out = None, {}
        for path in jobtokens.files(job, job.meta):
            r = jobscan.scan(path)
            if r is None:
                continue
            version = r.version or version
            for _seq, model, counts, _cw1h, _speed, main, _ts in r.msgs.values():
                if main and model and not model.startswith("<"):        # "<synthetic>": Claude Code's own message
                    out[model] = out.get(model, 0) + counts[3] + 1
        got = {"claude_version": version, "model_ran": max(out, key=out.get) if out else None}
        return {k: v for k, v in got.items() if v}
    except Exception:  # noqa: BLE001 - never costs a job its end
        return {}


class Noting(threading.Thread):
    """Writes `ran` into meta.json while the job runs, as soon as its session files say it and again whenever it changes,
    until `stop`: a runner that is killed, or a power cut, writes nothing at the end."""

    def __init__(self, job):
        super().__init__(daemon=True)
        self.job, self.over = job, threading.Event()

    def run(self):
        noted = {}
        while not self.over.wait(AGAIN_S if "model_ran" in noted else NOTE_S):
            got = ran(self.job)
            try:
                if got and got != noted:            # {}: could not be read this time
                    self.job.update(**got)
                    noted = got
            except Exception:  # noqa: BLE001 - a full disk: tried again
                pass

    def stop(self):
        self.over.set()
        self.join(5)
