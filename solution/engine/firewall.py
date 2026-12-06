"""Deterministic secret firewall. Everything the plugin persists goes through here.

Nothing is ever echoed back: findings are short labels, never values. Secrets are
replaced by [REDACTED:<label>] before anything reaches disk.

Two sources of truth:
  1. patterns for common credential shapes (keys, tokens, private keys, bearer
     headers, credential URLs, name=value assignments, high-entropy tokens);
  2. the literal values of KEY=VALUE pairs in the project's .env* files
     (example/sample/template files are skipped), so a value that is a secret in
     this project is blocked even if it matches no pattern.
"""
import math
import os
import re


class SecretError(ValueError):
    pass


_PEM_START = "-----" + "BEGIN"
_PEM_END = "-----" + "END"

# (label, regex with a (?P<secret>...) group marking what to redact)
_PATTERNS = [
    ("private-key", re.compile(
        r"(?P<secret>" + _PEM_START + r"[ A-Z]*PRIVATE KEY-----[\s\S]*?(?:" + _PEM_END + r"[ A-Z]*PRIVATE KEY-----|\Z))")),
    ("api-key", re.compile(r"(?P<secret>sk-(?:ant-)?[A-Za-z0-9_-]{20,})")),
    ("github-token", re.compile(r"(?P<secret>(?:ghp|gho|ghs|ghu|ghr)_[A-Za-z0-9]{30,})")),
    ("github-token", re.compile(r"(?P<secret>github_pat_[A-Za-z0-9_]{30,})")),
    ("npm-token", re.compile(r"(?P<secret>npm_[A-Za-z0-9]{30,})")),
    ("aws-key", re.compile(r"(?P<secret>\b(?:AKIA|ASIA)[0-9A-Z]{16}\b)")),
    ("slack-token", re.compile(r"(?P<secret>xox[abprs]-[A-Za-z0-9-]{10,})")),
    ("google-key", re.compile(r"(?P<secret>AIza[0-9A-Za-z_-]{35})")),
    ("stripe-key", re.compile(r"(?P<secret>\b(?:sk|rk)_(?:live|test)_[0-9A-Za-z]{16,})")),
    ("jwt", re.compile(r"(?P<secret>eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,})")),
    ("bearer", re.compile(r"\b[Bb][Ee][Aa][Rr][Ee][Rr]\s+(?P<secret>(?!\[REDACTED)[A-Za-z0-9._~+/=-]{16,})")),
    ("url-credential", re.compile(
        r"\b[a-z][a-z0-9+.-]*://[^/\s:@]+:(?P<secret>(?!\[REDACTED)[^/\s@]+)@")),
    ("assignment", re.compile(
        r"\b[\w.-]*(?:(?:api|secret|private|access|signing)[_-]?key|secret|token|passw(?:or)?d|pwd|credentials?|auth(?:orization)?)"
        r"\s*[:=]\s*[\"']?"
        r"(?P<secret>(?!\[REDACTED)[^\s\"']{8,})", re.I)),
]

_PLACEHOLDER = re.compile(
    r"^(?:<|\$|%|\{\{|your[_-]|xxx|changeme|example|placeholder|redacted|\*{3,}|\.{3,})", re.I)

_TOKEN = re.compile(r"(?<![A-Za-z0-9+/_=-])[A-Za-z0-9+/_=-]{32,}(?![A-Za-z0-9+/_=-])")

_ENV_SKIP_SUFFIX = ("example", "sample", "template", "dist")
_SECRET_KEY = re.compile(r"secret|token|pass|pwd|key|auth|cred|private|salt", re.I)
_COMMON = {
    "true", "false", "null", "none", "localhost", "development", "production", "staging",
    "test", "testing", "debug", "info", "warn", "error", "utf-8", "utf8",
}
_ENV_DIR_SKIP = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build"}


def _entropy(s):
    counts = {}
    for ch in s:
        counts[ch] = counts.get(ch, 0) + 1
    n = float(len(s))
    return -sum((c / n) * math.log(c / n, 2) for c in counts.values())


