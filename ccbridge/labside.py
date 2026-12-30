# -*- coding: utf-8 -*-
"""The lab side of a `--mast` or `--allow-labhand` job when the box is on (docs/design/STORE.md, section 3, "The lab"): the runner starts it
beside the worker in a box of its own, with what the worker's box does not have (labhand's folder and key, libvirt's socket) and without
what the worker has (Claude Code's folder). The worker reaches it by one socket only, `H/lab/<job>/mcp.sock`; its MCP server is a relay to
that (`lab_relay.py`). What starts there comes from files no worker writes: the plugin's record in the task, the user's own settings,
never the project's `.mcp.json`. It ends with the job; when it does not start, the job does not.

It also has the system bus's socket and `/run/systemd/system` (read-only; without it `systemctl` says the machine has no systemd): the Mast
plugin asks there whether the host firewall's unit is active. No new power: this box already holds libvirt's socket, which is as good as
root, and the worker reaches it by the relay only. Where they are missing the box starts all the same, and the plugin's check refuses.

And it writes the gate's own folders, `stage` and `quarantine` of the run's policy copy (`gate_folders`: checked, never their parents). No
other box has them: a worker could swap an upload after its check, or read foreign data."""
import glob
import json
import os
import select
import shutil
import socket
import subprocess
import time
from urllib.parse import unquote, urlparse

from . import box, config, lab_relay, proctree, worker_sandbox

SOCK = "mcp.sock"
MAST = "mast"
SERVE_IN = "/run/ccbridge-box/lab_relay.py"
RELAY = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lab_relay.py")
TOOLS = ("venvs", ".local/bin", ".local/share/uv", "labhand")       # of the home; not Claude Code, not its folder
DOWNLOADS = "labhand-downloads"         # labhand's own folder for them: in both boxes a link to the job's
READY_S = 60.0
BUS = "/run/dbus/system_bus_socket"     # what `systemctl show` needs, in this box only: the socket,
BOOTED = "/run/systemd/system"          # and the folder by which it knows a machine that runs systemd
GATE = {"stage": "mast-stage", "quarantine": "lab-quarantine"}      # the policy copy's [gate] key: the folder of H it lies below


def needed(meta):
    return bool(meta.get("mast") or meta.get("allow_labhand"))


def server_name(meta):
    return MAST if meta.get("mast") else worker_sandbox.LABHAND


def folder(job_id):
    return os.path.join(str(config.home()), "lab", job_id)


def relay_entry(job_id):
    """The worker's MCP entry for its lab: the relay (the Mast plugin's `server_entry` names this one when the box is on)."""
    return {"type": "stdio", "command": box.PYTHON, "args": ["-I", "-S", RELAY, os.path.join(folder(job_id), SOCK)], "env": {}}


def _record(meta):
    """The plugin's record of its wiring: the task's, a bare job's own."""
    w = (box.task(meta["task"]) if meta.get("task") else meta).get("mast_wiring")
    return w if isinstance(w, dict) else {}


def real_entry(meta):
    """{"command", "args", "env"} of the server to start in the lab box; BoxError when it is not the one that belongs there."""
    if not meta.get("mast"):
        servers = worker_sandbox.user_config(meta).get("mcpServers")
        e = servers.get(worker_sandbox.LABHAND) if isinstance(servers, dict) else None
        if not isinstance(e, dict) or not e.get("command"):
            raise box.BoxError("the user's own MCP servers have no `labhand`: the lab side has nothing to start")
        return e
    rec = _record(meta)
    e = rec.get("serve")                # what the plugin records once its own entry names the relay
    if not e:
        e = next((p.get("value") for p in rec.get("parts") or [] if p.get("keys") == ["mcpServers", MAST]), None)
    copy = os.path.join(meta.get("beacon_run") or "", "mast", "policy.toml")
    if not isinstance(e, dict) or e.get("command") != meta["mast"].get("bin") or e.get("args") != ["serve", "--config", copy]:
        raise box.BoxError("the task's record names no `mast serve` with this run's policy copy: the lab side is not started")
    return e


