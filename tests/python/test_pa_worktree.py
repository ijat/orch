"""pa_worktree: a project agent's worktree and branch, made from the main checkout's branch and removed only by git's
non-forcing rules (temp repos only)."""
import os
import shutil
import unittest
from unittest import mock

import pa_testbase
from pa_testbase import PABase

from orchlib import merge, pa_worktree, paths
from orchlib.paths import OrchError

REMOVALS = (("worktree", "remove"), ("branch", "-d"))    # the two git calls that take something away


class WorktreeBase(PABase):
    def setUp(self):
        PABase.setUp(self)
        self.repo = self.make_repo()
        self.path = os.path.join(self.repo, ".claude", "worktrees", "pa-x")

    def state(self):
        """What a refusal must leave alone: the branch list, the worktree list and whether the path is there."""
        return (self.git(self.repo, "branch", "--list"), self.git(self.repo, "worktree", "list", "--porcelain"),
                os.path.lexists(self.path))

    def rec(self, made, **fields):
        rec = pa_testbase.record(1, repo_root=self.repo, task="x", worktree=made, cwd=made["path"], state="closed")
        rec.update(fields)
        return rec

    def write(self, path, text):
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)


class TestCreate(WorktreeBase):
    def test_create_makes_path_and_branch_from_the_current_branch(self):
        self.git(self.repo, "checkout", "-q", "-b", "dev")
        made = pa_worktree.create(self.repo, "x")
        self.assertEqual(made, {"path": self.path, "branch": "pa/x", "base": "dev"})
        self.assertTrue(os.path.isfile(os.path.join(self.path, "a.txt")))
        self.assertEqual(self.git(self.path, "symbolic-ref", "--short", "HEAD"), "pa/x")
        self.assertEqual(self.git(self.repo, "rev-parse", "pa/x"), self.git(self.repo, "rev-parse", "dev"))

    def test_existing_branch_without_record_is_refused(self):
        self.git(self.repo, "branch", "pa/x")
        before = self.state()
        with self.assertRaises(OrchError) as cm:
            pa_worktree.create(self.repo, "x")
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("no project agent owns it", str(cm.exception))
        self.assertEqual(self.state(), before)

    def test_existing_path_without_record_is_refused(self):
        os.makedirs(self.path)
        self.write(os.path.join(self.path, "keep"), "mine\n")
        before = self.state()
        with self.assertRaises(OrchError) as cm:
            pa_worktree.plan(self.repo, "x")
        self.assertEqual(cm.exception.code, 2)
        with self.assertRaises(OrchError):
            pa_worktree.create(self.repo, "x")
        self.assertEqual(self.state(), before)
        self.assertEqual(os.listdir(self.path), ["keep"])

    def test_existing_ones_owned_by_a_record_are_named_not_refused(self):
        made = pa_worktree.create(self.repo, "x")
        p = pa_worktree.plan(self.repo, "x", [self.rec(made)])
        self.assertEqual(p["owner"], pa_testbase.aid(1))
        with self.assertRaises(OrchError) as cm:   # create never reuses one
            pa_worktree.create(self.repo, "x", [self.rec(made)])
        self.assertEqual(cm.exception.code, 2)

    def test_detached_head_is_refused(self):
        self.git(self.repo, "checkout", "-q", "--detach")
        before = self.state()
        with self.assertRaises(OrchError) as cm:
            pa_worktree.create(self.repo, "x")
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("no branch checked out", str(cm.exception))
        self.assertEqual(self.state(), before)

    def test_bad_key_is_refused_before_git(self):
        with mock.patch.object(pa_worktree, "_git", side_effect=AssertionError("git ran")):
            for key in ("../x", "X", "", "a/b"):
                with self.assertRaises(OrchError) as cm:
                    pa_worktree.plan(self.repo, key)
                self.assertEqual(cm.exception.code, 2)

    def test_docs_link_runs_only_when_agent_docs_is_on(self):
        calls = []
        with mock.patch.object(pa_worktree, "_docs_link", side_effect=lambda wt: calls.append(wt) or (True, "")):
            pa_worktree.create(self.repo, "x")
            self.assertEqual(calls, [])
            self.ok("setting", "set", "agent_docs", "on")
            pa_worktree.create(self.repo, "y")
        self.assertEqual(calls, [os.path.join(self.repo, ".claude", "worktrees", "pa-y")])

    def test_docs_link_failure_is_a_warning(self):
        self.ok("setting", "set", "agent_docs", "on")
        with mock.patch.object(pa_worktree, "_docs_link", return_value=(False, "boom")), \
                mock.patch.object(pa_worktree, "warn_stderr") as warn:
            made = pa_worktree.create(self.repo, "x")
        self.assertTrue(os.path.isdir(made["path"]))
        warn.assert_called_once()
        self.assertIn("boom", warn.call_args[0][0])


