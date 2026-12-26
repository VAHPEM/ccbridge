# -*- coding: utf-8 -*-
"""The API key on Linux (`ccbridge/apikey.py`): `api_key_linux` (store, read, remove, too old, no plain file, a refusal
never repeats the value, the job gets the decrypt command) and `api_key_worker_denied` (what a worker is refused).
A made-up key and a FAKE `systemd-creds` (CCBRIDGE_TEST_CREDS): never the real one, never a real credential."""
import base64
import contextlib
import io
import json
import os
import re
import shlex
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from model_args import named  # noqa: E402
from test_api_billing import KEY, files_with_key
from ccbridge import apikey, billing, cli, config, jobs, orchestrator, proctree, worker_sandbox
from test_ccbridge import Base as RunBase

# encrypt: a mark and the text in base64, backwards; decrypt: only a text with that mark. Every call: argv and env names.
FAKE = """#!%s
import base64, json, os, sys
a = sys.argv[1:]
with open(%r, "a") as f:
    f.write(json.dumps({"argv": a, "env": dict(os.environ)}) + "\\n")
if a == ["--version"]:
    print("systemd %s (fake)")
    raise SystemExit
assert a[:2] == ["--user", "--name=ccbridge-anthropic-api"] and a[-1] == "-", "wrong call"
text = sys.stdin.read() if a[3] == "-" else open(a[3]).read()
if a[2] == "encrypt" and a[3] == "-":
    print("FAKE" + base64.b64encode(text.encode()).decode()[::-1])
elif a[2] == "decrypt" and text.startswith("FAKE"):
    sys.stdout.write(base64.b64decode(text.strip()[4:][::-1]).decode())
else:
    sys.stderr.write("bad credential " + text)
    raise SystemExit(1)
"""


def fake_creds(d, version="259", body=None):
    p = Path(d) / f"creds-{version}"
    p.write_text(body or FAKE % (sys.executable, str(Path(d) / "calls.jsonl"), version))
    p.chmod(p.stat().st_mode | stat.S_IXUSR)
    return str(p)


class KeyBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ccb-key-")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(os.path.realpath(tmp.name))
        self.home = self.tmp / "a home"                 # a space: the helper command must quote it
        env = {"CCBRIDGE_HOME": str(self.home), apikey.TEST_CREDS: fake_creds(self.tmp)}
        for p in (mock.patch.dict(os.environ, env), mock.patch.object(proctree, "_linux", lambda: True),
                  mock.patch.object(orchestrator, "refuse_inside_worker", lambda: None)):
            p.start()
            self.addCleanup(p.stop)
        os.environ.pop(billing.TEST_SECURITY, None)     # restored by the patch above
        self.file = Path(apikey.path())

    def creds(self, version="259", body=None):
        os.environ[apikey.TEST_CREDS] = fake_creds(self.tmp, version, body)

    def cc(self, *argv, stdin=""):
        """`ccbridge ARGV` in this process -> (exit code, everything it printed)."""
        out = io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO(stdin)), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(out):
            code = cli.main(named(argv))
        return code, out.getvalue()

    def calls(self):
        p = self.tmp / "calls.jsonl"
        return p.read_text() if p.exists() else ""


