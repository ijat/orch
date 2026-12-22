"""orch rename: what the preview finds, what it refuses, which text it would change, and what --apply does. Invented
names only; every root (orch data, Claude's folder, home) is in a temp folder."""
import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "plugin", "bin"))

from orchlib import cli, lessons, prune, rename  # noqa: E402

SCRUB = ("ORCH_DIR", "AGENTDOCS_STORE", "ORCH_USAGE_STATE", "CLAUDE_CODE_SESSION_ID", "XDG_CONFIG_HOME")
CALLER = "00000000-0000-4000-8000-000000000001"
OTHER = "00000000-0000-4000-8000-000000000002"
STATUS = """# Status

- task_state: %(state)s
- repo: %(repo)s
- worktree: %(worktree)s
- task_dir: %(task_dir)s
- driver_session: %(driver)s

| role | state | updated (utc) | last completed step | notes |
|---|---|---|---|---|
| orchestrator | in_progress | 2026-01-01T00:00Z | | |
| implementer | %(row)s | 2026-01-01T00:00Z | | |
"""


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def git(repo, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@example.com", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull,
               GIT_AUTHOR_DATE="2026-01-01T00:00:00Z", GIT_COMMITTER_DATE="2026-01-01T00:00:00Z")
    return subprocess.run(["git", "-C", repo] + list(args), check=True, env=env, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, encoding="utf-8").stdout.strip()


def tree_hash(root):
    """Names, link targets, contents and write times of everything under `root`."""
    digest = hashlib.sha256()
    for folder, dirs, files in os.walk(root):
        dirs.sort()
        for name in sorted(dirs + files):
            path = os.path.join(folder, name)
            digest.update(path.encode("utf-8", "surrogateescape"))
            if os.path.islink(path):
                digest.update(os.readlink(path).encode("utf-8", "surrogateescape"))
            elif os.path.isfile(path):
                with open(path, "rb") as fh:
                    digest.update(fh.read())
                digest.update(str(os.stat(path).st_mtime_ns).encode("ascii"))
    return digest.hexdigest()


@unittest.skipIf(os.name == "nt", "orch rename refuses on Windows")
class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="orch-rename-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, "home")
        self.data = os.path.join(self.tmp, "data")
        self.claude = os.path.join(self.home, ".claude")
        self.tasks = os.path.join(self.data, "tasks")
        self.projects = os.path.join(self.home, "Projects")
        for d in (self.tasks, self.projects, os.path.join(self.claude, "projects"),
                  os.path.join(self.claude, "sessions")):
            os.makedirs(d)
        env = {k: v for k, v in os.environ.items() if k not in SCRUB and not k.startswith("GIT_")}
        env.update(HOME=self.home, ORCH_DATA=self.data, ORCH_CLAUDE_HOME=self.claude, ORCH_USAGE_HOME=self.claude,
                   CLAUDE_CODE_SESSION_ID=CALLER, GIT_CONFIG_GLOBAL=os.devnull)
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    # -- making things ----------------------------------------------------------------------------

    def repo(self, *parts, message="first"):
        path = os.path.join(self.projects, *parts)
        os.makedirs(path)
        git(path, "init", "-q", "--template=", "-b", "main")
        git(path, "commit", "-q", "--allow-empty", "-m", message)
        return path

    def root_of(self, repo):
        return git(repo, "rev-list", "--max-parents=0", "HEAD")

    def folder(self, name, root):
        path = os.path.join(self.tasks, name)
        os.makedirs(path, exist_ok=True)
        write(os.path.join(path, "repo.json"), json.dumps({"root_commit": root}) + "\n")
        return path

    def task(self, folder, slug, repo, state="done", worktree="none", row="done", driver="", notes=None):
        path = os.path.join(self.tasks, folder, slug)
        write(os.path.join(path, "status.md"), STATUS % {
            "state": state, "repo": repo, "worktree": worktree, "task_dir": path, "driver": driver, "row": row})
        if notes is not None:
            write(os.path.join(path, "notes.md"), notes)
        return path

    def project(self, name="shop", slug="login", **kw):
        repo = self.repo(name)
        self.folder(name, self.root_of(repo))
        self.task(name, slug, repo, **kw)
        return repo

    def session(self, pid, sid, cwd, name="other"):
        write(os.path.join(self.claude, "sessions", "%d.json" % pid),
              json.dumps({"pid": pid, "sessionId": sid, "cwd": cwd, "name": name}))

    def chat(self, project_path, cwd=None):
        folder = os.path.join(self.claude, "projects", rename.encode(project_path))
        write(os.path.join(folder, "%s.jsonl" % OTHER), json.dumps({"cwd": cwd or project_path}) + "\n")
        return folder

    def dead_pid(self):
        proc = subprocess.Popen([sys.executable, "-c", "pass"])
        proc.wait()
        return proc.pid

    # -- looking ----------------------------------------------------------------------------------

    def survey(self, old, new, **kw):
        return rename.survey(old, new, **kw)

    def refused(self, old, new, *words, **kw):
        s = self.survey(old, new, **kw)
        text = "\n".join(s.refusals)
        self.assertTrue(s.refusals, "not refused")
        for word in words:
            self.assertIn(word, text)
        return s

    def new_text(self, old, new, path):
        """The bytes a rename would write for one file, as text."""
        s = self.survey(old, new)
        rules = rename.build_rules(s)
        with open(path, "rb") as fh:
            data = fh.read()
        return rename.rewrite(s, rename.Replacer(rules), rename.journal_repo(s), path, data).decode("utf-8")

    def changed(self, s):
        return [os.path.relpath(p, self.tmp) for paths in s.files.values() for p in paths]

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["rename"] + list(argv))
        return code, out.getvalue(), err.getvalue()


class Preview(Base):
    def test_names_moves_files_and_changes_nothing(self):
        shop = self.project(notes="see %s/src\n" % "~/Projects/shop")
        git(shop, "worktree", "add", "-q", os.path.join(shop, ".claude", "worktrees", "w1"))
        outside = os.path.join(self.tmp, "w2")
        git(shop, "worktree", "add", "-q", outside)
        self.chat(shop)
        os.makedirs(os.path.join(self.claude, "notes"))
        os.symlink(os.path.join(shop, "docs"), os.path.join(self.claude, "shopdocs"))
        write(os.path.join(self.claude, "settings.json"), json.dumps({"dir": shop}))
        write(os.path.join(self.data, "cache", "usage", "checkin-shop__login.json"), "{}")
        before = tree_hash(self.tmp)
        code, out, _ = self.run_cli(shop, "store", "--lines")
        self.assertEqual(before, tree_hash(self.tmp))
        self.assertEqual(code, 0, out)
        for word in ("Folder: ~/Projects/shop -> ~/Projects/store", "Git worktrees repaired (2)",
                     "Task folder: shop -> store", "Claude chat folder:", "Link re-pointed:",
                     "Reminder pacing files renamed: 1", "task files", "To do it: orch rename",
                     "Change the old path yourself in: ~/.claude/settings.json"):
            self.assertIn(word, out)
        self.assertIn(os.path.join(self.tmp, "w2"), out)
        self.assertNotIn(".orch.lock", os.listdir(os.path.join(self.tasks, "shop")))

    def test_old_as_tilde_relative_and_with_a_slash(self):
        shop = self.project()
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.projects)
        for arg in ("~/Projects/shop", "shop", shop + "/", "./shop/"):
            s = self.survey(arg, "store")
            self.assertEqual((s.old, s.new, s.refusals), (shop, os.path.join(self.projects, "store"), []), arg)

    def test_new_as_a_path_to_another_parent_keeps_the_task_folder(self):
        shop = self.project()
        other = os.path.join(self.tmp, "other")
        os.makedirs(other)
        s = self.survey(shop, os.path.join(other, "shop"))
        self.assertEqual(s.refusals, [])
        self.assertEqual([(m.old_name, m.new_name) for m in s.tasks], [("shop", "shop")])
        self.assertIn(os.path.relpath(os.path.join(self.tasks, "shop", "login", "status.md"), self.tmp),
                      self.changed(s))

    def test_nothing_left_after_the_records_say_the_new_name(self):
        shop = self.project()
        store = os.path.join(self.projects, "store")
        os.rename(shop, store)
        os.rename(os.path.join(self.tasks, "shop"), os.path.join(self.tasks, "store"))
        write(os.path.join(self.tasks, "store", "login", "status.md"), STATUS % {
            "state": "done", "repo": store, "worktree": "none", "task_dir": os.path.join(self.tasks, "store", "login"),
            "driver": "", "row": "done"})
        write(os.path.join(self.data, "backups", "rename-1", "rename.json"),
              json.dumps({"v": 1, "old": shop, "new": store, "moves": [], "links": [],
                          "finished": "2026-01-01T00:00Z"}))
        code, out, _ = self.run_cli(shop, "store")
        self.assertEqual(code, 0, out)
        self.assertIn("Nothing left to do.", out)
        self.assertNotIn("--apply", out)

    def test_apply_is_refused_from_a_development_copy_without_scratch_roots(self):
        shop = self.project()
        del os.environ["ORCH_CLAUDE_HOME"]
        code, _, err = self.run_cli(shop, "store", "--apply")
        self.assertEqual(code, 1)
        self.assertIn("development copy", err)


