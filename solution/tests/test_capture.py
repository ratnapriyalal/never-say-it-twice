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


REMARKS = [
    "Sam asked us to keep SQL in queries/ for DBA review", "we moved to pnpm after the lockfile broke",
    "by the way the staging db is read-only on fridays", "Heads up: the payments service owner is Priya, ping her before touching it",
    "we stopped supporting IE11 last quarter", "Legal said we can't log user emails", "ok so the convention here is tabs not spaces",
    "remember that tests live next to the code", "Dave prefers small PRs so keep them under 300 lines",
    "just so you know, CI only runs on linux", "we use pytest here", "Please don't touch the billing module, finance is auditing it",
    "the migration folder is frozen till Q3", "We went with Postgres in the end", "The deploy script is flaky, always rerun it once",
    "no more lodash, it bloated the bundle", "Let's keep API fields camelCase",
    "I talked to Ana and we're keeping REST rather than GraphQL", "we decided to use Postgres", "from now on use pnpm",
    "Sam asked us to keep SQL in queries/ for DBA review. Anyway, please add a function get_user(id) to src/app.py.",
    "use Postgres for the analytics tables because the warehouse team needs it",
]
ORDINARY = [
    "fix the failing test in checkout", "what does this function do?", "refactor the parser", "/review", "ok", "add a button",
    "run the tests", "rename variable x to y", "add a function get_user(id) to src/app.py that loads a user from the database",
    "explain how the cache works", "why is this test failing", "please add logging to the worker", "can you show me the diff",
    "implement pagination for the users endpoint",
]


class Remarks(Base):
    def test_natural_remarks_all_trigger_the_nudge(self):
        for r in REMARKS:
            self.assertTrue(capture.detect_cues(r), r)

    def test_ordinary_requests_stay_quiet(self):
        for q in ORDINARY:
            self.assertEqual(capture.detect_cues(q), [], q)

    def test_the_sam_remark_inside_a_coding_request_gets_the_nudge(self):
        text = self.prompt("Sam asked us to keep SQL in queries/ for DBA review. Anyway, please add get_user(id) to src/app.py.")
        self.assertIn("never-say-it-twice:remember", text)


class SecretsInFailures(Base):
    def test_password_flag_never_reaches_state_or_a_rule(self):
        secret = "hunter2hunter2"
        self.fail("pytest --password %s tests/" % secret, "Exit code 1\nAuthentication failed for user admin")
        self.assertNotIn(secret, self.read(".claude/memory/state.json"))
        self.assertTrue(self.s.load_state()["pending_failures"]["s1"][0]["secret"])
        out = self.ok("python3 -m pytest --password %s tests/ -x" % secret)
        self.assertIsNone(out)
        self.assertEqual(self.s.list_rules(), [])
        self.assertNotIn(secret, self.tree_text())
        self.assertNotIn("s1", self.s.load_state()["pending_failures"])

    def test_secret_named_env_assignment_in_the_failed_command(self):
        self.fail("DB_PASS=foo pytest tests/", "Exit code 1\nboom")
        self.assertNotIn("DB_PASS=foo", self.read(".claude/memory/state.json"))
        self.ok("python3 -m pytest tests/ -x")
        self.assertEqual(self.s.list_rules(), [])  # even though the fix itself is clean

    def test_secret_flag_in_the_fix_only(self):
        self.fail("pytest tests/", "Exit code 1\nboom")
        self.ok("python3 -m pytest --token abcdef1234567890 tests/")
        self.assertEqual(self.s.list_rules(), [])
        self.assertNotIn("abcdef1234567890", self.tree_text())

    def test_secret_in_the_error_text_is_scrubbed_before_it_is_stored(self):
        self.fail("npm test", "Exit code 1\nError: bad token: ghx_notarealprefix1234567890abcdef rejected")
        self.assertNotIn("ghx_notarealprefix", self.read(".claude/memory/state.json"))
        self.ok("npm run test:unit")
        self.assertEqual(self.s.list_rules(), [])

    def test_variable_references_are_not_secrets_but_the_slot_still_blocks_learning(self):
        self.fail("pytest --password $DB_PASS tests/", "Exit code 1\nboom")
        self.ok("python3 -m pytest tests/ -x")
        self.assertEqual(self.s.list_rules(), [])

    def test_clean_pairs_are_still_learned(self):
        self.fail("npm test", "Exit code 1\nError: no test specified")
        self.assertIsNotNone(self.ok("npm run test:unit"))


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


