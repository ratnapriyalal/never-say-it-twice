"""UserPromptSubmit and the failure-to-fix learner.

Prompts: inject task-scoped rules whose keywords appear in the prompt, and nudge Claude to record
decisions, corrections and temporary rules through the remember skill (the hook cannot judge
nuance; Claude can).

Failures: a failed Bash command is remembered per session. When a later, similar command succeeds,
that pair is a verified fix and becomes a command-scoped rule (source: failure).
"""
import difflib
import re
import shlex

import common
import firewall
import store as store_mod

# ------------------------------------------------------------------ cues

_NAME = r"(?:[A-Z][a-z]+|Legal|Security|Finance|Ops|QA|DBA|DBAs|the (?:team|client|customer|lead|boss|DBA|DBAs|PM|CTO))"
_CUES = [
    ("decision", re.compile(
        r"\b(we(?:'ve| have)?\s+(?:decided|agreed|chose|picked|adopted|settled)|(?:it'?s|that'?s)\s+(?:decided|agreed|settled)|"
        r"decision\s*:|agreed\b|let'?s\s+(?:go with|stick with|use|keep)|we(?:'re| are)\s+(?:going with|switching to|keeping|sticking)|"
        r"we\s+(?:went|go)\s+with|we\s+(?:switched|moved|migrated)\s+to|we\s+(?:stopped|dropped|replaced|removed|banned|deprecated)|"
        r"we\s+(?:use|prefer|keep|always|never|only)\b)", re.I)),
    ("who said it", re.compile(
        r"\b" + _NAME + r"\s+(?:asked|told|wants?|wanted|prefers?|preferred|said|requested|insists?|requires?|expects?|"
        r"mentioned|suggested|approved|vetoed|signed off)\b|"
        r"\b(?:asked|told|wants|wanted|requested|requires)\s+(?:us|me|you|that|to)\b|"
        r"\b(?:said|says)\s+(?:we|to|that|you|not)\b", re.I)),
    ("convention", re.compile(
        r"\b(?:keep|put|store|place|leave)\s+[^.?!\n]{1,60}?\s+(?:in|under|inside|within|next to|out of)\s+\S+|"
        r"\b(?:convention|policy|guideline|rule of thumb|standard practice|house style|our style)\b|"
        r"\b(?:remember|note|heads[- ]up|fyi|btw|by the way|just so you know|for the record|in this (?:repo|project|codebase))\b[:, ]|"
        r"\buse\s+[^.?!\n]{1,40}?\s+for\s+[^.?!\n]{1,40}|"
        r"\b(?:tabs|spaces|camelCase|snake_case|kebab-case|PascalCase)\b[^.?!\n]{0,30}\bnot\b|"
        r"\bonly\s+(?:use|run|via|through|in|on)\b|\bno more\s+\w+|\b(?:prefers?|preferred)\b", re.I)),
    ("standing instruction", re.compile(
        r"\b(from now on|going forward|never\s+\w+|always\s+\w+|stop\s+using|do\s*n[o']t\s+use|don'?t\s+use|must\s+not|mustn'?t|"
        r"should\s*n[o']t)\b", re.I)),
    ("temporary rule", re.compile(
        r"(\buntil\b[^.?!\n]{3,80}|\bdo\s*n[o']t\s+touch\b|\bdon'?t\s+(?:change|edit|modify|refactor|delete)\b[^.?!\n]{0,80}|"
        r"\bleave\b[^.?!\n]{0,60}\balone\b|\b(?:frozen|freeze|off[- ]limits|hands off|read-only|on hold)\b|"
        r"\bfor now\b|\btemporarily\b|\btill\s+\w+|\bbefore\s+(?:the\s+)?(?:launch|release|redesign)\b)", re.I)),
    ("correction", re.compile(
        r"(\binstead of\b|\bthat'?s wrong\b|\bno,\s*(?:use|it'?s|we|that)|\bnot that one\b|\brather than\b|"
        r"\bactually,?\s+(?:use|we|it'?s|the)\b|\byou should(?:n'?t)? have\b)", re.I)),
]


def detect_cues(prompt):
    p = (prompt or "").strip()
    if len(p) < 8 or p.startswith("/"):
        return []
    p = p[:2000]
    return [name for name, rx in _CUES if rx.search(p)]


