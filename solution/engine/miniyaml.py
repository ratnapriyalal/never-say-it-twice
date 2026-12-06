"""Strict reader/writer for the small YAML subset used in rule frontmatter.

Supported values: null, true/false, integers, strings, block lists (items are
scalars or flow maps), flow lists, and flow maps of scalars. Anything else is a
YamlError. Every dump is re-parsed and compared before it is returned, so a
file that Claude Code could misread is never written.
"""
import json
import re


class YamlError(ValueError):
    pass


_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$")
_LINE = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*):(?: +(.*))?$")
_ITEM = re.compile(r"^\s*-(?: +(.*))?$")
_INT = re.compile(r"^-?(0|[1-9][0-9]*)$")
_SAFE = re.compile(r"^[A-Za-z0-9_./][A-Za-z0-9_./@:+ -]*$")


def _plain_to_py(tok):
    if tok in ("", "null", "~"):
        return None
    if tok == "true":
        return True
    if tok == "false":
        return False
    if _INT.match(tok):
        return int(tok)
    return tok


# ---------------------------------------------------------------- writing

def _scalar(v):
    if v is None:
        return "null"
    if v is True:
        return "true"
    if v is False:
        return "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, str):
        if (
            _SAFE.match(v)
            and v == v.strip()
            and not v.endswith(":")
            and ": " not in v
            and _plain_to_py(v) == v
        ):
            return v
        return json.dumps(v, ensure_ascii=False)
    raise YamlError("unsupported value type: %s" % type(v).__name__)


def _flow_map(d):
    parts = []
    for k, v in d.items():
        if not isinstance(k, str) or not _KEY.match(k):
            raise YamlError("bad key: %r" % (k,))
        if isinstance(v, (list, dict)):
            raise YamlError("nested collection inside a flow map")
        parts.append("%s: %s" % (k, _scalar(v)))
    return "{" + ", ".join(parts) + "}"


def _norm(v):
    if isinstance(v, tuple):
        return [_norm(x) for x in v]
    if isinstance(v, list):
        return [_norm(x) for x in v]
    if isinstance(v, dict):
        return {k: _norm(x) for k, x in v.items()}
    return v


def _dump_pair(key, v, out):
    if not _KEY.match(key):
        raise YamlError("bad key: %r" % (key,))
    if isinstance(v, list):
        if not v:
            out.append("%s: []" % key)
            return
        out.append("%s:" % key)
        for item in v:
            if isinstance(item, list):
                raise YamlError("nested list")
            out.append("  - " + (_flow_map(item) if isinstance(item, dict) else _scalar(item)))
    elif isinstance(v, dict):
        out.append("%s: %s" % (key, _flow_map(v) if v else "{}"))
    else:
        out.append("%s: %s" % (key, _scalar(v)))


