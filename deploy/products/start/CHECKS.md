# What only a real cluster and model show

The tests use stand-ins. After a change of the template, on the machine of the place, from `deploy/products` (the name
`kit-try` is thrown away at the end):

| # | Command | Expected |
|---|---|---|
| 1 | `python3 start/new.py kit-try /tmp/kit-try && cd /tmp/kit-try` | `kit-try is in ...`; `git log --oneline` shows one commit |
| 2 | `python3 evaluate.py` | `8 of 8 right (1.00), limit 0.80; prompt ..., model ...`, exit 0 (a real model may miss one) |
| 3 | `docker build --pull -t localhost:5000/kit-try:1 . && PLACE/products.sh push kit-try:1` | built; the scan stops nothing |
| 4 | `PLACE/products.sh up kit-try deploy/values.yaml` | ends with 0: ready, and its check is content |
| 5 | `curl -s -H 'Content-Type: application/json' -d '{"question": "Are you open on Sunday?"}' http://kit-try.localhost:8480/ask` | `"answer"` says it is closed; a `trace_id` |
| 6 | `PLACE/watch/project.sh kit-try`, wait a minute, ask again, open the project in Langfuse | one generation per question with that `trace_id`, model, input and output tokens, duration, metadata `prompt_version` |
| 7 | `kubectl -n watch scale deployment/traces --replicas=0`, ask again, then `--replicas=1` | the answer comes as before; `PLACE/products.sh logs kit-try` says `traces dropped` |
| 8 | Stop the model server, ask, start it again | `"error": "the model server is not reachable (MODELS_URL): ..."` (or 504); the pod does not restart |
| 9 | Delete the facts about delivery from `prompt.txt`, `image:` to `:2`, build, push, `up` | `up` ends with 3: the check fails, version 1 runs on |
| 10 | `PLACE/products.sh remove kit-try` and `rm -rf /tmp/kit-try` | gone |

`PLACE` is the full path of `deploy/products`.
