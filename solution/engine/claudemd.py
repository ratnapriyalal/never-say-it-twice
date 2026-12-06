"""Find stale, contradicting and duplicated lines in the project's CLAUDE.md.

This module only reads. It returns proposals; it never rewrites CLAUDE.md. The hooks pass them
to Claude as context so Claude can propose the exact edit and the person accepts or declines it.
"""
import difflib
import os
import re

import common

FILES = ("CLAUDE.md", os.path.join(".claude", "CLAUDE.md"))
MAX_LINES = 2000
_GENERATED = ("node_modules", "dist", "build", ".venv", "venv", "__pycache__", "coverage", ".next",
              "target", "tmp", ".git", ".cache", "out")
_SRC_EXT = {"py", "sh", "json", "yml", "yaml", "toml", "md", "txt", "cfg", "ini", "lock", "mk", "rb", "go",
            "rs", "java", "sql", "css", "html", "tsx", "jsx"}
_TICKS = re.compile(r"`([^`\n]+)`")
_NPM = re.compile(r"\b(?:npm|pnpm|yarn|bun)\s+run\s+([\w:.-]+)")
_MAKE = re.compile(r"^make\s+([A-Za-z0-9_.-]+)")
_NEG_LINE = re.compile(r"\b(never|don'?t|do not|avoid|stop using|no longer|not)\b", re.I)
_POS_LINE = re.compile(r"\b(always|use|run|prefer|must|should|we use|we run)\b", re.I)
_FORBID = [
    re.compile(r"(?:never|don'?t|do not|avoid|stop using)\s+(?:use\s+|using\s+|run\s+|running\s+)?`?([^`.,;\n]{2,60}?)`?(?=[.,;\n]|\s+instead|\s+and\s|\s+(?:for|in|here|when|on|to|at|with|anywhere)\b|$)", re.I),
    re.compile(r"(?:use|run)\s+`?[^`.,;\n]{2,60}?`?,?\s+instead of\s+`?([^`.,;\n]{2,60}?)`?(?=[.,;\n]|$)", re.I),
]
_PREFER = [
    re.compile(r"(?:always\s+use|always\s+run|use|run)\s+`?([^`.,;\n]{2,60}?)`?,?(?=\s+instead|[.,;\n]|\s+(?:for|in|here|when|on|to|at|with|anywhere)\b|$)", re.I),
]


def _norm(s):
    s = re.sub(r"^[\s>*\-\d.)#]+", "", s)
    return re.sub(r"[^a-z0-9 ]+", "", s.lower()).strip()


def _project_files(project):
    out = common.git(project, "ls-files", "-co", "--exclude-standard")
    if out is not None:
        return set(out.splitlines())
    found = set()
    for dp, dns, fns in os.walk(project):
        dns[:] = [d for d in dns if d not in _GENERATED and not d.startswith(".git")]
        if dp[len(project):].count(os.sep) > 4:
            dns[:] = []
        for fn in fns:
            found.add(os.path.relpath(os.path.join(dp, fn), project).replace(os.sep, "/"))
    return found


def _code_segments(line, in_fence):
    return [line] if in_fence else _TICKS.findall(line)


def _read_lines(project):
    for rel in FILES:
        p = os.path.join(project, rel)
        if os.path.isfile(p):
            try:
                with open(p, "r", encoding="utf-8", errors="replace") as f:
                    return rel, f.read().splitlines()[:MAX_LINES]
            except OSError:
                pass
    return None, []


# ---------------------------------------------------------- rule facts

def _facts(rule):
    forbid, prefer = set(), set()
    body = " ".join(rule.body.split())
    for rx in _FORBID:
        for m in rx.finditer(body):
            forbid.add(m.group(1).strip().lower())
    for rx in _PREFER:
        for m in rx.finditer(body):
            t = m.group(1).strip().lower()
            if t not in forbid:
                prefer.add(t)
    if rule.meta.get("instead"):
        prefer.add(rule.meta["instead"].strip().lower())
    return {t for t in forbid if len(t) >= 3}, {t for t in prefer if len(t) >= 3}


def _mentions(line_l, term):
    return re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(term), line_l) is not None


def _contradiction(line, rule, forbid, prefer):
    ll = line.lower()
    neg = bool(_NEG_LINE.search(line))
    pat = (rule.meta.get("match") or {}).get("pattern")
    if pat and not neg:
        for seg in _TICKS.findall(line):
            try:
                if re.search(pat, seg):
                    return "tells Claude to run `%s`, which rule %s says not to" % (seg, rule.id)
            except re.error:
                break
    for t in forbid:
        if _mentions(ll, t) and _POS_LINE.search(line) and not neg:
            return "tells Claude to use `%s`, but rule %s says not to" % (t, rule.id)
    for t in prefer:
        if _mentions(ll, t) and re.search(r"\b(never|don'?t|do not|avoid|stop using)\b", line, re.I):
            return "forbids `%s`, but rule %s says to use it" % (t, rule.id)
    return None


def _duplicate(line, rule_norm):
    n = _norm(line)
    if len(n) < 15 or not rule_norm:
        return False
    if len(n) >= 30 and (n in rule_norm or rule_norm in n):
        return True
    return difflib.SequenceMatcher(None, n, rule_norm).ratio() >= 0.85


# ---------------------------------------------------------- scan

