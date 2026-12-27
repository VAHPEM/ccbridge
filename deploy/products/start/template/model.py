"""Asks the model server through the OpenAI-compatible interface. Every call leaves a trace (tracing.py).

MODELS_URL     the server, without /v1 (in the cluster the chart sets it)
MODEL          the model's name; empty: the first one the server lists
MODEL_TIMEOUT  seconds to wait for an answer (60)
PROMPT_FILE    another system prompt than prompt.txt"""
import hashlib
import http.client
import json
import os
import socket
import time
import urllib.error
import urllib.request
from pathlib import Path

import tracing

URL = (os.environ.get("MODELS_URL") or "http://127.0.0.1:8000").rstrip("/")
MODEL = os.environ.get("MODEL", "")
TIMEOUT = float(os.environ.get("MODEL_TIMEOUT") or 60)
# Room for a model that thinks before it answers. A server that does not know `reasoning_effort` ignores it or says so.
SETTINGS = {"max_tokens": 1200, "temperature": 0, "reasoning_effort": "low"}
_prompt = Path(os.environ.get("PROMPT_FILE") or Path(__file__).with_name("prompt.txt")).read_bytes()
PROMPT = _prompt.decode("utf-8")
PROMPT_VERSION = hashlib.sha256(_prompt).hexdigest()[:12]      # any change of the file is another version
_found = ""


class ModelError(Exception):
    def __init__(self, text, status=502):
        super().__init__(text)
        self.status = status
        self.trace_id = ""


def _send(path, body=None):
    try:
        request = urllib.request.Request(URL + path, data=None if body is None else json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=TIMEOUT) as answer:
            return json.loads(answer.read(2000000))
    except urllib.error.HTTPError as error:
        with error:
            said = error.read(300).decode("utf-8", "replace")
        raise ModelError("the model server answered %d: %s" % (error.code, said))
    except (OSError, http.client.HTTPException) as error:
        if isinstance(getattr(error, "reason", error), socket.timeout):
            raise ModelError("the model server did not answer within %g s" % TIMEOUT, 504)
        raise ModelError("the model server is not reachable (MODELS_URL): %s" % getattr(error, "reason", error))
    except ValueError:
        raise ModelError("the model server's answer is not JSON, or MODELS_URL is not an address")


def model_name():
    global _found
    if MODEL or _found:
        return MODEL or _found
    try:
        _found = str(_send("/v1/models")["data"][0]["id"])
    except (KeyError, IndexError, TypeError):
        raise ModelError("the model server lists no model")
    return _found


def chat(system, question, name="answer", version=PROMPT_VERSION, model=""):
    """{"answer", "model", "trace_id"}; a ModelError when there is no answer, traced as well."""
    global _found
    start, said, error = time.time_ns(), {}, None
    messages = [{"role": "system", "content": system}, {"role": "user", "content": question}]
    attributes = {"langfuse.observation.type": "generation", "langfuse.version": version,
                  "langfuse.observation.metadata.prompt_version": version,
                  "langfuse.observation.input": json.dumps(messages, ensure_ascii=False)}
    try:
        model = model or model_name()
        attributes["gen_ai.request.model"] = model
        said = _send("/v1/chat/completions", dict(SETTINGS, model=model, messages=messages))
        usage = said.get("usage") or {}
        attributes["gen_ai.usage.input_tokens"] = usage.get("prompt_tokens")
        attributes["gen_ai.usage.output_tokens"] = usage.get("completion_tokens")
        answer = (said["choices"][0]["message"]["content"] or "").strip()
        if not answer:
            raise ModelError("the model gave no answer (%s)" % said["choices"][0].get("finish_reason"))
        attributes["langfuse.observation.output"] = answer
    except ModelError as failed:
        error = failed
        _found = ""               # the server may serve another model now
    except (KeyError, IndexError, TypeError, AttributeError):
        error = ModelError("the model server's answer cannot be read")
    trace_id = tracing.record(name, start, time.time_ns(), attributes, str(error or ""))
    if error:
        error.trace_id = trace_id
        raise error
    return {"answer": answer, "model": model, "trace_id": trace_id}


def ask(question):
    return dict(chat(PROMPT, question), prompt_version=PROMPT_VERSION)
