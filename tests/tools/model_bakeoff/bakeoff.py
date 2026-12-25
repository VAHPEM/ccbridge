#!/usr/bin/env python3
"""Tries local models, one per card at the same time, and puts the everyday server back at the end.

  bakeoff.py run --out DIR [--model LABEL ...] [--part speed --part decider --part builder] [--items items.json]
  bakeoff.py restore --out DIR         only puts the everyday server back (after a kill -9 or a power cut)
  bakeoff.py report --out DIR          the tables from what is there

A model is an entry of models.json: another one needs one more entry there. `gpu` is its card: the models of one card
run one after the other, the cards at the same time. `container` names a server that exists (started and stopped, never
changed); the others run as containers `trial-<label>` on 127.0.0.1, ports 8010 to 8019, and are removed. `builder` starts Claude Code: run that part from a shell that may do so, not from a worker. Everything can
be stopped and started again; what has its line in DIR is not repeated.

An entry with `claude` is no server but Claude Code's own model, on the plan of whoever starts it; it is only run when named:
  bakeoff.py run --out DIR --part builder --model sonnet
No card, no container is touched. Each run starts only when the login lives for its 20 minutes and 10 more. Stop with
Ctrl-C (or SIGTERM), go on with the same command; what a refused login, a used-up limit or an overload ended is repeated."""
import argparse
import concurrent.futures as cf
import fcntl
import json
import os
import pathlib
import signal
import statistics
import subprocess
import sys
import threading
import time
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import decider  # noqa: E402
import run_builder  # noqa: E402
import streams  # noqa: E402

HERE = pathlib.Path(__file__).resolve().parent
EVERYDAY = "support-llm"
PARTS = ("speed", "decider", "builder")
LOAD_S = 1800
LONGEST = 45                # minutes per run for the slowest model
ROOM_CPUS = "0-7,16-23"     # the builders' sessions and tests; the servers' cores are in models.json


def read_models():
    models = json.loads((HERE / "models.json").read_text())
    home = next(m["gpu"] for m in models.values() if m.get("container") == EVERYDAY)
    for m in models.values():
        m["everyday_card"] = m.get("gpu") == home
    return models


def on_the_plan(models):
    """The entries that are Claude Code's own models: no server, no card."""
    return {k for k, m in models.items() if "claude" in m}


def sh(*a, check=True):
    p = subprocess.run(a, capture_output=True, text=True)
    if check and p.returncode:
        raise RuntimeError(f"{' '.join(a[:3])}: {p.stderr.strip()[-600:]}")
    return p.stdout.strip()


def say(text):
    print(time.strftime("%H:%M:%S"), text, flush=True)


# --- servers -------------------------------------------------------------------------------------------------------
def gpu_of(name):
    for line in sh("nvidia-smi", "--query-gpu=index,uuid,name", "--format=csv,noheader").splitlines():
        i, uuid, full = (x.strip() for x in line.split(",", 2))
        if name in full:
            return i, uuid
    raise SystemExit(f"no card named {name}")


def settings(container):
    """What must be the same before and after: image, command, environment, host settings."""
    d = json.loads(sh("docker", "inspect", container))[0]
    return {k: d[k] for k in ("Id", "Image", "Path", "Args", "HostConfig")} | {
        "Env": d["Config"]["Env"], "Cmd": d["Config"]["Cmd"], "Entrypoint": d["Config"]["Entrypoint"]}


def running(container):
    return sh("docker", "inspect", "-f", "{{.State.Running}}", container, check=False) == "true"


def wait_ready(url, container, limit=LOAD_S):
    t0 = time.monotonic()
    while time.monotonic() - t0 < limit:
        if run_builder.up(url):
            return time.monotonic() - t0
        if not running(container):
            raise RuntimeError(f"{container} ended while loading:\n" + sh_logs(container))
        time.sleep(2)
    raise RuntimeError(f"{container} not ready after {limit} s:\n" + sh_logs(container))


def sh_logs(container, lines=40):
    p = subprocess.run(["docker", "logs", "--tail", str(lines), container], capture_output=True, text=True)
    return (p.stdout + p.stderr)[-5000:]


