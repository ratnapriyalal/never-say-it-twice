# Reliability gauntlet results

## Their words

No new message from the person since the last entry; an automated notice told me the background runs had finished.

## What I did

- I ran 18 tries (haiku and sonnet, three per scenario) on the committed main (8144c98) outside the repo. Scenario 1 (in-passing folder rule plus secret): 3/3 and 3/3. Scenario 2 (tag expiry plus replacement): 3/3 and 3/3. Scenario 3 (learned command plus CLAUDE.md block): 1/3 and 1/3.
- My first grader wrongly flagged some scenario 3 runs (it read Makefile text as the command having run, and a cat of the rule file as a test run). I checked the traces by hand and scored from those.
- Real bug found and reproduced without a model: after a failure, re-running the same command followed by `;` and another command exits 0, and capture.py drops the pending failure as a successful retry. A fix run only inside a compound command is also not learned.
- Four tries declined to run the forbidden command in session 2, so I ran one extra session on each insisting on it; all four were denied and promoted.
- I removed the temp folders and the 18 session folders the test runs created under ~/.claude/projects. I changed no code.

## Files changed

this entry only (plus the "gauntlet started" entry from earlier)

## Where it stands

Done. Waiting for the person to decide whether to fix the learning bug. The two gauntlet entries are not committed.
