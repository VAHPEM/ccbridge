"""deploy/products/sealed.py: secrets lie encrypted beside the code, and open text is only in memory. sops, age-keygen, curl and the
editor are stand-ins; `Real` runs the same with the real sops and age when they are there. Keys are made in a temporary home only."""
import hashlib
import io
import json
import os
import pty
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path

PLACE = Path(__file__).resolve().parent.parent / "deploy" / "products"
sys.path.insert(0, str(PLACE))
try:
    import sealed
finally:
    sys.path.remove(str(PLACE))

VALUE = "hunter2-never-shown"
ENC = "ENC[AES256_GCM,data:%s,iv:" + "A" * 43 + "=,tag:" + "B" * 22 + "==,type:str]"
ABOUT = """sops:
    age:
        - enc: |
            -----BEGIN AGE ENCRYPTED FILE-----
            QUJD
            -----END AGE ENCRYPTED FILE-----
          recipient: age1%s
    encrypted_regex: ^(data|stringData)$
    lastmodified: "2026-12-27T01:00:00Z"
    mac: %s
    version: 3.13.3
""" % ("q" * 58, ENC % "bWFj")
HEAD = "apiVersion: v1\nkind: Secret\nmetadata:\n    name: keys\n    namespace: shop\ntype: Opaque\n"
GOOD = HEAD + "stringData:\n    TOKEN: " + ENC % "c2VhbGVk" + "\n" + ABOUT
FAKE_SOPS = '''
import base64, hashlib, json, os, re, shlex, subprocess, sys
sys.path[:] = [one for one in sys.path if one]
words = sys.argv[1:]
open(os.path.join(LOG, "argv"), "a").write(json.dumps(words) + "\\n")
def seal(value):
    return ENC % base64.b64encode(hashlib.sha256(value.encode()).digest()).decode()
def shut(text):
    return re.sub(r'(?m)^(    "?[A-Z_a-z0-9.]+"?): (?!ENC)(.*)$', lambda one: one.group(1).replace('"', "") + ": " + seal(one.group(2)), text)
if "encrypt" in words:
    head, body = sys.stdin.read().split("stringData:\\n")
    sys.stdout.write(head + "stringData:\\n" + shut(body) + ABOUT)
elif words[0] == "set":
    text, key, value = open(words[2]).read(), json.loads("[" + words[3].replace("][", ",").strip("[]") + "]")[1], json.loads(sys.stdin.read())
    if os.path.exists(os.path.join(LOG, "no-key")):
        sys.stderr.write("cannot open, was " + value); sys.exit(128)
    text = re.sub(r"(?m)^    %s: .*\\n" % re.escape(key), "", text, count=1)
    open(words[2], "w").write(text.replace("sops:\\n", "    %s: %s\\nsops:\\n" % (key, seal(value)), 1))
elif words[0] == "edit":
    if os.path.exists(os.path.join(LOG, "no-key")):
        sys.stderr.write("Failed to get the data key"); sys.exit(128)
    folder = os.environ["TMPDIR"]
    path, old = os.path.join(folder, "open.yaml"), open(words[1]).read()
    open(path, "w").write(old)
    subprocess.check_call(shlex.split(os.environ["EDITOR"]) + [path])
    new = open(path).read()
    if "*" in new:                     # a wrong YAML: what the real one says, and it waits for Enter
        sys.stderr.write("Could not load tree, probably due to invalid syntax. Press enter to return to the editor, or Ctrl+C to exit.  "
                         "error=yaml: unknown anchor '%s' referenced\\n" % new.split("*")[1].split()[0])
        sys.stderr.flush(); os.read(0, 1)
        subprocess.check_call(shlex.split(os.environ["EDITOR"]) + [path])
        new = open(path).read()
    os.unlink(path)
    if new == old: sys.exit(200)
    head, _, about = new.partition("sops:\\n")
    top, _, body = head.partition("stringData:\\n")
    open(words[1], "w").write(top + "stringData:\\n" + shut(body) + "sops:\\n" + about)
elif words[0] == "filestatus":
    print(json.dumps({"encrypted": "\\nsops:" in open(words[-1]).read()}))
'''
FAKE_KEYGEN = '''
import os, sys
if sys.argv[1] == "-y":
    sys.exit(0 if "SECRET" in open(sys.argv[2]).read() and not print("age1" + "q" * 58) else 1)
os.close(os.open(sys.argv[2], os.O_CREAT | os.O_EXCL, 0o644))
open(sys.argv[2], "w").write("AGE-SECRET-KEY-PQ-1NEVERSHOWN\\n")
print("AGE-SECRET-KEY-PQ-1NEVERSHOWN")
'''


