import json
import os
import unittest

import helpers
import common
import enforce
import store
from helpers import TODAY, rule_fields


class Base(helpers.TmpProject):
    def setUp(self):
        super().setUp()
        self.s = store.Store(self.dir)

    def rule(self, rid, body, **kw):
        return self.s.upsert(rule_fields(id=rid, **kw), body, TODAY)

    def pre(self, tool, sid="s1", **tin):
        return enforce.pre_tool_use(self.s, {"tool_name": tool, "tool_input": tin}, sid)

    def bash(self, cmd, sid="s1"):
        return self.pre("Bash", sid, command=cmd)


def decision(out):
    return out["hookSpecificOutput"].get("permissionDecision") if out else None


def context(out):
    return out["hookSpecificOutput"].get("additionalContext") if out else None


class Block(Base):
    def test_deny_json_has_rule_why_and_instead(self):
        self.rule("seed", "Never reset the shared database.", why="staging shares the seed data", who="Ana",
                  scope="command", enforce="block", match={"tool": "Bash", "pattern": r"db:reset\b"},
                  instead="npm run db:seed")
        out = self.bash("cd api && npm run db:reset --force")
        hso = out["hookSpecificOutput"]
        self.assertEqual(hso["hookEventName"], "PreToolUse")
        self.assertEqual(hso["permissionDecision"], "deny")
        reason = hso["permissionDecisionReason"]
        for part in ["`seed`", "Ana", "Never reset the shared database.", "staging shares the seed data",
                     "Instead: npm run db:seed"]:
            self.assertIn(part, reason)
        json.dumps(out)
        self.assertEqual(self.s.load_state()["rules"]["seed"]["blocked"], 1)

    def test_non_matching_calls_pass_and_touch_nothing(self):
        self.rule("seed", "Never reset.", scope="command", enforce="block", match={"tool": "Bash", "pattern": "db:reset"})
        before = self.s.load_state()
        self.assertIsNone(self.bash("npm run db:seed"))
        self.assertIsNone(self.pre("Read", file_path="x"))
        self.assertIsNone(enforce.pre_tool_use(self.s, {"tool_name": "Bash", "tool_input": "weird"}, "s"))
        self.assertEqual(self.s.load_state(), before)

    def test_block_on_edit_by_path_and_by_content(self):
        self.rule("gen", "Never edit generated files.", scope="global", enforce="block",
                  match={"tool": "Edit", "pattern": r"(^|/)generated/"}, instead="edit the schema")
        self.rule("req", "Never import requests; use httpx.", scope="global", enforce="block",
                  match={"tool": "Write", "pattern": r"^import requests"}, instead="use httpx")
        self.assertEqual(decision(self.pre("Edit", file_path=self.dir + "/src/generated/api.py", new_string="x")), "deny")
        self.assertIsNone(self.pre("Edit", file_path=self.dir + "/src/api.py", new_string="x"))
        self.assertEqual(decision(self.pre("Write", file_path=self.dir + "/a.py", content="import requests\n")), "deny")
        self.assertIsNone(self.pre("Write", file_path=self.dir + "/a.py", content="import httpx\n"))
        self.assertIsNone(self.pre("Edit", file_path=self.dir + "/x.py", new_string="import requests"))  # wrong tool

    def test_path_scoped_rule_only_applies_inside_its_paths(self):
        self.rule("web", "Never use inline styles here.", scope="path", paths=["web/**"], enforce="block",
                  match={"tool": "Edit", "pattern": "style="}, instead="use classes")
        self.assertEqual(decision(self.pre("Edit", file_path=self.dir + "/web/a.html", new_string='<p style="x">')), "deny")
        self.assertIsNone(self.pre("Edit", file_path=self.dir + "/api/a.html", new_string='<p style="x">'))
        self.assertIsNone(self.pre("Edit", file_path="/elsewhere/web/a.html", new_string='<p style="x">'))

    def test_bad_regex_is_ignored_not_fatal(self):
        r = self.rule("ok", "Never x.", scope="command", enforce="block", match={"tool": "Bash", "pattern": "x"})
        r.rule.meta["match"]["pattern"] = "("  # simulate a hand-edited file
        path = r.rule.path
        text = helpers.rd(path).replace('pattern: x', 'pattern: "("')
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        self.assertIsNone(self.bash("x"))

    def test_no_rules_no_files(self):
        self.assertIsNone(self.bash("anything"))
        self.assertFalse(self.exists(".claude"))


