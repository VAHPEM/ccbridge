# -*- coding: utf-8 -*-
"""CLI: the board on Ve's phone over Tailscale Serve (G-16, `docs/phone-remote.md`, `webremote`, `termdevice`).

`device list` prints the remote devices (code, state, first seen, User-Agent summary, Tailscale login);
`device approve CODE` / `device revoke CODE | --all` (orchestrator only: `refuse_inside_worker`) approve a pending
device / drop a device and every login minted for it (its open terminals close within seconds).
`remote status`: the tailscale CLI, this Mac's tailnet name (`tailscale status --json` Self.DNSName), whether
`tailscale serve` proxies to the board, config `remote_host`, the devices. `remote setup [--dry-run] [--port N]`
(orchestrator only): finds the CLI (PATH, then the App's binary), reads the name, writes config `remote_host`, runs
`tailscale serve --bg http://127.0.0.1:<port>` (printed first; `--dry-run` only prints) and prints the phone URL
with the login secret in the fragment, like `term open` (never inside a Claude Code session or a pane: there the
URL is printed without it). Without the CLI it prints the install steps and exits 1. Standard library only."""
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time

from . import boardproof, config, orchestrator, proctree, termauth, termdevice, webremote

APP_CLI = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
INSTALL = """tailscale is not installed on this Mac. To use the board from your iPhone:
  1. Install Tailscale on the Mac: Mac App Store ("Tailscale") or https://tailscale.com/download/mac
  2. Open it and sign in.
  3. Install the Tailscale app on the iPhone (App Store) and sign in with the SAME account.
  4. Run `ccbridge remote setup` again."""
INSTALL_LINUX = """tailscale is not installed on this machine. To use the board from your phone:
  1. Install it: https://tailscale.com/download/linux, then `sudo tailscale up`
  2. Install the Tailscale app on the phone and sign in with the SAME account.
  3. Run `ccbridge remote setup` again."""


def find_tailscale():
    """The tailscale CLI's path, or None."""
    p = shutil.which("tailscale")
    if p:
        return p
    return APP_CLI if os.path.isfile(APP_CLI) and os.access(APP_CLI, os.X_OK) else None


def run(argv, timeout=20):
    """-> (exit code, stdout, stderr); never raises (tests replace it)."""
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as e:
        return 127, "", f"{type(e).__name__}: {e}"
    return p.returncode, p.stdout, p.stderr


ENABLE_URL = re.compile(r"https://login\.tailscale\.com/[^\s\"'<>)]+")


def _text(b):
    """bytes / str / None (a TimeoutExpired's partial output) -> str."""
    return b.decode("utf-8", "replace") if isinstance(b, (bytes, bytearray)) else (b or "")


def run_serve(argv, timeout=60, poll=0.2):
    """Run `tailscale serve`, reading its output as it arrives. -> (exit code, stdout, stderr, enable link or "",
    timed out). It blocks while the tailnet admin has not enabled Serve / HTTPS and prints a login.tailscale.com
    link: on seeing one (or at `timeout`) the child is killed, never left running. Never raises."""
    try:
        p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except (OSError, subprocess.SubprocessError) as e:
        return 127, "", f"{type(e).__name__}: {e}", "", False
    bufs = {"out": bytearray(), "err": bytearray()}

    def pump(stream, key):
        for chunk in iter(lambda: stream.read1(4096) if hasattr(stream, "read1") else stream.read(4096), b""):
            bufs[key].extend(chunk)
    threads = [threading.Thread(target=pump, args=(s, k), daemon=True) for s, k in ((p.stdout, "out"), (p.stderr, "err"))]
    for t in threads:
        t.start()
    deadline, link, timed_out = time.monotonic() + timeout, "", False
    while True:
        m = ENABLE_URL.search(_text(bytes(bufs["out"])) + "\n" + _text(bytes(bufs["err"])))
        if m:
            link = m.group(0)
            break
        if p.poll() is not None:
            break
        if time.monotonic() >= deadline:
            timed_out = True
            break
        time.sleep(poll)
    if p.poll() is None:
        try:
            p.kill()
        except OSError:
            pass
    try:
        p.wait(timeout=5)
    except subprocess.SubprocessError:
        pass
    for t in threads:
        t.join(1)
    code = p.poll()
    return (127 if code is None else code), _text(bytes(bufs["out"])), _text(bytes(bufs["err"])), link, timed_out


def dns_name(cli):
    """(this Mac's tailnet name without the final dot, or "", the error text)."""
    code, out, err = run([cli, "status", "--json"])
    if code != 0:
        return "", (err or out or f"exit {code}").strip()[:300]
    try:
        name = (json.loads(out).get("Self") or {}).get("DNSName") or ""
    except (ValueError, AttributeError):
        return "", "tailscale status --json: not JSON"
    name = webremote.valid_host(name)
    return name, "" if name else "no tailnet name (is Tailscale signed in and MagicDNS on?)"


def serve_target(port):
    return f"http://127.0.0.1:{int(port)}"


def serving(cli, port):
    """True when `tailscale serve status --json` proxies to the board's port; None when it cannot be read."""
    code, out, _ = run([cli, "serve", "status", "--json"])
    if code != 0:
        return None
    return any(f"{h}:{int(port)}" in out for h in ("127.0.0.1", "localhost"))