class TestKey(KeyBase):
    def test_api_key_linux_store_read_remove(self):
        self.assertEqual(self.cc("apikey", "status")[0], 1)
        for end in ("", "\n", "\r\n"):
            code, out = self.cc("apikey", "set", stdin=KEY + end)
            self.assertEqual(code, 0, out)
            self.assertNotIn(KEY, out)
            self.assertEqual(billing.read_key(), KEY)
        self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o600)
        self.assertEqual(self.file.parent, self.home)
        self.assertEqual([p.name for p in self.home.iterdir() if p.name.endswith(".tmp")], [])
        code, out = self.cc("apikey", "status")
        self.assertEqual((code, out), (0, "API key: a key is stored and readable\n"))
        self.assertEqual(self.cc("apikey", "remove")[0], 0)
        self.assertFalse(self.file.exists())
        self.assertIsNone(billing.read_key())
        code, out = self.cc("apikey", "remove")
        self.assertEqual((code, out), (0, "API key: none was stored\n"))

    def test_api_key_linux_no_plain_file(self):
        self.assertEqual(self.cc("apikey", "set", stdin=KEY)[0], 0)
        self.assertEqual(billing.read_key(), KEY)
        self.assertIn('"encrypt"', self.calls())
        self.assertNotIn(KEY, self.calls())
        self.assertEqual(files_with_key(self.tmp), [])

    def test_api_key_linux_hidden_prompt_on_a_terminal(self):
        import getpass
        tty = mock.Mock(isatty=lambda: True)
        with mock.patch.object(sys, "stdin", tty), contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.object(getpass, "getpass", return_value=KEY) as ask:
            self.assertEqual(cli.main(["apikey", "set"]), 0)
        self.assertEqual(ask.call_count, 1)
        tty.read.assert_not_called()
        self.assertEqual(billing.read_key(), KEY)
        out = io.StringIO()
        with mock.patch.object(sys, "stdin", tty), contextlib.redirect_stderr(out), \
                mock.patch.object(getpass, "getpass", side_effect=getpass.GetPassWarning("echo")):
            self.assertEqual(cli.main(["apikey", "set"]), 1)      # it would show the key: no prompt at all
        self.assertIn("no hidden prompt", out.getvalue())

    def test_api_key_linux_refusal_hides_value(self):
        for bad in ("", "\n", " ", KEY[:20] + " " + KEY[20:], KEY + "\n\n", KEY + "\nx", " " + KEY, "hunter2-hunter2-hunter2",
                    KEY.replace("api03", "oat01"), KEY.replace("api03", "admin01"), KEY + "é", KEY + "\0", KEY + "a" * 5000):
            code, out = self.cc("apikey", "set", stdin=bad)
            self.assertEqual(code, 2, repr(bad[:60]))
            self.assertIn("refused: the value", out)
            for part in (bad.strip(), KEY[14:], "hunter2"):
                if part:
                    self.assertNotIn(part, out)
            self.assertFalse(self.file.exists())
        self.assertNotIn("encrypt", self.calls())

    def test_api_key_linux_takes_every_kind_of_key(self):
        for kind in ("usr", "usr01", "svc", "svc01"):
            key = KEY.replace("api03", kind)
            code, out = self.cc("apikey", "set", stdin=key)
            self.assertEqual(code, 0, out)
            self.assertEqual(apikey.read(), key)
        for kind in ("oat01", "admin01", "sid01", "xyz01"):
            code, out = self.cc("apikey", "set", stdin=KEY.replace("api03", kind))
            self.assertEqual(code, 2, out)

    def test_api_key_linux_too_old_or_absent_never_a_plain_file(self):
        for version, body, want in (("255", None, "systemd 255 is too old"), ("0", "#!/bin/sh\nexit 1\n", "no working systemd-creds")):
            self.creds(version, body)
            code, out = self.cc("apikey", "set", stdin=KEY)
            self.assertEqual(code, 2)
            self.assertIn(want, out)
            self.assertIn("subscription", out)
            self.assertEqual(files_with_key(self.tmp), [])
            self.assertFalse(self.file.exists())
            self.assertIn(want, self.cc("apikey", "status")[1])
        os.environ[apikey.TEST_CREDS] = str(self.tmp / "nowhere")
        self.assertIn("no working systemd-creds", self.cc("apikey", "set", stdin=KEY)[1])
        self.assertEqual(self.job_meta(), ("subscription", billing.NO_CREDS))

    def test_api_key_linux_failed_encryption_keeps_the_old_key(self):
        self.assertEqual(self.cc("apikey", "set", stdin=KEY)[0], 0)
        was = self.file.read_bytes()
        ver = 'if [ "$1" = --version ]; then echo "systemd 259"; exit; fi\n'
        for n, body in enumerate(("cat >&2; exit 1", "cat", "cat >/dev/null; echo FAKEother", ":")):  # fails (and says the key),
            self.creds(f"bad{n}", "#!/bin/sh\n" + ver + body + "\n")          # does not encrypt, cannot read back, says nothing
            code, out = self.cc("apikey", "set", stdin=KEY + "2")
            self.assertEqual(code, 1, body)
            self.assertNotIn(KEY, out)
            self.assertEqual(self.file.read_bytes(), was)
        self.assertEqual([p.name for p in self.home.iterdir() if p.name.endswith(".tmp")], [])

    def test_api_key_linux_unreadable_key(self):
        self.home.mkdir()
        self.file.write_text("from another machine")
        self.assertIsNone(billing.read_key())
        code, out = self.cc("apikey", "status")
        self.assertEqual(code, 1)
        self.assertIn("cannot be read", out)
        self.assertNotIn("another machine\n", out)              # systemd-creds' own words are not passed on
        self.file.write_text("FAKE" + base64.b64encode(b"no key").decode()[::-1])
        self.assertIsNone(billing.read_key())
        self.assertEqual(self.job_meta(), ("subscription", billing.MISSING))

    def test_api_key_linux_a_link_at_the_path_is_replaced(self):
        self.home.mkdir()
        other = self.tmp / "other"
        other.write_text("mine")
        self.file.symlink_to(other)
        self.assertEqual(self.cc("apikey", "set", stdin=KEY)[0], 0)
        self.assertFalse(self.file.is_symlink())
        self.assertEqual(other.read_text(), "mine")

    def job_meta(self):
        """(billing, why) of an API job as its runner starts it; its relay is stopped again."""
        jd, state = self.tmp / "job", {"cfg": config.load()}
        jd.mkdir(exist_ok=True)
        jobs.write_json(jd / "meta.json", {"billing": "api", "billing_why": "share"})
        self.meta = billing.helper_meta(jobs.Job(jd), jobs.Job(jd).meta, state)
        if "api" in state:
            state["api"].stop()
        self.assertNotIn(KEY, json.dumps(self.meta) + (jd / "meta.json").read_text())
        return jobs.Job(jd).meta["billing"], jobs.Job(jd).meta["billing_why"]

    def test_api_key_linux_job_gets_a_token_and_a_pane_the_decrypt_command(self):
        self.assertEqual(self.job_meta(), ("subscription", billing.MISSING))
        self.cc("apikey", "set", stdin=KEY)
        self.assertEqual(self.job_meta(), ("api", "share"))
        self.assertRegex(self.meta["api_key_helper"], r"^cat '.*/api-[0-9]+-[0-9]+-\w+/token'$")      # its relay's (`api_relay`)
        helper = apikey.helper()
        self.assertEqual(shlex.split(helper)[1:], ["--user", "--name=ccbridge-anthropic-api", "decrypt", str(self.file), "-"])
        r = subprocess.run(helper, shell=True, capture_output=True, text=True, cwd="/")      # as Claude Code runs it
        self.assertEqual(r.stdout, KEY)
        argv, st = billing.pane_argv({"argv": ["claude"], "role": "eureka", "billing": "api"})
        self.assertEqual(json.loads(argv[-1])["apiKeyHelper"], helper)
        self.assertEqual(st, {"billing": "api"})

    def test_api_key_linux_the_real_tool_has_a_fixed_path(self):
        del os.environ[apikey.TEST_CREDS]
        with mock.patch.object(apikey.os, "access", return_value=True):
            self.assertEqual(apikey.tool(), "/usr/bin/systemd-creds")

    def test_api_key_linux_doctor_row(self):
        def row(**cfg):
            level, name, text = billing.doctor_row(dict(config.load(), **cfg))
            self.assertEqual(name, "API billing")
            self.assertNotIn(KEY, text)
            return level, text
        self.assertEqual(row()[0], "INFO")
        level, text = row(api_billing=True)
        self.assertEqual(level, "WARN")
        self.assertIn("no key stored: `ccbridge apikey set`", text)
        self.cc("apikey", "set", stdin=KEY)
        level, text = row(api_billing=True)
        self.assertEqual(level, "OK")
        self.assertIn("a key is stored and readable", text)
        self.assertEqual(row(api_billing=True, box="on"), (level, text))        # the box changes nothing: the relay is outside it
        self.assertIn("relay", text)
        self.creds("255")
        self.assertIn("too old", row(api_billing=True)[1])

    def test_api_key_linux_macos_keeps_the_keychain(self):
        with mock.patch.object(proctree, "_linux", lambda: False), mock.patch.object(billing, "SECURITY", str(self.tmp / "none")):
            code, out = self.cc("apikey", "set", stdin=KEY)
            self.assertEqual(code, 2)
            self.assertIn(billing.STORE_CMD, out)
            self.assertIn("security delete-generic-password", self.cc("apikey", "remove")[1])
            self.assertEqual(self.cc("apikey", "status")[0], 1)
            self.assertIn("find-generic-password", billing.key_helper())
        self.assertFalse(self.file.exists())


