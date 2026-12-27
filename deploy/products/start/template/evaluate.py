#!/usr/bin/env python3
"""Asks the questions of questions.json, says which answers are wrong, and ends with 1 below the limit written there.

    python3 evaluate.py                    asks the model directly, with the prompt of this folder (MODELS_URL, model.py)
    python3 evaluate.py --url ADDRESS      asks the running product, with its prompt
    python3 evaluate.py --judge            a model also grades the entries that have `judge` (README.md says why with care)
    python3 evaluate.py --set FILE         another file of questions
    python3 evaluate.py --check            one question, the first, to the product at APP_URL: `check` in deploy/values.yaml

An entry: `ask`, and `exact` (the whole answer; capitals and the last full stop do not count) or `pattern` (a regular
expression found in it, capitals do not count). Ends with 2 when nothing could be measured."""
import argparse
import http.client
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

import model
import tracing


class NoAnswer(Exception):
    pass


def load(path):
    """(limit, entries); a ValueError says what is wrong in the file."""
    said = json.loads(Path(path).read_text(encoding="utf-8"))
    limit, entries = said.get("limit"), said.get("questions")
    if not isinstance(limit, (int, float)) or not 0 < limit <= 1:
        raise ValueError("`limit` is a part of 1, e.g. 0.8")
    if not isinstance(entries, list) or not entries:
        raise ValueError("`questions` is a list with at least one entry")
    for number, entry in enumerate(entries, 1):
        kinds = [kind for kind in ("exact", "pattern") if isinstance(entry.get(kind), str) and entry[kind]]
        if not isinstance(entry.get("ask"), str) or len(kinds) != 1:
            raise ValueError("entry %d needs `ask` and one of `exact`, `pattern`" % number)
        if kinds == ["pattern"]:
            try:
                re.compile(entry["pattern"])
            except re.error as error:
                raise ValueError("entry %d: the pattern is wrong: %s" % (number, error))
    return limit, entries


def right(entry, answer):
    if "exact" in entry:
        def plain(text):
            return text.strip().rstrip(".!").strip().casefold()
        return plain(answer) == plain(entry["exact"])
    return re.search(entry["pattern"], answer, re.IGNORECASE) is not None


def judge(entry, answer):
    system = "You grade an answer against a rule. Reply with one word: yes when the answer follows the rule, else no."
    said = model.chat(system, "Rule: %s\nQuestion: %s\nAnswer: %s" % (entry["judge"], entry["ask"], answer),
                      name="judge", version="judge", model=os.environ.get("JUDGE_MODEL", ""))
    return said["answer"].strip().casefold().startswith("yes")


def from_product(url, question):
    request = urllib.request.Request(url.rstrip("/") + "/ask", data=json.dumps({"question": question}).encode(),
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=model.TIMEOUT + 5) as reply:
            return json.load(reply)
    except urllib.error.HTTPError as error:
        with error:
            said = error.read(300).decode("utf-8", "replace")
        raise NoAnswer("the product answered %d: %s" % (error.code, said))
    except (OSError, ValueError, http.client.HTTPException) as error:
        raise NoAnswer("the product did not answer: %s" % error)


def measure(entries, url="", judged=False):
    """(number right, number answered, prompt versions seen); prints the wrong ones."""
    good, answered, versions = 0, 0, set()
    for entry in entries:
        try:
            said = from_product(url, entry["ask"]) if url else model.ask(entry["ask"])
            answer = str(said["answer"])
            versions.add("%s, model %s" % (said.get("prompt_version"), said.get("model")))
            answered += 1
            wrong = "" if right(entry, answer) else "expected %s %r" % (
                ("exact", entry["exact"]) if "exact" in entry else ("pattern", entry["pattern"]))
            if not wrong and judged and entry.get("judge") and not judge(entry, answer):
                wrong = "the judge says no to: %s" % entry["judge"]
        except (NoAnswer, model.ModelError, KeyError, TypeError) as error:
            answer, wrong = "", str(error)
        if wrong:
            print("WRONG: %s\n  %s\n  answer: %r" % (entry["ask"], wrong, answer[:300]))
        else:
            good += 1
    return good, answered, versions


def main(words=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url")
    parser.add_argument("--judge", action="store_true")
    parser.add_argument("--set", dest="path", default=str(Path(__file__).with_name("questions.json")))
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(words)
    if args.url == "":      # an unset variable: not the same as no --url, which asks the model
        print("--url is empty: give the product's address", file=sys.stderr)
        return 2
    try:
        limit, entries = load(args.path)
    except (OSError, ValueError, AttributeError) as error:
        print("%s: %s" % (args.path, error), file=sys.stderr)
        return 2
    if args.check:
        args.url = args.url or os.environ.get("APP_URL", "")
        if not args.url:
            print("--check asks the running product: set APP_URL", file=sys.stderr)
            return 2
        entries, limit = entries[:1], 1
    good, answered, versions = measure(entries, args.url, args.judge)
    tracing.flush()
    share = good / len(entries)
    print("%d of %d right (%.2f), limit %.2f; prompt %s" % (good, len(entries), share, limit,
                                                           " / ".join(sorted(versions)) or "not seen"))
    if not answered:
        print("nothing answered, so nothing was measured", file=sys.stderr)
        return 2
    return 0 if share >= limit else 1


if __name__ == "__main__":
    sys.exit(main())
