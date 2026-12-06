import datetime
import os
import unittest

import helpers
import expiry
import store
from helpers import TODAY, rule_fields


class Base(helpers.TmpProject):
    def setUp(self):
        super().setUp()
        self.s = store.Store(self.dir)

    def add(self, rid="r", body=None, **kw):
        return self.s.upsert(rule_fields(id=rid, **kw), body or ("rule text for " + rid), TODAY)

    def run_expiry(self, count=1, today=TODAY, env=None):
        st = self.s.load_state()
        st["session"]["count"] = count
        rep = expiry.run(self.s, st, today, env=env if env is not None else {})
        self.s.save_state(st)
        return rep, st

    def active(self):
        return sorted(r.id for r in self.s.list_rules())


class Conditions(Base):
    def test_tag(self):
        self.init_repo()
        self.add(expires_when="tag:v2.0")
        rep, _ = self.run_expiry()
        self.assertEqual((rep.archived, self.active()), ([], ["r"]))
        self.git("tag", "v2.0")
        rep, _ = self.run_expiry()
        self.assertEqual(self.active(), [])
        self.assertIn("tag v2.0 exists", rep.archived[0][1])
        a = self.s.list_archived()[0]
        self.assertEqual(a.meta["archived_at"], "2026-12-06")
        self.assertIn("tag:v2.0", a.meta["archived_reason"])

    def test_branch_merged_with_merge_commit(self):
        self.init_repo()
        self.add(expires_when="branch_merged:feature-x")
        self.git("checkout", "-q", "-b", "feature-x")
        self.write("a.txt", "x")
        self.commit_all("work")
        self.git("checkout", "-q", "main")
        self.assertEqual(self.run_expiry()[0].archived, [])  # exists, not merged
        self.git("merge", "-q", "--no-ff", "-m", "Merge branch 'feature-x'", "feature-x")
        rep, _ = self.run_expiry()
        self.assertEqual(self.active(), [])
        self.assertIn("merged", rep.archived[0][1])

    def test_branch_merged_and_deleted(self):
        self.init_repo()
        self.add(expires_when="branch_merged:gone-branch")
        self.git("checkout", "-q", "-b", "gone-branch")
        self.write("a.txt", "x")
        self.commit_all("work")
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "-m", "Merge branch 'gone-branch'", "gone-branch")
        self.git("branch", "-q", "-d", "gone-branch")
        self.run_expiry()
        self.assertEqual(self.active(), [])

    def test_checked_out_branch_is_not_merged_into_itself(self):
        self.init_repo()
        self.git("checkout", "-q", "-b", "wip")
        self.add(expires_when="branch_merged:wip")
        self.run_expiry()
        self.assertEqual(self.active(), ["r"])

    def test_new_branch_on_the_same_commit_as_head_is_not_merged(self):
        self.init_repo()
        self.add(expires_when="branch_merged:fresh")
        self.git("branch", "fresh")  # zero commits of its own, same commit as main
        self.run_expiry()
        self.assertEqual(self.active(), ["r"])
        self.git("checkout", "-q", "fresh")
        self.git("checkout", "-q", "main")
        self.run_expiry()
        self.assertEqual(self.active(), ["r"])

    def test_same_commit_but_a_merge_commit_names_it_is_merged(self):
        self.init_repo()
        self.add(expires_when="branch_merged:topic")
        self.git("checkout", "-q", "-b", "topic")
        self.write("a.txt", "x")
        self.commit_all("work")
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "-m", "Merge branch 'topic'", "topic")
        self.git("branch", "-f", "topic", "main")  # now topic == HEAD, and a merge commit names it
        self.run_expiry()
        self.assertEqual(self.active(), [])

    def test_branch_never_existed(self):
        self.init_repo()
        self.add(expires_when="branch_merged:nope")
        self.run_expiry()
        self.assertEqual(self.active(), ["r"])

    def test_git_conditions_without_a_repo_are_never_met(self):
        self.add("a", expires_when="tag:v1")
        self.add("b", expires_when="branch_merged:x")
        self.run_expiry()
        self.assertEqual(self.active(), ["a", "b"])

    def test_date(self):
        self.add(expires_when="date:2026-12-10")
        self.run_expiry(today=datetime.date(2026, 12, 9))
        self.assertEqual(self.active(), ["r"])
        self.run_expiry(today=datetime.date(2026, 12, 10))
        self.assertEqual(self.active(), [])

    def test_file_exists_and_absent(self):
        self.add("e", expires_when="file_exists:docs/done.md")
        self.add("a", expires_when="file_absent:legacy/old.py")
        self.write("legacy/old.py", "x")
        self.run_expiry()
        self.assertEqual(self.active(), ["a", "e"])
        self.write("docs/done.md", "x")
        os.unlink(os.path.join(self.dir, "legacy/old.py"))
        self.run_expiry()
        self.assertEqual(self.active(), [])

    def test_manual_never_expires(self):
        self.add(expires_when="manual")
        self.run_expiry(count=999, today=datetime.date(2099, 1, 1))
        self.assertEqual(self.active(), ["r"])


