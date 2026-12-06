"""Small helpers shared by the hook modules."""
import os
import re
import subprocess

ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
INJECT_CAP = 2000


def nsit_path():
    return os.path.join(os.path.dirname(ENGINE_DIR), "scripts", "nsit")


def nsit_cmd():
    return '"%s"' % nsit_path()


def clip(text, n):
    text = text or ""
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


# ---------------------------------------------------------------- git

def git(project, *args, timeout=3):
    """stdout of a git command, or None if git is missing, not a repo, or the command failed."""
    try:
        p = subprocess.run(["git", "-C", project] + list(args), capture_output=True, text=True,
                           timeout=timeout, env=dict(os.environ, LC_ALL="C", GIT_OPTIONAL_LOCKS="0"))
    except (OSError, subprocess.SubprocessError):
        return None
    return p.stdout if p.returncode == 0 else None


def ever_existed(project, rel):
    """Did git ever track this path? True or False, or None when git cannot say (no repo, no commits yet).
    A path that never existed cannot have moved: a rule about where new files should go is not stale."""
    out = git(project, "log", "-1", "--format=%h", "--", rel)
    return None if out is None else bool(out.strip())


def _renames(project):
    """(old, new) renames, newest first: staged but uncommitted ones (`git mv`), then committed history.
    Paths are relative to the project folder."""
    prefix = (git(project, "rev-parse", "--show-prefix") or "").strip()
    pairs = []

    def rel(p):
        p = p.strip().strip('"')
        return p[len(prefix):] if prefix and p.startswith(prefix) else p

    st = git(project, "status", "--porcelain", "--untracked-files=no")
    for line in (st or "").splitlines():
        if len(line) > 3 and "R" in line[:2] and " -> " in line[3:]:
            old, new = line[3:].split(" -> ", 1)
            pairs.append((rel(old), rel(new)))
    out = git(project, "log", "--diff-filter=R", "-M", "--name-status", "--format=", "--relative", "-n", "300")
    for line in (out or "").splitlines():
        parts = line.split("\t")
        if len(parts) == 3 and parts[0].startswith("R"):
            pairs.append((parts[1], parts[2]))
    return pairs


def moved_to(project, rel):
    """Where git says `rel` (a file or a folder) went, if it still exists there: committed or staged renames."""
    rel = rel.rstrip("/")
    pairs = _renames(project)
    if not pairs:
        return None
    renames = {}
    for old, new in pairs:
        renames.setdefault(old, new)  # newest first: keep the most recent rename of a path
    cur, seen = rel, set()
    while cur in renames and cur not in seen:
        seen.add(cur)
        cur = renames[cur]
    if cur != rel and os.path.exists(os.path.join(project, cur)):
        return cur
    for old, new in pairs:  # a folder: its files were renamed one by one
        if old.startswith(rel + "/"):
            suffix = old[len(rel) + 1:]
            if new.endswith("/" + suffix):
                folder = new[: -(len(suffix) + 1)]
                if os.path.isdir(os.path.join(project, folder)):
                    return folder
    return None


# ---------------------------------------------------------------- globs

def glob_to_regex(g):
    i, out = 0, []
    while i < len(g):
        c = g[i]
        if c == "*":
            if g[i:i + 2] == "**":
                i += 2
                if g[i:i + 1] == "/":
                    i += 1
                    out.append("(?:.*/)?")
                else:
                    out.append(".*")
                continue
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        elif c == "{" and g.find("}", i) > 0:
            j = g.find("}", i)
            out.append("(?:" + "|".join(re.escape(x) for x in g[i + 1:j].split(",")) + ")")
            i = j + 1
            continue
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("^" + "".join(out) + "$")


def path_matches(globs, rel):
    rel = rel.replace(os.sep, "/")
    for g in globs or []:
        g = g[2:] if g.startswith("./") else g
        rx = glob_to_regex(g)
        if rx.match(rel) or ("/" not in g and rx.match(rel.rsplit("/", 1)[-1])):
            return True
    return False


def rel_to_project(project, path):
    """Project-relative path of a file, or None if it lies outside the project."""
    if not path:
        return None
    p = path if os.path.isabs(path) else os.path.join(project, path)
    try:
        r = os.path.relpath(os.path.realpath(p), os.path.realpath(project))
    except ValueError:
        return None
    if r.startswith(".."):
        return None
    return r.replace(os.sep, "/")


# ---------------------------------------------------------------- rules and state

_NEG = re.compile(r"\b(never|don'?t|do not|must not|mustn'?t|avoid|no longer|not allowed|forbidden|"
                  r"stop using|shouldn'?t|should not)\b", re.I)


def is_prohibition(rule):
    """A rule whose matched action is the wrong way to do it: it names a replacement or says never/don't."""
    return bool(rule.meta.get("instead")) or bool(_NEG.search(rule.body or ""))


def session_count(st):
    return int(st.get("session", {}).get("count", 0) or 0)


def rule_state(st, rid):
    rs = st.setdefault("rules", {}).setdefault(rid, {})
    cnt = session_count(st)
    rs.setdefault("first_seen_session", cnt)
    rs.setdefault("last_used_session", cnt)
    return rs