def _same(a, b):
    if type(a) is not type(b):
        return False
    if isinstance(a, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    if isinstance(a, dict):
        return list(a.keys()) == list(b.keys()) and all(_same(a[k], b[k]) for k in a)
    return a == b


def dumps_doc(meta, body=""):
    """Render frontmatter + body, then prove it parses back to the same thing."""
    meta = _norm(dict(meta))
    body = (body or "").replace("\r\n", "\n").strip("\n")
    out = []
    for k, v in meta.items():
        _dump_pair(k, v, out)
    text = "---\n" + "\n".join(out) + ("\n" if out else "") + "---\n"
    if body:
        text += body + "\n"
    try:
        m2, b2 = loads_doc(text)
    except YamlError as e:
        raise YamlError("round-trip failed, refusing to write: %s" % e)
    if not _same(m2, meta) or b2 != body:
        raise YamlError("round-trip mismatch, refusing to write")
    return text


# ---------------------------------------------------------------- reading

class _Parser:
    def __init__(self, text):
        self.t = text
        self.i = 0

    def _ws(self):
        while self.i < len(self.t) and self.t[self.i] in " \t":
            self.i += 1

    def _peek(self):
        return self.t[self.i] if self.i < len(self.t) else ""

    def done(self):
        self._ws()
        return self.i >= len(self.t)

    def value(self, flow):
        self._ws()
        c = self._peek()
        if c == "[":
            return self._list()
        if c == "{":
            return self._map()
        if c == '"':
            return self._dq()
        if c == "'":
            return self._sq()
        return self._plain(flow)

    def _plain(self, flow):
        start = self.i
        stop = ",]}" if flow else ""
        while self.i < len(self.t) and self.t[self.i] not in stop:
            self.i += 1
        tok = self.t[start : self.i].strip()
        if " #" in tok:
            raise YamlError("comments after values are not supported")
        if tok and (tok[0] in "[]{}&*!|>%@`#" or tok.startswith("- ")):
            raise YamlError("unsupported plain scalar: %r" % tok)
        if not flow and ": " in tok:
            raise YamlError("ambiguous plain scalar: %r" % tok)
        return _plain_to_py(tok)

    def _dq(self):
        j = self.i + 1
        while j < len(self.t):
            if self.t[j] == "\\":
                j += 2
                continue
            if self.t[j] == '"':
                seg = self.t[self.i : j + 1]
                self.i = j + 1
                try:
                    return json.loads(seg)
                except ValueError as e:
                    raise YamlError("bad quoted string: %s" % e)
            j += 1
        raise YamlError("unterminated quoted string")

    def _sq(self):
        j = self.i + 1
        buf = []
        while j < len(self.t):
            if self.t[j] == "'":
                if j + 1 < len(self.t) and self.t[j + 1] == "'":
                    buf.append("'")
                    j += 2
                    continue
                self.i = j + 1
                return "".join(buf)
            buf.append(self.t[j])
            j += 1
        raise YamlError("unterminated quoted string")

    def _list(self):
        self.i += 1
        out = []
        self._ws()
        if self._peek() == "]":
            self.i += 1
            return out
        while True:
            v = self.value(True)
            if isinstance(v, list):
                raise YamlError("nested list")
            out.append(v)
            self._ws()
            c = self._peek()
            self.i += 1
            if c == "]":
                return out
            if c != ",":
                raise YamlError("expected ',' or ']'")

    def _map(self):
        self.i += 1
        out = {}
        self._ws()
        if self._peek() == "}":
            self.i += 1
            return out
        while True:
            self._ws()
            j = self.t.find(":", self.i)
            if j < 0:
                raise YamlError("missing ':' in map")
            key = self.t[self.i : j].strip()
            if not _KEY.match(key) or key in out:
                raise YamlError("bad or duplicate map key: %r" % key)
            self.i = j + 1
            v = self.value(True)
            if isinstance(v, (list, dict)):
                raise YamlError("nested collection inside a flow map")
            out[key] = v
            self._ws()
            c = self._peek()
            self.i += 1
            if c == "}":
                return out
            if c != ",":
                raise YamlError("expected ',' or '}'")


def _parse_value(text):
    p = _Parser(text)
    v = p.value(False)
    if not p.done():
        raise YamlError("trailing characters after value: %r" % text)
    return v


def _parse_block(lines):
    meta = {}
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = _LINE.match(line.rstrip())
        if not m:
            raise YamlError("cannot parse line: %r" % line)
        key, rest = m.group(1), m.group(2)
        if key in meta:
            raise YamlError("duplicate key: %s" % key)
        if rest is None or rest.strip() == "":
            items = []
            while i < len(lines):
                nxt = lines[i]
                if not nxt.strip() or nxt.lstrip().startswith("#"):
                    i += 1
                    continue
                im = _ITEM.match(nxt.rstrip())
                if not im:
                    break
                if not im.group(1):
                    raise YamlError("empty list item under %s" % key)
                item = _parse_value(im.group(1))
                if isinstance(item, list):
                    raise YamlError("nested list under %s" % key)
                items.append(item)
                i += 1
            meta[key] = items if items else None
        else:
            meta[key] = _parse_value(rest.strip())
    return meta


def loads_doc(text):
    """Return (meta, body). Raises YamlError if there is no valid frontmatter."""
    text = text.replace("\r\n", "\n")
    lines = text.split("\n")
    if not lines or lines[0].rstrip() != "---":
        raise YamlError("no frontmatter")
    end = None
    for j in range(1, len(lines)):
        if lines[j].rstrip() == "---":
            end = j
            break
    if end is None:
        raise YamlError("unterminated frontmatter")
    meta = _parse_block(lines[1:end])
    body = "\n".join(lines[end + 1 :]).strip("\n")
    return meta, body
