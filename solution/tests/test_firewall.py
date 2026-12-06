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


LEAKS = [  # (text, the value that must never survive)
    ("DB_PASS=supersecret123 pytest tests/", "supersecret123"),
    ("DB_PASS=foo pytest", "foo"),
    ("pytest --token abcdef1234567890 tests/", "abcdef1234567890"),
    ("curl --password hunter2hunter2 https://x.test", "hunter2hunter2"),
    ("tool --pass 'my pass phrase' go", "my pass phrase"),
    ("npm test --api-key=abc123def456ghi789", "abc123def456ghi789"),
    ("npm test --apikey abc123def456", "abc123def456"),
    ("tool --secret=topsecretvalue", "topsecretvalue"),
    ("tool --key sekritkey99", "sekritkey99"),
    ("mysql -u root -pS3cretPassw0rd mydb", "S3cretPassw0rd"),
    ("mysql -u root -p S3cretPassw0rd mydb", "S3cretPassw0rd"),
    ("docker login -u me -p MyDockerPass99", "MyDockerPass99"),
    ("curl -u admin:hunter2hunter2 https://x.test", "hunter2hunter2"),
    ("redis-cli -a hunter2hunter2 ping", "hunter2hunter2"),
    ("curl -H 'Authorization: Basic dXNlcjpzdXBlcnNlY3JldA==' https://x.test", "dXNlcjpzdXBlcnNlY3JldA"),
    ("curl -H 'Authorization: Token abc123def456' https://x.test", "abc123def456"),
    ("curl -H 'X-Api-Key: abc123' https://x.test", "abc123"),
    ("export GITHUB_PAT=notapattern12345678 && npm test", "notapattern12345678"),
    ("API_KEY=abc123def456ghi789 npm test", "abc123def456ghi789"),
    ("MY_SERVICE_CRED=hunter2hunter2 run", "hunter2hunter2"),
    ("aws configure set aws_secret_access_key wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "wJalrXUtnFEMI"),
    ('{"password": "hunter2hunter2"}', "hunter2hunter2"),
    ("db_password: correct-horse-battery", "correct-horse-battery"),
    ("the password is hunter2hunter2", "hunter2hunter2"),
    ("our db secret is Xk9fPq2LmN8vRt4Z", "Xk9fPq2LmN8vRt4Z"),
    ("staging login: admin / Tr0ub4dor&3", "Tr0ub4dor&3"),
    ("username bob password s3cr3tpass", "s3cr3tpass"),
    ("the token for CI is ghx_notarealprefix1234567890abcdef", "ghx_notarealprefix1234567890abcdef"),
    ("use the key 7f3a9c1e5b2d4f6a8c0e1b3d5f7a9c2e", "7f3a9c1e5b2d4f6a8c0e1b3d5f7a9c2e"),
    ("my api key is abc123XYZ789", "abc123XYZ789"),
]
BENIGN = [
    "mkdir -p build/out", "docker run -p 8080:80 nginx", "pytest -p no:cacheprovider tests/", "ssh -p 22 host.example",
    "npm test --token-cache", "git log --author=Sam --oneline", "Use tokens from the vault", "The key is stored in the vault",
    "password: use the vault", "author: ratnapriyalal", "npm run build -- --key", "export PATH=/usr/local/bin:$PATH",
    "DB_PASSWORD=$DB_PASSWORD npm test", "curl -u $USER:$PASS https://x.test", "docker login -u me -p $DOCKER_PASS",
    "Never run git push --force; use --force-with-lease.", "Run db:seed, never db:reset.", "keep SQL in queries/ for DBA review",
    "we moved to pnpm after the lockfile broke", "The token is expired", "the secret is out", "set the key to the id",
    "Sam said the password policy is strict", "compass=north-east-1234",
]


class BackDoors(helpers.TmpProject):
    def test_every_known_leak_shape_is_redacted(self):
        for text, secret in LEAKS:
            clean, labels = firewall.redact(text)
            self.assertTrue(labels, text)
            self.assertNotIn(secret, clean, text)

    def test_ordinary_commands_and_prose_are_left_alone(self):
        for text in BENIGN:
            self.assertEqual(firewall.redact(text), (text, []), text)

    def test_redaction_is_idempotent_for_the_new_shapes(self):
        for text, _ in LEAKS:
            once, _ = firewall.redact(text)
            self.assertEqual(firewall.redact(once), (once, []), text)

    def test_secret_slots_are_detected_whatever_the_value(self):
        for cmd in ["tool --password $X", "DB_PASS=$DB_PASS pytest", "mysql -p x", "curl -u me:$PW https://x.test",
                    "tool --token=abc", "GITHUB_PAT=$PAT make"]:
            self.assertTrue(firewall.has_secret_slot(cmd), cmd)
        for cmd in ["npm test", "mkdir -p x", "docker run -p 8080:80 x", "pytest -p no:cacheprovider", "git push --force",
                    "npm run build -- --key", "ls -la", "tool --token-cache dir"]:
            self.assertFalse(firewall.has_secret_slot(cmd), cmd)

    def test_env_forms(self):
        self.write(".env", '''export DB_PASSWORD="quoted-secret-111"
API_TOKEN='single-quoted-222'
INLINE_KEY=inlinevalue333 # trailing comment
QUOTED_COMMENT_SECRET="qc-secret-444" # comment after quotes
SPACED_TOKEN = spaced-888
HASH_SECRET="has#hash-999" # c
ESC_SECRET="say \\"hi\\"-1010"
MULTI_SECRET="line-one-555
line-two-666
line-three-777"
AFTER_SECRET=after-multiline-1212
''')
        vals = firewall.env_values(self.dir)
        for v in ["quoted-secret-111", "single-quoted-222", "inlinevalue333", "qc-secret-444", "spaced-888", "has#hash-999",
                  'say "hi"-1010', "line-one-555", "line-two-666", "line-three-777", "after-multiline-1212"]:
            self.assertIn(v, vals, v)
        self.assertFalse([v for v in vals if v.startswith(('"', "'"))], vals)  # no value keeps its quotes
        for bare in ["qc-secret-444", "has#hash-999", "line-one-555", "line-two-666", "line-three-777", "after-multiline-1212"]:
            clean, labels = firewall.redact("it is %s here" % bare, self.dir)
            self.assertEqual(labels, ["env"], bare)
            self.assertNotIn(bare, clean)

    def test_a_multiline_value_that_never_closes_does_not_swallow_the_file(self):
        self.write(".env", 'BROKEN_SECRET="never closed 1234\nNEXT_TOKEN=next-value-9999\n')
        vals = firewall.env_values(self.dir)
        self.assertIn("next-value-9999", vals)

    def test_a_pem_block_in_env_is_blocked_line_by_line(self):
        body = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC" + "A1b2C3d4"
        begin, end = "-----" + "BEGIN PRIVATE" + " KEY-----", "-----" + "END PRIVATE" + " KEY-----"  # built at runtime
        self.write(".env", 'PRIVATE_KEY="%s\n%s\nsecondline1234567890abcd\n%s"\n' % (begin, body, end))
        clean, labels = firewall.redact("leaked: secondline1234567890abcd", self.dir)
        self.assertNotIn("secondline1234567890abcd", clean)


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
