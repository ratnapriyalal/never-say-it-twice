# never-say-it-twice

A Claude Code plugin that gives a project a memory. It keeps what was agreed (who, when, why), ends a
rule when its condition is met, brings a rule back only where it belongs, learns from failed commands,
keeps `CLAUDE.md` clean, and blocks a rule that keeps getting broken. Everything runs locally, with
no network calls and no model calls.

## Install

One command (Claude Code 2.1.275 or later adds the marketplace and installs in one step):

```
/plugin install never-say-it-twice --marketplace ratnapriyalal/never-say-it-twice
```

On an older version, add the marketplace first, then install:

```
/plugin marketplace add ratnapriyalal/never-say-it-twice
/plugin install never-say-it-twice --marketplace ratnapriyalal/never-say-it-twice
```

Or from a local clone, without installing:

```bash
claude --plugin-dir /full/path/to/never-say-it-twice/solution      # any project
./try-plugin ~/some-project                                          # only this plugin, none of your own setup
```

Restart Claude Code after changing the plugin.

**Requirements:** POSIX `sh`, `git`, and `python3` (standard library only, no packages to install).
If `python3` is missing, every hook prints one plain line to stderr and exits 0: the plugin switches
itself off and never breaks a session.

## What it does: the six jobs

| Job | How |
|---|---|
| **Remember what was agreed, and why** | A rule is a short Markdown file with `who`, `when` and `why`. When a prompt sounds like a decision, correction or temporary rule ("we decided", "from now on", "never use", "until X ships"), a one-line nudge tells Claude to record it with the `remember` skill. A standing one-sentence directive at every session start asks Claude to record decisions, conventions, preferences, freezes and their reasons even when they are mentioned casually inside a coding request. Global and path rules are loaded by Claude Code at session start; task and command rules are injected when they apply. |
| **Know when a rule stops applying** | `expires_when` is checked at every session start: `tag:<name>`, `branch_merged:<branch>`, `date:YYYY-MM-DD`, `file_exists:<path>`, `file_absent:<path>`. A met condition archives the rule. `anchors` (a file, or a script in `package.json`, `Makefile` or `pyproject.toml`) mark a rule **stale** when the code moves, with the git rename target when there is one. Path-scoped rules whose globs match nothing any more are flagged too, with the new folder when git knows it. A rule with no anchors is still checked: the files and `npm run` / `make` targets named in its text are verified, and renames are followed whether committed or only staged (`git mv`), for files and whole folders. A rule that prescribes one JS package manager (`npm`, `yarn`, `pnpm`, `bun`) is flagged when the repo has only another manager's lockfile; it stays quiet with several lockfiles or none. A path that git has never seen is a planned location ("keep schemas in `src/schemas/`"), not a stale one. |
| **Apply a rule only where it belongs** | `scope: path` uses Claude Code's own `paths:` loading. `scope: task` rules are injected when the prompt contains their keywords. `scope: command` rules are injected right before a matching Bash command. A path-scoped rule that matches a Bash command fires only when the command's cwd, a `cd` target or an argument is inside its `paths`. Task and command rules are injected at most once per session each (a rule being broken is reminded or denied every time it matches), capped at 2,000 characters. |
| **Learn from what went wrong** | A failed Bash command is remembered for the session, including one whose exit code a pipe hid (`npm test 2>&1 \| tail`), judged by its output. When a command with the same tool family and intent then succeeds (`npm test` then `npm run test:unit -- --ci`, `pytest` then `python3 -m pytest`, `make test` then `make test-unit`), the pair is saved as a verified `command` rule (`source: failure`) with what failed, why, and what works. A fix that only swaps a test file for another is not a fix, and `lint` is not `test`. A command chained with `;` or `||` exits 0 whatever happened before it, so it never counts as a successful retry, and failure text in its output means nothing is learned from it. The next session starts with up to five learned commands, one line each. Personal paths are scrubbed from the rule. |
| **Keep the instructions clean** | Saving upserts: the same `id`, `topic` or text replaces the old rule instead of adding a duplicate. A new rule about the same thing (same `paths`, command pattern or task keywords) that forbids what the old one prescribes ("camelCase, not snake_case") replaces it too, so two contradicting rules never sit side by side. Rules are size-capped (500 characters, 8 lines, 100 rules). At session start `CLAUDE.md` is scanned for missing files and scripts, lines that contradict a rule, and duplicates; a broken reference is reported even on a line that is also a duplicate, and a multi-sentence line is never proposed for deletion because one clause repeats a rule. Proposals name command, task and path rules by id only, never by text. |
| **Stop a rule being broken again** | `enforce: block` rules deny the tool call with the rule, the reason and the replacement. A reminder that names a replacement (or says never/don't/avoid) is escalated: the first match reminds, the second flips the rule to `enforce: block` and denies. A prohibition written only in `CLAUDE.md` ("Never run `git push --force`; use `--force-with-lease` instead", "Don't use npm, use pnpm instead") is tracked the same way: the first breach is a reminder and is counted in `state.json`; the second promotes it to a block rule in `.claude/memory/scoped/` (`source: claudemd`) and denies. Nothing is written for a prohibition that is never broken. |

### Extensions

- **Failure to rule:** the learner above turns a repeated failing command into an instruction, not just a note of what was typed. Learned rules are anchored to the `npm run` script or `make` target they use.
- **Retire rules that never matter:** a `command` or `task` reminder that the plugin learned from a failure (`source: failure`) and that has not been used for `NSIT_RETIRE_AFTER` sessions (default 15, `0` turns it off) is archived with the reason `unused`. A rule a person stated is never retired for lack of use: it ends at its `expires_when`, when its anchors break (it is then flagged, not removed), or when it is expired by hand.
- **Secret firewall:** see below.

## Never keeps a secret

Everything the plugin saves goes through `firewall.py` before it touches disk: rule files, the archive and `state.json`. (The three `.gitignore` lines are fixed text.)

- Redacts API keys, GitHub/npm/Slack/AWS/Google/Stripe tokens, JWTs, private-key blocks, bearer headers and `Authorization: Basic|Bearer|Token` headers, credentials in URLs, CLI flag secrets (`--password x`, `--token=x`, `--api-key x`, `mysql -pX`, `docker login -p X`, `curl -u user:pass`), `NAME=value` and `NAME: value` assignments for names like `*_PASS`, `*_PWD`, `*_PAT`, `*_KEY`, `*_TOKEN`, `*_SECRET`, `*_AUTH`, `*_CRED`, and high-entropy tokens.
- Redacts secrets said out loud: "the password is …", "the token for CI is …", "login: admin / …", and a bare 32+ character hex string next to a word like key or secret.
- Reads the project's `.env` and `.env.*` files (not `.example`, `.sample`, `.template`, `.dist`) and blocks those **literal values** wherever they appear. The parser handles `export`, single and double quotes, a comment after a quoted or bare value, and quoted values that span several lines (every line is blocked). For a secret-named key (`TOKEN`, `SECRET`, `KEY`, `PASS`, `AUTH`, `CRED`, …) every value of 4+ characters counts, including `test`. Other keys are exempt for common words (`true`, `localhost`, `production`, …) and plain port numbers.
- Variable *names* are fine; values are never stored. A secret found in a rule's `id` rejects the save. Anywhere else it is replaced with `[REDACTED:<kind>]`, and the CLI names the kind, never the value.
- Failed commands are scrubbed before they are written to `state.json`. A command that contains a secret, or puts anything (even `$VAR`) in a secret-named flag or variable, is never learned from.
- The firewall errs on the side of redacting: some ordinary prose after "the password policy is …" may lose a word.

## What it writes, and where

All paths are inside the project Claude Code is working in. Nothing is written outside it, and nothing
inside the plugin folder.

| Path | What | Shared? |
|---|---|---|
| `.claude/rules/<id>.md` | `global` and `path` rules (loaded natively by Claude Code) | commit it |
| `.claude/memory/scoped/<id>.md` | `task` and `command` rules (injected by hooks), including a `CLAUDE.md` prohibition once it has been broken twice | commit it |
| `.claude/memory/archive/<id>.md` | expired or retired rules, with `archived_at` and `archived_reason` | commit it |
| `.claude/memory/state.json` | counters: sessions, violations, last use, pending failures, `CLAUDE.md` breaches. Created by the first saved rule, the first failed Bash command or the first breach of a `CLAUDE.md` prohibition | git-ignored |
| `.claude/memory/.lock` | lock file for concurrent hooks | git-ignored |
| `.claude/memory/state.json.corrupt` | only if `state.json` was unreadable; set aside, not deleted | git-ignored |
| `.gitignore` | three lines appended once for the runtime files above; nothing else in it is touched | |
| `.nsit-*.tmp` | transient temp files for atomic writes, renamed away immediately | |

**`CLAUDE.md` is never written.** Problems in it come back as proposals in Claude's context; Claude
shows them to you and applies one only if you accept. Rule files that are not ours (no matching `id`
in the frontmatter) are left alone. The plugin writes nothing until it has something to remember: in a project with no rules, a session writes nothing until a Bash command fails (then `state.json`, `.lock` and the `.gitignore` lines appear) or a rule is saved.

A rule file:

```markdown
---
id: no-db-reset
who: Ana
when: 2026-12-06
why: seed data is shared with staging
scope: command
expires_when: branch_merged:seed-rework
anchors:
  - {file: package.json, script: "db:reset"}
enforce: remind
match: {tool: Bash, pattern: "db:reset"}
instead: npm run db:seed
source: user
---
Run db:seed, never db:reset.
```

`source` is one of `user`, `failure` (learned from a failed command), `claude` or `claudemd` (promoted from a `CLAUDE.md` prohibition).

`who` is the name said in the conversation, then `git config user.name`, then `project-user`. Never an email.

## Network and model calls

**None.** No network calls and no external API calls. Hooks are local Python (standard library) and read-only
`git` commands (`tag`, `branch`, `for-each-ref`, `log`, `ls-files`, `rev-parse`, `check-ignore`, `config user.name`). The plugin
makes no model calls of its own; the nudge only asks the Claude session you are already in to use the skill.

## How it is wired

| Hook | Does |
|---|---|
| `SessionStart` | counts the session, applies expiry, staleness and retirement, scans `CLAUDE.md`, prints a short summary (with up to five learned commands; no other scoped rule's text) and the standing capture directive (which is all it prints in a project with no rules) |
| `UserPromptSubmit` | injects matching task rules; nudges on decision/correction/temporary-rule wording |
| `PreToolUse` (Bash, Edit, Write) | blocks, reminds, escalates; for Bash also enforces `CLAUDE.md` prohibitions |
| `PostToolUseFailure` / `PostToolUse` (Bash) | records failures; saves a rule when a fix succeeds |
| `Stop` | housekeeping only. Never blocks and never continues the turn |

Every handler is wrapped: an odd payload or an internal error produces no output and exit code 0.
Set `NSIT_DEBUG=1` to see the traceback on stderr.

CLI (also what the skill calls): `scripts/nsit rule add|update|expire|list`.

## Limits

- The first time a prohibition is matched it is a reminder and the command still runs; it is denied from the second time.
- `branch_merged` is checked with git, so a branch that was fast-forwarded and deleted leaves no trace to detect. Use a `tag:` or `manual` condition for it.
- Recording a conversational decision depends on Claude following the directive and the nudge; no hook can judge nuance, so there is no guarantee. In a live check (3 tries, a small model) an in-passing remark inside a coding request was recorded 3 times out of 3.
- Only clear command prohibitions in `CLAUDE.md` are enforced (`never/don't/do not/must not/avoid` + `run/use` + a backticked command, a known tool, a script name or a flag). Prose such as "never use tabs" is left alone.
- Failure learning pairs commands of the same tool family and intent in the same session. It skips trivial programs (`ls`, `cat`, `cd`, …). A failure hidden behind a pipe is only noticed for build, test, lint and similar commands, and only when the output shows an error.
- A command rule matches the command text, so `echo git push --force` trips a rule on `git push --force`.

## Develop

```bash
python3 -B -m unittest discover -s solution/tests -t solution/tests    # 266 tests, no network
claude plugin validate solution
./check
```

Layout: `solution/engine/` (Python), `solution/scripts/nsit` (the `sh` wrapper), `solution/hooks/hooks.json`,
`solution/skills/remember/SKILL.md`, `solution/tests/`. `.worklog/` is the work log kept while building it.

MIT licensed.