class Refusals(Base):
    def test_same_nested_and_case(self):
        shop = self.project()
        self.refused(shop, "shop", "are the same")
        self.refused(shop, os.path.join(shop, "inner"), "inside the other")
        self.refused(shop, "Shop", "Only the case")

    def test_new_exists_or_has_no_parent(self):
        shop = self.project()
        os.makedirs(os.path.join(self.projects, "store"))
        self.refused(shop, "store", "already exists")
        self.refused(shop, os.path.join(self.tmp, "nowhere", "store"), "does not exist")

    def test_other_disk(self):
        shop = self.project()
        other = os.path.join(self.tmp, "disk2")
        os.makedirs(other)
        with mock.patch.object(rename, "device", lambda p: 2 if p == other else 1):
            self.refused(shop, os.path.join(other, "store"), "another disk")

    def test_missing_old_and_a_file(self):
        self.refused(os.path.join(self.projects, "shop"), "store", "no folder")
        write(os.path.join(self.projects, "shop"), "x")
        self.refused(os.path.join(self.projects, "shop"), "store", "is a file")

    def test_old_is_a_linked_worktree(self):
        shop = self.project()
        tree = os.path.join(self.projects, "shopwt")
        git(shop, "worktree", "add", "-q", tree)
        self.refused(tree, "store", "is a linked worktree")

    def test_old_holds_a_worktree_of_an_outside_repo(self):
        box = os.path.join(self.projects, "box")
        os.makedirs(box)
        outer = self.repo("outer")
        git(outer, "worktree", "add", "-q", os.path.join(box, "wt"))
        self.refused(box, "crate", "worktree of a repository outside")

    def test_home_and_the_roots_of_orch_and_claude(self):
        self.refused(self.home, os.path.join(self.tmp, "house"), "is your home folder")
        self.refused(self.data, os.path.join(self.tmp, "data2"), "holds orch's data")
        os.environ["ORCH_CLAUDE_HOME"] = os.path.join(self.projects, "box", "claude")
        os.makedirs(os.environ["ORCH_CLAUDE_HOME"])
        self.refused(os.path.join(self.projects, "box"), "crate", "holds Claude's folder")

    def test_a_folder_inside_orchs_data_or_claudes_chats(self):
        shop = self.project()
        folder = self.chat(shop)
        write(os.path.join(self.data, "docs", "shop", ".home"), shop + "\n")
        os.makedirs(os.path.join(self.data, "other"))
        for old, new, where in (
                (os.path.join(self.tasks, "shop"), "store", "orch's tasks"),
                (os.path.join(self.tasks, "shop", "login"), "logout", "orch's tasks"),
                (os.path.join(self.data, "docs", "shop"), "store", "docs store"),
                (os.path.join(self.data, "other"), "store", "orch's data"),
                (folder, "store", "chat folders"),
                (shop, os.path.join(self.tasks, "store"), "orch's tasks"),
                (shop, os.path.join(self.claude, "projects", "store"), "chat folders")):
            with self.subTest(old=old, new=new):
                self.refused(old, new, where, "name the project folder itself")
        own = self.repo("..", ".claude", "helper", message="helper")        # a real project in Claude's folder
        self.assertEqual(self.survey(own, "store").refusals, [])

    def test_reserved_name(self):
        shop = self.project()
        self.refused(shop, "lessons", "reserved")

    def test_index_lock_in_the_repo_and_in_a_worktree(self):
        shop = self.project()
        tree = os.path.join(shop, "wt")
        git(shop, "worktree", "add", "-q", tree)
        write(os.path.join(shop, ".git", "worktrees", "wt", "index.lock"), "")
        self.refused(shop, "store", "index.lock")

    def test_a_working_role_refuses_even_for_the_caller_and_with_keep_sessions(self):
        shop = self.project(state="implementing", row="in_progress", driver=CALLER)
        self.session(os.getpid(), CALLER, shop)
        self.refused(shop, "store", "working on shop/login", keep_sessions=True)

    def test_a_working_row_with_a_dead_driver_is_only_mentioned(self):
        shop = self.project(state="implementing", row="waiting", driver=OTHER)
        self.session(self.dead_pid(), OTHER, shop)
        s = self.survey(shop, "store")
        self.assertEqual(s.refusals, [])
        self.assertIn("session is gone", "\n".join(s.notes))

    def test_another_live_session_is_named_and_keep_sessions_lifts_it(self):
        shop = self.project()
        self.session(os.getpid(), OTHER, shop, name="review")
        s = self.refused(shop, "store", "Another Claude session", "review", "--keep-sessions")
        self.assertEqual([t[:2] for t in s.keep_links], [(shop, os.path.join(self.projects, "store"))])
        self.assertEqual(self.survey(shop, "store", keep_sessions=True).refusals, [])

    def test_the_calling_session_keeps_links_at_the_folder_and_its_chats(self):
        shop = self.project()
        folder = self.chat(shop)
        self.session(os.getpid(), CALLER, shop)
        s = self.survey(shop, "store")
        self.assertEqual(s.refusals, [])
        self.assertEqual([t[0] for t in s.keep_links], [shop, folder])

    def test_unreadable_registry(self):
        shop = self.project()
        write(os.path.join(self.claude, "sessions", "1.json"), "not json")
        self.refused(shop, "store", "cannot be read")
        self.assertEqual(self.survey(shop, "store", keep_sessions=True).refusals, [])

    def test_task_folder_clash(self):
        shop = self.project()
        commit = self.root_of(shop)
        self.folder("store", commit)
        self.task("store", "login", shop)
        self.refused(shop, "store", "both hold: login")

    def test_docs_entry_with_the_new_name(self):
        shop = self.project()
        os.makedirs(os.path.join(self.data, "docs", "store"))
        self.refused(shop, "store", "docs store already has")

    def test_windows(self):
        with mock.patch.object(rename, "ON_WINDOWS", True):
            self.refused(os.path.join(self.projects, "shop"), "store", "Windows")

    def test_by_hand_needs_the_same_project(self):
        store = self.repo("store", message="something else")
        self.refused(os.path.join(self.projects, "shop"), "store", "nothing shows it is the project")
        self.assertEqual(os.listdir(self.tasks), [])
        self.folder("shop", self.root_of(store))
        s = self.survey(os.path.join(self.projects, "shop"), "store")
        self.assertEqual((s.refusals, s.by_hand), ([], True))

    def test_by_hand_accepts_the_agent_link_and_an_earlier_record(self):
        store = self.repo("store")
        old = os.path.join(self.projects, "shop")
        os.symlink(os.path.join(self.data, "docs", "shop"), os.path.join(store, ".agent"))
        self.assertEqual(self.survey(old, "store").refusals, [])
        os.unlink(os.path.join(store, ".agent"))
        write(os.path.join(self.data, "backups", "rename-1", "rename.json"),
              json.dumps({"v": 1, "old": old, "new": store, "moves": [], "links": []}))
        self.assertEqual(self.survey(old, "store").refusals, [])

    def test_a_link_at_new_is_accepted_only_when_recorded(self):
        store = self.project("store")
        old = os.path.join(self.projects, "shop")
        os.symlink(store, old)
        self.refused(store, "shop", "no orch rename recorded")
        write(os.path.join(self.data, "backups", "rename-1", "rename.json"), json.dumps({
            "v": 1, "old": old, "new": store, "moves": [],
            "links": [{"path": old, "target": store, "serves": old, "sessions": []}]}))
        s = self.survey(store, "shop")
        self.assertEqual((s.refusals, s.undo), ([], True))

    def test_every_refusal_is_printed(self):
        shop = self.project()
        os.makedirs(os.path.join(self.projects, "store"))
        write(os.path.join(shop, ".git", "index.lock"), "")
        code, out, _ = self.run_cli(shop, "store")
        self.assertEqual(code, 2)
        self.assertIn("already exists", out)
        self.assertIn("index.lock", out)
        self.assertNotIn("--apply", out)


class Spelling(Base):
    """The disk finds a folder also under another case or accent encoding; the text of the records does not."""

    def setUp(self):
        super().setUp()
        if not os.path.exists(self.projects.replace("Projects", "projects")):
            self.skipTest("this disk tells upper and lower case apart")
        self.store = os.path.join(self.projects, "store")

    def test_a_wrong_case_name_or_parent_does_what_the_right_one_does(self):
        for old, new in (("Projects/Shop", "store"), ("projects/shop", "store"), ("PROJECTS/SHOP", "projects/store")):
            with self.subTest(old=old, new=new):
                self.doCleanups()
                self.setUp()
                shop = self.project(notes="see ~/Projects/shop/src\n")
                chat = self.chat(shop)
                new = os.path.join(self.home, new) if "/" in new else new
                code, out, _ = self.run_cli(os.path.join(self.home, old), new, "--apply")
                self.assertEqual(code, 0, out)
                self.assertIn("Tasks: 1 in store", out)
                self.assertIn("- repo: %s\n" % self.store, read(os.path.join(self.tasks, "store", "login", "status.md")))
                self.assertEqual(read(os.path.join(self.tasks, "store", "login", "notes.md")), "see ~/Projects/store/src\n")
                self.assertFalse(os.path.lexists(chat))
                self.assertIn("store", os.listdir(self.projects))
                self.assertIn("Nothing left to do.", self.run_cli(shop, "store")[1])
                self.assertEqual(self.run_cli(os.path.join(self.projects, "Store"), "shop", "--apply")[0], 0)
                self.assertEqual(os.listdir(self.projects), ["shop"])

    def test_a_working_role_and_a_live_session_refuse_in_every_spelling(self):
        shop = self.project(state="implementing", row="in_progress", driver=OTHER)
        self.session(os.getpid(), OTHER, shop)
        for old in (shop, os.path.join(self.projects, "Shop"), os.path.join(self.home, "projects", "SHOP")):
            self.refused(old, "store", "working on shop/login", "Another Claude session")
        # the record and the registry in other letters than the disk
        self.task("shop", "login", os.path.join(self.projects, "Shop"), state="implementing", row="in_progress",
                  driver=OTHER)
        self.session(os.getpid(), OTHER, os.path.join(self.projects, "SHOP", "src"))
        self.refused(shop, "store", "working on shop/login", "Another Claude session")

    def test_only_the_case_stays_refused(self):
        shop = self.project()
        self.refused(shop, "Shop", "Only the case")
        self.refused(os.path.join(self.projects, "SHOP"), "Shop", "Only the case")
        self.refused(os.path.join(self.home, "projects", "shop"), shop, "the same")

    def test_the_case_changed_by_hand_goes_on_through_a_third_name(self):
        shop, big = self.project(), os.path.join(self.projects, "Shop")
        os.rename(shop, big)
        self.refused(shop, "Shop", "already called Shop", "third name")
        self.refused(big, "store", "records spell this folder ~/Projects/shop")
        third = os.path.join(self.projects, "third")
        os.rename(big, third)
        for old, new in ((shop, "third"), (third, "Shop")):
            code, out, _ = self.run_cli(old, new, "--apply")
            self.assertEqual(code, 0, out)
        self.assertEqual([n for n in os.listdir(self.tasks) if n != "ACTIVE.md"], ["Shop"])

    def test_by_hand_the_recorded_spelling_counts(self):
        shop = self.project()
        os.rename(shop, self.store)
        self.refused(os.path.join(self.projects, "Shop"), "store", "spell the old folder ~/Projects/shop;")
        os.symlink(self.store, os.path.join(self.projects, "Shop"))
        self.refused(os.path.join(self.projects, "Shop"), "store", "spell the old folder ~/Projects/shop;")
        self.assertEqual(self.survey(shop, "store").refusals, [])

    def test_a_stopped_run_is_not_called_finished_in_another_spelling(self):
        shop = self.repo("shop")
        steps = [rename.STEPS[0], ("stop", mock.Mock(side_effect=Stop))]
        with mock.patch.object(rename, "STEPS", steps), self.assertRaises(Stop):
            self.run_cli(shop, "store", "--apply")
        self.refused(os.path.join(self.projects, "Shop"), "store", "use that spelling")
        self.assertEqual(self.run_cli(shop, "Store", "--apply")[0], 0)
        self.assertEqual(os.listdir(self.projects), ["store"])

    def test_a_task_folder_that_differs_only_in_case(self):
        shop = self.repo("Shop")
        self.folder("shop", self.root_of(shop))
        self.task("shop", "login", shop)
        self.refused(shop, "store", "task folder is called shop")

    def test_an_accent_typed_in_its_other_encoding(self):
        self.project("caf\u00e9")
        if not os.path.exists(os.path.join(self.projects, "cafe\u0301")):
            self.skipTest("this disk tells the encodings apart")
        s = self.survey(os.path.join(self.projects, "cafe\u0301"), "store")
        self.assertEqual((s.old_name, s.refusals, len(s.tasks)), ("caf\u00e9", [], 1))
        self.refused(os.path.join(self.projects, "caf\u00e9"), "cafe\u0301", "Only the case or the accent")

    def test_a_worktree_git_recorded_in_other_letters(self):
        shop = self.project()
        git(shop, "worktree", "add", "-q", os.path.join(self.home, "projects", "SHOP", "wt"))
        code, out, _ = self.run_cli(shop, "store", "--apply")
        self.assertEqual(code, 0, out)
        self.assertIn("Worktrees: 1 of 1 work", out)

    def test_a_link_is_not_followed_and_a_link_beside_it_not_taken(self):
        shop = self.project()
        os.symlink(shop, os.path.join(self.projects, "a-link"))
        self.assertEqual(self.survey(os.path.join(self.projects, "SHOP"), "store").old, shop)
        self.refused(os.path.join(self.projects, "A-link"), "store", "is a link to")