def mark_used(st, rid):
    rs = rule_state(st, rid)
    rs["last_used_session"] = session_count(st)
    rs["hits"] = int(rs.get("hits", 0)) + 1
    return rs


def injected(st, sid):
    return st.setdefault("session", {}).setdefault("injected", {}).setdefault(sid, [])


def rule_line(rule, with_instead=True):
    m = rule.meta
    s = "- [%s] %s" % (rule.id, " ".join(rule.body.split()))
    s += " (why: %s; %s, %s)" % (m.get("why", ""), m.get("who", ""), m.get("when", ""))
    if with_instead and m.get("instead"):
        s += " Instead: %s" % m["instead"]
    return s


def fit_lines(header, lines, cap=INJECT_CAP):
    """header + as many lines as fit under cap characters."""
    out, used = [header], len(header)
    for ln in lines:
        if used + len(ln) + 1 > cap:
            out.append("(+%d more rule(s) not shown)" % (len(lines) - (len(out) - 1)))
            break
        out.append(ln)
        used += len(ln) + 1
    return "\n".join(out)


# ---------------------------------------------------------------- failures

def looks_failed(resp):
    """Does a PostToolUse tool_response describe a failed command?"""
    if isinstance(resp, dict):
        for k in ("exit_code", "exitCode", "returncode", "return_code", "code"):
            v = resp.get(k)
            if isinstance(v, int) and not isinstance(v, bool) and v != 0:
                return True
        return bool(resp.get("is_error") or resp.get("isError")) and not resp.get("interrupted")
    if isinstance(resp, str):
        return bool(re.match(r"\s*(Exit code [1-9]|Error:)", resp))
    return False


def response_text(resp):
    if isinstance(resp, dict):
        return "\n".join(str(resp.get(k) or "") for k in ("error", "stderr", "stdout") if resp.get(k))
    return resp if isinstance(resp, str) else ""


def scrub_paths(text, project=None):
    """Keep personal paths out of rule files: the project folder becomes '.', a home folder '~'."""
    text = text or ""
    roots = []
    if project:
        roots += [os.path.realpath(project), os.path.abspath(project)]
    for r in sorted(set(roots), key=len, reverse=True):
        if len(r) > 1:
            text = re.sub(re.escape(r) + r"(?=/|$|[\s'\"):,;])", ".", text)
    home = os.path.expanduser("~")
    if len(home) > 3:
        text = text.replace(home, "~")
    text = re.sub(r"/(?:Users|home)/[^/\s'\"]+", "~", text)
    return re.sub(r"/(?:private/)?(?:var/folders|tmp)/[^\s'\"]*", "<tmp>", text)


def short_error(text, n=140):
    """The most informative line of an error: skip npm's `> script` echo lines and bare exit codes."""
    lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
    lines = [l for l in lines if not re.match(r"^Exit code \d+$", l, re.I) and not l.startswith((">", "$"))]
    pick = next((l for l in lines if re.search(r"error|fail|not found|cannot|can't|no such|denied|missing|unable",
                                               l, re.I)), lines[0] if lines else "")
    return clip(pick, n)


# ---------------------------------------------------------------- what a rule says to avoid / prefer

_CUT = r"\s+(?:for|in|here|when|on|to|at|with|anywhere)\b"
_FORBID = [
    re.compile(r"(?:never|don'?t|do not|avoid|stop using)\s+(?:use\s+|using\s+|run\s+|running\s+)?`?([^`.,;\n]{2,60}?)`?"
               r"(?=[.,;\n]|\s+instead|\s+and\s|" + _CUT + r"|$)", re.I),
    re.compile(r"(?:use|run)\s+`?[^`.,;\n]{2,60}?`?,?\s+instead of\s+`?([^`.,;\n]{2,60}?)`?(?=[.,;\n]|" + _CUT + r"|$)", re.I),
    re.compile(r",?\s+not\s+(?:use\s+|using\s+)?`?([^`.,;\n]{2,60}?)`?(?=[.,;\n]|" + _CUT + r"|$)", re.I),
]
_PREFER = [
    re.compile(r"(?:always\s+use|always\s+run|use|run)\s+`?([^`.,;\n]{2,60}?)`?,?(?=\s+instead|[.,;\n]|" + _CUT + r"|$)", re.I),
]


def facts_from_text(body, instead=""):
    """(forbidden terms, preferred terms) a rule's text states, lowercased."""
    forbid, prefer = set(), set()
    text = " ".join((body or "").split())
    for rx in _FORBID:
        for m in rx.finditer(text):
            forbid.add(m.group(1).strip().lower())
    for rx in _PREFER:
        for m in rx.finditer(text):
            t = m.group(1).strip().lower()
            if t not in forbid:
                prefer.add(t)
    if instead:
        prefer.add(instead.strip().lower())
    return {t for t in forbid if len(t) >= 3}, {t for t in prefer if len(t) >= 3}


def mentions(text, term):
    return re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(term), (text or "").lower()) is not None


def contradicts(old_body, old_instead, new_body, new_instead):
    """Does the new text forbid something the old text prescribes (or the reverse)?"""
    fo, po = facts_from_text(old_body, old_instead)
    fn, pn = facts_from_text(new_body, new_instead)
    return (any(t not in fo and mentions(old_body, t) for t in fn)
            or any(t not in fn and mentions(new_body, t) for t in fo))