def _port(args):
    port = args.port if getattr(args, "port", None) is not None else int(config.load()["graph_port"])
    if not 0 < port < 65536:
        raise orchestrator.OrchestratorError(f"bad port {port}")
    return port


def _when(ts):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if isinstance(ts, (int, float)) else "-"


def device_lines():
    rows = termdevice.devices()
    if not rows:
        return ["no remote devices"]
    return [f"{d.get('code')}  {d.get('state'):<8}  first seen {_when(d.get('first_seen'))}  "
            f"{d.get('ua') or '-'}  {d.get('ts_user') or ''}".rstrip() for d in rows]


def cmd_device(args):
    if args.op == "list":
        print("\n".join(device_lines()))
        return 0
    orchestrator.refuse_inside_worker()
    if args.op == "approve":
        if not termdevice.approve(args.code):
            print(f"no device with code {args.code!r} (`ccbridge device list`)")
            return 1
        print(f"approved {args.code.upper()}: the phone opens the board within seconds")
        return 0
    if bool(args.all) == bool(args.code):
        raise orchestrator.OrchestratorError("give a CODE or --all")
    n = termdevice.revoke(args.code, everything=args.all)
    print(f"revoked {n} device(s); their logins ended, open terminals close within seconds")
    return 0 if n or args.all else 1


def remote_status(args):
    port, cli = _port(args), find_tailscale()
    rh = config.load().get("remote_host") or ""
    print(f"tailscale CLI: {cli or 'not found (see `ccbridge remote setup`)'}")
    if cli:
        name, err = dns_name(cli)
        print(f"tailnet name: {name or err}")
        s = serving(cli, port)
        print(f"tailscale serve -> {serve_target(port)}: {'yes' if s else 'unknown' if s is None else 'no'}")
    shown = rh if webremote.valid_host(rh) else (f"{rh!r} (invalid: must be <name>.ts.net; remote off)" if rh else
                                                 "(empty: remote access off)")
    print(f"remote_host: {shown}")
    print("devices:\n  " + "\n  ".join(device_lines()))
    return 0


def remote_setup(args):
    from .cli_term import in_session
    orchestrator.refuse_inside_worker()
    port, cli = _port(args), find_tailscale()
    if not cli:
        print(INSTALL_LINUX if proctree._linux() else INSTALL)
        return 1
    name, err = dns_name(cli)
    if not name:
        print(f"cannot read this Mac's tailnet name: {err}")
        return 1
    if not args.dry_run:
        try:
            boardproof.host(port)     # Serve hands a phone's login to whatever holds the port; a refusal changes nothing
        except boardproof.NotOwn as e:
            print(f"{e} Nothing was changed; then run `ccbridge remote setup` again.", file=sys.stderr)
            return 1
    serve = [cli, "serve", "--bg", serve_target(port)]
    print(f"config remote_host = {name}")
    print("running: " + " ".join(shlex.quote(a) for a in serve))
    if args.dry_run:
        print(f"(dry run: nothing written or run) phone URL: https://{name}/#/terminal")
        return 0
    config.save({"remote_host": name})
    code, out, err, link, timed_out = run_serve(serve, timeout=60)
    if link:
        print(f"Serve (or HTTPS) is not enabled on your tailnet: open {link} on this Mac, enable it, then run "
              f"`ccbridge remote setup` again.")
        return 1
    if timed_out:
        print(f"tailscale serve timed out after 60 seconds without finishing. Output so far: "
              f"{(err + out).strip()[:500] or '(none)'}")
        return 1
    if code != 0:
        print(f"tailscale serve failed (exit {code}): {(err or out).strip()[:500]}")
        return 1
    if in_session():
        print(f"phone URL (secret not shown inside a Claude Code session / pane, or when `ps` cannot tell; run "
              f"`ccbridge remote setup` in your own shell): https://{name}/#/terminal")
    else:
        print(f"open on the iPhone (Safari, Tailscale on): https://{name}/#/terminal?k={termauth.ensure_secret()}")
    print("then approve it here: `ccbridge device list`, `ccbridge device approve CODE`")
    return 0


def cmd_remote(args):
    return remote_setup(args) if args.op == "setup" else remote_status(args)


def add_parser(sub):
    p = sub.add_parser("device", help="phones reaching the board over Tailscale: list, approve, revoke")
    dsub = p.add_subparsers(dest="op", required=True)
    dsub.add_parser("list", help="code, state, first seen, browser, Tailscale login of each device")
    d = dsub.add_parser("approve", help="approve the pending device showing CODE")
    d.add_argument("code", metavar="CODE")
    d = dsub.add_parser("revoke", help="drop a device (or --all) and end its logins at once")
    d.add_argument("code", nargs="?", metavar="CODE")
    d.add_argument("--all", action="store_true", help="every device")
    p.set_defaults(fn=cmd_device)
    p = sub.add_parser("remote", help="the board on your phone via Tailscale Serve: status, setup")
    rsub = p.add_subparsers(dest="op", required=True)
    for op, hlp in (("status", "tailscale CLI, tailnet name, serve config, remote_host, devices"),
                    ("setup", "write remote_host, run `tailscale serve --bg`, print the phone URL")):
        r = rsub.add_parser(op, help=hlp)
        r.add_argument("--port", type=int, default=None, help="board port (default: config graph_port)")
        if op == "setup":
            r.add_argument("--dry-run", action="store_true", help="only print what it would write and run")
    p.set_defaults(fn=cmd_remote)
