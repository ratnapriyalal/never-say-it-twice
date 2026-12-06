import json
import os
import subprocess
import sys
import unittest

import helpers
from helpers import fake

ENGINE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "engine", "cli.py")
WRAPPER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts", "nsit")


class Cli(helpers.TmpProject):
    def run_cli(self, *args, stdin=""):
        p = subprocess.run([sys.executable, "-B", ENGINE, "--project", self.dir] + list(args),
                           input=stdin, capture_output=True, text=True)
        return p.returncode, p.stdout, p.stderr

    def test_add_list_update_expire(self):
        rc, out, _ = self.run_cli("rule", "add", "--id", "no-reset", "--who", "Dave and I", "--why", "shared seed data",
                                  "--text", "Run db:seed, never db:reset.", "--expires-when", "tag:v2",
                                  "--anchor", "package.json#db:reset")
        self.assertEqual(rc, 0, out)
        self.assertIn("added rule no-reset -> .claude/rules/no-reset.md", out)
        rc, out, _ = self.run_cli("rule", "list", "--json")
        data = json.loads(out)
        self.assertEqual(data[0]["meta"]["anchors"], [{"file": "package.json", "script": "db:reset"}])
        self.assertEqual(data[0]["meta"]["who"], "Dave and I")
        rc, out, _ = self.run_cli("rule", "update", "no-reset", "--why", "staging team shares it")
        self.assertIn("updated rule no-reset", out)
        rc, out, _ = self.run_cli("rule", "list")
        self.assertIn("no-reset", out)
        self.assertIn("tag:v2", out)
        rc, out, _ = self.run_cli("rule", "expire", "no-reset", "--reason", "v2 shipped")
        self.assertIn("archive/no-reset.md", out)
        self.assertIn("no active rules", self.run_cli("rule", "list")[1])
        self.assertIn("no-reset", self.run_cli("rule", "list", "--archived")[1])

    def test_a_contradicting_add_says_it_replaced_the_old_rule(self):
        self.run_cli("rule", "add", "--topic", "api naming", "--why", "legacy", "--scope", "path", "--paths", "src/api/**",
                     "--text", "Name things in src/api/ in snake_case.")
        rc, out, _ = self.run_cli("rule", "add", "--topic", "api casing", "--why", "frontend", "--scope", "path",
                                  "--paths", "src/api/**", "--text", "Use camelCase instead of snake_case in src/api/.")
        self.assertEqual(rc, 0)
        self.assertIn("updated rule api-naming", out)
        self.assertIn("replaced api-naming instead of adding a second rule", out)
        rules = json.loads(self.run_cli("rule", "list", "--json")[1])
        self.assertEqual([r["body"] for r in rules], ["Use camelCase instead of snake_case in src/api/."])

    def test_who_falls_back_to_git_then_project_user(self):
        subprocess.run(["git", "init", "-q"], cwd=self.dir, check=True)
        subprocess.run(["git", "config", "user.name", "Rita Git"], cwd=self.dir, check=True)
        self.run_cli("rule", "add", "--id", "a", "--why", "w", "--text", "t one")
        meta = json.loads(self.run_cli("rule", "list", "--json")[1])[0]["meta"]
        self.assertEqual(meta["who"], "Rita Git")
        # an email passed as who never lands in the file; falls back to git
        self.run_cli("rule", "add", "--id", "b", "--who", "x@y.io", "--why", "w", "--text", "t two")
        metas = {m["meta"]["id"]: m["meta"] for m in json.loads(self.run_cli("rule", "list", "--json")[1])}
        self.assertEqual(metas["b"]["who"], "Rita Git")
        self.assertNotIn("@", self.tree_text())

    def test_errors_exit_1_with_a_plain_message(self):
        rc, out, err = self.run_cli("rule", "add", "--why", "w")
        self.assertEqual((rc, out), (1, ""))
        self.assertIn("--text is required", err)
        rc, _, err = self.run_cli("rule", "add", "--text", "t", "--why", "w", "--expires-when", "after launch")
        self.assertEqual(rc, 1)
        self.assertIn("expires_when must be", err)
        rc, _, err = self.run_cli("rule", "expire", "ghost")
        self.assertEqual(rc, 1)
        self.assertIn("no active rule", err)

    def test_secret_is_redacted_and_reported_by_label_only(self):
        secret = fake("api")
        rc, out, _ = self.run_cli("rule", "add", "--id", "s", "--why", "w", "--text", "key is " + secret)
        self.assertEqual(rc, 0)
        self.assertIn("redacted", out)
        self.assertNotIn(secret, out)
        self.assertNotIn(secret, self.tree_text())

    def test_block_rule_flags(self):
        rc, out, _ = self.run_cli("rule", "add", "--id", "b", "--who", "ana", "--why", "w", "--text", "no reset",
                                  "--enforce", "block", "--match-tool", "Bash", "--match-pattern", "db:reset",
                                  "--instead", "npm run db:seed")
        self.assertEqual(rc, 0, out)
        meta = json.loads(self.run_cli("rule", "list", "--json")[1])[0]["meta"]
        self.assertEqual(meta["match"], {"tool": "Bash", "pattern": "db:reset"})

    def test_hook_stub_is_silent_and_exits_zero(self):
        for ev in ["sessionstart", "pretooluse", "posttooluse", "posttoolusefailure", "userpromptsubmit", "stop"]:
            rc, out, err = self.run_cli("hook", ev, stdin='{"cwd": "/x"}')
            self.assertEqual((rc, err), (0, ""), ev)
            if ev == "sessionstart":  # only the standing directive
                self.assertIn("whenever the person mentions", json.loads(out)["hookSpecificOutput"]["additionalContext"])
            else:
                self.assertEqual(out, "", ev)

    def test_wrapper_runs_the_engine(self):
        p = subprocess.run([WRAPPER, "--project", self.dir, "rule", "list"], capture_output=True, text=True)
        self.assertEqual((p.returncode, p.stdout.strip()), (0, "no active rules"))

    def test_wrapper_without_python3_is_graceful(self):
        sh = "/bin/sh"
        p = subprocess.run([sh, WRAPPER, "rule", "list"], capture_output=True, text=True,
                           env={"PATH": "/nonexistent-dir"})
        self.assertEqual(p.returncode, 0)
        self.assertEqual(p.stdout, "")
        self.assertIn("python3 not found", p.stderr)


if __name__ == "__main__":
    unittest.main()
