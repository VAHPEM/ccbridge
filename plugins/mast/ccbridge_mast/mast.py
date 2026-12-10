# -*- coding: utf-8 -*-
"""Mast in front of a worker's lab tools (`task new / beacon --allow-labhand --mast [POLICY]`).

Mast (~/mast) is a deterministic MCP gateway: it serves the labhand tools to the worker and wraps every
sample-derived result so injected text cannot steer the worker. ccbridge never imports it: it writes the
wiring and calls the `mast` CLI as a subprocess.

The labhand MCP server is a user-scope server (~/.claude.json), which beacon's `setup-project --allow-labhand`
only pre-approves (`mcp__labhand`). With --mast, setup-project runs without --allow-labhand and ccbridge adds,
after it (the "parts", each recorded only when it was absent):
  .mcp.json                     mcpServers.mast = <mast bin> serve --config <run>/mast/policy.toml
  .claude/settings.local.json   enabledMcpjsonServers += mast, permissions.allow += mcp__mast,
                                permissions.deny += mcp__labhand (the direct path, so the worker cannot
                                bypass the gateway; deny beats any allow rule), sandbox.* (the OS boundary for
                                Bash) and Read / Edit denies of labhand's key / .env, <run>/mast and the wiring
                                files (`mast_sandbox`)
<run>/mast/policy.toml is a copy of the policy whose [audit] path and [taint] path point into the run dir
(`mast serve` has no flags for them): audit log <run>/mast/audit/<session>.jsonl, taint store
<run>/mast/audit/<session>.taint. The upstream labhand command is the policy's own [upstreams.labhand].

The record (task.json / job meta `mast_wiring`) is saved before a file is written: the parts added, the
containers created, and each touched file's bytes before the first change. `strip` removes exactly the
recorded parts that still hold what was written, and puts a file's earlier bytes back when what is left
equals them, so beacon's teardown that follows sees the files as its setup left them."""
import json
import os
import re
import shutil

from . import mast_policy, mast_protect
from .mast_policy import MastError, _checked   # noqa: F401  (MastError: re-exported)


SERVER = "mast"
ALLOW = "mcp__mast"
DIRECT = "mcp__labhand"            # the user-scope labhand server's tools: denied while Mast is in front
MCP = ".mcp.json"
SETTINGS = os.path.join(".claude", "settings.local.json")
UPSTREAM = "labhand"
# Paths around the gateway (Bash / Read reach the lab without Mast): denied too while Mast is in front. Deny rules
# hold in every permission mode, but Bash rules match the command TEXT (another spelling passes, pol-rev3 F1-F3):
# they are a tripwire, a second layer. The boundary is Claude Code's OS sandbox (`mast_sandbox.spec`).
# Narrow on purpose: a lab worker must still read ~/labhand/skills/** and ~/labhand/docs/** (Read and cat); what
# is denied is labhand's SSH key (.ssh_keys/, *_ed25519), its .env* files, running labhand itself (the MCP
# server, `-m labhand`, `import labhand`) and editing ~/labhand (Mast starts its upstream from there).
BYPASS = ("Bash(ssh:*)", "Bash(scp:*)", "Bash(sftp:*)", "Bash(rsync:*)",
          "Bash(*ssh_keys*)", "Bash(*ed25519*)", "Bash(*labhand/.env*)",
          "Bash(*labhand-mcp*)", "Bash(*labhand.mcp_server*)", "Bash(*-m labhand*)", "Bash(*labhand/labhand/*)",
          "Bash(*import labhand*)", "Bash(*from labhand*)",
          "Read(~/labhand/.ssh_keys/**)", "Read(~/labhand/.env*)", "Edit(~/labhand/**)")


# --- the binary and the policy ------------------------------------------------------------------------
def find_bin(cfg):
    """The mast CLI: config `mast_bin`, else `mast` on PATH, else ~/venvs/mast/bin/mast (may not exist)."""
    given = (cfg.get("mast_bin") or "").strip()
    if given:
        return os.path.abspath(os.path.expanduser(given))
    return shutil.which("mast") or os.path.expanduser("~/venvs/mast/bin/mast")


def is_executable(path):
    return bool(path) and os.path.isfile(path) and os.access(path, os.X_OK)


