"""PreToolUse: hard blocks, just-in-time reminders and escalation of repeat offenders.

A rule takes part here when it has a `match` ({tool, pattern}). The pattern is searched in the Bash
command, or in the file path and the new content for Edit/Write. A path-scoped rule also needs the
file to be inside its `paths`.

  enforce: block                    -> deny, with the rule, why and the replacement
  enforce: remind, prohibition      -> remind; the second time it is broken it becomes `enforce: block`
                                       and the call is denied (a prohibition names a replacement via
                                       `instead`, or says never/don't/avoid)
  enforce: remind, informational    -> injected once per session
"""
import os
import re
import shlex

import claudemd
import common
import store as store_mod

TOOLS = ("Bash", "Edit", "Write")
ESCALATE_AT = 2


def _bash_rels(project, cwd, command):
    """Project-relative paths a Bash command works in or names: its cwd, `cd` targets, and any argument
    that is (or points at) a file or folder. A path-scoped rule fires only if one of them is in its paths."""
    base = cwd if cwd and os.path.isabs(cwd) else project
    rels = set()

    def add(p):
        if not p:
            return
        r = common.rel_to_project(project, p if os.path.isabs(p) else os.path.join(base, p))
        if r is not None:
            rels.add(r)

    add(base)
    try:
        toks = shlex.split(command)
    except ValueError:
        toks = command.split()
    for i, t in enumerate(toks):
        if t == "cd" and i + 1 < len(toks):
            add(toks[i + 1])
        if t.startswith("-"):
            if "=" in t:
                add(t.split("=", 1)[1])
            continue
        if "/" in t or os.path.exists(os.path.join(base, t)) or os.path.exists(os.path.join(project, t)):
            add(t if os.path.exists(os.path.join(base, t)) or os.path.isabs(t) else os.path.join(project, t))
    return rels


def _targets(project, tool, tin, cwd=None):
    if tool == "Bash":
        return [tin.get("command") or ""], _bash_rels(project, cwd, tin.get("command") or "")
    path = tin.get("file_path") or tin.get("notebook_path") or ""
    content = tin.get("content") if tool == "Write" else tin.get("new_string")
    return [path, (content or "")[:20000]], common.rel_to_project(project, path)


def _hit(rule, tool, texts, rel):
    m = rule.meta.get("match") or {}
    if m.get("tool") != tool:
        return False
    if rule.meta.get("scope") == "path":
        rels = rel if isinstance(rel, (set, list)) else ([rel] if rel is not None else [])
        globs = rule.meta.get("paths")
        if not any(common.path_matches(globs, r) or common.path_matches(globs, r.rstrip("/") + "/_") for r in rels):
            return False
    try:
        rx = re.compile(m.get("pattern") or "")
    except re.error:
        return False
    return any(rx.search(t) for t in texts if t)


def _deny_reason(rule, escalated):
    m = rule.meta
    s = "Blocked by project rule `%s` (%s, %s): %s" % (rule.id, m.get("who"), m.get("when"), " ".join(rule.body.split()))
    s += " Why: %s." % m.get("why")
    if m.get("instead"):
        s += " Instead: %s" % m["instead"]
    if escalated:
        s += " (This was a reminder; it has now been broken twice, so it is enforced.)"
    return common.clip(s, 900)


