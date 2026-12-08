import json
import os
import subprocess
import sys
import unittest

import helpers
import hooks
import store
from helpers import TODAY, rule_fields

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
WRAPPER = os.path.join(ROOT, "scripts", "nsit")


class Base(helpers.TmpProject):
    """Drives the real command line with payloads shaped like Claude Code's hook JSON."""

    def setUp(self):
        super().setUp()
        self.s = store.Store(self.dir)

    def payload(self, event, sid="sess-1", **extra):
        p = {"session_id": sid, "transcript_path": "/x/transcript.jsonl", "cwd": self.dir,
             "permission_mode": "default", "hook_event_name": event}
        p.update(extra)
        return p

    def hook(self, event, payload, raw=None, env_project=True):
        env = dict(os.environ)
        env.pop("CLAUDE_PROJECT_DIR", None)
        if env_project:
            env["CLAUDE_PROJECT_DIR"] = self.dir
        p = subprocess.run([WRAPPER, "hook", event], input=raw if raw is not None else json.dumps(payload),
                           capture_output=True, text=True, env=env, cwd="/")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stderr, "")
        return json.loads(p.stdout) if p.stdout.strip() else None

    def bash_pre(self, cmd, sid="sess-1"):
        return self.hook("pretooluse", self.payload("PreToolUse", sid, tool_name="Bash", tool_input={"command": cmd},
                                                    tool_use_id="toolu_1"))

    def bash_fail(self, cmd, error, sid="sess-1"):
        return self.hook("posttoolusefailure", self.payload(
            "PostToolUseFailure", sid, tool_name="Bash", tool_input={"command": cmd}, tool_use_id="toolu_2",
            error=error, is_interrupt=False))

    def bash_ok(self, cmd, sid="sess-1"):
        return self.hook("posttooluse", self.payload(
            "PostToolUse", sid, tool_name="Bash", tool_input={"command": cmd}, tool_use_id="toolu_3",
            tool_response={"stdout": "done", "stderr": "", "interrupted": False, "isImage": False}))

    def start(self, sid="sess-1", source="startup"):
        return self.hook("sessionstart", self.payload("SessionStart", sid, source=source))

    def rule(self, rid, body, **kw):
        return self.s.upsert(rule_fields(id=rid, **kw), body, TODAY)


class Quiet(Base):
    def test_a_project_with_no_rules_is_never_touched(self):
        self.write("CLAUDE.md", "Just some notes.\n")
        out = self.hook("sessionstart", self.payload("SessionStart", source="startup"))
        text = out["hookSpecificOutput"]["additionalContext"]
        self.assertTrue(text.startswith("never-say-it-twice: whenever the person mentions"))  # the directive, nothing else
        self.assertNotIn("active rule", text)
        calls = [
            ("userpromptsubmit", self.payload("UserPromptSubmit", prompt="please fix the typo in README")),
            ("pretooluse", self.payload("PreToolUse", tool_name="Bash", tool_input={"command": "ls"})),
            ("pretooluse", self.payload("PreToolUse", tool_name="Edit", tool_input={"file_path": self.dir + "/a", "old_string": "a", "new_string": "b"})),
            ("posttooluse", self.payload("PostToolUse", tool_name="Bash", tool_input={"command": "ls"}, tool_response={"stdout": "x"})),
            ("stop", self.payload("Stop", stop_hook_active=False, last_assistant_message="done")),
        ]
        for ev, p in calls:
            self.assertIsNone(self.hook(ev, p), ev)
        self.assertFalse(self.exists(".claude"))
        self.assertFalse(self.exists(".gitignore"))

    def test_a_first_failed_command_writes_only_the_documented_runtime_files(self):
        self.init_repo()
        self.bash_fail("npm test", "Exit code 1\nboom")
        found = sorted(os.path.relpath(os.path.join(dp, f), self.dir).replace(os.sep, "/")
                       for dp, dns, fns in os.walk(self.dir) if ".git" not in dp.split(os.sep) for f in fns)
        self.assertEqual(found, [".claude/memory/.lock", ".claude/memory/state.json", ".gitignore"])
        self.assertEqual(self.read(".gitignore").count(".claude/memory/"), 3)
        self.assertFalse(self.exists("CLAUDE.md"))

    def test_garbage_input_never_crashes_a_session(self):
        for raw in ["", "not json", "[]", "null", "42", '{"session_id": 7, "tool_input": 3}', "{" * 5000, "\xff\xfe"]:
            for ev in hooks.EVENTS + ("unknown-event",):
                out = self.hook(ev, None, raw=raw)
                if ev == "sessionstart":  # the standing directive is all it may say about nothing
                    self.assertIn("whenever the person mentions", out["hookSpecificOutput"]["additionalContext"])
                else:
                    self.assertIsNone(out, (ev, raw[:20]))

    def test_run_swallows_handler_errors(self):
        real = hooks.HANDLERS["pretooluse"]
        hooks.HANDLERS["pretooluse"] = lambda *a: 1 / 0
        try:
            self.assertIsNone(hooks.run("pretooluse", "{}", self.dir))
        finally:
            hooks.HANDLERS["pretooluse"] = real

    def test_stop_never_blocks(self):
        self.rule("r", "text")
        self.start()
        out = self.hook("stop", self.payload("Stop", stop_hook_active=True, last_assistant_message="x"))
        self.assertIsNone(out)  # no decision:block, no additionalContext, so it can never loop

    def test_project_comes_from_cwd_when_env_is_missing(self):
        self.rule("r", "Never touch x.", scope="command", enforce="block", match={"tool": "Bash", "pattern": "x"})
        out = self.hook("pretooluse", self.payload("PreToolUse", tool_name="Bash", tool_input={"command": "x"}),
                        env_project=False)
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")


