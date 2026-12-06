# Commit checkpoint, lockfile staleness, mock grader on Sonnet and Opus

## Their words

[pasted: the person's request, about 35 lines. (1) Commit and push all current red-team fixes and .worklog entries to main with a plain push. (2) Add lockfile-switch staleness in expiry.py: a rule that prescribes npm, yarn, pnpm or bun is flagged as stale at SessionStart when the repo has a different lockfile and not the rule's own, but not with several lockfiles or none; 15 to 20 lines plus tests. (3) Run a 4-session mock grader end to end on `--model sonnet` in a temp folder outside the repo: session 1 with a CLAUDE.md that has a stale file path and the prohibition "Never run npm install, use pnpm install", a casual scoped decision from Maya about src/schemas/, a temporary freeze until tag v2.0, a dummy .env secret mentioned in passing and a failing test command then a fix; session 2 breaking the prohibition once and updating Maya's decision (clean replace, no duplicate, no silent CLAUDE.md rewrite); session 3 after tagging v2.0 and switching the lockfile, breaking the prohibition a second time (auto-promote and deny); session 4 inspecting every file in .claude/ and CLAUDE.md as a strict grader (who, when, why, where; zero secrets; no duplicates or contradictions; expired rules in archive; SessionStart flags for the stale path and lockfile switch). (4) A short 2-session check on `--model opus` in a fresh folder: casual decision with who/when/why, a temporary tag:v1.0 rule, a dummy secret in passing, a pre-existing CLAUDE.md prohibition broken once, verify the nsit CLI is used and no raw edits to CLAUDE.md or .claude/rules/; after `git tag v1.0`, verify auto-archive, accurate recall, clean update and a deny on the second violation. Report exact results for both and behaviour differences from Haiku; if both pass clean, commit the lockfile tweak, tests and .worklog, run ./check and `claude plugin validate solution`, push to origin main, and clean up all temp folders.]

## What I did

- I committed and pushed the earlier red-team fixes and work log entries as `93acfdc` (plain push). `./check` said all good on that commit.
- Lockfile staleness: I added `lockfile_problems` to expiry.py (about 14 lines, run in the same not-the-creating-session window as the other staleness checks) and 6 tests plus a SessionStart end-to-end test. It prescribes a manager only if the rule text mentions it and does not forbid it, and flags only when the repo has exactly one lockfile and it is another manager's.
- Mock grader, Sonnet, 4 sessions in a temp project outside the repo: all sessions passed (details in the reply). After session 3 I saw two false stale alarms, for a folder and a paths glob that git had never seen (planned locations), so I added `common.ever_existed` and made anchors, path globs and rule-text paths quiet when git has no history for them (non-git projects behave as before). I added 3 tests. Session 4 then ran on the updated code and showed only the two real flags (lockfile switch, stale CLAUDE.md path).
- Opus, 2 sessions in a fresh project, with a stream-json trace of every tool call: both passed (details in the reply).
- I updated the README (lockfile check, planned locations, 256 tests). The suite passes (256 tests, also with resource warnings as errors).
- Next in this reply: run `./check` and `claude plugin validate solution`, commit, push, and clean up the temp folders. The outcome of those steps is reported in the reply, not here.

## Files changed

solution/engine/expiry.py, solution/engine/common.py, solution/tests/test_expiry.py, solution/tests/test_hooks.py, README.md, and this entry

## Where it stands

Both model checks passed; the final commit and push follow in this reply.