def _rules_check(store, payload, sid):
    tool = payload.get("tool_name")
    if tool not in TOOLS:
        return None
    tin = payload.get("tool_input") or {}
    if not isinstance(tin, dict):
        return None
    candidates = [r for r in store.list_rules() if r.meta.get("match")]
    if not candidates:
        return None
    texts, rel = _targets(store.project, tool, tin, payload.get("cwd"))
    hits = [r for r in candidates if _hit(r, tool, texts, rel)]
    if not hits:
        return None

    def work(st):
        seen = common.injected(st, sid)
        denies, notes = [], []
        for r in hits:
            rs = common.mark_used(st, r.id)
            if r.meta.get("enforce") == "block":
                rs["blocked"] = int(rs.get("blocked", 0)) + 1
                denies.append((r, False))
            elif common.is_prohibition(r):
                rs["violations"] = int(rs.get("violations", 0)) + 1
                if rs["violations"] >= ESCALATE_AT or rs.get("escalated"):
                    try:
                        store.update(r.id, {"enforce": "block"})
                    except store_mod.StoreError:
                        pass  # still deny this call; the counter keeps it escalated
                    rs["escalated"] = True
                    denies.append((r, True))
                else:
                    notes.append(r)
            elif r.id not in seen:
                notes.append(r)
        if denies:
            return {"hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": common.clip(" | ".join(_deny_reason(r, e) for r, e in denies[:2]), 1500),
            }}
        if notes:
            for r in notes:
                if r.id not in seen:
                    seen.append(r.id)
            text = common.fit_lines("never-say-it-twice: project rules for this action:",
                                    [common.rule_line(r) for r in notes])
            return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": text}}
        return None

    return store.mutate_state(work)


# ------------------------------------------------------------------ prohibitions that live only in CLAUDE.md

def _promote(store, p):
    """The second time a CLAUDE.md prohibition is broken it becomes a real block rule (source: claudemd)."""
    if len(p["pattern"]) > 200:
        return None
    fields = {
        "id": p["id"], "who": store_mod.resolve_who(None, store.project),
        "why": "CLAUDE.md line %d says so, and it was broken twice" % p["line_no"],
        "scope": "command", "match": {"tool": "Bash", "pattern": p["pattern"]}, "enforce": "block",
        "source": "claudemd", "instead": common.clip(p["alt"], 200) if p["alt"] else None,
    }
    try:
        return store.upsert(fields, common.clip(re.sub(r"^[-*>\s]+", "", " ".join(p["line"].split())), 480))
    except (store_mod.StoreError, ValueError):
        return None


def _claudemd_check(store, payload, sid):
    tin = payload.get("tool_input") or {}
    cmd = tin.get("command") if isinstance(tin, dict) else None
    if not isinstance(cmd, str) or not cmd.strip():
        return None
    props = claudemd.prohibitions(store.project)
    if not props:
        return None
    managed = {r.id for r in store.list_rules()}  # already promoted: the rule itself is enforced above
    hits = []
    for p in props:
        if p["id"] in managed:
            continue
        try:
            if re.search(p["pattern"], cmd):
                hits.append(p)
        except re.error:
            continue
    if not hits:
        return None

    def work(st):
        denies, notes = [], []
        book = st.setdefault("claudemd", {})
        for p in hits:
            rec = book.setdefault(p["id"], {"violations": 0, "line": p["line_no"]})
            rec["violations"] = int(rec.get("violations", 0)) + 1
            if rec["violations"] >= 2 or rec.get("promoted"):
                rec["promoted"] = True
                _promote(store, p)
                denies.append(p)
            else:
                notes.append(p)
        return denies, notes
    denies, notes = store.mutate_state(work)

    def says(p):
        s = "CLAUDE.md:%d says \"%s\"" % (p["line_no"], common.clip(p["line"], 160))
        return s + (" Instead: %s" % p["alt"] if p["alt"] else "")
    if denies:
        reason = " | ".join("Blocked: %s. This was already broken once, so it is now enforced as rule `%s`." % (says(p), p["id"])
                            for p in denies[:2])
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                       "permissionDecisionReason": common.clip(reason, 1500)}}
    text = common.fit_lines("never-say-it-twice: this command breaks a rule written in CLAUDE.md "
                            "(reminder; the next time it is blocked):", ["- " + says(p) for p in notes])
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": text}}


def pre_tool_use(store, payload, sid):
    out = _rules_check(store, payload, sid)
    if out and out["hookSpecificOutput"].get("permissionDecision") == "deny":
        return out
    if payload.get("tool_name") == "Bash":
        cm = _claudemd_check(store, payload, sid)
        if cm and cm["hookSpecificOutput"].get("permissionDecision") == "deny":
            return cm
        if cm and out:  # two reminders: one message
            out["hookSpecificOutput"]["additionalContext"] += "\n" + cm["hookSpecificOutput"]["additionalContext"]
            return out
        return cm or out
    return out
