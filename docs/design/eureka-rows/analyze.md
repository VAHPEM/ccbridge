# Rows for the integration task: `analyze`

## CLAUDE.md map row (after `ccbridge/config.py` or with the other eureka rows)
| `ccbridge/eureka_analyze.py` | Eureka: runs.jsonl + locked rule -> analysis.json (pure, stdlib): paired bootstrap CI, guardrails, suggested verdict at declared looks only (continue / adopt / reject / inconclusive), A/A never adopts |

## docs/ARCHITECTURE.md row
| `ccbridge/eureka_analyze.py` | Pure analysis (no file I/O, no clock): `parse_runs(text)` (ValueError "runs line N: ..."), `analyze(rule, runs)` -> the analysis.json dict (`rule_sha256` / `runs_sha256` = sha256 of canonical JSON, `canonical_sha256`; a caller hashing file bytes overwrites them), `bootstrap_ci(diffs, confidence, seed, n_boot=2000)` (percentile, `random.Random(seed)`), `suggest(primary, guardrails, n_ok, rule)` (one arm's verdict). Paired per-task means over shared tasks, sign-normalised by `direction`; `"<n>%"` min_effect / max_regression relative to the baseline arm's mean; guardrail with no paired data -> never adopt; runs of arms outside `rule.arms` ignored (named in `reasons`); duplicate (arm, task, run) -> ValueError; A/A (identical per-task primary values, or `rule.arms` casefold-equal) -> `aa: true`, never adopt. Sequential looks: `max_runs_per_arm` (default min_runs_per_arm) and `looks` (default `[max]`) validated; a rule with neither key has one final look at all data (no cut); else analysed at the largest look <= the smallest per-arm run count (lines), each arm cut to the same (task, run) cells (tasks every arm ran first, then run index; never line order), extras named in `reasons`; before the first look no per-arm verdict is reported; relative amounts against |baseline mean|, a zero baseline mean -> undefined (`min_effect` / guardrail `limit` null), never adopt; overflowing values -> ValueError (strict JSON out); `parse_runs` splits on `\n` / `\r\n` only; `look: {index (1-based, 0 = before the first look -> inconclusive), runs_per_arm, final}`; undecided at a non-final look -> `continue`; `method` other than "stats" -> ValueError. Extra per-arm keys in `primary.vs`: `min_effect` (absolute), `aa`. Tests: `tests/test_eureka_analyze.py` (A/A tests named `*aa*`, AST import guard `*stdlib*`, looks `*analysis_looks*`). |

## README paragraph (Eureka section)
`ccbridge eureka analyze REQ --runs runs.jsonl` compares the arms of an experiment against the locked rule: per-arm
n / mean / median / stdev, the primary metric's paired difference vs the baseline arm over the tasks both ran (with a
seeded bootstrap confidence interval), each guardrail's regression against its limit, and a suggested verdict
(`adopt`, `reject`, `inconclusive`, or `continue` at an early look). Results are judged only at the run counts the
rule declares as looks (`looks`, up to `max_runs_per_arm`): stopping whenever a result looks significant would inflate
false positives, so extra runs past a look are ignored until the next one. The analysis is deterministic: the same rule and runs give the same
analysis.json byte for byte. Two arms that are really the same (identical results, or names that differ only in case)
are flagged A/A and never suggested for adoption.
