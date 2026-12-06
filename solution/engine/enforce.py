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
import re

import common
import store as store_mod

TOOLS = ("Bash", "Edit", "Write")
ESCALATE_AT = 2


def _targets(project, tool, tin):
    if tool == "Bash":
        return [tin.get("command") or ""], None
    path = tin.get("file_path") or tin.get("notebook_path") or ""
    content = tin.get("content") if tool == "Write" else tin.get("new_string")
    return [path, (content or "")[:20000]], common.rel_to_project(project, path)


def _hit(rule, tool, texts, rel):
    m = rule.meta.get("match") or {}
    if m.get("tool") != tool:
        return False
    if tool != "Bash" and rule.meta.get("scope") == "path":
        if rel is None or not common.path_matches(rule.meta.get("paths"), rel):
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


def pre_tool_use(store, payload, sid):
    tool = payload.get("tool_name")
    if tool not in TOOLS:
        return None
    tin = payload.get("tool_input") or {}
    if not isinstance(tin, dict):
        return None
    candidates = [r for r in store.list_rules() if r.meta.get("match")]
    if not candidates:
        return None
    texts, rel = _targets(store.project, tool, tin)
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