def policy_of(cfg, given):
    """`--mast` without a value (given == "") -> config `mast_policy`; -> an absolute path."""
    p = given if given else cfg.get("mast_policy") or ""
    return os.path.abspath(os.path.expanduser(p)) if p else ""


def check(cfg, given):
    """Refuse a --mast that could not serve the lab: -> {"policy", "bin"} for task.json / job meta."""
    policy, binary = policy_of(cfg, given), find_bin(cfg)
    if not policy or not os.path.isfile(policy):
        raise MastError(f"--mast: no policy file {policy or '(config mast_policy is empty)'}")
    with open(policy, encoding="utf-8") as fh:
        text = fh.read()
    if UPSTREAM not in tables(text, "upstreams"):
        raise MastError(f"--mast: {policy} has no [upstreams.{UPSTREAM}] table (the labhand server Mast serves)")
    if not is_executable(binary):
        raise MastError(f"--mast: the mast CLI {binary} is not an executable file (config mast_bin)")
    return {"policy": policy, "bin": binary, "source_sha256": sha256(policy)}    # approved now (pol-rev5 F3)


_HEADER = re.compile(r"^\s*\[(?!\[)\s*([^\]]+?)\s*\]\s*(#.*)?$")
_ARRAY = re.compile(r"^\s*\[\[\s*([^\]]+?)\s*\]\]\s*(#.*)?$")      # [[array of tables]]: a table change too
_PATH_KEY = re.compile(r"^\s*path\s*=")
_DOTTED = re.compile(r"^\s*(audit|taint)\s*\.")


def _table(line):
    m = _HEADER.match(line) or _ARRAY.match(line)
    return None if m is None else ".".join(p.strip().strip('"\'') for p in m.group(1).split("."))


def tables(text, prefix):
    """Names of the [prefix.NAME] tables in a TOML text."""
    out = set()
    for line in text.splitlines():
        name = _table(line)
        if name and name.startswith(prefix + "."):
            out.add(name[len(prefix) + 1:].split(".")[0])
    return out


def derive_policy(text, paths):
    """`text` with `path` of each table in `paths` ({"audit": ..., "taint": ...}) set to the given value:
    the key replaced inside its table, added at the table's end, or the table appended. A dotted root key
    (`audit.path = ...`) or an inline table is refused: the rewrite would not be sure to take effect."""
    out, table, done = [], None, set()

    def close():
        if table in paths and table not in done:
            out.append(f"path = {json.dumps(paths[table])}\n")
            done.add(table)

    for line in text.splitlines(keepends=True):
        name = _table(line)
        if name is not None and _ARRAY.match(line) and name.split(".")[0] in paths:
            raise MastError(f"policy has an array of tables [[{name}]]: [audit] / [taint] must be plain tables")
        if name is not None:
            if out and not out[-1].endswith("\n"):
                out[-1] += "\n"
            close()
            table = name
            out.append(line)
            continue
        if table is None and (_DOTTED.match(line) or re.match(r"^\s*(audit|taint)\s*=", line)):
            raise MastError(f"policy sets {line.strip()[:60]!r} at the top level; use an [audit] / [taint] table")
        if table in paths and _PATH_KEY.match(line):
            if table not in done:
                out.append(f"path = {json.dumps(paths[table])}\n")
                done.add(table)
            continue
        out.append(line)
    if out and not out[-1].endswith("\n"):
        out[-1] += "\n"
    close()
    for name in paths:
        if name not in done:
            out.append(f"\n[{name}]\npath = {json.dumps(paths[name])}\n")
    return "".join(out)


def mast_dir(run):
    return os.path.join(run, "mast")


def audit_dir(run):
    return os.path.join(mast_dir(run), "audit")


def write_policy(policy, run, binary=None, gate=None):
    """<run>/mast/policy.toml: the policy with its audit log and taint store under <run>/mast/audit (`gate`: the
    --repo-test gate options, `mast_policy.derive_gate`). -> its path."""
    with open(policy, encoding="utf-8") as fh:
        text = fh.read()
    adir = audit_dir(run)
    paths = {"audit": os.path.join(adir, "{session}.jsonl"), "taint": os.path.join(adir, "{session}.taint")}
    derived = derive_policy(text, paths)
    if gate is not None:
        derived = mast_policy.derive_gate(derived, gate)
    _checked(text, derived, paths, binary, None if gate is None else mast_policy.gate_table(gate))
    os.makedirs(adir, mode=0o700, exist_ok=True)
    dst = os.path.join(mast_dir(run), "policy.toml")
    tmp = dst + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(derived)
    os.replace(tmp, dst)
    return dst


