"""Hook dispatch. Every handler is wrapped: an odd payload or an unexpected error must never break a
Claude Code session, so run() always returns either a JSON string or None and never raises.

Set NSIT_DEBUG=1 to see the traceback on stderr.
"""
import datetime
import json
import os
import sys
import traceback

import capture
import claudemd
import common
import enforce
import expiry
import store as store_mod

EVENTS = ("sessionstart", "userpromptsubmit", "pretooluse", "posttooluse", "posttoolusefailure", "stop")
KEEP_SESSIONS = 4


def _project(payload, override):
    for cand in (override, os.environ.get("CLAUDE_PROJECT_DIR"), payload.get("cwd"), os.getcwd()):
        if cand and os.path.isdir(cand):
            return os.path.abspath(cand)
    return os.getcwd()


def _prune(st, keep=KEEP_SESSIONS):
    for key in ("injected",):
        d = st.get("session", {}).get(key)
        if isinstance(d, dict):
            for k in list(d)[:-keep]:
                d.pop(k, None)
    pf = st.get("pending_failures")
    if isinstance(pf, dict):
        for k in list(pf)[:-keep]:
            pf.pop(k, None)


# ------------------------------------------------------------------ SessionStart

def _summary(store, rules, rep, cm):
    counts = {}
    for r in rules:
        counts[r.meta.get("scope")] = counts.get(r.meta.get("scope"), 0) + 1
    lines = []
    if rules:
        lines.append("never-say-it-twice: %d active rule(s) (%s)." % (
            len(rules), ", ".join("%d %s" % (n, s) for s, n in sorted(counts.items()))))
    if rep and rep.archived:
        lines.append("Archived this session: " + "; ".join("%s (%s)" % a for a in rep.archived) + ".")
    if rep and rep.stale:
        lines.append("Possibly stale (verify, then update or retire with `%s rule update|expire <id>`):" % common.nsit_cmd())
        for rid, probs in rep.stale[:4]:
            lines.append("- %s: %s" % (rid, "; ".join(probs)))
        if len(rep.stale) > 4:
            lines.append("- (+%d more)" % (len(rep.stale) - 4))
    if cm:
        lines.append("CLAUDE.md has lines to fix. Propose these edits to the person; never apply them silently:")
        lines.append(claudemd.render(cm))
    if rules:
        lines.append("Record new decisions with the never-say-it-twice:remember skill (CLI: %s)." % common.nsit_cmd())
    return common.clip("\n".join(lines), common.INJECT_CAP + 500) if lines else None


def session_start(store, payload, sid):
    rules = store.list_rules()
    rep = None
    if rules:
        today = datetime.date.today()

        def work(st):
            sess = st.setdefault("session", {})
            if sess.get("last_id") != sid:
                sess["count"] = common.session_count(st) + 1
                sess["last_id"] = sid
            sess.setdefault("injected", {})[sid] = []  # a compact or clear loses injected text: allow it again
            _prune(st)
            return expiry.run(store, st, today)
        rep = store.mutate_state(work)
        rules = store.list_rules()
    cm = claudemd.scan(store.project, rules)
    text = _summary(store, rules, rep, cm)
    if not text:
        return None
    return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}


# ------------------------------------------------------------------ Stop

def stop(store, payload, sid):
    """Housekeeping only: never blocks, never continues the turn, never loops."""
    if not os.path.exists(store.state_path):
        return None
    store.mutate_state(_prune)
    return None


# ------------------------------------------------------------------ dispatch

def _post_tool_use(store, payload, sid):
    if common.looks_failed(payload.get("tool_response")):
        return capture.record_failure(store, payload, sid)
    return capture.record_success(store, payload, sid)


HANDLERS = {
    "sessionstart": session_start,
    "userpromptsubmit": capture.prompt_submit,
    "pretooluse": enforce.pre_tool_use,
    "posttooluse": _post_tool_use,
    "posttoolusefailure": capture.record_failure,
    "stop": stop,
}


def run(event, raw, project=None):
    """Handle one hook call. Returns the JSON string to print on stdout, or None."""
    try:
        event = (event or "").lower()
        handler = HANDLERS.get(event)
        if handler is None:
            return None
        try:
            payload = json.loads(raw) if raw and raw.strip() else {}
        except ValueError:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        sid = str(payload.get("session_id") or "unknown")
        if event == "posttoolusefailure":
            payload.setdefault("hook_event_name", "PostToolUseFailure")
        store = store_mod.Store(_project(payload, project))
        out = handler(store, payload, sid)
        return json.dumps(out) if out else None
    except Exception:
        if os.environ.get("NSIT_DEBUG"):
            traceback.print_exc(file=sys.stderr)
        return None