def _kw_hit(prompt_l, kw):
    return re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(kw), prompt_l) is not None


def prompt_submit(store, payload, sid):
    prompt = payload.get("prompt") or ""
    parts = []

    task_rules = [r for r in store.list_rules() if r.meta.get("scope") == "task"]
    pl = prompt.lower()
    hits = [r for r in task_rules if any(_kw_hit(pl, k) for k in r.meta.get("keywords") or [])]
    if hits:
        def work(st):
            seen = common.injected(st, sid)
            fresh = [r for r in hits if r.id not in seen]
            for r in hits:
                common.mark_used(st, r.id)
            for r in fresh:
                seen.append(r.id)
            return fresh
        fresh = store.mutate_state(work)
        if fresh:
            parts.append(common.fit_lines("never-say-it-twice: rules for this task:",
                                          [common.rule_line(r) for r in fresh]))

    cues = detect_cues(prompt)
    if cues:
        parts.append(
            "never-say-it-twice: this sounds like a %s. If it is a lasting agreement, record it with the "
            "never-say-it-twice:remember skill (who said it, when, why, scope, expires_when/anchors if it is "
            "temporary); run `%s rule list` first and update the existing rule instead of adding a duplicate."
            % (" / ".join(cues), common.nsit_cmd().strip('"')))
    if not parts:
        return None
    return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                   "additionalContext": common.clip("\n".join(parts), common.INJECT_CAP + 400)}}


# ------------------------------------------------------------------ failure -> fix

MAX_PENDING = 5
MAX_AGE = 8  # successful Bash calls a failure stays eligible for
_TRIVIAL = {"ls", "cat", "cd", "echo", "pwd", "head", "tail", "grep", "rg", "find", "sed", "awk", "wc", "which",
            "type", "test", "true", "false", "sleep", "open", "mkdir", "touch", "rm", "cp", "mv", "clear", "date",
            "diff", "sort", "uniq", "tree", "stat", "file", "less", "more", "kill", "ps", "export", "source"}
_PREFIX = re.compile(r"^(?:\s*cd\s+\S+\s*&&\s*|\s*(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)+|\s*(?:sudo|time|nice)\s+)")
_CD = re.compile(r"^\s*cd\s+(\S+)\s*&&")

# What a command is *for*. Two commands in the same tool family with the same intent are the same
# job done two ways, so a failure followed by a success is a fix, whatever flags or pipes come along.
_FAMILY = {"npm": "node", "yarn": "node", "pnpm": "node", "bun": "node", "npx": "node", "pnpx": "node",
           "python": "py", "python3": "py", "py": "py", "pytest": "py", "pip": "py", "pip3": "py", "poetry": "py",
           "uv": "py", "pipenv": "py", "tox": "py", "nox": "py"}
_RECOGNISED = {"node", "py", "make", "cargo", "go", "mvn", "gradle", "gradlew", "dotnet", "rake", "bundle",
               "composer", "mix", "deno"}
_INTENT_WORDS = {
    "test": ("test", "tests", "testing", "spec", "specs", "jest", "vitest", "mocha", "pytest", "unittest", "e2e",
             "cypress", "playwright"),
    "build": ("build", "compile", "bundle", "dist", "package", "tsc", "webpack"),
    "lint": ("lint", "eslint", "ruff", "flake8", "pylint"),
    "format": ("fmt", "format", "prettier", "black", "isort"),
    "typecheck": ("typecheck", "types", "mypy", "pyright"),
    "install": ("install", "ci", "i", "add", "sync", "bootstrap", "setup"),
    "run": ("start", "serve", "dev", "run", "watch", "preview"),
    "deploy": ("deploy", "release", "publish"),
    "migrate": ("migrate", "migration", "migrations", "db"),
}
_WORD2INTENT = {w: k for k, ws in _INTENT_WORDS.items() for w in ws}
# errors that mean "this was invoked wrongly" (wrong path, script, module, tool): then even a fix that
# differs only in an operand is a real fix. A failing test run is not that.
_INVOCATION = re.compile(
    r"no such file|can't open file|cannot open|not found|cannot find|missing script|enoent|no such (?:command|module)"
    r"|unknown (?:command|option|script)|is not recognized|no rule to make target|permission denied"
    r"|modulenotfounderror|importerror|usage:", re.I)
