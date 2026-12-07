# -*- coding: utf-8 -*-
"""The check of a --mast policy copy (pol-rev3 F8): the copy ccbridge derives (`mast.derive_policy`) must parse,
set the [audit] / [taint] paths (and the --repo-test [gate] table), and differ from the policy in nothing else. Checked with tomllib in this Python
(3.11+), else in the mast CLI's own Python (its `#!` line); refused when neither has tomllib, never skipped."""
import json
import os
import re
import shutil
import subprocess
import sys


class MastError(Exception):
    """A --mast wiring that cannot be made safely (no policy, no binary, a foreign `mast` server, bad JSON)."""


_CHECK = r"""
import json, sys
try:
    import tomllib
except ImportError:
    print(json.dumps({"error": "no tomllib"})); sys.exit(0)
text, derived, paths, gate = (json.loads(open(f, encoding="utf-8").read()) for f in sys.argv[1:5])
try:
    src, new = tomllib.loads(text), tomllib.loads(derived)
except tomllib.TOMLDecodeError as e:
    print(json.dumps({"error": f"policy is not valid TOML: {e}"})); sys.exit(0)
for name, value in paths.items():
    if not isinstance(new.get(name), dict) or new[name].get("path") != value:
        print(json.dumps({"error": f"policy copy: [{name}] path did not take effect"})); sys.exit(0)
    new[name] = {k: v for k, v in new[name].items() if k != "path"}
    src[name] = {k: v for k, v in (src.get(name) or {}).items() if k != "path"}
if gate is not None:
    if new.pop("gate", None) != gate or "gate" in src:
        print(json.dumps({"error": "policy copy: [gate] is not exactly the repo-test gate"})); sys.exit(0)
if {k: v for k, v in src.items() if v != {}} != {k: v for k, v in new.items() if v != {}}:
    print(json.dumps({"error": "policy copy differs from the policy in more than [audit] / [taint] path"}))
else:
    print(json.dumps({"ok": True}))
"""


def _interpreters(binary):
    """Pythons that may have tomllib: this one, then the mast CLI's own (its `#!` line)."""
    out = [sys.executable]
    try:
        with open(binary or "", "rb") as fh:
            first = fh.readline(300).decode("utf-8", "replace")
        if first.startswith("#!") and "python" in first:
            out.append(first[2:].strip().split()[0])
    except OSError:
        pass
    return out


def _checked(text, derived, paths, binary=None, gate=None):
    """The copy parses, sets our paths (and `gate`, the --repo-test [gate] table), and differs from the source in
    nothing else: checked with tomllib, in
    this Python (3.11+) or else in the mast CLI's Python; refused when neither has tomllib (never skipped)."""
    import tempfile
    with tempfile.TemporaryDirectory(prefix="ccbridge-policy-") as tmp:
        files = []
        for i, v in enumerate((text, derived, paths, gate)):
            files.append(os.path.join(tmp, f"{i}.json"))
            with open(files[-1], "w", encoding="utf-8") as fh:
                json.dump(v, fh)
        last = "no Python with tomllib"
        for py in _interpreters(binary):
            try:
                p = subprocess.run([py, "-I", "-c", _CHECK] + files, capture_output=True, text=True, timeout=60,
                                   stdin=subprocess.DEVNULL)
                doc = json.loads(p.stdout.strip().splitlines()[-1])
            except (OSError, ValueError, IndexError, subprocess.SubprocessError) as e:
                last = f"{py}: {type(e).__name__}"
                continue
            if doc.get("ok"):
                return
            if doc.get("error") != "no tomllib":
                raise MastError(doc["error"])
            last = f"{py} has no tomllib"
    raise MastError(f"cannot check the policy copy ({last}): needs Python 3.11+ here or in the mast CLI")


# --- `--repo-test`: the [gate] table of the policy copy and the gate plugin copy (`mast_repotest`) -----------------
# `mast.write_policy` appends `[gate] plugin = "ccb_repotest:RepoTestGate"` + its options (`orch_mast.gate_options`);
# `mast.wire` copies `mast_repotest.py` to <run>/mast/plugin/ccb_repotest.py (under the run dir's sandbox write deny)
# and `mast.server_entry` puts that folder on the gateway's PYTHONPATH. A source policy that sets a gate is refused.
GATE_PLUGIN = "ccb_repotest:RepoTestGate"
PLUGIN_FILE = "ccb_repotest.py"
PLUGIN_SOURCE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mast_repotest.py")
_TOP_GATE = re.compile(r"^\s*[\"']?gate[\"']?\s*[.=]")


def plugin_dir(run):
    return os.path.join(run, "mast", "plugin")


STAGE_ROOT = "mast-stage"      # <CCBRIDGE_HOME>/mast-stage/<task id>/: never under the run folder (T38)


