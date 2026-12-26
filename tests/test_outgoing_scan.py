# -*- coding: utf-8 -*-
"""deploy/scan/outgoing.py: what `git push` would send, scanned. Throwaway repositories with a local bare remote; every
secret and private value is made up and put together at run time, so this file is clean. No network: a fake program stands
in for Betterleaks, and the tests of the real one skip where it is not installed."""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import pwd
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("outgoing_scan", os.path.join(ROOT, "deploy", "scan", "outgoing.py"))
scan = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scan)


def j(*parts):
    return "".join(parts)


TOKEN = j("ghp_", "Zb3dE5fG7hI9jK1mN3", "pQ5rS7tU9vW1xY3zQ7")
TOKEN2 = j("ghp_", "Rk8sW2qLx6Vt0nBy4H", "cJ9mD1fPz5Ga7eUo3T")
HOME = j("/ho", "me/", "zebulon")
TAILNET = j("printer.", "tail", "0a1b2c", ".ts", ".net")
ADDRESS = j("192.", "168.", "77.", "13")
CGNAT = j("100.", "99.", "3.", "4")
NAME = j("Zebu", "lon Quagga")
HOST = j("quagga", "box")
TOPIC = j("ntfy", ".sh/", "my-made-up-topic")

FAKE = r'''#!%(python)s
import hashlib, json, os, re, sys
text = sys.stdin.buffer.read().decode("utf-8", "replace")
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "seen.json"), "w") as f:
    json.dump({"argv": sys.argv[1:], "env": dict(os.environ), "text": text}, f)
MODE = "%(mode)s"
if MODE == "fails":
    sys.exit(1)
if MODE == "garbage":
    print("ok"); sys.exit(0)
lines = text.split("\n")
if MODE == "short":
    lines = lines[:-3]
found = [{"rule_id": "github-pat", "match": {"fingerprint": hashlib.sha256(m.group(0).encode()).hexdigest()},
          "location": {"start_line": n, "end_line": n}}
         for n, line in enumerate(lines, 1) for m in re.finditer("ghp_[A-Za-z0-9]{36}", line)]
# an AWS pair as Betterleaks 2.0.3 reports it: the finding is the key id, the secret key is a component
for n, line in enumerate(lines, 1):
    for m in re.finditer("id=(AKIA[A-Z0-9]{16}) key=([A-Za-z0-9/+]{40})", line):
        one, two = (hashlib.sha256(g.encode()).hexdigest() for g in m.groups())
        place = {"start_line": n, "end_line": n}
        found.append({"rule_id": "aws-access-token", "match": {"fingerprint": one}, "location": place, "component_sets": [
            {"components": [{"rule_id": "aws-secret-access-key", "match": {"fingerprint": two}, "location": place}]}]})
print(json.dumps({"findings": found, "scan": {"state": "partial" if MODE == "partial" else "complete"}}))
sys.exit(77 if found else 0)
'''


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.tools = os.path.join(self.tmp, "tools")
        self.repo = os.path.join(self.tmp, "work")
        keep = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "OUTGOING_", "BETTERLEAKS_"))}
        keep.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull, GIT_AUTHOR_NAME="A", GIT_COMMITTER_NAME="A",
                    GIT_AUTHOR_EMAIL="a@example.com", GIT_COMMITTER_EMAIL="a@example.com")
        for patch in (mock.patch.dict(os.environ, keep, clear=True), mock.patch.object(socket, "gethostname", lambda: HOST)):
            patch.start()
            self.addCleanup(patch.stop)

    def git(self, *args, cwd=None, ok=(0,)):
        done = subprocess.run(["git", *args], cwd=cwd or self.repo, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.assertIn(done.returncode, ok, done.stdout)
        return done.stdout.decode().strip()

    def make_repo(self):
        self.remote = os.path.join(self.tmp, "remote.git")
        self.git("init", "-q", "--bare", "-b", "main", self.remote, cwd=self.tmp)
        self.git("init", "-q", "-b", "main", self.repo, cwd=self.tmp)
        self.git("remote", "add", "origin", self.remote)
        self.commit({"base.txt": "one\ntwo\nthree\n"}, "base")
        self.git("push", "-q", "-u", "origin", "main")

    def write(self, files):
        for path, text in files.items():
            full = os.path.join(self.repo, path)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "wb") as f:
                f.write(text if isinstance(text, bytes) else text.encode())

    def commit(self, files, message="change"):
        self.write(files)
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")[:10]

    def pin(self, program_sha, archive_sha="0" * 64):
        path = os.path.join(self.tmp, "pin.json")
        with open(path, "w") as f:
            json.dump({"version": "9", "url": "https://invalid.invalid/{platform}",
                       "platforms": {scan.platform_key(): {"archive_sha256": archive_sha, "program_sha256": program_sha}}}, f)
        patch = mock.patch.object(scan, "PIN_FILE", path)
        patch.start()
        self.addCleanup(patch.stop)

    def fake(self, mode="works"):
        folder = os.path.join(self.tools, "betterleaks-9")
        os.makedirs(folder, exist_ok=True)
        program = os.path.join(folder, "betterleaks")
        body = (FAKE % {"python": sys.executable, "mode": mode}).encode()
        with open(program, "wb") as f:
            f.write(body)
        os.chmod(program, 0o755)
        self.pin(hashlib.sha256(body).hexdigest())
        return program

    def seen(self):
        with open(os.path.join(self.tools, "betterleaks-9", "seen.json")) as f:
            return json.load(f)

    def main(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = scan.main([*args, "--tools", self.tools])
        text = out.getvalue()
        for value in (TOKEN, TOKEN2, HOME, TAILNET, ADDRESS, CGNAT, NAME, HOST, TOPIC):
            self.assertNotIn(value, text)
        return code, text

    def scan(self, code, *args):
        got, text = self.main(self.repo, *args)
        self.assertEqual(got, code, text)
        self.assertIn("result: " + ("clean", "FINDINGS", "NOT SCANNED")[code], text)
        return text


class TestFinds(Base):
    def setUp(self):
        super().setUp()
        self.fake()
        self.make_repo()

    def test_clean_and_nothing_to_send(self):
        self.assertIn("nothing to send", self.scan(0))
        self.commit({"a.txt": "fine\n"})
        self.assertIn("ahead 1", self.scan(0))

    def test_added_lines(self):
        c = self.commit({"a.txt": "x\nkey %s\n" % TOKEN, "b.txt": "\n".join(("", HOME, TAILNET, ADDRESS, CGNAT, HOST, TOPIC))})
        text = self.scan(1)
        for rule, place in (("github-pat", "a.txt:2"), ("home-folder", "b.txt:2"), ("tailnet-name", "b.txt:3"),
                            ("private-address", "b.txt:4"), ("private-address", "b.txt:5"), ("host-name", "b.txt:6"),
                            ("ntfy-topic", "b.txt:7")):
            self.assertIn("%s  %s %s  [" % (rule, c, place), text)
        self.assertIn("secrets: 2", text)
        self.assertIn("private data: 5", text)

    def test_only_what_is_outgoing(self):
        """A line that is on the remote already, or only taken away, is not a finding; one added and removed again is."""
        self.commit({"a.txt": TOKEN + "\n"})
        self.git("push", "-q")
        self.commit({"a.txt": "gone\n"})
        self.scan(0)
        self.commit({"b.txt": TOKEN2 + "\n"})
        self.commit({"b.txt": "gone\n"})
        self.assertIn("b.txt:1", self.scan(1))

    def test_commit_message_and_header(self):
        self.commit({}, "Subject\n\nran in %s with %s" % (HOME, TOKEN))
        text = self.scan(1)
        self.assertIn("commit message:3", text)
        self.assertIn("secrets: 1", text)
        self.assertIn("private data: 1", text)
        self.git("push", "-q")
        with mock.patch.dict(os.environ, GIT_COMMITTER_EMAIL="me@" + HOST):
            self.commit({}, "plain")
        self.assertIn("commit header", self.scan(1))

    def test_subject_with_a_value_is_withheld(self):
        self.commit({}, "use " + TOKEN)
        self.assertIn("(subject withheld)", self.scan(1))

    def test_line_that_only_a_merge_has(self):
        self.git("checkout", "-q", "-b", "side")
        self.commit({"side.txt": "s\n"})
        self.git("checkout", "-q", "main")
        self.commit({"main.txt": "m\n"})
        self.git("merge", "-q", "--no-commit", "--no-ff", "side")
        c = self.commit({"evil.txt": "%s\n%s\n" % (TOKEN, ADDRESS)}, "merge")
        self.assertEqual(len(self.git("show", "-s", "--format=%p", "HEAD").split()), 2)
        text = self.scan(1)
        self.assertIn("github-pat  %s evil.txt:1" % c, text)
        self.assertIn("private-address  %s evil.txt:2" % c, text)

    def test_resolved_conflict(self):
        self.git("checkout", "-q", "-b", "side")
        self.commit({"base.txt": "one\nside\nthree\n"})
        self.git("checkout", "-q", "main")
        self.commit({"base.txt": "one\nmain\nthree\n"})
        self.git("merge", "-q", "side", ok=(1,))
        self.commit({"base.txt": "one\nmain\nside %s\nthree\n" % TOKEN}, "merge")
        self.assertIn("base.txt:3", self.scan(1))

    def test_merge_is_also_compared_with_the_fork(self):
        """--cc leaves out what a merge took whole from one side: the second look must not depend on the first."""
        self.git("checkout", "-q", "-b", "side")
        self.commit({"side.txt": TOKEN + "\n"})
        self.git("checkout", "-q", "main")
        self.commit({"main.txt": "m\n"})
        self.git("merge", "-q", "--no-edit", "side")
        real = scan.Outgoing.diffs
        with mock.patch.object(scan.Outgoing, "diffs",
                               lambda s, wanted, *o: b"" if "--cc" in o else real(s, wanted, *o)):
            self.assertRegex(self.scan(1), r"github-pat  merge \w{10} side.txt:1")

    def test_merge_that_takes_a_binary_file_away(self):
        self.commit({"icon.png": b"\x89PNG\0\1"})
        self.git("push", "-q")
        self.git("checkout", "-q", "-b", "side")
        self.commit({"side.txt": "s\n"})
        self.git("checkout", "-q", "main")
        self.commit({"main.txt": "m\n"})
        self.git("merge", "-q", "--no-commit", "--no-ff", "side")
        self.git("rm", "-q", "icon.png")
        self.commit({}, "merge")
        self.scan(0)
        self.git("push", "-q")
        self.git("checkout", "-q", "side")
        self.commit({"both.bin": b"\0side\n"})
        self.git("checkout", "-q", "main")
        self.commit({"both.bin": b"\0main\n"})
        self.git("merge", "-q", "side", ok=(1,))
        self.commit({"both.bin": b"\0" + TOKEN.encode() + b"\n"}, "merge")
        self.assertIn("both.bin:1", self.scan(1))

    def test_merge_of_an_unrelated_history(self):
        self.git("checkout", "-q", "--orphan", "other")
        self.commit({"other.txt": TOKEN + "\n"})
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-edit", "--allow-unrelated-histories", "other")
        self.assertIn("other.txt:1", self.scan(1))

    def test_content_that_a_diff_hides_or_that_looks_like_one(self):
        self.commit({".gitattributes": "hidden.txt -diff\n", "hidden.txt": TOKEN + "\n",
                     "binary.dat": b"\0\1\2\n\0" + TOKEN2.encode() + b"\0\n",
                     "wide.txt": ("a\n" + ADDRESS + "\n").encode("utf-16"),
                     "patch.txt": "++ b/x\n@@ -1 +1 @@\ndiff --git a/q b/q\n-- \n%s\n" % CGNAT})
        text = self.scan(1)
        for place in ("hidden.txt:1", "binary.dat:2", "wide.txt:2", "patch.txt:5"):
            self.assertIn(place, text)

    def test_odd_paths(self):
        for k, path in enumerate(('with space.txt', 'quo"te.txt', "t\u00e4b\there.txt", "a b/a b.txt")):
            self.commit({path: "x\nk%d %s\n" % (k, TOKEN)})
        text = self.scan(1)
        for shown in ('with space.txt:2', 'quo"te.txt:2', "t\u00e4b\\x09here.txt:2", "a b/a b.txt:2"):
            self.assertIn(shown, text)

    def test_file_names(self):
        self.commit({n: "x\n" for n in (".env", "conf/server.pem", "x.sqlite", "id_ed25519", "secrets.yaml", "test_secret.py",
                                        "environment.md", "keys.py")})
        text = self.scan(1)
        self.assertIn("files that should not be sent: 5", text)
        self.git("push", "-q")
        self.git("mv", "keys.py", "own.key")
        self.commit({HOST + ".txt": "x\nkey %s\n" % TOKEN})
        text = self.scan(1)
        self.assertIn("key-database-or-env-file", text)
        self.assertIn("(name withheld):2", text)

    def test_what_is_not_private(self):
        self.commit({"a.txt": "/home/user/x /Users/you https://example.com/a/home/page 10.0.0.0/8 %s v1.10.2.3.4 10.1.2 "
                              "your-tailnet.ts.net 172.32.0.1 8.8.8.8\n" % j("192.168", ".0.0/16")})
        self.scan(0)

    def test_names_file(self):
        names = os.path.join(self.tmp, "names")
        with open(names, "w") as f:
            f.write("# mine\n%s\nre: zq[0-9]{3}\n" % NAME)
        self.commit({"a.txt": "by %s\nroom ZQ123\nzq12\n" % NAME.upper()})
        self.assertIn("no names file", self.scan(0))
        text = self.scan(1, "--names", names)
        self.assertIn("private-name-2", text)
        self.assertIn("private-name-3", text)
        self.assertNotIn(NAME.upper(), text)
        with mock.patch.dict(os.environ, {scan.NAMES_ENV: names}):
            self.scan(1)

    def test_allow_list(self):
        self.commit({"a.txt": ADDRESS + "\n"})
        fingerprint = self.scan(1).rsplit("[", 1)[1].split("]")[0]
        allow = os.path.join(self.tmp, "allow")
        with open(allow, "w") as f:
            f.write("# known\n%s a made-up address\n" % fingerprint)
        self.assertIn("on the allow list: 1", self.scan(0, "--allow", allow))
        self.commit({"b.txt": ADDRESS + "\n"})          # the same value in another file is another finding
        self.assertIn("b.txt:1", self.scan(1, "--allow", allow))
        with open(allow, "w") as f:
            f.write(fingerprint + "\n")
        code, text = self.main(self.repo, "--allow", allow)
        self.assertEqual(code, 2, text)


class TestCannotScan(Base):
    def setUp(self):
        super().setUp()
        self.fake()
        self.make_repo()
        self.commit({"a.txt": "fine\n"})

    def test_program_missing_or_changed(self):
        program = self.fake()
        with open(program, "ab") as f:
            f.write(b"\n")
        self.assertIn("WRONG CHECKSUM", self.scan(2))
        os.unlink(program)
        self.assertIn("not installed", self.scan(2))

    def test_program_that_did_not_read_everything(self):
        for mode in ("fails", "garbage", "short", "partial"):
            with self.subTest(mode):
                self.fake(mode)
                self.scan(2)

    def test_no_upstream_no_branch_no_repository(self):
        self.git("checkout", "-q", "-b", "alone")
        self.assertIn("no upstream", self.scan(2))
        self.git("branch", "-q", "--set-upstream-to=main")
        self.assertIn("local branch", self.scan(2))
        self.git("checkout", "-q", "--detach")
        self.assertIn("no branch", self.scan(2))
        for folder in (self.tools, os.path.join(self.tmp, "missing")):
            code, text = self.main(folder)
            self.assertEqual(code, 2, text)

    def test_fetch_failed(self):
        os.rename(self.remote, self.remote + ".away")
        self.assertIn("fetch failed", self.scan(2))

    def test_push_goes_elsewhere(self):
        self.git("config", "remote.pushDefault", "fork")
        self.assertIn("another remote", self.scan(2))

    def test_names_or_allow_file_unreadable(self):
        for option in ("--names", "--allow"):
            code, text = self.main(self.repo, option, os.path.join(self.tmp, "missing"))
            self.assertEqual(code, 2, text)

    def test_large_file_storage(self):
        self.commit({"big.bin": "version https://git-lfs.github.com/spec/v1\noid sha256:0\nsize 1\n"})
        self.assertIn("NOT SCANNED", self.scan(2))

    def test_one_of_two_repositories(self):
        code, text = self.main(self.tools, self.repo)
        self.assertEqual(code, 2)
        self.assertIn("result: clean", text)

    def test_a_crash_is_not_findings(self):
        with mock.patch.object(scan, "all_findings", side_effect=ValueError(TOKEN)):
            code, text = self.main(self.repo)
        self.assertEqual(code, 2, text)


class TestProgram(Base):
    def test_check_against_services_is_off_whatever_the_environment_says(self):
        self.fake()
        self.make_repo()
        self.commit({"a.txt": "fine\n"})
        with mock.patch.dict(os.environ, BETTERLEAKS_VALIDATE="true", BETTERLEAKS_ANALYZE="true", BETTERLEAKS_CONFIG="/x"):
            self.scan(0)
        seen = self.seen()
        self.assertIn("--validate=false", seen["argv"])
        self.assertIn("--analyze=false", seen["argv"])
        self.assertIn("--redact=100", seen["argv"])
        self.assertEqual([k for k in seen["env"] if "BETTERLEAKS" in k.upper() or "PROXY" in k.upper()], [])
        self.assertIn("fine", seen["text"])

    def archive(self, body):
        path = os.path.join(self.tmp, "a.tgz")
        with tarfile.open(path, "w:gz") as tar:
            info = tarfile.TarInfo("betterleaks")
            info.size = len(body)
            tar.addfile(info, io.BytesIO(body))
        with open(path, "rb") as f:
            return path, hashlib.sha256(f.read()).hexdigest()

    def test_install(self):
        body = b"#!/bin/sh\n"
        path, digest = self.archive(body)
        inner = hashlib.sha256(body).hexdigest()
        target = os.path.join(self.tools, "betterleaks-9", "betterleaks")
        for program_sha, archive_sha in ((inner, "0" * 64), ("0" * 64, digest)):
            self.pin(program_sha, archive_sha)
            code, text = self.main("--install", "--from", path)
            self.assertEqual(code, 2)
            self.assertIn("WRONG CHECKSUM", text)
            self.assertFalse(os.path.exists(target))
        self.pin(inner, digest)
        code, text = self.main("--install", "--from", path)
        self.assertEqual(code, 0, text)
        self.assertEqual(os.listdir(os.path.dirname(target)), ["betterleaks"])
        self.assertTrue(os.access(target, os.X_OK))

    def test_the_pin(self):
        pin = scan.load_pin()
        self.assertIn("/v%s/" % pin["version"], pin["url"])
        self.assertNotIn("latest", pin["url"])
        for entry in pin["platforms"].values():
            for digest in entry.values():
                self.assertRegex(digest, r"\A[0-9a-f]{64}\Z")


# ---- the nine findings of the first review: functions, so that each can be named alone

@contextlib.contextmanager
def repository():
    """A `Base` with the fake program and a repository, outside a class."""
    t = Base()
    try:
        t.setUp()
        t.fake()
        t.make_repo()
        yield t
    finally:
        t.doCleanups()


def test_push_settings_that_send_more():
    with repository() as t:
        t.commit({"a.txt": "fine\n"})
        other = os.path.join(t.tmp, "other.git")
        for name, value in (("remote.origin.pushurl", other), ("remote.origin.push", "refs/heads/*:refs/heads/*"),
                            ("remote.origin.mirror", "true"), ("url.%s.pushInsteadOf" % other, t.remote),
                            ("push.default", "matching"), ("push.followTags", "true"), ("submodule.recurse", "true"),
                            ("push.recurseSubmodules", "on-demand"), ("push.recurseSubmodules", "only")):
            t.git("config", name, value)
            text = t.scan(2)
            t.assertIn("the git setting", text, name)
            t.assertNotIn(other, text)
            t.git("config", "--unset", name)
        t.git("remote", "set-url", "--add", "origin", other)        # a push goes to both, a fetch asks the first
        t.assertIn("second address", t.scan(2))
        t.git("remote", "set-url", "--delete", "origin", other)
        for name, value in (("push.default", "simple"), ("push.recurseSubmodules", "check"), ("push.followTags", "no")):
            t.git("config", name, value)
        t.scan(0)


def test_upstream_deleted_at_the_remote():
    with repository() as t:
        t.git("checkout", "-q", "-b", "feature")
        t.commit({"s.txt": TOKEN + "\n"})
        t.git("push", "-q", "-u", "origin", "feature")
        t.scan(0)
        t.git("update-ref", "-d", "refs/heads/feature", cwd=t.remote)
        t.git("update-ref", "refs/heads/x/refs/heads/feature", "main", cwd=t.remote)
        t.assertIn("not at the remote", t.scan(2))      # ls-remote also answers with names that only end the same


def test_changed_large_file_storage():
    pointer = "version https://git-lfs.github.com/spec/v1\n%soid sha256:%s\nsize %d\n"
    with repository() as t:
        t.commit({"big.bin": pointer % ("", "a" * 64, 1),
                  "ext.bin": pointer % ("ext-0-x sha256:%s\n" % ("c" * 64), "a" * 64, 1)})
        t.scan(2)
        for path, extra, digest, size in (("big.bin", "", "b", 1), ("big.bin", "", "b", 2),
                                          ("ext.bin", "ext-0-x sha256:%s\n" % ("c" * 64), "b", 1)):
            t.git("push", "-q")
            t.commit({path: pointer % (extra, digest * 64, size)})
            t.assertIn(path + " is kept in Git LFS", t.scan(2))
        t.git("push", "-q")
        t.commit({"about.md": "A pointer:\n\n" + pointer % ("", "d" * 64, 1)})         # a text about pointers is not one
        t.scan(0)


def test_value_in_two_subjects_and_names_is_withheld():
    """`main` of the base class looks for every value in the output."""
    with repository() as t:
        t.commit({"a.txt": "1"}, "first\n\nbody " + TOKEN)
        t.commit({"a.txt": "2"}, "second " + TOKEN)
        t.commit({"a.txt": "3"}, "x" * 90 + " third " + TOKEN)           # cut at 100 characters: no part of it either
        t.commit({"a/%s.pem" % TOKEN: "1"})
        t.commit({"b/%s.pem" % TOKEN: "2", "b/ok.pem": "3"})
        text = t.scan(1)
        t.assertNotIn(TOKEN[:8], text)
        t.assertEqual(text.count("(subject withheld)"), 2)
        t.assertIn("(name withheld)", text)
        t.assertIn("b/ok.pem", text)


def test_value_that_only_its_context_betrays_is_withheld():
    """Betterleaks finds a password by the words around it: alone in a subject it is no finding, but the same value. The
    report has only its hash and place."""
    secret = j("hV7xq2Lm", "9TzR4wPc")
    line = "\u00e4 password = '%s';" % secret
    start = len("\u00e4 ".encode()) + 1
    match = {"full": "password = 'REDACTED'", "fingerprint": hashlib.sha256(secret.encode()).hexdigest()}
    place = {"start_line": 2, "end_line": 2, "start_column": start, "end_column": len(line.encode()) - 1}
    lines = [b"x", line.encode()]
    t = unittest.TestCase()
    t.assertEqual(scan.matched_values(match, place, lines), [secret.encode()])
    t.assertIn(secret.encode(), b" ".join(scan.matched_values(dict(match, fingerprint="0"), place, lines)))
    withheld = scan.Withheld()
    withheld.add([secret.encode()])
    t.assertEqual(withheld.show("set " + secret, "subject"), "(subject withheld)")


def test_value_between_nul_bytes():
    with repository() as t:
        t.commit({"environ.bin": b"SHELL=/bin/sh\0PWD\0" + HOME.encode() + b"/x\0",
                  "wide.txt": ("a\n" + ADDRESS + "\n").encode("utf-16")})
        text = t.scan(1)
        t.assertIn("environ.bin:1", text)
        t.assertIn("wide.txt:2", text)


def test_home_folder_glued_or_escaped():
    t = unittest.TestCase()
    windows = j("C:\\Us", "ers\\zebulon")

    def found(line, login=""):
        with mock.patch.object(scan.getpass, "getuser", lambda: login):
            return [v for _, rule, v in scan.private_finds(line, *scan.this_machine()) if rule == "home-folder"]
    for line in ("cc -I%s/include", "ld -L%s/lib", "cc -isystem%s/i", "failed\\n%s/x", "a\\t%s", "x %s"):
        for home in (HOME, HOME.replace("/", "\\/"), HOME.replace("/", "\\\\/"), HOME.replace("/home", "/Users")):
            t.assertEqual(found(line % home), [home], line)
    for line in ("/var" + HOME, "/mnt/c" + HOME.replace("/home", "/Users")):
        t.assertEqual(len(found(line)), 1, line)
    for home in (windows, windows.replace("\\", "\\\\"), windows.replace("\\", "/"), "at\\n" + windows):
        t.assertEqual(len(found(home)), 1, home)
    t.assertEqual(found("https://example.com/a%s" % HOME), [])
    t.assertEqual(len(found("https://example.com/a%s/x" % HOME, "zebulon")), 1)      # the own one, whatever is before it
    with repository() as r:
        r.commit({"a.txt": "cc -I%s/include\n" % HOME})
        r.scan(1)


def test_branch_name():
    with repository() as t:
        t.git("checkout", "-q", "-b", "fix-%s-login" % HOST, "--track", "origin/main")
        t.git("config", "push.default", "current")
        for _ in range(2):              # also without any commit: the push makes the branch
            text = t.scan(1)
            t.assertIn("host-name  this branch branch name  [", text)
            t.assertIn("(name withheld) -> origin/main", text)
            t.commit({"a.txt": "fine\n"})
        t.git("push", "-q", "-u", "origin", "HEAD")
        t.scan(0)                       # it is there already


def test_shared_tools_folder_is_refused():
    with repository() as t:
        t.commit({"a.txt": "fine\n"})
        program = os.path.join(t.tools, "betterleaks-9", "betterleaks")
        for path in (t.tools, os.path.dirname(program), program):
            for own_group, mode in ((True, 0o777), (False, 0o775)):
                os.chmod(path, mode)
                with mock.patch.object(scan, "own_group", lambda gid: own_group):
                    t.assertIn("written by others", t.scan(2))
                os.chmod(path, 0o755)
        t.scan(0)
        real = scan.Outgoing

        def swapped(*args):             # changed while git works: compared again right before the run
            with open(program, "ab") as f:
                f.write(b"\n")
            return real(*args)
        with mock.patch.object(scan, "Outgoing", swapped):
            t.assertIn("WRONG CHECKSUM", t.scan(2))
        shutil.rmtree(t.tools)
        with open(scan.PIN_FILE) as f:
            pin = json.load(f)
        body = b"#!/bin/sh\n"
        path, digest = TestProgram.archive(t, body)
        pin["platforms"][scan.platform_key()] = {"archive_sha256": digest, "program_sha256": hashlib.sha256(body).hexdigest()}
        with open(scan.PIN_FILE, "w") as f:
            json.dump(pin, f)
        code, text = t.main("--install", "--from", path)
        t.assertEqual(code, 0, text)
        for folder in (t.tools, os.path.dirname(program)):
            t.assertEqual(os.stat(folder).st_mode & 0o077, 0)


def test_allowed_key_id_does_not_hide_another_secret_key():
    pair = j("id=", "AKIA", "Z3MQ7RTVXW2YK5NP") + " key=%s\n"
    one, two = j("kT9vQ2mXz7Lr4Wc8Np3B", "s6Jd1Hy5Gf0Ua+eRi/Ob"), j("Vn5cE8yPq1Zs7Mk3Xw9D", "t4Gh2Lj6Rb0Fu/aKo+Iv")
    with repository() as t:
        t.commit({"c.ini": pair % one}, "with " + one)
        text = t.scan(1)
        t.assertNotIn(one, text)
        allow = os.path.join(t.tmp, "allow")
        with open(allow, "w") as f:
            f.write(text.rsplit("[", 1)[1].split("]")[0] + " an example\n")
        t.scan(0, "--allow", allow)
        t.commit({"c.ini": pair % two})
        t.assertIn("aws-access-token", t.scan(1, "--allow", allow))


def test_utf16_strings_after_one_another():
    """Programs and databases hold UTF-16 strings that end in a NUL letter: one after another they stay apart."""
    for order in ("utf-16-le", "utf-16-be"):
        with repository() as t:
            t.commit({"table.bin": ("name\0" + HOME + "/x\0next\0").encode(order)})
            t.assertIn("home-folder", t.scan(1))
    with repository() as t:                 # three NULs between letters are no end of a string
        t.commit({"wide.txt": ("x " + ADDRESS + "\n").encode("utf-32-le")})
        t.assertIn("private-address", t.scan(1))


def test_value_found_in_a_later_repository_is_withheld():
    """One output for all repositories: what the last one gives away is withheld in the first one's lines."""
    with repository() as t:
        first = t.repo
        value = j("quiet", "-heron-", "4821")
        t.commit({"notes/%s.txt" % value: ADDRESS + "\n"}, "set " + value)
        t.repo = os.path.join(t.tmp, "second")
        t.git("clone", "-q", t.remote, t.repo, cwd=t.tmp)
        t.commit({"a.txt": "key: " + value + "\n"})
        names = os.path.join(t.tmp, "names")
        with open(names, "w") as f:         # found by the word before it, which the first repository does not have
            f.write("re:(?<=key: )quiet-[a-z]+-[0-9]+\n")
        for order in ((first, t.repo), (t.repo, first)):
            code, text = t.main(*order, "--names", names)
            t.assertEqual(code, 1, text)
            t.assertNotIn(value, text)
            t.assertIn("(subject withheld)", text)
            t.assertIn("(name withheld):1", text)
            t.assertLess(text.index("== " + os.path.basename(order[0])), text.index("== " + os.path.basename(order[1])))


def test_escaped_address_is_not_a_home_folder():
    t = unittest.TestCase()

    def found(line):
        return [v for _, rule, v in scan.private_finds(line, "", []) if rule == "home-folder"]
    for line in ("https://example.com%s", "..%s", "see a%s/x"):
        for slash in ("/", "\\/", "\\\\/", "\\" * 15 + "/"):
            t.assertEqual(found(line.replace("/", slash) % HOME.replace("/", slash)), [], line)
    for slash in ("/", "\\/", "\\\\/", "\\" * 15 + "/"):          # JSON within JSON doubles them each time
        for before in ("", '"', "file:", "a\\n"):
            t.assertEqual(len(found(before + HOME.replace("/", slash))), 1, before + slash)


def test_home_folder_after_an_escaped_character():
    t = unittest.TestCase()
    escapes = ("\\n", "\\b", "\\s", "\\0", "\\033", "\\x27", "\\u003E", "\\u003e", "\\\\u0022")

    def found(line, wanted):
        return [v for _, rule, v in scan.private_finds(line, "", [("private-name-1", scan.word(HOST))]) if rule == wanted]
    for escape in escapes:
        for home in (HOME, HOME.replace("/", "\\/"), HOME.replace("/home", "/Users"), "-I" + HOME):
            t.assertEqual(len(found("a" + escape + home, "home-folder")), 1, escape + home)
        t.assertEqual(len(found("a" + escape + j("C:\\Us", "ers\\zebulon"), "home-folder")), 1, escape)
        # the other patterns look at the character before them too
        t.assertEqual(found("a" + escape + ADDRESS, "private-address"), [ADDRESS], escape)
        t.assertEqual(found("a" + escape + HOST, "private-name-1"), [HOST], escape)
        t.assertEqual(len(found("a" + escape + j("tail12", "ab34.ts.net"), "tailnet-name")), 1, escape)
    for line in ("web\\/fab%s", "web\\/u003E%s", "web\\/x27%s", "web\\/2033%s"):       # a folder's name, no escape
        t.assertEqual(found(line % HOME.replace("/", "\\/"), "home-folder"), [], line)
    with repository() as r:
        r.commit({"a.json": '{"a": "\\u003E%s\\/x"}\n' % HOME.replace("/", "\\/")})
        r.scan(1)


def load_tests(loader, tests, pattern):
    """`python3 -m unittest` knows no functions."""
    tests.addTests(unittest.FunctionTestCase(f) for name, f in sorted(globals().items()) if name.startswith("test_"))
    return tests


def real_tools():
    """The tools folder with the pinned program, or None. The suite gives tests a HOME of its own: ask the user database."""
    own = os.path.join(pwd.getpwuid(os.getuid()).pw_dir, ".local", "share", "outgoing-scan")
    for folder in (os.environ.get(scan.TOOLS_ENV), own):
        try:
            if folder and scan.checked_program(folder):
                return folder
        except scan.CannotScan:
            pass
    return None


REAL = real_tools()


@unittest.skipUnless(REAL, "the pinned Betterleaks is not installed: python3 deploy/scan/outgoing.py --install")
class TestRealProgram(Base):
    def setUp(self):
        super().setUp()
        self.tools = REAL

    def test_finds_made_up_secrets(self):
        self.make_repo()
        key = j("-----BEGIN RSA ", "PRIVATE KEY-----\n") + "MIIEpAIBAAKCAQEA7Zq1x9vB3nK5mT8wR2yL6cF4hJ0dG\n" * 6 \
            + j("-----END RSA ", "PRIVATE KEY-----\n")
        c = self.commit({"a.txt": "k = %s  # %s\n" % (TOKEN, j("betterleaks", ":allow")), "package-lock.json": TOKEN2 + "\n",
                         "own.txt": "x\n" + key}, "Subject\n\nwith " + TOKEN)
        text = self.scan(1)
        for want in ("github-pat  %s a.txt:1" % c, "github-pat  %s package-lock.json:1" % c, "commit message:3",
                     "private-key  %s own.txt:2" % c):
            self.assertIn(want, text)

    def connections(self, *more):
        """How often the program tries to reach a service for a made-up token: its proxy is a port of this test, which
        hangs up. Nothing leaves the machine even in the control run."""
        server = socket.create_server(("127.0.0.1", 0))
        calls = []

        def answer():
            while True:
                try:
                    conn = server.accept()[0]
                except OSError:
                    return
                calls.append(1)
                conn.close()
        thread = threading.Thread(target=answer, daemon=True)
        thread.start()
        proxy = "http://127.0.0.1:%d" % server.getsockname()[1]
        env = dict(scan.scan_environment(), HTTPS_PROXY=proxy, HTTP_PROXY=proxy)
        done = subprocess.run(scan.scan_command(scan.checked_program(REAL)) + list(more), input=TOKEN.encode(), env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=300)
        server.shutdown(socket.SHUT_RDWR)
        server.close()
        thread.join()
        self.assertEqual(done.returncode, scan.LEAKS_EXIT)
        return len(calls)

    def test_no_found_value_leaves(self):
        self.assertEqual(self.connections(), 0)
        self.assertGreater(self.connections("--validate=true"), 0)      # the port does see it when the check is on


if __name__ == "__main__":
    unittest.main()