class Anchors(Base):
    def test_missing_npm_script_then_repaired(self):
        self.write("package.json", '{"scripts": {"db:reset": "x", "test": "y"}}')
        self.add(anchors=[{"file": "package.json", "script": "db:reset"}])
        rep, st = self.run_expiry()
        self.assertEqual(rep.stale, [])
        self.write("package.json", '{"scripts": {"test": "y"}}')
        rep, st = self.run_expiry()
        self.assertEqual(rep.stale[0][0], "r")
        self.assertIn("no longer defines `db:reset`", rep.stale[0][1][0])
        self.assertEqual(self.active(), ["r"])  # stale is a proposal, never an automatic archive
        self.assertIn("stale", st["rules"]["r"])
        self.write("package.json", '{"scripts": {"db:reset": "x"}}')
        rep, st = self.run_expiry()
        self.assertEqual(rep.stale, [])
        self.assertNotIn("stale", st["rules"]["r"])

    def test_makefile_and_pyproject(self):
        self.write("Makefile", "build:\n\techo\ndeploy:\n\techo\n")
        self.write("pyproject.toml", '[project.scripts]\nserve = "app:main"\n')
        self.add("m", anchors=[{"file": "Makefile", "script": "deploy"}])
        self.add("p", anchors=[{"file": "pyproject.toml", "script": "serve"}])
        self.assertEqual(self.run_expiry()[0].stale, [])
        self.write("Makefile", "build:\n\techo\n")
        self.write("pyproject.toml", '[project.scripts]\nother = "app:main"\n')
        stale = {rid for rid, _ in self.run_expiry()[0].stale}
        self.assertEqual(stale, {"m", "p"})

    def test_deleted_file_and_git_rename(self):
        self.init_repo()
        self.write("src/old_name.py", "print('hello world')\n" * 20)
        self.commit_all("add")
        self.add("gone", anchors=[{"file": "src/old_name.py"}])
        self.add("dir", anchors=[{"file": "src"}])
        self.assertEqual(self.run_expiry()[0].stale, [])
        self.git("mv", "src/old_name.py", "src/new_name.py")
        self.commit_all("rename")
        rep, _ = self.run_expiry()
        probs = dict(rep.stale)
        self.assertIn("moved to src/new_name.py", probs["gone"][0])
        self.assertNotIn("dir", probs)
        os.unlink(os.path.join(self.dir, "src/new_name.py"))
        rep, _ = self.run_expiry()
        self.assertIn("deleted or renamed", dict(rep.stale)["gone"][0])

    def test_unreadable_or_unknown_script_files_are_not_flagged(self):
        self.write("package.json", "{not json")
        self.write("run.sh", "echo deploy\n")
        self.add("a", anchors=[{"file": "package.json", "script": "x"}])
        self.add("b", anchors=[{"file": "run.sh", "script": "deploy"}])
        self.assertEqual(self.run_expiry()[0].stale, [])
        self.write("run.sh", "echo other\n")
        self.assertEqual([r for r, _ in self.run_expiry()[0].stale], ["b"])

    def test_path_scope_stale_only_after_the_creating_session(self):
        self.add(scope="path", paths=["web/**"])
        rep, st = self.run_expiry(count=1)  # first sight: not stale yet
        self.assertEqual(rep.stale, [])
        rep, st = self.run_expiry(count=2)
        self.assertIn("no file matches web/**", rep.stale[0][1][0])
        self.write("web/index.html", "x")
        self.assertEqual(self.run_expiry(count=3)[0].stale, [])