def template_with(alias, repo, cache):
    """The model's own chat template that takes a reasoning effort it does not know (Claude Code sends "high") as another."""
    found = sorted(pathlib.Path(cache, "hub", "models--" + repo.replace("/", "--"), "snapshots").glob("*/chat_template.jinja"))
    if not found:
        raise RuntimeError(f"{repo}: no chat template in {cache}")
    lines = [f"{{%- if reasoning_effort is defined and reasoning_effort == '{a}' %}}{{%- set reasoning_effort = '{b}' %}}"
             "{%- endif %}" for a, b in alias.items()]
    return "".join(lines) + found[-1].read_text()


def docker_run(label, m):
    pin = ["--cpuset-cpus", m["cpus"]] if m.get("cpus") else []
    if "folder" in m:                                           # llama.cpp: GGUF files in a folder of ours
        return ["docker", "run", "-d", "--name", f"trial-{label}", "--device", f"nvidia.com/gpu={gpu_of(m['gpu'])[1]}",
                "-p", f"127.0.0.1:{m['port']}:8000", "-v", f"{os.path.expanduser(m['folder'])}:/models:ro", *pin,
                *m.get("docker", []), m["image"], *m["args"]]
    cache = os.path.expanduser(m.get("cache", "~/.cache/huggingface"))
    kernels = os.path.expanduser("~/.cache/model-bakeoff")      # compiled once per card, minutes each time otherwise
    os.makedirs(kernels, exist_ok=True)
    args = list(m["args"])
    if m.get("effort_alias"):
        pathlib.Path(kernels, f"{label}.jinja").write_text(template_with(m["effort_alias"], m["repo"], cache))
        args += ["--chat-template", f"/root/.cache/{label}.jinja"]
    return ["docker", "run", "-d", "--name", f"trial-{label}", "--device", f"nvidia.com/gpu={gpu_of(m['gpu'])[1]}",
            "--ipc", "host", *pin, "-p", f"127.0.0.1:{m['port']}:8000", "-v", f"{kernels}:/root/.cache",
            "-v", f"{cache}:/root/.cache/huggingface",
            "-e", "HF_HUB_OFFLINE=1", *m.get("docker", []), m["image"], *m.get("entry", []), m["repo"], *args]


def remove_trials(models, only=None):
    for label, m in models.items():
        if only and label != only:
            continue
        if "container" not in m:
            sh("docker", "rm", "-f", f"trial-{label}", check=False)


def pin(container, cpus):
    """The running server's threads on these cores, until it is started again; its settings stay as they are."""
    sh("docker", "exec", container, "sh", "-c", f"for p in /proc/[0-9]*; do taskset -acp {cpus} ${{p#/proc/}}; done",
       check=False)


def restore(models, before, out=None):
    """The everyday server runs again and is the one it was. -> True when so."""
    label, m = next((k, v) for k, v in models.items() if v.get("container") == EVERYDAY)
    remove_trials({k: v for k, v in models.items() if v["gpu"] == m["gpu"]})
    if running(EVERYDAY):
        pin(EVERYDAY, f"0-{os.cpu_count() - 1}")
        wait_ready(f"http://127.0.0.1:{m['port']}", EVERYDAY)
    else:
        sh("docker", "start", EVERYDAY)
        load = wait_ready(f"http://127.0.0.1:{m['port']}", EVERYDAY)
        if out:
            (out / "everyday-load.json").write_text(json.dumps({label: round(load)}))
    same = settings(EVERYDAY) == before
    say(f"{EVERYDAY} answers again, its settings are {'unchanged' if same else 'NOT THE SAME'}")
    return same


def start(label, m):
    """-> seconds until it answered; None for a server that was already up."""
    if "container" in m:
        was = running(m["container"])
        if not was:
            sh("docker", "start", m["container"])
        load = wait_ready(f"http://127.0.0.1:{m['port']}", m["container"])
        if m.get("cpus"):
            pin(m["container"], m["cpus"])
        return None if was else load
    if not 8010 <= m["port"] <= 8019:
        raise SystemExit(f"{label}: trial servers use ports 8010 to 8019")
    if m["everyday_card"] and running(EVERYDAY):
        sh("docker", "stop", "-t", "60", EVERYDAY)
    sh("docker", "rm", "-f", f"trial-{label}", check=False)
    sh(*docker_run(label, m))
    return wait_ready(f"http://127.0.0.1:{m['port']}", f"trial-{label}")


