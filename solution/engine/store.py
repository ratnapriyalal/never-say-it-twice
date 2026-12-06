"""Rule storage: atomic files, canonical upsert, archive, runtime state.

Layout inside the target project:
  .claude/rules/<id>.md          global and path-scoped rules (Claude Code loads these natively)
  .claude/memory/scoped/<id>.md  command and task-scoped rules (injected by hooks)
  .claude/memory/archive/<id>.md expired rules, kept for provenance
  .claude/memory/state.json      runtime counters (git-ignored)

Every write goes through the secret firewall and the strict YAML writer.
"""
import datetime
import json
import os
import re
import tempfile

import common
import firewall
import miniyaml

try:
    import fcntl
except ImportError:  # pragma: no cover (non-POSIX)
    fcntl = None


class StoreError(ValueError):
    pass


SCOPES = ("global", "path", "command", "task")
ENFORCE = ("remind", "block")
SOURCES = ("user", "failure", "claude", "claudemd")
MATCH_TOOLS = ("Bash", "Edit", "Write")

MAX_BODY = 500
MAX_WHY = 240
MAX_BODY_LINES = 8
MAX_RULES = 100
MAX_KEYWORDS = 12

KEY_ORDER = ("id", "topic", "who", "when", "why", "scope", "paths", "keywords", "expires_when",
             "anchors", "enforce", "match", "instead", "source")
REQUIRED = ("id", "who", "when", "why", "scope", "expires_when", "enforce", "source")

_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_EXPIRES = re.compile(
    r"^(?:manual|tag:\S+|branch_merged:\S+|date:\d{4}-\d{2}-\d{2}|file_exists:\S+|file_absent:\S+)$")
EXPIRES_HELP = ("manual | tag:<name> | branch_merged:<branch> | date:YYYY-MM-DD | "
                "file_exists:<path> | file_absent:<path>  (put free-text conditions in 'why' and use manual)")

GITIGNORE_ENTRIES = (".claude/memory/state.json", ".claude/memory/state.json.corrupt", ".claude/memory/.lock")
_IGNORE_COVERS = {".claude/memory", ".claude/memory/", ".claude/memory/*", "/.claude/memory",
                  "/.claude/memory/", "/.claude/memory/*"}


# ------------------------------------------------------------------ helpers

def atomic_write(path, data):
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    mode = "wb" if isinstance(data, bytes) else "w"
    kw = {} if mode == "wb" else {"encoding": "utf-8"}
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".nsit-", suffix=".tmp")
    try:
        with os.fdopen(fd, mode, **kw) as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def slugify(text, limit=40):
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    s = s[:limit].strip("-")
    return s or "rule"


def clean_who(who):
    """Names only: emails and <...> parts are removed; empty becomes project-user."""
    w = _EMAIL.sub("", who or "")
    w = re.sub(r"<[^>]*>", "", w)
    w = re.sub(r"\s+", " ", w).strip(" ,;<>()")
    return w[:60] or "project-user"


def resolve_who(explicit, project):
    """A name said in conversation first, then git user.name, then project-user. Never an email."""
    import subprocess
    who = clean_who(explicit) if explicit else ""
    if who and who != "project-user":
        return who
    try:
        out = subprocess.run(["git", "config", "user.name"], cwd=project, capture_output=True,
                             text=True, timeout=2).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        out = ""
    return clean_who(out) if out else "project-user"


def _norm_text(s):
    return re.sub(r"\s+", " ", (s or "").casefold()).strip()


def find_repo_root(start):
    cur = os.path.abspath(start)
    while True:
        if os.path.exists(os.path.join(cur, ".git")):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            return None
        cur = parent


class Rule:
    def __init__(self, meta, body, path, loc):
        self.meta, self.body, self.path, self.loc = meta, body, path, loc

    @property
    def id(self):
        return self.meta.get("id")


class Result:
    def __init__(self, action, rule, redacted, superseded=None):
        self.action, self.rule, self.redacted = action, rule, redacted
        self.superseded = superseded or []  # ids of contradicted rules this save replaced or archived


# ------------------------------------------------------------------ store

