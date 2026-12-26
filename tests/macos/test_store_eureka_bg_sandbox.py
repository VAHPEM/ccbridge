# -*- coding: utf-8 -*-
"""`tests/test_store_eureka_bg.py`'s Mac part: the sandbox test of `test_req_bg_sandbox.py` once more with the store on."""
from test_req_bg import bgenv  # noqa: F401  (a fixture)
from test_req_bg_sandbox import test_sandbox_fail_closed_start_and_resume_refused  # noqa: F401
from test_stopall import env as files_env  # noqa: F401  (a fixture)
from test_store_eureka_bg import env  # noqa: F401  (the fixture that sets `store` on)