# --- speed ---------------------------------------------------------------------------------------------------------
class Watts:
    def __init__(self, gpu):
        self.gpu, self.rows, self._end = gpu, [], threading.Event()

    def __enter__(self):
        self._t = threading.Thread(target=self._run, daemon=True)
        self._t.start()
        return self

    def _run(self):
        while not self._end.wait(0.5):
            out = sh("nvidia-smi", "-i", self.gpu, "--query-gpu=power.draw,memory.used", "--format=csv,noheader,nounits",
                     check=False)
            try:
                self.rows.append([float(x) for x in out.split(",")])
            except ValueError:
                pass

    def __exit__(self, *a):
        self._end.set()
        self._t.join(5)

    def result(self):
        return {"watts": round(statistics.mean(r[0] for r in self.rows)) if self.rows else None,
                "memory_mib": int(max(r[1] for r in self.rows)) if self.rows else None}


def generate(url, name, prompt, tokens):
    """-> (seconds to the first token, seconds from there to the end, tokens)"""
    body = {"model": name, "prompt": prompt, "max_tokens": tokens, "ignore_eos": True, "temperature": 0.7, "stream": True,
            "stream_options": {"include_usage": True}}
    req = urllib.request.Request(url + "/v1/completions", json.dumps(body).encode(), {"Content-Type": "application/json"})
    t0, first, made = time.monotonic(), None, 0
    with urllib.request.urlopen(req, timeout=900) as r:
        for line in r:
            if line.startswith(b"data: {"):
                e = json.loads(line[6:])
                if e.get("choices") and first is None:
                    first = time.monotonic()
                made = (e.get("usage") or {}).get("completion_tokens") or made
    end = time.monotonic()
    return (first or end) - t0, end - (first or end), made


def code_text(chars, mark):
    """Python source of this repository, different at its very start for every `mark` (no prefix cache)."""
    src = "".join(p.read_text(errors="replace") for p in sorted((HERE.parents[2] / "ccbridge").glob("*.py"))[:60])
    return f"# reading {mark}\n" + src[:chars] + "\n\n# A long explanation of the code above, then a rewrite of it:\n"


def speed(url, gpu, at_once=4, tokens=768):
    name, _ = run_builder.served(url)
    generate(url, name, code_text(4000, "warm-up"), 64)
    with Watts(gpu) as w1:
        alone = [generate(url, name, code_text(6000, f"alone {i} {time.time_ns()}"), tokens) for i in range(3)]
    with Watts(gpu) as w4, cf.ThreadPoolExecutor(4) as ex:
        t0 = time.monotonic()
        four = list(ex.map(lambda i: generate(url, name, code_text(6000, f"four {i} {time.time_ns()}"), tokens), range(4)))
        wall = time.monotonic() - t0
    each = statistics.median(n / s for _, s, n in four)
    if at_once != 4:
        with cf.ThreadPoolExecutor(at_once) as ex:
            some = list(ex.map(lambda i: generate(url, name, code_text(6000, f"some {i} {time.time_ns()}"), tokens),
                               range(at_once)))
        each = statistics.median(n / s for _, s, n in some)
    long = generate(url, name, code_text(90_000, f"long {time.time_ns()}"), 8)
    return {"tok_s_alone": round(statistics.median(n / s for _, s, n in alone), 1),
            "tok_s_four_total": round(sum(n for *_, n in four) / wall, 1),
            "tok_s_four_each": round(statistics.median(n / s for _, s, n in four), 1),
            "at_once": at_once, "tok_s_each_in_the_runs": round(each, 1),
            "first_token_s": round(statistics.median(f for f, *_ in alone), 2),
            "first_token_90k_chars_s": round(long[0], 2), "watts_alone": w1.result()["watts"],
            "watts_four": w4.result()["watts"], "memory_mib": w4.result()["memory_mib"]}