class TestForget(WorktreeBase):
    def setUp(self):
        WorktreeBase.setUp(self)
        self.made = pa_worktree.create(self.repo, "x")

    def refused(self, rec, expect):
        before = self.state()
        reason = pa_worktree.check_forget(rec) or pa_worktree.remove(rec)
        self.assertIsNotNone(reason)
        self.assertIn(expect, reason)
        self.assertEqual(self.state(), before)
        self.assertTrue(os.path.isdir(self.path))
        self.assertIn("pa/x", self.git(self.repo, "branch", "--list", "pa/x"))

    def test_dirty_tracked_file_is_refused(self):
        self.write(os.path.join(self.path, "a.txt"), "changed\n")
        self.refused(self.rec(self.made), "modified or untracked")

    def test_untracked_file_is_refused(self):
        self.write(os.path.join(self.path, "new.txt"), "new\n")
        self.refused(self.rec(self.made), "modified or untracked")

    def test_unmerged_branch_is_refused(self):
        self.write(os.path.join(self.path, "b.txt"), "b\n")
        self.git(self.path, "add", "b.txt")
        self.git(self.path, "commit", "-q", "-m", "on pa/x")
        with mock.patch.object(pa_worktree, "_git", wraps=pa_worktree._git) as git:
            self.refused(self.rec(self.made), "not fully merged")
        self.assertFalse(any(c.args[1:3] in REMOVALS for c in git.call_args_list))

    def test_clean_merged_one_goes(self):
        rec = self.rec(self.made)
        self.assertIsNone(pa_worktree.check_forget(rec))
        self.assertIsNone(pa_worktree.remove(rec))
        self.assertFalse(os.path.lexists(self.path))
        self.assertEqual(self.git(self.repo, "branch", "--list", "pa/x"), "")
        self.assertEqual(self.git(self.repo, "branch", "--list", "main").strip("* "), "main")

    def test_merged_after_a_commit_goes(self):
        self.write(os.path.join(self.path, "b.txt"), "b\n")
        self.git(self.path, "add", "b.txt")
        self.git(self.path, "commit", "-q", "-m", "on pa/x")
        self.git(self.repo, "merge", "-q", "--no-ff", "--no-edit", "pa/x")
        rec = self.rec(self.made)
        self.assertIsNone(pa_worktree.check_forget(rec))
        self.assertIsNone(pa_worktree.remove(rec))
        self.assertEqual(self.git(self.repo, "branch", "--list", "pa/x"), "")

    def test_another_dir_is_refused_before_any_git_call(self):
        other = dict(self.made, path=os.path.join(self.tmp, "elsewhere"))
        for bad in (self.rec(other), self.rec(dict(self.made, branch="main")), self.rec(self.made, task="y")):
            with mock.patch.object(pa_worktree, "_git", side_effect=AssertionError("git ran")):
                self.assertIn("nothing removed", pa_worktree.check_forget(bad))
                self.assertIn("nothing removed", pa_worktree.remove(bad))
        self.assertTrue(os.path.isdir(self.path))

    def test_missing_path_skips_worktree_remove(self):
        rec = self.rec(self.made)
        with mock.patch.object(pa_worktree.os.path, "lexists", return_value=False), \
                mock.patch.object(pa_worktree, "_git", wraps=pa_worktree._git) as git:
            reason = pa_worktree.remove(rec)
        self.assertEqual([c.args[1:3] for c in git.call_args_list if c.args[1] != "show-ref"], [("branch", "-d")])
        self.assertIsNotNone(reason)   # git still has the worktree checked out on pa/x: refused verbatim, not forced
        self.assertTrue(os.path.isdir(self.path))

    def test_a_branch_and_worktree_removed_by_hand_leave_nothing_to_refuse(self):
        """F2: the user merged pa/x and removed the worktree and the branch by hand; forget must still go through."""
        self.git(self.repo, "worktree", "remove", self.path)
        self.git(self.repo, "branch", "-d", "pa/x")
        rec = self.rec(self.made)
        with mock.patch.object(pa_worktree, "_git", wraps=pa_worktree._git) as git:
            self.assertIsNone(pa_worktree.check_forget(rec))
            self.assertIsNone(pa_worktree.remove(rec))
        self.assertEqual({c.args[1:3] for c in git.call_args_list}, {("show-ref", "--verify"), ("worktree", "list")})

    def test_a_missing_branch_with_the_worktree_still_there(self):
        """Only the branch is gone (the worktree is detached): the worktree still goes by git's non-forcing rule."""
        self.git(self.path, "checkout", "-q", "--detach")
        self.git(self.repo, "branch", "-d", "pa/x")
        rec = self.rec(self.made)
        self.assertIsNone(pa_worktree.check_forget(rec))
        self.assertIsNone(pa_worktree.remove(rec))
        self.assertFalse(os.path.lexists(self.path))

    def test_no_forcing_argument_is_ever_passed(self):
        rec = self.rec(self.made)
        with mock.patch.object(pa_worktree, "_git", wraps=pa_worktree._git) as git:
            pa_worktree.check_forget(rec)
            pa_worktree.remove(rec)
        for c in git.call_args_list:
            for a in c.args[1:]:
                self.assertNotIn(a, ("-D", "--force", "-f", "prune", "reset", "checkout", "clean"))

    # -- forget never leaves a commit on no ref (F16) -----------------------------------------------------------

    def detached_commit(self):
        """An agent's `git checkout --detach` and a commit there: pa/x stays at main's tip, so it is merged."""
        self.git(self.path, "checkout", "-q", "--detach")
        self.write(os.path.join(self.path, "d.txt"), "d\n")
        self.git(self.path, "add", "d.txt")
        self.git(self.path, "commit", "-q", "-m", "detached")
        return self.git(self.path, "rev-parse", "HEAD")

    def kept(self, sha):
        """forget refuses, naming the commit, and runs nothing that takes anything away."""
        with mock.patch.object(pa_worktree, "_git", wraps=pa_worktree._git) as git:
            reason = pa_worktree.check_forget(self.rec(self.made))
        self.assertIn("no branch, tag or other ref holds that commit", reason or "")
        self.assertIn(sha[:12], reason)
        self.assertFalse(any(c.args[1:3] in REMOVALS for c in git.call_args_list))

    def test_a_detached_commit_on_no_ref_is_refused_while_the_branch_is_merged(self):
        sha = self.detached_commit()
        self.kept(sha)
        self.assertEqual(self.git(self.path, "rev-parse", "HEAD"), sha)
        self.assertIn("pa/x", self.git(self.repo, "branch", "--list", "pa/x"))

    def test_a_detached_commit_on_no_ref_is_refused_when_the_branch_is_gone(self):
        sha = self.detached_commit()
        self.git(self.repo, "branch", "-d", "pa/x")    # git allows it: pa/x itself is merged
        self.kept(sha)
        self.assertEqual(self.git(self.path, "rev-parse", "HEAD"), sha)

    def test_a_detached_commit_another_ref_holds_goes(self):
        sha = self.detached_commit()
        self.git(self.repo, "tag", "keep", sha)
        rec = self.rec(self.made)
        self.assertIsNone(pa_worktree.check_forget(rec))
        self.assertIsNone(pa_worktree.remove(rec))
        self.assertFalse(os.path.lexists(self.path))
        self.assertEqual(self.git(self.repo, "rev-parse", "keep^{commit}"), sha)

    def test_a_worktree_folder_deleted_by_hand_still_keeps_its_detached_commit(self):
        """git still lists it (prunable): its HEAD is all that holds the commit until git prunes it."""
        sha = self.detached_commit()
        shutil.rmtree(self.path)
        self.kept(sha)
        self.assertIn(sha, self.git(self.repo, "worktree", "list", "--porcelain"))

    def test_a_folder_git_lists_no_worktree_at_is_refused(self):
        self.git(self.repo, "worktree", "remove", self.path)
        os.makedirs(self.path)
        self.assertIn("git lists no worktree at", pa_worktree.check_forget(self.rec(self.made)) or "")
        self.assertTrue(os.path.isdir(self.path))

    def test_a_branch_merged_only_into_a_detached_main_head_is_refused(self):
        """git branch -d would delete pa/x (merged into HEAD), and then no ref would hold its commit."""
        self.write(os.path.join(self.path, "b.txt"), "b\n")
        self.git(self.path, "add", "b.txt")
        self.git(self.path, "commit", "-q", "-m", "on pa/x")
        tip = self.git(self.repo, "rev-parse", "pa/x")
        self.git(self.repo, "checkout", "-q", "--detach")
        self.git(self.repo, "merge", "-q", "--no-ff", "--no-edit", "pa/x")
        self.git(self.repo, "merge-base", "--is-ancestor", "pa/x", "HEAD")    # merged by git's own rule
        self.refused(self.rec(self.made), "merged only into the main checkout's detached HEAD")
        self.assertEqual(self.git(self.repo, "rev-parse", "pa/x"), tip)


