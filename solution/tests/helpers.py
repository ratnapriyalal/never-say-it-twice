import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "engine"))


def fake(kind):
    """Secret-shaped strings built at runtime, so no literal secret sits in the repo."""
    if kind == "api":
        return "sk-" + "Ab1Cd2Ef3Gh4" * 3
    if kind == "github":
        return "gh" + "p_" + "A1b2C3d4E5" * 4
    if kind == "aws":
        return "AK" + "IA" + "ABCDEFGH12345678"
    if kind == "pem":
        return "-----" + "BEGIN RSA PRIVATE" + " KEY-----\nMIIabc123\n-----" + "END RSA PRIVATE" + " KEY-----"
    if kind == "bearer":
        return "Bearer " + "q9X7" * 6
    if kind == "url":
        return "postgres" + "://admin:" + "hunter2hunter2" + "@db.internal:5432/app"
    if kind == "jwt":
        return "ey" + "J" + "hbGciOiJIUzI1" + ".ey" + "J" + "zdWIiOiIxMjM0NTY3" + ".SflKxwRJSMeKKF2QT4fw"
    raise KeyError(kind)


class TmpProject(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.dir = os.path.realpath(self._td.name)

    def write(self, rel, text):
        p = os.path.join(self.dir, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)
        return p

    def read(self, rel):
        with open(os.path.join(self.dir, rel), encoding="utf-8") as f:
            return f.read()

    def exists(self, rel):
        return os.path.exists(os.path.join(self.dir, rel))

    def tree_text(self):
        """Every byte under the project, for 'no secret was persisted' checks."""
        out = []
        for dp, dns, fns in os.walk(self.dir):
            dns[:] = [d for d in dns if d != ".git"]
            for fn in fns:
                if fn.startswith(".env"):
                    continue
                with open(os.path.join(dp, fn), "rb") as f:
                    out.append(f.read().decode("utf-8", "replace"))
        return "\n".join(out)
