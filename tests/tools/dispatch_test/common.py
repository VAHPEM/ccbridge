"""Where the private files lie, and the one way to ask the local model (loopback only, at most 4 requests at once)."""
import json
import os
import pathlib
import threading
import time
import urllib.error
import urllib.request

OUT = pathlib.Path(os.environ.get("DISPATCH_TEST_DIR", "~/.ccbridge/dispatch-test")).expanduser()
URL = "http://127.0.0.1:8000/v1/chat/completions"
MODEL = "meta-models/Muse-Glimmer-1.5-30B-NVFP4"
AT_ONCE = 4
_gate = threading.BoundedSemaphore(AT_ONCE)


def homes():
    """ccbridge's record folders that exist: this machine's, and the one brought over from the machine before it."""
    own = pathlib.Path(os.environ.get("CCBRIDGE_HOME") or "~/.ccbridge").expanduser()
    return [h for h in dict.fromkeys((own, pathlib.Path("~/mac-factory/.ccbridge").expanduser())) if h.is_dir()]


def private(path):
    """A path under OUT whose folders are 0700; refuses anything inside a git checkout."""
    path = OUT / path
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(OUT, 0o700)
    for d in path.resolve().parents:
        if (d / ".git").exists():
            raise SystemExit(f"refused: {path} is inside a repository")
    return path


def read_jsonl(path):
    p = OUT / path
    return [json.loads(x) for x in p.read_text().splitlines() if x.strip()] if p.exists() else []


def write_jsonl(path, rows):
    p = private(path)
    p.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    os.chmod(p, 0o600)


def ask(system, user, schema, effort="low", max_tokens=6000, timeout=60, url=URL):
    """-> {"answer": dict or None, "error", "seconds", "tokens_in", "tokens_out"}. Never raises for what the server does."""
    body = {"model": MODEL, "max_tokens": max_tokens, "temperature": 0, "reasoning_effort": effort,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "response_format": {"type": "json_schema", "json_schema": {"name": "answer", "strict": True, "schema": schema}}}
    req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"})
    out = {"answer": None, "error": None, "seconds": 0, "tokens_in": 0, "tokens_out": 0}
    with _gate:
        t = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                d = json.load(r)
            out["tokens_in"], out["tokens_out"] = d["usage"]["prompt_tokens"], d["usage"]["completion_tokens"]
            a = json.loads(d["choices"][0]["message"]["content"] or "")
            if isinstance(a, dict):
                out["answer"] = a
            else:
                out["error"] = "not an object"
        except (OSError, ValueError, KeyError, IndexError, TypeError) as e:
            out["error"] = f"{type(e).__name__}: {str(e)[:120]}"
        out["seconds"] = round(time.monotonic() - t, 2)
    return out