class TestPlace(WorktreeBase):
    """S1: a repo can carry `.claude` or `.claude/worktrees` as a committed link; no checkout goes where it points, and
    nothing is removed through one."""

    def setUp(self):
        WorktreeBase.setUp(self)
        self.target = os.path.join(self.tmp, "elsewhere")
        os.makedirs(self.target)

    def nothing_made(self):
        self.assertEqual(os.listdir(self.target), [])
        self.assertEqual(self.git(self.repo, "branch", "--list", "pa/*"), "")
        self.assertNotIn("pa-x", self.git(self.repo, "worktree", "list", "--porcelain"))

    def refused(self, why):
        with mock.patch.object(pa_worktree, "_git", side_effect=AssertionError("git ran")):
            with self.assertRaises(OrchError) as cm:
                pa_worktree.plan(self.repo, "x")
        self.assertEqual(cm.exception.code, 2)
        self.assertIn(why, str(cm.exception))
        with self.assertRaises(OrchError) as cm:
            pa_worktree.create(self.repo, "x")
        self.assertEqual(cm.exception.code, 2)
        self.nothing_made()

    def test_a_linked_claude_or_worktrees_folder_is_refused_and_its_target_stays_empty(self):
        claude = os.path.join(self.repo, ".claude")
        for link in (claude, os.path.join(claude, "worktrees")):
            with self.subTest(link=link):
                os.makedirs(os.path.dirname(link), exist_ok=True)
                paths.link_dir(self.target, link)
                self.refused("is a link or junction")
                paths.remove_link(link)

    def test_a_file_in_the_way_is_refused(self):
        claude = os.path.join(self.repo, ".claude")
        self.write(claude, "x\n")
        self.refused(".claude is not a folder")
        os.unlink(claude)
        os.makedirs(claude)
        self.write(os.path.join(claude, "worktrees"), "x\n")
        self.refused("worktrees is not a folder")

    def test_a_holder_that_is_really_elsewhere_is_refused(self):
        holder = os.path.join(self.repo, ".claude", "worktrees")
        os.makedirs(holder)
        real = os.path.realpath
        with mock.patch.object(pa_worktree.os.path, "realpath", side_effect=lambda p: self.target if p == holder
                               else real(p)):
            self.refused("is really")

    def test_forget_goes_through_no_link_on_the_way(self):
        made = pa_worktree.create(self.repo, "x")
        claude = os.path.join(self.repo, ".claude")
        moved = os.path.join(self.tmp, "claude-moved")
        os.rename(claude, moved)
        paths.link_dir(moved, claude)
        rec = self.rec(made)
        with mock.patch.object(pa_worktree, "_git", side_effect=AssertionError("git ran")):
            self.assertIn("is a link or junction", pa_worktree.check_forget(rec))
            self.assertIn("is a link or junction", pa_worktree.remove(rec))
            self.assertIn("is a link or junction", pa_worktree.place_problem(rec))
        self.assertTrue(os.path.isfile(os.path.join(moved, "worktrees", "pa-x", "a.txt")))
        self.assertIn("pa/x", self.git(self.repo, "branch", "--list", "pa/x"))

    def test_a_worktree_path_that_links_to_another_checkout_is_never_removed(self):
        """`git worktree remove <link>` follows the link and removes the checkout it points at."""
        other = os.path.join(self.tmp, "other")
        self.git(self.repo, "worktree", "add", "-q", other, "-b", "pa/y", "main")
        path = os.path.join(self.repo, ".claude", "worktrees", "pa-y")
        os.makedirs(os.path.dirname(path))
        paths.link_dir(other, path)
        rec = self.rec({"path": path, "branch": "pa/y", "base": "main"}, task="y")
        with mock.patch.object(pa_worktree, "_git", side_effect=AssertionError("git ran")):
            self.assertIn("is a link or junction", pa_worktree.check_forget(rec))
            self.assertIn("is a link or junction", pa_worktree.remove(rec))
        self.assertTrue(os.path.isfile(os.path.join(other, "a.txt")))

    def test_a_record_whose_folder_is_not_its_worktree_is_not_reopened(self):
        made = pa_worktree.create(self.repo, "x")
        self.assertIsNone(pa_worktree.place_problem(self.rec(made)))
        self.assertIn("is not its worktree", pa_worktree.place_problem(self.rec(made, cwd=self.target)))
        self.assertIsNone(pa_worktree.place_problem(self.rec(made, worktree=None)))    # adopted: nothing to check