def server_entry(binary, policy_copy, plugin_dir=None):
    return {"type": "stdio", "command": binary, "args": ["serve", "--config", policy_copy],
            "env": {"PYTHONPATH": plugin_dir} if plugin_dir else {}}


# --- the wiring -------------------------------------------------------------------------------------------
def parts(entry, guard=None):
    """(file, key path, value, kind): kind "key" = a dict key holding value, "item" = a list item, "set" = a
    scalar set to value (an earlier different value is recorded and put back by strip). `guard`: the
    sandbox / Read / Edit parts of `mast_sandbox.spec`."""
    guard = guard or {"sandbox": [], "deny": []}
    if guard["sandbox"]:        # the mast CLI, its venv and its package run unsandboxed: denied (pol-rev5 F1)
        from .mast_sandbox import write_guard
        cli = write_guard(*mast_protect.cli_paths(entry.get("command")), project=guard.get("project"))
        guard = {"sandbox": guard["sandbox"] + cli["sandbox"], "deny": guard["deny"] + cli["deny"]}
    out, seen = [], set()
    for part in _parts(entry, guard):
        key = (part[0], part[1], json.dumps(part[2], sort_keys=True))
        if key not in seen:
            seen.add(key)
            out.append(part)
    return out


def _parts(entry, guard):
    return [(MCP, ("mcpServers", SERVER), entry, "key"),
            (SETTINGS, ("enabledMcpjsonServers",), SERVER, "item"),
            (SETTINGS, ("permissions", "allow"), ALLOW, "item"),
            (SETTINGS, ("permissions", "deny"), DIRECT, "item")] + \
           [(SETTINGS, ("permissions", "deny"), rule, "item") for rule in BYPASS] + \
           [(SETTINGS, keys, value, kind) for keys, value, kind in guard["sandbox"]] + \
           [(SETTINGS, ("permissions", "deny"), rule, "item") for rule in guard["deny"]]


def _read(path):
    """-> (raw text or None when absent, parsed object)."""
    try:
        with open(path, encoding="utf-8") as fh:
            raw = fh.read()
    except FileNotFoundError:
        return None, {}
    try:
        obj = json.loads(raw) if raw.strip() else {}
    except ValueError as e:
        raise MastError(f"{path} is not valid JSON: {e}")
    if not isinstance(obj, dict):
        raise MastError(f"{path} does not hold a JSON object")
    return raw, obj


def _container(obj, keys, want, created, rel):
    """The dict / list at `keys` inside obj, made when missing (its key path appended to `created`)."""
    cur = obj
    for i, k in enumerate(keys):
        last = i == len(keys) - 1
        if k not in cur:
            cur[k] = ([] if want == "list" else {}) if last else {}
            created.append([rel] + list(keys[:i + 1]))
        cur = cur[k]
        if not isinstance(cur, list if last and want == "list" else dict):
            raise MastError(f"{rel}: {'.'.join(keys[:i + 1])} is not a JSON {'list' if last and want == 'list' else 'object'}")
    return cur


