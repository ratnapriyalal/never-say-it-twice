"""Know when a rule stops applying. Runs on SessionStart.

1. expires_when: tag / branch_merged / date / file_exists / file_absent. Met -> archived.
2. anchors (and path globs): a referenced file or script that moved or vanished -> rule marked stale
   (never auto-archived: the person decides) with a concrete proposal.
3. unused command/task reminders: not used for NSIT_RETIRE_AFTER sessions (default 15) -> archived.
"""
import datetime
import glob
import json
import os
import re

import common

DEFAULT_RETIRE_AFTER = 15


class Report:
    def __init__(self):
        self.archived = []  # (rule id, reason)
        self.stale = []  # (rule id, [problem strings])

    def __bool__(self):
        return bool(self.archived or self.stale)


# ------------------------------------------------------------ expires_when

def _safe_rel(arg):
    n = os.path.normpath(arg)
    return not (os.path.isabs(n) or n.startswith(".."))


def _merged(project, name):
    cur = (common.git(project, "rev-parse", "--abbrev-ref", "HEAD") or "").strip()
    local = common.git(project, "branch", "--merged", "HEAD", "--format=%(refname:short)")
    if local is None:
        return False, None
    if name == cur:
        return False, None  # the checked-out branch is trivially "merged" into itself
    head = (common.git(project, "rev-parse", "HEAD") or "").strip()
    tip = (common.git(project, "rev-parse", "--verify", "-q", name + "^{commit}")
           or common.git(project, "rev-parse", "--verify", "-q", "origin/" + name + "^{commit}") or "").strip()
    if tip and tip == head:
        # same commit as HEAD: a brand-new branch with no work of its own looks merged. Only a merge
        # commit that names it counts.
        out = common.git(project, "log", "--merges", "-F", "--grep", name, "-n", "1", "--format=%H")
        if out and out.strip():
            return True, "branch %s was merged" % name
        return False, None
    if name in local.split():
        return True, "branch %s is merged into %s" % (name, cur or "HEAD")
    remote = common.git(project, "branch", "-r", "--merged", "HEAD", "--format=%(refname:short)") or ""
    if any(r.split("/", 1)[-1] == name for r in remote.split()):
        return True, "branch %s is merged into %s" % (name, cur or "HEAD")
    refs = common.git(project, "for-each-ref", "--format=%(refname:short)", "refs/heads", "refs/remotes") or ""
    if any(r == name or r.split("/", 1)[-1] == name for r in refs.split()):
        return False, None  # exists, not merged yet
    out = common.git(project, "log", "--merges", "-F", "--grep", name, "-n", "1", "--format=%H")
    if out and out.strip():
        return True, "branch %s was merged and deleted" % name
    return False, None


def condition_met(project, cond, today):
    """(met, reason). Unknown or unverifiable conditions are never met."""
    kind, _, arg = (cond or "").partition(":")
    if kind == "tag":
        out = common.git(project, "tag", "--list", arg)
        if out and out.strip():
            return True, "tag %s exists" % arg
    elif kind == "branch_merged":
        return _merged(project, arg)
    elif kind == "date":
        try:
            if today >= datetime.date.fromisoformat(arg):
                return True, "date %s reached" % arg
        except ValueError:
            pass
    elif kind in ("file_exists", "file_absent") and _safe_rel(arg):
        there = os.path.exists(os.path.join(project, arg))
        if there == (kind == "file_exists"):
            return True, "%s %s" % (arg, "exists" if there else "is gone")
    return False, None


# ------------------------------------------------------------ anchors

def _read(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return None


def _pyproject_scripts(text):
    names = set()
    try:
        import tomllib
        d = tomllib.loads(text)
        names |= set((d.get("project", {}).get("scripts") or {}))
        tool = d.get("tool", {})
        for sect in ("poetry", "pdm"):
            names |= set((tool.get(sect, {}).get("scripts") or {}))
        names |= set((tool.get("poe", {}).get("tasks") or {}))
        for env in (tool.get("hatch", {}).get("envs") or {}).values():
            names |= set((env.get("scripts") or {}))
        return names
    except Exception:
        return None


def script_exists(project, file, script):
    """True/False, or True when it cannot be verified (never flag what we cannot read)."""
    text = _read(os.path.join(project, file))
    if text is None:
        return True
    base = os.path.basename(file)
    if base == "package.json":
        try:
            return script in (json.loads(text).get("scripts") or {})
        except ValueError:
            return True
    if base.lower() in ("makefile", "gnumakefile") or base.endswith(".mk"):
        return re.search(r"^%s\s*:" % re.escape(script), text, re.M) is not None
    if base == "pyproject.toml":
        names = _pyproject_scripts(text)
        if names is None:
            return re.search(r"^\s*[\"']?%s[\"']?\s*=" % re.escape(script), text, re.M) is not None
        return script in names
    return script in text


def anchor_problems(project, rule):
    probs = []
    for a in rule.meta.get("anchors") or []:
        f, script = a.get("file"), a.get("script")
        if not f or not _safe_rel(f):
            continue
        if not os.path.exists(os.path.join(project, f)):
            moved = common.moved_to(project, f)
            probs.append("%s no longer exists" % f + (" (git history: moved to %s)" % moved if moved
                                                      else " (deleted or renamed)"))
        elif script and not script_exists(project, f, script):
            probs.append("%s no longer defines `%s`" % (f, script))
    return probs


def path_problems(project, rule):
    globs = rule.meta.get("paths") or []
    if not globs or any("{" in g for g in globs):
        return []
    for g in globs:
        if glob.glob(os.path.join(project, g), recursive=True):
            return []
    return ["no file matches %s any more" % ", ".join(globs)]


# ------------------------------------------------------------ main entry

def retire_after(env=None):
    raw = (env if env is not None else os.environ).get("NSIT_RETIRE_AFTER")
    try:
        return max(0, int(raw)) if raw not in (None, "") else DEFAULT_RETIRE_AFTER
    except ValueError:
        return DEFAULT_RETIRE_AFTER


def run(store, st, today=None, env=None):
    """Apply expiry, staleness and retirement. Mutates `st`; archives via the store."""
    today = today or datetime.date.today()
    project = store.project
    limit = retire_after(env)
    count = common.session_count(st)
    rep = Report()
    for rule in store.list_rules():
        rs = common.rule_state(st, rule.id)
        met, why = condition_met(project, rule.meta.get("expires_when", "manual"), today)
        if met:
            reason = "condition met: %s (%s)" % (rule.meta["expires_when"], why)
            store.expire(rule.id, reason, today)
            st["rules"].pop(rule.id, None)
            rep.archived.append((rule.id, reason))
            continue
        probs = anchor_problems(project, rule)
        if rs.get("first_seen_session", count) < count:  # not in the session it was created
            probs += path_problems(project, rule)
        if probs:
            rs["stale"] = {"detail": "; ".join(probs), "since_session": rs.get("stale", {}).get("since_session", count)}
            rep.stale.append((rule.id, probs))
        else:
            rs.pop("stale", None)
        scope, enforce = rule.meta.get("scope"), rule.meta.get("enforce")
        if limit and scope in ("command", "task") and enforce == "remind":
            idle = count - int(rs.get("last_used_session", count))
            if idle >= limit:
                reason = "unused for %d sessions" % idle
                store.expire(rule.id, "unused (%s)" % reason, today)
                st["rules"].pop(rule.id, None)
                rep.archived.append((rule.id, "unused (%s)" % reason))
    return rep
