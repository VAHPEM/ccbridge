# -*- coding: utf-8 -*-
"""Token audit, step 1: the deterministic analysis of one repo ($0, no model).

Over the repo's runs and jobs of the last `days` (`tokaudit_scan.sources`) plus the repo itself, `analyze` computes
the counters and the signals of the research report (`SIGNALS`: id, threshold, the method it points to) and `write`
puts them in `~/.ccbridge/audits/<repo-key>/<UTC stamp>.json` and `<UTC stamp>/analysis.md` (<= `MD_MAX` lines).
METADATA ONLY: token counts, tool names, sizes, run / job ids, paths inside the repo; never message text, prompts,
titles or tool output. Signal ids are stable kinds (the policy compares them with the last audit's set)."""
import collections
import json
import os
import re
import subprocess

from ccbridge import config, jobs, termctx

from . import tokaudit_scan as scan, tokaudit_state as state

MD_MAX = 150
TOP = 10
# (id, threshold text, the research report's Methods entry it points to)
SIGNALS = {
    "peak_ctx": ("peak context per turn > 150k", "Compaction and session rotation; CLAUDE.md as a short map; "
                 "Subagents for wide read-only searches"),
    "cache_write": ("cache-write share > 10% of input", "Prompt caching: reads vs writes, lifetime and idle gaps"),
    "idle_gaps": (">= 5 idle gaps > 300 s in one run", "Prompt caching: idle gaps; Clear the context between "
                  "unrelated work"),
    "big_result": ("a tool result > 20k chars", "Hooks that trim large tool output; Targeted tests and small verify "
                   "output; Permission deny rules for big generated files"),
    "rereads": ("a file named > 3x in one run", "CLAUDE.md as a short map with pointers; Path-scoped rules; "
                "Splitting very large files"),
    "bash_heavy": ("Bash > 50% of tool calls with results averaging > 3k chars", "Hooks that trim large tool output; "
                   "Targeted tests and small verify output"),
    "search_heavy": ("Grep + Glob > 15% of tool calls", "Code maps and graphs; Subagents for wide read-only searches"),
    "mcp_heavy": ("MCP calls > 30% of tool calls or > 20 MCP tools loaded", "Deferred MCP tool schemas (tool search)"),
    "opus_mechanical": ("Opus on a task kind the token rule gives to Sonnet (mechanical)", "Model choice per task"),
    "big_whole_read": ("a file > 800 lines read whole", "Splitting very large files; CLAUDE.md map (read by line "
                       "ranges)"),
}
MECHANICAL = re.compile(r"\b(docs?|readme|bench|fix round|round \d+|rename|format|lint|bump|cleanup|clean up|"
                        r"mechanical|typos?|changelog|lessons)\b", re.IGNORECASE)
GENERATED = re.compile(r"(^|/)(build|dist|node_modules|vendor)/|\.min\.js$|(^|/)[^/]*\.lock$|package-lock\.json$")
LINES_CAP = 20 << 20


def _lines(path):
    """Line count of a file (None: missing, unreadable or above LINES_CAP bytes)."""
    try:
        if os.path.getsize(path) > LINES_CAP:
            return None
        with open(path, "rb") as f:
            return sum(1 for _ in f)
    except OSError:
        return None


def _source(sid, kind, files, title, roots):
    a = {"id": sid, "kind": kind, "sessions": 0, "tot": dict.fromkeys([k for k, _ in scan.KEYS], 0), "turns": 0,
         "ctx": [], "compactions": 0, "gaps": 0, "models": collections.Counter(), "mcp_tools": 0,
         "tools": collections.Counter(), "results": [], "named": collections.Counter(), "whole": collections.Counter()}
    for f in files:
        s = scan.scan(f, roots)
        if s is None:
            continue
        a["sessions"] += 1
        for k in a["tot"]:
            a["tot"][k] += s["tot"][k]
        for k in ("turns", "compactions", "gaps"):
            a[k] += s[k]
        a["ctx"] += s["ctx"]
        a["models"][s["model"] or "?"] += 1
        a["mcp_tools"] = max(a["mcp_tools"], s["mcp_tools"])
        for k in ("tools", "named", "whole"):
            a[k].update(s[k])
        a["results"] += s["results"]
    a["mechanical"] = bool(MECHANICAL.search(title))        # the title stays here: never written
    return a if a["sessions"] else None


def _row(a):
    ctx, total = a["ctx"], sum(a["tot"].values())
    return {"id": a["id"], "kind": a["kind"], "sessions": a["sessions"], **a["tot"], "total": total,
            "turns": a["turns"], "tokens_per_turn": round(total / a["turns"]) if a["turns"] else 0,
            "peak_ctx": max(ctx, default=0), "mean_ctx": round(sum(ctx) / len(ctx)) if ctx else 0,
            "turns_over_150k": sum(1 for c in ctx if c > scan.BIG_CTX), "compactions": a["compactions"],
            "idle_gaps": a["gaps"], "models": dict(a["models"]), "mcp_tools_loaded": a["mcp_tools"],
            "tool_calls": sum(a["tools"].values()), "top_tools": a["tools"].most_common(5)}