class LearnedAtSessionStart(Base):
    def text(self, sid="a"):
        return self.start(sid)["hookSpecificOutput"]["additionalContext"]

    def learned(self, n, **kw):
        kw.setdefault("source", "failure")
        self.rule("cmd-tool%d" % n, "`tool%d go` fails here (boom %d); `tool%d go --ok` works." % (n, n, n),
                  scope="command", match={"tool": "Bash", "pattern": "tool%d go$" % n},
                  instead="tool%d go --ok" % n, **kw)

    def test_a_command_learned_in_one_session_is_known_at_the_next(self):
        self.bash_fail("npm test", "Exit code 1\nnpm error Missing script: test", sid="a")
        self.bash_ok("npm run test:unit", sid="a")
        self.write("package.json", '{"scripts": {"test:unit": "x"}}')
        self.assertIn("- run `npm run test:unit` (`npm test` fails)", self.text("b"))

    def test_only_learned_rules_are_listed_never_scoped_rules_a_person_made(self):
        self.write("web/index.html", "x")
        self.rule("web-style", "PATHBODY use BEM class names.", scope="path", paths=["web/**"])
        self.rule("billing", "TASKBODY invoices are immutable.", scope="task", keywords=["billing"])
        for src in ("user", "claude", "claudemd"):
            self.rule("cmd-" + src, "CMDBODY-%s deploy through the pipeline." % src, scope="command", source=src,
                      match={"tool": "Bash", "pattern": "deploy-" + src}, instead="INSTEAD-" + src)
        self.assertNotIn("Verified commands", self.text("a"))
        self.learned(1)
        text = self.text("b")
        self.assertIn("run `tool1 go --ok`", text)
        for hidden in ("PATHBODY", "TASKBODY", "CMDBODY", "INSTEAD-"):
            self.assertNotIn(hidden, text)

    def test_at_most_five_one_line_summaries(self):
        for n in range(8):
            self.learned(n)
        lines = [l for l in self.text().splitlines() if l.startswith("- run `")]
        self.assertEqual(len(lines), hooks.LEARNED_SHOWN)
        self.assertEqual(hooks.LEARNED_SHOWN, 5)
        self.assertTrue(all(len(l) <= 200 and "boom" not in l for l in lines))


