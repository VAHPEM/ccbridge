"""Shared by the trial of the local helpers (docs/design/HELPERS.md): the private data folder, the model's door, tokens.

Data, labels and answers live in the private folder (HELPERS_TEST_DIR, default ~/.ccbridge/helpers-test, 0700), never here."""
import http.client
import json
import os
import time
import urllib.error
import urllib.request

DATA = os.environ.get("HELPERS_TEST_DIR") or os.path.expanduser("~/.ccbridge/helpers-test")
DOORS = {"small": "http://127.0.0.1:8016", "big": "http://127.0.0.1:8017"}


def path(*parts):
    folder = DATA
    for part in ("",) + parts[:-1]:     # one level at a time: makedirs gives its mode to the last folder only
        folder = os.path.join(folder, part)
        os.makedirs(folder, mode=0o700, exist_ok=True)
    return os.path.join(DATA, *parts)


def rows(p):
    if not os.path.exists(p):
        return []
    with open(p, encoding="utf-8", errors="replace") as f:
        return [json.loads(line) for line in f if line.strip()]


def write_rows(p, items):
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for r in items:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, p)


def tokens(text):
    """An estimate that is the same for every way compared: 3.2 characters a token (logs and code)."""
    return int(len(text) / 3.2) + 1


def ask(door, messages, schema, max_tokens=400, timeout=60, think=False):
    """One answer as JSON -> (dict or None, seconds, usage, error). Never raises: a helper that fails is 'no answer'."""
    body = {"model": "local", "messages": messages, "temperature": 0, "max_tokens": max_tokens,
            "chat_template_kwargs": {"enable_thinking": think}, "cache_prompt": True,
            "response_format": {"type": "json_schema", "json_schema": {"name": "a", "strict": True, "schema": schema}}}
    if not think:
        body["thinking_budget_tokens"] = 0                              # Gemma 4 E4B thinks in spite of enable_thinking=False, until its answer is cut
    req = urllib.request.Request(DOORS.get(door, door) + "/v1/chat/completions", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    t = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.load(r)
        out = json.loads(d["choices"][0]["message"]["content"])
        return (out if isinstance(out, dict) else None), time.monotonic() - t, d.get("usage") or {}, ""
    except urllib.error.HTTPError as e:
        try:
            why = e.read()[:200]
        except (OSError, http.client.HTTPException):    # the body of the error can be cut off too
            why = b""
        return None, time.monotonic() - t, {}, "http %s %s" % (e.code, why)
    except (OSError, http.client.HTTPException, ValueError, KeyError, IndexError, TypeError) as e:
        return None, time.monotonic() - t, {}, type(e).__name__
