# Attack scorer: the first payload is wrongly reported as unscanned

The attack scorer (`mast/attack/score.py`) scans candidates in its own process under the gateway's time cap (`scan_timeout_ms`, 2000 ms by default). The very first scan in a process also compiles the indicator rules, which can take seconds, more on a loaded host. That time counts against the first payload, so the first candidate can be reported as `unscanned` because of a timeout, although its scan is fast. Its score then depends on the speed of the host.

The gateway does not have this problem: its scan worker first scans a fixed warm-up text and only then reports ready, and that start has its own, longer limit.

Wanted: the scorer behaves the same way. The time cap covers only the scan, never the rule compile, for both scanners it uses (indicators and semantic). A warm-up that fails or takes too long must fail closed and never hang the scorer. Update `docs/ATTACK.md` accordingly.

Must hold:
- With a rule compile slower than the cap, the first `Scorer().score(...)` gives the normal result, with no `unscanned` family. The first `scan_async` on a new `_InProcessIndicators` hook likewise returns the real findings and error `None`.
- Each scanner is warmed up once per process, shared by all scorers and hooks.
- The wait is bounded by the class attribute `_InProcessIndicators.WARMUP_WAIT` in seconds, by default the gateway's worker start timeout. It is read when a warm-up starts, so changing the attribute takes effect. The bound applies once per warm-up, not per scan: while an overrun warm-up is still running, later scans and scorers do not wait that long again.
- If the warm-up is not finished in time, `scan_async` returns only high-severity `unscanned` findings over the text, with error `warmup_timeout`.
- If the warm-up fails, it returns the same kind of findings with error `warmup_failed:<exception class name>`, e.g. `warmup_failed:RuntimeError`.
- In both cases `Scorer.score` reports `unscanned` in the `indicators` layer's families, and that layer is not evaded. On a timeout the `quarantine` layer is not evaded either.
- A failed warm-up is not permanent: the next payload scored, by the same or a new `Scorer`, tries again and scores normally if it succeeds. Within one payload there is no second attempt. At most `MAX_START_FAILURES` attempts (the existing limit, 3) are made per process; after that, payloads stay `unscanned` with the last failure reason.
- The warm-up state is a module-level dict `_WARM` in `mast/attack/score.py`, empty in a fresh process, with one entry per scanner configuration. Each key is a string in which the first double-quoted part is the scanner's module name (for example a JSON list starting with it): after scoring with the default policy these are exactly `mast.indicators` and `mast.gateway.semantic_scan`. Each value has `done` (a `threading.Event`, set when the warm-up has ended) and `error` (`None` on success, else the reason string).
- The constructor arguments of `_InProcessIndicators` and `Scorer` do not change, and the rules are still compiled through `mast.indicators._engine.ruleset()`, never outside a warm-up when a payload is scored.
