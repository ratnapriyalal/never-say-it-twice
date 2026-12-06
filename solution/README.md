# never-say-it-twice (plugin)

A project memory for Claude Code. Decisions are kept as short Markdown rules with who, when and why;
rules end when their condition is met, apply only where they belong, are learned from failed commands,
and become hard blocks when they keep being broken. `CLAUDE.md` is only ever given proposals, never
rewritten.

- **Install:** `/plugin marketplace add ratnapriyalal/never-say-it-twice`, then
  `/plugin install never-say-it-twice --marketplace ratnapriyalal/never-say-it-twice`.
- **Needs:** POSIX `sh`, `git`, `python3` (standard library only). Without `python3` the hooks print one line and exit 0.
- **Network / model calls:** none.
- **Writes** (inside the project only): `.claude/rules/<id>.md`, `.claude/memory/scoped/<id>.md`,
  `.claude/memory/archive/<id>.md`, `.claude/memory/state.json` and `.lock` (git-ignored), and three
  `.gitignore` lines for those runtime files. A secret firewall redacts keys, tokens, flag and spoken secrets and `.env` values before any write.
- **Contents:** `hooks/hooks.json` (six events), `skills/remember/SKILL.md`, `scripts/nsit` (wrapper), `engine/` (Python), `tests/`.
- **Settings:** `NSIT_RETIRE_AFTER` (sessions before an unused failure-learned rule is archived, default 15, `0` = off; rules a person stated are never retired), `NSIT_DEBUG=1`.

Full description, install steps and the file map: see the [repository README](../README.md).

MIT licensed.