class Shape(unittest.TestCase):
    def refused(self, text, line=None):
        with self.assertRaises(sealed.Stop) as caught:
            sealed.check(text if isinstance(text, bytes) else text.encode("utf-8"), "shop")
        said = str(caught.exception)
        self.assertNotIn("hunter2", said)
        if line:
            self.assertIn("line %d:" % line, said)
        return said

    def test_what_sops_writes_is_taken(self):
        self.assertEqual(sealed.check(GOOD.encode(), "shop"), [("keys", {"stringData": {"TOKEN"}})])
        two = GOOD + "---\n" + GOOD.replace("name: keys", "name: more").replace("stringData:\n", "data:\n").replace("TOKEN", '"N"')
        self.assertEqual(sealed.check(two.encode(), "shop")[1], ("more", {"data": {"N"}}))

    def test_open_values(self):
        sealed_value = ENC % "c2VhbGVk"
        for value in (VALUE, '""', "", "|\n        " + VALUE, "[%s]" % sealed_value, sealed_value + " # " + VALUE, sealed_value + VALUE,
                      sealed_value.replace("str]", "int]"), sealed_value.replace("AES256_GCM", "NONE"), "ENC[%s]" % VALUE,
                      "ENC[AES256_GCM,data:%s]" % VALUE, sealed_value.replace("A" * 43 + "=", VALUE), "&a " + sealed_value, '"%s"' % sealed_value):
            with self.subTest(value):
                self.refused(GOOD.replace(sealed_value, value, 1), 8)

    def test_a_foreign_namespace_or_none(self):
        self.refused(GOOD.replace("namespace: shop", "namespace: other"), 5)
        self.refused(GOOD.replace("    namespace: shop\n", ""), 3)
        self.assertIn("db", self.refused(GOOD.replace("name: keys", "name: db"), 4))

    def test_an_unencrypted_file(self):
        self.assertIn("not encrypted", self.refused(HEAD + "stringData:\n    TOKEN: " + ENC % "eA==" + "\n"))
        self.refused(HEAD + "stringData:\n    TOKEN: hunter2\n", 8)

    def test_any_other_shape(self):
        for text in (b"", b"\n", b"\xff\xfe", b"hunter2", "---\n" + GOOD, GOOD + "\n", GOOD + "---\n", GOOD + "---\n" + GOOD, GOOD + "...\n",
                     GOOD.replace("\n", "\r\n"), GOOD.replace("kind: Secret", "kind: ConfigMap"), GOOD.replace("type: Opaque", "type: hunter2"),
                     GOOD.replace("type: Opaque", "type: Opaque\n# hunter2"), GOOD.replace("type: Opaque", "note: hunter2"),
                     GOOD.replace("type: Opaque\n", "type: Opaque\n    a: hunter2\n"), GOOD.replace("type: Opaque\n", "type: Opaque\ntype: Opaque\n"),
                     GOOD.replace("    name: keys\n", "    name: keys\n    labels: {a: hunter2}\n"), HEAD + ABOUT, HEAD + "stringData:\n" + ABOUT,
                     GOOD.replace("stringData:", "stringData: {A: hunter2}"), GOOD.replace("^(data|stringData)$", "^data$"),
                     GOOD.replace("    encrypted_regex: ^(data|stringData)$\n", ""), GOOD.replace("    mac:", "    unencrypted_suffix: hunter2\n    mac:"),
                     GOOD.replace("    version: 3.13.3\n", "    version: hunter2\n"), GOOD.replace("QUJD", "hunter2 hunter2"),
                     GOOD.replace("-----END AGE ENCRYPTED FILE-----", "hunter2"), GOOD.replace("          recipient: age1", "          recipient: hunter2"),
                     GOOD[:GOOD.index("    encrypted_regex")].replace("    age:\n", "    age: []\n"), GOOD[:GOOD.index("            QUJD")],
                     GOOD.replace("    TOKEN", "\tTOKEN"), GOOD.replace("    TOKEN", "    <<"), GOOD.replace("    TOKEN: ", "    TOKEN: \u2028"),
                     GOOD.replace("    lastmodified", "    kms:\n        - arn: hunter2\n    lastmodified"), b"x" * (2 << 20)):
            with self.subTest(text[-900:] if len(text) < 5000 else "large"):
                self.refused(text)
        for at in range(1, GOOD.count("\n")):          # no part may be missing but the type
            lines = GOOD.splitlines(True)
            if not lines[at].startswith("type:"):
                with self.subTest("without line %d" % (at + 1)):
                    self.refused("".join(lines[:at] + lines[at + 1:]))

    def test_a_name_twice(self):
        line = "    TOKEN: " + ENC % "c2VhbGVk" + "\n"
        self.refused(GOOD.replace(line, line + line), 9)
        self.refused(GOOD.replace(line, line + line.replace("TOKEN", '"TOKEN"')), 9)

    def test_a_quoted_text_is_the_same_for_yaml(self):
        said = sealed.quoted('a"\\\n\u2028\x85\U0001f600')
        self.assertEqual(said, '"a\\"\\\\\\n\\u2028\\u0085\U0001f600"')