def repo_facts(repo, named):
    """CLAUDE.md size and map, rules / lessons / auto memory, largest tracked files, generated paths read."""
    md = os.path.join(repo, "CLAUDE.md")
    facts = {"claude_md_lines": _lines(md), "claude_md_bytes": None, "claude_md_map": False,
             "rules_dir": os.path.isdir(os.path.join(repo, ".claude", "rules")),
             "lessons": os.path.isfile(os.path.join(repo, "docs", "LESSONS.md")),
             "memory_files": 0, "memory_bytes": 0, "largest_files": [], "generated_read": []}
    try:
        facts["claude_md_bytes"] = os.path.getsize(md)
        with open(md, encoding="utf-8", errors="replace") as f:
            facts["claude_md_map"] = any(re.match(r"\s*\|\s*`?file`?\s*\|", ln) for ln in f)
    except OSError:
        pass
    try:
        mem = termctx.project_dir(repo) / "memory"
        for p in mem.glob("*.md"):
            facts["memory_files"] += 1
            facts["memory_bytes"] += p.stat().st_size
    except Exception:          # noqa: BLE001 - no Claude config dir: no memory facts
        pass
    try:
        out = subprocess.run(["git", "-C", repo, "ls-files", "-z"], capture_output=True, timeout=20).stdout
        sizes = []
        for p in out.decode("utf-8", "surrogateescape").split("\0"):
            try:
                sizes.append((os.path.getsize(os.path.join(repo, p)), p)) if p else None
            except OSError:
                pass
        sizes.sort(reverse=True)
        facts["largest_files"] = [[p, _lines(os.path.join(repo, p)), n] for n, p in sizes[:TOP]]
    except (OSError, subprocess.SubprocessError):
        pass
    facts["generated_read"] = sorted(p for p in named if GENERATED.search(p))[:TOP]
    return facts


def analyze(repo, now, days=7, skip=()):
    """The analysis dict of `repo` (see the module doc)."""
    repo = os.path.realpath(config.expand(repo))
    srcs = []
    for sid, kind, files, title in scan.sources(repo, now, days, skip):
        a = _source(sid, kind, files, title, [repo])
        if a:
            srcs.append(a)
    tot = dict.fromkeys([k for k, _ in scan.KEYS], 0)
    tools, chars, results, named_all = collections.Counter(), collections.Counter(), [], collections.Counter()
    rereads, whole_big, sig = [], [], {}
    for a in srcs:
        for k in tot:
            tot[k] += a["tot"][k]
        tools.update(a["tools"])
        named_all.update(a["named"])
        for size, name in a["results"]:
            chars[name] += size
            results.append((size, name, a["id"]))
        rereads += [(c, p, a["id"]) for p, c in a["named"].items() if c > 3]
        for p in a["whole"]:
            n = _lines(os.path.join(repo, p))
            if n and n > 800:
                whole_big.append((n, p, a["id"]))
    seen = tot["input"] + tot["cache_write"] + tot["cache_read"]
    calls = sum(tools.values()) or 0
    rows = sorted((_row(a) for a in srcs), key=lambda r: -r["total"])

    def fire(sid, value, runs=()):
        sig[sid] = {"id": sid, "value": value, "threshold": SIGNALS[sid][0], "method": SIGNALS[sid][1],
                    "runs": sorted(set(runs))[:TOP]}

    peak = [r for r in rows if r["peak_ctx"] > scan.BIG_CTX]
    if peak:
        fire("peak_ctx", max(r["peak_ctx"] for r in peak), [r["id"] for r in peak])
    if seen and tot["cache_write"] / seen > 0.10:
        fire("cache_write", round(tot["cache_write"] / seen, 3))
    gaps = [r for r in rows if r["idle_gaps"] >= 5]
    if gaps:
        fire("idle_gaps", max(r["idle_gaps"] for r in gaps), [r["id"] for r in gaps])
    big = [x for x in results if x[0] > 20_000]
    if big:
        fire("big_result", max(x[0] for x in big), [x[2] for x in big])
    if rereads:
        fire("rereads", max(c for c, _, _ in rereads), [x[2] for x in rereads])
    bash_res = [s for s, n, _ in results if n == "Bash"]
    if calls and tools["Bash"] / calls > 0.5 and bash_res and sum(bash_res) / len(bash_res) > 3000:
        fire("bash_heavy", round(tools["Bash"] / calls, 3))
    if calls and (tools["Grep"] + tools["Glob"]) / calls > 0.15:
        fire("search_heavy", round((tools["Grep"] + tools["Glob"]) / calls, 3))
    mcp = sum(c for n, c in tools.items() if n.startswith("mcp__"))
    loaded = max((a["mcp_tools"] for a in srcs), default=0)
    if (calls and mcp / calls > 0.3) or loaded > 20:
        fire("mcp_heavy", {"share": round(mcp / calls, 3) if calls else 0, "tools_loaded": loaded})
    opus = [a["id"] for a in srcs if a["mechanical"] and any("opus" in m.lower() for m in a["models"])]
    if opus:
        fire("opus_mechanical", len(opus), opus)
    if whole_big:
        fire("big_whole_read", max(n for n, _, _ in whole_big), [x[2] for x in whole_big])
    total = sum(tot.values())
    turns = sum(r["turns"] for r in rows)
    return {
        "schema": state.SCHEMA + ".analysis", "repo": repo, "repo_key": state.repo_key(repo), "generated": now,
        "generated_utc": state.utc_stamp(now), "window_days": days,
        "totals": {**tot, "total": total, "sources": len(rows), "sessions": sum(r["sessions"] for r in rows),
                   "turns": turns, "tokens_per_turn": round(total / turns) if turns else 0,
                   "cache_reuse": round(tot["cache_read"] / seen, 4) if seen else None,
                   "cache_write_share": round(tot["cache_write"] / seen, 4) if seen else None},
        "runs": rows[:40],
        "tools_by_count": tools.most_common(TOP),
        "tools_by_chars": chars.most_common(TOP),
        "largest_results": [[n, s, r] for s, n, r in sorted(results, reverse=True)[:TOP]],
        "files_named_gt3": [[p, c, _lines(os.path.join(repo, p)), r] for c, p, r in sorted(rereads, reverse=True)[:TOP]],
        "whole_reads_gt800": [[p, n, r] for n, p, r in sorted(whole_big, reverse=True)[:TOP]],
        "repo_facts": repo_facts(repo, named_all),
        "signals": [sig[k] for k in SIGNALS if k in sig],
    }


