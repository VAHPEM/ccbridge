# The worker does not see answers given while its session is running

A worker can ask a question that is recorded in the ledger. The answer may also be recorded there while the worker's session is still running, for example by the orchestrator, which does not use the chat. Today such an answer reaches the worker only at the next session start or at a blocked stop. Until then the worker sees its node reopened, but not the answer, and asks the same question again. The `ledger_view` tool in `beacon/tools.py`, which the worker calls regularly, should deliver these answers.

Must hold:
- When there are answered questions that have not been delivered yet, the text returned by `ledger_view` contains a section whose heading includes the exact words `Answers to your questions`.
- For each such question, the section shows the question's text and its answer, with the answer written as `-> <answer>` (for example `-> 8742`).
- Those questions are then marked as delivered in the ledger, with `worker` as the actor, so each answer is shown once: the next `ledger_view` call has no such section.
- With no undelivered answers, the output is the same as today: the tree, recent evidence and the next node.
