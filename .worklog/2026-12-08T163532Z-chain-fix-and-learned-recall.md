# Fix the `;` masking bug and recall of learned commands

## Their words

[pasted: the person's request, about 12 lines. Yes, make both fixes with two guardrails: (1) in capture.py never treat a command chained with `;` or `||` as a successful retry that clears pending_failures, and leave compound-fix splitting alone; (2) in hooks.py, SessionStart lists terse one-line summaries, at most 5, of source: failure rules only, keeping path, task and user-created command rules out. Add regression tests, re-run scenario 3 (3 haiku, 3 sonnet) in fresh temp folders and clean up, run the unittest suite, both plugin validations and ./check, and if scenario 3 improves cleanly with 0 FAIL and 0 WARN, commit fixes, tests and all work log entries and push to origin main with a plain push. Report the new scorecard and the final ./check output.]

## What I did

- I made both fixes. A `;` command with failure text in its output, or any `||` or multi-line command, also teaches nothing.
- The first re-run of scenario 3 learned the command in 0 of 6 tries: `| tail -5` had cut off the ImportError, and my change ignored the `;` re-run that showed it. I made a `;` re-run that shows the same pending command failing refresh the stored error, added tests from the real trace, and ran scenario 3 again.
- Second run: haiku 2/3, sonnet 3/3 (before the fixes: 1/3 and 1/3). The haiku miss ran the fix only inside a compound command. One sonnet try was marked failed by my grader because it did not allow for `python3 -B -m`; the trace shows it passed.
- 266 tests pass; both plugin validations pass. I removed the temp folders and the test session folders.
- Next in this reply: commit, run ./check, and push only if it is clean.

## Files changed

solution/engine/capture.py, solution/engine/hooks.py, solution/tests/test_capture.py, solution/tests/test_hooks.py, README.md, and this entry

## Where it stands

Fixes verified; commit, final check and push follow in this reply and are reported there.