_FAIL_MARK = re.compile(
    r"^\s*(?:npm (?:ERR!|error)|error\b|fatal:|FAIL\b|FAILED\b|Traceback \(most recent call last\)|make: \*\*\*)"
    r"|\b(?:ModuleNotFoundError|ImportError|Cannot find module|command not found|No such file or directory"
    r"|Missing script|ELIFECYCLE|Exit code [1-9])\b", re.I | re.M)


def clean_cmd(cmd):
    """The command up to the first unquoted pipe, redirect or `;`: what it is, not where its output goes."""
    s, out, q = cmd or "", [], None
    for i, c in enumerate(s):
        if q:
            out.append(c)
            if c == q and s[i - 1] != "\\":
                q = None
        elif c in "'\"":
            q = c
            out.append(c)
        elif c in "|>;" or (c == "2" and s[i:i + 2] == "2>" and (i == 0 or s[i - 1] == " ")) or s[i:i + 2] == "&>":
            break
        else:
            out.append(c)
    return "".join(out).rstrip()


def has_pipe(cmd):
    """True when an unquoted pipe or `||` could be hiding the real exit code."""
    return clean_cmd(cmd) != (cmd or "").rstrip() and bool(re.search(r"(?<![\\'\"])\|", cmd or ""))


def chain_of(cmd):
    """Whose exit code is it? "||" (also a newline): never trust a success. ";": the last command's, so only
    clean output counts. None: the command's own."""
    s = re.sub(r"\\.", "", (cmd or "").strip(), flags=re.S)  # escapes (`find -exec .. \;`) and line continuations
    s = re.sub(r"'[^']*'|\"[^\"]*\"", "", s)
    if "||" in s or "\n" in s:
        return "||"
    return ";" if ";" in s else None


def full_cmd(cmd):
    return " ".join(clean_cmd(cmd).split())[:300]


def strip_prefix(cmd):
    """The command without leading `cd x &&`, env assignments and sudo/time."""
    c = full_cmd(cmd)
    prev = None
    while prev != c:
        prev, c = c, _PREFIX.sub("", c, count=1)
    return c.strip()


def core_cmd(cmd):
    c = strip_prefix(cmd)
    c = re.sub(r"^(?:python3?|py)\b", "python", c)
    c = re.sub(r"^python -m ", "", c)
    return c.strip()


def _program(core):
    return core.split(" ", 1)[0].rsplit("/", 1)[-1] if core else ""


def _intent_of(word):
    return _WORD2INTENT.get(re.split(r"[:_./-]", (word or "").lower())[0])


def _split(c):
    try:
        return shlex.split(c)
    except ValueError:
        return c.split()


class Parsed:
    def __init__(self, prog, family, intent, form):
        self.prog, self.family, self.intent, self.form = prog, family, intent, form

    @property
    def recognised(self):
        return self.intent in _INTENT_WORDS


def parse(cmd):
    """(program, tool family, intent, form) of a command, or None. `form` ignores operands such as test files,
    so `pytest a.py` and `pytest b.py` share a form, while `npm test` and `npm run test:unit` do not."""
    m = _CD.match(full_cmd(cmd))
    cd = m.group(1) if m else ""
    toks = _split(strip_prefix(cmd))
    if not toks:
        return None
    prog = toks[0].rsplit("/", 1)[-1]
    fam = _FAMILY.get(prog, prog)
    rest = toks[1:]
    flags = frozenset(t for t in rest if t.startswith("-"))
    non = [t for t in rest if not t.startswith("-")]
    head, sub, intent = re.sub(r"^(?:python3?|py)$", "python", prog), "", None
    if fam == "node":
        if prog in ("npx", "pnpx"):
            sub = non[0] if non else ""
        elif non and non[0] in ("run", "run-script", "exec", "x", "dlx"):
            sub = non[1] if len(non) > 1 else ""
        else:
            sub = non[0] if non else ""
        intent = _intent_of(sub) or sub
    elif fam == "py":
        if prog in ("pytest", "tox", "nox"):
            intent = "test"
        elif "-m" in rest and rest.index("-m") + 1 < len(rest):
            sub = "-m " + rest[rest.index("-m") + 1]
            intent = _intent_of(rest[rest.index("-m") + 1]) or rest[rest.index("-m") + 1]
        elif prog in ("poetry", "uv", "pipenv") and non[:1] == ["run"] and len(non) > 1:
            sub = non[1]
            intent = _intent_of(sub) or sub
        elif prog in ("pip", "pip3", "poetry", "uv", "pipenv"):
            sub = non[0] if non else ""
            intent = _intent_of(sub) or sub
        else:  # python script.py: the script path is part of what the command is
            sub = non[0] if non else ""
            intent = "run"
    else:
        sub = non[0] if non else ""
        intent = _intent_of(sub) or sub
    return Parsed(prog, fam, intent, (cd, head, sub, flags))


