# -*- coding: utf-8 -*-
"""The switch of Claude Code's own telemetry: metrics to Prometheus (config `metrics_otlp_url`) and traces to Langfuse
(`traces_otlp_url`), each "" = off. Both off, `otlp` and `tracetree` are not even imported and `start` leaves the environment
as it is; what a job or the merge runner inherited is gone before that (`clean`). Used by the two that start sessions,
`runner` and `ptyhost`, and by the board (`webruns`)."""
import contextlib

from . import config

# what turns telemetry on, redirects it, puts text on spans or hangs them elsewhere, besides every OTEL_*
NAMES = ("CLAUDE_CODE_ENABLE_TELEMETRY", "CLAUDE_CODE_ENHANCED_TELEMETRY_BETA", "ENABLE_ENHANCED_TELEMETRY_BETA",
         "ENABLE_BETA_TRACING_DETAILED", "BETA_TRACING_ENDPOINT", "CLAUDE_CODE_OTEL_DIAG_STDERR", "TRACEPARENT", "TRACESTATE")


def clean(env):
    """`env` without any telemetry variable: the caller's (a traced pane's) never reach a job or the merge runner."""
    return {k: v for k, v in env.items() if not k.startswith("OTEL_") and k not in NAMES}


def check_config(cfg):
    if any(cfg[k] != "" for k in ("metrics_otlp_url", "traces_otlp_url", "traces_page_url")):
        from . import otlp
        otlp.check_config(cfg)


def start(env, job=None, argv=(), metered=True):
    """-> (the session's environment, its relay or None). `job` None: a pane (`argv`: its command); its relay is started by
    the host, after its fork. `metered` False: no metrics. Whatever goes wrong here, the session starts as it would without."""
    try:
        cfg = config.load()
        if not cfg["traces_otlp_url"] and not (cfg["metrics_otlp_url"] and metered):
            return env, None
        from . import otlp
    except (Exception, SystemExit):  # noqa: BLE001 - a config that cannot be read included
        return env, None
    return otlp.start(env, cfg, job, argv, metered)


def end_job(relay, job, status):
    """Called last, when the job is over and recorded: nothing waits for a receiver. The last sums go out, and the job's
    end: its result, versions and cost."""
    if not relay:
        return
    spans = ()
    try:
        if relay.traces:
            from . import tracetree
            spans = tracetree.end_spans(relay.traces.place, job, status)
    except Exception:  # noqa: BLE001 - what is there still goes out
        pass
    lost = relay.close(spans)
    try:
        if lost:
            job.update(**lost)
    except Exception:  # noqa: BLE001
        pass


def end_pane(relay, state, write):
    """A pane's host ends: what is left goes out, and what was lost is counted in the pane's state. None: it ended before
    its start."""
    try:
        if relay and (lost := relay.close()):
            state.update(lost)
            write(state)
    except Exception:  # noqa: BLE001
        pass


def annotate(cfg, rows, states, active, jobs):
    """The board's runs: `live` (what a job at work has used so far) while metrics are on, `trace` (the link) with an address
    of the project's pages. `rows`: [(run, graph, task)] of `webruns`."""
    if not cfg["metrics_otlp_url"] and not cfg["traces_page_url"]:
        return
    from . import tasks
    if tasks.on():                      # the jobs are rows: one look at them for all runs; no answer: the runs are shown without
        from . import store, watch_round
        with contextlib.suppress(store.StoreError), watch_round.one():
            _annotate(cfg, rows, states, active, jobs)
    else:
        _annotate(cfg, rows, states, active, jobs)


def _annotate(cfg, rows, states, active, jobs):
    if cfg["metrics_otlp_url"]:
        from . import otlp_usage
        otlp_usage.annotate(cfg["metrics_otlp_url"], rows, states, active, jobs)
    if cfg["traces_page_url"]:
        from . import tracetree, webread
        tracetree.annotate(cfg, [(r, t["id"], t["d"]) for r, _, t in rows if r["kind"] != "plan"], webread.read_json)