# --- all of it -----------------------------------------------------------------------------------------------------
def rows_of(path):
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()] if path.exists() else []


def todo_of(label, parts, out, items, runs):
    """The parts that still lack a line."""
    need = []
    if "speed" in parts and not any(r["model"] == label for r in rows_of(out / "speed.jsonl")):
        need.append("speed")
    if "decider" in parts and items:
        have = {(r["id"], r["n"]) for r in rows_of(out / "decider.jsonl") if r["model"] == label}
        if len(have) < 3 * len(json.loads(items.read_text())["items"]):
            need.append("decider")
    if "builder" in parts:
        done = {x[1:] for x in run_builder.done_rows(out / "builder.jsonl") if x[0] == label}
        if len(done) < runs * len(run_builder.tasks()):
            need.append("builder")
    return need


def one_model(label, m, parts, out, items, runs):
    say(f"{label}: loading")
    load = start(label, m)
    url, gpu = f"http://127.0.0.1:{m['port']}", gpu_of(m["gpu"])[0]
    say(f"{label}: " + ("was already up" if load is None else f"answers after {load:.0f} s"))
    if "speed" in parts:
        row = {"model": label, "card": m["gpu"], "load_s": load and round(load), **speed(url, gpu, m.get("at_once", 4))}
        with (out / "speed.jsonl").open("a") as f:
            f.write(json.dumps(row) + "\n")
        say(json.dumps(row))
    if "decider" in parts:
        decider.main(["ask", "--model", label, "--url", url, "--items", str(items), "--out", str(out)])
    if "builder" in parts:
        limit = json.loads((out / "limits.json").read_text())[label]
        if run_builder.main(["--model", label, "--url", url, "--out", str(out), "--runs", str(runs), "--card", m["gpu"],
                             "--at-once", str(m.get("at_once", 4)), "--minutes", str(limit)]):
            raise RuntimeError("not every builder run was done; start the same command again")


def limits(out, labels):
    """Minutes per run: 20 for the fastest model, more for a slower one by its measured speed, 45 at most. Fixed by
    a start that names every model with a limit, once every model asked for so far has a speed; a model that comes later
    is measured against the same fastest one. Until then the measured models go on with what is known, and the next start
    that names them works their limits out again, except for a model that has runs already: its limit stays, and it is
    said when the rule would now give another one."""
    path = out / "limits.json"
    have = json.loads(path.read_text()) if path.exists() else {}
    speed_of = {r["model"]: r.get("tok_s_each_in_the_runs") or r["tok_s_four_each"] for r in rows_of(out / "speed.jsonl")}
    if gone := [x for x in labels if x not in speed_of]:
        say(f"no speed, so no builder runs: {', '.join(gone)}")
    fixed = have.pop("fastest_tok_s", 0)
    waiting = sorted({*have.pop("no_speed_yet", []), *gone} - set(speed_of))     # also those an earlier start asked for
    fastest = fixed or max((speed_of[x] for x in {*labels, *have} if x in speed_of), default=0)
    fix = fixed or fastest and not waiting and set(have) <= set(labels)
    ran = {r["model"] for r in rows_of(out / "builder.jsonl") if not run_builder.void(r)}
    for x in labels:
        if x not in speed_of or fixed and x in have:
            continue
        minutes = round(min(LONGEST, run_builder.MINUTES * max(1, fastest / speed_of[x])), 1)
        if x in have and x in ran and have[x] != minutes:
            say(f"{x}: has runs with {have[x]} minutes, by the speeds known now it should be {minutes}; for a fair "
                "comparison take its lines out of builder.jsonl and its entry out of limits.json, and start again")
        elif x not in have or x not in ran:
            have[x] = minutes
    if fix:
        have["fastest_tok_s"] = fastest
    path.write_text(json.dumps({**have, **({"no_speed_yet": waiting} if waiting and not fix else {})}, indent=1))
    return have