class TestLeftovers(WorktreeBase):
    """What Git for Windows leaves of a removed worktree (here: git answers "done" and removes nothing)."""

    def setUp(self):
        WorktreeBase.setUp(self)
        self.target = os.path.join(self.tmp, "target")
        os.makedirs(self.target)
        self.write(os.path.join(self.target, "keep.md"), "keep\n")
        os.makedirs(os.path.join(self.path, "docs"))
        paths.link_dir(self.target, os.path.join(self.path, ".agent"))
        paths.link_dir(self.target, os.path.join(self.path, "docs", "notes"))
        self.made = {"path": self.path, "branch": "pa/x", "base": "main"}

    def removed(self):
        with mock.patch.object(pa_worktree, "_git", return_value=merge.Res(0, "", "")), \
                mock.patch.object(pa_worktree, "warn_stderr") as warn:
            self.assertIsNone(pa_worktree.remove(self.rec(self.made)))
        self.assertEqual(os.listdir(self.target), ["keep.md"])    # a link is removed, never followed
        return warn

    def test_links_and_the_folders_left_empty_go(self):
        self.removed().assert_not_called()
        self.assertFalse(os.path.lexists(self.path))

    def test_a_file_stays_with_its_folders_and_is_said(self):
        self.write(os.path.join(self.path, "docs", "mine.txt"), "mine\n")
        warn = self.removed()
        self.assertEqual(os.listdir(self.path), ["docs"])
        self.assertEqual(os.listdir(os.path.join(self.path, "docs")), ["mine.txt"])
        warn.assert_called_once()

    def test_a_folder_that_is_itself_a_link_is_not_entered(self):
        other = os.path.join(self.tmp, "other")
        os.makedirs(os.path.join(other, "empty"))
        pa_worktree._sweep_links(self.path)
        paths.link_dir(other, self.path)
        pa_worktree._sweep_links(self.path)
        self.assertTrue(os.path.isdir(os.path.join(other, "empty")))
        self.assertTrue(paths.is_link(self.path))


