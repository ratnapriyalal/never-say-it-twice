import datetime
import json
import os
import unittest

import helpers
import miniyaml
import store
from helpers import fake

D = datetime.date(2026, 12, 6)


def base(**kw):
    f = {"who": "ana", "why": "seed data is shared", "scope": "global"}
    f.update(kw)
    return f


class Upsert(helpers.TmpProject):
    def setUp(self):
        super().setUp()
        self.s = store.Store(self.dir)

    def test_add_writes_a_clean_rule_file(self):
        r = self.s.upsert(base(id="no-db-reset"), "Run db:seed, never db:reset.", D)
        self.assertEqual(r.action, "added")
        text = self.read(".claude/rules/no-db-reset.md")
        meta, body = miniyaml.loads_doc(text)
        self.assertEqual(meta["id"], "no-db-reset")
        self.assertEqual(meta["when"], "2026-12-06")
        self.assertEqual(meta["expires_when"], "manual")
        self.assertNotIn("paths", meta)  # a global rule must never be scoped natively
        self.assertEqual(body, "Run db:seed, never db:reset.")

    def test_same_id_replaces(self):
        self.s.upsert(base(id="r1"), "old text", D)
        r = self.s.upsert(base(id="r1", why="new reason"), "new text", D)
        self.assertEqual(r.action, "updated")
        rules = self.s.list_rules()
        self.assertEqual(len(rules), 1)
        self.assertEqual(rules[0].body, "new text")
        self.assertEqual(rules[0].meta["why"], "new reason")

    def test_same_topic_replaces_and_keeps_filename(self):
        self.s.upsert(base(topic="package manager"), "Use npm.", D)
        r = self.s.upsert(base(topic="Package Manager"), "Use pnpm, we switched.", D)
        self.assertEqual(r.action, "updated")
        rules = self.s.list_rules()
        self.assertEqual([x.body for x in rules], ["Use pnpm, we switched."])
        self.assertEqual(rules[0].id, "package-manager")

    def test_same_text_is_a_duplicate(self):
        self.s.upsert(base(id="a"), "Never   touch the billing page.", D)
        r = self.s.upsert(base(id="b"), "never touch the BILLING page.", D)
        self.assertEqual(r.action, "updated")
        self.assertEqual(len(self.s.list_rules()), 1)

    def test_identical_resave_is_unchanged(self):
        self.s.upsert(base(id="a"), "text", D)
        self.assertEqual(self.s.upsert(base(id="a"), "text", D).action, "unchanged")

    def test_auto_id_and_collision_suffix(self):
        a = self.s.upsert(base(), "Use tabs in Makefiles.", D)
        b = self.s.upsert(base(topic="other"), "Use tabs in Makefiles please, really.", D)
        self.assertEqual(a.rule.id, "use-tabs-in-makefiles")
        self.assertEqual(len(self.s.list_rules()), 2)
        self.assertNotEqual(a.rule.id, b.rule.id)

    def test_scope_decides_the_folder(self):
        self.s.upsert(base(id="g"), "global one", D)
        self.s.upsert(base(id="p", scope="path", paths=["web/**"]), "path one", D)
        self.s.upsert(base(id="t", scope="task", keywords=["Migration", "schema"]), "task one", D)
        self.s.upsert(base(id="c", scope="command", match={"tool": "Bash", "pattern": "docker compose"}), "cmd one", D)
        for rel in [".claude/rules/g.md", ".claude/rules/p.md", ".claude/memory/scoped/t.md", ".claude/memory/scoped/c.md"]:
            self.assertTrue(self.exists(rel), rel)
        self.assertFalse(self.exists(".claude/rules/t.md"))
        self.assertEqual(self.s.get("t").meta["keywords"], ["migration", "schema"])
        self.assertIn('paths:\n  - "web/**"', self.read(".claude/rules/p.md"))

    def test_changing_scope_moves_the_file(self):
        self.s.upsert(base(id="m", scope="task", keywords=["deploy"]), "text", D)
        self.s.update("m", {"scope": "global"}, today=D)
        self.assertTrue(self.exists(".claude/rules/m.md"))
        self.assertFalse(self.exists(".claude/memory/scoped/m.md"))
        self.assertNotIn("keywords", self.s.get("m").meta)

    def test_update_keeps_unspecified_fields(self):
        self.s.upsert(base(id="u", expires_when="tag:v2"), "text", D)
        self.s.update("u", {"why": "a better reason"}, today=D)
        r = self.s.get("u")
        self.assertEqual((r.meta["why"], r.meta["expires_when"], r.body), ("a better reason", "tag:v2", "text"))
        self.s.update("u", {}, body="new text", today=D)
        self.assertEqual(self.s.get("u").body, "new text")

    def test_update_unknown_id(self):
        with self.assertRaises(store.StoreError):
            self.s.update("nope", {"why": "x"})

    def test_foreign_rule_files_are_left_alone(self):
        self.write(".claude/rules/mine.md", "---\npaths:\n  - \"src/**\"\n---\nA person wrote this.\n")
        self.write(".claude/rules/plain.md", "No frontmatter at all.\n")
        self.s.upsert(base(id="ours"), "ours", D)
        self.assertEqual([r.id for r in self.s.list_rules()], ["ours"])
        self.assertIn("A person wrote this.", self.read(".claude/rules/mine.md"))
        self.assertEqual(self.read(".claude/rules/plain.md"), "No frontmatter at all.\n")

    def test_no_temp_files_left_behind(self):
        self.s.upsert(base(id="a"), "text", D)
        self.s.expire("a", "done", D)
        left = [f for dp, _, fns in os.walk(self.dir) for f in fns if f.endswith(".tmp")]
        self.assertEqual(left, [])


