# -*- coding: utf-8 -*-
"""The way of an API job to the Anthropic API (Linux): a small relay beside its runner, so that the key never comes near the worker.

- `Relay`, in the job's runner (`billing.helper_meta`): it starts the server below before the child and stops it after. The child gets
  the socket's path and a base address in its environment (`Relay.env`), and as `apiKeyHelper` a `cat` of the job's own token.
- the server (`api_relay_server.py`), one process: it makes itself unreadable for other processes of the user, decrypts the key
  (`apikey.read`), writes the token and opens a unix socket, all in a folder of this job, which a box shows read-only. It lives by its
  stdin: the pipe's end, also by a SIGKILL of the runner, ends it with every request under way, the socket and the token.

A request passes only with the token, by POST, to the two paths Claude Code uses, and goes to HOST alone, over TLS with certificate checks
(`http.client`: it knows no proxy variable and follows no redirect). Logins and keys in its headers are dropped, the real key is set; the
answer goes back piece by piece. Nothing of a request, an answer, the key or the token is written anywhere, nor said in an error.

Each answer's usage is priced on its way (`api_relay_bill.Bill`, `jobscan.price`) and told to the runner, whose guard takes the larger of this and its own
measure (`apiday.Guard`). At the job's ceiling the relay answers every new request with 402, which Claude Code does not try again. Requests under way hold the most
they can still cost (`api_relay_server.Meter`): a new one waits until there is room for it beside them, after WAIT_S it gets a 429, which is tried again.

An answer that refuses the account or the key, not one request, is told to the runner as well, by a fixed word for its kind and never by a text
(`api_relay_bill.refusal`, `api_rest`); the client gets it as it is.

Taken from elsewhere: the way of living and dying from `testenv_broker`; the key in a proxy outside the sandbox from Anthropic's "Securely
deploying AI agents", a unix socket as the only way to it from the project deer; from LiteLLM's pass-through, which had to repair it, that
an answer that broke off must be priced, too. ANTHROPIC_UNIX_SOCKET and _CLAUDE_CODE_ASSUME_FIRST_PARTY_BASE_URL are not in Claude Code's documentation (probed with
2.1.358): with a version that drops them the job's requests fail, they never go around the relay with a key."""
import json
import os
import re
import select
import shlex
import shutil
import subprocess
import sys
import threading
import time

from . import apikey, config, testenv

BASE = "http://localhost"               # Claude Code's base address: with the socket no name is looked up, no port is opened
TEST_API = "CCBRIDGE_TEST_API"          # test seam, "<port> <CA file>" of a fake API on 127.0.0.1; only with a fake key reader
NO_KEY = "no key can be read"
START_S = 30                            # until the server says that it stands
END_S = 5
# of the runner's environment: what would steer the server's TLS or write its keys down
STEER = re.compile(r"(SSL_CERT_.*|SSLKEYLOGFILE|OPENSSL_.*|LD_.*|PYTHON.*|.*_PROXY)", re.I)


class Trouble(OSError):
    """The relay did not start; the text is for `billing_why`."""


def sweep():
    """The folders of runners that were killed together with their relay (a job's unit); their tokens open nothing any more."""
    for d in config.home().glob("api-*-*-*"):
        m = re.fullmatch(r"api-([1-9][0-9]*)-([0-9]+)-\w+", d.name)
        if m and testenv.gone(f"{m.group(1)}:{m.group(2)}"):
            shutil.rmtree(str(d), ignore_errors=True)


