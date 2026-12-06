"""Know when a rule stops applying. Runs on SessionStart.

1. expires_when: tag / branch_merged / date / file_exists / file_absent. Met -> archived.
2. anchors (and path globs): a referenced file or script that moved or vanished -> rule marked stale
   (never auto-archived: the person decides) with a concrete proposal.
3. unused command/task reminders the plugin learned from failures (source: failure): not used for
   NSIT_RETIRE_AFTER sessions (default 15) -> archived. User-stated rules are never retired for lack of use.
"""
import datetime
import glob
import json
import os
import re

import claudemd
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
            if common.ever_existed(project, f) is False:
                continue  # never existed in git: a planned location, not a moved one
            moved = common.moved_to(project, f)
            probs.append("%s no longer exists" % f + (" (moved to %s)" % moved if moved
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
    msg = "no file matches %s any more" % ", ".join(globs)
    prefixes = []
    for g in globs:  # the folder each glob starts in
        lead = []
        for part in g.split("/"):
            if re.search(r"[*?\[{]", part):
                break
            lead.append(part)
        prefixes.append("/".join(lead))
    if all(p and common.ever_existed(project, p) is False for p in prefixes):
        return []  # none of those folders ever existed: paths for files still to come, not paths that moved
    for g, prefix in zip(globs, prefixes):  # where did the folder the glob starts in go?
        if prefix and not os.path.exists(os.path.join(project, prefix)):
            moved = common.moved_to(project, prefix)
            if moved:
                return [msg + " (%s moved to %s: update paths to %s)" % (prefix, moved, moved + g[len(prefix):])]
    return [msg]


_LOCKS = {"npm": ("package-lock.json",), "yarn": ("yarn.lock",), "pnpm": ("pnpm-lock.yaml",), "bun": ("bun.lockb", "bun.lock")}


def lockfile_problems(project, rule):
    """A rule that prescribes one JS package manager is stale once the repo has moved to another one's lockfile.
    Silent with several lockfiles (ambiguous) or none (nothing to compare with)."""
    forbid, _ = common.facts_from_text(rule.body, rule.meta.get("instead"))
    text = "%s %s" % (rule.body, rule.meta.get("instead") or "")
    want = {pm for pm in _LOCKS if common.mentions(text, pm) and not any(common.mentions(t, pm) for t in forbid)}
    have = {pm for pm, files in _LOCKS.items() if any(os.path.exists(os.path.join(project, f)) for f in files)}
    if not want or len(have) != 1 or have & want:
        return []
    now = next(iter(have))
    return ["it prescribes %s, but the repo now has only %s: update the rule to %s or retire it"
            % (" and ".join(sorted(want)), _LOCKS[now][0] if os.path.exists(os.path.join(project, _LOCKS[now][0]))
               else _LOCKS[now][-1], now)]


class _Repo:
    """Files and scripts of the project, read once per run and only if a rule needs them."""

    def __init__(self, project):
        self.project, self._files = project, None

    def load(self):
        if self._files is None:
            self._files = claudemd._project_files(self.project)
            self.basenames = {f.rsplit("/", 1)[-1] for f in self._files}
            self.pkg = claudemd._scripts_of(self.project, "package.json")
            self.make = claudemd._make_targets(self.project)
        return self


def body_problems(repo, rule):
    """A rule with no anchors can still name files and scripts in its text (`src/api/`, `npm run db:seed`)."""
    repo.load()
    probs, seen = [], set()
    for text in (rule.body, rule.meta.get("instead") or ""):
        if not text:
            continue
        cands = list(claudemd._TICKS.findall(text))
        for m in re.finditer(r"(?<![\w./`~-])((?:[\w.-]+/)+[\w.-]*)", text):
            p = m.group(1)  # unquoted: only when it plainly is a path under a folder that exists
            if (p.endswith("/") or re.search(r"\.[A-Za-z][A-Za-z0-9]{0,4}$", p)) and \
                    os.path.exists(os.path.join(repo.project, p.split("/", 1)[0])):
                cands.append(p)
        for c in cands:
            c = c.rstrip(".,;:")
            if c in seen or common.ever_existed(repo.project, c) is False:
                continue  # (a path git has never seen is a place to put things, not a reference that went stale)
            seen.add(c)
            hit = claudemd._broken_ref(repo.project, "`%s`" % c, False, repo._files, repo.basenames)
            if hit:
                probs.append("its text refers to a path that changed: %s" % hit["detail"] + (" (%s)" % hit["suggestion"] if "moved" in hit["detail"] else ""))
        scr = (claudemd._broken_script(text, False, repo.pkg, repo.make)  # `make deploy` in backticks
               or claudemd._broken_script(text, True, repo.pkg, repo.make))  # npm run x written plainly
        if scr:
            probs.append("its text uses a script that is gone: %s" % scr["detail"])
    return probs[:3]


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
    repo = _Repo(project)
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
            probs += path_problems(project, rule) + lockfile_problems(project, rule)
            if not probs:  # anchors are the precise check; the rule text is the fallback
                probs += body_problems(repo, rule)
        if probs:
            rs["stale"] = {"detail": "; ".join(probs), "since_session": rs.get("stale", {}).get("since_session", count)}
            rep.stale.append((rule.id, probs))
        else:
            rs.pop("stale", None)
        scope, enforce = rule.meta.get("scope"), rule.meta.get("enforce")
        # only what the plugin learned by itself is retired for lack of use; a person's decision stays
        # until its expires_when, its anchors or a manual expire say otherwise
        if limit and rule.meta.get("source") == "failure" and scope in ("command", "task") and enforce == "remind":
            idle = count - int(rs.get("last_used_session", count))
            if idle >= limit:
                reason = "unused for %d sessions" % idle
                store.expire(rule.id, "unused (%s)" % reason, today)
                st["rules"].pop(rule.id, None)
                rep.archived.append((rule.id, "unused (%s)" % reason))
    return rep
