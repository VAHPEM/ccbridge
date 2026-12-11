# -*- coding: utf-8 -*-
"""The Log tab's "Orchestrators" stream (ccbridge/web/logs.js): no input or send control anywhere, rows built through
el() (text only). The page itself (who table, one row per conversation, a thread opened oldest first, hostile text
as text, "expand", the level choice "urgent", the skipped count) is tests/test_web_logs_orch.py; its pager and route
keys tests/test_log_orch_pages.py."""
import re

from test_log_tab_ui import LOGS_JS
from test_web_board import code_only


def test_log_orch_ui_static_no_send_path():
    js = code_only(open(LOGS_JS, encoding="utf-8").read())
    for pat in (r"textarea", r'"form"', r"POST", r"method\s*:", r"\bbody\s*:", r"[Ss]end\b", r"contenteditable",
                r"innerHTML", r"insertAdjacent"):
        assert re.search(pat, js) is None, pat
    assert re.findall(r'el\("input"', js) == ['el("input"', 'el("input"']          # the two search filters only
    fn = js[js.index("function orchRow"):js.index("function drawList")]
    assert "setAttribute(\"href\"" not in fn and "textContent" not in fn            # all through el(): textContent