class Moves(Base):
    """Renames: staged (`git mv` not yet committed), committed, and whole folders."""

    def setUp(self):
        super().setUp()
        self.init_repo()
        self.write("src/api/users.py", "def f():\n    return 1\n" * 12)
        self.write("src/api/orders.py", "def g():\n    return 2\n" * 12)
        self.commit_all("add")

    def problems(self, count=2):
        rep, _ = self.run_expiry(count=count)
        return dict(rep.stale)

    def test_an_uncommitted_git_mv_still_names_the_new_home(self):
        self.add("f", anchors=[{"file": "src/api/users.py"}])
        self.run_expiry(count=1)
        self.git("mv", "src/api/users.py", "src/api/accounts.py")  # staged, not committed
        self.assertIn("moved to src/api/accounts.py", self.problems()["f"][0])

    def test_a_folder_rename_staged_or_committed_names_the_new_folder(self):
        self.add("d", anchors=[{"file": "src/api"}])
        self.run_expiry(count=1)
        self.git("mv", "src/api", "src/routes")
        self.assertIn("src/api no longer exists (moved to src/routes)", self.problems()["d"][0])
        self.commit_all("rename")
        self.assertIn("moved to src/routes", self.problems(count=3)["d"][0])

    def test_a_path_glob_whose_folder_moved_says_what_to_change_it_to(self):
        self.add("p", scope="path", paths=["src/api/**"])
        self.run_expiry(count=1)
        self.git("mv", "src/api", "src/routes")
        msg = self.problems()["p"][0]
        self.assertIn("no file matches src/api/**", msg)
        self.assertIn("update paths to src/routes/**", msg)

    def test_plain_mv_without_git_is_just_missing(self):
        self.add("f", anchors=[{"file": "src/api/users.py"}])
        os.rename(os.path.join(self.dir, "src/api/users.py"), os.path.join(self.dir, "src/api/accounts.py"))
        self.assertIn("deleted or renamed", self.problems(count=1)["f"][0])


class BodyText(Base):
    """A rule with no anchors still goes stale when the files and scripts its text names are gone."""

    def setUp(self):
        super().setUp()
        self.write("src/api/users.py", "x")
        self.write("package.json", '{"scripts": {"db:seed": "x", "test": "y"}}')
        self.write("Makefile", "deploy:\n\techo\n")

    def stale(self, count):
        return dict(self.run_expiry(count=count)[0].stale)

    def test_backticked_and_plain_paths_and_scripts(self):
        self.add("a", body="Users endpoints live in `src/api/users.py`.")
        self.add("b", body="All API code lives in src/api/ and is reviewed by Sam.")
        self.add("c", body="Seed with `npm run db:seed`, never reset.")
        self.add("d", body="Run npm run db:seed after every pull.")
        self.assertEqual(self.stale(1), {})  # nothing is missing yet
        os.unlink(os.path.join(self.dir, "src/api/users.py"))
        os.rmdir(os.path.join(self.dir, "src/api"))
        self.write("package.json", '{"scripts": {"test": "y"}}')
        got = self.stale(2)
        self.assertEqual(sorted(got), ["a", "b", "c", "d"])
        self.assertIn("src/api/users.py", got["a"][0])
        self.assertIn("src/api/", got["b"][0])
        self.assertIn("db:seed", got["c"][0])
        self.assertIn("db:seed", got["d"][0])

    def test_not_in_the_session_the_rule_was_created(self):
        self.add("a", body="Users endpoints live in `src/api/gone.py`.")
        self.assertEqual(self.stale(1), {})
        self.assertIn("a", self.stale(2))

    def test_a_folder_that_never_existed_is_not_stale(self):
        self.add("sql", body="Keep SQL in queries/ for DBA review.")  # to be created: first component absent
        self.add("fine", body="Seed with `npm run db:seed`; see src/api/ and `src/api/users.py`.")
        self.stale(1)
        self.assertEqual(self.stale(2), {})

    def test_make_targets_and_moved_files_in_text(self):
        self.init_repo()
        self.write("lib/helpers.py", "def f():\n    return 1\n" * 15)
        self.commit_all("a")
        self.add("m", body="Deploy with `make deploy`.")
        self.add("h", body="Shared code is in `lib/helpers.py`.")
        self.stale(1)
        self.git("mv", "lib/helpers.py", "lib/utils.py")
        self.write("Makefile", "release:\n\techo\n")
        got = self.stale(2)
        self.assertIn("deploy", got["m"][0])
        self.assertIn("was moved to `lib/utils.py`", got["h"][0])

    def test_anchors_take_precedence_and_do_not_double_report(self):
        self.add("a", body="Users live in `src/api/users.py`.", anchors=[{"file": "src/api/users.py"}])
        self.stale(1)
        os.unlink(os.path.join(self.dir, "src/api/users.py"))
        self.assertEqual(len(self.stale(2)["a"]), 1)


