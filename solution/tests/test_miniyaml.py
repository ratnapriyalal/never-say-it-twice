import unittest

import helpers  # noqa: F401  (sets sys.path)
import miniyaml
from miniyaml import YamlError, dumps_doc, loads_doc


class RoundTrip(unittest.TestCase):
    def rt(self, meta, body="text"):
        m2, b2 = loads_doc(dumps_doc(meta, body))
        self.assertEqual(m2, meta)
        self.assertEqual(b2, body)
        return dumps_doc(meta, body)

    def test_full_rule_shape(self):
        out = self.rt({
            "id": "no-db-reset", "who": "ana", "when": "2026-12-06", "why": "seed data is shared: don't wipe",
            "scope": "path", "paths": ["db/**", "src/*.py"], "expires_when": "tag:v2.0",
            "anchors": [{"file": "package.json", "script": "db:reset"}, {"file": "Makefile"}],
            "enforce": "block", "match": {"tool": "Bash", "pattern": "db:reset|\\bdrop\\b"},
            "instead": "npm run db:seed", "source": "user",
        }, "Run db:seed, never db:reset.")
        self.assertIn('paths:\n  - "db/**"', out)
        self.assertIn("expires_when: tag:v2.0", out)

    def test_awkward_strings_survive(self):
        for s in ["", " lead", "trail ", "true", "null", "123", "-5", "a: b", "x #y", "q\"uote", "it's",
                  "multi\nline", "tab\there", "ünïcode ✓", "[x]", "{y}", "a, b", "@at", "*star", "tag:v1", "end:"]:
            self.rt({"k": s})

    def test_scalars_and_empties(self):
        self.rt({"a": None, "b": True, "c": False, "d": 0, "e": -3, "f": [], "g": {}, "h": [1, "x", None]})

    def test_bool_is_not_int(self):
        m, _ = loads_doc(dumps_doc({"a": True, "b": 1, "c": "1", "d": "true"}))
        self.assertIs(m["a"], True)
        self.assertEqual(m["b"], 1)
        self.assertIsInstance(m["b"], int)
        self.assertEqual(m["c"], "1")
        self.assertEqual(m["d"], "true")

    def test_body_with_dashes_and_blank_lines(self):
        self.rt({"id": "x"}, "line one\n\n---\nline three")

    def test_empty_body(self):
        m, b = loads_doc(dumps_doc({"id": "x"}, ""))
        self.assertEqual(b, "")

    def test_reads_hand_written_flow_and_single_quotes(self):
        m, _ = loads_doc("---\nid: a\npaths: [\"x/**\", 'y z']\nmatch: {tool: Bash, pattern: 'it''s'}\n---\nb\n")
        self.assertEqual(m["paths"], ["x/**", "y z"])
        self.assertEqual(m["match"], {"tool": "Bash", "pattern": "it's"})

    def test_crlf(self):
        m, b = loads_doc("---\r\nid: a\r\n---\r\nbody\r\n")
        self.assertEqual((m["id"], b), ("a", "body"))


class Strict(unittest.TestCase):
    def bad_read(self, text):
        with self.assertRaises(YamlError):
            loads_doc(text)

    def test_rejects_unsupported(self):
        self.bad_read("no frontmatter")
        self.bad_read("---\nid: a\n")  # unterminated
        self.bad_read("---\nid: a\nid: b\n---\n")  # duplicate
        self.bad_read("---\nid: a\n  nested: x\n---\n")  # stray indentation
        self.bad_read("---\nk: &anchor x\n---\n")
        self.bad_read("---\nk: a: b\n---\n")
        self.bad_read("---\nk: [a, [b]]\n---\n")
        self.bad_read("---\nk: {a: [1]}\n---\n")
        self.bad_read('---\nk: "unterminated\n---\n')
        self.bad_read("---\nk: x # trailing comment\n---\n")
        self.bad_read("---\nk: >\n  folded\n---\n")

    def test_dump_rejects_unsupported_values(self):
        for bad in [{"k": 1.5}, {"k": [[1]]}, {"k": {"a": [1]}}, {"bad key": 1}, {"k": object()}]:
            with self.assertRaises(YamlError):
                dumps_doc(bad, "b")

    def test_refuses_to_write_when_roundtrip_fails(self):
        real = miniyaml.loads_doc
        miniyaml.loads_doc = lambda t: ({"id": "different"}, "b")
        try:
            with self.assertRaises(YamlError):
                dumps_doc({"id": "x"}, "b")
        finally:
            miniyaml.loads_doc = real


if __name__ == "__main__":
    unittest.main()
