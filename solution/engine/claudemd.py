"""Find stale, contradicting and duplicated lines in the project's CLAUDE.md.

This module only reads. It returns proposals; it never rewrites CLAUDE.md. The hooks pass them
to Claude as context so Claude can propose the exact edit and the person accepts or declines it.
"""
import difflib
import os
import re
import shlex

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
    return common.facts_from_text(rule.body, rule.meta.get("instead"))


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


def _sentences(s):
    return [p for p in re.split(r"(?<=[.!?])\s+(?=[A-Z`\"'(])", s.strip()) if p.strip()]


def _duplicate(line, rule_norm):
    """Is this whole line the same single instruction as the rule? A multi-sentence line that merely repeats
    one clause is never a duplicate: proposing to delete it would delete the rest of the line too."""
    if len(_sentences(re.sub(r"^[\s>*\-\d.)#]+", "", line))) >= 2:
        return False
    n = _norm(line)
    if len(n) < 15 or not rule_norm:
        return False
    shorter, longer = sorted((len(n), len(rule_norm)))
    if shorter >= 15 and longer <= shorter * 1.3 and (n in rule_norm or rule_norm in n):
        return True
    return difflib.SequenceMatcher(None, n, rule_norm).ratio() >= 0.85


def _replacement_hint(r):
    """Only a global rule (already in Claude's context) may have its text echoed at session start."""
    if r.meta.get("scope") == "global":
        return 'replace the line with: "%s" (rule %s, %s, %s)' % (
            common.clip(" ".join(r.body.split()), 160), r.id, r.meta.get("who"), r.meta.get("when"))
    return "rewrite the line to agree with rule %s (read it with `rule list`)" % r.id


# ---------------------------------------------------------- scan

def scan(project, rules, only=None):
    """Proposals for CLAUDE.md. `only` = rule ids to check lines against (skips the reference checks)."""
    rel, lines = _read_lines(project)
    if not lines:
        return []
    check_refs = only is None
    rules = [r for r in rules if (only is None or r.id in only) and r.meta.get("source") != "claudemd"]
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
        finds = []
        for r, (forbid, prefer), rn in facts:
            why = _contradiction(line, r, forbid, prefer)
            if why:
                finds.append(dict(kind="contradiction", rule=r.id, detail=why, suggestion=_replacement_hint(r)))
                break
            if _duplicate(line, rn):
                finds.append(dict(kind="duplicate", rule=r.id, detail="repeats rule %s" % r.id,
                                  suggestion="remove the line; rule %s already carries it with who/when/why" % r.id))
                break
        if check_refs:
            n = _norm(line)
            if len(n) >= 20 and n in seen_norm:
                finds.append(dict(kind="duplicate", rule=None, detail="same as line %d" % seen_norm[n],
                                  suggestion="remove one of the two"))
            seen_norm.setdefault(n, i)
            # a duplicate or contradiction on a line never hides a broken reference on the same line
            ref = _broken_ref(project, line, in_fence, files, basenames)
            if ref:
                finds.append(ref)
            if pkg_scripts is None:
                pkg_scripts = _scripts_of(project, "package.json")
                make_targets = _make_targets(project)
            scr = _broken_script(line, in_fence, pkg_scripts, make_targets)
            if scr:
                finds.append(scr)
        for found in finds:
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


# ---------------------------------------------------------- prohibitions written in CLAUDE.md itself

_UNIT = r"(?:[^`.,;:\n]|[:.](?=\w))"
_PROHIB = re.compile(
    r"\b(?:never|don'?t|do not|must not|mustn'?t|avoid|stop)\b\s+(?:ever\s+)?"
    r"(?:(?P<verb>run|running|use|using|call|calling|execute|executing|invoke|invoking)\s+)?"
    r"(?P<what>`[^`\n]+`|" + _UNIT + r"{1,60}?)"
    r"(?=\s*(?:[,;\n]|[:.](?!\w)|$)|\s+(?:instead|and|or|unless|because|since|when|if|without|on|in|for|with|at|to|from|"
    r"inside|within|anywhere|here|there)\b)", re.I)