class Escalation(Base):
    def setUp(self):
        super().setUp()
        self.rule("npm", "Never use npm; use pnpm.", why="lockfile is pnpm", scope="command",
                  match={"tool": "Bash", "pattern": r"(?<!\S)npm install"}, instead="pnpm install")

    def test_remind_then_block_then_stays_blocked(self):
        out = self.bash("npm install left-pad")
        self.assertIsNone(decision(out))
        self.assertIn("[npm]", context(out))
        self.assertIn("Instead: pnpm install", context(out))
        self.assertEqual(self.s.get("npm").meta["enforce"], "remind")
        self.assertEqual(self.s.load_state()["rules"]["npm"]["violations"], 1)

        out = self.bash("npm install left-pad")  # second violation
        self.assertEqual(decision(out), "deny")
        self.assertIn("broken twice", out["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertIn("pnpm install", out["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertEqual(self.s.get("npm").meta["enforce"], "block")  # written to the rule file
        self.assertTrue(self.s.load_state()["rules"]["npm"]["escalated"])

        self.assertEqual(decision(self.bash("npm install again")), "deny")  # now an ordinary block
        self.assertEqual(self.s.load_state()["rules"]["npm"]["blocked"], 1)

    def test_already_escalated_rule_is_denied_immediately_even_if_the_file_was_reverted(self):
        self.bash("npm install a")
        self.bash("npm install b")
        self.s.update("npm", {"enforce": "remind"})
        self.assertEqual(decision(self.bash("npm install c")), "deny")
        self.assertEqual(self.s.get("npm").meta["enforce"], "block")

    def test_violations_persist_across_sessions(self):
        self.assertIsNone(decision(self.bash("npm install a", sid="one")))
        self.assertEqual(decision(self.bash("npm install b", sid="two")), "deny")

    def test_a_different_command_never_counts(self):
        for _ in range(3):
            self.assertIsNone(self.bash("pnpm install"))
        self.assertNotIn("npm", self.s.load_state()["rules"])


class Reminders(Base):
    def test_informational_command_rule_is_injected_once_per_session(self):
        self.rule("compose", "Run docker compose with the dev file.", why="prod file needs secrets", scope="command",
                  match={"tool": "Bash", "pattern": "docker compose"})
        first = self.bash("docker compose up")
        self.assertIn("[compose]", context(first))
        self.assertIsNone(decision(first))
        self.assertIsNone(self.bash("docker compose down"))  # same session: not repeated
        self.assertIn("[compose]", context(self.bash("docker compose up", sid="s2")))
        st = self.s.load_state()
        self.assertEqual(st["rules"]["compose"]["hits"], 3)
        self.assertNotIn("violations", st["rules"]["compose"])  # not a prohibition: never escalates
        self.assertEqual(self.s.get("compose").meta["enforce"], "remind")

    def test_last_used_session_is_marked(self):
        self.rule("c", "Use the dev file.", scope="command", match={"tool": "Bash", "pattern": "compose"})
        st = self.s.load_state()
        st["session"]["count"] = 7
        self.s.save_state(st)
        self.bash("docker compose up")
        self.assertEqual(self.s.load_state()["rules"]["c"]["last_used_session"], 7)

    def test_context_is_capped_at_2000_chars(self):
        for i in range(30):
            self.rule("r%d" % i, "Reminder number %d: " % i + "word " * 30, why="a reason " * 5, scope="command",
                      match={"tool": "Bash", "pattern": "deploy"})
        text = context(self.bash("make deploy"))
        self.assertLessEqual(len(text), 2000)
        self.assertIn("more rule(s) not shown", text)

    def test_global_rules_without_match_are_left_to_native_loading(self):
        self.rule("plain", "Prefer small commits.")
        self.assertIsNone(self.bash("git commit"))
        self.assertFalse(self.exists(".claude/memory/state.json"))


class Prohibition(Base):
    def test_is_prohibition(self):
        def mk(body, **kw):
            return self.rule("x" + str(abs(hash(body)) % 999), body, scope="command",
                             match={"tool": "Bash", "pattern": "a"}, **kw).rule
        self.assertTrue(common.is_prohibition(mk("Never run a.")))
        self.assertTrue(common.is_prohibition(mk("Do not use a here.")))
        self.assertTrue(common.is_prohibition(mk("Use b for this.", instead="b")))
        self.assertFalse(common.is_prohibition(mk("Run a with the dev flag.")))


if __name__ == "__main__":
    unittest.main()