class Folders(Base):
    def test_namesake_elsewhere_is_left(self):
        shop = self.project()
        other = self.repo("elsewhere", "shop", message="other")
        commit = self.root_of(other)
        name = "shop-" + commit[:4]
        self.folder(name, commit)
        self.task(name, "pay", other)
        s = self.survey(shop, "store")
        self.assertEqual([m.old_name for m in s.tasks], ["shop"])

    def test_a_clone_that_shares_the_task_folder_refuses_with_its_path(self):
        shop = self.project()
        clone = os.path.join(self.projects, "old", "shop")
        git(self.projects, "clone", "-q", shop, clone)
        self.refused(clone, "store", "another clone", "~/Projects/shop,")
        self.assertEqual(self.survey(shop, "store").refusals, [])       # all tasks are its own
        self.task("shop", "pay", clone)
        self.refused(shop, "store", "another clone", "~/Projects/old/shop,")
        wt = os.path.join(self.tmp, "wt")
        git(clone, "worktree", "add", "-q", wt)
        self.task("shop", "pay", wt)                                    # recorded by its worktree
        self.refused(shop, "store", "another clone", "~/Projects/old/shop,")
        os.makedirs(os.path.join(self.tmp, "else"))                     # the task folder keeps its name: no harm
        self.assertEqual(self.survey(shop, os.path.join(self.tmp, "else", "shop")).refusals, [])

    def test_a_merge_into_another_clones_task_folder_refuses(self):
        shop = self.project()
        clone = os.path.join(self.projects, "old", "store")
        git(self.projects, "clone", "-q", shop, clone)
        self.folder("store", self.root_of(shop))
        self.task("store", "pay", clone)
        self.refused(shop, "store", "Task folder store", "~/Projects/old/store,")

    def test_other_recorded_paths_do_not_refuse(self):
        shop = self.project()
        self.task("shop", "gone", os.path.join(self.tmp, "gone", "shop"))
        self.task("shop", "cart", self.repo("cart", message="cart"))
        self.task("shop", "namesake", self.repo("else", "shop", message="other"))
        fork = os.path.join(self.projects, "fork")
        git(self.projects, "clone", "-q", shop, fork)
        self.task("shop", "fork", fork)
        tree = os.path.join(self.tmp, "trees", "shop")
        git(shop, "worktree", "add", "-q", tree)
        self.task("shop", "tree", tree)
        self.assertEqual(self.survey(shop, "store").refusals, [])

    def test_a_docs_entry_of_another_clone_refuses(self):
        shop = self.repo("shop")
        clone = os.path.join(self.projects, "old", "shop")
        git(self.projects, "clone", "-q", shop, clone)
        write(os.path.join(self.data, "docs", "shop", ".home"), shop + "\n")
        for repo in (shop, clone):
            os.symlink(os.path.join(self.data, "docs", "shop"), os.path.join(repo, ".agent"))
        self.refused(clone, "store", "Docs entry shop belongs to another checkout, ~/Projects/shop.")
        self.assertEqual(self.survey(shop, "store").refusals, [])

    def test_a_chat_folder_two_projects_share_stays(self):
        self.project()
        flat, deep = self.repo("a-b"), self.repo("a", "b", message="deep")
        folder = self.chat(flat)
        write(os.path.join(folder, CALLER + ".jsonl"), json.dumps({"cwd": deep}) + "\n")
        for repo in (flat, deep):
            s = self.survey(repo, "store")
            self.assertEqual((s.refusals, s.chats, [c[0] for c in s.left_chats]), ([], [], [folder]))

    def test_a_task_folder_under_another_name_is_said(self):
        shop = self.project()
        os.rename(os.path.join(self.tasks, "shop"), os.path.join(self.tasks, "till"))
        self.assertIn("till holds tasks", "\n".join(self.survey(shop, "store").notes))
        clone = os.path.join(self.projects, "fork")                     # it never had tasks; those are shop's
        git(self.projects, "clone", "-q", shop, clone)
        self.assertEqual(self.survey(clone, "store").notes, [])

    def test_three_folders_with_one_path_keep_their_endings(self):
        shop = self.project()
        for commit in ("a" * 40, "b" * 40):
            self.folder("shop-" + commit[:4], commit)
            self.task("shop-" + commit[:4], "old", shop)
        s = self.survey(shop, "store")
        self.assertEqual(sorted((m.old_name, m.new_name) for m in s.tasks),
                         [("shop", "store"), ("shop-aaaa", "store-aaaa"), ("shop-bbbb", "store-bbbb")])

    def test_taken_new_name_gets_the_root_ending(self):
        shop = self.project()
        commit = self.root_of(shop)
        self.folder("store", "c" * 40)
        s = self.survey(shop, "store")
        self.assertEqual(s.refusals, [])
        self.assertEqual([(m.old_name, m.new_name) for m in s.tasks], [("shop", "store-" + commit[:4])])

    def test_the_same_project_at_the_new_name_is_merged(self):
        shop = self.project()
        self.folder("store", self.root_of(shop))
        self.task("store", "pay", shop)
        s = self.survey(shop, "store")
        self.assertEqual(s.refusals, [])
        self.assertTrue(s.merged)

    def test_a_name_that_ends_like_a_suffix_and_a_name_with_a_space(self):
        repo = self.repo("shop-beef")
        self.folder("shop-beef", self.root_of(repo))
        self.task("shop-beef", "login", repo)
        self.folder("shop-beef-0e2f", "d" * 40)
        self.task("shop-beef-0e2f", "old", repo)
        plain = self.repo("shop", message="plain")      # must not own shop-beef
        self.folder("shop", self.root_of(plain))
        self.assertEqual([m.old_name for m in self.survey(plain, "store").tasks], ["shop"])
        s = self.survey(repo, "my store")
        self.assertEqual(sorted((m.old_name, m.new_name) for m in s.tasks),
                         [("shop-beef", "my store"), ("shop-beef-0e2f", "my store-0e2f")])
        text = os.path.join(self.tasks, "shop", "x.md")
        write(text, "shop-beef/login and map/shop-beef-0e2f/old/F1 and shop-beef/old\n")
        self.assertEqual(self.new_text(repo, "my store", text),
                         "my store/login and map/my store-0e2f/old/F1 and my store/old\n")

    def test_a_folder_of_several_projects(self):
        box = os.path.join(self.projects, "box")
        os.makedirs(box)
        for name in ("shop", "cart"):
            repo = self.repo("box", name)
            self.folder(name, self.root_of(repo))
            self.task(name, "login", repo)
        inside = os.path.join(box, "shop")
        self.chat(inside)
        s = self.survey(box, "crate")
        self.assertEqual((s.refusals, s.tasks), ([], []))
        self.assertEqual(len(s.files["tasks"]), 2)
        self.assertEqual([os.path.basename(c[1]) for c in s.chats],
                         [rename.encode(os.path.join(self.projects, "crate", "shop"))])

    def test_a_project_inside_another_keeps_its_name(self):
        shop = self.project()
        inner = os.path.join(shop, "sub", "cart")
        os.makedirs(inner)
        git(inner, "init", "-q", "--template=", "-b", "main")
        git(inner, "commit", "-q", "--allow-empty", "-m", "inner")
        self.folder("cart", self.root_of(inner))
        task = self.task("cart", "login", inner)
        s = self.survey(shop, "store")
        self.assertEqual([m.old_name for m in s.tasks], ["shop"])
        self.assertIn("- repo: %s/sub/cart\n" % os.path.join(self.projects, "store"),
                      self.new_text(shop, "store", os.path.join(task, "status.md")))


class Texts(Base):
    def setUp(self):
        Base.setUp(self)
        self.shop = self.project()
        self.store = os.path.join(self.projects, "store")
        os.symlink(self.tasks, os.path.join(self.claude, "orchestrations"))

    def change(self, text, name="x.md", new="store"):
        path = os.path.join(self.tasks, "shop", "login", name)
        write(path, text)
        return self.new_text(self.shop, new, path)

    def test_paths_change_in_every_spelling_and_siblings_stay(self):
        os.makedirs(os.path.join(self.projects, "shop old"))
        old = ("%(p)s/shop/a %(p)s/shop. ~/Projects/shop, %(p)s/shop-web %(p)s/shop.old %(p)s/shop old/a "
               "~/Projects/shop old/a %(p)s/shopper\n" % {"p": self.projects})
        new = ("%(p)s/store/a %(p)s/store. ~/Projects/store, %(p)s/shop-web %(p)s/shop.old %(p)s/shop old/a "
               "~/Projects/shop old/a %(p)s/shopper\n" % {"p": self.projects})
        self.assertEqual(self.change(old), new)

    def test_the_tasks_folder_under_its_old_name(self):
        home = "~/.claude/orchestrations/shop/login"
        absolute = os.path.join(self.claude, "orchestrations", "shop", "login")
        text = "- task_dir: %s\nsee %s/plan.md and %s.\n" % (absolute, home, absolute)
        self.assertEqual(self.change(text), text.replace("orchestrations/shop/", "orchestrations/store/"))

    def test_ids(self):
        write(os.path.join(self.tasks, "shop", "lessons", "2026-01-01-note.md"), "n\n")
        write(os.path.join(self.tasks, "shop", "follow-ups.md"), "f\n")
        os.makedirs(os.path.join(self.tasks, "shop", "m10a-cart"))
        old = ("shop/login, tasks/shop/login map/shop/login/F3 lesson:shop/2026-01-01-note shop/m10a-cart "
               "tasks/shop/follow-ups.md shop/follow-ups.md src/shop/login shop/login-2 ashop/login "
               "shop/login/m02/shop/login\n")
        new = ("store/login, tasks/store/login map/store/login/F3 lesson:store/2026-01-01-note store/m10a-cart "
               "tasks/store/follow-ups.md shop/follow-ups.md src/shop/login shop/login-2 ashop/login "
               "store/login/m02/shop/login\n")
        self.assertEqual(self.change(old), new)

    def test_a_longer_id_or_a_longer_name_beside_it_stays(self):
        write(os.path.join(self.tasks, "shop", "login 2", "status.md"), STATUS % {
            "state": "done", "repo": self.shop, "worktree": "none", "task_dir": "x", "driver": "", "row": "done"})
        self.assertEqual(self.change("shop/login 2 shop/login next\n"), "store/login 2 store/login next\n")
        os.makedirs(os.path.join(self.projects, "shop \u00fc"))
        line = json.dumps({"a": os.path.join(self.projects, "shop \u00fc", "x"), "b": self.shop + " x"})
        data = json.loads(self.change(line + "\n", name="y.jsonl"))
        self.assertEqual(data, {"a": os.path.join(self.projects, "shop \u00fc", "x"), "b": self.store + " x"})

    def test_a_second_run_changes_nothing_when_the_new_name_holds_the_old(self):
        for new in ("shop-app", "shop 2", "my shop", "shop.v2"):
            path = os.path.join(self.tasks, "shop", "login", "x.md")
            write(path, "%s/shop/a ~/Projects/shop shop/login tasks/shop/login\n" % self.projects)
            once = self.new_text(self.shop, new, path)
            self.assertEqual(once, "%s/%s/a ~/Projects/%s %s/login tasks/%s/login\n"
                             % (self.projects, new, new, new, new))
            write(path, once)
            self.assertEqual(self.new_text(self.shop, new, path), once, new)

    def test_json_keeps_parsing_and_only_the_journal_repo_field_changes(self):
        line = json.dumps({"repo": "shop", "note": "a\nshop/login\n" + self.shop, "name": "shop"})
        got = self.change(line + "\n", name="journal.jsonl")
        data = json.loads(got)
        self.assertEqual(data, {"repo": "store", "note": "a\nstore/login\n" + self.store, "name": "shop"})
        other = os.path.join(self.tasks, "shop", "login", "other.jsonl")
        write(other, json.dumps({"repo": "shop"}) + "\n")
        self.assertEqual(json.loads(self.new_text(self.shop, "store", other)), {"repo": "shop"})

    def test_session_records_and_left_out_files(self):
        write(os.path.join(self.data, "sessions", "a.json"), json.dumps({"cwd": self.shop, "task": "shop/login"}))
        write(os.path.join(self.tasks, "shop", "login", "briefs", "b.md"), self.shop)
        write(os.path.join(self.tasks, "shop", "login", "artifacts", "c.md"), self.shop)
        write(os.path.join(self.tasks, "routes.jsonl"), json.dumps({"cwd": self.shop}) + "\n")
        write(os.path.join(self.data, "logs", "map.jsonl"), json.dumps({"task": "shop/login", "shown": []}) + "\n")
        write(os.path.join(self.data, "deps", "deps.json"), json.dumps({"v": 1, "repos": {self.shop: {}}}))
        s = self.survey(self.shop, "store")
        self.assertEqual([len(s.files[k]) for k in ("tasks", "sessions", "deps", "map")], [1, 1, 1, 1])
        self.assertNotIn("briefs", " ".join(self.changed(s)))
        self.assertNotIn("artifacts", " ".join(self.changed(s)))

    def test_new_text_already_recorded_is_noted(self):
        write(os.path.join(self.tasks, "shop", "login", "notes.md"), "the plan says %s\n" % self.store)
        self.assertEqual(self.survey(self.shop, "store").held_new, 1)

    def test_names_that_json_escapes(self):
        path = os.path.join(self.tasks, "shop", "login", "y.jsonl")
        line = json.dumps({"a": self.shop, "b": "shop/login", "c": "\u2014shop/login \u00fcshop/login shop/login\u00fc"})
        write(path, line + "\n")
        for new in ("st\u00f6re", 'sto"re'):
            data = json.loads(self.new_text(self.shop, new, path))
            self.assertEqual(data, {"a": os.path.join(self.projects, new), "b": new + "/login",
                                    "c": "\u2014%s/login \u00fcshop/login shop/login\u00fc" % new})


class Stop(BaseException):
    """The process dies here."""


CALLS = ("rename", "replace", "symlink", "unlink", "rmdir")


@contextlib.contextmanager
def dying_after(number):
    """Every call that changes a name on the disk is counted; right after call `number` the process dies. Yields the
    list of calls."""
    calls, patches = [], []

    def counted(name, real):
        def call(*args, **kw):
            result = real(*args, **kw)
            if not (calls and calls[-1] == "dead"):
                calls.append(name)
                if len(calls) == number:
                    calls.append("dead")
                    raise Stop()
            return result
        return call

    for name in CALLS:
        patches.append(mock.patch.object(os, name, counted(name, getattr(os, name))))
    with contextlib.ExitStack() as held:
        for patch in patches:
            held.enter_context(patch)
        yield calls


