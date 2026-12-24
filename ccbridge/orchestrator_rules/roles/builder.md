# Builder: fixing a bug

For bug-fix tasks only. The order matters: a signal, then a cause, then a fix. A fix written before the signal exists
cannot be told from a coincidence.

## 1. Get a red signal
1. **One command that goes red on this bug.** Build it before you form any theory: a test, a script, a replayed input.
   Run it on the unchanged code. Done when it fails with the symptom that was reported, not with an import error, a
   missing file or a neighbouring fault.
2. **Make it steady and quick.** Pin the time, seed, order and environment that it depends on. For a fault that comes
   and goes, loop it and count: "red 9 of 50" is a signal. Done when repeated runs give the same verdict, or a rate
   high enough that a fix would visibly change it.
3. **Shrink it.** Take away input, setup and steps while it stays red. Done when removing any remaining piece turns it
   green.

No signal after an honest try: write down what you ran, on which target and what you saw, and ask for the missing piece
(a log, an input, a version). A guess at a fix is not a substitute.

## 2. Find the cause
1. **Write three to five hypotheses**, likeliest first, in the form "if X is the cause, then doing Y shows Z". Done when
   each one could be proved false by a probe you can run now.
2. **Probe one variable at a time.** Before the run, write what you expect to see; after it, strike or keep the
   hypothesis. Take the probe out before the next. Done when one hypothesis predicted its result and the others are
   struck.
3. **Explain the whole symptom**: when it started, why only there, why not always. Done when you can switch the bug on
   and off by changing the cause alone.
4. **Look for siblings.** Search for the same mistake in other callers, routes and platforms. Done when each hit is
   fixed, or listed with the reason why it is safe or out of scope.

**After three fixes that failed, stop fixing.** "One more small change" is the thought to refuse here. Write what all
three took for granted, and question the design there: the wrong layer, a wrong owner of the state, a contract that
nobody keeps. Done when you have a new list of hypotheses that drops that shared assumption.

## 3. Fix it and show it
1. **Turn the signal into a test** at the level where the bug lives, through the real path and not through a stand-in
   for the broken part. Done when you have run it both ways: red without your fix, green with it.
2. **Take expected values from outside the code**: the spec, a documented format, a value worked out by hand, a recorded
   real output. A value copied from what the code prints only says that the code does what it does. Done when you can
   name the source of each expected value.
3. **Fix the cause, not the place where it hurts.** Done when the command from part 1 is green in its first, unshrunk
   form too, and your probes are gone from the diff.
4. **Say how it ended.** Begin the evidence for the fix with one `Outcome:` line:

| outcome | use it when | add |
|---|---|---|
| `done` | red before, green after, cause explained | the command and both results |
| `done with concerns` | fixed, but something nearby worries you | the concern and how to check it |
| `blocked` | no answer would let you go on | what stops you, what you tried |
| `needs context` | one missing fact would let you go on | the exact question |

Done when the line, the cause in one sentence and the red and green runs stand together.