def _k(n):
    n = n or 0
    return f"{n / 1e6:.1f}M" if n >= 1e6 else f"{n / 1e3:.0f}k" if n >= 1e3 else str(n)


def markdown(an):
    """analysis.md: at most MD_MAX lines, the same metadata as the JSON."""
    t, f = an["totals"], an["repo_facts"]
    out = [f"# Token audit analysis: {os.path.basename(an['repo'])} ({an['generated_utc']})", "",
           f"Repo `{an['repo']}`, last {an['window_days']:g} days: {t['sources']} runs / jobs, {t['sessions']} sessions, "
           f"{t['turns']} turns, {_k(t['total'])} tokens ({_k(t['tokens_per_turn'])} per turn), cache reuse "
           f"{(t['cache_reuse'] or 0) * 100:.1f}%, cache-write share {(t['cache_write_share'] or 0) * 100:.1f}%.", "",
           "## Signals", ""]
    for s in an["signals"]:
        runs = f"; runs: {', '.join(s['runs'][:5])}" if s["runs"] else ""
        out.append(f"- **{s['id']}**: {json.dumps(s['value'])} ({s['threshold']}) -> {s['method']}{runs}")
    if not an["signals"]:
        out.append("- none fired: nothing to propose")
    out += ["", "## Runs (heaviest first)", "", "| run / job | tokens | turns | per turn | peak ctx | gaps | models |",
            "|---|---|---|---|---|---|---|"]
    out += [f"| {r['id']} | {_k(r['total'])} | {r['turns']} | {_k(r['tokens_per_turn'])} | {_k(r['peak_ctx'])} | "
            f"{r['idle_gaps']} | {', '.join(sorted(r['models']))} |" for r in an["runs"][:20]]
    out += ["", "## Tools", "", "By count: " + ", ".join(f"{n} {c}" for n, c in an["tools_by_count"]),
            "By result chars: " + ", ".join(f"{n} {_k(c)}" for n, c in an["tools_by_chars"]),
            "Largest results: " + ", ".join(f"{n} {_k(s)} ({r})" for n, s, r in an["largest_results"]), "",
            "## Files", ""]
    out += [f"- named {c}x: `{p}` ({n if n is not None else '?'} lines) in {r}" for p, c, n, r in an["files_named_gt3"]]
    out += [f"- read whole: `{p}` ({n} lines) in {r}" for p, n, r in an["whole_reads_gt800"]]
    out += ["", "## Repo", "",
            f"- CLAUDE.md: {f['claude_md_lines']} lines, {f['claude_md_bytes']} bytes, map table: {f['claude_md_map']}",
            f"- .claude/rules/: {f['rules_dir']}; docs/LESSONS.md: {f['lessons']}; auto memory: "
            f"{f['memory_files']} files, {f['memory_bytes']} bytes",
            "- largest tracked files: " + ", ".join(f"`{p}` ({n} lines)" for p, n, _ in f["largest_files"][:6]),
            "- generated paths read: " + (", ".join(f"`{p}`" for p in f["generated_read"]) or "none")]
    return "\n".join(out[:MD_MAX]) + "\n"


def write(an):
    """Writes the JSON and analysis.md; returns (json path, analysis.md path)."""
    d = state.root() / an["repo_key"]
    stamp = an["generated_utc"]
    (d / stamp).mkdir(parents=True, exist_ok=True, mode=0o700)
    jobs.write_json(d / f"{stamp}.json", an)
    md = d / stamp / "analysis.md"
    tmp = md.with_suffix(".tmp")
    tmp.write_text(markdown(an), encoding="utf-8")
    os.replace(tmp, md)
    return str(d / f"{stamp}.json"), str(md)
