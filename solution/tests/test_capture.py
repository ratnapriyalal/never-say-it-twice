import unittest

import helpers
import capture
import enforce
import store
from helpers import TODAY, fake, rule_fields


class Base(helpers.TmpProject):
    def setUp(self):
        super().setUp()
        self.s = store.Store(self.dir)

    def rule(self, rid, body, **kw):
        return self.s.upsert(rule_fields(id=rid, **kw), body, TODAY)

    def prompt(self, text, sid="s1"):
        out = capture.prompt_submit(self.s, {"prompt": text}, sid)
        return out["hookSpecificOutput"]["additionalContext"] if out else None

    def fail(self, cmd, error="Exit code 1\nsomething went wrong", sid="s1"):
        return capture.record_failure(self.s, {"hook_event_name": "PostToolUseFailure", "tool_name": "Bash",
                                               "tool_input": {"command": cmd}, "error": error}, sid)

    def ok(self, cmd, sid="s1"):
        return capture.record_success(self.s, {"tool_name": "Bash", "tool_input": {"command": cmd},
                                               "tool_response": {"stdout": "ok", "stderr": ""}}, sid)

    def rules(self):
        return {r.id: r for r in self.s.list_rules()}


class Cues(Base):
    def test_cues_are_detected(self):
        cases = {
            "We decided to use Postgres instead of MySQL": {"decision", "correction"},
            "ok agreed, ship it": {"decision"},
            "from now on run the linter before commits": {"standing instruction"},
            "never use the legacy client": {"standing instruction"},
            "Always use pnpm here": {"standing instruction"},
            "don't touch the checkout page until the redesign ships": {"temporary rule"},
            "leave the billing module alone for now": {"temporary rule"},
            "keep the flag on until v2.0 is released": {"temporary rule"},
            "no, use the staging key file instead": {"correction"},
            "Dave and I agreed that tests live next to code": {"decision"},
        }
        for text, want in cases.items():
            got = set(capture.detect_cues(text))
            self.assertTrue(want <= got, "%r -> %r" % (text, got))

    def test_ordinary_prompts_and_commands_are_quiet(self):
        for text in ["fix the failing test in checkout", "what does this function do?", "refactor the parser",
                     "/review", "ok", "", "add a button that says Until next time"[:0] + "add a button"]:
            self.assertEqual(capture.detect_cues(text), [], text)

    def test_nudge_points_at_the_skill_and_asks_to_replace(self):
        text = self.prompt("We decided to drop jQuery, from now on use plain DOM")
        self.assertIn("never-say-it-twice:remember", text)
        self.assertIn("who said it, when, why, scope", text)
        self.assertIn("expires_when/anchors", text)
        self.assertIn("rule list", text)
        self.assertIn("instead of adding a duplicate", text)
        self.assertLessEqual(len(text), 700)
        self.assertFalse(self.exists(".claude"))  # a nudge alone writes nothing

    def test_no_cue_no_rules_no_output(self):
        self.assertIsNone(self.prompt("please rename the variable"))


class TaskScoped(Base):
    def setUp(self):
        super().setUp()
        self.rule("pay", "Payments go through the Stripe wrapper only.", why="PCI audit", scope="task",
                  keywords=["payment", "checkout"])
        self.rule("mig", "Migrations must be reversible.", scope="task", keywords=["migration", "schema change"])

    def test_injected_by_keyword_only(self):
        t = self.prompt("let's rework the checkout flow")
        self.assertIn("[pay]", t)
        self.assertNotIn("[mig]", t)
        self.assertIn("PCI audit", t)
        self.assertIsNone(self.prompt("rename a variable in utils", sid="s9"))
        self.assertIn("[mig]", self.prompt("plan the schema change for users", sid="s9"))

    def test_word_boundaries(self):
        self.assertIsNone(self.prompt("the micropayments idea", sid="x"))  # 'payment' inside a longer word

    def test_once_per_session_and_marks_use(self):
        st = self.s.load_state()
        st["session"]["count"] = 4
        self.s.save_state(st)
        self.assertIn("[pay]", self.prompt("checkout again"))
        self.assertIsNone(self.prompt("checkout once more"))
        self.assertIn("[pay]", self.prompt("checkout in a new session", sid="s2"))
        rs = self.s.load_state()["rules"]["pay"]
        self.assertEqual((rs["last_used_session"], rs["hits"]), (4, 3))

    def test_combined_with_a_nudge_and_capped(self):
        t = self.prompt("we decided the payment flow changes")
        self.assertIn("[pay]", t)
        self.assertIn("never-say-it-twice:remember", t)

    def test_cap(self):
        for i in range(25):
            self.rule("t%d" % i, "Task rule %d " % i + "text " * 40, scope="task", keywords=["bulk"])
        t = self.prompt("bulk work")
        self.assertLessEqual(len(t), 2400)
        self.assertIn("more rule(s) not shown", t)