def _venv(program):
    """The folder of the virtual environment `program` lies in, "" when none."""
    d = os.path.dirname(os.path.dirname(os.path.abspath(os.path.expanduser(program))))
    return d if os.path.isfile(os.path.join(d, "pyvenv.cfg")) else ""


def checkouts(venv):
    """The folders installed into `venv` by `pip install -e`: their code lies outside it."""
    out = []
    for f in glob.glob(os.path.join(venv, "lib", "python*", "site-packages", "*.dist-info", "direct_url.json")):
        try:
            with open(f, encoding="utf-8") as fh:
                d = json.load(fh)
            u = urlparse(d["url"])
            if u.scheme == "file" and d.get("dir_info", {}).get("editable"):
                out.append(unquote(u.path))
        except (OSError, ValueError, KeyError, AttributeError):
            continue
    return out


def lab_tools(cfg, entry):
    """What the lab box reads in place of the worker's tools: Mast, labhand with its settings and key, the plugin."""
    us, env = box.users(), dict(os.environ, **_env(entry))
    out = [os.path.join(u, x) for u in us for x in TOOLS]
    out += [config.expand(x) for x in (cfg.get("frozen_source"), (cfg.get("plugins") or {}).get(MAST), entry.get("cwd"),
                                       env.get("LABHAND_DIR")) if isinstance(x, str) and x]
    out += [os.path.expanduser(env[k]) for k in ("LABHAND_ENV", "DUALVM_ENV", "LABHAND_SSH_KEY", "DUALVM_SSH_KEY") if env.get(k)]
    for v in sorted({_venv(entry["command"]), *(d for u in us for d in glob.glob(os.path.join(u, "venvs", "*")))} - {""}):
        out += [v] + checkouts(v)
    for p in out:
        if any(box.under(x, os.path.realpath(p)) for x in box.users() + box.homes()):
            raise box.BoxError(f"{p} is no folder for the lab box: it holds the whole home")
    return list(dict.fromkeys(out))


def _env(entry):
    return {k: v for k, v in (entry.get("env") or {}).items() if isinstance(v, str)}


def gate_folders(run):
    """The folders the gate writes, by the run's policy copy; [] when it names none (strict mode). BoxError for a path that is not a real
    folder of its own below its place in H: a link on the way or a `..` would open something else."""
    copy, home, out = os.path.join(run, "mast", "policy.toml"), str(config.home()), []
    try:
        import tomllib              # not above: Python 3.11, and only a Mast job in the box needs it
        with open(copy, "rb") as fh:
            gate = tomllib.load(fh).get("gate")
    except FileNotFoundError:       # `mast serve` says so itself
        return []
    except (ImportError, OSError, ValueError) as e:
        raise box.BoxError(f"the gate's folders cannot be read from {copy}: {e}") from e
    for key, place in GATE.items():
        p = gate.get(key) if isinstance(gate, dict) else None
        if p in (None, ""):
            continue
        top = os.path.join(os.path.realpath(home), place)
        real = os.path.realpath(p) if isinstance(p, str) and "\0" not in p else ""
        name = real[len(top) + 1:] if real.startswith(top + "/") else ""
        if not name or p not in (real, os.path.join(home, place, name)):
            raise box.BoxError(f"the gate's {key} folder {p!r} is refused: it must lie below {top}, without a link or `..` on the way")
        if not os.path.isdir(real):
            raise box.BoxError(f"the gate's {key} folder {p!r} is not there")
        out.append(p)
    return out


def lab_box(job, meta, cfg, entry):
    """The lab's box: it writes the worktree, the job's folder, `<run>/mast`, the gate's folders, `~/.mast`, `~/.labhand`."""
    cwd, run, home = box.tree_ok(meta["cwd"]), meta.get("beacon_run"), os.path.expanduser("~")
    down, own = str(job.p("downloads")), [os.path.join(home, x) for x in (".mast", ".labhand")]
    for d in [down] + own:
        os.makedirs(d, mode=0o700, exist_ok=True)
    if run and os.path.islink(os.path.join(run, "mast")):       # an earlier worker's: it would open what it points at
        raise box.BoxError("<run>/mast is a link")
    gate = [os.path.join(run, "mast"), *gate_folders(run)] if run and meta.get("mast") else []
    b = box.Box(cfg, write=[cwd, str(job.dir), *own, *gate], trees=[cwd],
                tool_paths=lab_tools(cfg, entry), read=[BOOTED], sockets=[box.HOLDS["libvirt"], BUS])
    with open(RELAY, encoding="utf-8") as fh:
        b.files[SERVE_IN] = fh.read()
    b.symlinks[os.path.join(home, DOWNLOADS)] = down
    return b