class Session(Base):
    def test_summary_counts_rules_and_names_the_skill(self):
        self.rule("a", "Rule a.")
        self.rule("b", "Rule b.", scope="path", paths=["web/**"])
        self.rule("c", "Rule c.", scope="task", keywords=["billing"])
        self.write("web/index.html", "x")
        out = self.start()
        hso = out["hookSpecificOutput"]
        self.assertEqual(hso["hookEventName"], "SessionStart")
        text = hso["additionalContext"]
        self.assertIn("3 active rule(s) (1 global, 1 path, 1 task)", text)
        self.assertIn("never-say-it-twice:remember", text)
        self.assertIn(os.path.join("scripts", "nsit"), text)
        self.assertLessEqual(len(text), 2500)

    def test_the_standing_directive_is_first_in_every_session_with_or_without_rules(self):
        want = ["never-say-it-twice: whenever the person mentions a project decision", "even casually inside a coding request",
                "never-say-it-twice:remember", "who, when, why, scope", "never secrets", os.path.join("scripts", "nsit")]
        first = self.start("a")["hookSpecificOutput"]["additionalContext"]
        for w in want:
            self.assertIn(w, first)
        self.rule("r", "Prefer small commits.")
        second = self.start("b")["hookSpecificOutput"]["additionalContext"]
        self.assertTrue(second.startswith(first.splitlines()[0]))
        self.assertLessEqual(len(first), 500)  # terse

    def test_a_lockfile_switch_is_flagged_at_session_start(self):
        self.rule("pm", "Install dependencies with npm install.")
        self.write("package-lock.json", "{}")
        self.assertNotIn("Possibly stale", self.start("a")["hookSpecificOutput"]["additionalContext"])
        os.unlink(os.path.join(self.dir, "package-lock.json"))
        self.write("pnpm-lock.yaml", "x")
        text = self.start("b")["hookSpecificOutput"]["additionalContext"]
        self.assertIn("pm: it prescribes npm, but the repo now has only pnpm-lock.yaml", text)

    def test_up_to_ten_stale_rules_are_listed(self):
        for i in range(12):
            self.rule("r%02d" % i, "Rule number %d keeps its notes in a file." % i, anchors=[{"file": "gone%02d.txt" % i}])
        text = self.start()["hookSpecificOutput"]["additionalContext"]
        self.assertEqual(sum(1 for l in text.splitlines() if l.startswith("- r") and "no longer exists" in l), 10)
        self.assertIn("(+2 more)", text)

    def test_expired_rule_is_archived_and_reported(self):
        self.rule("until", "Leave the pricing page alone.", expires_when="file_exists:docs/redesign-done.md")
        self.rule("keep", "Prefer small commits.")
        self.write("docs/redesign-done.md", "x")
        text = self.start()["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Archived this session: until (condition met: file_exists:docs/redesign-done.md", text)
        self.assertIn("1 active rule(s)", text)
        self.assertTrue(self.exists(".claude/memory/archive/until.md"))
        self.assertFalse(self.exists(".claude/rules/until.md"))

    def test_stale_anchor_is_surfaced_with_a_next_step(self):
        self.write("package.json", '{"scripts": {"db:reset": "x"}}')
        self.rule("seed", "Run db:seed.", anchors=[{"file": "package.json", "script": "db:reset"}])
        self.assertNotIn("stale", self.start()["hookSpecificOutput"]["additionalContext"])
        self.write("package.json", '{"scripts": {"db:wipe": "x"}}')
        text = self.start(sid="sess-2")["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Possibly stale", text)
        self.assertIn("seed: package.json no longer defines `db:reset`", text)
        self.assertIn("rule update|expire", text)

    def test_claude_md_problems_come_as_proposals(self):
        self.rule("pm", "Use pnpm instead of npm.", why="lockfile")
        self.write("CLAUDE.md", "Always use npm.\nSee `gone/file.py`.\n")
        text = self.start()["hookSpecificOutput"]["additionalContext"]
        self.assertIn("never apply them silently", text)
        self.assertIn('CLAUDE.md:1 "Always use npm."', text)
        self.assertIn('CLAUDE.md:2', text)
        self.assertEqual(self.read("CLAUDE.md"), "Always use npm.\nSee `gone/file.py`.\n")

    def test_claude_md_problems_are_reported_even_without_rules_and_write_nothing(self):
        self.write("CLAUDE.md", "See `gone/file.py`.\n")
        text = self.start()["hookSpecificOutput"]["additionalContext"]
        self.assertIn("gone/file.py", text)
        self.assertFalse(self.exists(".claude"))

    def test_session_counter_counts_new_sessions_not_compactions(self):
        self.rule("r", "text")
        self.start("a")
        self.start("a", source="compact")
        self.start("a", source="resume")
        self.assertEqual(self.s.load_state()["session"]["count"], 1)
        self.start("b")
        self.assertEqual(self.s.load_state()["session"]["count"], 2)

    def test_unused_command_rule_is_retired_after_n_sessions(self):
        self.rule("old", "Use the dev compose file.", scope="command", source="failure",
                  match={"tool": "Bash", "pattern": "compose"})
        env = dict(os.environ, NSIT_RETIRE_AFTER="3", CLAUDE_PROJECT_DIR=self.dir)
        for i in range(5):
            p = subprocess.run([WRAPPER, "hook", "sessionstart"], input=json.dumps(self.payload("SessionStart", "s%d" % i)),
                               capture_output=True, text=True, env=env)
        self.assertEqual(self.s.list_rules(), [])
        self.assertIn("unused", self.s.list_archived()[0].meta["archived_reason"])
        self.assertIn("unused", p.stdout + json.dumps(self.s.list_archived()[0].meta))

    def test_compaction_allows_a_rule_to_be_injected_again(self):
        self.rule("pay", "Use the wrapper.", scope="task", keywords=["checkout"])
        self.start("s")
        up = lambda: self.hook("userpromptsubmit", self.payload("UserPromptSubmit", "s", prompt="work on checkout"))
        self.assertIn("[pay]", up()["hookSpecificOutput"]["additionalContext"])
        self.assertIsNone(up())
        self.start("s", source="compact")
        self.assertIn("[pay]", up()["hookSpecificOutput"]["additionalContext"])