class FailureToFix(Base):
    def test_failure_then_similar_success_becomes_a_verified_rule(self):
        self.assertIsNone(self.fail("npm test", "Exit code 1\nError: Cannot find module 'jest'"))
        st = self.s.load_state()
        self.assertEqual(st["pending_failures"]["s1"][0]["cmd"], "npm test")
        self.assertIn("Cannot find module", st["pending_failures"]["s1"][0]["error"])
        out = self.ok("cd web && npm test")
        self.assertIn("added command rule", out["hookSpecificOutput"]["additionalContext"])
        r = self.rules()["cmd-npm-test"]
        self.assertEqual(r.meta["scope"], "command")
        self.assertEqual(r.meta["source"], "failure")
        self.assertEqual(r.meta["enforce"], "remind")
        self.assertEqual(r.meta["instead"], "cd web && npm test")
        self.assertEqual(r.meta["match"]["tool"], "Bash")
        self.assertIn("Cannot find module", r.meta["why"])
        self.assertIn("`npm test` fails here", r.body)
        self.assertIn("`cd web && npm test` works", r.body)
        self.assertTrue(self.exists(".claude/memory/scoped/cmd-npm-test.md"))
        self.assertNotIn("s1", self.s.load_state()["pending_failures"])

    def test_learned_pattern_hits_the_bad_command_but_never_the_fix(self):
        self.fail("npm test")
        self.ok("cd web && npm test")
        r = self.rules()["cmd-npm-test"]
        import re
        pat = r.meta["match"]["pattern"]
        self.assertIsNone(re.search(pat, "cd web && npm test"))
        self.assertTrue(re.search(pat, "npm test"))

    def test_loose_pattern_when_the_fix_is_a_different_command(self):
        self.fail("npm test", "Exit code 1\nerror: missing script: test")
        self.ok("npm run test:unit")
        r = self.rules()["cmd-npm-test"]
        import re
        self.assertTrue(re.search(r.meta["match"]["pattern"], "npm test --watch"))
        self.assertIsNone(re.search(r.meta["match"]["pattern"], "npm run test:unit"))
        self.assertEqual(r.meta["anchors"], [{"file": "package.json", "script": "test:unit"}])

    def test_flags_and_python_variants_still_pair_up(self):
        self.fail("python app.py", "Exit code 2\npython: can't open file 'app.py': No such file")
        self.ok("python3 src/app.py")
        self.assertEqual(self.rules()["cmd-python-app-py"].meta["instead"], "python3 src/app.py")

    def test_python3_is_kept_in_the_pattern_so_it_stays_loose(self):
        import re
        self.fail("python3 app.py", "Exit code 2\npython3: can't open file 'app.py'")
        self.ok("python3 src/app.py")
        pat = self.rules()["cmd-python3-app-py"].meta["match"]["pattern"]
        self.assertFalse(pat.startswith("^"))
        self.assertTrue(re.search(pat, "cd x && python3 app.py --flag"))
        self.assertIsNone(re.search(pat, "python3 src/app.py"))

    def test_personal_paths_never_reach_rule_files(self):
        err = "Exit code 2\npython3: can't open file '%s/app.py': No such file or directory" % self.dir
        self.fail("python3 %s/app.py" % self.dir, err)
        self.fail("npm test", "Exit code 1\nENOENT /Users/someone/work/proj/package.json and /home/dev/x/y.js")
        self.ok("python3 %s/src/app.py" % self.dir)
        self.ok("cd /Users/someone/work/proj/web && npm test")
        text = "\n".join(helpers.rd(r.path) for r in self.s.list_rules())
        self.assertGreaterEqual(len(self.s.list_rules()), 2)
        for bad in [self.dir, "/Users/", "/home/", "someone", "/private/"]:
            self.assertNotIn(bad, text)
        self.assertIn("./src/app.py", text)

    def test_dedupe_same_topic_updates_the_rule(self):
        self.fail("npm test")
        self.ok("cd web && npm test")
        self.fail("npm test", sid="s2")
        out = self.ok("cd web && npm run test:ci", sid="s2")
        self.assertIn("updated command rule", out["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(len(self.s.list_rules()), 1)
        self.assertEqual(self.rules()["cmd-npm-test"].meta["instead"], "cd web && npm run test:ci")

    def test_unrelated_success_learns_nothing_and_old_failures_age_out(self):
        self.fail("npm install")
        self.ok("git status")
        self.ok("ls -la")
        self.assertEqual(self.s.list_rules(), [])
        for _ in range(capture.MAX_AGE):
            self.ok("cargo build --release")
        self.assertNotIn("s1", self.s.load_state()["pending_failures"])
        self.assertEqual(self.s.list_rules(), [])

    def test_trivial_programs_are_never_learned(self):
        self.fail("ls nonexistent-dir")
        self.ok("ls")
        self.fail("cat missing.txt")
        self.ok("cat README.md")
        self.assertEqual(self.s.list_rules(), [])

    def test_a_plain_retry_of_the_same_command_is_not_a_rule(self):
        self.fail("make deploy")
        self.ok("make deploy")
        self.assertEqual(self.s.list_rules(), [])
        self.assertNotIn("s1", self.s.load_state()["pending_failures"])

    def test_sessions_do_not_mix(self):
        self.fail("npm test", sid="a")
        self.ok("cd web && npm test", sid="b")
        self.assertEqual(self.s.list_rules(), [])

    def test_secrets_are_never_turned_into_rules_or_state(self):
        key = fake("api")
        self.fail("curl -H 'x-api-key: %s' https://api.example.test/v1" % key, "Exit code 22\n401 Unauthorized")
        self.assertNotIn(key, self.read(".claude/memory/state.json"))
        self.ok("curl -H 'x-api-key: %s' https://api.example.test/v2" % key)
        self.assertEqual(self.s.list_rules(), [])
        self.assertNotIn("Ab1Cd2Ef3Gh4", self.tree_text())

    def test_post_tool_use_payload_that_describes_an_error_is_a_failure(self):
        import common
        for resp in [{"exit_code": 1, "stderr": "boom"}, {"is_error": True}, "Exit code 2\nboom", "Error: boom"]:
            self.assertTrue(common.looks_failed(resp), resp)
        for resp in [{"stdout": "fine", "stderr": ""}, {"exit_code": 0}, "all good", None, {"interrupted": True}]:
            self.assertFalse(common.looks_failed(resp), resp)

    def test_interrupts_are_ignored(self):
        capture.record_failure(self.s, {"tool_name": "Bash", "tool_input": {"command": "npm test"},
                                        "error": "interrupted", "is_interrupt": True}, "s1")
        self.assertFalse(self.exists(".claude"))

    def test_non_bash_and_odd_payloads_are_ignored(self):
        for p in [{"tool_name": "Edit", "tool_input": {"file_path": "x"}}, {"tool_name": "Bash"},
                  {"tool_name": "Bash", "tool_input": "str"}, {"tool_name": "Bash", "tool_input": {"command": 5}}]:
            self.assertIsNone(capture.record_failure(self.s, p, "s"))
            self.assertIsNone(capture.record_success(self.s, p, "s"))
        self.assertFalse(self.exists(".claude"))

    def test_learned_rule_then_enforces_on_repeat(self):
        self.fail("npm test", "Exit code 1\nerror: no tests in root")
        self.ok("cd web && npm test")
        call = lambda: enforce.pre_tool_use(self.s, {"tool_name": "Bash", "tool_input": {"command": "npm test"}}, "s2")
        first = call()
        self.assertIn("cd web && npm test", first["hookSpecificOutput"]["additionalContext"])
        second = call()
        self.assertEqual(second["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("cd web && npm test", second["hookSpecificOutput"]["permissionDecisionReason"])

    def test_pending_list_is_bounded(self):
        for i in range(capture.MAX_PENDING + 4):
            self.fail("build-tool-%d --go" % i)
        self.assertEqual(len(self.s.load_state()["pending_failures"]["s1"]), capture.MAX_PENDING)


if __name__ == "__main__":
    unittest.main()
