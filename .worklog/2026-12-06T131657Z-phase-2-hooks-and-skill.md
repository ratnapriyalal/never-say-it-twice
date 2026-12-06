# Phase 1 commit, then Phase 2: hooks, remaining engine modules and the skill

## Their words

[pasted: the person's approval of the six Phase 1 decisions, about 45 lines. One tweak to firewall.py: the .env value floor for secret-named keys drops from 6 to 4 characters, still exempting common non-secrets and plain port numbers. Commit Phase 1 including .worklog/. Then build Phase 2: expiry.py (tag, branch_merged, date, file conditions, anchors, unused-rule retirement), claudemd.py (proposals only, never rewrites), enforce.py (deny JSON, just-in-time reminders, remind-to-block escalation), capture.py (task-scoped injection, decision cues, failure-to-fix learning), hooks.py and hooks/hooks.json for six events with Stop non-blocking, and skills/remember/SKILL.md. Add unit tests for each, including end-to-end hook payloads, run the full suite and `claude plugin validate solution`, report, and do not commit Phase 2.]

## What I did

- I changed the firewall floor to 4 characters for secret-named keys. Plain port numbers are exempt only under non-secret key names (so a password of `8080` is still blocked). I updated the firewall tests and ran the suite, then committed Phase 1 with .worklog/ as `1556b1a` on main.
- I changed `Store.expire` to write `archived_at` and `archived_reason`, added `Store.mutate_state` (writes only when something changed) and moved `resolve_who` into the store.
- I wrote engine/common.py, expiry.py, claudemd.py, enforce.py, capture.py and hooks.py, wired `hook <event>` in cli.py (and `rule add|update` now prints CLAUDE.md conflicts), wrote hooks/hooks.json (exec form) and skills/remember/SKILL.md.
- I wrote tests for expiry, claudemd, enforce, capture and hooks. The full suite passes (170 tests). `claude plugin validate solution` passes with warnings. `./check` fails only on the README, which is still the brief.
- I ran the plugin in the real Claude Code (headless, haiku, scratch projects outside the repo). The session summary, task-rule injection and the block on a matching command reached the model. A failed `python3 app.py` followed by `python3 src/app.py` was learned as a rule and reminded about in a second session. That run showed the rule file held a personal absolute path and an ugly anchored pattern, so I fixed both (paths are scrubbed, `python3` stays in the pattern), added tests, and re-ran the live check, which showed a clean rule file.
- A helper agent was not used in this step. I did not commit Phase 2.

## Files changed

solution/engine/common.py, expiry.py, claudemd.py, enforce.py, capture.py, hooks.py (new); solution/engine/cli.py, store.py, firewall.py (edited); solution/hooks/hooks.json, solution/skills/remember/SKILL.md (new); solution/tests/helpers.py, test_store.py, test_firewall.py (edited); solution/tests/test_expiry.py, test_claudemd.py, test_enforce.py, test_capture.py, test_hooks.py (new)

## Where it stands

Phase 2 is built and uncommitted, waiting for the person's review. The README and the final `./check` are still to do.