class Store:
    def __init__(self, project_dir):
        self.project = os.path.abspath(project_dir)
        c = os.path.join(self.project, ".claude")
        self.rules_dir = os.path.join(c, "rules")
        self.memory_dir = os.path.join(c, "memory")
        self.scoped_dir = os.path.join(self.memory_dir, "scoped")
        self.archive_dir = os.path.join(self.memory_dir, "archive")
        self.state_path = os.path.join(self.memory_dir, "state.json")
        self.problems = []
        self._lockfd = None
        self._depth = 0

    # -- locking (re-entrant, advisory)
    def _enter(self):
        if self._depth == 0 and fcntl is not None:
            os.makedirs(self.memory_dir, exist_ok=True)
            self.ensure_gitignored()  # before the lock file exists, so it never shows up untracked
            self._lockfd = open(os.path.join(self.memory_dir, ".lock"), "a+")
            fcntl.flock(self._lockfd, fcntl.LOCK_EX)
        self._depth += 1

    def _exit(self):
        self._depth -= 1
        if self._depth == 0 and self._lockfd is not None:
            try:
                fcntl.flock(self._lockfd, fcntl.LOCK_UN)
            finally:
                self._lockfd.close()
                self._lockfd = None

    def locked(self):
        store = self

        class _Ctx:
            def __enter__(self_):
                store._enter()

            def __exit__(self_, *a):
                store._exit()
        return _Ctx()

    # -- paths
    @staticmethod
    def loc_for(scope):
        return "rules" if scope in ("global", "path") else "scoped"

    def path_for(self, rid, scope):
        d = self.rules_dir if self.loc_for(scope) == "rules" else self.scoped_dir
        return os.path.join(d, rid + ".md")

    # -- reading
    def _read_dir(self, d, loc):
        out = []
        if not os.path.isdir(d):
            return out
        for fn in sorted(os.listdir(d)):
            if not fn.endswith(".md") or fn.startswith("."):
                continue
            p = os.path.join(d, fn)
            try:
                with open(p, "r", encoding="utf-8") as f:
                    meta, body = miniyaml.loads_doc(f.read())
            except miniyaml.YamlError:
                continue  # not one of ours (a person's own rule file): leave it alone
            except OSError as e:
                self.problems.append("%s: %s" % (p, e))
                continue
            if meta.get("id") != fn[:-3] or not isinstance(meta.get("id"), str) or not _ID.match(meta["id"]):
                continue
            out.append(Rule(meta, body, p, loc))
        return out

    def list_rules(self):
        return self._read_dir(self.rules_dir, "rules") + self._read_dir(self.scoped_dir, "scoped")

    def list_archived(self):
        return self._read_dir(self.archive_dir, "archive")

    def get(self, rid):
        for r in self.list_rules():
            if r.id == rid:
                return r
        return None

    # -- validation
    def _normalize(self, f, today):
        m = {}
        scope = f.get("scope") or "global"
        if scope not in SCOPES:
            raise StoreError("scope must be one of: " + ", ".join(SCOPES))
        m["scope"] = scope
        m["who"] = clean_who(f.get("who"))
        when = f.get("when") or today.isoformat()
        if not _DATE.match(str(when)):
            raise StoreError("when must be YYYY-MM-DD")
        m["when"] = str(when)
        why = re.sub(r"\s+", " ", f.get("why") or "").strip()
        if not why:
            raise StoreError("why is required: say the reason behind the rule")
        if len(why) > MAX_WHY:
            raise StoreError("why is %d chars, keep it under %d" % (len(why), MAX_WHY))
        m["why"] = why
        exp = (f.get("expires_when") or "manual").strip()
        if not _EXPIRES.match(exp):
            raise StoreError("expires_when must be: " + EXPIRES_HELP)
        m["expires_when"] = exp
        enforce = f.get("enforce") or "remind"
        if enforce not in ENFORCE:
            raise StoreError("enforce must be remind or block")
        m["enforce"] = enforce
        src = f.get("source") or "user"
        if src not in SOURCES:
            raise StoreError("source must be one of: " + ", ".join(SOURCES))
        m["source"] = src
        if f.get("topic"):
            m["topic"] = slugify(f["topic"], 60)

        paths = [p.strip() for p in (f.get("paths") or []) if p and p.strip()]
        if scope == "path":
            if not paths:
                raise StoreError("scope path needs at least one glob in paths")
            for p in paths:
                if p.startswith("/") or ".." in p.split("/"):
                    raise StoreError("paths must be relative globs inside the project: %s" % p)
            m["paths"] = paths
        elif paths:
            raise StoreError("paths is only for scope path (it would otherwise scope the rule natively)")

        kws = []
        for k in f.get("keywords") or []:
            k = k.strip().lower()
            if k and k not in kws:
                kws.append(k)
        if scope == "task":
            if not kws:
                raise StoreError("scope task needs keywords so it can be matched to a task")
            if len(kws) > MAX_KEYWORDS or any(not 2 <= len(k) <= 40 for k in kws):
                raise StoreError("keywords: at most %d, each 2-40 chars" % MAX_KEYWORDS)
            m["keywords"] = kws
        elif kws:
            raise StoreError("keywords is only for scope task")

        anchors = []
        for a in f.get("anchors") or []:
            if not isinstance(a, dict) or not a.get("file"):
                raise StoreError("each anchor needs a file")
            fl = str(a["file"])
            if fl.startswith("/") or ".." in fl.split("/"):
                raise StoreError("anchor files must be relative to the project: %s" % fl)
            item = {"file": fl}
            if a.get("script"):
                item["script"] = str(a["script"])
            anchors.append(item)
        if anchors:
            m["anchors"] = anchors

        match = f.get("match")
        if match:
            tool, pat = match.get("tool"), match.get("pattern")
            if tool not in MATCH_TOOLS:
                raise StoreError("match.tool must be one of: " + ", ".join(MATCH_TOOLS))
            if not pat or len(pat) > 200:
                raise StoreError("match.pattern is required (max 200 chars)")
            try:
                re.compile(pat)
            except re.error as e:
                raise StoreError("match.pattern is not a valid regex: %s" % e)
            m["match"] = {"tool": tool, "pattern": pat}
        if scope == "command" and not match:
            raise StoreError("scope command needs match (tool Bash + pattern)")
        if scope == "command" and match and match["tool"] != "Bash":
            raise StoreError("scope command rules match Bash commands")
        if enforce == "block" and not match:
            raise StoreError("enforce block needs match (tool + pattern) so it can be checked")
        if f.get("instead"):
            ins = re.sub(r"\s+", " ", f["instead"]).strip()
            if len(ins) > 200:
                raise StoreError("instead is too long (max 200 chars)")
            m["instead"] = ins
        return m

    @staticmethod
    def _check_body(body):
        body = (body or "").replace("\r\n", "\n").strip("\n").strip()
        if not body:
            raise StoreError("the rule text is empty")
        if len(body) > MAX_BODY or body.count("\n") + 1 > MAX_BODY_LINES:
            raise StoreError("rule text is %d chars; keep it under %d chars and %d lines, one idea per rule"
                             % (len(body), MAX_BODY, MAX_BODY_LINES))
        return body

    # -- writing rules
    @staticmethod
    def _same_subject(old, meta):
        """Do two rules govern the same thing (same paths, same command pattern, shared task keywords)?"""
        om = old.meta
        if om.get("scope") != meta["scope"]:
            return False
        if meta["scope"] == "path":
            return set(om.get("paths") or []) == set(meta.get("paths") or [])
        if meta["scope"] == "command":
            return (om.get("match") or {}).get("pattern") == (meta.get("match") or {}).get("pattern")
        if meta["scope"] == "task":
            return bool(set(om.get("keywords") or []) & set(meta.get("keywords") or []))
        return False  # global rules have no subject to compare; topic or text decides

    def _save(self, fields, body, today, update_id=None):
        # 1. firewall first: nothing below ever sees a raw secret
        payload, labels = firewall.redact_obj({"f": fields, "body": body}, self.project, keys="reject")
        fields, body = payload["f"], payload["body"]
        body = self._check_body(body)
        meta = self._normalize(fields, today)

        with self.locked():
            existing = self.list_rules()
            by_id = {r.id: r for r in existing}
            rid = update_id or fields.get("id")
            target = by_id.get(rid) if rid else None
            if update_id and target is None:
                raise StoreError("no active rule with id %s" % update_id)
            if rid is not None and not _ID.match(rid):
                raise StoreError("id must be lowercase letters, digits and dashes (max 64)")
            if target is None and not update_id:
                topic = meta.get("topic")
                nb = _norm_text(body)
                for r in existing:
                    if topic and r.meta.get("topic") == topic:
                        target = r
                        break
                    if _norm_text(r.body) == nb and r.meta.get("scope") == meta["scope"]:
                        target = r
                        break
            superseded = []
            if target is None and not update_id:
                clash = [r for r in existing if self._same_subject(r, meta)
                         and common.contradicts(r.body, r.meta.get("instead"), body, meta.get("instead"))]
                if clash:  # the new decision contradicts a rule about the same thing: replace it, never keep both
                    target = clash[0]
                    superseded = [r.id for r in clash]
            if target is not None:
                rid = target.id
            elif not rid:
                base = slugify(meta.get("topic") or body)
                rid, n = base, 2
                while rid in by_id:
                    rid = "%s-%d" % (base, n)
                    n += 1
            if target is None and len(existing) >= MAX_RULES:
                raise StoreError("already %d active rules: expire some before adding more" % MAX_RULES)

            ordered = {"id": rid}
            meta["id"] = rid
            for k in KEY_ORDER:
                if k in meta:
                    ordered[k] = meta[k]
            for k in REQUIRED:
                if k not in ordered:
                    raise StoreError("missing field: %s" % k)

            text = miniyaml.dumps_doc(ordered, body)
            new_path = self.path_for(rid, meta["scope"])
            if target is not None:
                try:
                    with open(target.path, "r", encoding="utf-8") as f:
                        if f.read() == text and target.path == new_path:
                            return Result("unchanged", Rule(ordered, body, new_path, self.loc_for(meta["scope"])), labels)
                except OSError:
                    pass
            atomic_write(new_path, text)
            if target is not None and target.path != new_path:
                try:
                    os.unlink(target.path)
                except OSError:
                    pass
            for other in superseded[1:]:  # more than one contradicted rule: the extras are archived
                try:
                    self.expire(other, "superseded by %s" % rid, today)
                except StoreError:
                    pass
            action = "updated" if target is not None else "added"
            return Result(action, Rule(ordered, body, new_path, self.loc_for(meta["scope"])), labels, superseded)

    def upsert(self, fields, body, today=None):
        """Add a rule, or replace the one it duplicates (same id, topic or text)."""
        return self._save(dict(fields), body, today or datetime.date.today())

    def update(self, rid, changes, body=None, today=None):
        """Change fields of an existing rule; unspecified fields are kept."""
        cur = self.get(rid)
        if cur is None:
            raise StoreError("no active rule with id %s" % rid)
        merged = dict(cur.meta)
        for k, v in changes.items():
            if v is not None:
                merged[k] = v
        if "scope" in changes and changes["scope"] and changes["scope"] != cur.meta.get("scope"):
            # moving scope: drop fields that belong to the old scope unless given again
            for k in ("paths", "keywords"):
                if k not in changes:
                    merged.pop(k, None)
        return self._save(merged, body if body is not None else cur.body,
                          today or datetime.date.today(), update_id=rid)

    def expire(self, rid, reason="", today=None):
        today = today or datetime.date.today()
        with self.locked():
            r = self.get(rid)
            if r is None:
                raise StoreError("no active rule with id %s" % rid)
            reason, _ = firewall.redact(re.sub(r"\s+", " ", reason or "").strip()[:200], self.project)
            meta = dict(r.meta)
            meta["archived_at"] = today.isoformat()
            meta["archived_reason"] = reason or "expired"
            dest, n = os.path.join(self.archive_dir, rid + ".md"), 2
            while os.path.exists(dest):
                dest = os.path.join(self.archive_dir, "%s-%d.md" % (rid, n))
                n += 1
            atomic_write(dest, miniyaml.dumps_doc(meta, r.body))
            os.unlink(r.path)
            return dest

    # -- runtime state
    @staticmethod
    def _default_state():
        return {"version": 1, "rules": {}, "session": {}, "pending_failures": {}, "claudemd": {}}

    def load_state(self):
        try:
            with open(self.state_path, "r", encoding="utf-8") as f:
                st = json.load(f)
            if not isinstance(st, dict):
                raise ValueError("not an object")
        except FileNotFoundError:
            return self._default_state()
        except (ValueError, OSError):
            try:
                os.replace(self.state_path, self.state_path + ".corrupt")
            except OSError:
                pass
            return self._default_state()
        for k, v in self._default_state().items():
            st.setdefault(k, v)
        return st

    def save_state(self, st):
        clean, _ = firewall.redact_obj(st, self.project, keys="redact")
        with self.locked():
            atomic_write(self.state_path, json.dumps(clean, indent=2, sort_keys=True) + "\n")
            self.ensure_gitignored()

    def update_state(self, fn):
        with self.locked():
            st = self.load_state()
            fn(st)
            self.save_state(st)
            return st

    def mutate_state(self, fn):
        """Run fn(state) under the lock; write only if it changed something. Returns fn's result."""
        with self.locked():
            st = self.load_state()
            before = json.dumps(st, sort_keys=True)
            out = fn(st)
            if json.dumps(st, sort_keys=True) != before:
                self.save_state(st)
            return out

    # -- .gitignore
    def ensure_gitignored(self):
        """Append the runtime-state entries to .gitignore, once, without touching anything else."""
        if find_repo_root(self.project) is None:
            return False
        gi = os.path.join(self.project, ".gitignore")
        try:
            with open(gi, "rb") as f:
                data = f.read()
        except FileNotFoundError:
            data = b""
        lines = {l.strip() for l in data.decode("utf-8", "replace").splitlines()}
        if lines & _IGNORE_COVERS:
            return False
        missing = [e for e in GITIGNORE_ENTRIES if e not in lines and "/" + e not in lines]
        if not missing:
            return False
        add = ""
        if data and not data.endswith(b"\n"):
            add += "\n"
        if data:
            add += "\n"
        add += "# never-say-it-twice: runtime state, not shared\n" + "\n".join(missing) + "\n"
        atomic_write(gi, data + add.encode("utf-8"))
        return True
