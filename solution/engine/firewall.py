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

# A value, quoted or bare, never an already-redacted marker.
_VAL = r"(?P<secret>(?!\[REDACTED)(?:\"[^\"\n]*\"|'[^'\n]*'|[^\s\"']+))"
_REF_PREFIX = ("$", "<", "%", "{{", "[REDACTED", "-", "*", "(")

# names that hold a secret: the old suffix forms, plus PASS / PWD / PAT / KEY / CRED / AUTH after a separator
_NAME_OLD = (r"[\w.-]*(?:(?:api|secret|private|access|signing)[_-]?key|secret|token|passw(?:or)?d|pwd|"
             r"credentials?|auth(?:orization)?)")
_NAME_NEW = (r"(?<![A-Za-z0-9])(?:[\w.-]*[_.-])?(?:pass|passphrase|pwd|pat|key|token|secret|auth|cred|credentials?)")
_NAME = r"(?:" + _NAME_OLD + r"|" + _NAME_NEW + r")"
_FLAG_NAMES = (r"(?:password|passwd|passphrase|pass|pwd|token|secret|api[-_]?key|apikey|access[-_]?(?:key|token)|"
               r"secret[-_]?key|auth[-_]?token|auth|credentials?|key)")
# programs whose -p / -a flag carries a password (but not ssh -p, docker -p, mkdir -p, pytest -p)
_PW_PROGS = r"(?:mysql|mysqldump|mysqladmin|mariadb|mongosh?|sshpass|ftp|smbclient|htpasswd|docker[ \t]+login)"

_STOP = {
    "required", "stored", "expired", "empty", "blank", "missing", "unset", "none", "null", "true", "false",
    "invalid", "wrong", "correct", "rotated", "rotating", "secret", "password", "vault", "there", "here", "set",
    "used", "not", "optional", "managed", "shared", "private", "public", "same", "changed", "hidden", "sensitive",
    "long", "short", "local", "remote", "ignored", "read", "loaded", "passed", "injected", "encrypted", "hashed",
    "default", "fine", "okay", "valid", "needed", "enough", "unknown", "stale", "kept", "saved", "found",
    "strict", "strong", "weak", "complex", "simple", "mandatory", "enforced", "compulsory", "rotated", "reset",
}


def _ref_ok(s):
    s = (s or "").strip("\"'")
    return len(s) >= 3 and not s.startswith(_REF_PREFIX)


def _spoken_ok(s):
    s = (s or "").strip(".,;:!?)\"'`")
    return len(s) >= 4 and s.lower() not in _STOP and not s.startswith(_REF_PREFIX)


def _hex_or_random(s):
    return bool(re.fullmatch(r"[0-9a-fA-F]{32,}", s)) or _looks_random(s, 3.5)