class Relay:
    """One job's relay. `usd`: what the answers cost so far, by its own count. `good`: the API answered a request with 200. `refused`: (kind,
    sure), the account was refused; not `sure`: only this request may have been, and a later 200 takes it back. `began`, `key`: the time and
    the key's file (`apikey.stamp`) before the key was read."""

    def __init__(self, job):
        self.job, self.p, self.folder, self.usd, self._reader = job, None, None, 0.0, None
        self.good, self.refused, self.began, self.key = False, None, time.time(), apikey.stamp()
        self._told = threading.Event()

    def start(self, ceiling):
        """-> self, once the socket stands. Trouble: it does not, and nothing of it is left."""
        try:
            config.home().mkdir(parents=True, exist_ok=True)
            sweep()
            # right in ccbridge's home, as the broker's: in a box nobody can replace a part of the path
            self.folder = testenv.own_folder("api", config.home())[1]
            if len(os.fsencode(self.sock)) > 107:
                raise Trouble("the path of its socket is too long")
            env = {k: v for k, v in os.environ.items() if not STEER.fullmatch(k)}
            env["PYTHONPATH"] = str(config.repo_root())
            self.p = subprocess.Popen([sys.executable, "-m", "ccbridge.api_relay_server"], cwd="/", env=env, stdin=subprocess.PIPE,
                                      stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True, text=True)
            self._say(json.dumps({"folder": self.folder, "ceiling": ceiling}))
            said = self.p.stdout.readline().strip() if select.select([self.p.stdout], [], [], START_S)[0] else "no answer"
            if said != "ok":
                raise Trouble(said[3:] if said.startswith("no ") else "it ended at once")
        except Exception as e:          # noqa: BLE001 - whatever it was: the job runs on the subscription
            self.stop()
            raise e if isinstance(e, Trouble) else Trouble(type(e).__name__) from e
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()
        return self

    @property
    def sock(self):
        return os.path.join(self.folder, "s")

    def helper(self):
        """Claude Code's `apiKeyHelper`: the token of this job, never the key."""
        return f"cat {shlex.quote(os.path.join(self.folder, 'token'))}"

    def env(self, env):
        """`env` of the child, changed: its Claude Code speaks to this relay, as to the API itself."""
        for k in ("ANTHROPIC_CUSTOM_HEADERS", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY", TEST_API):
            env.pop(k, None)
        env.update(ANTHROPIC_UNIX_SOCKET=self.sock, ANTHROPIC_BASE_URL=BASE, _CLAUDE_CODE_ASSUME_FIRST_PARTY_BASE_URL="1")
        for k in ("NO_PROXY", "no_proxy"):
            env[k] = ",".join(x for x in (env.get(k), "localhost") if x)
        return env

    def _say(self, line):
        self.p.stdin.write(line + "\n")
        self.p.stdin.flush()

    def _read(self):
        for line in self.p.stdout:
            if line.startswith("usd "):
                self.usd = float(line[4:])
            elif line == "told\n":
                self._told.set()
            elif line == "good\n":
                self.good = True
                self.refused = self.refused if self.refused and self.refused[1] else None
            elif line.startswith("refused "):
                _, kind, whom = line.split()
                if not (self.refused and self.refused[1]):      # the first that is sure stays
                    self.refused = kind, whom == "account"
        self._told.set()                # it ended: there is no more to come

    def alive(self):
        return self.p is not None and self.p.poll() is None

    def shut(self):
        """No new request passes from now on; those under way end."""
        try:
            self._say("shut")
        except (OSError, ValueError):
            pass                        # it ended: nothing passes either

    def settle(self):
        """Until all that the server said before now is read: it says a thing before the client has the answer."""
        if self.p:
            self._told.clear()
            try:
                self._say("tell")
            except (OSError, ValueError):
                return self._reader.join(END_S)
            self._told.wait(END_S)

    def stop(self):
        """The end of the relay and of its token; its last count goes into the job's meta (`apiday._known`)."""
        if self.p:
            try:
                self.p.stdin.close()
            except OSError:
                pass
            try:
                self.p.wait(END_S)
            except subprocess.TimeoutExpired:
                self.p.kill()
                self.p.wait()
            if self._reader:
                self._reader.join(END_S)
            self.p.stdout.close()
            self.p = None
            try:
                if self.usd > (self.job.meta.get("api_live_usd") or 0.0):
                    self.job.update(api_live_usd=round(self.usd, 6))
            except Exception as e:      # noqa: BLE001 - never costs the job its end
                print(f"the relay's last count of {self.job.id} not kept: {type(e).__name__}")      # runner.log
        if self.folder:
            shutil.rmtree(self.folder, ignore_errors=True)
