#!/usr/bin/env python3
"""The decider test: a local model reads a finished task's spec and checklist and says which model should get it. The
task's record says what it needed, as far as a record can.

  decider.py collect --tasks DIR [--tasks DIR ...] --out items.json [--max 30]     (the jobs: DIR/../jobs)
  decider.py ask --model LABEL --url http://127.0.0.1:8000 --items items.json --out DIR [--times 3]
  decider.py score --items items.json --out DIR

What a record can tell (`needed`), with one bar for both models: rework is every reopened, rejected or
added problem, and HEAVY of them mean that the task was hard.
  Sonnet, less rework than that: `sonnet`.   Sonnet with heavy rework, or a stronger model took over: `opus`.
  Opus with heavy rework: `opus`.            Opus, less rework than that: `unknown`, Sonnet was never tried.
Unknown tasks are counted twice, once as if Sonnet had been enough and once as if not: the cost is a range, never one
invented number. The tasks asked are drawn evenly from these four groups and weighted back to how often each occurs."""
import argparse
import concurrent.futures as cf
import json
import pathlib
import re
import socket
import statistics
import sys
import time
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import dossier  # noqa: E402

LADDER = ("sonnet", "opus")
HEAVY = 3
# The lines ccbridge writes in decisions.md; `reject problem` is a proposal that was declined: nothing was done again.
REWORK = re.compile(r"^## .*· (reopen|reject(?! problem)|problem add) ", re.M | re.I)
SCHEMA = {"type": "object", "additionalProperties": False, "required": ["why", "kind", "model"], "properties": {
    "why": {"type": "string", "maxLength": 300},
    "kind": {"type": "string", "enum": ["mechanical", "feature", "bug", "design", "security", "research"]},
    "model": {"type": "string", "enum": list(LADDER)}}}
ASK = """You hand out programming tasks to coding agents. Two models are available:
- sonnet: cheap. Reliable when the work is mechanical or clearly laid out.
- opus: about {ratio:.1f} times the cost. For design, security, concurrency, unclear causes, many interacting parts.
If a model fails a task, its cost is lost and the stronger model has to do the task after it. A stronger model than
needed wastes the difference. Choose the model with the lowest expected cost for this task.
Think briefly. Answer with one JSON object and nothing else: {{"why": one sentence, "kind": one of {kinds}, "model": "sonnet" or "opus"}}.

# Task
{spec}

# Checklist
{checklist}"""


def load(path):
    try:
        return json.loads(pathlib.Path(path).read_text())
    except (OSError, ValueError):
        return {}


def text(path):
    try:
        return pathlib.Path(path).read_text(errors="replace")
    except OSError:
        return ""


def clean(s):
    """Lines that name a model or a price would give the answer away."""
    return "\n".join(x for x in s.splitlines() if not re.search(r"\b(sonnet|opus|haiku|fable|--model)\b", x, re.I))


def needed(models, rework):
    if "sonnet" in models and set(models) - {"sonnet"}:
        return "opus"
    if rework >= HEAVY:
        return "opus"
    return "sonnet" if set(models) == {"sonnet"} else "unknown"


def record(d, jobs):
    t = dossier.data(d)
    if t.get("mode") != "beacon" or t.get("status") != "done" or t.get("review_of") or not t.get("merged"):
        return None
    spec = dossier.text(d, "spec.md")
    if len(spec.split()) < 40:
        return None
    usd, models = 0.0, []
    for j in t.get("jobs") or []:
        r, m = load(jobs / j / "result.json"), load(jobs / j / "meta.json")
        usd += r.get("cost_usd") or 0
        models.append(m.get("model") or t.get("model") or "opus")
    rework = len(REWORK.findall(dossier.text(d, "decisions.md")))
    models = ["sonnet" if "sonnet" in m else "opus" for m in models] or [t.get("model") or "opus"]
    return {"id": d.name, "repo": pathlib.PurePath(t.get("repo") or "").name, "spec": clean(spec)[:12000],
            "checklist": clean(dossier.text(d, "checklist.md"))[:5000], "models": sorted(set(models)), "jobs": len(models),
            "rework": rework, "usd": round(usd, 4), "needed": needed(models, rework),
            "today": "sonnet" if models[0] == "sonnet" else "opus"}


