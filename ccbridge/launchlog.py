# -*- coding: utf-8 -*-
"""Does nothing. Panes and jobs started before 1 Jan 2027 still run this file as a hook at every Bash call, and a hook
script that is missing exits 2, which refuses the call. Delete it once each of them has been restarted."""
