import os
import unittest

import helpers
import claudemd
import store
from helpers import TODAY, rule_fields


class Base(helpers.TmpProject):
    def setUp(self):
        super().setUp()
        self.s = store.Store(self.dir)

    def scan(self, only=None):
        return claudemd.scan(self.dir, self.s.list_rules(), only=only)

    def kinds(self, **kw):
        return [(p["line_no"], p["kind"]) for p in self.scan(**kw)]

    def rule(self, rid, body, **kw):
        return self.s.upsert(rule_fields(id=rid, **kw), body, TODAY)


class References(Base):
    def test_broken_and_valid_file_refs(self):
        self.write("src/app.py", "x")
        self.write("CLAUDE.md", "Entry is `src/app.py`.\nConfig is `config/settings.yaml`.\nSee `node_modules/x/y.js`.\n"
                                "Build output goes to `dist/`.\nSet `.env` locally.\nSee https://example.com/a/b.html\n"
                                "Use `e.g.` or `v1.2.3` or `a/b` freely.\n")
        props = self.scan()
        self.assertEqual([(p["line_no"], p["kind"]) for p in props], [(2, "broken-ref")])
        self.assertIn("config/settings.yaml", props[0]["detail"])

    def test_gitignored_paths_are_generated_on_purpose(self):
        self.init_repo()
        self.write(".gitignore", "output/\n")
        self.write("CLAUDE.md", "Reports land in `output/report.html`.\n")
        self.assertEqual(self.scan(), [])

    def test_moved_file_gets_a_concrete_replacement(self):
        self.init_repo()
        self.write("lib/helpers.py", "def f():\n    return 1\n" * 15)
        self.commit_all("a")
        self.git("mv", "lib/helpers.py", "lib/utils.py")
        self.commit_all("b")
        self.write("CLAUDE.md", "Shared code lives in `lib/helpers.py`.\n")
        p = self.scan()[0]
        self.assertIn("moved to `lib/utils.py`", p["detail"])
        self.assertEqual(p["suggestion"], "replace `lib/helpers.py` with `lib/utils.py`")

    def test_bare_filename_found_elsewhere_is_fine(self):
        self.write("deep/dir/settings.py", "x")
        self.write("CLAUDE.md", "Edit `settings.py` for flags. Edit `missing.py` too.\n")
        self.assertEqual([p["detail"] for p in self.scan()], ["`missing.py` does not exist any more"])

    def test_npm_scripts(self):
        self.write("package.json", '{"scripts": {"build": "x", "test:unit": "y"}}')
        self.write("CLAUDE.md", "Build: `npm run build`\nTest: `npm run test:unt`\nPlain text npm run nothing here\n"
                                "```\npnpm run lint\n```\n")
        props = self.scan()
        self.assertEqual([(p["line_no"], p["kind"]) for p in props], [(2, "broken-script"), (5, "broken-script")])
        self.assertEqual(props[0]["suggestion"], "use `test:unit` instead")

    def test_make_targets_but_not_the_english_phrase(self):
        self.write("Makefile", "build:\n\techo\n")
        self.write("CLAUDE.md", "Run `make build`.\nRun `make deploy`.\nPlease make sure it works.\n")
        self.assertEqual(self.kinds(), [(2, "broken-script")])

    def test_no_package_json_means_nothing_to_check(self):
        self.write("CLAUDE.md", "Run `npm run build`.\n")
        self.assertEqual(self.scan(), [])

    def test_html_comments_are_skipped(self):
        self.write("CLAUDE.md", "<!-- see `gone/file.py` -->\n<!--\n`gone/other.py`\n-->\n")
        self.assertEqual(self.scan(), [])

    def test_no_claude_md(self):
        self.assertEqual(self.scan(), [])

    def test_dot_claude_claude_md_is_found(self):
        self.write(".claude/CLAUDE.md", "See `nope/file.py`.\n")
        self.assertEqual(self.scan()[0]["file"], os.path.join(".claude", "CLAUDE.md"))


class Rules(Base):
    def test_contradiction_with_a_replacement_rule(self):
        self.rule("pm", "Use pnpm instead of npm.", why="lockfile")
        self.write("CLAUDE.md", "Always use npm for installs.\nUse pnpm for installs.\nNever use npm here.\n")
        props = self.scan()
        self.assertEqual([(p["line_no"], p["kind"]) for p in props], [(1, "contradiction")])
        self.assertIn("rule pm", props[0]["detail"])
        self.assertIn("Use pnpm instead of npm.", props[0]["suggestion"])
        self.assertIn("ana", props[0]["suggestion"])

    def test_match_pattern_contradiction(self):
        self.rule("seed", "Run db:seed.", scope="command", match={"tool": "Bash", "pattern": "db:reset"},
                  instead="npm run db:seed")
        self.write("CLAUDE.md", "Reset with `npm run db:reset` when stuck.\nNever run `npm run db:reset`.\n")
        self.assertEqual(self.kinds(), [(1, "contradiction")])

    def test_forbidding_what_a_rule_prefers(self):
        self.rule("pm", "Use pnpm instead of npm.")
        self.write("CLAUDE.md", "Don't use pnpm in this repo.\n")
        self.assertEqual(self.kinds(), [(1, "contradiction")])

    def test_duplicate_of_a_rule(self):
        self.rule("t", "Write tests with pytest, not unittest.")
        self.write("CLAUDE.md", "- Write tests with pytest, not unittest\n- Something unrelated and long enough here\n")
        p = self.scan()
        self.assertEqual([(x["line_no"], x["kind"]) for x in p], [(1, "duplicate")])
        self.assertIn("remove the line", p[0]["suggestion"])

    def test_duplicate_lines_inside_claude_md(self):
        self.write("CLAUDE.md", "Keep functions small and focused.\nSomething else entirely different.\nKeep functions small and focused.\n")
        p = self.scan()
        self.assertEqual([(x["line_no"], x["detail"]) for x in p], [(3, "same as line 1")])

    def test_only_mode_checks_just_the_new_rule_and_skips_references(self):
        self.rule("a", "Use pnpm instead of npm.")
        self.rule("b", "Never use yarn for installs.")
        self.write("CLAUDE.md", "Always use npm.\nAlways use yarn.\nSee `gone/x.py`.\n")
        self.assertEqual(self.kinds(only=["a"]), [(1, "contradiction")])
        self.assertEqual(self.kinds(only=["b"]), [(2, "contradiction")])
        self.assertEqual(len(self.scan()), 3)

    def test_never_rewrites_claude_md(self):
        body = "Always use npm.\nSee `gone/x.py`.\n"
        p = self.write("CLAUDE.md", body)
        self.rule("a", "Use pnpm instead of npm.")
        before = os.stat(p).st_mtime_ns
        self.scan()
        self.assertEqual(helpers.rd(p), body)
        self.assertEqual(os.stat(p).st_mtime_ns, before)

    def test_render_is_short(self):
        self.rule("a", "Use pnpm instead of npm.")
        self.write("CLAUDE.md", "".join("Always use npm for thing %d.\n" % i for i in range(9)))
        text = claudemd.render(self.scan())
        self.assertIn("(+5 more)", text)
        self.assertLessEqual(len(text), 900)
        self.assertIn('CLAUDE.md:1 "Always use npm for thing 0."', text)


if __name__ == "__main__":
    unittest.main()