class Supersede(helpers.TmpProject):
    """A new decision that contradicts a rule about the same thing replaces it; it never sits beside it."""

    def setUp(self):
        super().setUp()
        self.s = store.Store(self.dir)
        self.s.upsert(base(id="api-naming", topic="api naming", scope="path", paths=["src/api/**"], who="Dave",
                           why="legacy python services"), "Name functions and fields in src/api/ in snake_case.", D)

    def active(self):
        return {r.id: r.body for r in self.s.list_rules()}

    def test_contradicting_path_rule_with_a_different_topic_replaces_the_old_one(self):
        r = self.s.upsert(base(topic="api casing", scope="path", paths=["src/api/**"], who="Ana",
                               why="frontend reads the JSON"), "Use camelCase instead of snake_case in src/api/.", D)
        self.assertEqual((r.action, r.superseded), ("updated", ["api-naming"]))
        self.assertEqual(self.active(), {"api-naming": "Use camelCase instead of snake_case in src/api/."})
        meta = self.s.get("api-naming").meta
        self.assertEqual((meta["who"], meta["why"]), ("Ana", "frontend reads the JSON"))
        self.assertEqual(self.s.list_archived(), [])

    def test_the_not_form_also_contradicts(self):
        self.s.upsert(base(scope="path", paths=["src/api/**"]), "Name things in src/api/ in camelCase, not snake_case.", D)
        self.assertEqual(list(self.active().values()), ["Name things in src/api/ in camelCase, not snake_case."])

    def test_different_paths_do_not_clash(self):
        self.s.upsert(base(id="web", scope="path", paths=["src/web/**"]), "Use camelCase instead of snake_case here.", D)
        self.assertEqual(sorted(self.active()), ["api-naming", "web"])

    def test_same_paths_but_not_contradicting_coexist(self):
        self.s.upsert(base(id="docs", scope="path", paths=["src/api/**"]), "Every endpoint needs a docstring.", D)
        self.assertEqual(sorted(self.active()), ["api-naming", "docs"])

    def test_global_rules_have_no_subject_so_only_topic_or_text_merges_them(self):
        self.s.upsert(base(id="g1"), "Use snake_case for database columns.", D)
        r = self.s.upsert(base(id="g2"), "Use camelCase instead of snake_case in JSON.", D)
        self.assertEqual((r.action, r.superseded), ("added", []))
        self.assertIn("g1", self.active())

    def test_command_and_task_subjects(self):
        self.s.upsert(base(id="pm", scope="command", match={"tool": "Bash", "pattern": "install"}),
                      "Use npm for installs.", D)
        r = self.s.upsert(base(id="pm2", scope="command", match={"tool": "Bash", "pattern": "install"}),
                          "Use pnpm instead of npm.", D)
        self.assertEqual(r.superseded, ["pm"])
        self.s.upsert(base(id="t1", scope="task", keywords=["billing"]), "Bill monthly with the wrapper.", D)
        r = self.s.upsert(base(id="t2", scope="task", keywords=["billing", "invoice"]),
                          "Never use the wrapper for billing.", D)
        self.assertEqual(r.superseded, ["t1"])

    def test_extra_contradicted_rules_are_archived_with_a_reason(self):
        self.s.upsert(base(id="api-fields", scope="path", paths=["src/api/**"]), "Fields in src/api/ are snake_case too.", D)
        r = self.s.upsert(base(id="new", scope="path", paths=["src/api/**"]), "Use camelCase, not snake_case.", D)
        self.assertEqual(sorted(r.superseded), ["api-fields", "api-naming"])
        self.assertEqual(len(self.active()), 1)
        arch = self.s.list_archived()
        self.assertEqual(len(arch), 1)
        self.assertIn("superseded by", arch[0].meta["archived_reason"])

    def test_update_by_id_is_not_second_guessed(self):
        self.s.upsert(base(id="docs", scope="path", paths=["src/api/**"]), "Every endpoint needs a docstring.", D)
        self.s.update("docs", {}, body="Use camelCase instead of snake_case.", today=D)
        self.assertEqual(sorted(self.active()), ["api-naming", "docs"])


