"""never-say-it-twice command line.

  nsit [--project DIR] rule add|update|expire|list ...
  nsit [--project DIR] hook <event>        (reads the hook JSON on stdin, prints the hook answer, exits 0)

Rule commands exit 1 with a plain message on bad input. Hook commands always exit 0:
a plugin must never break the person's session.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import firewall  # noqa: E402
import claudemd  # noqa: E402
import miniyaml  # noqa: E402
import store as store_mod  # noqa: E402

HOOK_EVENTS = ("sessionstart", "pretooluse", "posttooluse", "posttoolusefailure", "userpromptsubmit", "stop")


def project_dir(arg):
    return os.path.abspath(arg or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())


def _anchors(items):
    out = []
    for it in items or []:
        f, _, s = it.partition("#")
        a = {"file": f}
        if s:
            a["script"] = s
        out.append(a)
    return out


def _fields(a):
    f = {
        "id": a.id, "topic": a.topic, "who": a.who, "when": a.when, "why": a.why,
        "scope": a.scope, "paths": a.paths, "keywords": a.keywords,
        "expires_when": a.expires_when, "enforce": a.enforce, "source": a.source,
        "instead": a.instead,
    }
    if a.anchor:
        f["anchors"] = _anchors(a.anchor)
    if a.match_tool or a.match_pattern:
        f["match"] = {"tool": a.match_tool or "Bash", "pattern": a.match_pattern}
    return f


def _add_rule_args(p, update):
    d = (lambda v: None) if update else (lambda v: v)
    p.add_argument("--text", help="the rule, one idea, short")
    p.add_argument("--id")
    p.add_argument("--topic", help="same topic replaces the older rule instead of duplicating it")
    p.add_argument("--who", help="who agreed (name said in conversation); defaults to git user.name")
    p.add_argument("--why")
    p.add_argument("--scope", choices=store_mod.SCOPES, default=d("global"))
    p.add_argument("--paths", nargs="+", help="globs, for scope path")
    p.add_argument("--keywords", nargs="+", help="topic words, for scope task")
    p.add_argument("--expires-when", dest="expires_when", default=d("manual"),
                   help=store_mod.EXPIRES_HELP)
    p.add_argument("--anchor", action="append", help="file or file#script the rule depends on")
    p.add_argument("--enforce", choices=store_mod.ENFORCE, default=d("remind"))
    p.add_argument("--match-tool", dest="match_tool", choices=store_mod.MATCH_TOOLS)
    p.add_argument("--match-pattern", dest="match_pattern", help="regex on the Bash command / file path")
    p.add_argument("--instead", help="what to do instead (shown when a block fires)")
    p.add_argument("--when", help="YYYY-MM-DD, defaults to today")
    p.add_argument("--source", choices=store_mod.SOURCES, default=d("user"))


def build_parser():
    ap = argparse.ArgumentParser(prog="nsit", description="never-say-it-twice rule manager")
    ap.add_argument("--project", help="project folder (default: $CLAUDE_PROJECT_DIR or cwd)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    rule = sub.add_parser("rule").add_subparsers(dest="action", required=True)
    add = rule.add_parser("add", help="add a rule, or replace the one it duplicates")
    _add_rule_args(add, update=False)
    upd = rule.add_parser("update", help="change fields of an existing rule")
    upd.add_argument("rule_id")
    _add_rule_args(upd, update=True)
    exp = rule.add_parser("expire", help="archive a rule that no longer applies")
    exp.add_argument("rule_id")
    exp.add_argument("--reason", default="")
    ls = rule.add_parser("list")
    ls.add_argument("--json", action="store_true")
    ls.add_argument("--archived", action="store_true")

    hook = sub.add_parser("hook")
    hook.add_argument("event")
    return ap


def _rel(path, project):
    return os.path.relpath(path, project)


def cmd_rule(a, project):
    st = store_mod.Store(project)
    if a.action in ("add", "update"):
        fields = _fields(a)
        if a.action == "add":
            if not a.text:
                raise store_mod.StoreError("--text is required")
            fields["who"] = store_mod.resolve_who(a.who, project)
            res = st.upsert(fields, a.text)
        else:
            if a.who:
                fields["who"] = store_mod.resolve_who(a.who, project)
            res = st.update(a.rule_id, {k: v for k, v in fields.items() if v is not None}, a.text)
        print("%s rule %s -> %s" % (res.action, res.rule.id, _rel(res.rule.path, project)))
        if res.superseded:
            print("note: this contradicted rule(s) about the same thing, so it replaced %s instead of "
                  "adding a second rule" % ", ".join(res.superseded))
        if res.redacted:
            print("note: secret-like values were redacted before saving (%s)" % ", ".join(res.redacted))
        props = claudemd.scan(project, st.list_rules(), only=[res.rule.id])
        if props:
            print("CLAUDE.md now conflicts with this rule. Propose these edits to the person; "
                  "do not apply them silently:")
            print(claudemd.render(props))
        return 0
    if a.action == "expire":
        dest = st.expire(a.rule_id, a.reason)
        print("expired rule %s -> %s" % (a.rule_id, _rel(dest, project)))
        return 0
    rules = st.list_archived() if a.archived else st.list_rules()
    if a.json:
        import json
        print(json.dumps([{"meta": r.meta, "body": r.body, "path": _rel(r.path, project)} for r in rules], indent=2))
        return 0
    if not rules:
        print("no %s rules" % ("archived" if a.archived else "active"))
    for r in rules:
        m = r.meta
        print("%-28s %-7s %-6s %-22s %s" % (m["id"], m.get("scope"), m.get("enforce"),
                                           m.get("expires_when"), r.body.replace("\n", " ")[:70]))
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    ap = build_parser()
    a = ap.parse_args(argv)
    if a.cmd == "hook":
        # Hooks never fail the session: whatever happens, exit 0.
        try:
            import hooks
            raw = sys.stdin.read()
            out = hooks.run(a.event, raw, a.project)
            if out:
                sys.stdout.write(out + "\n")
        except Exception:
            pass
        return 0
    project = project_dir(a.project)
    try:
        if a.cmd == "rule":
            return cmd_rule(a, project)
    except (store_mod.StoreError, firewall.SecretError, miniyaml.YamlError) as e:
        sys.stderr.write("nsit: %s\n" % e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
