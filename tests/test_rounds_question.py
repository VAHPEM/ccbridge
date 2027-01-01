# -*- coding: utf-8 -*-
"""The question for Ve past `review_rounds_max`: Vietnamese, three options, the recommended one first by rule, asked once
(`workflow_file.rounds_ask`). Through the CLI and the fake beacon."""
import os
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_review_loop import finding, write_review  # noqa: E402
from test_workflow_reviews import FileBase  # noqa: E402

from ccbridge import askq_file, config, next_step, review_need, tasks, workflow_file  # noqa: E402


class TestRoundsQuestion(FileBase):
    def ask(self, t, n=1):
        """The question as the rule would make it now: (text, [labels])."""
        with mock.patch.dict(os.environ, self.env):
            task = tasks.resolve(t.id)
            text, options, _parks = workflow_file.rounds_ask(config.load(), task, n, review_need.reviews_of(t.id))
        return text, [o["label"] for o in options]

    def test_workflow_review_rounds_question_recommends_by_rule_and_is_asked_once(self):
        """One task for the whole story: a low finding off the risk paths, then a risk path, then what cannot be read."""
        self.workflow("review_rounds_max: 1", "review_risk_paths: [core/**]")
        t = self.big()
        self.finished(t, "low", 1)
        self.change(t, 130, "fix.py")
        text, labels = self.ask(t)
        self.assertEqual(labels, ["Merge như hiện tại (Recommended)", "Review thêm một lần", "Dừng task tại đây"])
        self.assertIn("0 lỗi nghiêm trọng, 0 lỗi trung bình, 1 lỗi nhẹ", text)
        self.assertNotIn("the parser drops", text)
        self.cc("tick")
        (q,) = self.questions()
        self.assertEqual(q["options"][0]["label"], labels[0])
        self.assertEqual((q["rounds"], q["task"], q["state"]), (1, t.id, askq_file.OPEN))
        mark = tasks.resolve(t.id).data["needs_ve"]
        self.assertEqual((mark["ids"], mark["question"]), ([q["id"]], q["text"]))
        self.put(t, "core/a.py", 5)                 # the recommendation is another one now
        self.assertEqual(self.ask(t)[1][0], "Review thêm một lần (Recommended)")
        with mock.patch.dict(os.environ, self.env):         # the step again, as after a process that died in it
            task = tasks.resolve(t.id)
            line = next_step._ask(config.load(), task, 1).go(True, None)
        self.assertIn("it was in the queue already", line)
        self.assertEqual(self.questions(), [q])
        Path(t.data["workdir"], "core/a.py").unlink()
        (rev,) = self.reviews(t)
        found = tasks.resolve(t.id).p("reviews") / rev.id / "findings.json"
        for bad in ("broken", "{}", '""', "[{}]"):
            found.write_text(bad)
            text, labels = self.ask(t)
            self.assertEqual(labels[0], "Review thêm một lần (Recommended)", bad)
            self.assertIn("Không đọc được", text, bad)
        write_review(found.parent, [finding("F1", sev="medium")])
        text, labels = self.ask(t)
        self.assertEqual(labels[0], "Review thêm một lần (Recommended)")
        self.assertIn("0 lỗi nghiêm trọng, 1 lỗi trung bình, 0 lỗi nhẹ", text)
        found.write_text("[]")
        tasks.resolve(t.id).update(lambda d: d["reviews"][rev.id].update(findings={}))
        text, labels = self.ask(t)
        self.assertEqual(labels[0], "Merge như hiện tại (Recommended)")
        self.assertIn("không tìm thấy lỗi nào", text)


    def test_workflow_review_rounds_question_by_hand_is_plain_text(self):
        t = self.big()
        self.cc("task", "ask-ve", t.id, "Which name?")
        (q,) = self.questions()
        self.assertEqual((q["text"], q["options"], q["parks"]), ("Which name?", [], ""))
        self.assertNotIn("rounds", q)