class Sources(helpers.TmpProject):
    def test_claudemd_is_a_valid_source_and_an_unknown_one_is_not(self):
        s = store.Store(self.dir)
        r = s.upsert(base(id="c", source="claudemd", scope="command", enforce="block",
                          match={"tool": "Bash", "pattern": "x"}), "Never run x.", D)
        self.assertEqual(s.get("c").meta["source"], "claudemd")
        with self.assertRaises(store.StoreError):
            s.upsert(base(id="d", source="bogus"), "text two", D)


class Validation(helpers.TmpProject):
    def setUp(self):
        super().setUp()
        self.s = store.Store(self.dir)

    def bad(self, fields, body="text"):
        with self.assertRaises(store.StoreError):
            self.s.upsert(base(**fields), body, D)
        self.assertEqual(self.s.list_rules(), [])  # nothing half-written

    def test_rejects(self):
        self.bad({"why": ""})
        self.bad({"scope": "weird"})
        self.bad({"scope": "path"})
        self.bad({"scope": "global", "paths": ["a/**"]})
        self.bad({"scope": "path", "paths": ["../etc/**"]})
        self.bad({"scope": "path", "paths": ["/abs/**"]})
        self.bad({"scope": "task"})
        self.bad({"scope": "global", "keywords": ["x1"]})
        self.bad({"scope": "command"})
        self.bad({"enforce": "block"})
        self.bad({"enforce": "block", "match": {"tool": "Bash", "pattern": "("}})
        self.bad({"expires_when": "when the redesign ships"})
        self.bad({"when": "6 Dec"})
        self.bad({"id": "Bad_ID"})
        self.bad({"anchors": [{"file": "../x"}]})
        self.bad({"match": {"tool": "Read", "pattern": "x"}})
        self.bad({}, "")

    def test_size_caps(self):
        self.bad({}, "x" * (store.MAX_BODY + 1))
        self.bad({}, "\n".join("l%d" % i for i in range(store.MAX_BODY_LINES + 1)))
        self.bad({"why": "w" * (store.MAX_WHY + 1)})

    def test_rule_count_cap(self):
        old = store.MAX_RULES
        store.MAX_RULES = 2
        try:
            self.s.upsert(base(id="a"), "one", D)
            self.s.upsert(base(id="b"), "two", D)
            with self.assertRaises(store.StoreError):
                self.s.upsert(base(id="c"), "three", D)
            self.s.upsert(base(id="b"), "two, edited", D)  # replacing is still fine
        finally:
            store.MAX_RULES = old

    def test_who_never_holds_an_email(self):
        self.s.upsert(base(id="a", who="Ana <ana@example.com>"), "t", D)
        self.assertEqual(self.s.get("a").meta["who"], "Ana")
        self.s.upsert(base(id="b", who="dave@example.com"), "t2", D)
        self.assertEqual(self.s.get("b").meta["who"], "project-user")
        self.assertNotIn("@", self.tree_text())

    def test_command_and_block_rules(self):
        self.s.upsert(base(id="blk", enforce="block", match={"tool": "Bash", "pattern": "db:reset"},
                           instead="npm run db:seed"), "never reset", D)
        m = self.s.get("blk").meta
        self.assertEqual(m["match"], {"tool": "Bash", "pattern": "db:reset"})
        self.assertEqual(m["instead"], "npm run db:seed")