class TestRealJob(RunBase):
    def test_api_key_linux_real_job_gets_a_token_not_the_key(self):
        """A whole `ccbridge run --billing api` with a stored key: a token's file in --settings, the key and the decrypt command nowhere."""
        env = {apikey.TEST_CREDS: fake_creds(self.tmp), "FAKE_CLAUDE_ENV": str(self.tmp / "env.jsonl")}
        with mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.home), apikey.TEST_CREDS: env[apikey.TEST_CREDS]}):
            apikey.store(KEY)
        # the detached runner is a process of its own: on a Mac it would ask the Keychain
        if not proctree._linux():
            self.skipTest("Linux only: the key of a real job from systemd-creds")
        p = self.cc_done("run", "--cwd", str(self.project), "--prompt", "x", "--billing", "api", extra_env=env)
        argv = json.loads(self.args_log.read_text().splitlines()[-1])
        got = json.loads(argv[argv.index("--settings") + 1])
        self.assertRegex(got["apiKeyHelper"], r"^cat \S+/api-[0-9]+-[0-9]+-\w+/token$")
        self.assertFalse(any("systemd-creds" in str(v) or "creds-" in str(v) for k, v in got.items() if k != "permissions"))
        self.assertNotIn("ANTHROPIC_API_KEY", json.loads((self.tmp / "env.jsonl").read_text().splitlines()[-1])["names"])
        self.assertNotIn(KEY, p.stdout + p.stderr + json.dumps(argv))
        self.assertEqual(files_with_key(self.home, self.tmp), [])