def scan(project, rules, only=None):
    """Proposals for CLAUDE.md. `only` = rule ids to check lines against (skips the reference checks)."""
    rel, lines = _read_lines(project)
    if not lines:
        return []
    check_refs = only is None
    rules = [r for r in rules if only is None or r.id in only]
    facts = [(r, _facts(r), _norm(r.body)) for r in rules]
    files = _project_files(project) if check_refs else set()
    basenames = {f.rsplit("/", 1)[-1] for f in files}
    pkg_scripts = make_targets = None
    props, seen_norm = [], {}
    in_fence = in_comment = False
    for i, line in enumerate(lines, 1):
        s = line.strip()
        if s.startswith("```") or s.startswith("~~~"):
            in_fence = not in_fence
            continue
        if s.startswith("<!--") and "-->" in s:
            continue
        if "<!--" in s and "-->" not in s:
            in_comment = True
            continue
        if in_comment:
            in_comment = "-->" not in s
            continue
        if not s or len(s) > 400:
            continue
        found = None
        for r, (forbid, prefer), rn in facts:
            why = _contradiction(line, r, forbid, prefer)
            if why:
                found = dict(kind="contradiction", rule=r.id, detail=why,
                             suggestion='replace the line with: "%s" (rule %s, %s, %s)' % (
                                 common.clip(" ".join(r.body.split()), 160), r.id, r.meta.get("who"), r.meta.get("when")))
                break
            if _duplicate(line, rn):
                found = dict(kind="duplicate", rule=r.id, detail="repeats rule %s" % r.id,
                             suggestion="remove the line; rule %s already carries it with who/when/why" % r.id)
                break
        if not found and check_refs:
            n = _norm(line)
            if len(n) >= 20 and n in seen_norm:
                found = dict(kind="duplicate", rule=None, detail="same as line %d" % seen_norm[n],
                             suggestion="remove one of the two")
            seen_norm.setdefault(n, i)
        if not found and check_refs:
            found = _broken_ref(project, line, in_fence, files, basenames)
            if not found:
                if pkg_scripts is None:
                    pkg_scripts = _scripts_of(project, "package.json")
                    make_targets = _make_targets(project)
                found = _broken_script(line, in_fence, pkg_scripts, make_targets)
        if found:
            found.update(file=rel, line_no=i, line=s)
            props.append(found)
    return props


def _scripts_of(project, name):
    import json
    try:
        with open(os.path.join(project, name), encoding="utf-8") as f:
            return set((json.load(f).get("scripts") or {}))
    except (OSError, ValueError, AttributeError):
        return None


def _make_targets(project):
    for n in ("Makefile", "makefile", "GNUmakefile"):
        try:
            with open(os.path.join(project, n), encoding="utf-8", errors="replace") as f:
                return set(re.findall(r"^([A-Za-z0-9_.-]+)\s*:(?!=)", f.read(), re.M))
        except OSError:
            continue
    return None


def _broken_ref(project, line, in_fence, files, basenames):
    for seg in _TICKS.findall(line):
        c = seg.strip().rstrip(".,;:")
        if (not c or len(c) > 120 or re.search(r"[\s*?<>{}$|;&()=:~\\]", c) or c.startswith(("-", "/", "http"))
                or ".." in c.split("/")):
            continue
        has_slash = "/" in c
        m = re.search(r"\.([A-Za-z][A-Za-z0-9]{0,4})$", c)
        ext = m.group(1).lower() if m else None
        if not (has_slash or (ext in _SRC_EXT)):
            continue
        if has_slash and not (ext or c.endswith("/")):
            continue
        first = c.split("/", 1)[0]
        if first in _GENERATED or first.startswith(".env"):
            continue
        if os.path.exists(os.path.join(project, c)):
            continue
        if not has_slash and c in basenames:
            continue
        ign = common.git(project, "check-ignore", "-q", c)
        if ign is not None:  # exit 0 = ignored = generated on purpose
            continue
        moved = common.moved_to(project, c)
        if moved:
            return dict(kind="broken-ref", rule=None, detail="`%s` was moved to `%s`" % (c, moved),
                        suggestion="replace `%s` with `%s`" % (c, moved))
        return dict(kind="broken-ref", rule=None, detail="`%s` does not exist any more" % c,
                    suggestion="update the path or remove the line")
    return None


def _broken_script(line, in_fence, pkg, make):
    for seg in _code_segments(line, in_fence):
        for m in _NPM.finditer(seg):
            name = m.group(1)
            if pkg is not None and name not in pkg:
                near = difflib.get_close_matches(name, sorted(pkg), n=1)
                return dict(kind="broken-script", rule=None,
                            detail="package.json has no script `%s`" % name,
                            suggestion=("use `%s` instead" % near[0]) if near else "update the command or remove the line")
        m = _MAKE.match(seg.strip())
        if m and make is not None and m.group(1) not in make:
            near = difflib.get_close_matches(m.group(1), sorted(make), n=1)
            return dict(kind="broken-script", rule=None,
                        detail="the Makefile has no target `%s`" % m.group(1),
                        suggestion=("use `make %s` instead" % near[0]) if near else "update the command or remove the line")
    return None


def render(props, limit=4, cap=900):
    out = []
    for p in props[:limit]:
        out.append('- %s:%d "%s" %s. Proposed: %s.' % (
            p["file"], p["line_no"], common.clip(p["line"], 70), p["detail"], p["suggestion"]))
    if len(props) > limit:
        out.append("- (+%d more)" % (len(props) - limit))
    return common.clip("\n".join(out), cap)