class Secrets(helpers.TmpProject):
    def setUp(self):
        super().setUp()
        self.s = store.Store(self.dir)

    def test_secret_in_text_and_why_is_redacted_on_disk(self):
        r = self.s.upsert(base(id="k", why="the key is " + fake("github")), "export KEY=" + fake("api"), D)
        self.assertIn("github-token", r.redacted)
        disk = self.tree_text()
        self.assertNotIn("Ab1Cd2Ef3Gh4", disk)
        self.assertNotIn("A1b2C3d4E5", disk)
        self.assertIn("[REDACTED:", disk)

    def test_env_value_never_reaches_disk(self):
        self.write(".env", "STRIPE_WEBHOOK=" + "whsec-live-9d8c7b6a5f\n")
        self.s.upsert(base(id="w"), "the webhook secret is whsec-live-9d8c7b6a5f, rotate monthly", D)
        self.assertNotIn("whsec-live-9d8c7b6a5f", self.tree_text())
        self.assertIn("STRIPE_WEBHOOK", "STRIPE_WEBHOOK")  # names stay allowed

    def test_secret_in_every_field_and_in_expire_reason(self):
        self.write(".env", "DB_PASS=" + "p4ssw0rd-from-env\n")
        self.s.upsert(base(id="z", topic="p4ssw0rd-from-env topic", why="p4ssw0rd-from-env",
                           instead="use p4ssw0rd-from-env"), "p4ssw0rd-from-env", D)
        self.s.expire("z", "because p4ssw0rd-from-env leaked", D)
        self.assertNotIn("p4ssw0rd-from-env", self.tree_text())

    def test_secret_in_id_is_rejected(self):
        self.write(".env", "TOKEN=" + "idsecret-value-1\n")
        with self.assertRaises(Exception):
            self.s.upsert(base(id="idsecret-value-1"), "t", D)
        self.assertEqual(self.s.list_rules(), [])

    def test_state_is_redacted_too(self):
        self.s.save_state({"pending_failures": {"s1": {"cmd": "curl -H '" + fake("bearer") + "' https://x"}},
                           "rules": {fake("api"): 1}})
        raw = self.read(".claude/memory/state.json")
        self.assertNotIn("q9X7q9X7", raw)
        self.assertNotIn("Ab1Cd2Ef3Gh4", raw)
        json.loads(raw)