# --- lanes: one card each ------------------------------------------------------------------------------------------
def lane(gpu, models, labels, parts, out, items, runs):
    """The models of one card, one after the other. Runs as a process of its own, ends when its parent is gone."""
    parent = os.getppid()

    def watch():
        while os.getppid() == parent:
            time.sleep(2)
        os.kill(os.getpid(), signal.SIGTERM)
    threading.Thread(target=watch, daemon=True).start()
    bad = 0
    for label in labels:
        need = todo_of(label, parts, out, items, runs)
        if "builder" in need and label not in json.loads((out / "limits.json").read_text()):
            need.remove("builder")
            bad += 1
        if not need:
            say(f"{label}: nothing to do")
            continue
        try:
            one_model(label, models[label], need, out, items, runs)
        except (Exception, SystemExit) as e:
            if isinstance(e, SystemExit) and str(e).startswith("ended by signal"):
                raise
            bad += 1
            say(f"{label}: FAILED: {e}")
            with (out / "failed.jsonl").open("a") as f:
                f.write(json.dumps({"model": label, "at": time.strftime("%FT%T"), "error": str(e)[-3000:]}) + "\n")
        finally:
            name = models[label].get("container", f"trial-{label}")
            with (out / f"server-{label}.log").open("wb") as f:
                subprocess.run(["docker", "logs", "--since", "3h", name], stdout=f, stderr=subprocess.STDOUT)
            remove_trials(models, label)
    return 1 if bad else 0


def lanes(models, labels, parts, out, items, runs, before):
    """One process per card at the same time; a lane that fails does not stop the other. The everyday server is put
    back as soon as its card is free."""
    home = next(m["gpu"] for m in models.values() if m.get("container") == EVERYDAY)
    env, live, bad = dict(os.environ, BAKEOFF_CPUS=ROOM_CPUS), {}, 0
    for gpu in dict.fromkeys(models[x]["gpu"] for x in labels):
        cmd = [sys.executable, "-u", __file__, "lane", "--out", str(out), "--gpu", gpu, "--runs", str(runs)]
        for flag, xs in (("--model", [x for x in labels if models[x]["gpu"] == gpu]), ("--part", parts)):
            cmd += [y for x in xs for y in (flag, x)]
        live[gpu] = subprocess.Popen(cmd + (["--items", str(items)] if items else []), env=env, start_new_session=True)
        say(f"{gpu}: started")
    try:
        while live:
            time.sleep(1)
            for gpu, p in list(live.items()):
                if p.poll() is not None:
                    del live[gpu]
                    bad += p.returncode != 0
                    say(f"{gpu}: " + ("done" if not p.returncode else f"ended with {p.returncode}, not everything was done"))
                    if gpu == home:
                        try:
                            bad += not restore(models, before, out)
                        except Exception as e:      # the other card goes on; main() tries again at the end
                            bad += 1
                            say(f"{EVERYDAY} is NOT back yet: {e}")
    finally:
        for p in live.values():
            p.terminate()
        for p in live.values():
            try:
                p.wait(90)
            except subprocess.TimeoutExpired:
                p.kill()
    return bad


def own_models(models, labels, out, runs):
    """The builder part of Claude Code's own models, one after the other: the same limit, processors and number at once."""
    def ended(sig, _):
        for g in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            signal.signal(g, signal.SIG_IGN)            # the login's copies go before this process does
        raise SystemExit(f"ended by signal {sig}")
    for g in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(g, ended)
    run_builder.sandbox.CPUS, bad = ROOM_CPUS, 0
    for label in labels:
        if not todo_of(label, ["builder"], out, None, runs):
            say(f"{label}: nothing to do")
            continue
        say(f"{label}: {run_builder.MINUTES} minutes per run")
        bad += run_builder.main(["--model", label, "--claude-model", models[label]["claude"], "--out", str(out), "--runs",
                                 str(runs), "--at-once", "4", "--minutes", str(run_builder.MINUTES)])
    if bad:
        say("not every run was done; start the same command again")
    return 1 if bad else 0


