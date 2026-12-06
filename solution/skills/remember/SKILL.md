---
name: remember
description: Record, update or retire a project agreement so it is never said twice. Use as soon as the person states or even casually mentions a project decision, convention, preference, freeze, who asked for something, or the reason behind one ("Sam asked us to keep SQL in queries/", "we moved to pnpm after the lockfile broke", "we decided", "from now on", "never use", "until X ships"), including inside a normal coding request, or when a never-say-it-twice directive, nudge or session summary asks for it.
---

# Remember what was agreed

Rules live in the project as short Markdown files. Always go through the CLI; never hand-edit
`.claude/rules/`, `.claude/memory/` or `state.json`.

CLI: `"${CLAUDE_PLUGIN_ROOT}/scripts/nsit"` (if that variable is empty, use the absolute path printed in the
session summary or nudge). Shortened below as `nsit`.

## 0. In passing counts

A remark made while asking for something else ("Sam asked us to keep SQL in queries/ for DBA review. Anyway,
add a function…") is still an agreement. Record it right away with one `rule add`, then carry on with the
task; do not interrupt the person or ask permission. If no reason was given, write the one that was implied
(who asked, what it protects). Never put a password, token, key or `.env` value in a rule, even if it was
said out loud.

## 1. Look first, then write

Run `nsit rule list`. If a rule already covers the topic, **update it** (same `--id` or `--topic`)
instead of adding a second one. A new rule on the same topic replaces the old one automatically, and so does one that contradicts a rule with the same `--paths`, command pattern or keywords (the CLI says so). Still prefer `rule update <id>`.

## 2. Capture it

```
nsit rule add --text "<one short sentence>" --why "<the reason>" --who "<name>" \
  --scope <global|path|command|task> [scope options] [--expires-when ...] [--anchor ...]
```

| Field | What to put |
|---|---|
| `--text` | One idea, under ~300 characters. The rule itself, not the story. |
| `--why` | The reason the person gave. Required. If they gave none, ask once or write what they implied. |
| `--who` | The name the person used for whoever agreed ("Ana said…", "Dave and I agreed…"). Leave it out if nobody was named; the CLI uses git's user.name. Never an email. |
| `--topic` | A short label so later changes replace this rule ("package manager"). |
| `--scope` | `global` applies everywhere. `path` needs `--paths "web/**"`. `task` needs `--keywords checkout payments` (shown when the person's prompt mentions them). `command` needs `--match-tool Bash --match-pattern "<regex>"` (shown right before a matching command). |
| `--expires-when` | `tag:<name>`, `branch_merged:<branch>`, `date:YYYY-MM-DD`, `file_exists:<path>`, `file_absent:<path>`, or `manual`. Use a condition for anything temporary ("until the redesign is merged" becomes `branch_merged:redesign`). If it cannot be checked by a command, use `manual` and put the condition in `--why`. |
| `--anchor` | A file or `file#script` the rule depends on (`package.json#db:reset`, `Makefile#deploy`). When it moves or disappears the rule is flagged stale. |
| `--enforce block` | Only for a rule the person says must never be broken. Needs `--match-tool` (Bash, Edit or Write), `--match-pattern` and, ideally, `--instead "<what to do instead>"`. |
| `--instead` | The replacement action. Rules that name one escalate to a hard block when broken twice. |

Examples:

```
nsit rule add --text "Run db:seed, never db:reset." --why "seed data is shared with staging" \
  --who Ana --topic "database reset" --scope command --match-tool Bash --match-pattern "db:reset" \
  --instead "npm run db:seed" --anchor "package.json#db:reset"

nsit rule add --text "Leave the pricing page alone." --why "the redesign is in flight" --who Dave \
  --scope path --paths "src/pricing/**" --expires-when branch_merged:pricing-redesign
```

Do not store secrets: never put keys, tokens, passwords or `.env` values in a rule (variable names
are fine). The CLI redacts what it recognises and says so, but do not rely on that.

## 3. Change or end a rule

- Changed your mind or got new information: `nsit rule update <id> --text "…" --why "…"`.
- No longer true or no longer needed: `nsit rule expire <id> --reason "<why>"`. It moves to the archive.
- Stale rule flagged at session start: check the code, then update its `--anchor` or expire it.

## 4. Keep CLAUDE.md clean

After `rule add` or `rule update` the CLI prints any `CLAUDE.md` line that now contradicts or repeats the
rule. The session summary also lists lines that point at files or scripts that are gone. For each one,
propose the exact edit to the person (replace the line, or remove it because the rule already carries
it) and apply it only if they accept. Never rewrite `CLAUDE.md` unprompted.

## 5. Tell the person

One short line: what was saved or retired, its id, and its expiry if it has one.