class Lab:
    """One job's lab side. `start` returns when its box stands and its server can be started; else BoxError. (`realscreen.Side` is the same
    way to another server.)"""
    WHAT, LOG = "the lab side", "lab.log"

    def __init__(self, job, meta, cfg):
        self.job, self.meta, self.cfg = job, meta, cfg
        self.folder, self.p = folder(job.id), None

    def start(self, env):
        door = socket.socket(socket.AF_UNIX)
        try:
            made = self._made()
            shutil.rmtree(self.folder, ignore_errors=True)
            os.makedirs(self.folder, mode=0o700)
            name, fd = lab_relay.address(os.path.join(self.folder, SOCK))
            try:
                door.bind(name)
            finally:
                os.close(fd)
            os.chmod(os.path.join(self.folder, SOCK), 0o600)
            door.listen(8)
            with open(self.job.p(self.LOG), "ab") as err:
                self.p = self._popen(made, door.fileno(), env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=err,
                                     start_new_session=True)
            said = self._word()
            if said != "ready":
                raise box.BoxError(said or "it ended at once")
        except OSError as e:
            self.stop()
            raise box.BoxError(f"{self.WHAT} did not start: {e} (its own words: {self.LOG} in the job's folder)") from e
        finally:
            door.close()
        return self

    def _made(self):
        """What `_popen` needs, before anything is made."""
        entry = real_entry(self.meta)
        return entry, lab_box(self.job, self.meta, self.cfg, entry)

    def _popen(self, made, door, env, **kw):
        """The relay's end that serves the open socket `door`."""
        entry, b = made
        cmd = [box.PYTHON, "-I", "-S", SERVE_IN, "--serve", str(door), os.path.expanduser(entry["command"])]
        env = dict({"LABHAND_DOWNLOAD_DIR": str(self.job.p("downloads"))}, **dict(env, **_env(entry)))
        return box.popen(b, cmd + list(entry.get("args") or []), config.expand(entry.get("cwd") or "") or self.meta["cwd"],
                         leader=True, keep=[door], env=env, **kw)

    def _word(self):
        end = time.monotonic() + READY_S
        while time.monotonic() < end:
            if select.select([self.p.stdout], [], [], 0.2)[0]:
                return self.p.stdout.readline().decode("utf-8", "replace").strip()
        return f"no word from it in {READY_S:g} s"

    def stop(self):
        """The whole side, whatever sessions it opened."""
        if self.p:
            proctree.kill_tree(self.p, None)
            try:
                self.p.wait(10)
            except subprocess.TimeoutExpired:
                pass
            self.p.stdout.close()
            self.p = None
        shutil.rmtree(self.folder, ignore_errors=True)


def with_relay(cmd, meta, job_id, name=None):
    """The worker's argv with its lab server replaced by the relay (or the server `name`: the real screen's). Only the strict MCP list is
    sure to name no other way in."""
    at = cmd.index("--mcp-config") + 1 if "--mcp-config" in cmd else 0
    if "--strict-mcp-config" not in cmd or not at:
        raise box.BoxError("such a job in the box needs its MCP servers listed by ccbridge: config worker_mcp_trim=true, no connectors")
    conf = json.loads(cmd[at])
    servers = {n: e for n, e in conf["mcpServers"].items() if n not in ((name,) if name else (MAST, worker_sandbox.LABHAND))}
    servers[name or server_name(meta)] = relay_entry(job_id)
    return cmd[:at] + [json.dumps(dict(conf, mcpServers=servers), separators=(",", ":"))] + cmd[at + 1:]
