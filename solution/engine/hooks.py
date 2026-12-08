"""Hook dispatch. Every handler is wrapped: an odd payload or an unexpected error must never break a
Claude Code session, so run() always returns either a JSON string or None and never raises.

Set NSIT_DEBUG=1 to see the traceback on stderr.
"""
import datetime
import json
import os
import re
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

STALE_SHOWN = 10
LEARNED_SHOWN = 5


def _directive():
    """The one standing instruction: capture agreements made in passing, every session, in every project."""
    return ("never-say-it-twice: whenever the person mentions a project decision, convention, preference, freeze or the "
            "reason behind one, even casually inside a coding request, record it right away with the "
            "never-say-it-twice:remember skill (who, when, why, scope; never secrets). CLI: %s" % common.nsit_cmd())


def _learned_lines(rules):
    """Verified commands, so the next session does not have to fail first. Only what the plugin learned itself
    (`source: failure`): rules a person scoped stay out until they apply."""
    learned = [r for r in rules if r.meta.get("source") == "failure" and r.meta.get("scope") == "command"
               and r.meta.get("instead")]
    if not learned:
        return []
    learned.sort(key=lambda r: str(r.meta.get("when") or ""), reverse=True)
    lines = ["Verified commands, learned from failures here:"]
    for r in learned[:LEARNED_SHOWN]:
        m = re.match(r"`([^`]+)` fails here", r.body.strip())
        line = "- run `%s`" % r.meta["instead"] + (" (`%s` fails)" % m.group(1) if m else "")
        lines.append(common.clip(line, 200))
    return lines


def _summary(store, rules, rep, cm):
    counts = {}
    for r in rules:
        counts[r.meta.get("scope")] = counts.get(r.meta.get("scope"), 0) + 1
    lines = [_directive()]
    if rules:
        lines.append("never-say-it-twice: %d active rule(s) (%s)." % (
            len(rules), ", ".join("%d %s" % (n, s) for s, n in sorted(counts.items()))))
    lines += _learned_lines(rules)
    if rep and rep.archived:
        lines.append("Archived this session: " + "; ".join("%s (%s)" % a for a in rep.archived) + ".")
    if rep and rep.stale:
        lines.append("Possibly stale (verify, then update or retire with `%s rule update|expire <id>`):" % common.nsit_cmd())
        for rid, probs in rep.stale[:STALE_SHOWN]:
            lines.append("- %s: %s" % (rid, "; ".join(probs)))
        if len(rep.stale) > STALE_SHOWN:
            lines.append("- (+%d more)" % (len(rep.stale) - STALE_SHOWN))
    if cm:
        lines.append("CLAUDE.md has lines to fix. Propose these edits to the person; never apply them silently:")
        lines.append(claudemd.render(cm))
    return common.clip("\n".join(lines), common.INJECT_CAP + 900)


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
    return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}


# ------------------------------------------------------------------ Stop

def stop(store, payload, sid):
    """Housekeeping only: never blocks, never continues the turn, never loops."""
    if not os.path.exists(store.state_path):
        return None
    store.mutate_state(_prune)
    return None


# ------------------------------------------------------------------ dispatch

HANDLERS = {
    "sessionstart": session_start,
    "userpromptsubmit": capture.prompt_submit,
    "pretooluse": enforce.pre_tool_use,
    "posttooluse": capture.post_tool_use,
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