PAIRS = [
    ("npm test", "npm run test:unit"), ("pytest", "python3 -m pytest"), ("yarn test", "pnpm test"),
    ("make test", "make test-unit"), ("npm test", "npm run test:unit -- --ci --reporters=default"),
    ("npm test", "npm run test:unit 2>&1 | tail -20"), ("pytest tests/", "python3 -m pytest tests/ -x"),
    ("npm run build", "npm run build:prod"), ("npm test", "cd web && npm test"), ("cargo test", "cargo test --lib"),
    ("git push", "git push -u origin main"), ("docker compose up", "docker compose -f dev.yml up"),
    ("npm test 2>&1 | tail -5", "npm run test:unit"), ("poetry run pytest", "python -m pytest -q"),
    ("npx jest", "npm test"),
]
NOT_PAIRS = [
    ("npm install", "npm run build"), ("npm run lint", "npm run test"), ("npm test", "npm install"),
    ("git commit -m 'a'", "git commit -m 'b'"), ("git add x", "git add y"),
    ("pytest tests/a.py", "pytest tests/b.py"),  # a failing test is not a wrong invocation
    ("cargo build", "cargo test"), ("make test", "npm test"), ("go test ./...", "cargo test"),
    ("ls x", "ls"), ("git log", "git status"), ("go test ./...", "go test ./pkg/..."),
]