def table(rows):
    if not rows:
        return "(nothing yet)\n"
    keys = list(dict.fromkeys(k for r in rows for k in r))
    lines = [keys, ["---"] * len(keys)] + [["" if r.get(k) is None else str(r[k]) for k in keys] for r in rows]
    return "\n".join("| " + " | ".join(x) + " |" for x in lines) + "\n"


LIMITS = ("time", "turns", "tokens")


def cost(rows):
    """What the runs cost by Claude Code's own count; a run cut off by time tells no total or only a part of it."""
    known = sum(r.get("cost_usd", 0) or 0 for r in rows)
    part = sum(not r.get("cost_whole", True) for r in rows)
    return f"{known:.2f}" + (f" (not whole: {part} runs)" if part else "") if known or part else 0


def versus(rows, labels):
    """These models side by side: all runs, by difficulty, by task."""
    rows = [r for r in rows if r["model"] in labels and not run_builder.void(r)]
    lines = [("all", rows)] + [(lv, [r for r in rows if r["difficulty"] == lv]) for lv in ("easy", "medium", "hard")]
    lines += [(t, [r for r in rows if r["task"] == t]) for t in sorted({r["task"] for r in rows})]
    out = []
    for what, part in lines:
        row = {"runs": what}
        for x in labels:
            mine = [r for r in part if r["model"] == x]
            good = [r["minutes"] for r in mine if r["solved"]]
            row[f"{x} solved"] = f"{len(good)}/{len(mine)}" if mine else None
            row[f"{x} median min (solved)"] = round(statistics.median(good), 1) if good else None
            row[f"{x} ended by the limit"] = sum(r["end"] in LIMITS for r in mine) if mine else None
            row[f"{x} cost_usd"] = cost(mine) if mine else None
        out.append(row)
    return out


def builder_table(rows):
    out = []
    for label in dict.fromkeys(r["model"] for r in rows):
        mine = [r for r in rows if r["model"] == label and not run_builder.void(r)]
        if not mine:
            continue
        row = {"model": label, "card": mine[0].get("card")}
        for lv in ("easy", "medium", "hard"):
            part = [r for r in mine if r["difficulty"] == lv]
            row[lv] = f"{sum(r['solved'] for r in part)}/{len(part)}"
        row["solved"] = f"{sum(r['solved'] for r in mine)}/{len(mine)}"
        row["median_min"] = round(statistics.median(r["minutes"] for r in mine), 1)
        counted = [r["output_tokens"] for r in mine if r["output_tokens"]]      # a run cut off by time tells no total
        row["median_output_tokens"] = f"{int(statistics.median(counted))} ({len(counted)} runs)" if counted else None
        row["limit_min"] = mine[0].get("limit_min")
        row["cut_off"] = sum(r["end"] in LIMITS for r in mine)
        row["cost_usd"] = cost(mine)
        out.append(row)
    return out


def pick_builder(rows):
    """The rule fixed before the first run -> (label or None, why)."""
    stats = {}
    for label in dict.fromkeys(r["model"] for r in rows):
        mine = [r for r in rows if r["model"] == label and not run_builder.void(r)]
        easy = [r["solved"] for r in mine if r["difficulty"] == "easy"]
        if mine and easy and sum(easy) * 2 >= len(easy):
            stats[label] = (sum(r["solved"] for r in mine) / len(mine), statistics.median(r["minutes"] for r in mine))
    if not stats:
        return None, "no model solved half of the easy tasks"
    best = max(s for s, _ in stats.values())
    near = {k: v for k, v in stats.items() if best - v[0] <= 0.1 + 1e-9}
    cards = {r.get("card") for r in rows if r["model"] in near}
    if len(cards) > 1:
        return None, (f"within one task in ten of each other: {', '.join(near)}; their times come from different cards "
                      "and cannot be compared: measure them on one card")
    win = min(near, key=lambda k: (near[k][1], -near[k][0]))
    return win, ("the most tasks solved" if len(near) == 1 else
                 f"within one task in ten of each other: {', '.join(near)}; the shortest median time wins")


