# Job 4 did not trigger in a live test: find it, fix it, verify jobs 4, 5 and 6 live

## Their words

[pasted: the person's report, about 20 lines. A live 2-session `./try-plugin` test showed jobs 1, 2, 3, 6, the .env firewall and CLAUDE.md staleness working, but Job 4 (`npm test` fails, then `npm run test:unit` succeeds) left no learned rule and no state.json. Asks me to check capture.py and hooks.py, loosen the pairing so commands in the same tool family or intent pair reliably without false positives (examples: npm test to npm run test:unit, pytest to python3 -m pytest, yarn test to pnpm test, make test to make test-unit), and verify live in a headless run outside the repo: Job 4 (rule saved and surfaced in a second session), Job 5 (a contradicting decision such as src/api/ snake_case to camelCase replaces the rule, no duplicate), Job 6 (remind rule broken once escalates to block, next attempt denied). Fix what fails, add regression tests, run the full suite and ./check, report, and don't commit.]

## What I did

- I checked the old matcher offline: it paired the four named examples, but missed a fix with trailing flags (`npm run test:unit -- --ci`), a piped fix (`| tail`) and `git push` to `git push -u origin main`, and it wrongly paired `npm run lint` with `npm run test`.
- I reproduced the symptom live (headless haiku, scratch folders outside the repo). A failure hidden behind a pipe (`npm test 2>&1 | tail -5`) exits 0, so nothing was recorded and no .claude folder was created, which matches the person's report. A fix with flags stayed pending forever.
- I replaced the string-similarity matching in capture.py with intent matching (same tool family and intent, and a different form unless the error was an invocation error), added detection of failures hidden behind a pipe (judged by output, only for build/test/lint-type commands), clean-up of pipes and redirects from remembered commands, and a better error line (skips npm's `> script` echo). hooks.py now routes PostToolUse through `capture.post_tool_use`.
- Live re-run of Job 4: the piped failure and the flagged fix each saved a `source: failure` rule, and a second session surfaced it.
- Job 5 passed live as it was (Claude used `rule update`), but I showed that a `rule add` under a different topic left both rules active. I added a safeguard in store.py: a new rule that forbids what an existing rule with the same paths, command pattern or keywords prescribes replaces it (extra contradicted rules are archived), and the CLI says so. Fact extraction moved into common.py.
- Job 6 passed live over three headless sessions: reminder with violations=1, then the rule file flipped to `enforce: block` and the call was denied, then a plain deny.
- I added regression tests (195 now), updated the README and the skill, ran the suite (also with resource warnings as errors), `claude plugin validate solution` (nothing to report) and `./check` (all good). I did not commit.

## Files changed

solution/engine/capture.py, common.py, claudemd.py, hooks.py, store.py, cli.py; solution/tests/test_capture.py, test_hooks.py, test_store.py, test_cli.py; solution/skills/remember/SKILL.md; README.md

## Where it stands

Fixed and verified, uncommitted, waiting for the person's review.