def stage_home(task):
    """<CCBRIDGE_HOME>/mast-stage/<task id>: the stage and the gate's private git dir. Outside the run folder: beacon's
    PreToolUse hook refuses every MCP call naming the run folder, so the step-2 upload_file could never pass. The
    worker cannot write it: <CCBRIDGE_HOME>'s children (`mast_protect.CCB_NAMES` has `mast-stage`) are in the sandbox
    denyWrite and the Edit deny rules. Removed at teardown (`remove_stage`)."""
    from . import config
    task = str(task or "")
    if not task or task in (".", "..") or os.sep in task or (os.altsep and os.altsep in task):
        raise MastError(f"repo-test: bad task id {task!r} for the stage folder")
    return os.path.join(str(config.home()), STAGE_ROOT, task)


def stage_dir(task):
    """Where the gate stages an upload's checked copy (stage-then-upload; the worker's sandbox denies writes)."""
    return os.path.join(stage_home(task), "stage")


def with_stage(options):
    """The gate options with `stage` (None stays None: no --repo-test)."""
    return None if options is None else dict(options, stage=stage_dir(options.get("task")))


def remove_stage(task):
    """Remove the task's stage folder (task teardown). -> a line, or None when there was none."""
    try:
        home = stage_home(task)
    except MastError:
        return None
    if not os.path.lexists(home):
        return None
    if os.path.islink(home) or not os.path.isdir(home):
        os.unlink(home)
    else:
        shutil.rmtree(home)
    return f"mast: removed the repo-test stage {home}"


SCRATCH = "tmp/repo-test"    # in the worktree: the snapshot's index, objects and tars (`mast_repotest.snapshot_cmd`)


def _repo_test(d):
    return bool((d.get("mast_auto") or {}).get("repo_test"))


def scratch_exclude(d):
    """What a finish commit of the task (`d`: task.json) never stages: its snapshot scratch, when --repo-test is on.
    Both forms: the prefix of the files in the folder, and the name itself (a link or file of that name)."""
    return [SCRATCH, SCRATCH + "/"] if _repo_test(d) else []


def remove_scratch(d):
    """Remove a --repo-test task's snapshot scratch, and tmp/ when then empty (task teardown). -> output lines.
    The worker could have changed what is there: a linked tmp/ is not followed (the delete would land elsewhere) and
    files that HEAD tracks stay. Never raises: a leftover is ignored by its own .gitignore and never committed."""
    wd = d.get("workdir")
    if not _repo_test(d) or not wd:
        return []
    tmp = os.path.join(wd, "tmp")
    path = os.path.join(tmp, "repo-test")
    if not os.path.lexists(path):
        return []
    left = f"mast: repo-test scratch {path} left: "
    if os.path.islink(tmp):
        return [left + "tmp is a symlink"]
    from . import worktree
    try:
        p = worktree.git(["ls-tree", "-r", "--name-only", "HEAD", "--", SCRATCH], wd, check=False)
        if p.returncode != 0 or p.stdout.strip():
            return [left + ("the commit tracks files in it" if p.returncode == 0 else "git could not list it")]
        if os.path.islink(path):
            os.unlink(path)
        else:
            shutil.rmtree(path)
    except (OSError, subprocess.TimeoutExpired) as e:
        return [left + str(e)]
    try:
        os.rmdir(tmp)
    except OSError:
        pass    # not empty: other files of the repo or the worker
    return [f"mast: removed the repo-test scratch {path}"]


def plugin_copy(run):
    return os.path.join(plugin_dir(run), PLUGIN_FILE)


def gate_table(options):
    """The `[gate]` table Mast reads (`plugin` + the options), as the parsed dict `mast_policy._checked` compares."""
    return dict({"plugin": GATE_PLUGIN}, **options)


def derive_gate(text, options):
    """`text` (already given its [audit] / [taint] paths) with the [gate] table appended; a gate already set refused."""
    from .mast import _table
    top = True
    for line in text.splitlines():
        name = _table(line)
        if name is not None:
            top = False
            if name == "gate" or name.startswith("gate."):
                raise MastError("the policy already sets [gate]: --repo-test brings its own gate plugin")
        elif top and _TOP_GATE.match(line):
            raise MastError("the policy already sets gate at the top level: --repo-test brings its own gate plugin")
    body = "".join(f"{k} = {json.dumps(v, ensure_ascii=False)}\n" for k, v in gate_table(options).items())
    return text + ("" if text.endswith("\n") or not text else "\n") + "\n[gate]\n" + body


def write_plugin(run, stage):
    """The plugin copy under <run>/mast/plugin (written fresh at every wiring), the `stage` folder made. -> its path."""
    os.makedirs(plugin_dir(run), mode=0o700, exist_ok=True)
    os.makedirs(stage, mode=0o700, exist_ok=True)
    dst = plugin_copy(run)
    tmp = dst + ".tmp"
    shutil.copyfile(PLUGIN_SOURCE, tmp)
    os.replace(tmp, dst)
    return dst