class TestWorkerDenied(KeyBase):
    def test_api_key_worker_denied_every_command(self):
        for v, bad in (("CLAUDECODE", "1"), ("BEACON_RUN", "r")):
            for op in ("set", "status", "remove"):
                r = subprocess.run([sys.executable, "-m", "ccbridge", "apikey", op], input=KEY, capture_output=True, text=True,
                                   cwd=str(Path(__file__).resolve().parent.parent), env=dict(os.environ, **{v: bad}))
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertIn("refused", r.stderr)
                self.assertNotIn(KEY, r.stdout + r.stderr)
        self.assertFalse(self.file.exists())

    def test_api_key_worker_denied_bash_and_file_tools(self):
        deny = json.loads(worker_sandbox.worker_settings(api_helper="h"))["permissions"]["deny"]

        def bash(cmd):
            return any(re.fullmatch(".*".join(re.escape(x) for x in m.group(1).split("*")), cmd, re.S)
                       for m in (re.fullmatch(r"Bash\((.*)\)", r) for r in deny) if m)
        for cmd in (apikey.helper(), f"cat '{self.file}'", "cd ~/.ccbridge && cp ccbridge-anthropic-api.cred x",
                    "systemd-creds --user decrypt x -", "/usr/bin/systemd-creds decrypt --user x",
                    "varlinkctl call /run/systemd/io.systemd.Credentials io.systemd.Credentials.Decrypt '{}'"):
            self.assertTrue(bash(cmd), cmd)
        for cmd in ("git status", "systemd-creds --version", "rg -n apikey ccbridge"):
            self.assertFalse(bash(cmd), cmd)
        for tool in ("Read", "Edit"):
            self.assertIn(f"{tool}(/{self.file})", deny)


if __name__ == "__main__":
    unittest.main()