@unittest.skipUnless(sys.platform.startswith("linux") and sealed.file_system("/dev/shm") in sealed.MEMORY and os.access("/dev/shm", os.W_OK),
                     "needs /dev/shm, a folder in memory")
class Case(unittest.TestCase):
    def setUp(self):
        for name, where in (("top", None), ("memory", "/dev/shm")):
            holder = tempfile.TemporaryDirectory(prefix="ccb-secrets-", dir=where)
            self.addCleanup(holder.cleanup)
            setattr(self, name, Path(holder.name).resolve())
        for name in ("bin", "home", "repo"):
            (self.top / name).mkdir()
        os.symlink(sys.executable, str(self.top / "bin/python3"))
        self.python("sops", "LOG, ENC, ABOUT = %r, %r, %r\n%s" % (str(self.top), ENC, ABOUT, FAKE_SOPS))
        self.python("age-keygen", FAKE_KEYGEN)
        self.env = {"PATH": "%s:/usr/bin:/bin" % (self.top / "bin"), "HOME": str(self.top / "home"), "XDG_RUNTIME_DIR": str(self.memory),
                    "PRODUCTS_SHARE": str(self.top / "share"), "PRODUCTS_SOPS": str(self.top / "bin/sops"),
                    "PRODUCTS_AGE_KEYGEN": str(self.top / "bin/age-keygen"), "EDITOR": "nano", "PYTHONDONTWRITEBYTECODE": "1"}
        subprocess.run(["git", "init", "-q", str(self.top / "repo")], check=True, env=self.env)
        self.file, self.keys = self.top / "repo/deploy/secrets.sops.yaml", self.top / "home/.config/sops/age/keys.txt"

    def python(self, name, text):
        path = self.top / "bin" / name
        path.write_text("#!%s\n%s" % (sys.executable, text), encoding="utf-8")
        path.chmod(0o755)

    def edits(self, text):             # the editor of a person, who changes the file with this shell line
        path = self.top / "bin/nano"
        path.write_text("#!/bin/bash\nfor file; do :; done\necho \"$*\" >> %s/edited\n%s\n" % (self.top, text), encoding="utf-8")
        path.chmod(0o755)

    def run_it(self, *words, given=None, terminal=False, code=0, **env):
        more = {"input": given} if given is not None else {}
        if terminal:
            ours, theirs = pty.openpty()
            self.addCleanup(os.close, ours)
            more["stdin"] = theirs
            os.write(ours, terminal if isinstance(terminal, bytes) else b"\n")
        elif given is None:
            more["stdin"] = subprocess.DEVNULL
        done = subprocess.run(["bash", str(PLACE / "products.sh")] + list(words), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              cwd=str(self.top / "repo"), env=dict(self.env, **env), timeout=60, **more)
        if terminal:
            os.close(theirs)
        said = done.stdout.decode()
        self.assertEqual(done.returncode, code, said)
        self.assertNotIn(VALUE, said)
        self.assertNotIn("AGE-SECRET-KEY", said)
        self.assertEqual(list(self.memory.iterdir()), [], "open text was left in memory")
        self.nowhere()
        return said

    def nowhere(self):                 # no value and no private key in any file on the disk but the key's own
        for path in self.top.rglob("*"):
            if path.is_file() and path.parent != self.top / "bin" and path != self.keys:
                raw = path.read_bytes()
                self.assertNotIn(VALUE.encode(), raw, path)
                self.assertNotIn(b"AGE-SECRET-KEY", raw, path)


