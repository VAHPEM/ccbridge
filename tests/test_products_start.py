"""The start kit (deploy/products/start): new.py makes a product in a new folder, and that product stands on its own."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_products_place_chart import CHART, HELM, PLACE, documents

START = PLACE / "start"
NEW = START / "new.py"


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.home = self.folder / "home"
        self.home.mkdir()

    def env(self, named=True, **more):
        env = {"PATH": os.environ["PATH"], "HOME": str(self.home), "XDG_CONFIG_HOME": str(self.home),
               "GIT_CONFIG_NOSYSTEM": "1", "PYTHONDONTWRITEBYTECODE": "1"}
        if named:
            env.update(GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="test@example.org",
                       GIT_COMMITTER_NAME="Test", GIT_COMMITTER_EMAIL="test@example.org")
        env.update(more)
        return env

    def run_it(self, words, env=None, cwd=None):
        return subprocess.run([str(word) for word in words], env=env or self.env(), cwd=str(cwd or self.folder),
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=240)

    def new(self, name, folder, **env):
        return self.run_it([sys.executable, NEW, name, folder], self.env(**env))

    def tree(self):
        """Every file and folder of the scratch folder."""
        return sorted(str(path.relative_to(self.folder)) for path in self.folder.rglob("*"))


class TestNewProduct(Case):
    def test_products_start_the_new_product_passes_its_own_tests_and_is_committed(self):
        product = self.folder / "demo"
        done = self.new("demo-1", product)
        self.assertEqual(0, done.returncode, done.stdout)
        tests = self.run_it([sys.executable, "-m", "unittest", "discover", "tests"], cwd=product)
        self.assertEqual(0, tests.returncode, tests.stdout)
        self.assertRegex(tests.stdout, r"Ran 1[5-9] tests|Ran [2-9]\d tests")
        self.assertEqual("", self.run_it(["git", "status", "--porcelain"], cwd=product).stdout)
        self.assertEqual("main 1", " ".join(self.run_it(["git", *words], cwd=product).stdout.strip() for words in (
            ["symbolic-ref", "--short", "HEAD"], ["rev-list", "--count", "HEAD"])))
        for path in product.rglob("*"):
            if path.is_file() and ".git" not in path.parts:
                self.assertNotIn("__NAME__", path.read_text(encoding="utf-8"), str(path))
        self.assertIn("image: localhost:5000/demo-1:1\n", (product / "deploy" / "values.yaml").read_text())

    def test_products_start_a_bad_name_is_refused_and_nothing_is_made(self):
        before = self.tree()
        for name in ("", "Demo", "1demo", "demo-", "-demo", "de_mo", "de mo", "a/b", "..", "x" * 31, "demo\n",
                     "default", "products", "machine", "watch", "headlamp", "kube-system"):
            done = self.new(name, self.folder / "made")
            self.assertNotEqual(0, done.returncode, name)
            self.assertNotIn("Traceback", done.stdout)
            self.assertEqual(before, self.tree(), name)

    def test_products_start_the_names_are_those_of_products_sh_and_the_chart(self):
        sys.path.insert(0, str(START))
        self.addCleanup(sys.path.remove, str(START))
        import new
        shell = re.search(r"name_ok\(\) \{\n    \[\[ \$\{1:-\} =~ \^(\S+)\$ \]\]", (PLACE / "products.sh").read_text())
        self.assertEqual(shell.group(1), new.NAME.pattern)
        listed = re.search(r"\$reserved := list (.*?) -\}\}", (CHART / "templates" / "_helpers.tpl").read_text())
        self.assertEqual([], sorted(set(re.findall(r'"([^"]+)"', listed.group(1))) - set(new.TAKEN)))

    def test_products_start_a_folder_that_is_not_empty_is_refused_and_left_alone(self):
        full = self.folder / "full"
        full.mkdir()
        (full / ".hidden").write_text("mine")
        (self.folder / "file").write_text("mine")
        (self.folder / "dangling").symlink_to(self.folder / "not-there")
        before = self.tree()
        for target in (full, self.folder / "file", self.folder / "dangling"):
            done = self.new("demo", target)
            self.assertEqual(1, done.returncode, done.stdout)
            self.assertNotIn("Traceback", done.stdout)
            self.assertEqual(before, self.tree(), str(target))

    def test_products_start_a_full_folder_behind_dot_dot_is_refused(self):
        full = self.folder / "full"
        full.mkdir()
        (full / "credentials").write_text("mine")
        (full / "file").write_text("mine")
        (self.folder / "dangling").symlink_to(self.folder / "not-there")
        (self.folder / "elsewhere" / "deep").mkdir(parents=True)
        (self.folder / "across").symlink_to(self.folder / "elsewhere" / "deep")
        (self.folder / "elsewhere" / "nowhere").symlink_to(self.folder / "not-there")
        before = self.tree()
        for target in ("full/missing/..", "full/missing/deeper/../..", "full/file/..", "dangling/missing/..",
                       "missing/../dangling", "full/missing/../../dangling", "across/../nowhere"):
            done = self.new("demo", str(self.folder) + "/" + target)
            self.assertEqual(1, done.returncode, (target, done.stdout))
            self.assertNotIn("Traceback", done.stdout)
            self.assertEqual(before, self.tree(), target)

    def test_products_start_a_global_ignore_list_leaves_nothing_out_of_the_commit(self):
        (self.home / "git").mkdir()
        (self.home / "git" / "ignore").write_text("*.txt\n*.json\n*.py\ndeploy/\nDockerfile\n")
        product = self.folder / "demo"
        done = self.new("demo", product)
        self.assertEqual(0, done.returncode, done.stdout)
        committed = self.run_it(["git", "ls-tree", "-r", "--name-only", "HEAD"], cwd=product).stdout.split()
        there = [str(path.relative_to(product)) for path in product.rglob("*")
                 if path.is_file() and ".git" not in path.relative_to(product).parts]
        self.assertEqual(sorted(there), sorted(committed))
        self.assertIn("prompt.txt", committed)

    def test_products_start_what_the_product_ignores_is_not_committed(self):
        start = self.folder / "start"
        shutil.copytree(str(START), str(start))
        (start / "template" / ".env").write_text("KEY=secret\n")
        product = self.folder / "demo"
        done = self.run_it([sys.executable, start / "new.py", "demo", product])
        self.assertEqual(0, done.returncode, done.stdout)
        committed = self.run_it(["git", "ls-tree", "-r", "--name-only", "HEAD"], cwd=product).stdout.split()
        self.assertIn("prompt.txt", committed)
        self.assertNotIn(".env", committed)

    def test_products_start_nothing_is_written_outside_the_folder(self):
        other = self.folder / "other"
        self.run_it(["git", "init", "--quiet", other])
        (self.folder / "empty").mkdir()
        hooks = self.folder / "hooks"
        hooks.mkdir()
        (hooks / "post-commit").write_text("#!/bin/sh\ntouch %s/written-by-a-hook\n" % self.folder)
        (hooks / "post-commit").chmod(0o755)
        (self.home / ".gitconfig").write_text("[core]\n\thooksPath = %s\n" % hooks)
        before = self.tree()
        # What git sets for its hooks must not lead into the other repository.
        done = self.new("demo", self.folder / "empty", GIT_DIR=str(other / ".git"), GIT_WORK_TREE=str(other))
        self.assertEqual(0, done.returncode, done.stdout)
        after = self.tree()
        self.assertEqual([], [path for path in after if path not in before and not path.startswith("empty/")])
        self.assertTrue((self.folder / "empty" / ".git").is_dir())

    def test_products_start_without_a_name_of_git_there_is_no_commit(self):
        product = self.folder / "demo"
        done = self.run_it([sys.executable, NEW, "demo", product], self.env(named=False))
        self.assertEqual(0, done.returncode, done.stdout)
        self.assertIn("Not committed yet", done.stdout)
        self.assertNotEqual(0, self.run_it(["git", "rev-parse", "--verify", "-q", "HEAD"], cwd=product).returncode)
        self.assertIn("app.py", self.run_it(["git", "diff", "--cached", "--name-only"], cwd=product).stdout)

    def test_products_start_secrets_stay_out_of_git_and_the_encrypted_file_goes_in(self):
        product = self.folder / "demo"
        self.assertEqual(0, self.new("demo", product).returncode)

        def ignored(name):
            return self.run_it(["git", "check-ignore", "-q", "--no-index", name], cwd=product).returncode == 0

        for name in (".env", ".env.local", "keys.env", "tls.key", "cert.pem", "keys.txt", "deploy/secrets.yaml"):
            self.assertTrue(ignored(name), name)
        for name in ("deploy/secrets.sops.yaml", ".sops.yaml", "prompt.txt", "questions.json", "deploy/values.yaml"):
            self.assertFalse(ignored(name), name)


class TestTemplateFiles(Case):
    def test_products_start_the_image_is_pinned_not_root_and_holds_what_runs(self):
        text = (START / "template" / "Dockerfile").read_text()
        self.assertRegex(text, r"(?m)^FROM \S+:\S+@sha256:[0-9a-f]{64}$")
        self.assertRegex(text, r"(?m)^USER 10001$")
        self.assertNotRegex(text, r"pip |apk add")
        copied = re.search(r"(?m)^COPY (.*) \./$", text).group(1).split()
        product = START / "template"
        self.assertEqual(sorted([path.name for path in product.glob("*.py")] + ["prompt.txt", "questions.json"]),
                         sorted(copied))

    def test_products_start_the_product_listens_on_this_machine_only_unless_told_otherwise(self):
        # In the container it must take the cluster's calls; on somebody's own machine there is no sign-in to hide behind.
        self.assertRegex((START / "template" / "Dockerfile").read_text(), r"(?m)^ENV .*\bHOST=0\.0\.0\.0\b")
        code = ("import http.server\n"
                "def seen(address, page):\n    print(address[0])\n    raise SystemExit(0)\n"
                "http.server.ThreadingHTTPServer = seen\n"
                "import app\napp.main()\n")
        for more, host in (({}, "127.0.0.1"), ({"HOST": ""}, "127.0.0.1"), ({"HOST": "0.0.0.0"}, "0.0.0.0")):
            done = self.run_it([sys.executable, "-c", code], self.env(**more), cwd=START / "template")
            self.assertEqual((0, host), (done.returncode, done.stdout.strip()))

    def test_products_start_the_sunday_question_wants_the_shop_closed(self):
        code = ("import evaluate\n"
                "entry = [e for e in evaluate.load('questions.json')[1] if 'Sunday' in e['ask']][0]\n"
                "for said in ('No.', 'No', 'No, not on Sunday.', 'We are closed on Sunday.', 'We are not open then.',\n"
                "             '**No**, we are open Monday to Saturday.', 'No \\u2014 we are open Monday to Saturday.',\n"
                "             'No - only Monday to Saturday.',\n"
                "             'Yes, we are open on Sunday, no booking needed.', 'Yes, there is no problem.',\n"
                "             'No problem, we are open.'):\n"
                "    print(int(evaluate.right(entry, said)))\n")
        done = self.run_it([sys.executable, "-c", code], cwd=START / "template")
        self.assertEqual("1 1 1 1 1 1 1 1 0 0 0".split(), done.stdout.split())

    def test_products_start_the_values_file_uses_only_what_the_chart_knows(self):
        text = (START / "template" / "deploy" / "values.yaml").read_text()
        schema = json.loads((CHART / "values.schema.json").read_text(encoding="utf-8"))
        self.assertEqual([], sorted(set(re.findall(r"(?m)^([A-Za-z]+):", text)) - set(schema["properties"])))
        for line in ("health: /healthz", "models: true", "check: [python3, /app/evaluate.py, --check]",
                     "database: {enabled: false}"):
            self.assertIn(line, text)

    @unittest.skipUnless(HELM, "the pinned helm is not here")
    def test_products_start_the_chart_takes_the_values_file(self):
        product = self.folder / "demo"
        self.assertEqual(0, self.new("demo", product).returncode)
        done = self.run_it([HELM, "template", "demo", CHART, "--values", product / "deploy" / "values.yaml"])
        self.assertEqual(0, done.returncode, done.stdout)
        docs = documents(done.stdout)
        self.assertNotIn(("StatefulSet", "db"), docs)
        app = docs["Deployment", "app"]
        for word in ("localhost:5000/demo:1", "MODELS_URL", "OTEL_EXPORTER_OTLP_ENDPOINT", "MODEL_TIMEOUT", "/healthz"):
            self.assertIn(word, app)
        self.assertIn("/app/evaluate.py", done.stdout)


if __name__ == "__main__":
    unittest.main()
