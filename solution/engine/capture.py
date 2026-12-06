"""UserPromptSubmit and the failure-to-fix learner.

Prompts: inject task-scoped rules whose keywords appear in the prompt, and nudge Claude to record
decisions, corrections and temporary rules through the remember skill (the hook cannot judge
nuance; Claude can).

Failures: a failed Bash command is remembered per session. When a later, similar command succeeds,
that pair is a verified fix and becomes a command-scoped rule (source: failure).
"""
import difflib
import re

import common
import firewall
import store as store_mod

# ------------------------------------------------------------------ cues

_CUES = [
    ("decision", re.compile(
        r"\b(we(?:'ve| have)?\s+(?:decided|agreed)|(?:it'?s|that'?s)\s+(?:decided|agreed)|decision\s*:|"
        r"agreed\b|let'?s\s+(?:go with|stick with|use)|we(?:'re| are)\s+(?:going with|switching to)|"
        r"we\s+switched\s+to)", re.I)),
    ("standing instruction", re.compile(
        r"\b(from now on|going forward|never\s+(?:use|run|call|edit|touch|commit)|always\s+(?:use|run|call)|"
        r"stop\s+using|do\s*n[o']t\s+use|don'?t\s+use)\b", re.I)),
    ("temporary rule", re.compile(
        r"(\buntil\b[^.?!\n]{0,60}\b(?:ships?|shipped|merged?|lands?|landed|released?|done|finished|complete[d]?|"
        r"redesign|launch(?:es|ed)?|v?\d+(?:\.\d+)*)\b|"
        r"\bdo\s*n[o']t\s+touch\b[^.?!\n]{0,80}\buntil\b|\bleave\b[^.?!\n]{0,60}\balone\b|"
        r"\bfor now\b|\btemporarily\b)", re.I)),
    ("correction", re.compile(
        r"(\binstead of\b|\bthat'?s wrong\b|\bno,\s*(?:use|it'?s|we|that)|\bnot that one\b|"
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


def full_cmd(cmd):
    return " ".join((cmd or "").split())[:300]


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


def related(failed, fixed):
    a, b = core_cmd(failed), core_cmd(fixed)
    if not a or not b or _program(a) in _TRIVIAL or _program(b) in _TRIVIAL:
        return False
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.55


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
    if firewall.scan("\n".join((failed, fix, error)), store.project):
        return None  # never build a rule out of text that contains a secret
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
        "instead": x_full,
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


def record_failure(store, payload, sid):
    """PostToolUseFailure (and PostToolUse payloads that describe an error)."""
    cmd = _bash(payload)
    if cmd is None or payload.get("is_interrupt"):
        return None
    if payload.get("hook_event_name") == "PostToolUseFailure" or "error" in payload:
        text = payload.get("error") if isinstance(payload.get("error"), str) else common.response_text(payload.get("tool_response"))
    else:
        text = common.response_text(payload.get("tool_response"))

    def work(st):
        lst = st.setdefault("pending_failures", {}).setdefault(sid, [])
        full = full_cmd(cmd)
        lst[:] = [p for p in lst if p.get("cmd") != full]
        lst.append({"cmd": full, "error": common.short_error(common.scrub_paths(text, store.project)), "age": 0})
        del lst[:-MAX_PENDING]
    store.mutate_state(work)
    return None


def record_success(store, payload, sid):
    """PostToolUse on Bash: a similar command succeeding after a failure is a verified fix."""
    cmd = _bash(payload)
    if cmd is None:
        return None
    pending = store.load_state().get("pending_failures", {}).get(sid)
    if not pending:
        return None  # nothing failed in this session: no lock, no write

    def work(st):
        lst = st.get("pending_failures", {}).get(sid, [])
        full = full_cmd(cmd)
        learned = None
        for p in reversed(lst):
            if p["cmd"] == full:  # the same command now works: a retry, nothing to learn
                lst.remove(p)
                break
            if related(p["cmd"], cmd):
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