class Flow:
    """What a person does; once with the stand-ins, once with the real programs."""

    def test_a_key_is_made_once(self):
        said = self.run_it("key")
        self.assertIn(str(self.keys), said)
        self.assertIn("password manager", said)
        self.assertEqual((self.keys.stat().st_mode & 0o777, self.keys.parent.stat().st_mode & 0o777), (0o600, 0o700))
        kept = self.keys.read_bytes()
        self.assertIn("already", self.run_it("key"))
        self.assertEqual(self.keys.read_bytes(), kept)
        self.assertEqual([path.name for path in self.keys.parent.iterdir()], ["keys.txt"])

    def test_one_value_is_made_changed_and_checked(self):
        self.run_it("key")
        said = self.run_it("secrets", "shop", "keys", "TOKEN", given=VALUE.encode() + b"\n")
        self.assertIn(".sops.yaml", said)
        self.assertIn("age1", (self.top / "repo/.sops.yaml").read_text())
        first = self.file.read_bytes()
        self.assertEqual(sealed.check(first, "shop"), [("keys", {"stringData": {"TOKEN"}})])
        self.run_it("secrets", "shop", "keys", "TOKEN", given=b"another")
        self.run_it("secrets", "shop", "keys", "MORE", given=VALUE.encode())
        self.assertNotEqual(self.file.read_bytes(), first)
        self.assertEqual(sealed.check(self.file.read_bytes(), "shop"), [("keys", {"stringData": {"TOKEN", "MORE"}})])
        self.assertEqual([path.name for path in self.file.parent.iterdir()], ["secrets.sops.yaml"])

    def test_the_editor(self):
        self.run_it("key")
        self.edits('sed -i "s/^    EXAMPLE:.*/    TOKEN: %s/" "$file"' % VALUE)
        self.run_it("secrets", "shop", terminal=True)
        self.assertEqual(sealed.check(self.file.read_bytes(), "shop"), [("keys", {"stringData": {"TOKEN"}})])
        said = (self.top / "edited").read_text()
        self.assertIn(str(self.memory), said)
        kept = self.file.read_bytes()
        self.edits("")
        self.assertIn("nothing was changed", self.run_it("secrets", "shop", terminal=True))
        self.assertEqual(self.file.read_bytes(), kept)

    def test_a_wrong_shape_does_not_get_into_the_tree(self):
        self.run_it("key")
        self.run_it("secrets", "shop", "keys", "TOKEN", given=VALUE.encode())
        kept = self.file.read_bytes()
        self.edits('sed -i "s/namespace: shop/namespace: other/" "$file"')
        self.assertIn("line 5", self.run_it("secrets", "shop", terminal=b"give up\n", code=1))
        self.assertEqual(self.file.read_bytes(), kept)


    def test_a_wrong_yaml_is_told_without_the_words_of_sops(self):
        self.run_it("key")
        self.edits('echo "the editor speaks" >&2\nif [ -e %s/again ]; then sed -i "s/EXAMPLE:.*/EXAMPLE: repaired/" "$file"\n'
                   'else touch %s/again; sed -i "s/EXAMPLE:.*/EXAMPLE: *%s/" "$file"; fi' % (self.top, self.top, VALUE))
        said = self.run_it("secrets", "shop", terminal=True)           # which looks for the value too
        self.assertEqual((said.count("not valid YAML"), said.count("the editor speaks")), (1, 2), said)
        self.assertNotIn("anchor", said)
        self.assertEqual(sealed.check(self.file.read_bytes(), "shop"), [("keys", {"stringData": {"EXAMPLE"}})])

    def test_a_file_that_none_of_the_keys_opens(self):
        self.run_it("key")
        self.run_it("secrets", "shop", "keys", "TOKEN", given=b"x")
        before = self.file.read_bytes()
        for path in self.keys.parent.glob("*"):
            path.unlink()
        self.edits("true")
        self.run_it("key")                     # a new one, which .sops.yaml does not name
        (self.top / "no-key").write_text("")   # for the stand-in
        for more in ({"terminal": True}, {"given": VALUE.encode()}):
            words = () if "terminal" in more else ("keys", "TOKEN")
            self.assertIn("none of your keys opens", self.run_it("secrets", "shop", *words, code=1, **more))
        self.assertEqual(self.file.read_bytes(), before)


