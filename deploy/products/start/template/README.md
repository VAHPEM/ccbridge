# __NAME__

A small web service that answers one kind of question with the shared model server. It begins as the help desk of a
made-up bicycle shop: put your own facts into `prompt.txt` and your own questions into `questions.json`.

    curl -H 'Content-Type: application/json' -d '{"question": "Are you open on Sunday?"}' http://__NAME__.localhost:8480/ask

| File | What it is |
|---|---|
| `prompt.txt` | the whole system prompt; its checksum is the *prompt version* |
| `questions.json` | questions with what is expected, and the limit |
| `evaluate.py` | measures; also the check after each new version |
| `app.py`, `model.py`, `tracing.py` | the service, the model call, the traces. Python's standard library only |
| `deploy/values.yaml`, `Dockerfile` | how it runs in the place for products |

## Start

`PLACE` below is the folder `deploy/products` of the repository that holds the place for products.

    python3 -m unittest discover tests                     # no network, no model
    docker build --pull -t localhost:5000/__NAME__:1 .
    $PLACE/products.sh push __NAME__:1                     # scans it, then into the registry
    $PLACE/products.sh up __NAME__ deploy/values.yaml      # http://__NAME__.localhost:8480
    $PLACE/watch/project.sh __NAME__                       # once: its own project in Langfuse

Without the cluster, with a model server on this machine: `python3 app.py`, then the `curl` above with port 8080.
It listens on this machine only (127.0.0.1). `HOST=0.0.0.0` opens it to the whole network, without any sign-in.

Settings come from the environment (`env:` in `deploy/values.yaml`): `MODEL` (empty: the first the server lists),
`MODEL_TIMEOUT` seconds, `MAX_AT_ONCE` model calls; the address of the server, `MODELS_URL`, comes from the chart. A model
that is away gives a 502 or 504 with the reason; `/healthz` stays 200, so the product is not restarted for that.

## Change the prompt, and measure

    python3 evaluate.py                                        # the prompt of this folder, asked of the model directly
    python3 evaluate.py --url http://__NAME__.localhost:8480   # the product that runs

Edit `prompt.txt`, run the first line, commit only what is not worse. It names each wrong answer and ends with 1 below the
`limit` in `questions.json`. Models do not answer the same way every time: before you trust a small difference, run it
again. When a real question was answered badly (look in Langfuse), add it to the set before you repair the prompt.

`exact` and `pattern` are checked first and cost nothing. An entry may also have `judge`, a rule in words, which
`--judge` lets a model grade (`JUDGE_MODEL`, else the same). Take it with care: a model grading itself likes its own
style; its verdict changes from run to run; the answer it grades can talk it into a "yes"; and nothing measures the judge
unless you do, so give it a few answers you know are wrong. It can only turn a right answer into a wrong one here.

**Keep the first entry easy and stable**: it is what each new version is asked before it may stay.

## Ship

Give each new build a new tag, here and in `image:` of `deploy/values.yaml`, then `docker build`, `push` and `up` as above.
`up` waits until the new version is ready and asks its check; when either fails, the old version comes back (exit code 3).
The check needs the model, so a model that is away also brings the old version back. When the product follows main, a
merge replaces these steps (see the place's README for whether that works yet).

## Go back

Put the earlier tag into `image:` and run `up` again: the prompt is inside the image, so it goes back with it. Then
`git revert` the change, so that main says what runs.

## Traces

Each model call is one trace in Langfuse with the prompt version, model, tokens, time, question and answer. Sending never
holds up an answer: when the collector is away, traces are dropped and the log says so. **Questions and answers are
stored**; tell the people who use the product, or take `input` and `output` out in `model.py`.

## Before other people get its address

**There is no sign-in.** Whoever reaches the address can ask, uses the shared model server, and leaves text in your
traces. Before that changes from you to others:

- Keep it on the private Tailscale network (`address: {tailnet: ...}`, the place's README, "Through Tailscale"); never
  `funnel`. Tailscale's headers saying who asks are not trusted by the place.
- Add a sign-in of its own, one for each person, so that one can be taken away. Its keys come from
  `$PLACE/products.sh secrets __NAME__` and `secrets:` in the values file, never from `env:`, a log or the repository.
- All pages of the one Tailscale name share their cookies, so another page there receives your sign-in cookie (the
  place's README, "A page that shows the cluster").
- Limit how much one person can ask; `MAX_AT_ONCE` limits only all of them together.