class Flows(Base):
    def test_decision_nudge_then_task_rule_comes_back(self):
        out = self.hook("userpromptsubmit", self.payload("UserPromptSubmit", prompt="We decided: payments only through the Stripe wrapper, per Ana, because of the PCI audit"))
        self.assertIn("never-say-it-twice:remember", out["hookSpecificOutput"]["additionalContext"])
        # Claude (following the skill) records it through the CLI
        p = subprocess.run([WRAPPER, "--project", self.dir, "rule", "add", "--text", "Payments go through the Stripe wrapper only.",
                            "--why", "PCI audit", "--who", "Ana", "--scope", "task", "--keywords", "payments", "checkout"],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        # a later session
        self.start("later")
        out = self.hook("userpromptsubmit", self.payload("UserPromptSubmit", "later", prompt="add a retry to the checkout call"))
        ctx = out["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Stripe wrapper", ctx)
        self.assertIn("PCI audit", ctx)
        self.assertIn("Ana", ctx)
        self.assertIsNone(self.hook("userpromptsubmit", self.payload("UserPromptSubmit", "later", prompt="fix a typo")))

    def test_failure_fix_learn_remind_block_across_sessions(self):
        # session 1: the failure and the fix are both seen by the hooks
        self.assertIsNone(self.bash_fail("npm test", "Exit code 1\nError: ENOENT: no such file or directory, open 'package.json'"))
        out = self.bash_ok("cd web && npm test")
        self.assertIn("added command rule `cmd-npm-test`", out["hookSpecificOutput"]["additionalContext"])
        rules = {r.id: r for r in self.s.list_rules()}
        self.assertEqual(rules["cmd-npm-test"].meta["source"], "failure")
        self.assertEqual(rules["cmd-npm-test"].meta["instead"], "cd web && npm test")
        # the fix itself is fine
        self.assertIsNone(self.bash_pre("cd web && npm test", "sess-2"))
        # session 2: repeating the bad command is reminded about once ...
        out = self.bash_pre("npm test", "sess-2")
        self.assertIn("Instead: cd web && npm test", out["hookSpecificOutput"]["additionalContext"])
        self.assertNotIn("permissionDecision", out["hookSpecificOutput"])
        # ... and then blocked
        out = self.bash_pre("npm test", "sess-3")
        hso = out["hookSpecificOutput"]
        self.assertEqual(hso["permissionDecision"], "deny")
        self.assertIn("cd web && npm test", hso["permissionDecisionReason"])
        self.assertEqual(self.s.get("cmd-npm-test").meta["enforce"], "block")

    def test_post_tool_use_that_reports_a_failure_is_recorded_too(self):
        self.hook("posttooluse", self.payload("PostToolUse", tool_name="Bash", tool_input={"command": "pytest tests/"},
                                              tool_response={"exit_code": 1, "stdout": "", "stderr": "ModuleNotFoundError: No module named 'app'"}))
        pending = self.s.load_state()["pending_failures"]["sess-1"]
        self.assertEqual(pending[0]["cmd"], "pytest tests/")
        self.assertIn("ModuleNotFoundError", pending[0]["error"])
        out = self.bash_ok("python -m pytest tests/ -p no:cacheprovider")
        self.assertIn("command rule", out["hookSpecificOutput"]["additionalContext"])

    def test_piped_failure_then_flagged_fix_through_the_real_command(self):
        # the exact shape a live session produced: the exit code is masked by `| tail`
        self.hook("posttooluse", self.payload("PostToolUse", tool_name="Bash",
                                              tool_input={"command": "npm test 2>&1 | tail -5"},
                                              tool_response={"stdout": "Error: no test specified\nnpm error code ELIFECYCLE",
                                                             "stderr": "", "interrupted": False}))
        self.assertEqual(self.s.load_state()["pending_failures"]["sess-1"][0]["cmd"], "npm test")
        out = self.bash_ok("npm run test:unit -- --ci --reporters=default")
        self.assertIn("added command rule `cmd-npm-test`", out["hookSpecificOutput"]["additionalContext"])
        self.assertTrue(self.exists(".claude/memory/scoped/cmd-npm-test.md"))

    def test_a_piped_command_that_looks_fine_touches_nothing(self):
        self.assertIsNone(self.hook("posttooluse", self.payload(
            "PostToolUse", tool_name="Bash", tool_input={"command": "git log --oneline | head"},
            tool_response={"stdout": "abc fix Error handling", "stderr": ""})))
        self.assertFalse(self.exists(".claude"))

    def test_block_rule_denies_edit_and_write(self):
        self.rule("gen", "Never edit generated files.", why="they are overwritten by the build",
                  enforce="block", match={"tool": "Edit", "pattern": r"(^|/)generated/"}, instead="change the schema and run `make gen`")
        out = self.hook("pretooluse", self.payload("PreToolUse", tool_name="Edit", tool_input={
            "file_path": self.dir + "/src/generated/types.ts", "old_string": "a", "new_string": "b"}))
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("make gen", out["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertIsNone(self.hook("pretooluse", self.payload("PreToolUse", tool_name="Write", tool_input={
            "file_path": self.dir + "/src/generated/types.ts", "content": "x"})))  # rule is for Edit only

    def test_nothing_secret_survives_a_full_flow(self):
        self.write(".env", "STRIPE_KEY=" + "live-9f8e7d6c5b4a\n")
        self.bash_fail("deploy --token live-9f8e7d6c5b4a prod", "Exit code 1\nbad token live-9f8e7d6c5b4a")
        self.bash_ok("deploy --token live-9f8e7d6c5b4a staging")
        self.hook("userpromptsubmit", self.payload("UserPromptSubmit", prompt="we decided to use live-9f8e7d6c5b4a"))
        self.assertNotIn("live-9f8e7d6c5b4a", self.tree_text())

    def test_stop_prunes_old_sessions_without_output(self):
        for i in range(hooks.KEEP_SESSIONS + 3):
            self.bash_fail("tool-%d run" % i, "Exit code 1\nboom", sid="s%d" % i)
        self.assertGreater(len(self.s.load_state()["pending_failures"]), hooks.KEEP_SESSIONS)
        self.assertIsNone(self.hook("stop", self.payload("Stop", "s9", stop_hook_active=False)))
        self.assertEqual(len(self.s.load_state()["pending_failures"]), hooks.KEEP_SESSIONS)


