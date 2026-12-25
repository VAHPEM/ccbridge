# -*- coding: utf-8 -*-
"""The Eureka page (ccbridge/web/eureka.js, eureka.css): the questions and the chosen question, and the `detail` that
`GET /api/eureka.json` gives each question for it. Its panes: test_web_eureka_panes.py."""
import json
import re
import time
import unittest

import test_webeureka
from eureka_page_js import PJS
from test_web_board import NODE, code_only, read
from test_web_terminal import run_node

from ccbridge import eureka_analyze, eureka_names

RULE = {"primary": {"metric": "tokens", "direction": "lower", "min_effect": "10%"}, "guardrails": [{"metric": "finished", "direction": "higher", "max_regression": "5%"}],
        "min_runs_per_arm": 8, "max_runs_per_arm": 8, "looks": [8], "arms": ["new", "old"], "baseline_arm": "old", "confidence": 0.95, "seed": 7}


class Static(unittest.TestCase):
    def test_web_eureka_page_no_html_sinks_no_external_and_no_old_word(self):
        js, css = code_only(read("eureka.js")), read("eureka.css")
        for pat in [r"\binnerHTML\b", r"\bouterHTML\b", r"\binsertAdjacentHTML\b", r"\bdocument\s*\.\s*write", r"\beval\s*\(", r"\bnew\s+Function\b", r"\bsetInterval\b",
                    r"\bimport\s*\(", r"\bhttps?://", r"\b(alert|confirm|prompt)\s*\(", r"\blocalStorage\b", r"\bdocument\.cookie\b"]:
            self.assertIsNone(re.search(pat, js), pat)
        self.assertNotRegex(css, r"@import|https?:|url\(")
        self.assertNotRegex(read("eureka.js") + css, r"(?i)researcher")
        self.assertEqual(sorted(set(re.findall(r'api\("(GET|POST)", "([^"?]+)', js))),
                         [("GET", "/api/term/eurekas"), ("GET", "/api/term/repos"), ("POST", "/api/term/eureka")])