class Apply(Base):
    def everything(self, live=None, relative=False):
        """A project with something in every store. `live`: the id of a session that sits in it. `relative`: git writes
        its worktrees' paths so."""
        self.shop = self.project(notes="see ~/Projects/shop/src and shop/old, tasks/shop/login\n")
        self.store = os.path.join(self.projects, "store")
        shop = self.shop
        self.inside, self.outside = os.path.join(shop, ".claude", "worktrees", "w1"), os.path.join(self.tmp, "w2")
        if relative:
            git(shop, "config", "worktree.useRelativePaths", "true")
        for tree in (self.inside, self.outside):
            git(shop, "worktree", "add", "-q", tree)
            if relative and os.path.isabs(read(os.path.join(tree, ".git"))[len("gitdir: "):]):
                self.skipTest("this git has no worktree.useRelativePaths")
            write(os.path.join(tree, "draft.txt"), "not committed\n")
        os.symlink(self.tasks, os.path.join(self.claude, "orchestrations"))
        self.folder("shop-aaaa", "a" * 40)
        self.task("shop-aaaa", "old", shop, worktree=self.outside)
        journal = os.path.join(self.tasks, "shop", "login", "journal.jsonl")
        write(journal, json.dumps({"repo": "shop", "event": "task_start", "note": shop + "\nshop/login"}) + "\n")
        write(os.path.join(self.tasks, "shop", "lessons", "2026-01-01-note.md"),
              "# Note\n- summary: about %s\n- status: open\n" % shop)
        cart = self.repo("cart", message="cart")
        self.folder("cart", self.root_of(cart))
        self.task("cart", "pay", cart, notes="after shop/login; %s/orchestrations/shop/login/plan.md and "
                                             "~/.claude/orchestrations/shop-aaaa/old\n" % self.claude)
        store = os.path.join(self.data, "docs")
        os.makedirs(os.path.join(store, "shop"))
        git(store, "init", "-q", "--template=", "-b", "main")
        git(store, "config", "user.name", "t")
        git(store, "config", "user.email", "t@example.com")
        write(os.path.join(store, "shop", ".home"), shop + "\n")
        write(os.path.join(store, "shop", "CLAUDE.md"), "docs at %s/shop\n" % store)
        git(store, "add", "-A")
        git(store, "commit", "-q", "-m", "docs")
        for base in (shop, self.inside, self.outside):
            os.symlink(os.path.join(store, "shop"), os.path.join(base, ".agent"))
        self.old_chat = self.chat(shop)
        self.chat(self.inside)
        self.new_chat = os.path.join(self.claude, "projects", rename.encode(self.store))
        os.makedirs(os.path.join(self.claude, "notes"))
        os.symlink(os.path.join(shop, "docs"), os.path.join(self.claude, "notes", "shopdocs"))
        os.symlink(os.path.join(store, "shop"), os.path.join(self.claude, "notes", "private"))
        os.symlink(os.path.join(self.claude, "orchestrations", "shop", "login"), os.path.join(self.claude, "notes", "task"))
        write(os.path.join(self.data, "cache", "usage", "checkin-shop__login.json"), "{}")
        write(os.path.join(self.data, "sessions", OTHER + ".json"), json.dumps(
            {"id": OTHER, "cwd": shop, "repo": shop, "task": "shop/login",
             "transcript": os.path.join(self.old_chat, OTHER + ".jsonl")}) + "\n")
        write(os.path.join(self.data, "project-agents", "pa-00000001.json"), json.dumps({"repo": shop}) + "\n")
        write(os.path.join(self.data, "deps", "deps.json"), json.dumps({"v": 1, "repos": {shop: {}}}) + "\n")
        write(os.path.join(self.data, "logs", "map.jsonl"), json.dumps({"task": "shop/login", "shown": []}) + "\n")
        if live:
            self.session(os.getpid(), live, shop)
            write(os.path.join(self.old_chat, live + ".jsonl"), json.dumps({"cwd": shop}) + "\n")
        # what orch generates stands there before, as in real use
        for _, scope, folder in lessons.scope_roots(self.tasks):
            lessons.write_index(folder, scope)
        rename.regenerate(rename.survey(shop, self.store))
        os.utime(journal, ns=(10 ** 18, 10 ** 18 + 123))

    def anew(self, make, *args, **kw):
        """What `make(*args, **kw)` makes in an empty temp folder. It takes as long as a rename, so the same call again
        only copies back, to the same paths, what the first one made."""
        key, kept = (make, args, kw), self.tmp + "-kept"
        if getattr(self, "made", None) != key:
            self.doCleanups()
            self.setUp()
            make(*args, **kw)
            kept, self.made = self.tmp + "-kept", key
            shutil.copytree(self.tmp, kept, symlinks=True)
            self.addCleanup(shutil.rmtree, kept, True)
            return
        for name in os.listdir(self.tmp):
            path = os.path.join(self.tmp, name)
            shutil.rmtree(path) if os.path.isdir(path) and not os.path.islink(path) else os.unlink(path)
        shutil.copytree(kept, self.tmp, symlinks=True, dirs_exist_ok=True)

    def state(self, texts_only=False):
        """{path: content, link target or None}, without git's insides, backups, locks and the time in ACTIVE.md; the
        temp folder's own name is taken out, so two runs compare."""
        out = {}
        for folder, dirs, files in os.walk(self.tmp):
            dirs[:] = [d for d in dirs if d not in (".git", "backups")]
            for name in dirs + files:
                path = os.path.join(folder, name)
                if name in (".orch.lock", ".git"):
                    continue
                if os.path.islink(path):
                    value = os.readlink(path)
                elif os.path.isdir(path):
                    value = None
                else:
                    value = "\n".join(line for line in read(path).split("\n") if not line.startswith("Generated "))
                    if name not in ("ACTIVE.md", "map.md", "LESSONS.md"):
                        value += "\n@%d" % os.stat(path).st_mtime_ns if name == "journal.jsonl" else ""
                out[path] = value
        clean = lambda text: text.replace(self.tmp, "TMP").replace(rename.encode(self.tmp), "TMP")   # noqa: E731
        return {clean(k): v if v is None else clean(v) for k, v in out.items()}

    def applied(self, old, new, *more, code=0):
        got, out, err = self.run_cli(old, new, "--apply", *more)
        self.assertEqual(got, code, out + err)
        self.assertNotIn("warning", err)
        return out

    def same(self, a, b):
        self.maxDiff = None
        self.assertEqual({k: v for k, v in a.items() if b.get(k, 0) != v}, {k: v for k, v in b.items() if a.get(k, 0) != v})

    def record(self):
        folders = sorted(os.listdir(os.path.join(self.data, "backups")))
        folder = os.path.join(self.data, "backups", [f for f in folders if f.startswith("rename-")][-1])
        return folder, json.loads(read(os.path.join(folder, "rename.json")))


class Whole(Apply):
    def test_every_store_follows_and_the_swapped_call_gives_all_back(self):
        self.everything()
        first = self.state()
        out = self.applied(self.shop, "store")
        for word in ("Worktrees: 2 of 2 work", "Docs link: 3 work", "Tasks: 1 in store, 1 in store-aaaa",
                     "Leftovers: none", "may need a restart", "To undo: orch rename"):
            self.assertIn(word, out)
        self.assertFalse(os.path.lexists(self.shop))
        for tree in (os.path.join(self.store, ".claude", "worktrees", "w1"), self.outside):
            self.assertEqual(git(tree, "status", "--porcelain", "draft.txt"), "?? draft.txt")
            self.assertEqual(os.path.realpath(os.path.join(tree, ".agent")), os.path.join(self.data, "docs", "store"))
        self.assertEqual(json.loads(read(os.path.join(self.tasks, "store", "login", "journal.jsonl"))),
                         {"repo": "store", "event": "task_start", "note": self.store + "\nstore/login"})
        self.assertEqual(os.stat(os.path.join(self.tasks, "store", "login", "journal.jsonl")).st_mtime_ns, 10 ** 18 + 123)
        self.assertEqual(read(os.path.join(self.tasks, "store", "login", "notes.md")),
                         "see ~/Projects/store/src and store/old, tasks/store/login\n")
        self.assertEqual(read(os.path.join(self.tasks, "cart", "pay", "notes.md")),
                         "after store/login; %s/orchestrations/store/login/plan.md and "
                         "~/.claude/orchestrations/store-aaaa/old\n" % self.claude)
        session = json.loads(read(os.path.join(self.data, "sessions", OTHER + ".json")))
        self.assertEqual(session, {"id": OTHER, "cwd": self.store, "repo": self.store, "task": "store/login",
                                   "transcript": os.path.join(self.new_chat, OTHER + ".jsonl")})
        self.assertEqual(read(os.path.join(self.data, "docs", "store", ".home")), self.store + "\n")
        self.assertEqual(git(os.path.join(self.data, "docs"), "status", "--porcelain"), "")
        self.assertEqual(os.readlink(os.path.join(self.claude, "notes", "shopdocs")), os.path.join(self.store, "docs"))
        self.assertEqual(os.readlink(os.path.join(self.claude, "notes", "private")), os.path.join(self.data, "docs", "store"))
        self.assertEqual(os.readlink(os.path.join(self.claude, "notes", "task")),
                         os.path.join(self.claude, "orchestrations", "store", "login"))
        self.assertTrue(os.path.isfile(os.path.join(self.data, "cache", "usage", "checkin-store__login.json")))
        folder, record = self.record()
        self.assertEqual(os.stat(folder).st_mode & 0o777, 0o700)
        self.assertEqual(sorted(set(m["kind"] for m in record["moves"])), ["checkin", "claude", "docs", "folder", "tasks"])
        self.assertTrue(record["finished"])
        with tarfile.open(os.path.join(folder, "files.tgz")) as tar:
            saved = tar.extractfile(os.path.join(self.data, "sessions", OTHER + ".json").lstrip("/")).read()
        self.assertEqual(json.loads(saved.decode("utf-8"))["cwd"], self.shop)
        # nothing left: no second backup
        self.assertIn("Nothing left to do.", self.applied(self.shop, "store"))
        self.assertEqual(self.record()[0], folder)
        self.applied(self.store, "shop")
        self.same(first, self.state())
        self.assertEqual(git(self.outside, "status", "--porcelain", "draft.txt"), "?? draft.txt")
        self.applied(self.shop, "store")                    # and once more the first way
        self.assertFalse(os.path.lexists(self.shop))

    def test_a_live_session_leaves_links_and_the_swapped_call_works_with_them(self):
        self.everything(live=CALLER)
        first = self.state()
        self.applied(self.shop, "store")
        self.assertEqual(os.readlink(self.shop), self.store)
        self.assertEqual(os.readlink(self.old_chat), self.new_chat)
        links = self.record()[1]["links"]
        self.assertEqual([(k["path"], k["target"], k["serves"], k["sessions"]) for k in links],
                         [(self.shop, self.store, self.shop, [CALLER]),
                          (self.old_chat, self.new_chat, self.shop, [CALLER])])
        # its hooks write the old folder again: no leftover, nothing left to do
        path = os.path.join(self.data, "sessions", CALLER + ".json")
        write(path, json.dumps({"id": CALLER, "cwd": self.shop, "repo": self.store,
                                "transcript": os.path.join(self.old_chat, CALLER + ".jsonl")}))
        self.assertIn("Nothing left to do.", self.applied(self.shop, "store"))
        os.unlink(path)
        self.applied(self.store, "shop")
        self.assertFalse(os.path.islink(self.shop) or os.path.islink(self.old_chat))
        after = {k: v for k, v in self.state().items() if not k.endswith(("/Projects/store", "projects/TMP-home-Projects-store"))}
        self.same(first, after)

    def test_stopped_after_each_step(self):
        self.anew(self.everything, live=CALLER)
        self.applied(self.shop, "store")
        whole = self.state()
        for number, (name, step) in enumerate(rename.STEPS):
            with self.subTest(step=name):
                self.anew(self.everything, live=CALLER)

                def dies(s, step=step):
                    step(s)
                    raise Stop()
                steps = list(rename.STEPS)
                steps[number] = (name, dies)
                with mock.patch.object(rename, "STEPS", steps), self.assertRaises(Stop):
                    self.run_cli(self.shop, "store", "--apply")
                self.applied(self.shop, "store")
                self.same(whole, self.state())

    def test_stopped_after_any_change_on_the_disk(self):
        self.anew(self.everything, live=CALLER)
        with dying_after(0) as calls:
            self.applied(self.shop, "store")
        whole, total = self.state(), len(calls)
        self.assertGreater(total, 20)
        # of the many text files in a row (two replaces each) the first and the last stand for all
        numbers = [n for n in range(1, total + 1)
                   if set(calls[max(0, n - 4):n + 2]) != {"replace"} or os.environ.get("ORCH_TEST_EVERY_CALL")]
        self.assertGreater(len(numbers), 12)
        for number in numbers:
            with self.subTest(call=number, name=calls[number - 1]):
                self.anew(self.everything, live=CALLER)
                with dying_after(number), self.assertRaises(Stop):
                    self.run_cli(self.shop, "store", "--apply")
                self.applied(self.shop, "store")
                self.same(whole, self.state())

    def test_an_unfinished_run_can_be_undone(self):
        self.anew(self.everything)
        first = self.state()
        for number in range(len(rename.STEPS)):
            with self.subTest(after=rename.STEPS[number][0]):
                self.anew(self.everything)

                def dies(s, step=rename.STEPS[number][1]):
                    step(s)
                    raise Stop()
                steps = list(rename.STEPS)
                steps[number] = (steps[number][0], dies)
                with mock.patch.object(rename, "STEPS", steps), self.assertRaises(Stop):
                    self.run_cli(self.shop, "store", "--apply")
                self.applied(self.store, "shop")
                self.same(first, self.state())

    def test_a_run_that_stopped_while_docs_or_tasks_moved_can_be_undone(self):
        self.anew(self.everything)
        first, marks = self.state(), {}
        with dying_after(0) as calls:
            steps = [(name, lambda s, name=name, step=step: (marks.setdefault(name, len(calls)), step(s)))
                     for name, step in rename.STEPS]
            with mock.patch.object(rename, "STEPS", steps):
                self.applied(self.shop, "store")
        numbers = range(marks["docs"] + 1, marks["texts"] + 1)
        self.assertGreater(len(numbers), 8)
        for number in numbers:
            with self.subTest(call=number, name=calls[number - 1]):
                self.anew(self.everything)
                with dying_after(number), self.assertRaises(Stop):
                    self.run_cli(self.shop, "store", "--apply")
                self.applied(self.store, "shop")
                self.same(first, self.state())

    def test_an_undo_that_stopped_while_docs_moved_can_be_finished_or_turned_back(self):
        for forward in (False, True):
            with self.subTest(forward=forward):
                self.anew(self.everything)
                first = self.state()
                self.applied(self.shop, "store")
                there, real = self.state(), os.rename

                def dies(src, dst):
                    real(src, dst)
                    if os.path.dirname(src) == os.path.join(self.data, "docs"):
                        raise Stop()
                with mock.patch.object(os, "rename", dies), self.assertRaises(Stop):
                    self.run_cli(self.store, "shop", "--apply")
                if forward:
                    self.applied(self.shop, "store")
                    self.same(there, self.state())
                else:
                    self.applied(self.store, "shop")
                    self.same(first, self.state())

    def test_a_docs_entry_no_run_moved_is_not_taken(self):
        store = self.repo("store")
        os.makedirs(os.path.join(self.data, "docs", "store"))
        os.symlink(os.path.join(self.data, "docs", "shop"), os.path.join(store, ".agent"))
        self.assertIsNone(self.survey(store, "shop").docs)


