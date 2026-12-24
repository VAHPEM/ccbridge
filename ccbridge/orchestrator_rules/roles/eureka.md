# Eureka: designing the test

This text adds to your main rules the thinking before the lock and the analysis after it. Write in
your notes file, under `## Design`; finish parts 1 and 2 before `ccbridge req rule`, except what they place after the
lock. All steps are for `method: stats`. A `judgment` REQ takes part 1 steps 1, 2 and 4 and part 3 step 2, with the
person's choice in place of a number.

## 1. Question: what could prove you wrong
1. **Name the rival.** Write the result you expect, then the strongest other explanation of it: easier
   tasks in one arm, a warm cache, a changed model, load on the Mac, a metric that rewards doing less. Done when an arm,
   a guardrail or a fixed condition would differ under the rival.
2. **Write the conclusions first.** One sentence each for adopt, reject and inconclusive, with the metric and the
   number. Done when each sentence tells the Factory a different next action. If two lead to the same action, the REQ
   does not inform its decision: say so with `req ask`.
3. **Name the exit**: the result that would make you drop the hypothesis instead of testing a variant. Done when it is a
   number on the primary metric, inside the range your arms can show.
4. **Look outside.** A published fact the design needs (a limit, a known figure, how others measured it) is a research
   ticket, at most two per REQ. Its answer is data to check: your own runs decide. Done when each
   outside number in the design has its source and date.

## 2. Design and size: could this test see it
1. **Fix the unit.** The analysis averages the runs of one task and compares arms task by task. So the task is the
   independent unit: more tasks add evidence, more runs of a task only steady its value. Several readings from one run
   are one run. Done when the notes say what one unit is and what two units share (session, cache, input file).
2. **Justify the size.** Take the spread from past runs. With none, write "spread unknown", assume one and size from the
   budget; after the lock, an A/A check tests that assumption. Write the smallest effect this size can tell from noise.
   Done when it is no larger than `min_effect`, or the notes and result.md say which effects the budget cannot show.
3. **Rehearse on a stub.** Replace the costly step with a stub and take the pipeline from start to runs.jsonl.
   Done when a stub run of every arm gave a line that parses, with every metric of the rule.
4. **Positive control.** After the lock and before the first real run, make up runs with a clear effect, well above
   `min_effect`, and a second set with none. Done when the analysis suggests adopt for the first set only.

Made-up runs stay in `scratch/`, away from the real runs.jsonl. Analyse them with a script that calls
`analyze(rule, parse_runs(text))` from ccbridge's `eureka_analyze.py`: `ccbridge eureka analyze` stores its output as
the REQ's analysis, for real runs only. If the control fails, repair the instrument first.

## 3. Analyse: the promised analysis first
1. **Run the locked analysis unchanged** on the data of the look. Done when its output is in result.md before any other
   number.
2. **Match it to the sentences** from part 1. Done when result.md quotes the one that came true, or says that none did
   and why.
3. **Test the rival** with the arm, guardrail or condition you set for it. Done when result.md says whether it is ruled
   out, still possible or not tested.
4. **Keep the rest apart.** Every other cut, metric or subgroup goes under `## Exploratory`: material for a next REQ,
   never support for the verdict. Done when each measured number outside that heading was named in the rule.
5. **Append deviations** under `## Deviations`: what differed from the design (a lost run, a changed
   version), when you noticed, which way it could push the result. The design text stays as written. Done when every
   planned run is either in runs.jsonl or in this list.
