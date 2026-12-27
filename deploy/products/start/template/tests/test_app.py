import hashlib
import json
import socket
import threading
import time
import unittest

from standin import PROMPT, Case, answers, fetch, free_port

VERSION = hashlib.sha256(PROMPT.encode()).hexdigest()[:12]
NOWHERE = "http://127.0.0.1:%d" % free_port()


class TestProduct(Case):
    def test_answer_and_trace_with_prompt_version_model_tokens_and_time(self):
        model, collector = self.stand_in(answers), self.stand_in(lambda path, body: (200, {}))
        url = self.start(self.env(model.url, collector.url))
        status, said = fetch(url + "/ask", "colour?")
        self.assertEqual(200, status, said)
        self.assertEqual(("The shop is green.", VERSION, "stand-in-1"),
                         (said["answer"], said["prompt_version"], said["model"]))
        self.wait_for(collector.spans)
        span = collector.spans()[0]
        self.assertEqual(("/v1/traces", "demo", said["trace_id"]), (span["path"], span["service"], span["traceId"]))
        found = span["attributes"]
        self.assertEqual(VERSION, found["langfuse.observation.metadata.prompt_version"])
        self.assertEqual(VERSION, found["langfuse.version"])
        self.assertEqual("stand-in-1", found["gen_ai.request.model"])
        self.assertEqual(("31", "7"), (found["gen_ai.usage.input_tokens"], found["gen_ai.usage.output_tokens"]))
        self.assertEqual("The shop is green.", found["langfuse.observation.output"])
        self.assertIn("colour?", found["langfuse.observation.input"])
        self.assertLess(int(span["startTimeUnixNano"]), int(span["endTimeUnixNano"]))

    def test_answers_when_the_collector_is_away(self):
        url = self.start(self.env(self.stand_in(answers).url, NOWHERE))
        for _ in range(3):
            self.assertEqual(200, fetch(url + "/ask", "price?")[0])
        self.wait_for(lambda: "traces dropped" in (self.folder / "app.log").read_text())

    def test_answers_when_the_collector_takes_the_call_and_says_nothing(self):
        with socket.socket() as silent:
            silent.bind(("127.0.0.1", 0))
            silent.listen(8)
            url = self.start(self.env(self.stand_in(answers).url, "http://127.0.0.1:%d" % silent.getsockname()[1]))
            start = time.monotonic()
            for _ in range(3):
                self.assertEqual(200, fetch(url + "/ask", "price?")[0])
            self.assertLess(time.monotonic() - start, 8)      # the collector is given up after 10 s, by another thread

    def test_a_model_that_is_away_gives_a_clear_error_and_the_product_stays(self):
        collector = self.stand_in(lambda path, body: (200, {}))
        url = self.start(self.env(NOWHERE, collector.url))
        for _ in range(2):
            status, said = fetch(url + "/ask", "colour?")
            self.assertEqual(502, status)
            self.assertIn("not reachable", said["error"])
        self.assertEqual(200, fetch(url + "/healthz")[0])
        self.wait_for(collector.spans)
        self.assertEqual(2, collector.spans()[0]["status"]["code"])

    def test_a_model_that_is_too_slow_is_given_up(self):
        stop = threading.Event()
        self.addCleanup(stop.set)
        model = self.stand_in(lambda path, body: (stop.wait(10), answers(path, body))[1])
        url = self.start(self.env(model.url, MODEL="m", MODEL_TIMEOUT="0.5"))
        status, said = fetch(url + "/ask", "colour?")
        self.assertEqual(504, status, said)
        self.assertIn("within 0.5 s", said["error"])

    def test_a_model_that_answers_wrongly_formed_gives_a_clear_error(self):
        for code, body in ((500, b"broken"), (200, b"<html>"), (200, {}), (200, {"choices": []}), (200, []),
                           (200, {"choices": [{"message": {"content": None}, "finish_reason": "length"}]})):
            model = self.stand_in(lambda path, sent, code=code, body=body: (code, body))
            url = self.start(self.env(model.url, MODEL="m"))
            status, said = fetch(url + "/ask", "colour?")
            self.assertEqual(502, status, (body, said))
            self.assertIn("model", said["error"])

    def test_an_address_of_the_model_without_http_is_an_error_and_not_a_crash(self):
        url = self.start(self.env("models:8000", MODEL="m"))
        status, said = fetch(url + "/ask", "colour?")
        self.assertEqual(502, status, said)
        self.assertIn("MODELS_URL", said["error"])

    def test_a_question_under_way_is_answered_when_the_product_is_ended(self):
        go = threading.Event()
        self.addCleanup(go.set)
        model = self.stand_in(lambda path, body: (go.wait(10), answers(path, body))[1])
        url = self.start(self.env(model.url, MODEL="m"))
        first = []
        thread = threading.Thread(target=lambda: first.append(fetch(url + "/ask", "colour?")[0]))
        thread.start()
        self.wait_for(lambda: model.seen)
        self.process.terminate()
        time.sleep(0.3)
        go.set()
        thread.join(20)
        self.assertEqual([200], first)
        self.assertEqual(0, self.process.wait(20))

    def test_requests_that_are_not_a_question_are_refused(self):
        model = self.stand_in(answers)
        url = self.start(self.env(model.url))
        for data in (b"", b"[]", b"no json", b'{"question": 1}', b'{"question": " "}', b'{"question": "\\ud800"}',
                     json.dumps({"question": "x" * 2001}).encode()):
            self.assertEqual(400, fetch(url + "/ask", data=data)[0], data)
        self.assertEqual(413, fetch(url + "/ask", data=b" " * 20000)[0])
        self.assertEqual(415, fetch(url + "/ask", data=b"{}", kind="text/plain")[0])
        self.assertEqual(404, fetch(url + "/other")[0])
        self.assertIn("curl", fetch(url + "/")[1])
        self.assertEqual([], model.seen)

    def test_a_bad_request_line_is_answered_and_logged_as_a_line_of_json(self):
        url = self.start(self.env(self.stand_in(answers).url))
        port = int(url.rsplit(":", 1)[1])
        for sent, code in ((b"GARBAGE\r\n\r\n", b"400"), (b"GET /" + b"x" * 65536 + b" HTTP/1.0\r\n\r\n", b"414")):
            with socket.create_connection(("127.0.0.1", port), timeout=20) as one:
                one.sendall(sent)
                self.assertIn(code, one.makefile("rb").read())     # no status line for a request without a version
        log = (self.folder / "app.log").read_text()
        self.assertNotIn("Traceback", log)
        for line in log.splitlines():
            self.assertIn("msg", json.loads(line))

    def test_more_questions_at_once_than_allowed_are_told_to_come_back(self):
        go = threading.Event()
        self.addCleanup(go.set)
        model = self.stand_in(lambda path, body: (go.wait(10), answers(path, body))[1])
        url = self.start(self.env(model.url, MODEL="m", MAX_AT_ONCE="1"))
        first = []
        thread = threading.Thread(target=lambda: first.append(fetch(url + "/ask", "colour?")[0]))
        thread.start()
        self.wait_for(lambda: model.seen)
        self.assertEqual(503, fetch(url + "/ask", "colour?")[0])
        go.set()
        thread.join(20)
        self.assertEqual([200], first)
        self.assertEqual(200, fetch(url + "/ask", "colour?")[0])


if __name__ == "__main__":
    unittest.main()