def apply(project, entry, record, save, guard=None):
    """Add the parts missing in `project`. `record`: the earlier record (None: none yet); `save(record)` is called
    with the extended record BEFORE any file is written. -> (record, list of lines)."""
    rec = json.loads(json.dumps(record or {"parts": [], "created": [], "before": {}}))
    files, plan = {}, []
    for rel, keys, value, kind in parts(entry, guard):
        if rel not in files:
            files[rel] = _read(os.path.join(project, rel))
        raw, obj = files[rel]
        created, extra = [], {}
        if kind == "set":
            holder = _container(obj, keys[:-1], "dict", created, rel)
            if keys[-1] in holder and holder[keys[-1]] == value:
                continue          # already so (Ve's own value or an earlier start's): not recorded again
            mine = [p for p in rec["parts"] if p["file"] == rel and p["keys"] == list(keys)]
            if mine:              # ours, changed since: keep the value from before ccbridge's first change
                extra = {k: mine[0][k] for k in ("had", "prev") if k in mine[0]}
                rec["parts"] = [p for p in rec["parts"] if p is not mine[0]]
            else:
                extra = {"had": keys[-1] in holder, "prev": holder.get(keys[-1])}
            holder[keys[-1]] = value
        elif kind == "key":
            holder = _container(obj, keys[:-1], "dict", created, rel)
            cur = holder.get(keys[-1])
            if cur == value:
                continue
            if cur is not None:
                mine = any(p["file"] == rel and p["keys"] == list(keys) for p in rec["parts"])
                if not mine:
                    raise MastError(f"{rel} already has a `{SERVER}` server ccbridge did not write: remove it or "
                                    "start without --mast")
                rec["parts"] = [p for p in rec["parts"] if not (p["file"] == rel and p["keys"] == list(keys))]
            holder[keys[-1]] = value
        else:
            lst = _container(obj, keys, "list", created, rel)
            if value in lst:
                continue
            lst.append(value)
        rec["created"] += [c for c in created if c not in rec["created"]]
        rec["before"].setdefault(rel, raw)
        rec["parts"].append(dict({"file": rel, "keys": list(keys), "value": value, "kind": kind}, **extra))
        plan.append(rel)
    if not plan:
        return rec, []
    save(rec)
    lines = []
    for rel in dict.fromkeys(plan):
        path = os.path.join(project, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        write_json(path, files[rel][1])
        lines.append(f"mast: {rel}: added " + ", ".join(".".join(p["keys"]) + ("" if p["kind"] == "key" else f" {p['value']}")
                                                        for p in rec["parts"] if p["file"] == rel))
    return rec, lines


def _get(obj, keys):
    for k in keys:
        if not isinstance(obj, dict) or k not in obj:
            return None
        obj = obj[k]
    return obj


def strip(project, record):
    """Remove the recorded parts that still hold what was written, the containers they created when left empty,
    and a file ccbridge created when nothing is left in it; a file whose rest equals its bytes before the first
    change gets those bytes back. -> lines. A part changed since (by hand) is kept and named."""
    if not record or not record.get("parts"):
        return []
    lines, by_file = [], {}
    for p in record["parts"]:
        by_file.setdefault(p["file"], []).append(p)
    for rel, ps in by_file.items():
        path = os.path.join(project, rel)
        if not os.path.exists(path):
            continue
        _, obj = _read(path)
        removed = []
        for p in ps:
            keys = p["keys"]
            if p["kind"] == "set":
                holder = _get(obj, keys[:-1])
                if isinstance(holder, dict) and keys[-1] in holder and holder[keys[-1]] == p["value"]:
                    if p.get("had"):
                        holder[keys[-1]] = p.get("prev")       # Ve's own earlier value back
                    else:
                        del holder[keys[-1]]
                    removed.append(".".join(keys))
                elif isinstance(holder, dict) and keys[-1] in holder:
                    lines.append(f"mast: {rel}: kept {'.'.join(keys)}: changed since ccbridge wrote it")
            elif p["kind"] == "key":
                holder = _get(obj, keys[:-1])
                if isinstance(holder, dict) and holder.get(keys[-1]) == p["value"]:
                    del holder[keys[-1]]
                    removed.append(".".join(keys))
                elif isinstance(holder, dict) and keys[-1] in holder:
                    lines.append(f"mast: {rel}: kept {'.'.join(keys)}: changed since ccbridge wrote it")
            else:
                lst = _get(obj, keys)
                if isinstance(lst, list) and p["value"] in lst:
                    lst.remove(p["value"])
                    removed.append(f"{'.'.join(keys)} {p['value']}")
        for c in sorted((c for c in record.get("created") or [] if c[0] == rel), key=len, reverse=True):
            holder, last = _get(obj, c[1:-1]), c[-1]
            if isinstance(holder, dict) and holder.get(last) in ([], {}):
                del holder[last]
        before = (record.get("before") or {}).get(rel, "")
        if before is None and obj == {}:
            os.remove(path)
            lines.append(f"mast: {rel}: removed (ccbridge created it, nothing else is in it)")
            continue
        if before is not None and _same(before, obj):
            write_json(path, obj, raw=before)
        else:
            write_json(path, obj)
        if removed:
            lines.append(f"mast: {rel}: removed " + ", ".join(removed))
    return lines


def write_json(path, obj, raw=None):
    """Atomic write of `obj` as JSON (or the exact text `raw`), keeping an existing file's permission bits:
    beacon's teardown compares a file with its backup by bytes and mode."""
    try:
        mode = os.stat(path).st_mode & 0o7777
    except FileNotFoundError:
        mode = None
    tmp = f"{path}.tmp{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(raw if raw is not None else json.dumps(obj, indent=2, ensure_ascii=False) + "\n")
    if mode is not None:
        os.chmod(tmp, mode)
    os.replace(tmp, path)


def sha256(path):
    import hashlib
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def policy_copy(run):
    return os.path.join(mast_dir(run), "policy.toml")


def wire(project, run, info, record, save, beacon_home=None, repo_test=None):
    """A start of a --mast task / job: the recorded policy copy verified (sha256), the copy written again under
    <run>/mast, then the parts (the gateway, the sandbox, the deny rules). `repo_test`: the gate plugin's options
    (`orch_mast.gate_options`; its plugin copy checked and written like the policy copy). -> (record, lines)."""
    from ccbridge import config
    from . import mast_guard, mast_sandbox
    src = mast_guard.check_source(info, record)        # pol-rev5 F3: a changed SOURCE policy is refused
    copy, repo_test = policy_copy(run), mast_policy.with_stage(repo_test)
    plug = mast_policy.plugin_copy(run)
    for path, want in ((copy, (record or {}).get("policy_sha256")), (plug, (record or {}).get("plugin_sha256"))):
        if want and os.path.exists(path) and sha256(path) != want:
            raise MastError(f"{path} changed since ccbridge wrote it (sha256 {want[:12]}…): something rewrote the "
                            "copy; look at it, then remove it to have it derived again")
    with open(info["policy"], encoding="utf-8") as fh:
        text = fh.read()
    if beacon_home is None:
        beacon_home = os.path.expanduser(config.load().get("beacon_home") or "")
    guard = mast_sandbox.spec(project, run, text, beacon_home, info["policy"], info.get("bin"))
    if guard["held"]:
        raise MastError(f"{project} holds code or config that runs outside the sandbox ("
                        + ", ".join(guard["held"][:3]) + "): a --mast worker there could rewrite it; run the task "
                        "in a worktree (`task new --worktree yes`), never in this checkout (pol-rev5 F1)")
    copy = write_policy(info["policy"], run, info.get("bin"), repo_test)
    plug = mast_policy.write_plugin(run, repo_test["stage"]) if repo_test is not None else None
    mast_guard.check_source(dict(info, source_sha256=src), None)      # not rewritten while it was copied
    entry = server_entry(info["bin"], copy, plug and os.path.dirname(plug))
    rec, lines = apply(project, entry, record, save, guard)
    digest, expect = sha256(copy), mast_guard.snapshot(project)       # F5: the whole wiring files, as written
    pdig = {"plugin_sha256": sha256(plug)} if plug else {}
    if (rec.get("policy_sha256"), rec.get("source_sha256"), rec.get("expect"), rec.get("plugin_sha256")) != \
            (digest, src, expect, pdig.get("plugin_sha256")):
        rec.update(policy_sha256=digest, source_sha256=src, expect=expect, **pdig)
        save(rec)
    hosts = ", ".join(guard["hosts"]) or "none found"
    return rec, [f"mast: {SERVER} serve --config {copy} (from {info['policy']}) · audit and taint under "
                 f"{audit_dir(run)} · {DIRECT} denied · Bash sandbox on (labhand key / .env unreadable, run dir "
                 f"and wiring read-only, lab hosts {hosts} denied) · Read / Edit deny rules"
                 + (f" · repo-test gate {plug}" if plug else "")] + guard["notes"] + lines


def _same(raw, obj):
    try:
        return (json.loads(raw) if raw.strip() else {}) == obj
    except ValueError:
        return False