class StandIn(Flow, Case):
    def test_no_value_is_an_argument(self):
        self.run_it("key")
        self.run_it("secrets", "shop", "keys", "TOKEN", given=VALUE.encode())
        self.run_it("secrets", "shop", "keys", "TOKEN", given=VALUE.encode() + b"x")
        self.assertIn("--value-stdin", (self.top / "argv").read_text())        # and `nowhere` read the arguments of each call

    def test_words_of_sops_are_not_passed_on(self):
        self.run_it("key")
        self.run_it("secrets", "shop", "keys", "TOKEN", given=b"x")
        (self.top / "no-key").write_text("")
        self.assertIn("none of your keys", self.run_it("secrets", "shop", "keys", "TOKEN", given=VALUE.encode(), code=1))

    def test_a_signal_while_the_editor_is_open_leaves_nothing(self):
        self.run_it("key")
        self.edits('echo $$ > %s/editor.new; mv %s/editor.new %s/editor; exec sleep 30' % (self.top, self.top, self.top))
        ours, theirs = pty.openpty()
        self.addCleanup(os.close, ours)
        with subprocess.Popen(["bash", str(PLACE / "products.sh"), "secrets", "shop"], stdin=theirs, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, cwd=str(self.top / "repo"), env=self.env) as process:
            os.close(theirs)
            end = time.monotonic() + 20
            while not (self.top / "editor").exists() and time.monotonic() < end:
                time.sleep(0.02)
            editor = int((self.top / "editor").read_text())
            try:
                self.assertNotEqual(list(self.memory.iterdir()), [])
                process.terminate()
                self.assertEqual(process.wait(timeout=10), 128 + signal.SIGTERM, "it waited for the editor")
            finally:
                process.kill()
                os.kill(editor, signal.SIGKILL)
        self.assertEqual(list(self.memory.iterdir()), [], "open text was left in memory")
        self.assertFalse(self.file.exists())

    def test_without_a_folder_in_memory_it_refuses(self):
        self.run_it("key")
        (self.top / "disk").mkdir(mode=0o700)
        wide = self.memory / "wide"
        for runtime in ("", "/nowhere", "relative", str(wide)):
            if runtime == str(wide):
                wide.mkdir()
                wide.chmod(0o755)
            done = subprocess.run(["bash", str(PLACE / "products.sh"), "secrets", "shop", "keys", "TOKEN"], input=b"x", stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, cwd=str(self.top / "repo"), env=dict(self.env, XDG_RUNTIME_DIR=runtime))
            self.assertEqual((done.returncode, b"XDG_RUNTIME_DIR" in done.stdout), (1, True), done.stdout)
        self.assertFalse(self.file.exists() or (self.top / "argv").exists())
        mounts = "1 0 0:1 / / rw - ext4 a rw\n2 1 0:2 / %s rw - tmpfs b rw\n" % self.memory
        real = open
        try:
            sealed.open = lambda path, *more, **named: io.StringIO(mounts) if path == "/proc/self/mountinfo" else real(path, *more, **named)
            self.assertEqual((sealed.file_system(str(self.memory)), sealed.file_system(str(self.memory) + "x")), ("tmpfs", "ext4"))
        finally:
            del sealed.open

    def test_an_editor_that_leaves_copies_is_refused(self):
        self.run_it("key")
        self.python("code", "")
        self.assertIn("EDITOR=", self.run_it("secrets", "shop", terminal=True, EDITOR="code --wait", code=1))
        os.environ, kept = dict(self.env, EDITOR="vim -c x"), os.environ
        try:
            self.edits("")
            shutil.copy(str(self.top / "bin/nano"), str(self.top / "bin/vim"))
            words = sealed.editor()
            os.environ["EDITOR"] = "nano -B"
            self.assertEqual(sealed.editor()[1:], ["--ignorercfiles"])
            os.symlink(str(self.top / "bin/emacs-nox"), str(self.top / "bin/emacs"))
            shutil.copy(str(self.top / "bin/nano"), str(self.top / "bin/emacs-nox"))
            os.environ["EDITOR"] = "emacs"
            self.assertEqual(sealed.editor()[1:3], ["-Q", "-nw"])
        finally:
            os.environ = kept
        self.assertEqual(words[1:6], ["-u", "NONE", "-i", "NONE", "-n"])
        self.assertIn("noswapfile noundofile", words[-1])
        self.assertNotIn("x", words)

    def test_words_that_are_refused(self):
        self.run_it("key")
        for words in (("shop",), ("shop", "keys"), ("Shop", "keys", "A"), ("shop", "db", "A"), ("shop", "keys", 'A"]'), ("shop", "keys", "A", "value")):
            with self.subTest(words):
                self.run_it("secrets", *words, given=b"x", code=2)
        for value in (b"", b"\n", b"\xff", b"a\0b"):
            self.run_it("secrets", "shop", "keys", "A", given=value, code=1)
        self.assertFalse(self.file.exists())

    def test_a_second_secret_and_a_link(self):
        self.run_it("key")
        self.file.parent.mkdir()
        self.file.write_text(GOOD)
        self.assertIn("in the editor", self.run_it("secrets", "shop", "other", "A", given=b"x", code=1))
        self.file.rename(self.top / "elsewhere")
        os.symlink(str(self.top / "elsewhere"), str(self.file))
        self.assertIn("links", self.run_it("secrets", "shop", "keys", "A", given=b"x", code=1))

    def test_without_a_key(self):
        self.assertIn("products.sh key", self.run_it("secrets", "shop", "keys", "A", given=b"x", code=1))
        self.assertFalse((self.top / "repo/.sops.yaml").exists())

    def test_a_wrong_sum_stops_and_nothing_is_installed(self):
        curl = self.top / "bin/curl"
        curl.write_text('#!/bin/bash\necho "$*" >> %s/curl\ncp "%s/packed" "$3"\n' % (self.top, self.top))
        curl.chmod(0o755)
        (self.top / "packed").write_bytes(b"not it")
        del self.env["PRODUCTS_AGE_KEYGEN"]
        self.assertIn("checksum", self.run_it("key", code=1))
        self.assertFalse(self.keys.exists())
        self.assertEqual(list((self.top / "share").iterdir()), [])
        self.assertIn("https://github.com/FiloSottile/age/", (self.top / "curl").read_text())
        with tarfile.open(str(self.top / "packed"), "w:gz") as archive:
            archive.add(str(self.top / "bin/age-keygen"), "age/age-keygen")
        right = hashlib.sha256((self.top / "packed").read_bytes()).hexdigest()
        place = self.top / "place"
        shutil.copytree(str(PLACE), str(place))
        text = (place / "sealed.py").read_text(encoding="utf-8")
        (place / "sealed.py").write_text(text.replace(sealed.TOOLS["age-keygen"][4], right), encoding="utf-8")
        for _ in range(2):
            subprocess.run(["bash", str(place / "products.sh"), "key"], check=True, stdout=subprocess.DEVNULL, env=self.env)
        self.assertEqual([path.name for path in (self.top / "share").iterdir()], ["age-keygen-v1.4.0"])
        self.assertEqual(len((self.top / "curl").read_text().splitlines()), 2, "it was fetched again")