def report(out, items):
    rows, models = rows_of(out / "builder.jsonl"), read_models()
    own = on_the_plan(models)
    print("## Builder\n" + table(builder_table(rows)))
    if local := [r for r in rows if r["model"] not in own]:
        print("By the rule, of the local models: %s (%s)\n" % pick_builder(local))
    everyday = next(k for k, m in models.items() if m.get("container") == EVERYDAY)
    for x in sorted(own & {r["model"] for r in rows}):
        print(f"### {everyday} against {x}\n" + table(versus(rows, [everyday, x])))
        mine = [r for r in rows if r["model"] == x]
        left = {(r["task"], r["run"]) for r in mine} - {(r["task"], r["run"]) for r in mine if not run_builder.void(r)}
        print(f"Cost in dollars as Claude Code counts it (the plan pays). No try, to be repeated: "
              f"{len(left)}. Tried to look something up: {sum(bool(r.get('looked')) for r in mine)}, "
              f"to reach another host: {sum(bool(r.get('refused_hosts')) for r in mine)} runs.\n")
    print("Thinking (Claude Code's estimate) and answers cut off at the output limit\n" + table(streams.summary(out)))
    print("## Decider\n" + (table(decider.score(json.loads(items.read_text()), rows_of(out / "decider.jsonl")))
                            if items else "(no items)\n"))
    load = json.loads((out / "everyday-load.json").read_text()) if (out / "everyday-load.json").exists() else {}
    print("## Speed\n" + table([{**r, "load_s": r["load_s"] or load.get(r["model"])} for r in rows_of(out / "speed.jsonl")]))


def lock_of(out):
    lock = (out / "run.lock").open("w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise SystemExit(f"a bake-off already runs in {out}")
    return lock


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("what", choices=("run", "restore", "report", "lane"))
    p.add_argument("--out", required=True)
    p.add_argument("--model", action="append")
    p.add_argument("--part", action="append", choices=PARTS)
    p.add_argument("--items")
    p.add_argument("--runs", type=int, default=2)
    p.add_argument("--gpu", help="for `lane`, which `run` starts itself")
    a = p.parse_args(argv)
    out, models = pathlib.Path(a.out).expanduser(), read_models()
    out.mkdir(parents=True, exist_ok=True)
    items = pathlib.Path(a.items) if a.items else out / "items.json" if (out / "items.json").exists() else None
    if a.what == "report":
        return report(out, items)
    if bad := set(a.model or []) - set(models):
        raise SystemExit(f"not in models.json: {', '.join(sorted(bad))}")
    own = on_the_plan(models)
    labels = a.model or [x for x in models if x not in own]     # the plan is only used when its model is named
    if a.what == "run" and own & set(labels):
        if set(labels) - own:
            raise SystemExit("start Claude Code's own models alone: the local ones stop and start servers")
        if a.part != ["builder"]:
            raise SystemExit("Claude Code's own models have the builder part only: --part builder")
        with lock_of(out):
            return own_models(models, labels, out, a.runs)
    models = {k: m for k, m in models.items() if k not in own}
    saved = out / f"{EVERYDAY}.before.json"
    if not saved.exists():
        saved.write_text(json.dumps(settings(EVERYDAY), indent=1))
    before = json.loads(saved.read_text())
    if a.what == "restore":
        remove_trials(models)
        return 0 if restore(models, before, out) else 1

    def ended(sig, _):
        raise SystemExit(f"ended by signal {sig}")
    for g in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(g, ended)
    parts = a.part or list(PARTS)
    if a.what == "lane":
        return lane(a.gpu, models, labels, parts, out, items, a.runs)
    lock, bad = lock_of(out), 0         # held as long as `lock` lives
    try:
        if "builder" in parts and "speed" in parts and any(todo_of(x, ["speed"], out, items, a.runs) for x in labels):
            bad += lanes(models, labels, ["speed"], out, items, a.runs, before)      # the time limits need every speed
        if "builder" in parts:
            say(f"minutes per run: {limits(out, labels)}")
        bad = lanes(models, labels, parts, out, items, a.runs, before)
    finally:
        for g in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            signal.signal(g, signal.SIG_IGN)                # putting it back is not interrupted
        remove_trials(models)
        bad += not restore(models, before, out)
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