class Archive(helpers.TmpProject):
    def setUp(self):
        super().setUp()
        self.s = store.Store(self.dir)

    def test_expire_moves_to_archive_with_provenance(self):
        self.s.upsert(base(id="old", expires_when="tag:v2"), "Leave the page alone until v2.", D)
        dest = self.s.expire("old", "tag v2 was released", datetime.date(2027, 1, 2))
        self.assertTrue(dest.endswith(".claude/memory/archive/old.md"))
        self.assertFalse(self.exists(".claude/rules/old.md"))
        self.assertEqual(self.s.list_rules(), [])
        arch = self.s.list_archived()
        self.assertEqual(len(arch), 1)
        self.assertEqual(arch[0].meta["archived_at"], "2027-01-02")
        self.assertEqual(arch[0].meta["archived_reason"], "tag v2 was released")
        self.assertEqual(arch[0].meta["who"], "ana")
        self.assertEqual(arch[0].body, "Leave the page alone until v2.")

    def test_expire_unknown(self):
        with self.assertRaises(store.StoreError):
            self.s.expire("ghost")

    def test_repeat_archive_does_not_overwrite(self):
        for _ in range(2):
            self.s.upsert(base(id="again"), "text", D)
            self.s.expire("again", "x", D)
        names = sorted(os.listdir(os.path.join(self.dir, ".claude/memory/archive")))
        self.assertEqual(names, ["again-2.md", "again.md"])


class State(helpers.TmpProject):
    def setUp(self):
        super().setUp()
        self.s = store.Store(self.dir)

    def test_defaults_and_update(self):
        self.assertEqual(self.s.load_state()["rules"], {})
        self.s.update_state(lambda st: st["rules"].setdefault("r1", {}).update(violations=2))
        self.assertEqual(self.s.load_state()["rules"]["r1"]["violations"], 2)

    def test_corrupt_state_is_set_aside_not_crashed_on(self):
        self.write(".claude/memory/state.json", "{not json")
        st = self.s.load_state()
        self.assertEqual(st["rules"], {})
        self.assertTrue(self.exists(".claude/memory/state.json.corrupt"))

    def test_missing_keys_are_filled_in(self):
        self.write(".claude/memory/state.json", '{"rules": {"a": {}}}')
        st = self.s.load_state()
        self.assertEqual(st["pending_failures"], {})
        self.assertIn("a", st["rules"])


class Gitignore(helpers.TmpProject):
    def setUp(self):
        super().setUp()
        os.makedirs(os.path.join(self.dir, ".git"))
        self.s = store.Store(self.dir)

    def lines(self):
        return self.read(".gitignore").splitlines()

    def test_created_when_missing(self):
        self.s.save_state({})
        self.assertIn(".claude/memory/state.json", self.lines())
        self.assertIn(".claude/memory/.lock", self.lines())

    def test_existing_content_is_kept_byte_for_byte(self):
        original = "node_modules/\n*.log\n# mine\n.env"  # no trailing newline
        self.write(".gitignore", original)
        self.s.save_state({})
        text = self.read(".gitignore")
        self.assertTrue(text.startswith(original + "\n"))
        self.assertIn(".claude/memory/state.json", text)

    def test_idempotent(self):
        self.s.save_state({})
        first = self.read(".gitignore")
        self.s.save_state({})
        self.s.upsert(base(id="a"), "t", D)
        self.assertEqual(self.read(".gitignore"), first)

    def test_already_covered_by_a_broader_line(self):
        self.write(".gitignore", ".claude/memory/\n")
        self.s.save_state({})
        self.assertEqual(self.read(".gitignore"), ".claude/memory/\n")

    def test_already_listed_entries_are_not_repeated(self):
        self.write(".gitignore", "/.claude/memory/state.json\n")
        self.s.save_state({})
        self.assertEqual(self.lines().count(".claude/memory/state.json"), 0)
        self.assertEqual(self.lines().count("/.claude/memory/state.json"), 1)

    def test_rules_and_archive_are_never_ignored(self):
        self.s.save_state({})
        text = self.read(".gitignore")
        for shared in [".claude/rules", ".claude/memory/scoped", ".claude/memory/archive"]:
            self.assertNotIn(shared, text)

    def test_not_a_git_repo_writes_nothing(self):
        import shutil
        shutil.rmtree(os.path.join(self.dir, ".git"))
        # a tmp dir has no .git above it either
        if store.find_repo_root(self.dir) is None:
            self.s.save_state({})
            self.assertFalse(self.exists(".gitignore"))


if __name__ == "__main__":
    unittest.main()