class Detail(test_webeureka.EurekaBase):
    def detail(self, rid, **d):
        self.reqdoc(rid, **d)
        return self.reqs()[rid]["detail"]

    def test_web_eureka_page_detail_rule_analysis_users_and_evidence(self):
        runs = [{"arm": a, "task": f"t{t}", "run": 1, "metrics": {"tokens": m + t % 3, "finished": 1}} for t in range(8) for a, m in (("new", 50), ("old", 100))]
        base = "eureka/reqs/REQ-1/"
        self.put(base + "rule.json", RULE)
        self.put(base + "analysis.json", eureka_analyze.analyze(RULE, runs))
        self.put(base + "result.md", "# Result\n\nThe new one.")
        self.put(base + "evidence/runs.csv", "a,b")
        self.put("tasks/t-use/task.json", {"id": "t-use", "title": "Use the new one", "repo": test_webeureka.REPO})
        d = self.detail("REQ-1", state="completed", verdict="adopt", question="long " * 100, rule_sha256="a" * 64, default="the old one stays",
                        history=[{"at": "2026-12-24T10:00:00+0100", "why": "rule locked"}], ack={"task": "t-use", "none": False, "at": "x"})
        self.assertEqual(len(d["question"]), 499 if d["question"] == ("long " * 100).strip() else 500)          # whole, not the row's 200
        self.assertEqual((d["rule"]["locked_at"], d["rule"]["metric"], d["rule"]["min_effect"], d["rule"]["baseline"]), ("2026-12-24T10:00:00+0100", "tokens", "10%", "old"))
        arms = {a["name"]: a for a in d["analysis"]["arms"]}
        self.assertEqual((arms["new"]["n"], arms["old"]["lo"]), (8, None))
        self.assertTrue(arms["new"]["lo"] <= arms["new"]["mean"] <= arms["new"]["hi"], arms)
        self.assertAlmostEqual(d["analysis"]["limit"], arms["old"]["mean"] * 0.9, places=6)
        self.assertEqual((d["answered_by"], d["default"], d["evidence"]), ("test", "the old one stays", ["runs.csv"]))
        self.assertEqual(d["users"], [{"id": "t-use", "title": "Use the new one"}])
        self.assertIn("The new one.", d["result"])

    def test_web_eureka_page_detail_says_which_step_answered(self):
        done = dict(state="completed", verdict="adopt")
        self.assertEqual(self.detail("REQ-1", kind="discovery", **done)["answered_by"], "reading")
        self.put("eureka/reqs/REQ-2/rule.json", RULE)
        self.assertEqual(self.detail("REQ-2", kind="discovery", rule_sha256="a" * 64, **done)["answered_by"], "both")
        self.put("eureka/reqs/REQ-3/result.json", {"answered_by": "both"})
        self.assertEqual(self.detail("REQ-3", **done)["answered_by"], "both")          # its own word first
        self.assertIsNone(self.detail("REQ-4", state="working")["answered_by"])

    def test_web_eureka_page_names_are_the_panes_names(self):
        self.put("tasks/t-plan/task.json", {"id": "t-plan", "title": "A plan", "kind": "plan", "repo": test_webeureka.REPO})
        took = [{"at": "2026-12-24T10:00:00+0100", "to": "working"}]
        nap = {"ts": time.time(), "until_ts": time.time() + 3600, "why": "a run", "handoff": "handoffs/1.md", "seen": []}
        cases = {"REQ-1": ("app:a", dict(state="working", goal="G-1")), "REQ-2": ("app:b", dict(state="completed", goal="G-1", history=took)),
                 "REQ-3": ("app:c", dict(state="working", goal="G-1", history=took, sleep=nap)), "REQ-4": ("app:d", dict(state="working", goal=None))}
        for rid, (owner, d) in cases.items():
            self.reqdoc(rid, title="title " + rid[-1], owner=owner, **d)
        eureka_names.forget()
        self.addCleanup(eureka_names.forget)
        rows = self.reqs()
        self.assertEqual({k: r["name"] for k, r in rows.items()}, {"REQ-1": "G-1: REQ-1: title 1", "REQ-2": "G-1: ✓ REQ-2: title 2",
                         "REQ-3": "G-1: REQ-3: title 3 (asleep)", "REQ-4": "REQ-4: title 4"})
        for rid, (owner, _) in cases.items():
            pane = eureka_names.name(rows[rid]["repo"], owner)
            self.assertTrue(pane.startswith("Eureka ") and pane.endswith(" " + rows[rid]["name"]), (pane, rows[rid]["name"]))

    def test_web_eureka_page_rule_without_looks_has_no_false_limit(self):
        runs = [{"arm": a, "task": f"t{t}", "run": 1, "metrics": {"tokens": m + t % 3, "finished": 1}} for t in range(24) for a, m in (("new", 50), ("old", 100))]
        rule = {k: v for k, v in RULE.items() if k not in ("max_runs_per_arm", "looks")}
        cases = {"REQ-1": rule, "REQ-2": dict(rule, max_runs_per_arm=30)}         # with a max only: one look, there
        for rid, r in cases.items():
            self.put(f"eureka/reqs/{rid}/rule.json", r)
            self.put(f"eureka/reqs/{rid}/analysis.json", eureka_analyze.analyze(r, runs))
            self.reqdoc(rid, state="working", rule_sha256="a" * 64)
        rows = self.reqs()
        got = {k: rows[k]["detail"]["rule"] for k in cases}
        self.assertEqual({k: (r["max_runs"], r["looks"], r["min_runs"]) for k, r in got.items()}, {"REQ-1": (None, [], 8), "REQ-2": (30, [30], 8)})
        self.assertEqual(rows["REQ-1"]["detail"]["analysis"]["runs"], 24)
        if NODE is None:
            return
        out = run_node(PJS + "const r = P.normalize({reqs: [%s]}).reqs[0]; return [P.ruleText(r), P.factsOf(r)];" % json.dumps(rows["REQ-1"]))
        self.assertIn("One look, at all runs, with at least 8 per arm.", out[0])
        self.assertNotIn("after 8", out[0])
        self.assertEqual(out[1][0], ["Runs per arm", "24"])
        self.assertNotIn("Next look", [k for k, _ in out[1]])

    def test_web_eureka_page_detail_shows_the_newest_observations(self):
        def lines(a, b, pad=""):
            return "".join(json.dumps({"at": "2026-12-24T10:00:00+0100", "metric": "m", "value": i, "task": pad}) + "\n" for i in range(a, b))
        for rid, text, want, older in (("REQ-1", lines(1, 8), [3, 4, 5, 6, 7], True), ("REQ-2", lines(1, 6), [1, 2, 3, 4, 5], False),
                                       ("REQ-3", lines(1, 8) + "{broken\n[]\n", [3, 4, 5, 6, 7], True),
                                       ("REQ-4", lines(1, 400, "x" * 1000), [395, 396, 397, 398, 399], True)):         # longer than what is read
            self.put(f"eureka/reqs/{rid}/observations.jsonl", text)
            d = self.detail(rid, state="completed", verdict="adopt")
            self.assertEqual(([s["value"] for s in d["seen"]], d["seen_older"]), (want, older), rid)
        d = self.detail("REQ-5", state="completed", verdict="adopt")
        self.assertEqual((d["seen"], d["seen_older"]), ([], False))

    def test_web_eureka_page_detail_garbled_files_never_raise(self):
        for i, bad in enumerate(["[]", "{", '"x"', '{"arms": 5, "primary": [], "looks": 7}', '{"arms": {"new": 1}, "primary": {"vs": {"new": []}}}']):
            rid = f"REQ-{i + 1}"
            for name in ("rule.json", "analysis.json", "result.json", "observations.jsonl"):
                self.put(f"eureka/reqs/{rid}/{name}", bad)
            self.reqdoc(rid, state="completed", rule_sha256="a" * 64, history=7, input="x", ack=[], override=3, blocks={}, decision=5)
        self.assertEqual(len(self.reqs()), 5)