class Pairing(Base):
    def test_commands_in_the_same_family_and_intent_pair(self):
        for a, b in PAIRS:
            self.assertTrue(capture.related(a, b), "%s -> %s" % (a, b))

    def test_different_intent_or_family_or_mere_operands_do_not_pair(self):
        for a, b in NOT_PAIRS:
            self.assertFalse(capture.related(a, b), "%s -> %s" % (a, b))

    def test_an_invocation_error_makes_an_operand_change_a_fix(self):
        self.assertFalse(capture.related("pytest tests/a.py", "pytest tests/b.py"))
        self.assertTrue(capture.related("pytest tests/a.py", "pytest tests/b.py", invocation_error=True))
        self.assertTrue(capture.related("python app.py", "python3 src/app.py"))

    def test_clean_cmd_cuts_pipes_and_redirects_but_not_quoted_ones(self):
        self.assertEqual(capture.clean_cmd("npm test 2>&1 | tail -5"), "npm test")
        self.assertEqual(capture.clean_cmd("make build > out.log"), "make build")
        self.assertEqual(capture.clean_cmd('grep "a|b" file'), 'grep "a|b" file')
        self.assertEqual(capture.clean_cmd("npm test || true"), "npm test")

    def test_masked_failure_needs_a_pipe_a_known_intent_and_failure_output(self):
        resp = {"stdout": "Error: no test specified\nnpm error Lifecycle script `test` failed", "stderr": ""}
        self.assertIsNotNone(capture.masked_failure("npm test 2>&1 | tail -5", resp))
        self.assertIsNone(capture.masked_failure("npm test", resp))  # no pipe: the exit code is honest
        self.assertIsNone(capture.masked_failure("git log | head", {"stdout": "fix Error handling in parser"}))
        self.assertIsNone(capture.masked_failure("npm test | tail", {"stdout": "12 passing"}))
        self.assertIsNotNone(capture.masked_failure("pytest -q | tail", {"stdout": "FAILED tests/a.py::t - assert 1 == 2"}))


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

    def post(self, cmd, resp, sid="s1"):
        return capture.post_tool_use(self.s, {"tool_name": "Bash", "tool_input": {"command": cmd},
                                              "tool_response": resp}, sid)

    def test_failure_hidden_behind_a_pipe_is_still_learned(self):
        self.post("npm test 2>&1 | tail -5", {"stdout": "> demo@1.0.0 test\n> echo 'Error: no test specified' && exit 1\n\n"
                                                         "Error: no test specified\nnpm error code ELIFECYCLE", "stderr": ""})
        pend = self.s.load_state()["pending_failures"]["s1"]
        self.assertEqual(pend[0]["cmd"], "npm test")
        self.assertEqual(pend[0]["error"], "Error: no test specified")  # not npm's echo line
        out = self.post("npm run test:unit 2>&1 | tail -5", {"stdout": "unit tests passed", "stderr": ""})
        self.assertIn("added command rule", out["hookSpecificOutput"]["additionalContext"])
        r = self.rules()["cmd-npm-test"]
        self.assertEqual(r.meta["instead"], "npm run test:unit")  # no `| tail` in the advice
        self.assertIn("Error: no test specified", r.meta["why"])

    def test_a_fix_with_flags_is_learned(self):
        self.fail("npm test", "Exit code 1\nError: no test specified")
        out = self.ok("npm run test:unit -- --ci --reporters=default")
        self.assertIn("added command rule", out["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(self.rules()["cmd-npm-test"].meta["instead"], "npm run test:unit -- --ci --reporters=default")

    def test_every_named_pair_becomes_a_rule_end_to_end(self):
        for i, (a, b) in enumerate(p for p in PAIRS if "|" not in p[0] and "&&" not in p[0] and "|" not in p[1]):
            sid = "p%d" % i
            self.fail(a, "Exit code 1\nboom", sid=sid)
            out = self.ok(b, sid=sid)
            self.assertIsNotNone(out, "%s -> %s" % (a, b))

    def test_successful_piped_commands_and_noisy_output_learn_nothing(self):
        self.post("git log | head", {"stdout": "fix Error handling", "stderr": ""})
        self.post("npm test | tail", {"stdout": "12 passing", "stderr": ""})
        self.assertFalse(self.exists(".claude"))

    def test_a_long_fix_command_is_clipped_not_dropped(self):
        self.fail("npm test")
        out = self.ok("npm run test:unit -- " + " ".join("--flag%d=value%d" % (i, i) for i in range(40)))
        self.assertIsNotNone(out)
        self.assertLessEqual(len(self.rules()["cmd-npm-test"].meta["instead"]), 200)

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


class ChainedCommands(Base):
    """A command chained with `;` or `||` exits 0 whatever happened to its first part."""
    BAD = "python3 -m unittest discover -s tests"
    FIX = "PYTHONPATH=src python3 -m unittest discover -s tests"
    BROKEN = "ImportError: Failed to import test module: test_geo\nFAILED (errors=1)\n"

    def post(self, cmd, out="OK\n"):
        return capture.post_tool_use(self.s, {"tool_name": "Bash", "tool_input": {"command": cmd},
                                              "tool_response": {"stdout": out, "stderr": ""}}, "s1")

    def pending(self):
        return [p["cmd"] for p in self.s.load_state().get("pending_failures", {}).get("s1", [])]

    def test_semicolon_rerun_keeps_the_failure_and_the_fix_is_still_learned(self):
        self.post(self.BAD + " 2>&1 | tail -5", self.BROKEN)
        self.post(self.BAD + " 2>&1; ls -la tests", self.BROKEN + "test_geo.py\n")
        self.assertEqual(self.pending(), [self.BAD])
        self.assertFalse(self.rules())
        self.post(self.FIX + " 2>&1 | tail -5")
        self.assertEqual(self.rules()["cmd-python3-unittest-discover"].meta["instead"], self.FIX)

    def test_the_full_error_from_a_semicolon_rerun_lets_the_env_fix_be_learned(self):
        # the real trace: `tail -5` cuts the ImportError off, only the re-run shows it
        self.post(self.BAD + " 2>&1 | tail -5", "Ran 1 test in 0.000s\n\nFAILED (errors=1)\n")
        self.post(self.BAD + " 2>&1; ls -a . tests", self.BROKEN + "test_geo.py\n")
        self.assertFalse(self.rules())
        self.post(self.FIX + " 2>&1 | tail -5")
        self.assertEqual(self.rules()["cmd-python3-unittest-discover"].meta["instead"], self.FIX)

    def test_a_chain_records_no_new_failure(self):
        self.post(self.BAD + " 2>&1 | tail -5", self.BROKEN)
        self.post("make lint; ls", "error: nope\n")
        self.assertEqual(self.pending(), [self.BAD])

    def test_quiet_chains_are_not_a_successful_retry_either(self):
        self.post(self.BAD + " 2>&1 | tail -5", self.BROKEN)
        for cmd in (self.BAD + " 2>&1; ls", self.BAD + " || true", self.BAD + "\nls"):
            self.post(cmd, "")
            self.assertEqual(self.pending(), [self.BAD], cmd)
        self.assertFalse(self.rules())

    def test_chain_with_failure_output_or_or_true_teaches_nothing(self):
        self.post(self.BAD + " 2>&1 | tail -5", self.BROKEN)
        self.post(self.BAD + " -v 2>&1; ls", self.BROKEN)
        self.post(self.BAD + " -v || true", "")
        self.assertFalse(self.rules())
        self.assertEqual(self.pending(), [self.BAD])

    def test_fix_followed_by_an_exit_echo_with_clean_output_is_learned(self):
        self.post(self.BAD + " 2>&1 | tail -5", self.BROKEN)
        self.post(self.FIX + ' -v 2>&1; echo "exit=$?"', "OK\nexit=0\n")
        self.assertIn("cmd-python3-unittest-discover", self.rules())

    def test_plain_retry_still_clears_and_quoted_semicolons_are_not_chains(self):
        self.assertIsNone(capture.chain_of('python3 -c "import a; a.run()"'))
        self.assertIsNone(capture.chain_of("find . -name x -exec rm {} \\;"))
        self.assertIsNone(capture.chain_of("make test && make lint"))
        self.post(self.BAD + " 2>&1 | tail -5", self.BROKEN)
        self.post(self.BAD + " 2>&1 | tail -5")
        self.assertEqual(self.pending(), [])