class Plugin(unittest.TestCase):
    def test_hooks_json_wires_all_six_events_to_the_wrapper(self):
        with open(os.path.join(ROOT, "hooks", "hooks.json")) as f:
            cfg = json.load(f)["hooks"]
        self.assertEqual(set(cfg), {"SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse",
                                    "PostToolUseFailure", "Stop"})
        for event, groups in cfg.items():
            for g in groups:
                for h in g["hooks"]:
                    self.assertEqual(h["type"], "command")
                    self.assertEqual(h["command"], "${CLAUDE_PLUGIN_ROOT}/scripts/nsit")
                    self.assertEqual(h["args"], ["hook", event.lower()])
                    self.assertLessEqual(h["timeout"], 20)
        self.assertEqual(cfg["PreToolUse"][0]["matcher"], "Bash|Edit|Write")
        self.assertEqual(cfg["PostToolUseFailure"][0]["matcher"], "Bash")

    def test_skill_exists_with_frontmatter(self):
        with open(os.path.join(ROOT, "skills", "remember", "SKILL.md")) as f:
            text = f.read()
        self.assertTrue(text.startswith("---\nname: remember\ndescription: "))
        for cmd in ["rule add", "rule update", "rule expire", "rule list"]:
            self.assertIn(cmd, text)

    def test_wrapper_is_executable_and_every_event_has_a_handler(self):
        self.assertTrue(os.access(WRAPPER, os.X_OK))
        self.assertEqual(set(hooks.HANDLERS), set(hooks.EVENTS))


if __name__ == "__main__":
    unittest.main()
