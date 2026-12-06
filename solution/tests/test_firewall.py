import unittest

import helpers
import firewall
from helpers import fake


class Patterns(helpers.TmpProject):
    def test_each_shape_is_redacted_and_never_echoed(self):
        for kind in ["api", "github", "aws", "pem", "bearer", "url", "jwt"]:
            secret = fake(kind)
            clean, labels = firewall.redact("note: use %s for ci" % secret)
            self.assertTrue(labels, kind)
            self.assertIn("[REDACTED:", clean, kind)
            body = secret.split()[-1] if kind == "bearer" else secret
            if kind == "url":
                body = "hunter2hunter2"
            self.assertNotIn(body, clean, kind)

    def test_url_keeps_host_and_user(self):
        clean, _ = firewall.redact(fake("url"))
        self.assertIn("@db.internal:5432/app", clean)
        self.assertIn("admin:", clean)

    def test_assignments(self):
        for line in ["API_KEY=" + "z8Yx7Wv6Ut5", "password: " + "correct-horse-battery", 'token = "' + "abcd1234efgh" + '"']:
            clean, labels = firewall.redact(line)
            self.assertEqual(labels, ["assignment"], line)

    def test_high_entropy_token(self):
        tok = "Zx9Qm4Lp7Rt2Vb8Nc3Kd6Hf1Jg5Ws0Ya"
        clean, labels = firewall.redact("the value is " + tok)
        self.assertEqual(labels, ["high-entropy"])
        self.assertNotIn(tok, clean)

    def test_ordinary_text_is_untouched(self):
        for s in [
            "Run npm run db:seed, never db:reset.",
            "author: ratnapriyalal",
            "tokenizer: sentencepiece-model-v2",
            "password: use the vault",
            "set API_KEY=$API_KEY from the shell",
            "token: <your-token-here>",
            "see src/components/very/long/path/to/some/deeply/nested/Component.tsx",
            "commit 3f786850e387550fdab836ed7e6dc881de23001b",
            "this-is-a-very-long-kebab-case-identifier-without-digits",
        ]:
            clean, labels = firewall.redact(s)
            self.assertEqual((clean, labels), (s, []), s)

    def test_idempotent(self):
        once, _ = firewall.redact("API_KEY=" + "z8Yx7Wv6Ut5 and " + fake("api"))
        twice, labels = firewall.redact(once)
        self.assertEqual(once, twice)
        self.assertEqual(labels, [])

    def test_non_strings_pass_through(self):
        self.assertEqual(firewall.redact(None), (None, []))
        self.assertEqual(firewall.redact(""), ("", []))


class EnvValues(helpers.TmpProject):
    def test_env_values_are_blocked_even_without_a_pattern(self):
        self.write(".env", "DATABASE_PASSWORD=" + "tr0ub4dor&3x\nPORT=5432\nNODE_ENV=development\n# C=commentedout1\n")
        self.write(".env.local", 'export SESSION_SALT="' + 'pepper-and-salt-123"\n')
        clean, labels = firewall.redact("db pw is tr0ub4dor&3x and salt pepper-and-salt-123", self.dir)
        self.assertEqual(labels, ["env"])
        self.assertNotIn("tr0ub4dor", clean)
        self.assertNotIn("pepper-and-salt", clean)

    def test_common_and_short_values_are_not_treated_as_secrets(self):
        self.write(".env", "PORT=5432\nNODE_ENV=development\nHOST=localhost\nDEBUG=true\nSHORT=abc\n")
        text = "port 5432 in development on localhost, debug true, abc"
        self.assertEqual(firewall.redact(text, self.dir), (text, []))

    def test_example_sample_template_files_are_ignored(self):
        for n in [".env.example", ".env.sample", ".env.template"]:
            self.write(n, "API_HOST=" + "https-example-value-xyz\n")
        text = "https-example-value-xyz"
        self.assertEqual(firewall.redact(text, self.dir), (text, []))

    def test_nested_env_and_skipped_dirs(self):
        self.write("services/api/.env", "TOKEN_X=" + "nested-secret-value-1\n")
        self.write("node_modules/pkg/.env", "TOKEN_Y=" + "should-not-be-read-99\n")
        vals = firewall.env_values(self.dir)
        self.assertIn("nested-secret-value-1", vals)
        self.assertNotIn("should-not-be-read-99", vals)

    def test_secret_named_keys_use_a_four_char_floor(self):
        self.write(".env", "DB_PASSWORD=" + "pw12\nAPI_TOKEN=" + "abc\nAPP_NAME=" + "abcde\n")
        vals = firewall.env_values(self.dir)
        self.assertIn("pw12", vals)  # 4 chars, secret-named: kept
        self.assertNotIn("abc", vals)  # 3 chars: below the floor
        self.assertNotIn("abcde", vals)  # 5 chars, not secret-named: below 8

    def test_non_secret_keys_keep_their_exemptions(self):
        self.write(".env", "PORT=8080\nDB_PORT=5432\nNODE_ENV=production\nHOST=localhost\nLOG_LEVEL=debug\n")
        self.assertEqual(firewall.env_values(self.dir), [])

    def test_secret_named_keys_get_no_common_word_exemption(self):
        self.write(".env", "API_TOKEN=test\nAUTH_MODE=production\nDB_PASSWORD=localhost\nSECRET_FLAG=true1\nAPP_KEY=staging\n")
        vals = firewall.env_values(self.dir)
        for v in ["test", "production", "localhost", "true1", "staging"]:
            self.assertIn(v, vals, v)
        clean, labels = firewall.redact("the token is test here", self.dir)
        self.assertEqual(labels, ["env"])
        self.assertNotIn("is test here", clean)

    def test_secret_named_references_and_templates_are_not_values(self):
        self.write(".env", "API_TOKEN=$VAULT_TOKEN\nDB_PASSWORD=<set-me>\nAUTH_KEY={{key}}\n")
        self.assertEqual(firewall.env_values(self.dir), [])

    def test_a_number_under_a_secret_name_is_not_treated_as_a_port(self):
        self.write(".env", "DB_PASSWORD=" + "8080\n")
        self.assertEqual(firewall.env_values(self.dir), ["8080"])


class Objects(helpers.TmpProject):
    def test_nested_redaction_and_labels(self):
        obj = {"a": ["x " + fake("api")], "b": {"c": fake("github")}, "n": 3}
        clean, labels = firewall.redact_obj(obj)
        self.assertEqual(sorted(labels), ["api-key", "github-token"])
        self.assertEqual(clean["n"], 3)
        self.assertNotIn("Ab1Cd2Ef3Gh4", repr(clean))

    def test_secret_in_key(self):
        bad = {fake("api"): 1}
        with self.assertRaises(firewall.SecretError):
            firewall.redact_obj(bad, keys="reject")
        clean, labels = firewall.redact_obj(bad, keys="redact")
        self.assertEqual(list(clean), ["[REDACTED:api-key]"])


if __name__ == "__main__":
    unittest.main()
