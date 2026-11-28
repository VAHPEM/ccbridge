# Token costs of worker sessions and the session rotation default

Measured 2026-11-29 from Claude Code's local transcripts of past worker sessions on Ve's Mac. Aggregate numbers
only; no transcript text, no project names. Result: `beacon_defaults.max_session_context_tokens = 150000`
(config default; beacon's own default is 300000).

## Data

- Source: the transcripts Claude Code keeps per session (one JSONL file per session), read-only. Per assistant
  turn, `message.usage`: `input_tokens`, `cache_creation_input_tokens`, `cache_read_input_tokens`,
  `output_tokens`. A turn split over several JSONL lines (one per content block) counts once (by message id);
  subagent (sidechain) turns are left out.
- Worker sessions: the first user message starts with "A beacon run supervises this session". 443 sessions with
  at least 3 turns (no plain ccbridge `run` brief session qualified in this sample).
- Context of a turn = input + cache creation + cache read (what the model read for that turn); tokens processed
  by a turn = context + output.

| measure | value |
|---|---|
| sessions | 443 |
| turns per session | median 42, p90 114 |
| first-turn context (fresh session) | median 40.4k (p10 34.3k, p90 47.1k) |
| largest context per session | median 119k, p90 224k, max 658k; 32 sessions reached 250k |
| tokens processed per session | median 3.7M, p90 16.1M; 3.17G in all |
| output per turn | median 393, mean 805 |
| context growth per turn | per-session slope median 1.70k; per-turn delta mean 2.06k, median 1.04k |

Growth per turn by context band (mean / median of the next turn's increase): 0-60k 5.1k / 1.7k (the first
reads), 60-100k 1.8k / 1.1k, 100-150k 1.6k / 1.0k, 150-200k 1.4k / 0.9k, 200-300k 1.3k / 0.9k, >300k
1.5k / 1.0k. Growth is close to constant past the first reads, so the context grows about linearly with the turn
number and the tokens one turn costs grow linearly with it too: a turn at 300k costs about 3.5 times a turn at
85k.

Share of all processed tokens spent in turns above a context of 150k: 51.7% (146 sessions passed it); above
200k: 31.6% (70 sessions); above 300k: 11.0% (20 sessions).

## Cost of a fresh session (ledger resume)

A rotated session starts fresh and resumes from the ledger: it re-reads the ledger, the map and the files it works
on before it changes anything. Measured as the turns before the session's first Edit / Write (310 sessions that
wrote something): median 16 turns, median 1.07M tokens processed (mean 1.74M), context at the first write median
85.4k. Price-weighted (input 1, cache write 1.25, cache read 0.1, output 5) that start costs a median 258k
input-token units.

## Model and the chosen value

After the start (context `c_r` = 85.4k, cost `R` = 1.07M tokens) every working turn adds `g` = 1.70k context. With
the rotation cap `C`, a session works `M = (C - c_r) / g` turns, each costing on average `(c_r + C) / 2`, and pays
`R` once. Tokens per working turn:

    f(C) = R / M + (c_r + C) / 2        minimum at  C* = c_r + sqrt(2 R g)

`C* = 85.4k + sqrt(2 x 1.07M x 1.70k) = 146k` (151.7k with the mean per-turn delta instead of the median slope).

| cap | tokens per working turn |
|---|---|
| 120k | 155k |
| 150k | 146k (minimum, grid of 5k: 145k) |
| 200k | 159k |
| 250k | 179k |
| 300k (beacon's default) | 201k |

The curve is flat between 120k and 200k; 150k is the rounded optimum and spends about 27% fewer tokens per working
turn than 300k. Weighted by price instead (cache reads are cheap, a fresh session's cache writes are not) the
optimum moves to about 180k, and 150k costs only 2.7% more than that (24.7k vs 24.1k units per working turn) while
300k costs 14% more. The task asked for the token minimum: **150000**.

Caveats: "turns before the first write" is a proxy for the resume cost (a session that only reads, or a first
session that also explores, is counted the same); a rotated session is assumed to work as fast per turn as the old
one. Re-measure with more data and adjust `beacon_defaults` in `~/.ccbridge/config.json`; a run's own
`--set max_session_context_tokens=N` always wins.

## Where it applies

`config.json` key `beacon_defaults` (a dict of beacon config keys) goes into every new run's `beacon init` (tasks,
bare `ccbridge beacon` jobs, plans) as `--set KEY=VALUE`, before the run's own `--set` items, and a `--set` of the
same key replaces the default. `beacon_defaults: {}` adds nothing (beacon's own defaults). Runs that already exist
keep their config (`ccbridge config TASK` shows it).
