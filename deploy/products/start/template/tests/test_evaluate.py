import json
import subprocess
import sys
import unittest

from standin import PRODUCT, PROMPT, Case, answers, free_port

NOWHERE = "http://127.0.0.1:%d" % free_port()


class TestEvaluate(Case):
    def setUp(self):
        super().setUp()
        self.model = self.stand_in(answers)

    def test_the_set_is_measured_against_the_model(self):
        code, said = self.evaluate(self.env(self.model.url))
        self.assertEqual(0, code, said)
        self.assertIn("3 of 3 right", said)

    def test_a_worse_prompt_is_seen(self):
        (self.folder / "prompt.txt").write_text(PROMPT.replace("- price:", "- cost:"), encoding="utf-8")
        code, said = self.evaluate(self.env(self.model.url))
        self.assertEqual(1, code, said)
        self.assertIn("WRONG: price?", said)
        self.assertIn("2 of 3 right (0.67), limit 0.80", said)

    def test_the_running_product_is_measured_with_its_own_prompt(self):
        url = self.start(self.env(self.model.url))
        code, said = self.evaluate(self.env(NOWHERE), "--url", url)
        self.assertEqual(0, code, said)
        self.assertIn("3 of 3 right", said)

    def test_check_asks_the_first_question_only(self):
        url = self.start(self.env(self.model.url))
        code, said = self.evaluate(self.env(NOWHERE, APP_URL=url), "--check")
        self.assertEqual(0, code, said)
        self.assertEqual(["colour?"], [body["messages"][1]["content"] for path, body in self.model.seen if body])

    def test_check_fails_when_the_answer_is_wrong(self):
        (self.folder / "prompt.txt").write_text("No facts.\n", encoding="utf-8")
        url = self.start(self.env(self.model.url))
        self.assertEqual(1, self.evaluate(self.env(NOWHERE, APP_URL=url), "--check")[0])

    def test_check_fails_when_the_model_is_away(self):
        url = self.start(self.env(NOWHERE))
        code, said = self.evaluate(self.env(NOWHERE, APP_URL=url), "--check")
        self.assertEqual(2, code, said)

    def test_a_model_that_is_away_is_not_a_measurement(self):
        code, said = self.evaluate(self.env(NOWHERE))
        self.assertEqual(2, code, said)
        self.assertIn("nothing was measured", said)

    def test_an_empty_address_of_the_product_does_not_measure_the_model(self):
        for words in (("--url", ""), ("--url=",), ("--check", "--url", "")):
            code, said = self.evaluate(self.env(self.model.url, APP_URL=NOWHERE), *words)
            self.assertEqual(2, code, (words, said))
            self.assertIn("--url is empty", said)
        self.assertEqual([], self.model.seen)

    def test_the_judge_is_asked_only_when_wanted(self):
        entry = {"ask": "colour?", "pattern": "green", "judge": "It says green."}
        (self.folder / "questions.json").write_text(json.dumps({"limit": 1, "questions": [entry]}), encoding="utf-8")
        verdict = ["no"]

        def graded(path, body):
            if body and body["messages"][1]["content"].startswith("Rule:"):
                return 200, {"choices": [{"message": {"content": verdict[0]}}]}
            return answers(path, body)

        env = self.env(self.stand_in(graded).url)
        self.assertEqual(0, self.evaluate(env)[0])
        code, said = self.evaluate(env, "--judge")
        self.assertEqual(1, code, said)
        self.assertIn("the judge says no", said)
        verdict[0] = "Yes."
        self.assertEqual(0, self.evaluate(env, "--judge")[0])

    def test_a_wrong_file_of_questions_is_named(self):
        for text in ("[]", "{", '{"limit": 2, "questions": [{"ask": "a", "exact": "b"}]}', '{"limit": 1, "questions": []}',
                     '{"limit": 1, "questions": [{"ask": "a"}]}', '{"limit": 1, "questions": ["a"]}',
                     '{"limit": 1, "questions": [{"ask": "a", "pattern": "("}]}'):
            (self.folder / "questions.json").write_text(text, encoding="utf-8")
            code, said = self.evaluate(self.env(self.model.url))
            self.assertEqual(2, code, (text, said))
            self.assertNotIn("Traceback", said)

    def test_the_set_of_the_product_reads(self):
        done = subprocess.run([sys.executable, "-c", "import evaluate; evaluate.load('questions.json')"],
                              cwd=str(PRODUCT), env=self.env(NOWHERE))
        self.assertEqual(0, done.returncode)


if __name__ == "__main__":
    unittest.main()
