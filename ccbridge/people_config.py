# -*- coding: utf-8 -*-
"""What config may say for the People page: its keys start with `people_` or `person_`. Apart from the page's modules, because every command reads the config."""
import os
import re

METRIC = re.compile(r"[a-zA-Z_:][a-zA-Z0-9_:]{0,127}")


def check_config(cfg):
    if not isinstance(cfg["people_page"], bool):
        raise SystemExit("ccbridge: people_page must be true or false")
    if not isinstance(cfg["people_events"], str) or cfg["people_events"] and not os.path.isabs(cfg["people_events"]):
        raise SystemExit('ccbridge: people_events must be the whole path of a file, or ""')
    for key in ("person_home_metric", "person_limit_metric"):
        if not isinstance(cfg[key], str) or cfg[key] and not METRIC.fullmatch(cfg[key]):
            raise SystemExit(f'ccbridge: {key} must be the name of a Prometheus metric, or ""')
    cmd = cfg["person_limit_command"]
    if not isinstance(cmd, str) or len(cmd) > 300 or not cmd.isprintable():
        raise SystemExit('ccbridge: person_limit_command must be one line of at most 300 characters, or ""')