_ALT = re.compile(
    r"(?:\buse\b|\brun\b|\bprefer\b|\btry\b)\s+(?P<alt>`[^`\n]+`|[^`.,;\n]{1,60}?)(?=\s+instead|[.,;\n]|$)|"
    r"\binstead(?:,|:)?\s+(?:use|run)\s+(?P<alt2>`[^`\n]+`|[^`.,;\n]{1,60}?)(?=[.,;\n]|$)", re.I)
_KNOWN_TOOLS = {
    "npm", "npx", "yarn", "pnpm", "bun", "pip", "pip3", "pipenv", "poetry", "uv", "python", "python3", "git", "docker",
    "docker-compose", "kubectl", "helm", "make", "cargo", "go", "rm", "curl", "wget", "sudo", "brew", "apt", "apt-get",
    "terraform", "ansible", "mvn", "gradle", "dotnet", "rake", "bundle", "composer", "gem", "mix", "deno", "node",
}
_SCRIPTISH = re.compile(r"^(?:[\w.-]+:[\w:.-]+|\./\S+|[\w./-]+\.(?:sh|py|js|rb))$")
_NOT_A_COMMAND = {"the", "a", "an", "any", "your", "this", "that", "it", "more", "ever", "again", "them", "those", "these"}
_RUN_VERBS = {"run", "running", "execute", "executing", "call", "calling", "invoke", "invoking"}


def _command_pattern(tokens):
    # a flag may sit anywhere after the command (`git push origin main --force`); other words stay adjacent
    body = re.escape(tokens[0])
    for t in tokens[1:]:
        body += (r"[^;&|\n]*?[ \t]" if t.startswith("-") else r"\s+") + re.escape(t)
    core = r"(?<![\w-])" + body + r"(?![\w-])"
    if tokens[0].startswith("-") or ":" in tokens[0]:
        return core  # a bare flag (`--force`) or script name (`db:reset`) is a problem anywhere in the command
    return r"(?:^|[;&|(\n])\s*(?:(?:sudo|time|nohup|env)\s+)*" + core


def prohibitions(project):
    """Clear command prohibitions written in CLAUDE.md ('never run X', 'don't use X, use Y instead').

    Returns [{id, file, line_no, line, what, alt, pattern}]. Read-only: nothing is written anywhere."""
    rel, lines = _read_lines(project)
    out, seen = [], set()
    in_fence = in_comment = False
    for i, line in enumerate(lines, 1):
        s = line.strip()
        if s.startswith("```") or s.startswith("~~~"):
            in_fence = not in_fence
            continue
        if in_fence or not s or len(s) > 400:
            continue
        if s.startswith("<!--") and "-->" in s:
            continue
        if "<!--" in s and "-->" not in s:
            in_comment = True
            continue
        if in_comment:
            in_comment = "-->" not in s
            continue
        for m in _PROHIB.finditer(s):
            raw = m.group("what").strip()
            backticked = raw.startswith("`") and raw.endswith("`")
            what = raw.strip("`").strip()
            try:
                tokens = shlex.split(what)
            except ValueError:
                tokens = what.split()
            if not tokens or len(tokens) > 6 or tokens[0].lower() in _NOT_A_COMMAND:
                continue
            verb = (m.group("verb") or "").lower()
            first = tokens[0].rsplit("/", 1)[-1]
            ok = (backticked or (verb in _RUN_VERBS and len(tokens) <= 4) or first.lower() in _KNOWN_TOOLS
                  or bool(_SCRIPTISH.match(tokens[0])) or tokens[0].startswith("-"))
            if not ok:
                continue
            pid = "claudemd-" + re.sub(r"[^a-z0-9]+", "-", " ".join(tokens).lower()).strip("-")[:40].strip("-")
            if pid in seen or pid == "claudemd-":
                continue
            seen.add(pid)
            am = _ALT.search(s, m.end())
            alt = None
            if am:
                alt = (am.group("alt") or am.group("alt2") or "").strip().strip("`").strip() or None
            out.append(dict(id=pid, file=rel, line_no=i, line=s, what=" ".join(tokens), alt=alt,
                            pattern=_command_pattern(tokens)))
    return out
