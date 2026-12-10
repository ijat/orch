"""Repo identity (D19): tasks/<repo>/repo.json, the collision rule and backfill. Neutral fixtures only."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
BIN = os.path.join(os.path.dirname(os.path.dirname(HERE)), "plugin", "bin")
sys.path.insert(0, BIN)

from orchlib import paths  # noqa: E402

GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.invalid"}


def git(repo, *args, **env):
    e = dict(os.environ)
    e.update(GIT_ENV)
    e.update(env)
    out = subprocess.run(["git", "-C", repo] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=e,
                         check=True, encoding="utf-8", errors="replace")
    return out.stdout.strip()


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="orch-ident-"))
        self.tasks = os.path.join(self.tmp, "tasks")
        os.makedirs(self.tasks)
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def make_repo(self, parent, name, commit=True, message="first"):
        path = os.path.join(self.tmp, parent, name)
        os.makedirs(path)
        git(path, "init", "-q")
        if commit:
            self.commit(path, message)
        return path

    def commit(self, path, message, **env):
        git(path, "commit", "-q", "--allow-empty", "-m", message, **env)

    def recorded(self, name):
        with open(os.path.join(self.tasks, name, "repo.json"), encoding="utf-8") as fh:
            return json.load(fh)["root_commit"]


class RepoIdentity(Fixture):
    def test_same_name_same_root_same_folder(self):
        repo = self.make_repo("a", "proj")
        self.assertEqual(paths.repo_folder(repo, self.tasks), "proj")
        self.assertEqual(self.recorded("proj"), git(repo, "rev-list", "--max-parents=0", "HEAD"))
        self.commit(repo, "second")  # HEAD moves, the root doesn't
        self.assertEqual(paths.repo_folder(repo, self.tasks), "proj")
        clone = os.path.join(self.tmp, "b", "proj")
        os.makedirs(os.path.dirname(clone))
        git(self.tmp, "clone", "-q", repo, clone)
        self.assertEqual(paths.repo_folder(clone, self.tasks), "proj")
        self.assertEqual(sorted(os.listdir(self.tasks)), ["proj"])

    def test_same_name_different_root_gets_suffix(self):
        first = self.make_repo("a", "proj", message="one")
        second = self.make_repo("b", "proj", message="two")
        self.assertEqual(paths.repo_folder(first, self.tasks), "proj")
        folder = paths.repo_folder(second, self.tasks)
        root2 = git(second, "rev-list", "--max-parents=0", "HEAD")
        self.assertEqual(folder, "proj-" + root2[:4])
        self.assertEqual(self.recorded(folder), root2)
        self.assertEqual(paths.repo_folder(second, self.tasks), folder)  # stable on a second call
        self.assertEqual(paths.repo_folder(first, self.tasks), "proj")  # the existing folder is never renamed

    def test_a_repo_named_lessons_does_not_take_the_global_lessons_folder(self):
        """`<root>/lessons/` holds the global lesson files and has no repo.json: a repo of that name gets a suffix."""
        os.makedirs(os.path.join(self.tasks, "lessons"))
        repo = self.make_repo("a", "lessons")
        root = git(repo, "rev-list", "--max-parents=0", "HEAD")
        folder = paths.repo_folder(repo, self.tasks)
        self.assertEqual(folder, "lessons-" + root[:4])
        self.assertEqual(self.recorded(folder), root)
        self.assertEqual(os.listdir(os.path.join(self.tasks, "lessons")), [])          # nothing written there
        self.assertEqual(paths.repo_folder(repo, self.tasks), folder)                    # stable
        # no global folder yet: the name is still reserved
        shutil.rmtree(os.path.join(self.tasks, "lessons"))
        self.assertEqual(paths.repo_folder(repo, self.tasks), folder)
        self.assertFalse(os.path.exists(os.path.join(self.tasks, "lessons")))
        # a repo given the name by `orch init`
        other = self.make_repo("b", "proj", message="other")
        self.assertEqual(paths.repo_folder(other, self.tasks, name="lessons"), "lessons-" + git(other, "rev-list", "--max-parents=0", "HEAD")[:4])
        # no commit yet: refused, nothing written
        fresh = self.make_repo("c", "lessons", commit=False)
        with self.assertRaises(paths.OrchError):
            paths.repo_folder(fresh, self.tasks)

    def test_a_repo_named_lessons_in_another_case_does_not_take_the_global_lessons_folder(self):
        """On a case-insensitive filesystem (macOS APFS) `<root>/Lessons` is `<root>/lessons` (F11)."""
        os.makedirs(os.path.join(self.tasks, "lessons"))
        for i, name in enumerate(("Lessons", "LESSONS", "lEsSoNs")):
            repo = self.make_repo("case%d" % i, name, message="m%d" % i)
            root = git(repo, "rev-list", "--max-parents=0", "HEAD")
            folder = paths.repo_folder(repo, self.tasks)
            self.assertEqual(folder, name + "-" + root[:4])
            self.assertEqual(self.recorded(folder), root)
            self.assertEqual(os.listdir(os.path.join(self.tasks, "lessons")), [])      # nothing written there
            self.assertEqual(paths.repo_folder(repo, self.tasks), folder)                # stable
        other = self.make_repo("named", "proj", message="other")
        root = git(other, "rev-list", "--max-parents=0", "HEAD")
        self.assertEqual(paths.repo_folder(other, self.tasks, name="LESSONS"), "LESSONS-" + root[:4])
        fresh = self.make_repo("fresh", "Lessons", commit=False)
        with self.assertRaises(paths.OrchError):
            paths.repo_folder(fresh, self.tasks)
        self.assertEqual(os.listdir(os.path.join(self.tasks, "lessons")), [])

    def test_no_commits_then_first_commit(self):
        repo = self.make_repo("a", "proj", commit=False)
        self.assertEqual(paths.repo_folder(repo, self.tasks), "proj")
        self.assertFalse(os.path.exists(os.path.join(self.tasks, "proj", "repo.json")))
        self.assertEqual(os.listdir(self.tasks), [])
        self.commit(repo, "first")
        self.assertEqual(paths.repo_folder(repo, self.tasks), "proj")
        self.assertEqual(self.recorded("proj"), git(repo, "rev-parse", "HEAD"))

    def test_oldest_of_several_roots(self):
        repo = self.make_repo("a", "proj", message="newer")
        branch = git(repo, "symbolic-ref", "--short", "HEAD")
        git(repo, "checkout", "-q", "--orphan", "other")
        self.commit(repo, "older", GIT_COMMITTER_DATE="2001-01-01T00:00:00Z", GIT_AUTHOR_DATE="2001-01-01T00:00:00Z")
        old_root = git(repo, "rev-parse", "HEAD")
        git(repo, "checkout", "-q", "-f", branch)
        git(repo, "merge", "-q", "--allow-unrelated-histories", "-m", "join", "other")
        self.assertEqual(len(git(repo, "rev-list", "--max-parents=0", "HEAD").split()), 2)
        self.assertEqual(paths.root_commit(repo), old_root)

    def merge_older_unrelated_history(self, repo):
        """Merge an unrelated branch whose root commit is older than the repo's own; returns that older root."""
        branch = git(repo, "symbolic-ref", "--short", "HEAD")
        git(repo, "checkout", "-q", "--orphan", "vendored")
        self.commit(repo, "vendored", GIT_COMMITTER_DATE="2001-01-01T00:00:00Z", GIT_AUTHOR_DATE="2001-01-01T00:00:00Z")
        old_root = git(repo, "rev-parse", "HEAD")
        git(repo, "checkout", "-q", "-f", branch)
        git(repo, "merge", "-q", "--allow-unrelated-histories", "-m", "import", "vendored")
        return old_root

    def test_merging_an_older_unrelated_history_keeps_the_folder(self):
        repo = self.make_repo("a", "proj")
        own_root = paths.root_commit(repo)
        self.assertEqual(paths.repo_folder(repo, self.tasks), "proj")
        old_root = self.merge_older_unrelated_history(repo)
        self.assertEqual(paths.root_commit(repo), old_root)  # the oldest root changed
        self.assertEqual(paths.root_commits(repo), [old_root, own_root])
        self.assertEqual(paths.repo_folder(repo, self.tasks), "proj")  # but the recorded one is still one of them
        self.assertEqual(sorted(os.listdir(self.tasks)), ["proj"])
        self.assertEqual(self.recorded("proj"), own_root)  # nothing re-recorded

    def test_a_suffixed_repo_keeps_its_folder_after_merging_an_older_history(self):
        # F5: the suffix was taken from the repo's own root; the merge makes another root the oldest
        self.make_repo("a", "proj", message="one")
        paths.repo_folder(os.path.join(self.tmp, "a", "proj"), self.tasks)
        repo = self.make_repo("b", "proj", message="two")
        own_root = paths.root_commit(repo)
        folder = paths.repo_folder(repo, self.tasks)
        self.assertEqual(folder, "proj-" + own_root[:4])
        old_root = self.merge_older_unrelated_history(repo)
        if old_root[:4] == own_root[:4]:
            self.skipTest("the two roots share a 4-hex prefix")
        self.assertEqual(paths.root_commit(repo), old_root)
        self.assertEqual(paths.repo_folder(repo, self.tasks), folder)
        self.assertEqual(sorted(os.listdir(self.tasks)), sorted(["proj", folder]))
        self.assertEqual(self.recorded(folder), own_root)

    def test_a_suffixed_folder_named_by_no_current_root_is_still_found(self):
        # any existing name-<4 hex> folder whose repo.json records one of the roots is the repo's
        self.make_repo("a", "proj", message="one")
        paths.repo_folder(os.path.join(self.tmp, "a", "proj"), self.tasks)
        repo = self.make_repo("b", "proj", message="two")
        own_root = paths.root_commit(repo)
        odd = "proj-" + ("0000" if not own_root.startswith("0000") else "1111")
        paths.write_repo_json(os.path.join(self.tasks, odd), own_root)
        self.assertEqual(paths.repo_folder(repo, self.tasks), odd)
        self.assertEqual(sorted(os.listdir(self.tasks)), sorted(["proj", odd]))

    def test_a_repo_with_merged_history_records_its_oldest_root_when_new(self):
        repo = self.make_repo("a", "proj")
        old_root = self.merge_older_unrelated_history(repo)
        self.assertEqual(paths.repo_folder(repo, self.tasks), "proj")
        self.assertEqual(self.recorded("proj"), old_root)

    def test_a_repo_with_merged_history_matches_the_folder_of_the_history_it_merged(self):
        # D19 accepts this: membership widens the match to a repo that contains another repo's whole history
        vendored = self.make_repo("a", "lib", message="lib root")
        self.assertEqual(paths.repo_folder(vendored, self.tasks), "lib")
        host = self.make_repo("b", "lib", message="host root")
        git(host, "fetch", "-q", vendored, "HEAD:refs/heads/lib")
        git(host, "merge", "-q", "--allow-unrelated-histories", "-m", "import", "lib")
        self.assertEqual(paths.repo_folder(host, self.tasks), "lib")

    def test_two_matching_folders_prefer_the_one_holding_this_repos_task(self):
        # F6: b (in lib-<b root[:4]>) merges a's history; both folders now record one of b's roots
        a = self.make_repo("a", "lib", message="lib root")
        self.assertEqual(paths.repo_folder(a, self.tasks), "lib")
        b = self.make_repo("b", "lib", message="host root")
        b_folder = paths.repo_folder(b, self.tasks)
        self.assertEqual(b_folder, "lib-" + paths.root_commit(b)[:4])
        self.write_status(b_folder, "t1", b)
        git(b, "fetch", "-q", a, "HEAD:refs/heads/lib")
        git(b, "merge", "-q", "--allow-unrelated-histories", "-m", "import", "lib")
        self.assertEqual(paths.repo_folder(b, self.tasks), b_folder)
        self.assertEqual(paths.repo_folder(a, self.tasks), "lib")
        self.assertEqual(sorted(os.listdir(self.tasks)), sorted(["lib", b_folder]))

    def test_unreadable_repo_json_in_an_unrelated_listed_folder_is_skipped(self):
        # F7: the skip applies to extra listed name-<4 hex> folders only; derived candidates still raise
        repo = self.make_repo("a", "proj")
        root = paths.root_commit(repo)
        other = "proj-" + ("0000" if not root.startswith("0000") else "1111")
        os.makedirs(os.path.join(self.tasks, other))
        with open(os.path.join(self.tasks, other, "repo.json"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("{not json")
        self.assertEqual(paths.repo_folder(repo, self.tasks), "proj")  # no raise, new folder created
        self.assertEqual(self.recorded("proj"), root)
        self.assertEqual(paths.repo_folder(repo, self.tasks), "proj")
        # a clean case beside it: the repo's own suffixed folder is found past the broken one
        own = "proj-" + root[:4]
        paths.write_repo_json(os.path.join(self.tasks, own), root)
        os.remove(os.path.join(self.tasks, "proj", "repo.json"))
        paths.write_repo_json(os.path.join(self.tasks, "proj"), "f" * 40)
        self.assertEqual(paths.repo_folder(repo, self.tasks), own)

    def test_repo_json_bad_raises(self):
        repo = self.make_repo("a", "proj")
        os.makedirs(os.path.join(self.tasks, "proj"))
        with open(os.path.join(self.tasks, "proj", "repo.json"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("{not json")
        with self.assertRaises(paths.OrchError):
            paths.repo_folder(repo, self.tasks)

    def test_default_tasks_dir_is_orch_root(self):
        repo = self.make_repo("a", "proj")
        old = os.environ.get("ORCH_DIR")
        os.environ["ORCH_DIR"] = self.tasks
        try:
            self.assertEqual(paths.repo_folder(repo), "proj")
        finally:
            if old is None:
                del os.environ["ORCH_DIR"]
            else:
                os.environ["ORCH_DIR"] = old
        self.assertTrue(os.path.exists(os.path.join(self.tasks, "proj", "repo.json")))

    def write_status(self, folder, slug, repo_line):
        d = os.path.join(self.tasks, folder, slug)
        os.makedirs(d)
        with open(os.path.join(d, "status.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("# Status\n\n- repo: %s\n- base_branch: main\n" % repo_line)

    def test_backfill_writes_found_skips_rest_and_dot_entries(self):
        repo = self.make_repo("a", "proj")
        gone = os.path.join(self.tmp, "gone")
        self.write_status("proj", "t1", gone)  # missing path: skipped, the next task is used
        self.write_status("proj", "t2", repo + " (main checkout)")
        self.write_status("orphan", "t1", gone)  # no path on disk: skipped
        self.write_status("already", "t1", repo)
        paths.write_repo_json(os.path.join(self.tasks, "already"), "f" * 40)
        # dot entries and files: never repo folders, even when they look like one
        self.write_status(".migrate-backup-1", "t1", repo)
        with open(os.path.join(self.tasks, ".DS_Store"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("x")
        with open(os.path.join(self.tasks, "ACTIVE.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("x")
        os.makedirs(os.path.join(self.tasks, "norepo", ".hidden"))
        root = git(repo, "rev-list", "--max-parents=0", "HEAD")
        self.assertEqual(paths.backfill(self.tasks), {"proj": root})
        self.assertEqual(self.recorded("proj"), root)
        self.assertEqual(self.recorded("already"), "f" * 40)  # existing files are kept
        for skipped in ("orphan", "norepo", ".migrate-backup-1"):
            self.assertFalse(os.path.exists(os.path.join(self.tasks, skipped, "repo.json")), skipped)
        self.assertEqual(sorted(n for n in os.listdir(self.tasks) if n.startswith(".")), [".DS_Store", ".migrate-backup-1"])
        self.assertEqual(paths.backfill(self.tasks), {})  # idempotent
        self.assertEqual(paths.backfill(os.path.join(self.tmp, "nowhere")), {})


class InitUsesIdentity(Fixture):
    """`orch init` resolves the tasks folder through repo_folder."""

    def init(self, name, slug, repo):
        env = dict(os.environ, ORCH_DIR=self.tasks, ORCH_NO_INDEX="1")
        env.pop("CLAUDE_CODE_SESSION_ID", None)     # `orch init` marks a fresh start for a session: ORCH_DIR gets only the tasks
        return subprocess.run([sys.executable, os.path.join(BIN, "orch"), "init", name, slug, "--repo-path", repo,
                               "--base", "main", "--request", "x"], env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, encoding="utf-8", errors="replace")

    def test_fresh_name_keeps_name_and_records_root(self):
        repo = self.make_repo("a", "proj")
        res = self.init("proj", "one", repo)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(os.path.isdir(os.path.join(self.tasks, "proj", "one")))
        self.assertEqual(self.recorded("proj"), git(repo, "rev-list", "--max-parents=0", "HEAD"))
        self.assertNotIn("repo folder:", res.stdout)
        self.assertEqual(self.init("proj", "two", repo).returncode, 0)  # the same repo again: same folder
        self.assertEqual(sorted(os.listdir(self.tasks)), ["proj"])

    def test_clashing_name_gets_suffix_and_says_so(self):
        first = self.make_repo("a", "proj", message="one")
        second = self.make_repo("b", "proj", message="two")
        self.assertEqual(self.init("proj", "one", first).returncode, 0)
        res = self.init("proj", "two", second)
        self.assertEqual(res.returncode, 0, res.stderr)
        folder = "proj-" + git(second, "rev-list", "--max-parents=0", "HEAD")[:4]
        self.assertIn("repo folder: %s" % folder, res.stdout)
        self.assertTrue(os.path.isdir(os.path.join(self.tasks, folder, "two")))
        self.assertFalse(os.path.exists(os.path.join(self.tasks, "proj", "two")))

    def test_name_argument_is_respected_and_missing_repo_is_fine(self):
        repo = self.make_repo("a", "proj")
        self.assertEqual(self.init("custom", "one", repo).returncode, 0)
        self.assertTrue(os.path.isdir(os.path.join(self.tasks, "custom", "one")))
        self.assertEqual(self.init("nowhere", "one", os.path.join(self.tmp, "gone")).returncode, 0)
        self.assertFalse(os.path.exists(os.path.join(self.tasks, "nowhere", "repo.json")))


if __name__ == "__main__":
    unittest.main()