class PlannedLocations(Base):
    """Where new files should go is not stale just because nothing is there yet; what moved or vanished is."""

    def setUp(self):
        super().setUp()
        self.init_repo()
        self.write("src/app.py", "x")
        self.commit_all("add")

    def stale(self, count=2):
        return dict(self.run_expiry(count=count)[0].stale)

    def test_anchor_path_and_text_about_a_folder_git_never_saw_stay_quiet(self):
        self.add("anchor", anchors=[{"file": "src/billing"}])
        self.add("paths", scope="path", paths=["src/contracts/**"])
        self.add("text", body="Keep all validation schemas in src/schemas/ because codegen reads them.")
        self.add("ticks", body="Schemas go in `src/schemas/`.")
        self.stale(1)
        self.assertEqual(self.stale(2), {})
        self.assertEqual(self.stale(3), {})

    def test_the_same_things_are_flagged_once_the_folder_has_existed(self):
        self.add("anchor", anchors=[{"file": "src/billing"}])
        self.add("paths", scope="path", paths=["src/billing/**"])
        self.add("text", body="Billing code lives in src/billing/ and is frozen.")
        self.write("src/billing/pay.py", "x")
        self.commit_all("billing")
        self.stale(1)
        self.git("rm", "-rq", "src/billing")
        self.commit_all("gone")
        got = self.stale(2)
        self.assertEqual(sorted(got), ["anchor", "paths", "text"])

    def test_without_git_history_the_old_behaviour_is_kept(self):
        import shutil
        shutil.rmtree(os.path.join(self.dir, ".git"))
        self.add("anchor", anchors=[{"file": "src/billing"}])
        self.stale(1)
        self.assertIn("anchor", self.stale(2))