def _looks_random(tok):
    if tok.count("/") >= 2:
        return False
    if not (re.search(r"[a-z]", tok) and re.search(r"[A-Z]", tok) and re.search(r"[0-9]", tok)):
        return False
    return _entropy(tok) >= 4.2


# ------------------------------------------------------------------ .env values

def _is_env_file(name):
    if name == ".env":
        return True
    if not name.startswith(".env."):
        return False
    return name.rsplit(".", 1)[-1].lower() not in _ENV_SKIP_SUFFIX


def _parse_env(text):
    out = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        elif " #" in v:
            v = v.split(" #", 1)[0].rstrip()
        if k:
            out[k] = v
    return out


def env_values(project_dir):
    """Literal secret-ish values from .env* files (root + two levels down)."""
    if not project_dir:
        return []
    found = set()
    base = os.path.abspath(project_dir)
    for dirpath, dirnames, filenames in os.walk(base):
        rel = os.path.relpath(dirpath, base)
        depth = 0 if rel == "." else rel.count(os.sep) + 1
        dirnames[:] = [d for d in dirnames if d not in _ENV_DIR_SKIP] if depth < 2 else []
        for fn in filenames:
            if not _is_env_file(fn):
                continue
            path = os.path.join(dirpath, fn)
            try:
                if os.path.getsize(path) > 65536:
                    continue
                with open(path, "r", encoding="utf-8", errors="replace") as f:
                    pairs = _parse_env(f.read())
            except OSError:
                continue
            for k, v in pairs.items():
                secret_named = bool(_SECRET_KEY.search(k))
                if not v:
                    continue
                if secret_named:
                    # a secret-named key is never exempted by word: `API_TOKEN=test` is blocked.
                    # Only a reference or template (`$X`, `<x>`, `{{x}}`) is not a literal value.
                    if v.startswith(("<", "$", "%", "{{")):
                        continue
                elif v.lower() in _COMMON or _PLACEHOLDER.match(v):
                    continue
                elif v.isdigit() and 0 < int(v) <= 65535:
                    continue  # a plain port number
                if len(v) >= (4 if secret_named else 8):
                    found.add(v)
    return sorted(found, key=len, reverse=True)


# ------------------------------------------------------------------ redaction

def redact(text, project_dir=None, values=None):
    """Return (clean_text, labels). Labels are never values."""
    if not isinstance(text, str) or not text:
        return text, []
    labels = []

    def note(label):
        if label not in labels:
            labels.append(label)

    vals = values if values is not None else env_values(project_dir)
    for v in vals:
        if v in text:
            text = text.replace(v, "[REDACTED:env]")
            note("env")

    for label, rx in _PATTERNS:
        def sub(m, label=label):
            s = m.group("secret")
            if label == "assignment" and _PLACEHOLDER.match(s):
                return m.group(0)
            note(label)
            a = m.start("secret") - m.start()
            b = m.end("secret") - m.start()
            return m.group(0)[:a] + "[REDACTED:%s]" % label + m.group(0)[b:]
        text = rx.sub(sub, text)

    def tok(m):
        if _looks_random(m.group(0)):
            note("high-entropy")
            return "[REDACTED:high-entropy]"
        return m.group(0)
    text = _TOKEN.sub(tok, text)
    return text, labels


def scan(text, project_dir=None, values=None):
    """Labels of secret-like things in text (empty list = clean)."""
    return redact(text, project_dir, values)[1]


def redact_obj(obj, project_dir=None, keys="reject"):
    """Redact every string inside nested dict/list data.

    keys="reject": a dict key that would change raises SecretError.
    keys="redact": the key is rewritten too.
    Returns (clean_obj, labels).
    """
    values = env_values(project_dir)
    labels = []

    def walk(o):
        if isinstance(o, str):
            c, ls = redact(o, values=values)
            for l in ls:
                if l not in labels:
                    labels.append(l)
            return c
        if isinstance(o, (list, tuple)):
            return [walk(x) for x in o]
        if isinstance(o, dict):
            out = {}
            for k, v in o.items():
                nk = walk(k) if isinstance(k, str) else k
                if nk != k and keys == "reject":
                    raise SecretError("a secret-like value was found in a field name; nothing was saved")
                out[nk] = walk(v)
            return out
        return o

    return walk(obj), labels