class WithoutTheLinks(Apply):
    """What a run calls right still is when the links it left for a live session are gone."""

    def links_gone(self, *links):
        for link in links:
            self.assertTrue(os.path.islink(link), link)
        self.session(os.getpid(), OTHER, self.tmp)          # the session that sat in the project has ended
        code, out, err = self.run_cli("--clean")
        self.assertEqual((code, out.count("Removed the link"), err), (0, len(links), ""))
        for link in links:
            self.assertFalse(os.path.lexists(link), link)

    def works(self, repo, trees, entry):
        for tree in trees:
            self.assertIn("?? draft.txt", git(tree, "status", "--porcelain"))
            self.assertEqual(os.path.realpath(git(tree, "rev-parse", "--path-format=absolute", "--git-common-dir")),
                             os.path.join(repo, ".git"))
        self.assertEqual(sorted(git(repo, "worktree", "list", "--porcelain").count("\nworktree " + t) for t in trees),
                         [1] * len(trees))
        for base in [repo] + trees:
            self.assertEqual(os.path.realpath(os.path.join(base, ".agent")), entry)
            self.assertTrue(os.path.isdir(os.path.join(base, ".agent")))
        self.assertEqual(os.path.realpath(os.path.join(self.claude, "notes", "memory")),
                         os.path.join(self.claude, "projects", rename.encode(repo), "memory"))
        self.assertTrue(os.path.isdir(os.path.join(self.claude, "notes", "memory")))
        paths = []
        for project in (os.path.basename(repo), os.path.basename(repo) + "-aaaa"):
            for task in rename.task_dirs(os.path.join(self.tasks, project)):
                text = read(os.path.join(task, "status.md"))
                paths += [rename.status_field(text, field) for field in ("repo", "worktree", "task_dir")]
        for name in os.listdir(os.path.join(self.data, "sessions")):
            if name.endswith(".json"):
                record = json.loads(read(os.path.join(self.data, "sessions", name)))
                paths += [record[k] for k in ("cwd", "repo", "transcript")]
        paths.append(json.loads(read(os.path.join(self.data, "project-agents", "pa-00000001.json")))["repo"])
        paths += json.loads(read(os.path.join(self.data, "deps", "deps.json")))["repos"]
        paths = [p for p in paths if p != "none"]
        self.assertGreater(len(paths), 8)
        self.assertEqual([p for p in paths if not os.path.exists(p)], [])

    def make(self, relative):
        self.everything(live=CALLER, relative=relative)
        self.third = os.path.join(self.tmp, "w3")           # its docs link leads through the project folder
        git(self.shop, "worktree", "add", "-q", self.third)
        write(os.path.join(self.third, "draft.txt"), "not committed\n")
        os.symlink(os.path.join(self.shop, ".agent"), os.path.join(self.third, ".agent"))
        write(os.path.join(self.old_chat, "memory", "a.md"), "kept\n")
        os.symlink(os.path.join(self.old_chat, "memory"), os.path.join(self.claude, "notes", "memory"))

    def test_all_works_there_and_back_when_the_links_are_gone(self):
        for relative in (False, True):
            for back in (False, True):
                with self.subTest(relative=relative, back=back):
                    self.anew(self.make, relative)
                    first = self.state()
                    self.applied(self.shop, "store")
                    if back:
                        self.applied(self.store, "shop")            # over the links of the first run
                        self.links_gone(self.store, self.new_chat)
                        self.works(self.shop, [self.inside, self.outside, self.third],
                                   os.path.join(self.data, "docs", "shop"))
                        registry = "/.claude/sessions/%d.json" % os.getpid()
                        self.same(*({k: v for k, v in st.items() if not k.endswith(registry)}
                                    for st in (first, self.state())))
                        continue
                    self.assertIn("Nothing left to do.", self.applied(self.shop, "store"))
                    self.links_gone(self.shop, self.old_chat)
                    self.works(self.store, [os.path.join(self.store, ".claude", "worktrees", "w1"), self.outside, self.third],
                               os.path.join(self.data, "docs", "store"))
                    self.assertIn("Nothing left to do.", self.applied(self.shop, "store"))
                    self.assertEqual(os.path.isabs(read(os.path.join(self.outside, ".git"))[len("gitdir: "):].strip()),
                                     not relative)

    def test_the_check_does_not_trust_the_link(self):
        for skipped, relative, words in (
                ("worktrees", False, "git cannot use ~/home/Projects/store/.claude/worktrees/w1, ~/w2, ~/w3\n"),
                ("worktrees", True, "git cannot use ~/w2, ~/w3\n"),    # inside, a relative path moves along
                ("docs", True, "Docs link: broken: ~/w3/.agent, ")):
            with self.subTest(skipped=skipped, relative=relative):
                self.anew(self.make, relative)
                steps = [(name, (lambda s: None) if name == skipped else step) for name, step in rename.STEPS]
                with mock.patch.object(rename, "STEPS", steps):
                    out = self.applied(self.shop, "store", code=3)
                self.assertIn(words, out.replace("~/", "~/home/").replace(self.tmp, "~"))
                self.applied(self.shop, "store")            # the link still stands; the same command repairs it
                self.links_gone(self.shop, self.old_chat)
                self.works(self.store, [self.outside, self.third], os.path.join(self.data, "docs", "store"))

    def test_a_repository_that_still_names_the_old_folder_is_repaired(self):
        self.everything(live=CALLER)
        self.applied(self.shop, "store")
        names = os.path.join(self.store, ".git", "worktrees", "w1", "gitdir")      # the worktree itself is right
        write(names, os.path.join(self.shop, ".claude", "worktrees", "w1", ".git") + "\n")
        self.assertIn("Worktrees: 2 of 2 work", self.applied(self.shop, "store"))
        self.assertEqual(read(names), os.path.join(self.store, ".claude", "worktrees", "w1", ".git") + "\n")

    def test_stopped_while_the_worktrees_are_repaired(self):
        real = rename.git_output
        for number in (1, 2):
            for back in (False, True):
                with self.subTest(repair=number, back=back):
                    self.anew(self.make, relative=True)
                    done = []

                    def dies(repo, *args):
                        out = real(repo, *args)
                        done.extend([1] if "repair" in args else [])
                        if len(done) == number:
                            raise Stop()
                        return out
                    with mock.patch.object(rename, "git_output", dies), self.assertRaises(Stop):
                        self.run_cli(self.shop, "store", "--apply")
                    self.assertTrue(os.path.islink(self.shop))      # never away while its session runs
                    repo, entry = (self.shop, "shop") if back else (self.store, "store")
                    self.applied(*((self.store, "shop") if back else (self.shop, "store")))
                    self.session(os.getpid(), OTHER, self.tmp)
                    self.run_cli("--clean")
                    self.assertFalse(os.path.islink(self.shop) or os.path.islink(self.store))
                    self.works(repo, [os.path.join(repo, ".claude", "worktrees", "w1"), self.outside, self.third],
                               os.path.join(self.data, "docs", entry))

    def test_a_link_someone_else_made_stays_and_nothing_needs_it(self):
        self.make(relative=True)
        os.unlink(os.path.join(self.claude, "sessions", "%d.json" % os.getpid()))
        os.rename(self.shop, self.store)
        os.symlink(self.store, self.shop)
        self.assertIn("is still a link to the new folder", self.applied(self.shop, "store"))
        os.unlink(self.shop)                                # as the output says
        self.works(self.store, [self.outside, self.third], os.path.join(self.data, "docs", "store"))