def related(failed, fixed, invocation_error=False):
    """Is `fixed` the same job as `failed`, done differently? Same tool family and intent, and it must differ
    in form (script, flags, program, directory), unless the failure was an invocation error."""
    a, b = parse(failed), parse(fixed)
    if not a or not b or a.prog in _TRIVIAL or b.prog in _TRIVIAL or a.family != b.family:
        return False
    if not a.intent or a.intent != b.intent:
        if a.recognised or b.recognised or a.family in _RECOGNISED:
            return False  # lint is not test; install is not build
        return difflib.SequenceMatcher(None, core_cmd(failed), core_cmd(fixed)).ratio() >= 0.8
    if a.form == b.form:
        return invocation_error
    return True


def masked_failure(cmd, resp):
    """A build/test/lint command piped through tail/grep exits 0 even when it failed. Judge by its output,
    but only for commands whose intent we recognise, so `git log | head` is never mistaken for a failure."""
    if not has_pipe(cmd):
        return None
    p = parse(cmd)
    if not p or p.prog in _TRIVIAL or not (p.recognised or p.family in _RECOGNISED):
        return None
    text = common.response_text(resp)
    tail = "\n".join(text.splitlines()[-40:])
    return text if _FAIL_MARK.search(tail) else None


def _pattern_for(failed, fix):
    """A regex that matches the failed command but not the working one, or None."""
    f_full, x_full = full_cmd(failed), full_cmd(fix)
    toks = [t for t in strip_prefix(failed).split(" ") if not t.startswith("-")][:3]
    for pat in (r"(?<!\S)" + r"\s+".join(re.escape(t) for t in toks) + r"(?!\S)" if toks else None,
                r"^\s*" + re.escape(f_full) + r"\s*$"):
        if pat and re.search(pat, f_full) and not re.search(pat, x_full):
            return pat
    return None


def _anchors_for(fix):
    core = core_cmd(fix)
    m = re.match(r"(?:npm|pnpm|yarn|bun)\s+run\s+([\w:.-]+)", core)
    if m:
        return [{"file": "package.json", "script": m.group(1)}]
    m = re.match(r"make\s+([A-Za-z0-9_.-]+)", core)
    if m:
        return [{"file": "Makefile", "script": m.group(1)}]
    return []


def _learn(store, failed, error, fix):
    """Save the verified pair as a command rule. Returns the store Result or None."""
    if _secret_in(store, failed, fix, error):
        return None  # never build a rule out of text that contains a secret or a secret-named flag
    failed, fix = common.scrub_paths(failed, store.project), common.scrub_paths(fix, store.project)
    error = common.scrub_paths(error, store.project)  # rule files are shared: no personal paths
    pat = _pattern_for(failed, fix)
    if not pat:
        return None
    f_full, x_full = full_cmd(failed), full_cmd(fix)
    err = common.clip(error, 140) or "it exited with an error"
    toks = [t for t in strip_prefix(failed).split(" ") if not t.startswith("-")][:3]
    fields = {
        "topic": "cmd " + " ".join(toks),
        "who": store_mod.resolve_who(None, store.project),
        "why": "Learned from a failure in this project: %s. The fix was verified in the same session." % err,
        "scope": "command",
        "match": {"tool": "Bash", "pattern": pat},
        "instead": common.clip(x_full, 200),
        "source": "failure",
        "enforce": "remind",
        "anchors": _anchors_for(fix),
    }
    body = "`%s` fails here (%s); `%s` works." % (f_full, common.clip(err, 100), x_full)
    try:
        return store.upsert(fields, body)
    except (store_mod.StoreError, firewall.SecretError):
        return None