def collect(a):
    tops = [pathlib.Path(t).expanduser() for t in a.tasks]
    rows = [r for top in tops for d in top.iterdir() if d.is_dir() if (r := record(d, top.parent / "jobs"))]
    rows.sort(key=lambda r: r["id"])                # ids start with the date
    groups = {}
    for r in rows:
        groups.setdefault((r["today"], r["needed"]), []).append(r)
    size, picked = {g: len(v) for g, v in groups.items()}, []       # evenly from the groups, the newest first
    while len(picked) < a.max and any(groups.values()):
        for g in sorted(groups):
            if groups[g] and len(picked) < a.max:
                picked.append(groups[g].pop())
    taken = [(r["today"], r["needed"]) for r in picked]
    for r, g in zip(picked, taken):
        r["weight"] = size[g] / taken.count(g)
    costs = {m: statistics.median(c) if (c := [r["usd"] for r in rows if r["models"] == [m] and r["usd"]]) else None
             for m in LADDER}
    pathlib.Path(a.out).write_text(json.dumps({"costs_usd": costs, "found": len(rows), "items": picked}, indent=1))
    print(f"{len(rows)} finished tasks, {len(picked)} taken; median cost {costs}; needed:",
          {f"{t} then, {n} needed": f"{taken.count((t, n))} of {size[t, n]}" for t, n in sorted(size)})


def parsed(content):
    """The card in an answer, None when it is none. The schema is sent, but vLLM does not hold every model to it while it
    reasons (Muse Glimmer 1.5: values outside the lists came back), so it is checked here."""
    m = re.search(r"\{.*\}", content or "", re.S)
    try:
        c = json.loads(m.group()) if m else None
    except ValueError:
        return None
    return c if isinstance(c, dict) and c.get("model") in LADDER else None