class RelativeLinks(Apply):
    """Relative links lead where they led, although they, or what they name, stand at another depth afterwards."""

    def make(self, live=None):
        self.everything(live=live)
        docs = os.path.join(self.data, "docs")
        for base in (self.shop, self.inside, self.outside):
            os.unlink(os.path.join(base, ".agent"))
            os.symlink(os.path.relpath(os.path.join(docs, "shop"), base), os.path.join(base, ".agent"))
        self.third = os.path.join(self.shop, "w3")          # leads through the project folder, inside it
        git(self.shop, "worktree", "add", "-q", self.third)
        os.symlink("../.agent", os.path.join(self.third, ".agent"))
        self.fourth = os.path.join(self.tmp, "w4")          # and from outside it
        git(self.shop, "worktree", "add", "-q", self.fourth)
        os.symlink("../home/Projects/shop/.agent", os.path.join(self.fourth, ".agent"))
        write(os.path.join(self.shop, "docs", "a.md"), "a\n")
        os.symlink("../../Projects/shop/docs", os.path.join(self.claude, "notes", "reldocs"))
        os.makedirs(os.path.join(self.projects, "far", "off"))
        self.far = os.path.join(self.projects, "far", "off")

    def lead(self, repo, entry):
        for base in (repo, os.path.join(repo, ".claude", "worktrees", "w1"), self.outside, os.path.join(repo, "w3"),
                     self.fourth):
            link = os.path.join(base, ".agent")
            self.assertFalse(os.path.isabs(os.readlink(link)))
            self.assertEqual(os.path.realpath(link), os.path.join(self.data, "docs", entry))
            self.assertTrue(os.path.isfile(os.path.join(link, "CLAUDE.md")))
        self.assertEqual(os.readlink(os.path.join(repo, "w3", ".agent")), "../.agent")
        link = os.path.join(self.claude, "notes", "reldocs")
        self.assertFalse(os.path.isabs(os.readlink(link)))
        self.assertEqual(os.path.realpath(link), os.path.join(repo, "docs"))

    def test_there_and_back_with_a_new_and_with_the_same_name(self):
        for name in ("store", "shop"):
            with self.subTest(name=name):
                self.anew(self.make)
                first, there = self.state(), os.path.join(self.far, name)
                self.assertIn("Docs link: 5 work", self.applied(self.shop, there))
                self.lead(there, name)
                self.assertIn("Nothing left to do.", self.applied(self.shop, there))
                self.assertIn("Docs link: 5 work", self.applied(there, self.shop))
                self.lead(self.shop, "shop")
                self.same(first, self.state())

    def test_moved_by_hand_or_stopped_before_the_links(self):
        for name in ("store", "shop"):
            for how in ("by hand", "folder", "worktrees", "undone"):
                with self.subTest(name=name, how=how):
                    self.anew(self.make, live=CALLER)
                    there = os.path.join(self.far, name)
                    if how == "by hand":
                        os.rename(self.shop, there)
                    else:
                        steps = []
                        for step in rename.STEPS:
                            steps.append(step)
                            if step[0] == (how if how != "undone" else "worktrees"):
                                break
                        steps.append(("stop", mock.Mock(side_effect=Stop)))
                        with mock.patch.object(rename, "STEPS", steps), self.assertRaises(Stop):
                            self.run_cli(self.shop, there, "--apply")
                    ends = (there, self.shop) if how == "undone" else (self.shop, there)
                    self.assertEqual(len(self.survey(*ends).agent_led), 5)      # the ones the check looks at
                    self.assertIn("Docs link: 5 work", self.applied(*ends))
                    self.lead(ends[1], os.path.basename(ends[1]))

    def test_stopped_between_the_docs_folder_and_its_links(self):
        real = {"rename": os.rename, "replace": os.replace}
        for call in ("rename", "replace"):                  # the docs folder has moved; the first link has changed
            for back in (False, True):
                with self.subTest(call=call, back=back):
                    self.anew(self.make)
                    first, there = self.state(), os.path.join(self.far, "store")

                    def dies(src, dst):
                        real[call](src, dst)
                        if dst.endswith("/.agent") or os.path.dirname(dst) == os.path.join(self.data, "docs"):
                            raise Stop()
                    with mock.patch.object(os, call, dies), self.assertRaises(Stop):
                        self.run_cli(self.shop, there, "--apply")
                    self.assertTrue(os.path.isdir(os.path.join(self.data, "docs", "store")))
                    ends = (there, self.shop) if back else (self.shop, there)
                    self.assertIn("Docs link: 5 work", self.applied(*ends))
                    self.lead(ends[1], os.path.basename(ends[1]))
                    if back:
                        self.same(first, self.state())

    def test_the_check_names_a_link_that_leads_nowhere_now(self):
        self.make()
        there = os.path.join(self.far, "shop")
        steps = [(name, (lambda s: None) if name == "docs" else step) for name, step in rename.STEPS]
        with mock.patch.object(rename, "STEPS", steps):
            out = self.applied(self.shop, there, code=3)
        self.assertIn("Docs link: broken: %s, " % rename.tilde(os.path.join(there, ".agent")), out)
        self.applied(self.shop, there)
        self.lead(there, "shop")

    def test_one_that_led_nowhere_before_does_not_fail_the_run(self):
        for target in ("../gone/shop", "../../../data/docs/gone", "ABS", "THROUGH"):
            with self.subTest(target=target):
                self.anew(self.make)
                link = os.path.join(self.outside, ".agent")
                os.unlink(link)
                os.symlink({"ABS": os.path.join(self.data, "docs", "gone"),
                            "THROUGH": os.path.relpath(os.path.join(self.shop, "gone"), self.outside)}.get(target, target), link)
                there = os.path.join(self.far, "store")
                self.assertIn("Docs link: 4 work", self.applied(self.shop, there))
                self.assertIn("Nothing left to do.", self.applied(self.shop, there))

    def test_projects_in_a_folder_that_moves(self):
        group = os.path.join(self.projects, "group")
        cart = self.repo("group", "cart")
        write(os.path.join(self.data, "docs", "cart", "CLAUDE.md"), "docs\n")
        os.symlink("../../../../data/docs/cart", os.path.join(cart, ".agent"))
        os.makedirs(os.path.join(self.home, "far", "off"))
        there = os.path.join(self.home, "far", "off", "group")
        self.assertIn("Docs link: 1 work", self.applied(group, there))
        self.assertTrue(os.path.isfile(os.path.join(there, "cart", ".agent", "CLAUDE.md")))
        self.applied(there, group)
        self.assertEqual(os.readlink(os.path.join(cart, ".agent")), "../../../../data/docs/cart")

    def test_a_hook_link_is_listed_only_when_the_move_breaks_it(self):
        shop = self.project()
        write(os.path.join(self.projects, "shared", "hook"), "")
        hooks = os.path.join(shop, ".git", "hooks")
        os.makedirs(hooks, exist_ok=True)
        os.symlink("../../githooks/pre-push", os.path.join(hooks, "pre-push"))
        os.symlink("../../../shared/hook", os.path.join(hooks, "pre-commit"))
        os.makedirs(os.path.join(self.projects, "far"))
        self.assertNotIn("(a link)", self.run_cli(shop, "store")[1])
        out = self.run_cli(shop, os.path.join(self.projects, "far", "shop"))[1]
        self.assertIn("hooks/pre-commit (a link)", out)
        self.assertNotIn("pre-push", out)


class NameReused(Apply):
    """A project moved away and a newer one stands at its old path: renaming that one takes nothing of the first."""

    def first_goes(self, *names):
        """The project with something in every store, renamed to each of `names` in turn; returns where it is."""
        self.everything()
        shop = here = self.shop
        write(os.path.join(self.claude, "projects", rename.encode(shop) + "-sub", OTHER + ".jsonl"),
              json.dumps({"cwd": shop}) + "\n")               # started in a folder of it, then recorded the project's
        for name in names:
            self.applied(here, name)
            here = os.path.join(self.projects, name)
        return here

    def second_comes(self):
        """A newer project at the first one's old path, with its own tasks, docs, chats and worktree."""
        shop = self.repo("shop", message="second")
        self.folder("shop", self.root_of(shop))
        self.task("shop", "pay", shop, notes="see ~/Projects/shop/src and shop/pay\n")
        tree = os.path.join(self.tmp, "w9")
        git(shop, "worktree", "add", "-q", tree)
        docs = os.path.join(self.data, "docs", "shop")
        write(os.path.join(docs, ".home"), shop + "\n")
        for base in (shop, tree):
            os.symlink(docs, os.path.join(base, ".agent"))
        self.chat(shop)
        write(os.path.join(self.data, "cache", "usage", "checkin-shop__pay.json"), "{}")
        self.session(os.getpid(), CALLER, self.tmp)
        rename.regenerate(rename.survey(shop, "zz"))
        return shop

    def of_first(self, state, name):
        """The part of `state` that is the first project's: its folders, chats and task folders, and what names it."""
        chat = "TMP-home-Projects-" + name
        return {k: v for k, v in state.items() if "/w2" in k or "/%s/" % name in k or k.endswith("/" + name)
                or "/%s-aaaa" % name in k or k.split("/")[-1].startswith((chat, "checkin-%s__" % name))
                or "/%s-" % chat in k or "/%s/" % chat in k or "/notes/" in k or OTHER + ".json" in k.split("/")[-1:]}

    def test_the_first_ones_things_stay_there_and_back(self):
        for names in (("shop-old",), ("shop-beef",), ("store",), ("cart2", "shop-old"), ("store", "stall")):
            with self.subTest(names=names):
                self.doCleanups()
                self.setUp()
                first = self.first_goes(*names)
                shop = self.second_comes()
                before = self.state()
                mine = self.of_first(before, names[-1])
                self.assertGreater(len(mine), 12)
                goal = names[0] if len(names) > 1 else "kiosk"      # a name the first one had for a while, or a new one
                there = os.path.join(self.projects, goal)
                out = self.applied(shop, goal)
                self.assertIn("Worktrees: 1 of 1 work", out)
                self.assertNotIn("does not fit", out)
                self.same(mine, self.of_first(self.state(), names[-1]))
                self.assertIn("Nothing left to do.", self.applied(shop, goal))
                self.applied(there, "shop")
                self.same(before, self.state())
                # and the first one still goes with all it has
                self.applied(first, "kept")
                kept = {k.replace("kept", names[-1]): v.replace("kept", names[-1]) if v else v
                        for k, v in self.of_first(self.state(), "kept").items()}
                self.same(mine, kept)


    def test_no_record_tells_that_the_first_one_moved(self):
        self.first_goes("shop-old")
        shutil.rmtree(os.path.join(self.data, "backups"))
        chats = self.survey(self.second_comes(), "kiosk").chats
        self.assertEqual([os.path.basename(c[0]) for c in chats], [rename.encode(self.shop)])

    def test_the_first_one_was_deleted_at_the_name_the_second_takes(self):
        shutil.rmtree(self.first_goes("store"))
        shop = self.second_comes()
        self.assertIn("The docs store already has an entry named store.", self.applied(shop, "store", code=2))
        for base in (shop, os.path.join(self.tmp, "w9")):       # nor is it taken by one that has no docs
            os.unlink(os.path.join(base, ".agent"))
        shutil.rmtree(os.path.join(self.data, "docs", "shop"))
        self.assertIn("The docs store already has an entry named store.", self.applied(shop, "store", code=2))
        shutil.rmtree(os.path.join(self.data, "docs", "store"))
        self.assertIn("already name the new path or id", self.applied(shop, "store"))
        self.applied(self.store, "shop")
        self.assertTrue(os.path.isdir(os.path.join(self.tasks, "shop", "pay")))

    def test_a_first_chat_that_records_the_project_in_other_letters(self):
        """Claude records the folder as it was called when the chat began; the chat folder has the disk's spelling."""
        if not os.path.exists(self.projects.replace("Projects", "projects")):
            self.skipTest("this disk tells upper and lower case apart")
        chats, big = os.path.join(self.claude, "projects"), os.path.join(self.projects, "Shop")
        named = lambda *names: sorted(rename.encode(os.path.join(self.projects, n)) for n in names)     # noqa: E731
        shop = self.project()
        self.chat(shop, cwd=big)
        self.chat(os.path.join(shop, "sub"), cwd=os.path.join(big, "sub"))
        rename.regenerate(rename.survey(shop, "zz"))
        before = self.state()
        self.assertNotIn("does not fit", self.applied(shop, "store"))
        self.assertEqual(sorted(os.listdir(chats)), named("store", "store/sub"))
        self.assertIn("Nothing left to do.", self.applied(shop, "store"))
        self.applied(os.path.join(self.projects, "store"), "shop")
        self.same(before, self.state())
        # they stay the first one's when a newer project stands at its path, also with the first one's folder gone
        self.applied(shop, "shop-old")
        shutil.rmtree(os.path.join(self.projects, "shop-old"))
        shop = self.second_comes()
        before = self.state()
        self.assertNotIn("does not fit", self.applied(shop, "kiosk"))
        self.assertEqual(sorted(os.listdir(chats)), named("kiosk", "shop-old", "shop-old/sub"))
        self.applied(os.path.join(self.projects, "kiosk"), "shop")
        self.same(before, self.state())