# (label, regex with a (?P<secret>...) group marking what to redact, optional validator(secret) -> redact?)
_PATTERNS = [
    ("private-key", re.compile(
        r"(?P<secret>" + _PEM_START + r"[ A-Z]*PRIVATE KEY-----[\s\S]*?(?:" + _PEM_END + r"[ A-Z]*PRIVATE KEY-----|\Z))"), None),
    ("api-key", re.compile(r"(?P<secret>sk-(?:ant-)?[A-Za-z0-9_-]{20,})"), None),
    ("github-token", re.compile(r"(?P<secret>(?:ghp|gho|ghs|ghu|ghr)_[A-Za-z0-9]{30,})"), None),
    ("github-token", re.compile(r"(?P<secret>github_pat_[A-Za-z0-9_]{30,})"), None),
    ("npm-token", re.compile(r"(?P<secret>npm_[A-Za-z0-9]{30,})"), None),
    ("aws-key", re.compile(r"(?P<secret>\b(?:AKIA|ASIA)[0-9A-Z]{16}\b)"), None),
    ("slack-token", re.compile(r"(?P<secret>xox[abprs]-[A-Za-z0-9-]{10,})"), None),
    ("google-key", re.compile(r"(?P<secret>AIza[0-9A-Za-z_-]{35})"), None),
    ("stripe-key", re.compile(r"(?P<secret>\b(?:sk|rk)_(?:live|test)_[0-9A-Za-z]{16,})"), None),
    ("jwt", re.compile(r"(?P<secret>eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,})"), None),
    ("bearer", re.compile(r"\b[Bb][Ee][Aa][Rr][Ee][Rr]\s+(?P<secret>(?!\[REDACTED)[A-Za-z0-9._~+/=-]{16,})"), None),
    # Authorization: Basic|Bearer|Token ...  (Basic is only base64, often short)
    ("auth-header", re.compile(
        r"\bauthorization[\"']?\s*[:=]\s*[\"']?(?:basic|bearer|token|digest|negotiate)\s+"
        r"(?P<secret>(?!\[REDACTED)[A-Za-z0-9._~+/=:-]{6,})", re.I), None),
    ("header", re.compile(
        r"\bx-[\w-]*(?:key|token|secret|auth)[\w-]*\s*:\s*(?P<secret>(?!\[REDACTED)[^\s\"']{4,})", re.I), _ref_ok),
    ("url-credential", re.compile(
        r"\b[a-z][a-z0-9+.-]*://[^/\s:@]+:(?P<secret>(?!\[REDACTED)[^/\s@]+)@"), None),
    # CLI flags: --password X, --token=X, --api-key X, -key X
    ("flag", re.compile(r"(?<![\w-])--?" + _FLAG_NAMES + r"(?:=|[ \t]+)" + _VAL, re.I), _ref_ok),
    # -p <val> / -p<val> for programs where it is a password; curl -u user:pass; redis-cli -a pass
    ("flag", re.compile(r"\b" + _PW_PROGS + r"\b[^\n|;&]*?[ \t]-p[ \t]*" + _VAL), _ref_ok),
    ("flag", re.compile(r"\bcurl\b[^\n|;&]*?[ \t](?:-u|--user)[ \t]+[^\s:'\"]+:(?P<secret>(?!\[REDACTED)[^\s'\"]+)"), _ref_ok),
    ("flag", re.compile(r"\bredis-cli\b[^\n|;&]*?[ \t]-a[ \t]+" + _VAL), _ref_ok),
    ("flag", re.compile(r"(?<=[ \t])-p(?P<secret>(?=[^\s]*\d)(?=[^\s]*[A-Za-z])[^\s\"'-]{8,})"), None),
    ("flag", re.compile(r"\baws[ \t]+configure[ \t]+set[ \t]+\S*(?:secret|key|token)\S*[ \t]+" + _VAL, re.I), _ref_ok),
    # NAME=value and NAME: value (names: *_PASS, *_PWD, *_PAT, *_KEY, *_TOKEN, *_SECRET, *_AUTH, *_CRED, ...)
    ("assignment", re.compile(
        r"\b" + _NAME + r"[\"']?[ \t]*=[ \t]*[\"']?(?P<secret>(?!\[REDACTED)[^\s\"']{3,})", re.I), _ref_ok),
    ("assignment", re.compile(
        r"\b" + _NAME + r"[\"']?\s*:\s*[\"']?(?P<secret>(?!\[REDACTED)[^\s\"']{8,})", re.I), _ref_ok),
    # said out loud: "the password is X", "token for CI is X", "login: admin / X"
    ("spoken", re.compile(
        r"\b(?:pass(?:word|wd|phrase|code)?|pwd|secret|token|api[\s_-]?key|access[\s_-]?key|private[\s_-]?key|"
        r"credentials?|creds)\b[^\n.]{0,24}?\b(?:is|are|was|were)\b\s*[:=]?\s*[\"'`]?"
        r"(?P<secret>(?!\[REDACTED)[^\s\"'`,;]{4,})", re.I), _spoken_ok),
    ("spoken", re.compile(
        r"\b(?:logins?|creds|credentials?)\s*[:=]\s*[\w.@+-]+\s*(?:/|,|\band\b|\bpass(?:word)?\b\s*[:=]?)\s*"
        r"(?P<secret>(?!\[REDACTED)[^\s\"'`,;]{4,})", re.I), _spoken_ok),
    ("spoken", re.compile(
        r"\buser(?:name)?\s*[:=]?\s*[\w.@+-]+\s*[,/]?\s*pass(?:word|wd)?\b\s*[:=]?\s*"
        r"(?P<secret>(?!\[REDACTED)[^\s\"'`,;]{4,})", re.I), _spoken_ok),
    # a bare 32+ hex string or a random-looking token close to a secret word
    ("spoken", re.compile(
        r"\b(?:secret|token|key|passw(?:or)?d|passwd|credential|api)\b[^\n]{0,40}?(?<![\w-])"
        r"(?P<secret>[0-9a-fA-F]{32,}|[A-Za-z0-9+/_=-]{24,})(?![\w-])", re.I), _hex_or_random),
]

