# Verify plugin format before building

## Their words

[pasted: a brief for the plugin direction, about 25 lines. It asks me to read README.md, check, try-plugin, plugin.json and marketplace.json first. Its five-point design uses a POSIX sh wrapper plus a stdlib-only Python engine, rules as Markdown in .claude/rules/ with YAML frontmatter, a secret firewall, deterministic hooks for six events, and one skill. It asks me to push back on gaps, verify what `claude plugin validate solution` expects, lay out the solution/ directory tree and rule schema, and not write the implementation yet.]

## What I did

- I read README.md, check, try-plugin, solution/.claude-plugin/plugin.json and .claude-plugin/marketplace.json. I also looked at .claude/settings.json and the .worklog README.
- I built a scratch plugin outside the repo with hooks/hooks.json for six events and a skills/capture/SKILL.md, then ran `claude plugin validate` on it (Claude Code 2.1.337). The validator accepted the layout. It warned that `${CLAUDE_PLUGIN_ROOT}` should be double-quoted or use exec form (`command` plus `args`). It also warned that an unknown event name is ignored at runtime.
- I tried to test empirically whether `.claude/rules/*.md` files with extra frontmatter load, and whether `paths:` scopes them, using `claude -p` on a scratch project. The result was inconclusive: even a plain CLAUDE.md did not show up, so the test setup is unreliable. I drew no conclusion from it.
- I started a claude-code-guide helper agent to read the hooks, plugin and memory docs. I don't know its findings yet, so I have not relied on them.
- I wrote no code in solution/.

## Files changed

none in the repo besides this entry (scratch files were in the session scratchpad)

## Where it stands

Waiting: the docs check by the helper agent is still running. The design review and the directory tree and rule schema are not delivered yet.