@unittest.skipIf(NODE is None, "node not installed")
class Page(unittest.TestCase):
    def test_web_eureka_page_groups_in_order_and_opens_the_one_in_test(self):
        out = run_node(PJS + """
          const t = await boot([], {reqs: [req(9, {state: "submitted"}), req(8, {}, {rule: RULE, analysis: ANALYSIS}), req(7, {state: "completed", verdict: "adopt", needs_ack: true}, {answered_by: "test"}),
            req(6, {state: "completed", verdict: "reject", ack: {task: null, none: true}}, {answered_by: "reading"})],
            ideas: [{id: "I-1", repo: "/w/mast", project: "mast", text: "idea one", state: "parked", created: "2026-12-22T10:00:00Z"}, {id: "I-2", repo: "/w/mast", project: "mast", text: "gone", state: "dropped"}]});
          const rows = t.by("eu-q");
          return {heads: t.by("eu-gh").map(txt), rows: rows.map((r) => [txt(r.byClass("eu-id")[0]), txt(r.byClass("eu-st")[0])]), on: rows.filter((r) => r.getAttribute("aria-current") === "true").map((r) => txt(r.byClass("eu-id")[0])),
            tags: rows.map((r) => r.tagName), ideas: t.by("eu-idea").map(txt), detail: txt(t.by("eu-detail")[0]), arms: t.by("eu-arm").length};
        """)
        self.assertEqual(out["heads"], ["In work", "Answered, the factory must use it", "Done"])
        self.assertEqual(out["rows"], [["REQ-9", "waits"], ["REQ-8", "testing"], ["REQ-7", "adopt"], ["REQ-6", "rejected"]])
        self.assertEqual((out["on"], out["arms"]), (["REQ-8"], 2))
        self.assertEqual(set(out["tags"]), {"BUTTON"})                       # reachable by keyboard
        self.assertEqual(out["ideas"], ["idea one22 Dec"])
        for s in ("Rule, locked before the first run", "at least 10 % lower than with old", "finished gets no lower", "8 of 16", "run 16", "2 of 6", "$7.40 of $20", "Not decided yet"):
            self.assertIn(s, out["detail"])

    def test_eureka_page_limit_is_per_repository(self):
        out = run_node(PJS + """
          const rows = (n) => Array.from({length: n}, () => ({state: "running", mark: null})), d = {max: 6, memory: {ok: true, why: ""}};
          return [P.headLine(d, rows(7), false), P.headLine(d, rows(3), true)];
        """)
        self.assertEqual(out, [["7 live, at most 6 per repository", "memory ok"], ["3 of 6 live", "memory ok"]])

    def test_web_eureka_page_facts_count_every_run_between_looks(self):
        out = run_node(PJS + """
          const facts = (a) => P.factsOf(P.normalize({reqs: [req(1, {}, {rule: RULE, analysis: a})]}).reqs[0]).slice(0, 2);
          return [facts(Object.assign({}, ANALYSIS, {runs: 12})), facts(Object.assign({}, ANALYSIS, {runs: null})), facts(null)];
        """)
        self.assertEqual(out, [[["Runs per arm", "12 of 16"], ["Next look", "run 16"]], [["Runs per arm", "8 of 16"], ["Next look", "run 16"]],
                               [["Runs per arm", "0 of 16"], ["Next look", "run 8"]]])

    def test_web_eureka_page_queued_or_unseen_worker_is_not_plain_asleep(self):
        out = run_node(PJS + """
          const nap = (live, running) => ({sleep: {until: null, text: "asleep: a run", live, running: running || []}});
          const t = await boot([], {reqs: [req(4, nap("working", ["job"])), req(3, nap("queued")), req(2, nap("unsure")), req(1, nap(null))], ideas: []});
          return t.by("eu-q").map((r) => txt(r.byClass("eu-st")[0]));
        """)
        self.assertEqual(out, ["a test runs", "a test is queued", "worker not seen", "asleep"])

    def test_web_eureka_page_ended_without_answer_is_not_called_answered(self):
        out = run_node(PJS + """
          const wait = {users: [{id: "t-1", title: "Build the queue"}]};
          const t = await boot([], {reqs: [req(5, {state: "completed", verdict: "adopt", needs_ack: true}), req(4, {state: "canceled", needs_ack: true}, wait), req(3, {state: "failed", needs_ack: true}),
            req(2, {state: "rejected", needs_ack: true}), req(1, {state: "canceled", ack: {task: "t-1", none: false}}, wait)], ideas: []}), r = {};
          r.list = t.by("eu-mid")[0].findAll((e) => /eu-gh|eu-q( |$)/.test(e.className)).map((e) => (e.tagName === "H3" ? txt(e) : txt(e.byClass("eu-id")[0])));
          r.answers = t.by("eu-q").map((x, i) => { t.by("eu-q")[i].click(); return txt(t.by("eu-answer")[0]); });
          return r;
        """)
        self.assertEqual(out["list"], ["Answered, the factory must use it", "REQ-5", "Ended without an answer, still to be acknowledged", "REQ-4", "REQ-3", "REQ-2", "Done", "REQ-1"])
        self.assertIn("Must use it: the orchestrator", out["answers"][0])
        for a in out["answers"][1:4]:
            self.assertNotIn("Must use it", a)
            self.assertIn("The orchestrator still has to acknowledge that.", a)
        self.assertIn("Waits for it: Build the queue", out["answers"][1])        # the task stays held until then
        self.assertNotIn("Used by", out["answers"][4])

    def test_web_eureka_page_answer_says_which_step_and_who_uses_it(self):
        out = run_node(PJS + """
          const use = {users: [{id: "t-1", title: "Build the queue"}], result: "# R\\n\\nTake **three**."};
          const t = await boot([], {reqs: [req(3, {state: "completed", verdict: "adopt", needs_ack: true}, Object.assign({answered_by: "reading"}, use)),
            req(2, {state: "completed", verdict: "adopt", ack: {task: "t-1", none: false}}, Object.assign({answered_by: "both", rule: RULE}, use)), req(1, {state: "failed"})], ideas: []});
          const r = [];
          for (const id of ["REQ-3", "REQ-2", "REQ-1"]) { t.by("eu-q").find((x) => txt(x.byClass("eu-id")[0]) === id).click(); r.push([txt(t.by("eu-answer")[0]), t.by("eu-steps")[0].childNodes.map(txt)]); }
          return r;
        """)
        self.assertIn("Answered by reading alone, no test.", out[0][0])
        self.assertIn("Take three.", out[0][0])
        self.assertIn("Must use it: the orchestrator", out[0][0])
        self.assertIn("Build the queue", out[0][0])
        self.assertEqual([re.sub(r"[✓▸] ", "", s) for s in out[0][1]], ["Question (done)", "Reading (done)", "Answer (done)", "Used (now)"])
        self.assertIn("Answered by reading and a test.", out[1][0])
        self.assertIn("Used by: Build the queue", out[1][0])
        self.assertEqual(len(out[1][1]), 6)
        self.assertIn("No answer", out[2][0])

    def test_web_eureka_page_list_and_detail_show_the_whole_name(self):
        out = run_node(PJS + """
          const t = await boot([], {reqs: [req(3, {plan: "P21", name: "P21: REQ-3: title 3 (asleep)"}), req(2, {state: "completed", plan: "P18", name: "P18: ✓ REQ-2: title 2"}), req(1, {state: "completed", plan: "P5"})], ideas: []}), r = [];
          for (let i = 0; i < 3; i++) { t.by("eu-q")[i].click(); r.push([txt(t.by("eu-q")[i].childNodes[0]), txt(t.by("eu-detail")[0].findAll((e) => e.tagName === "H2")[0])]); }
          return r;
        """)
        self.assertEqual(out, [[n, n] for n in ("P21: REQ-3: title 3 (asleep)", "P18: ✓ REQ-2: title 2", "P5: REQ-1: title 1")])

    def test_web_eureka_page_answer_text_is_never_the_repeated_question(self):
        out = run_node(PJS + r"""
          return ["# R\n\nQuestion. Is it?\nMore of it.\n\nReject it.", "# R\n\nBudget used.\n\n## Question\n\nWhich one\n\n## Answer: adopt\n\nTake **b**.", "## Question and answer\n\nIs it so?\n\nYes, it is.",
            "## Tier\n\n|a|b|\n```\ncode\n```\n\nPlain.", "Question. Only that.", ""].map(P.firstText);
        """)
        self.assertEqual(out, ["Reject it.", "Take b.", "Yes, it is.", "Plain.", "Question. Only that.", ""])

    def test_web_eureka_page_escapes_text_and_survives_garbage(self):
        out = run_node(PJS + """
          const x = "<img src=x onerror=1>";
          const t = await boot([], {reqs: [req(1, {title: x, question: x, project: x, state: "completed", verdict: "__proto__", needs_ack: true}, {decision: x, result: x, answered_by: "constructor", evidence: [x], users: [{id: "a", title: x}]}),
            null, 5, {id: "REQ-2"}, {id: "REQ-3", state: "working", detail: {rule: {arms: 5, looks: "x", guardrails: 3}, analysis: {arms: "no"}, users: 1}}], ideas: [null, {id: "I-1", text: x, state: "parked"}]});
          t.by("eu-q").find((r) => /REQ-1/.test(txt(r))).click();
          t.by("eu-more").find((b) => /evidence/.test(txt(b))).click();
          const img = t.host.findAll((e) => e.tagName === "IMG").length, text = txt(t.by("eu-detail")[0]);
          t.by("eu-q").find((r) => /REQ-3/.test(txt(r))).click();
          return {img, text, n: t.by("eu-q").length, bad: P.normalize([]), id: txt(t.by("eu-detail")[0].byClass("eu-id")[0])};
        """)
        self.assertEqual((out["img"], out["n"], out["bad"], out["id"]), (0, 2, None, "REQ-3"))
        self.assertIn("<img src=x onerror=1>", out["text"])
        self.assertIn("Answer: answered", out["text"])

    def test_web_eureka_page_repo_choice_done_list_focus_and_polls(self):
        out = run_node(PJS + """
          const many = []; for (let i = 30; i > 10; i--) many.push(req(i, {state: "completed", verdict: "adopt"}));
          const t = await boot([], {reqs: [req(40), req(41, {repo: "/w/ccb", project: "ccb"}), ...many], ideas: []}), r = {};
          r.few = t.by("eu-q").length; const more = t.by("eu-more").find((b) => txt(b) === "Show 12 more"); more.focus(); more.click();
          r.all = t.by("eu-q").length; r.focus = txt(t.doc.activeElement);
          const sel = t.by("eu-sel")[0]; sel.value = "ccb"; sel.dispatch ? sel.dispatch("change") : sel.fire("change"); await H.settle();
          r.repo = [t.win.location.hash, t.by("eu-q").map((x) => txt(x.byClass("eu-id")[0]))];
          await t.timers.fire(); r.inm = t.log.filter((l) => l.path === "/api/eureka.json").map((l) => l.inm);
          t.askStatus = 500; t.etag = '"b"'; await t.timers.fire();
          r.err = [t.by("eu-err").map(txt).join(""), t.by("eu-q").length];
          t.page.unmount(); const n = t.log.length; await t.timers.fire(); r.after = [t.log.length - n, t.host.childNodes.length, t.doc.off];
          return r;
        """)
        self.assertEqual((out["few"], out["all"], out["focus"]), (10, 22, "Show fewer"))
        self.assertEqual(out["repo"], ["#/eureka/ccb", ["REQ-41"]])
        self.assertEqual(out["inm"], [None, '"a"'])
        self.assertIn("the board answered 500", out["err"][0])
        self.assertEqual(out["err"][1], 1)                                   # the last good list stays
        self.assertEqual(out["after"], [0, 0, ["visibilitychange", "hashchange"]])


if __name__ == "__main__":
    unittest.main()
