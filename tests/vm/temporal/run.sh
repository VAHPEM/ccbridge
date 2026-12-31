#!/bin/sh
# The trial of Temporal as supervisor of ccbridge's jobs, with a fake job, in a machine that is thrown away. docs/design/TEMPORAL-TRIAL.md
#
#   tests/vm/temporal/run.sh          every case; writes result.json beside this file
#   tests/vm/temporal/run.sh CASE     one: database runner servers worker reboot limit access cost alternative
#
# While the files here are unchanged, new runs are ADDED to result.json: a run that failed stays. After a change the old result is copied to
# VM_OUT and a new one begins with the first case that was started. Exit 0: every case was measured, passed or not.
# VM_OUT=FOLDER (default ./tmp/vm-temporal) keeps the distribution's image and the raw log; everything else goes at the end.
# Needs what tests/vm/run.sh needs. Nothing of Temporal or PostgreSQL comes onto this machine.
exec python3 "$(dirname "$0")/trial.py" "$@"