class Lockfiles(Base):
    """A rule that prescribes one package manager goes stale when the repo switches to another's lockfile."""

    def stale(self, count=2):
        return dict(self.run_expiry(count=count)[0].stale)

    def lock(self, *names):
        for n in names:
            self.write(n, "x")

    def test_switch_from_npm_to_pnpm_is_flagged_with_a_suggestion(self):
        self.add("pm", body="Install dependencies with npm install.")
        self.lock("package-lock.json")
        self.assertEqual(self.stale(1), {})
        os.unlink(os.path.join(self.dir, "package-lock.json"))
        self.lock("pnpm-lock.yaml")
        msg = self.stale(2)["pm"][0]
        self.assertIn("prescribes npm", msg)
        self.assertIn("pnpm-lock.yaml", msg)
        self.assertIn("update the rule to pnpm", msg)

    def test_other_directions_and_bun_lock_variants(self):
        self.add("a", body="Use pnpm instead of npm.", instead="pnpm install")
        self.add("b", body="Run yarn install after pulling.")
        self.lock("package-lock.json")
        self.assertEqual(sorted(self.stale(1)), [])
        got = self.stale(2)
        self.assertEqual(sorted(got), ["a", "b"])
        self.assertIn("prescribes pnpm", got["a"][0])
        os.unlink(os.path.join(self.dir, "package-lock.json"))
        self.lock("bun.lock")
        self.assertIn("bun.lock", self.stale(3)["b"][0])

    def test_quiet_when_there_is_nothing_to_compare_or_it_is_ambiguous(self):
        self.add("pm", body="Install dependencies with npm install.")
        self.assertEqual(self.stale(1), {})
        self.assertEqual(self.stale(2), {})  # no lockfile at all
        self.lock("pnpm-lock.yaml", "yarn.lock")
        self.assertEqual(self.stale(3), {})  # several lockfiles: ambiguous
        self.lock("package-lock.json")
        self.assertEqual(self.stale(4), {})  # the rule's own lockfile is present

    def test_a_rule_that_only_forbids_a_manager_prescribes_nothing(self):
        self.add("never", body="Never use npm here.")
        self.lock("pnpm-lock.yaml")
        self.stale(1)
        self.assertEqual(self.stale(2), {})

    def test_correct_rules_and_unrelated_rules_stay_quiet(self):
        self.add("ok", body="Use pnpm instead of npm.")
        self.add("other", body="Prefer small commits, see the pnpmish guide.")  # not the word pnpm
        self.lock("pnpm-lock.yaml")
        self.stale(1)
        self.assertEqual(self.stale(2), {})


class Retirement(Base):
    def test_unused_failure_rule_is_archived_after_15_sessions(self):
        self.add(source="failure", scope="command", match={"tool": "Bash", "pattern": "x"})
        self.run_expiry(count=1)
        rep, _ = self.run_expiry(count=15)
        self.assertEqual(self.active(), ["r"])  # 14 sessions idle
        rep, _ = self.run_expiry(count=16)
        self.assertEqual(self.active(), [])
        self.assertIn("unused", rep.archived[0][1])
        self.assertIn("unused", self.s.list_archived()[0].meta["archived_reason"])

    def test_env_overrides_threshold_and_zero_disables(self):
        self.add(source="failure", scope="task", keywords=["billing"])
        self.run_expiry(count=1)
        self.run_expiry(count=4, env={"NSIT_RETIRE_AFTER": "0"})
        self.assertEqual(self.active(), ["r"])
        self.run_expiry(count=4, env={"NSIT_RETIRE_AFTER": "3"})
        self.assertEqual(self.active(), [])

    def test_bad_env_falls_back_to_default(self):
        self.assertEqual(expiry.retire_after({"NSIT_RETIRE_AFTER": "soon"}), 15)
        self.assertEqual(expiry.retire_after({}), 15)

    def test_use_resets_the_clock(self):
        self.add(source="failure", scope="command", match={"tool": "Bash", "pattern": "x"})
        self.run_expiry(count=1)
        st = self.s.load_state()
        st["session"]["count"] = 10
        import common
        common.mark_used(st, "r")
        self.s.save_state(st)
        st = self.s.load_state()
        st["session"]["count"] = 20
        expiry.run(self.s, st, TODAY, env={})
        self.assertEqual(self.active(), ["r"])  # idle 10 < 15

    def test_a_persons_decision_is_never_retired_for_lack_of_use(self):
        self.add("cmd", scope="command", match={"tool": "Bash", "pattern": "x"})
        self.add("tsk", scope="task", keywords=["billing"])
        self.add("claude", scope="command", match={"tool": "Bash", "pattern": "y"}, source="claude")
        self.run_expiry(count=1)
        rep, _ = self.run_expiry(count=400)
        self.assertEqual(self.active(), ["claude", "cmd", "tsk"])
        self.assertEqual(rep.archived, [])

    def test_only_unobservable_kinds_are_exempt(self):
        self.add("g", scope="global")
        self.add("p", scope="path", paths=["a/**"])
        self.add("b", scope="command", enforce="block", match={"tool": "Bash", "pattern": "x"})
        self.write("a/x", "x")
        self.run_expiry(count=1)
        self.run_expiry(count=500)
        self.assertEqual(self.active(), ["b", "g", "p"])


if __name__ == "__main__":
    unittest.main()