class TestDocsLinkEndToEnd(WorktreeBase):
    def test_create_links_claude_md_and_forget_still_removes(self):
        store = os.path.join(self.tmp, "store")
        entry = os.path.join(store, os.path.basename(self.repo))
        os.makedirs(os.path.join(entry, "docs", "notes"))    # a directory entry: a junction on Windows
        self.write(os.path.join(entry, "docs", "notes", "n.md"), "note\n")
        self.write(os.path.join(entry, "CLAUDE.md"), "rules\n")
        self.write(os.path.join(entry, ".links"), "CLAUDE.md\ndocs/notes\n")
        os.environ["AGENTDOCS_STORE"] = store
        self.ok("setting", "set", "agent_docs", "on")
        made = pa_worktree.create(self.repo, "x")
        link = os.path.join(made["path"], "CLAUDE.md")
        self.assertTrue(os.path.islink(link))
        self.assertEqual(os.path.realpath(link), os.path.realpath(os.path.join(entry, "CLAUDE.md")))
        self.assertEqual(self.git(made["path"], "status", "--porcelain"), "")
        self.assertTrue(os.path.isfile(os.path.join(made["path"], "docs", "notes", "n.md")))
        rec = self.rec(made)
        self.assertIsNone(pa_worktree.check_forget(rec))
        self.assertIsNone(pa_worktree.remove(rec))
        self.assertFalse(os.path.lexists(made["path"]))
        self.assertEqual(self.git(self.repo, "branch", "--list", "pa/x"), "")
        self.assertTrue(os.path.isfile(os.path.join(entry, "CLAUDE.md")))
        self.assertTrue(os.path.isfile(os.path.join(entry, "docs", "notes", "n.md")))


if __name__ == "__main__":
    unittest.main()