class Worktrees(Apply):
    """Every worktree git lists is repaired, or skipped and named, or refused when it is somebody else's now."""

    def relative(self):
        self.everything(live=CALLER, relative=True)
        write(os.path.join(self.projects, "a", "b", "keep"), "")
        self.there = os.path.join(self.projects, "a", "b", "store")

    def stopped(self, old, new, after="folder"):
        steps = rename.STEPS[:[name for name, _ in rename.STEPS].index(after) + 1]
        with mock.patch.object(rename, "STEPS", steps + (("stop", mock.Mock(side_effect=Stop)),)), self.assertRaises(Stop):
            self.run_cli(old, new, "--apply")

    def test_relative_paths_at_another_depth_by_hand_stopped_and_undone(self):
        self.anew(self.relative)
        self.applied(self.shop, self.there)
        whole = self.state()
        for how in ("by hand", "stopped", "undone", "undo stopped", "undo turned back"):
            with self.subTest(how=how):
                self.anew(self.relative)
                first, ends = self.state(), (self.shop, self.there)
                if how == "by hand":
                    os.rename(self.shop, self.there)
                elif how.startswith("undo "):
                    self.applied(self.shop, self.there)
                    self.stopped(self.there, self.shop)
                    ends = ends[::-1] if how == "undo stopped" else ends
                else:
                    self.stopped(self.shop, self.there)
                    ends = ends[::-1] if how == "undone" else ends
                out = self.applied(*ends)
                self.assertIn("Worktrees: 2 of 2 work", out)
                self.assertNotIn("skipped", out)
                self.assertEqual(git(self.outside, "status", "--porcelain", "draft.txt"), "?? draft.txt")
                self.assertEqual(os.path.realpath(git(self.outside, "rev-parse", "--path-format=absolute", "--git-common-dir")),
                                 os.path.join(ends[1], ".git"))
                self.assertIn("Nothing left to do.", self.applied(*ends))
                if ends[1] == self.there:
                    self.same(whole, self.state())
                elif how == "undone":
                    links = ("/Projects/a/b/store", "projects/TMP-home-Projects-a-b-store")
                    self.same(first, {k: v for k, v in self.state().items() if not k.endswith(links)})

    def test_one_that_is_gone_or_cannot_be_found(self):
        for how in ("tool", "stopped", "by hand"):
            with self.subTest(how=how):
                self.anew(self.relative)
                shutil.rmtree(self.outside)
                if how == "stopped":
                    self.stopped(self.shop, self.there)
                if how != "by hand":
                    out = self.applied(self.shop, self.there)
                    self.assertIn("skipped, its folder is already gone: %s" % self.outside, out)
                    self.assertIn("Worktrees: 1 of 1 work", out)
                    self.assertIn("Nothing left to do.", self.applied(self.shop, self.there))
                    continue
                os.rename(self.shop, self.there)
                for _ in range(2):          # a run that did not find it does not make the next one clean
                    out = self.applied(self.shop, self.there, code=3)
                    self.assertIn("git records it as ../../../../../../w2, which leads to it neither", out)
                    self.assertIn("Worktrees not found: %s." % self.outside, out)
                git(self.there, "worktree", "prune")
                self.assertNotIn("not found", self.applied(self.shop, self.there))

    def test_one_not_found_is_repaired_as_the_output_says(self):
        self.relative()
        moved = os.path.join(self.tmp, "w7")
        os.rename(self.outside, moved)
        os.rename(self.shop, self.there)
        self.assertIn("run `git worktree repair` with the folder of each", self.applied(self.shop, self.there, code=3))
        git(self.there, "worktree", "repair", moved)
        self.assertIn("Worktrees: 2 of 2 work", self.applied(self.shop, self.there))
        self.assertEqual(git(moved, "status", "--porcelain", "draft.txt"), "?? draft.txt")

    def test_a_folder_without_its_git_file_is_skipped(self):
        for others in (True, False):
            with self.subTest(others=others):
                self.doCleanups()
                self.setUp()
                self.everything()
                if not others:
                    git(self.shop, "worktree", "remove", "--force", self.inside)
                os.unlink(os.path.join(self.outside, ".git"))
                code, out, _ = self.run_cli(self.shop, "store")
                self.assertEqual(code, 0, out)
                self.assertIn("skipped, its folder has no .git file (`git worktree prune`", out)
                self.assertIn("Worktrees: %s" % ("1 of 1 work" if others else "none"), self.applied(self.shop, "store"))
                self.assertIn("Nothing left to do.", self.applied(self.shop, "store"))
                self.assertEqual(read(os.path.join(self.outside, "draft.txt")), "not committed\n")

    def test_what_another_repository_has_there_now_is_not_taken_over(self):
        self.everything()
        cart = os.path.join(self.projects, "cart")
        shutil.rmtree(self.outside)
        git(cart, "worktree", "add", "-q", self.outside)
        before = read(os.path.join(self.outside, ".git"))
        out = self.applied(self.shop, "store", code=2)
        self.assertIn("Git still lists %s as a worktree of this project, but something else is there now" % self.outside, out)
        self.assertIn("Remove ~/Projects/shop/.git/worktrees/w2 first", out)
        shutil.rmtree(os.path.join(self.shop, ".git", "worktrees", "w2"))       # as it says
        self.applied(self.shop, "store")
        self.assertEqual(read(os.path.join(self.outside, ".git")), before)
        self.assertEqual(git(self.outside, "rev-parse", "HEAD"), git(cart, "rev-parse", "HEAD"))

    def test_a_copy_of_the_project_does_not_take_its_worktrees(self):
        self.everything()
        copy = os.path.join(self.projects, "copy")
        shutil.copytree(self.shop, copy, symlinks=True)
        self.refused(copy, "store", "Git still lists %s as a worktree" % self.outside)

    def test_a_repository_in_its_folder_is_left(self):
        self.everything()
        shutil.rmtree(self.outside)
        git(self.projects, "init", "-q", "--template=", "-b", "main", self.outside)
        self.session(os.getpid(), OTHER, self.outside)          # no session of this project
        out = self.applied(self.shop, "store")
        self.assertIn("skipped, another repository is in its folder now: %s" % self.outside, out)
        self.assertIn("Worktrees: 1 of 1 work", out)
        self.assertTrue(os.path.isdir(os.path.join(self.outside, ".git")))

    def test_a_relative_record_that_would_name_a_strange_folder_after_the_move(self):
        self.relative()
        shutil.rmtree(self.outside)
        strange = os.path.normpath(os.path.join(self.there, ".git", "worktrees", "w2", "../../../../../../w2"))
        os.makedirs(strange)
        self.refused(self.shop, self.there, "Git still lists %s as a worktree" % rename.tilde(strange))
        self.assertEqual(self.survey(self.shop, "store").refusals, [])


class Cases(Apply):
    def test_renamed_by_hand_with_an_empty_new_task_folder_in_between(self):
        self.everything()
        os.rename(self.shop, self.store)
        self.folder("store", self.root_of(self.store))
        out = self.applied(self.shop, "store")
        self.assertIn("Worktrees: 2 of 2 work", out)
        self.assertTrue(os.path.isfile(os.path.join(self.tasks, "store", "login", "status.md")))
        self.assertFalse(os.path.lexists(os.path.join(self.tasks, "shop")))
        self.assertEqual(self.record()[1]["moves"][0]["kind"], "tasks")

    def test_by_hand_with_links_the_other_way_round(self):
        self.everything(live=CALLER)
        os.rename(self.shop, self.store)
        os.symlink(self.store, self.shop)
        os.symlink(self.old_chat, self.new_chat)            # as someone may have done to keep the chats
        self.assertIn("Worktrees: 2 of 2 work", self.applied(self.shop, "store"))
        self.assertEqual(os.readlink(self.old_chat), self.new_chat)
        self.assertFalse(os.path.islink(self.new_chat))
        self.assertEqual(self.record()[1]["links"][0]["path"], self.shop)
        self.assertIn(self.store, read(os.path.join(self.outside, ".git")))

    def test_both_task_folders_hold_tasks(self):
        self.everything()
        self.folder("store", self.root_of(self.shop))
        self.task("store", "refund", self.shop)
        write(os.path.join(self.tasks, "store", "lessons", "2026-01-02-more.md"), "# More\n- status: open\n")
        code, out, _ = self.run_cli(self.shop, "store")
        self.assertIn("does not split them again", out)
        self.applied(self.shop, "store")
        self.assertFalse(os.path.lexists(os.path.join(self.tasks, "shop")))
        self.assertEqual(sorted(n for n in os.listdir(os.path.join(self.tasks, "store")) if not n.startswith(".")),
                         ["LESSONS.md", "lessons", "login", "map.md", "refund", "repo.json"])
        self.assertEqual(sorted(os.listdir(os.path.join(self.tasks, "store", "lessons"))),
                         ["2026-01-01-note.md", "2026-01-02-more.md"])

    def test_a_merge_stopped_anywhere(self):
        def make():
            self.everything()
            self.folder("store", self.root_of(self.shop))
            self.task("store", "refund", self.shop)
        self.anew(make)
        with dying_after(0) as calls:
            self.applied(self.shop, "store")
        whole = self.state()
        first = calls.index("rmdir")
        for number in range(first - 5, first + 2):
            with self.subTest(call=number):
                self.anew(make)
                with dying_after(number), self.assertRaises(Stop):
                    self.run_cli(self.shop, "store", "--apply")
                self.applied(self.shop, "store")
                self.same(whole, self.state())

    def test_a_clash_and_a_failed_backup_change_nothing(self):
        self.everything()
        self.folder("store", self.root_of(self.shop))
        self.task("store", "login", self.shop)
        before = tree_hash(self.tmp)
        self.applied(self.shop, "store", code=2)
        self.assertEqual(before, tree_hash(self.tmp))
        shutil.rmtree(os.path.join(self.tasks, "store"))
        before = self.state()
        with mock.patch.object(rename.tarfile, "open", side_effect=OSError("disk full")):
            code, _, err = self.run_cli(self.shop, "store", "--apply")
        self.assertEqual(code, 3)
        self.assertIn("nothing was changed", err)
        self.same(before, self.state())

    def test_a_line_added_between_read_and_write_survives(self):
        self.everything()
        added = json.dumps({"repo": "shop", "event": "note"}) + "\n"
        real, real_write, seen = rename.rewrite, rename.write_atomic, []

        def once(kind, path):
            if path.endswith("store/login/journal.jsonl") and kind not in seen:
                seen.append(kind)
                with open(path, "a", encoding="utf-8", newline="") as fh:
                    fh.write(added)

        def rewrite(s, replacer, fields, path, data):
            changed = real(s, replacer, fields, path, data)
            once("before the look", path)
            return changed

        def write_file(path, data, mode=None):
            if path.endswith("/.journal.jsonl.orch-new"):
                once("after the look", os.path.join(os.path.dirname(path), "journal.jsonl"))
            real_write(path, data, mode)

        with mock.patch.object(rename, "rewrite", rewrite), mock.patch.object(rename, "write_atomic", write_file):
            self.applied(self.shop, "store")
        lines = read(os.path.join(self.tasks, "store", "login", "journal.jsonl")).splitlines()
        self.assertEqual([json.loads(line)["repo"] for line in lines], ["store"] * 3)
        self.assertEqual(len(seen), 2)

    def test_the_check_does_not_share_a_missing_pair(self):
        self.everything()
        real = rename.survey

        def survey(*args, **kw):
            s = real(*args, **kw)
            s.rules.pop("~/Projects/shop", None)
            return s

        with mock.patch.object(rename, "survey", survey):
            out = self.applied(self.shop, "store", code=3)
        self.assertIn("still name the old path or id: ~", out.replace(self.tasks, "~"))
        self.assertIn("login/notes.md:1", out)
        self.assertIn("Run the same command again; the backup is in", out)
        self.assertFalse(self.record()[1]["finished"])
        self.applied(self.shop, "store")

    def test_places_to_look_at_are_listed_and_are_no_failure(self):
        self.everything()
        write(os.path.join(self.tasks, "cart", "pay", "plan.md"), "in src/shop/login\n")
        out = self.applied(self.shop, "store")
        self.assertIn("Please look", out)
        self.assertIn("pay/plan.md:1", out)

    def test_json_that_would_break_is_left_and_named(self):
        self.everything()
        path = os.path.join(self.data, "logs", "map.jsonl")
        before = read(path)
        real = rename.rewrite
        with mock.patch.object(rename, "rewrite", lambda s, r, f, p, d: b"{" if p == path else real(s, r, f, p, d)):
            out = self.applied(self.shop, "store", code=3)
        self.assertIn("no longer be valid JSON", out)
        self.assertEqual(read(path), before)

    def test_chat_folder_with_a_real_one_or_a_strange_link_at_the_new_name(self):
        self.everything()
        write(os.path.join(self.new_chat, "new.jsonl"), json.dumps({"cwd": self.store}) + "\n")
        write(os.path.join(self.new_chat, "memory", "a.md"), "new\n")
        write(os.path.join(self.old_chat, "memory", "a.md"), "old\n")
        self.assertIn("(entries it lacks are added)", self.applied(self.shop, "store"))
        self.assertEqual(sorted(os.listdir(self.new_chat)), sorted([OTHER + ".jsonl", "memory", "new.jsonl"]))
        self.assertEqual(read(os.path.join(self.old_chat, "memory", "a.md")), "old\n")
        out = self.applied(self.shop, "store")
        self.assertIn("Nothing left to do.", out)
        self.assertIn("entries of the same names", out)

    def test_a_strange_link_at_the_new_chat_name_stays(self):
        self.everything()
        os.symlink(self.projects, self.new_chat)
        self.assertIn("a link to something else", self.applied(self.shop, "store"))
        self.assertEqual(os.readlink(self.new_chat), self.projects)
        self.assertTrue(os.path.isdir(self.old_chat))
        session = json.loads(read(os.path.join(self.data, "sessions", OTHER + ".json")))
        self.assertEqual(session["transcript"], os.path.join(self.old_chat, OTHER + ".jsonl"))

    def test_a_used_chat_folder_is_not_merged_while_its_session_runs(self):
        self.everything(live=CALLER)
        write(os.path.join(self.new_chat, "new.jsonl"), json.dumps({"cwd": self.store}) + "\n")
        self.assertIn("run this command again when that session is closed", self.applied(self.shop, "store"))
        self.assertTrue(os.path.isfile(os.path.join(self.old_chat, CALLER + ".jsonl")))
        os.unlink(os.path.join(self.claude, "sessions", "%d.json" % os.getpid()))
        self.applied(self.shop, "store")
        self.assertTrue(os.path.isfile(os.path.join(self.new_chat, CALLER + ".jsonl")))

    def test_a_new_parent_with_the_same_name(self):
        self.everything()
        os.makedirs(os.path.join(self.home, "other"))
        first, there = self.state(), os.path.join(self.home, "other", "shop")
        self.applied(self.shop, there)
        self.assertEqual(sorted(n for n in os.listdir(self.tasks) if n.startswith("s")), ["shop", "shop-aaaa"])
        self.assertIn("- repo: %s\n" % there, read(os.path.join(self.tasks, "shop", "login", "status.md")))
        self.applied(there, self.shop)
        self.same(first, self.state())

    def test_there_and_back_with_awkward_names(self):
        for new in ("my shop", "shop-app", "st\u00f6re", 'sto"re'):
            with self.subTest(new=new):
                self.anew(self.everything)
                first = self.state()
                self.applied(self.shop, new)
                there = os.path.join(self.projects, new)
                middle = self.state()
                self.assertEqual(json.loads(read(os.path.join(self.data, "deps", "deps.json")))["repos"], {there: {}})
                self.applied(there, "shop")
                self.same(first, self.state())
                self.applied(self.shop, new)
                self.same(middle, self.state())

    def test_there_and_back_when_the_new_name_belongs_to_another_project(self):
        self.everything()
        self.folder("store", "c" * 40)
        self.task("store", "stock", os.path.join(self.tmp, "gone", "store"))
        first, name = self.state(), "store-" + self.root_of(self.shop)[:4]
        self.applied(self.shop, "store")
        self.assertTrue(os.path.isdir(os.path.join(self.tasks, name, "login")))
        self.applied(self.store, "shop")
        self.assertTrue(os.path.isdir(os.path.join(self.tasks, "shop", "login")))
        ours = lambda st: {k: v for k, v in st.items() if not k.startswith("TMP/data/tasks/store")}    # noqa: E731
        self.same(ours(first), ours(self.state()))

    def test_a_second_run_knows_a_project_without_task_folder_and_agent_link(self):
        shop, store = self.repo("shop"), os.path.join(self.projects, "store")
        chat = self.chat(shop)
        steps = [rename.STEPS[0], ("stop", mock.Mock(side_effect=Stop))]
        with mock.patch.object(rename, "STEPS", steps), self.assertRaises(Stop):
            self.run_cli(shop, "store", "--apply")
        self.assertTrue(os.path.isdir(store) and os.path.isdir(chat))
        self.applied(shop, "store")
        self.assertFalse(os.path.lexists(chat))
        shutil.rmtree(os.path.join(self.data, "backups"))
        self.assertEqual(self.run_cli(shop, "store")[0], 2)     # only the record told it

    def test_worktrees_with_relative_paths(self):
        shop = self.project()
        git(shop, "config", "worktree.useRelativePaths", "true")
        inside, outside = os.path.join(shop, "wt"), os.path.join(self.tmp, "w1")
        for tree in (inside, outside):
            git(shop, "worktree", "add", "-q", tree)
        if os.path.isabs(read(os.path.join(shop, ".git", "worktrees", "w1", "gitdir"))):
            self.skipTest("this git has no worktree.useRelativePaths")
        os.makedirs(os.path.join(self.tmp, "deep", "er"))
        there = os.path.join(self.tmp, "deep", "er", "store")
        self.assertIn("Worktrees: 2 of 2 work", self.applied(shop, there))
        self.assertEqual(git(outside, "rev-parse", "--git-common-dir"), os.path.join(there, ".git"))
        self.assertIn("Nothing left to do.", self.applied(shop, there))
        self.assertIn("Worktrees: 2 of 2 work", self.applied(there, shop))
        os.rename(shop, os.path.join(self.projects, "store"))           # and by hand
        self.assertIn("Worktrees: 2 of 2 work", self.applied(shop, "store"))

    def test_a_worktree_that_is_gone_is_skipped_and_never_pruned(self):
        self.everything()
        shutil.rmtree(self.outside)
        out = self.applied(self.shop, "store")
        self.assertIn("skipped, its folder is already gone: %s" % self.outside, out)
        self.assertIn("Worktrees: 1 of 1 work", out)
        self.assertIn(self.outside, git(self.store, "worktree", "list"))

    def test_the_caller_may_stand_in_the_folder(self):
        self.everything()
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.shop)
        self.applied(".", "../store")
        self.assertEqual(os.getcwd(), self.store)

    def test_a_second_rename_waits_for_the_first(self):
        self.everything()
        env = dict(os.environ, PYTHONPATH=os.path.dirname(os.path.dirname(os.path.abspath(rename.__file__))))
        argv = [sys.executable, "-c", "import sys; from orchlib import cli; sys.exit(cli.main(sys.argv[1:]))",
                "rename", self.shop, "store", "--apply"]
        os.makedirs(os.path.join(self.data, "backups"))
        with rename.TaskLock(os.path.join(self.data, "backups")):
            procs = [subprocess.Popen(argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) for _ in range(2)]
            with self.assertRaises(subprocess.TimeoutExpired):
                procs[0].wait(timeout=2)
            self.assertTrue(os.path.isdir(self.shop))
        outs = sorted((p.communicate(timeout=60)[0].decode("utf-8"), p.returncode) for p in procs)
        self.assertEqual([code for _, code in outs], [0, 0], outs)
        self.assertEqual(sorted("Nothing left to do." in out for out, _ in outs), [False, True])