def card(url, name, item, ratio, timeout=300, llama=False):
    """-> (the card or None, seconds, output tokens)"""
    body = {"model": name, "max_tokens": 6000, "reasoning_effort": "low",
            **({"response_format": {"type": "json_schema", "json_schema": {"name": "card", "schema": SCHEMA}}} if llama
               else {"structured_outputs": {"json": SCHEMA}}),
            "messages": [{"role": "user", "content": ASK.format(ratio=ratio, kinds=", ".join(SCHEMA["properties"]["kind"]["enum"]), spec=item["spec"],
                                                                 checklist=item["checklist"])}]}
    req = urllib.request.Request(url + "/v1/chat/completions", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            ans = json.load(r)
    except (TimeoutError, socket.timeout):          # no card in time (two classes up to Python 3.9); a server that is
        # gone still ends the part
        return None, time.monotonic() - t0, None
    took = time.monotonic() - t0
    c = parsed(ans["choices"][0]["message"].get("content"))
    return c, took, (ans.get("usage") or {}).get("completion_tokens")


def ratio_of(data):
    c = data["costs_usd"]
    return c["opus"] / c["sonnet"] if c.get("opus") and c.get("sonnet") else 5.0


def ask(a):
    data, out = load(a.items), pathlib.Path(a.out) / "decider.jsonl"
    done = {(r["model"], r["id"], r["n"]) for r in map(json.loads, text(out).splitlines())}
    with urllib.request.urlopen(a.url + "/v1/models", timeout=10) as r:
        served = json.load(r)["data"][0]
    name, llama = served["id"], served.get("owned_by") == "llamacpp"
    todo = [(i, n) for n in range(1, a.times + 1) for i in data["items"] if (a.model, i["id"], n) not in done]

    def one(x):
        i, n = x
        c, took, tokens = card(a.url, name, i, ratio_of(data), llama=llama)
        return {"model": a.model, "id": i["id"], "n": n, "choice": (c or {}).get("model"), "card": c,
                "seconds": round(took, 2), "tokens": tokens}
    with cf.ThreadPoolExecutor(a.at_once) as ex, out.open("a") as f:
        for row in ex.map(one, todo):
            f.write(json.dumps(row) + "\n")
            f.flush()
    print(f"{a.model}: {len(todo)} cards written")


def cost(choice, need, costs):
    """What the choice costs beyond the model that was needed: the failed try, or the difference."""
    if choice == need:
        return 0.0
    if LADDER.index(choice) < LADDER.index(need):
        return costs[choice]                        # lost; then the stronger one does it
    return costs[choice] - costs[need]


def mean(pairs):
    """The weighted mean of (value, weight) pairs."""
    pairs = list(pairs)
    return sum(v * w for v, w in pairs) / sum(w for _, w in pairs)


def score(data, rows, ratio=None):
    """-> one line per decider and simple rule: extra cost per task in Sonnet tasks, low and high (the unknown tasks
    both ways). ratio: what an Opus task costs in Sonnet tasks (default: the medians of the records)."""
    items, ratio = {i["id"]: i for i in data["items"]}, ratio or ratio_of(data)
    costs = {"sonnet": 1.0, "opus": ratio}
    choices = {"always opus": {i: ["opus"] for i in items}, "today's rule": {i: [v["today"]] for i, v in items.items()},
               "always sonnet first": {i: ["sonnet"] for i in items}}       # what a decider that never says opus gets
    extra = {}
    for r in rows:
        if r["id"] in items:
            choices.setdefault(r["model"], {}).setdefault(r["id"], []).append(r["choice"] or "opus")   # no card: opus
            extra.setdefault(r["model"], []).append(r)
    out = []
    for who, by in choices.items():
        ends = []
        for guess in LADDER:
            ends.append(mean((statistics.mean(cost(c, guess if items[i]["needed"] == "unknown" else items[i]["needed"],
                                                   costs) for c in cs), items[i].get("weight", 1)) for i, cs in by.items()))
        known = [(statistics.mean(cost(c, items[i]["needed"], costs) for c in cs), items[i].get("weight", 1))
                 for i, cs in by.items() if items[i]["needed"] != "unknown"]
        row = {"who": who, "tasks": len(by), "cost_low": round(min(ends), 3), "cost_high": round(max(ends), 3),
               "cost_known_only": round(mean(known), 3) if known else None,
               "sonnet_share": round(mean((statistics.mean(c == "sonnet" for c in cs), items[i].get("weight", 1))
                                          for i, cs in by.items()), 3)}
        if who in extra:
            row.update(changed=round(statistics.mean(len(set(cs)) > 1 for cs in by.values()), 3),
                       seconds=round(statistics.median(r["seconds"] for r in extra[who]), 1),
                       no_card=sum(r["choice"] is None for r in extra[who]))
        out.append(row)
    return out


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("what", choices=("collect", "ask", "score"))
    p.add_argument("--tasks", action="append")
    p.add_argument("--max", type=int, default=30)
    p.add_argument("--items", default="items.json")
    p.add_argument("--out", required=True)
    p.add_argument("--model")
    p.add_argument("--url", default="http://127.0.0.1:8000")
    p.add_argument("--times", type=int, default=3)
    p.add_argument("--at-once", type=int, default=1)
    p.add_argument("--ratio", type=float, help="score with this cost of Opus in Sonnet tasks")
    a = p.parse_args(argv)
    if a.what == "collect":
        a.tasks = a.tasks or ["~/.ccbridge/tasks"]
        collect(a)
    elif a.what == "ask":
        if not a.model:
            p.error("ask needs --model LABEL")
        ask(a)
    else:
        for row in score(load(a.items), [json.loads(x) for x in text(pathlib.Path(a.out) / "decider.jsonl").splitlines()],
                         a.ratio):
            print(json.dumps(row))


if __name__ == "__main__":
    main()