def _bash(payload):
    if payload.get("tool_name") != "Bash":
        return None
    tin = payload.get("tool_input")
    cmd = tin.get("command") if isinstance(tin, dict) else None
    return cmd if isinstance(cmd, str) and cmd.strip() else None


def _secret_in(store, *texts):
    """True if any text holds a secret, or a command puts something in a secret-named flag or variable."""
    return any(firewall.scan(t, store.project) or firewall.has_secret_slot(t) for t in texts if t)


def _remember_failure(store, cmd, text, sid):
    # scrub before anything is stored: pending_failures never holds a raw secret
    full = full_cmd(cmd)
    secret = _secret_in(store, full, text)
    clean_full, _ = firewall.redact(full, store.project)
    clean_text, _ = firewall.redact(text or "", store.project)

    def work(st):
        lst = st.setdefault("pending_failures", {}).setdefault(sid, [])
        lst[:] = [p for p in lst if p.get("cmd") != clean_full]
        lst.append({"cmd": clean_full, "error": common.short_error(common.scrub_paths(clean_text, store.project)),
                    "age": 0, "inv": bool(_INVOCATION.search(text or "")), "secret": secret})
        del lst[:-MAX_PENDING]
    store.mutate_state(work)


def record_failure(store, payload, sid):
    """PostToolUseFailure (and PostToolUse payloads that describe an error)."""
    cmd = _bash(payload)
    if cmd is None or payload.get("is_interrupt"):
        return None
    err = payload.get("error")
    text = err if isinstance(err, str) else common.response_text(payload.get("tool_response"))
    _remember_failure(store, cmd, text, sid)
    return None


def post_tool_use(store, payload, sid):
    """PostToolUse on Bash: a real failure, a failure hidden behind a pipe, or a success."""
    cmd = _bash(payload)
    if cmd is None:
        return None
    resp = payload.get("tool_response")
    if common.looks_failed(resp):
        return record_failure(store, payload, sid)
    masked = masked_failure(cmd, resp)
    if masked is not None:
        _remember_failure(store, cmd, masked, sid)
        return None
    return record_success(store, payload, sid)


def record_success(store, payload, sid):
    """A similar command succeeding after a failure is a verified fix."""
    cmd = _bash(payload)
    if cmd is None:
        return None
    pending = store.load_state().get("pending_failures", {}).get(sid)
    if not pending:
        return None  # nothing failed in this session: no lock, no write
    chain = chain_of(cmd)
    text = common.response_text(payload.get("tool_response")) if chain else ""
    if chain and _FAIL_MARK.search(text):
        # `cmd 2>&1; ls` to read the whole error: keep it, with the fuller diagnosis a `| tail` had cut off
        if any(p["cmd"] == firewall.redact(full_cmd(cmd), store.project)[0] for p in pending):
            _remember_failure(store, cmd, text, sid)
        return None
    if chain == "||":
        return None  # exit 0 says nothing here: keep the failure, learn nothing

    def work(st):
        lst = st.get("pending_failures", {}).get(sid, [])
        full = full_cmd(cmd)
        clean_full, _ = firewall.redact(full, store.project)
        learned = None
        for p in reversed(lst):
            if p["cmd"] in (full, clean_full):  # the same command now works: a retry, nothing to learn
                if chain:
                    continue  # `cmd; ls` exits 0 because `ls` did: not a retry that worked
                lst.remove(p)
                break
            if related(p["cmd"], cmd, bool(p.get("inv"))):
                if not (p.get("secret") or _secret_in(store, cmd)):
                    learned = _learn(store, p["cmd"], p.get("error", ""), cmd)
                lst.remove(p)
                break
        for p in lst:
            p["age"] = int(p.get("age", 0)) + 1
        lst[:] = [p for p in lst if p["age"] <= MAX_AGE]
        if not lst:
            st["pending_failures"].pop(sid, None)
        return learned
    res = store.mutate_state(work)
    if res is not None and res.action in ("added", "updated"):
        return {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": common.clip(
            "never-say-it-twice: %s command rule `%s` (failure then fix verified): %s"
            % (res.action, res.rule.id, res.rule.body), 400)}}
    return None
