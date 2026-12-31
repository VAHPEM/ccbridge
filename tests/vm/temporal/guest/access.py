"""Case `access`, as root: who gets an answer? Every caller is a process of its own, the strangers are the second Linux account."""
import asyncio
import json
import re
import subprocess
import sys

sys.path.insert(0, "/opt/trial")
import drive  # noqa: E402
import job  # noqa: E402

PROBE = """
import socket, ssl, sys
port, tls = int(sys.argv[1]), sys.argv[2] == 'tls'
s = socket.create_connection(('127.0.0.1', port), 10); s.settimeout(10)
if tls:
    c = ssl.create_default_context(); c.check_hostname = False; c.verify_mode = ssl.CERT_NONE; c.set_alpn_protocols(['h2'])
    s = c.wrap_socket(s)
    s.settimeout(3)
    try:                # the refusal comes by itself; sending first could make a reset overtake it
        print('answered' if s.recv(100) else 'closed'); sys.exit()
    except socket.timeout:
        s.settimeout(10)
s.sendall(b'PRI * HTTP/2.0\\r\\n\\r\\nSM\\r\\n\\r\\n' + bytes([0, 0, 0, 4, 0, 0, 0, 0, 0]))
d = s.recv(100)
print('answered' if d else 'closed')
"""


def as_user(user, *argv):
    p = subprocess.run(["runuser", "-u", user, "--", *argv], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300, cwd="/")
    return p.returncode, p.stdout.strip(), p.stderr.strip()


def call(user, *argv):
    code, out, err = as_user(user, "/opt/venv/bin/python", "/opt/trial/caller.py", *argv)
    return json.loads(out) if code == 0 else {"all": "no result: " + err[-200:]}


def ports():
    out = []
    for ln in drive.sh("ss", "-Hlntup").splitlines():
        w = ln.split()
        name = re.search(r'"([^"]+)"', ln)
        address, port = w[4].rsplit(":", 1)
        where = "this machine only" if address.startswith(("127.", "[::1]")) else "every address" if address in ("0.0.0.0", "[::]", "*") else "the network"
        out.append({"proto": w[0], "port": int(port), "for": where, "process": name.group(1) if name else "?"})
    return sorted(out, key=lambda p: (p["process"], p["port"], p["for"]))


async def main():
    client = await drive.connect()
    await drive.healthy()
    ids = [drive.create("acc", 600), drive.create("acc-stop", 600)]
    for i in ids:
        await drive.submit(client, i)
    await drive.running(ids)
    names = ("list", "history", "start", "signal")

    def refused(r):
        return set(r) == {*names, "stop"} and "answered" not in r.values() and all("RPCError" in v or "RuntimeError" in v for v in r.values())
    for kind, what in (("plain", "no TLS at all"), ("nocert", "TLS without a certificate"), ("foreign", "a certificate of another authority")):
        r = call("other", kind, "acc")
        drive.record("access", f"the second account, {what}", refused(r), {"operations": len(r), "answered": sum(v == "answered" for v in r.values())},
                     "; ".join(f"{k}: {v}" for k, v in r.items()))

    # what the second account can do besides: the key, the database's socket, the job's folder, the runner itself
    pid = job.read(job.JOBS / "acc" / "runner.json")["pid"]
    tries = {"read the worker's key": ["cat", "/srv/trial/keys/worker.key"], "read the server's key": ["cat", "/etc/temporal/keys/front.key"],
             "read the server's configuration": ["cat", "/etc/temporal/config/s4.yaml"], "list the jobs' folders": ["ls", "/srv/trial/jobs"],
             "reach the database's socket": ["python3", "-c", "import socket; socket.socket(socket.AF_UNIX).connect('/run/pgtrial/.s.PGSQL.5432')"],
             "use the container's daemon": ["docker", "ps"], "kill the runner": ["kill", "-9", str(pid)],
             "stop the service": ["systemctl", "--no-ask-password", "stop", "temporal"]}
    got = {k: as_user("other", *v) for k, v in tries.items()}
    done = [k for k, (code, _, _) in got.items() if code == 0]
    drive.record("access", "the second account, past Temporal", not done, {"tried": len(tries), "succeeded": len(done)},
                 "; ".join(f"{k}: {(e.splitlines() or ['worked'])[-1][:90]}" for k, (_, _, e) in got.items()))

    listed, answers = ports(), {}
    for p in listed:
        if p["process"] == "temporal-server":
            port = str(p["port"])
            answers[port] = {how: (lambda r: r[1] or r[2].splitlines()[-1][:80])(as_user("other", "python3", "-c", PROBE, port, how)) for how in ("tls", "plain")}
    open_ones = [p for p, a in answers.items() if "answered" in a.values()]
    unasked = [p for p, a in answers.items() if not re.search("certificate.required", a["tls"], re.I)]      # closed is not refused
    outside = [p for p in listed if p["process"] == "temporal-server" and p["for"] != "this machine only"]
    drive.record("access", "every port of Temporal, without a certificate", len(answers) >= 8 and not open_ones and not unasked and not outside,
                 {"ports_that_listen": listed, "temporal_ports": len(answers), "answered": len(open_ones), "asked_for_no_certificate": len(unasked), "beyond_this_machine": len(outside)},
                 "no web page, no HTTP port and no metrics port is configured; " + "; ".join(f"{p}: {a}" for p, a in sorted(answers.items())))

    r = call("trial", "right", "acc")
    alive = job.locked(job.JOBS / "acc")
    drive.record("access", "the control: the worker's own certificate", all(r.get(n) == "answered" for n in (*names, "stop")) and alive,
                 {"operations": len(r), "answered": sum(v == "answered" for v in r.values()), "job_untouched": alive},
                 "without an authorizer this one certificate may do everything, also stop: " + json.dumps(r))


if __name__ == "__main__":
    asyncio.run(main())