# A secret-named slot in a command, whatever value sits in it (even a $VAR): such a command is never learned.
_SLOTS = [
    re.compile(r"(?<![\w-])--?" + _FLAG_NAMES + r"(?:=|[ \t]+)\S", re.I),
    re.compile(r"\b" + _PW_PROGS + r"\b[^\n|;&]*?[ \t]-p[ \t]*\S"),
    re.compile(r"(?<=[ \t])-p(?=[^\s]*\d)(?=[^\s]*[A-Za-z])[^\s\"'-]{8,}"),
    re.compile(r"\b" + _NAME + r"[\"']?[ \t]*=[ \t]*\S", re.I),
    re.compile(r"\bcurl\b[^\n|;&]*?[ \t](?:-u|--user)[ \t]+\S+:\S", re.I),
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


def _looks_random(tok, threshold=4.2):
    if tok.count("/") >= 2:
        return False
    if not (re.search(r"[a-z]", tok) and re.search(r"[A-Z]", tok) and re.search(r"[0-9]", tok)):
        return False
    return _entropy(tok) >= threshold


# ------------------------------------------------------------------ .env values

def _is_env_file(name):
    if name == ".env":
        return True
    if not name.startswith(".env."):
        return False
    return name.rsplit(".", 1)[-1].lower() not in _ENV_SKIP_SUFFIX


def _find_close(text, q):
    """Index of the first unescaped closing quote `q` in text, or -1."""
    i = 0
    while i < len(text):
        if text[i] == "\\" and q == '"':
            i += 2
            continue
        if text[i] == q:
            return i
        i += 1
    return -1


def _parse_env(text):
    """KEY=VALUE pairs. Handles `export`, single and double quotes, a trailing comment after a quoted or
    bare value, and quoted values that span several lines (the value then contains newlines)."""
    out = {}
    lines = text.replace("\r\n", "\n").split("\n")
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        i += 1
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.lstrip()
        if v[:1] in ("'", '"'):
            q, rest = v[0], v[1:]
            end = _find_close(rest, q)
            if end >= 0:
                v = rest[:end]
            else:  # a multi-line value: read on until the closing quote
                parts, j, closed = [rest], i, False
                while j < len(lines) and j - i < 200:
                    end = _find_close(lines[j], q)
                    if end >= 0:
                        parts.append(lines[j][:end])
                        closed = True
                        j += 1
                        break
                    parts.append(lines[j])
                    j += 1
                if closed:
                    v, i = "\n".join(parts), j
                else:
                    v = rest
            if q == '"':
                v = v.replace('\\"', '"')
        else:
            v = re.split(r"\s+#", v, 1)[0].strip()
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
                pieces = [v]
                if "\n" in v:  # a multi-line value: block the whole thing and each of its lines
                    pieces += [ln.strip() for ln in v.splitlines()
                               if len(ln.strip()) >= 6 and not ln.strip().startswith("-----")]
                for piece in pieces:
                    if not piece:
                        continue
                    if secret_named:
                        # a secret-named key is never exempted by word: `API_TOKEN=test` is blocked.
                        # Only a reference or template (`$X`, `<x>`, `{{x}}`) is not a literal value.
                        if piece.startswith(("<", "$", "%", "{{")):
                            continue
                    elif piece.lower() in _COMMON or _PLACEHOLDER.match(piece):
                        continue
                    elif piece.isdigit() and 0 < int(piece) <= 65535:
                        continue  # a plain port number
                    if len(piece) >= (4 if secret_named else 8):
                        found.add(piece)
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

    for label, rx, check in _PATTERNS:
        def sub(m, label=label, check=check):
            s = m.group("secret")
            if check is not None and not check(s):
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


def has_secret_slot(text):
    """Does a command put something into a secret-named flag or variable (`--password x`, `DB_PASS=x`)?
    True even for `$VAR` values: a command shaped like that is never learned from."""
    return isinstance(text, str) and any(rx.search(text) for rx in _SLOTS)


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
