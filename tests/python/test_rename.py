"""orch rename: what the preview finds, what it refuses, and which text it would change. Invented names only; every
root (orch data, Claude's folder, home) is in a temp folder."""
import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "plugin", "bin"))

from orchlib import cli, rename  # noqa: E402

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
               GIT_COMMITTER_EMAIL="t@example.com", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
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
        git(path, "init", "-q", "-b", "main")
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
              json.dumps({"v": 1, "old": shop, "new": store, "moves": [], "links": []}))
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

    def test_apply_is_not_built_yet(self):
        shop = self.project()
        before = tree_hash(self.tmp)
        code, _, err = self.run_cli(shop, "store", "--apply")
        self.assertEqual((code, before), (1, tree_hash(self.tmp)))
        self.assertIn("not built yet", err)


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
        git(inner, "init", "-q", "-b", "main")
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


if __name__ == "__main__":
    unittest.main()