class Clean(Apply):
    def renamed(self):
        """A renamed project whose session still runs: a link at the folder and one at its chat folder."""
        self.shop = self.project()
        self.store = os.path.join(self.projects, "store")
        self.old_chat = self.chat(self.shop)
        write(os.path.join(self.old_chat, CALLER + ".jsonl"), json.dumps({"cwd": self.shop}) + "\n")
        self.session(os.getpid(), CALLER, self.shop)
        self.applied(self.shop, "store")
        self.assertEqual(self.links(), [True, True])

    def links(self):
        return [os.path.islink(self.shop), os.path.islink(self.old_chat)]

    def now_live(self, sid, cwd):
        """The one live session."""
        self.session(os.getpid(), sid, cwd)

    def ended(self):
        self.now_live(OTHER, self.tmp)

    def cleaned(self):
        code, out, err = self.run_cli("--clean")
        self.assertEqual((code, err), (0, ""))
        return out

    def daily(self):
        out = []
        self.assertEqual(prune.auto_run(mounts=["/"], out=out.append), 0)
        return "\n".join(out)

    def test_both_links_stay_while_the_session_lives_and_go_after_it_ends(self):
        self.renamed()
        self.assertEqual(self.cleaned(), "")
        self.assertNotIn("Removed", self.daily())
        self.assertEqual(self.links(), [True, True])
        self.ended()
        self.assertEqual(self.cleaned().count("Removed the link"), 2)
        self.assertEqual(self.links(), [False, False])
        self.assertTrue(os.path.isdir(self.store) and os.listdir(os.path.dirname(self.old_chat)))
        self.assertEqual(self.cleaned(), "")

    def test_the_session_id_or_a_folder_in_the_project_keeps_them(self):
        self.renamed()
        for sid, cwd in ((CALLER, self.store), (OTHER, self.shop), (OTHER, os.path.join(self.shop, "src"))):
            self.now_live(sid, cwd)
            self.assertEqual(self.cleaned(), "", cwd)
            self.assertEqual(self.links(), [True, True], cwd)
        self.now_live(OTHER, self.shop + "-next")
        self.cleaned()
        self.assertEqual(self.links(), [False, False])

    def test_every_record_of_a_link_counts(self):
        self.renamed()
        folder, record = self.record()
        for link in record["links"]:
            link["sessions"] = ["00000000-0000-4000-8000-000000000003"]
        later = os.path.join(self.data, "backups", "rename-99990101T000000Z")
        os.makedirs(later)
        write(os.path.join(later, "rename.json"), json.dumps(record))
        for sid in (CALLER, "00000000-0000-4000-8000-000000000003"):
            self.now_live(sid, self.tmp)
            self.assertEqual(self.cleaned(), "")
            self.assertEqual(self.links(), [True, True])

    def test_only_a_link_to_the_recorded_target_goes(self):
        self.renamed()
        self.ended()
        os.unlink(self.shop)
        os.makedirs(self.shop)
        os.unlink(self.old_chat)
        os.symlink(self.tmp, self.old_chat)
        self.assertEqual(self.cleaned(), "")
        self.assertTrue(os.path.isdir(self.shop) and not os.path.islink(self.shop))
        self.assertEqual(os.readlink(self.old_chat), self.tmp)

    def test_an_unreadable_registry_keeps_them(self):
        self.renamed()
        write(os.path.join(self.claude, "sessions", "%d.json" % os.getpid()), "not json")
        self.assertIn("cannot be read", self.cleaned())
        self.assertEqual(self.links(), [True, True])

    def test_the_daily_run_cleans_also_with_the_prune_switched_off(self):
        payload = {"hook_event_name": "SessionStart"}
        write(os.path.join(self.data, "settings.json"), json.dumps({"artifact_autoprune": "off"}))
        spawned = []
        self.assertFalse(prune.auto_trigger(payload, spawn=lambda: spawned.append(1)))     # no link, nothing to do
        self.renamed()
        self.ended()
        if sys.platform == "darwin" or sys.platform.startswith("linux"):
            self.assertTrue(prune.auto_trigger(payload, spawn=lambda: spawned.append(1)))
        out = self.daily()
        self.assertIn("Removed the link", out)
        self.assertIn("artifact_autoprune is off", out)
        self.assertEqual(self.links(), [False, False])

    def test_quiet_without_links_and_nothing_from_a_development_copy(self):
        self.assertEqual(self.cleaned(), "")
        self.assertFalse(os.path.exists(os.path.join(self.data, "backups")))
        self.renamed()
        self.ended()
        del os.environ["ORCH_CLAUDE_HOME"]
        code, _, err = self.run_cli("--clean")
        self.assertEqual(code, 1)
        self.assertIn("development copy", err)
        rename.clean()
        self.assertEqual(self.links(), [True, True])
        self.assertEqual([self.run_cli(*argv)[0] for argv in (("--clean", self.shop), (self.shop,), ())], [1, 1, 1])


class OtherDocs(Apply):
    def test_docs_of_other_projects_that_name_the_old_one_are_listed_and_left(self):
        shop = self.project()
        store = os.path.join(self.data, "docs")
        write(os.path.join(store, "shop", "CLAUDE.md"), "see ~/Projects/shop/src and shop/login\n")
        os.symlink(os.path.join(store, "shop"), os.path.join(shop, ".agent"))
        write(os.path.join(store, "cart", "CLAUDE.md"), "see ~/Projects/shop/src\n")
        write(os.path.join(store, "pay", "docs", "notes.md"), "after shop/login.\n")
        write(os.path.join(store, "web", "CLAUDE.md"), "see ~/Projects/shop-web and shop-web/login\n")
        others = [os.path.join(store, n) for n in ("cart", "pay", "web")]
        before = [tree_hash(p) for p in others]
        out = self.applied(shop, "store")
        line = next(line for line in out.split("\n") if "outside this project's own entry" in line)
        self.assertEqual(sorted(line.split("changed: ")[1].rstrip(".").split(", ")),
                         sorted(rename.tilde(os.path.join(store, *p)) for p in
                                (("cart", "CLAUDE.md"), ("pay", "docs", "notes.md"))))
        self.assertIn("Leftovers: none", out)
        self.assertEqual([tree_hash(p) for p in others], before)
        self.assertEqual(read(os.path.join(store, "store", "CLAUDE.md")), "see ~/Projects/store/src and store/login\n")


class Warnings(Apply):
    def test_a_chat_folder_name_that_would_be_too_long_is_left_and_named(self):
        shop = self.project()
        chat = self.chat(shop)
        out = self.applied(shop, "s" * rename.ENCODED_LIMIT)
        self.assertIn("the new name is too long for this tool to make: %s" % os.path.basename(chat), out)
        self.assertTrue(os.path.isdir(chat))
        self.assertEqual(os.listdir(os.path.dirname(chat)), [os.path.basename(chat)])

    def test_a_failing_rebuild_is_a_warning_and_not_a_failed_run(self):
        shop = self.project()
        write(os.path.join(self.tasks, "shop", "lessons", "2026-01-01-note.md"), "# Note\n- status: open\n")
        with mock.patch.object(rename.lessons, "write_index", side_effect=OSError("boom")), \
                mock.patch.object(rename.taskmap, "build", side_effect=OSError("boom")):
            code, out, err = self.run_cli(shop, "store", "--apply")
        self.assertEqual(code, 0, out + err)
        self.assertIn("LESSONS.md not regenerated: boom", err)
        self.assertIn("map pages not built: boom", err)
        self.assertIn("Done.", out)

    def test_a_running_usage_wait_is_to_be_started_again(self):
        shop = self.project()
        with mock.patch.object(rename.usage, "wait_armed", lambda state, key: 1 if key == "shop__login" else None):
            out = self.applied(shop, "store")
        self.assertIn("Start `orch usage wait` again for: store/login.", out)

    def test_an_escaped_spelling_of_a_non_ascii_name_is_said_in_the_preview(self):
        shop = self.project("caf\u00e9")
        write(os.path.join(self.data, "deps", "deps.json"), json.dumps({"v": 1, "repos": {shop: {}}}) + "\n")
        self.assertNotIn("\\uXXXX", self.run_cli(shop, "bistro")[1])      # that file's writer escapes again
        write(os.path.join(self.tasks, "caf\u00e9", "login", "journal.jsonl"),
              '{"note": "see caf\\u00e9/login"}\n')
        code, out, _ = self.run_cli(shop, "bistro")
        self.assertEqual(code, 0, out)
        self.assertIn("swapping the names back writes the letters themselves there", out)


if __name__ == "__main__":
    unittest.main()