def real(variable, name):
    given = os.environ.get(variable) or shutil.which(name)
    return given if given and os.access(given, os.X_OK) else None


REAL = real("PRODUCTS_TEST_SOPS", "sops"), real("PRODUCTS_TEST_AGE_KEYGEN", "age-keygen")


@unittest.skipUnless(all(REAL), "the real sops and age-keygen are not here: PRODUCTS_TEST_SOPS and PRODUCTS_TEST_AGE_KEYGEN name them")
class Real(Flow, Case):
    def setUp(self):
        super().setUp()
        self.env.update(PRODUCTS_SOPS=REAL[0], PRODUCTS_AGE_KEYGEN=REAL[1])

    def opened(self, key):
        return subprocess.run([REAL[0], "decrypt", "--extract", '["stringData"]["%s"]' % key, str(self.file)], stdout=subprocess.PIPE,
                              check=True, env=self.env).stdout.decode("utf-8")

    def test_the_value_comes_out_again(self):
        self.run_it("key")
        odd = 'a "b" \\ \u2028 \U0001f600 \x85 $HOME # {x: y}\nsecond line'
        for value in (odd, VALUE, "5", "true"):
            for key in ("TOKEN", "N", "a.b"):
                self.run_it("secrets", "shop", "keys", key, given=value.encode("utf-8"))
                self.assertEqual(self.opened(key), value)

    def test_sops_itself_says_encrypted(self):
        self.run_it("key")
        self.run_it("secrets", "shop", "keys", "TOKEN", given=b"x")
        self.env, kept = dict(self.env), os.environ
        os.environ = self.env
        try:
            self.assertTrue(sealed.is_encrypted(self.file))
            self.file.write_text("a: b\n")
            self.assertFalse(sealed.is_encrypted(self.file))
        finally:
            os.environ = kept

    def test_sops_gives_the_editor_its_words_whole(self):
        self.run_it("key")
        self.edits('echo "$# $6 $7" >> %s/edited' % self.top)
        (self.top / "bin/nano").rename(self.top / "bin/vim")
        self.assertIn("nothing was changed", self.run_it("secrets", "shop", terminal=True, EDITOR="vim"))
        self.assertIn("\n12 --cmd set nomodeline\n", (self.top / "edited").read_text())

    def test_two_secrets_made_in_the_editor(self):
        self.run_it("key")
        self.edits('printf -- "---\\napiVersion: v1\\nkind: Secret\\nmetadata:\\n    name: more\\n    namespace: shop\\nstringData:\\n    B: |\\n        %s\\n        x\\n" >> "$file"' % VALUE)
        self.run_it("secrets", "shop", terminal=True)
        self.assertEqual([name for name, _ in sealed.check(self.file.read_bytes(), "shop")], ["keys", "more"])


if __name__ == "__main__":
    unittest.main()
