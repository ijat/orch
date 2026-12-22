"""orch docs store verbs: layout, name resolution, adopt/add/link, status, commit. Temp store and temp repos only."""
import contextlib
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
import shexec

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "plugin", "bin"))

from orchlib import cli, docs  # noqa: E402

LAUNCHER = os.path.join(os.path.dirname(os.path.dirname(HERE)), "plugin", "bin", "orch")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="orch-docs-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.store = os.path.join(self.tmp, "store")
        gitconfig = os.path.join(self.tmp, "gitconfig")
        with open(gitconfig, "w", encoding="utf-8", newline="\n") as fh:   # a private global config: the machine's own hooks never see the temp repos
            fh.write("[user]\n\tname = T\n\temail = t@example.invalid\n[init]\n\tdefaultBranch = main\n")
        self.data = os.path.join(self.tmp, "data")
        self.env = {"HOME": os.path.join(self.tmp, "home"), "GIT_CONFIG_GLOBAL": gitconfig, "GIT_CONFIG_NOSYSTEM": "1",
                    "AGENTDOCS_STORE": self.store, "ORCH_NO_INDEX": "1", "ORCH_DATA": self.data,
                    "AGENTDOCS_ALLOW": "0", "CLAUDECODE": "1"}   # the hooks check inside Claude Code; a case outside sets None
        os.makedirs(self.env["HOME"])

    def private(self, name, *lines):
        d = os.path.join(self.data, "private")
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, name)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(lines) + "\n")
        return path

    def sh(self, cwd, *argv, env=None, stdin=None, timeout=None):
        """Run a command with the isolated env (a None value unsets that variable); returns the CompletedProcess (no
        assertion)."""
        e = dict(os.environ)
        e.update(self.env)
        e.update(env or {})
        e = {k: v for k, v in e.items() if v is not None}
        return subprocess.run(shexec.argv(argv), cwd=cwd, capture_output=True, encoding="utf-8", errors="replace", env=e, input=stdin, timeout=timeout)

    def git(self, cwd, *args, outside=False):
        """git with the isolated env; outside=True runs it outside Claude Code (the hooks only chain: set-up commits
        under a hook that re-enters the shim, which inside Claude Code on Windows is refused)."""
        env = dict(os.environ)
        env.update(self.env)
        if outside:
            env.pop("CLAUDECODE", None)
        res = subprocess.run(["git", "-C", cwd] + list(args), capture_output=True, encoding="utf-8", errors="replace", env=env)
        self.assertEqual(res.returncode, 0, "git %r: %s" % (args, res.stderr))
        return res.stdout

    def repo(self, name, origin=None, files=None, commit=True):
        d = os.path.normpath(os.path.join(self.tmp, name))
        os.makedirs(d)
        self.git(d, "init", "-q", "-b", "main")
        if origin:
            self.git(d, "remote", "add", "origin", origin)
        for rel, text in (files or {"README.md": "x\n"}).items():
            p = os.path.join(d, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
        if commit:
            self.git(d, "add", "-A")
            self.git(d, "commit", "-q", "-m", "first", outside=True)
        return d

    def docs(self, cwd, *argv, env=None):
        out, err = io.StringIO(), io.StringIO()
        full = dict(self.env)
        full.update(env or {})
        with mock.patch.dict(os.environ, full, clear=False), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            rc = cli.main(["docs"] + (["-C", cwd] if cwd else []) + list(argv))
        return rc, out.getvalue(), err.getvalue()

    def ok(self, cwd, *argv):
        rc, out, err = self.docs(cwd, *argv)
        self.assertEqual(rc, 0, "argv=%r\nstdout=%s\nstderr=%s" % (argv, out, err))
        return out

    def excludes(self, repo):
        with open(os.path.join(repo, ".git", "info", "exclude"), encoding="utf-8") as fh:
            return fh.read().split("\n")


class TestRoundTrip(Base):
    def test_init_adopt_link_round_trip(self):
        r = self.repo("proj", "git@github.com:Own/Proj.git")
        self.ok(r, "init")
        entry = os.path.join(self.store, "proj")
        self.assertEqual(shexec.readlink(os.path.join(r, ".agent")), entry)
        with open(os.path.join(entry, ".origin"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "git@github.com:Own/Proj.git\n")
        self.assertEqual(os.path.getsize(os.path.join(entry, ".links")), 0)
        self.assertEqual(self.git(self.store, "config", "agentdocs.allow").strip(), "true")
        self.assertEqual(self.git(self.store, "symbolic-ref", "--short", "HEAD").strip(), "main")

        os.makedirs(os.path.join(r, "docs"))
        with open(os.path.join(r, "docs", "notes.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("secret\n")
        with open(os.path.join(r, "CLAUDE.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("rules\n")
        self.ok(r, "adopt", "CLAUDE.md", "./docs/notes.md/")
        self.assertEqual(shexec.readlink(os.path.join(r, "CLAUDE.md")), ".agent/CLAUDE.md")
        self.assertEqual(shexec.readlink(os.path.join(r, "docs", "notes.md")), "../.agent/docs/notes.md")
        with open(os.path.join(r, "docs", "notes.md"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "secret\n")
        with open(os.path.join(entry, ".links"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "CLAUDE.md\ndocs/notes.md\n")
        self.assertIn("/CLAUDE.md", self.excludes(r))
        self.assertIn("/docs/notes.md", self.excludes(r))
        self.assertIn("/.agent", self.excludes(r))
        # adopting again does not duplicate entries
        out = self.ok(r, "adopt", "CLAUDE.md")
        self.assertIn("already a link", out)
        with open(os.path.join(entry, ".links"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "CLAUDE.md\ndocs/notes.md\n")
        self.assertEqual(self.excludes(r).count("/CLAUDE.md"), 1)

        # a fresh checkout: link recreates .agent and the links; a real file is never replaced
        fresh = self.repo("fresh", "https://github.com/own/proj/")
        out = self.ok(fresh, "link")
        self.assertEqual(shexec.readlink(os.path.join(fresh, ".agent")), entry)
        self.assertEqual(shexec.readlink(os.path.join(fresh, "docs", "notes.md")), "../.agent/docs/notes.md")
        self.assertIn("linked CLAUDE.md", out)
        os.unlink(os.path.join(fresh, "CLAUDE.md"))
        with open(os.path.join(fresh, "CLAUDE.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("mine\n")
        out = self.ok(fresh, "link")
        self.assertIn("not replaced", out)
        self.assertFalse(os.path.islink(os.path.join(fresh, "CLAUDE.md")))

        out = self.ok(r, "status")
        self.assertIn("  ok      CLAUDE.md", out)
        os.unlink(os.path.join(entry, "docs", "notes.md"))
        self.assertIn("  BROKEN  docs/notes.md", self.ok(r, "status"))
        os.unlink(os.path.join(r, "docs", "notes.md"))
        self.assertIn("  MISSING docs/notes.md", self.ok(r, "status"))

    def test_adopt_of_a_tracked_file_untracks_it(self):
        r = self.repo("tr", files={"README.md": "x\n", "STATE.md": "s\n"})
        self.assertIn("STATE.md", self.git(r, "ls-files"))
        out = self.ok(r, "status")
        self.assertIn("private paths still tracked:", out)
        self.assertIn("  STATE.md", out)
        self.ok(r, "adopt", "STATE.md")
        self.assertNotIn("STATE.md", self.git(r, "ls-files"))
        self.assertIn("D  STATE.md", self.git(r, "status", "--short"))
        self.assertTrue(os.path.islink(os.path.join(r, "STATE.md")))
        self.assertNotIn("still tracked", self.ok(r, "status").replace("(none)", ""))

    def test_adopt_skips_and_refuses(self):
        r = self.repo("sk")
        out = self.ok(r, "adopt", "nothere.md")
        self.assertIn("does not exist, skipped", out)
        entry = os.path.join(self.store, "sk")
        os.makedirs(os.path.join(entry, "x"))
        with open(os.path.join(entry, "x", "a.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("in store\n")
        os.makedirs(os.path.join(r, "x"))
        with open(os.path.join(r, "x", "a.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("in repo\n")
        rc, out, err = self.docs(r, "adopt", "x/a.md")
        self.assertEqual(rc, 1)
        self.assertIn("already exists in the store", err)
        with open(os.path.join(r, "x", "a.md"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "in repo\n")
        rc, out, err = self.docs(r, "adopt", "../outside")
        self.assertEqual(rc, 1)

    def test_add_links_a_file_already_in_the_store(self):
        r = self.repo("ad")
        self.ok(r, "init")
        entry = os.path.join(self.store, "ad")
        os.makedirs(os.path.join(entry, "docs"))
        with open(os.path.join(entry, "docs", "STATE.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("s\n")
        self.ok(r, "add", "docs/STATE.md")
        self.assertEqual(shexec.readlink(os.path.join(r, "docs", "STATE.md")), "../.agent/docs/STATE.md")
        with open(os.path.join(entry, ".links"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "docs/STATE.md\n")
        self.assertIn("/docs/STATE.md", self.excludes(r))
        self.ok(r, "add", "docs/STATE.md")      # idempotent
        with open(os.path.join(entry, ".links"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "docs/STATE.md\n")
        rc, out, err = self.docs(r, "add", "docs/nope.md")
        self.assertEqual(rc, 1)
        self.assertIn("not in the store", out)


class TestNames(Base):
    def test_nested_worktree_links_claude_and_agents_md(self):
        r = self.repo("nest")
        self.ok(r, "init")
        entry = os.path.join(self.store, "nest")
        os.makedirs(os.path.join(entry, "docs"))
        linked = ("CLAUDE.md", "AGENTS.md", "docs/STATE.md")
        for rel in linked:
            with open(os.path.join(entry, rel), "w", encoding="utf-8", newline="\n") as fh:
                fh.write("x\n")
        with open(os.path.join(entry, ".links"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("".join(rel + "\n" for rel in linked))
        wt = os.path.join(r, ".claude", "worktrees", "wt")
        self.git(r, "worktree", "add", "-q", "-b", "wt", wt)
        out = self.ok(wt, "link")
        self.assertEqual(shexec.readlink(os.path.join(wt, ".agent")), entry)
        for rel in linked:
            path = os.path.join(wt, rel)
            self.assertTrue(os.path.islink(path), rel)
            self.assertEqual(os.path.realpath(path), os.path.realpath(os.path.join(entry, rel)), rel)
            self.assertIn("linked %s" % rel, out)
        self.assertEqual(self.git(wt, "status", "--porcelain"), "")   # the links are excluded
        # a real file already there is never replaced
        own = os.path.join(r, ".claude", "worktrees", "own")
        self.git(r, "worktree", "add", "-q", "-b", "own", own)
        with open(os.path.join(own, "AGENTS.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("mine\n")
        out = self.ok(own, "link")
        self.assertIn("AGENTS.md exists as a real file; not replaced", out)
        self.assertFalse(os.path.islink(os.path.join(own, "AGENTS.md")))
        with open(os.path.join(own, "AGENTS.md"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "mine\n")
        # a worktree outside the main checkout gets all of them
        far = os.path.join(self.tmp, "far-wt")
        self.git(r, "worktree", "add", "-q", "-b", "far", far)
        self.ok(far, "link")
        self.assertTrue(os.path.islink(os.path.join(far, "CLAUDE.md")))
        self.assertIn("  ok      docs/STATE.md", self.ok(wt, "status"))
        # the links do not block a plain (non-forcing) removal
        self.git(r, "worktree", "remove", wt)
        if os.name == "nt":    # Git for Windows leaves a junction behind, and never follows it
            self.assertEqual(os.listdir(wt), [".agent"])
        else:
            self.assertFalse(os.path.lexists(wt))
        self.assertTrue(os.path.isfile(os.path.join(entry, "CLAUDE.md")))

    def test_name_by_origin_from_a_clone_in_another_dir(self):
        a = self.repo("alpha", "git@github.com:Own/Thing.git")
        self.ok(a, "init")
        b = self.repo("other-dir-name", "https://GitHub.com/own/thing")
        self.assertEqual(docs.resolve_entry(b, self.store)[0], "alpha")
        c = self.repo("unrelated", "https://github.com/own/else")
        self.assertEqual(docs.resolve_entry(c, self.store)[0], "unrelated")
        self.assertEqual(docs.resolve_entry(a, self.store)[0], "alpha")
        # an .agent link in the main checkout names the entry for a worktree
        wt = os.path.join(self.tmp, "wt-of-alpha")
        self.git(a, "worktree", "add", "-q", "-b", "w2", wt)
        self.assertEqual(docs.resolve_entry(wt, self.store)[0], "alpha")

    def test_norm_url(self):
        for u in ("git@github.com:o/r.git", "https://github.com/o/R.git", "ssh://git@github.com/o/r/",
                  "http://github.com/o/r"):
            self.assertEqual(docs.norm_url(u), "github.com/o/r", u)

    def test_init_refuses_a_foreign_origin_and_a_real_agent_file(self):
        a = self.repo("one", "git@github.com:own/one.git")
        self.ok(a, "init")
        b = self.repo("one-too", "git@github.com:own/different.git")
        rc, out, err = self.docs(b, "init", "--name", "one")
        self.assertEqual(rc, 1)
        self.assertIn("belongs to git@github.com:own/one.git", err)
        # the same repo under another spelling of its URL is not refused (compared normalised, as resolve_entry matches it)
        c = self.repo("one-https", "https://github.com/Own/one")
        self.assertEqual(docs.resolve_entry(c, self.store)[0], "one")
        self.ok(c, "init")
        self.assertEqual(shexec.readlink(os.path.join(c, ".agent")), os.path.join(self.store, "one"))
        self.assertFalse(os.path.lexists(os.path.join(b, ".agent")))
        c = self.repo("two")
        os.mkdir(os.path.join(c, ".agent"))
        rc, out, err = self.docs(c, "init")
        self.assertEqual(rc, 1)
        self.assertIn("not a symlink", err)
        rc, out, err = self.docs(c, "init", "--name", "../x")
        self.assertEqual(rc, 1)


class TestIdentity(Base):
    """Which store entry is a checkout's: the .agent link, an equal origin, the recorded folder (.home), and the bare folder name only when neither side knows anything else."""

    def write(self, root, rel, text):
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        return p

    def entry(self, name):
        return os.path.join(self.store, name)

    def home(self, name):
        return slurp(os.path.join(self.entry(name), ".home"))

    def first_repo(self, name="work/api", origin=None):
        a = self.repo(name, origin)
        self.write(a, "CLAUDE.md", "WORK rules\n")
        self.ok(a, "adopt", "CLAUDE.md")
        return a

    def assert_refused_everywhere(self, b):
        """init, adopt, add change nothing and exit 1; link and status leave the checkout alone."""
        before = tree_state(self.entry("api"))
        self.write(b, "notes.md", "client\n")
        for argv in (["init"], ["adopt", "notes.md"], ["add", "CLAUDE.md"]):
            rc, out, err = self.docs(b, *argv)
            self.assertEqual(rc, 1, argv)
            self.assertIn("'api'", err, argv)
            self.assertIn("init --name api", err, argv)
            self.assertIn("init --name <", err, argv)
        self.assertIn("'api'", self.ok(b, "link"))
        out = self.ok(b, "status")
        self.assertIn("another repo's", out)
        self.assertIn("init --name api", out)
        self.assertFalse(os.path.lexists(os.path.join(b, ".agent")))
        self.assertFalse(os.path.lexists(os.path.join(b, "CLAUDE.md")))
        self.assertEqual(slurp(os.path.join(b, "notes.md")), "client\n")
        self.assertEqual(tree_state(self.entry("api")), before)

    def test_a_same_named_repo_with_another_origin_is_refused(self):
        self.first_repo(origin="git@example.com:work/api.git")
        self.assert_refused_everywhere(self.repo("client/api", "git@example.com:client/api.git"))

    def test_a_same_named_repo_without_an_origin_is_refused(self):
        self.first_repo(origin="git@example.com:work/api.git")
        self.assert_refused_everywhere(self.repo("client/api"))

    def test_without_any_origin_the_second_repo_is_refused_once_the_first_has_a_home(self):
        a = self.first_repo()
        self.assertEqual(self.home("api"), a + "\n")
        self.assert_refused_everywhere(self.repo("client/api"))

    def test_a_repo_without_an_origin_finds_its_entry_again_by_its_folder(self):
        r = self.repo("solo")
        self.ok(r, "init")
        self.assertEqual(self.home("solo"), r + "\n")
        os.unlink(os.path.join(r, ".agent"))
        self.ok(r, "link")
        self.assertEqual(shexec.readlink(os.path.join(r, ".agent")), self.entry("solo"))

    def test_an_entry_that_records_nothing_resolves_by_name_and_gains_a_home(self):
        r = self.repo("old")
        self.ok(r, "init")                      # an entry in the shell tool's layout: files and .links only
        os.unlink(os.path.join(r, ".agent"))
        os.unlink(os.path.join(self.entry("old"), ".home"))
        self.write(self.entry("old"), "CLAUDE.md", "rules\n")
        self.write(self.entry("old"), ".links", "CLAUDE.md\n")
        self.ok(r, "link")
        self.assertTrue(os.path.islink(os.path.join(r, "CLAUDE.md")))
        self.assertEqual(self.home("old"), r + "\n")
        # with a remote the name alone is not enough for such an entry
        os.unlink(os.path.join(self.entry("old"), ".home"))
        other = self.repo("elsewhere/old", "git@example.com:x/old.git")
        self.assertIn("records no", self.ok(other, "link"))
        self.assertFalse(os.path.lexists(os.path.join(other, ".agent")))

    def test_an_entry_named_by_hand_is_found_again_by_its_folder(self):
        r = self.repo("named")
        self.ok(r, "init")
        self.ok(r, "init", "--name", "chosen")
        os.unlink(os.path.join(r, ".agent"))
        self.ok(r, "link")
        self.assertEqual(shexec.readlink(os.path.join(r, ".agent")), self.entry("chosen"))

    def test_a_moved_checkout_records_its_new_folder(self):
        r = self.repo("before")
        self.ok(r, "init")
        moved = os.path.join(self.tmp, "after")
        os.rename(r, moved)
        self.ok(moved, "link")
        self.assertEqual(shexec.readlink(os.path.join(moved, ".agent")), self.entry("before"))
        self.assertEqual(self.home("before"), moved + "\n")

    def test_a_link_to_a_recorded_entry_fills_in_the_origin_once(self):
        r = self.repo("late")
        self.ok(r, "init")
        self.assertFalse(os.path.exists(os.path.join(self.entry("late"), ".origin")))
        self.git(r, "remote", "add", "origin", "git@example.com:me/late.git")
        os.unlink(os.path.join(r, ".agent"))
        self.ok(r, "link")
        self.assertEqual(slurp(os.path.join(self.entry("late"), ".origin")), "git@example.com:me/late.git\n")

    def test_a_claim_is_refused_only_when_both_origins_are_known_and_differ(self):
        a = self.first_repo(origin="git@example.com:work/api.git")
        b = self.repo("client/api", "git@example.com:client/api.git")
        rc, out, err = self.docs(b, "init", "--name", "api")
        self.assertEqual(rc, 1)
        self.assertIn(os.path.join(self.entry("api"), ".origin"), err)
        c = self.repo("third/api")               # no remote: the claim is the user's to make
        self.ok(c, "init", "--name", "api")
        self.assertEqual(self.home("api"), c + "\n")
        self.assertEqual(slurp(os.path.join(self.entry("api"), ".origin")), "git@example.com:work/api.git\n")
        self.assertTrue(os.path.isdir(a))

    def test_a_link_to_an_entry_of_another_origin_warns_is_followed_and_keeps_its_identity(self):
        a = self.first_repo(origin="git@example.com:work/api.git")
        self.git(a, "remote", "set-url", "origin", "git@example.com:moved/api.git")
        os.unlink(os.path.join(a, "CLAUDE.md"))
        os.unlink(os.path.join(self.entry("api"), ".home"))
        for argv in (["link"], ["status"]):
            out = self.ok(a, *argv)
            self.assertEqual(out.count("warning:"), 1, out)
            self.assertIn("work/api", out)
        self.assertTrue(os.path.islink(os.path.join(a, "CLAUDE.md")))
        self.write(a, "notes.md", "n\n")
        out = self.ok(a, "adopt", "notes.md")                 # a verb that writes into the entry says it too
        self.assertEqual(out.count("warning:"), 1, out)
        self.assertIn("work/api", out)
        os.unlink(os.path.join(a, "notes.md"))
        out = self.ok(a, "add", "notes.md")
        self.assertEqual(out.count("warning:"), 1, out)
        self.assertIn("work/api", out)
        self.assertTrue(os.path.islink(os.path.join(a, "notes.md")))
        self.assertEqual(slurp(os.path.join(self.entry("api"), ".origin")), "git@example.com:work/api.git\n")
        self.assertFalse(os.path.exists(os.path.join(self.entry("api"), ".home")))

    def test_submodules_are_named_after_their_own_folders(self):
        lib = self.repo("lib")
        sup = self.repo("super")
        for rel in ("libs/one", "libs/two"):
            self.git(sup, "-c", "protocol.file.allow=always", "submodule", "--quiet", "add", lib, rel)
        one, two = os.path.join(sup, "libs", "one"), os.path.join(sup, "libs", "two")
        for d in (one, two):
            self.git(d, "remote", "remove", "origin")     # both clones of one library: the folders tell them apart
        self.write(one, "CLAUDE.md", "one rules\n")
        self.ok(one, "adopt", "CLAUDE.md")
        self.assertIn("no store entry 'two'", self.ok(two, "link"))
        self.ok(two, "init")
        self.assertEqual(shexec.readlink(os.path.join(two, ".agent")), self.entry("two"))
        self.assertEqual(self.home("one"), one + "\n")
        wt = os.path.join(self.tmp, "wt-of-one")
        self.git(one, "worktree", "add", "-q", "-b", "w", wt)
        self.ok(wt, "link")
        self.assertEqual(shexec.readlink(os.path.join(wt, ".agent")), self.entry("one"))

    def test_bare_repositories_side_by_side_stay_apart(self):
        seed = self.repo("seed")
        trees = []
        for name in ("a", "b"):
            bare = os.path.join(self.tmp, "bares", name + ".git")
            self.git(self.tmp, "clone", "-q", "--bare", seed, bare)
            self.git(bare, "remote", "remove", "origin")
            trees.append(os.path.join(self.tmp, "trees", name))
            self.git(bare, "worktree", "add", "-q", "-b", "t", trees[-1])
        self.ok(trees[0], "init")
        self.assertEqual(shexec.readlink(os.path.join(trees[0], ".agent")), self.entry("bares"))
        self.assertIn("belongs to", self.ok(trees[1], "link"))
        self.assertFalse(os.path.lexists(os.path.join(trees[1], ".agent")))

    def test_the_post_checkout_hook_leaves_a_foreign_repo_untouched(self):
        self.first_repo(origin="git@example.com:work/api.git")
        b = self.repo("client/api", "git@example.com:client/api.git")
        before = tree_state(self.entry("api"))
        res = self.sh(b, sys.executable, LAUNCHER, "docs", "hook", "post-checkout", "0" * 40, "0" * 40, "1")   # git runs a hook in the checkout
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(sorted(os.listdir(b)), [".git", "README.md"])
        self.assertEqual(tree_state(self.entry("api")), before)

    def test_adopt_reads_a_path_from_the_callers_folder(self):
        r = self.repo("sub")
        self.write(r, "CLAUDE.md", "root\n")
        self.write(r, "pkg/CLAUDE.md", "pkg\n")
        os.makedirs(os.path.join(r, "bare"))
        rc, out, err = self.docs(os.path.join(r, "bare"), "adopt", "CLAUDE.md")
        self.assertEqual(rc, 1)
        self.assertIn("orch docs -C %s adopt CLAUDE.md" % shlex.quote(r), err)
        self.assertFalse(os.path.islink(os.path.join(r, "CLAUDE.md")))
        self.ok(os.path.join(r, "pkg"), "adopt", "CLAUDE.md")
        self.assertEqual(shexec.readlink(os.path.join(r, "pkg", "CLAUDE.md")), "../.agent/pkg/CLAUDE.md")
        self.assertFalse(os.path.islink(os.path.join(r, "CLAUDE.md")))
        self.ok(os.path.join(r, "pkg"), "adopt", "../CLAUDE.md")
        self.assertEqual(shexec.readlink(os.path.join(r, "CLAUDE.md")), ".agent/CLAUDE.md")
        rc, out, err = self.docs(os.path.join(r, "pkg"), "adopt", "../../x.md")
        self.assertEqual(rc, 1)
        self.assertIn("not a path inside the repo", err)

    def test_adopt_and_add_take_an_absolute_path_through_a_link_to_the_checkout(self):
        r = self.repo("real/abs")
        os.symlink(os.path.join(self.tmp, "real"), os.path.join(self.tmp, "via"))
        self.write(r, "docs/a.md", "a\n")
        self.ok(r, "adopt", os.path.join(self.tmp, "via", "abs", "docs", "a.md"))
        self.assertTrue(os.path.islink(os.path.join(r, "docs", "a.md")))
        os.unlink(os.path.join(r, "docs", "a.md"))
        self.ok(r, "add", os.path.join(self.tmp, "via", "abs", "docs", "a.md"))
        self.assertTrue(os.path.islink(os.path.join(r, "docs", "a.md")))
        if os.name == "nt":
            os.makedirs(os.path.join(r, "docs"), exist_ok=True)
            self.write(r, "docs/b.md", "b\n")
            self.ok(r, "adopt", "docs\\b.md")

    def test_windows_separators_are_read_as_folder_separators(self):
        r = self.repo("win")
        with mock.patch.object(os, "sep", "\\"):
            self.assertEqual(docs.clean_path(r, "docs\\b.md", "pkg/"), "pkg/docs/b.md")
            self.assertEqual(docs.clean_path(r, "..\\b.md", "pkg/"), "b.md")

    def test_add_reads_a_path_from_the_callers_folder(self):
        r = self.repo("adds")
        self.ok(r, "init")
        self.write(self.entry("adds"), "STATE.md", "s\n")
        os.makedirs(os.path.join(r, "pkg"))
        rc, out, err = self.docs(os.path.join(r, "pkg"), "add", "STATE.md")
        self.assertEqual(rc, 1)
        self.assertIn("add STATE.md", err)
        self.assertFalse(os.path.lexists(os.path.join(r, "STATE.md")))
        self.ok(os.path.join(r, "pkg"), "add", "../STATE.md")
        self.assertTrue(os.path.islink(os.path.join(r, "STATE.md")))


class TestStore(Base):
    def test_commit_and_list_and_migrated(self):
        r = self.repo("cm", "git@github.com:own/cm.git")
        self.ok(r, "init")
        out = self.ok(r, "commit", "-m", "register cm")
        self.assertIn("register cm", out)
        self.assertIn("store clean", self.ok(r, "commit"))
        self.assertIn("cm", self.ok(r, "list"))
        self.assertIn("git@github.com:own/cm.git", self.ok(r, "list"))
        self.git(r, "config", "agentdocs.mode", "warn")
        self.ok(r, "migrated")
        res = subprocess.run(["git", "-C", r, "config", "agentdocs.mode"], capture_output=True, encoding="utf-8", errors="replace",
                             env=dict(os.environ, **self.env))
        self.assertNotEqual(res.returncode, 0)
        self.ok(r, "migrated")      # already unset: still ok

    def test_status_without_a_store_entry(self):
        r = self.repo("no")
        out = self.ok(r, "status")
        self.assertIn("(none)", out)
        self.assertIn(".agent: missing", out)
        self.assertIn("no store entry", self.ok(r, "link"))

    def test_outside_a_repo(self):
        d = os.path.join(self.tmp, "plain")
        os.makedirs(d)
        rc, out, err = self.docs(d, "status")
        self.assertEqual(rc, 1)
        self.assertIn("not in a git repo", err)

    def test_extends_an_entry_made_by_the_shell_tool(self):
        tool = shutil.which("agent-docs")
        if not tool:
            self.skipTest("the shell tool is not installed here")
        r = self.repo("legacy", "git@github.com:own/legacy.git")
        with open(os.path.join(r, "CLAUDE.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("old\n")
        env = dict(os.environ, **self.env)
        for argv in (["init"], ["adopt", "CLAUDE.md"]):
            res = subprocess.run(shexec.argv([tool] + argv), cwd=r, capture_output=True, encoding="utf-8", errors="replace", env=env)
            self.assertEqual(res.returncode, 0, res.stderr)
        entry = os.path.join(self.store, "legacy")
        # a fresh clone is linked by orch, and orch's own adopt extends the same entry
        fresh = self.repo("legacy-clone", "https://github.com/own/legacy.git")
        self.ok(fresh, "link")
        self.assertEqual(shexec.readlink(os.path.join(fresh, "CLAUDE.md")), ".agent/CLAUDE.md")
        with open(os.path.join(fresh, "extra.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("e\n")
        self.ok(fresh, "adopt", "extra.md")
        with open(os.path.join(entry, ".links"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "CLAUDE.md\nextra.md\n")
        # the shell tool reads what orch wrote
        res = subprocess.run(shexec.argv([tool, "status"]), cwd=fresh, capture_output=True, encoding="utf-8", errors="replace", env=env)
        self.assertIn("ok      extra.md", res.stdout)


PRIV = "zqprivatezq"     # a synthetic private string; the real list is never read by tests


def shq(path):
    """A path as one sh word; `/` on Windows (Git's sh reads C:/x)."""
    return shlex.quote(path.replace("\\", "/") if os.name == "nt" else path)


def slurp(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def commit(test, repo, rel, text, msg="c", allow=False):
    p = os.path.join(repo, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    test.git(repo, "add", "--", rel)
    if allow:   # a commit past the pre-commit shim, to build history the push check then sees
        res = test.sh(repo, "git", "commit", "-q", "-m", msg, env={"AGENTDOCS_ALLOW": "1"})
        test.assertEqual(res.returncode, 0, res.stderr)
    else:
        test.git(repo, "commit", "-q", "-m", msg)


class TestCommitHidden(Base):
    """A global gitignore that hides agent docs, as on a real machine: commit still saves the Markdown and names the rest."""

    def setUp(self):
        Base.setUp(self)
        ignore = os.path.join(self.tmp, "gitignore_global")
        with open(ignore, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(".DS_Store\n**/.claude/settings.local.json\nCLAUDE.md\nCLAUDE.local.md\nAGENTS.md\nGEMINI.md\n/.agent\n.claude/\n")
        self.git(self.tmp, "config", "--global", "core.excludesFile", ignore.replace("\\", "/"))
        self.ok(self.repo("hid"), "init")
        self.entry = os.path.join(self.store, "hid")

    def put(self, rel, text="x\n"):
        p = os.path.join(self.entry, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)

    def commit(self):
        return self.ok(self.tmp, "commit")

    def test_hidden_markdown_is_saved_and_the_rest_named(self):
        odd = [".claude/skills/a [1] \u00fc.MD"] + ([] if os.name == "nt" else [".claude/:odd.md"])
        for rel in ["CLAUDE.md", ".claude/settings.json", ".claude/hooks/x.sh", ".claude/.DS_Store", ".claude/Thumbs.db"] + odd:
            self.put(rel)
        out = self.commit()
        tracked = self.git(self.store, "-c", "core.quotePath=false", "ls-files", "-z").split("\0")
        for rel in ["CLAUDE.md"] + odd:
            self.assertIn("hid/" + rel, tracked)
        for rel in (".claude/settings.json", ".claude/hooks/x.sh", ".claude/.DS_Store"):
            self.assertNotIn("hid/" + rel, tracked)
        line = [ln for ln in out.split("\n") if "not saved" in ln]
        self.assertEqual(len(line), 1, out)
        self.assertIn("2 files not saved", line[0])
        self.assertIn("hid/.claude/settings.json", line[0])
        self.assertIn("hid/.claude/hooks/x.sh", line[0])
        self.assertNotIn("DS_Store", out)
        self.assertNotIn("Thumbs", out)
        again = self.commit()
        self.assertEqual(again.split("\n")[0], "orch docs: store clean")
        self.assertIn("2 files not saved", again)

    def test_only_five_names_are_printed(self):
        for n in range(7):
            self.put(".claude/s%d.sh" % n)
        out = self.commit()
        self.assertIn("7 files not saved", out)
        self.assertEqual(out.count(".sh"), 5, out)

    def test_a_folders_own_ignore_wins_and_a_deleted_hidden_file_is_committed(self):
        self.put("sub/.gitignore", "private.md\n")
        self.put("sub/private.md")
        self.put("CLAUDE.md")
        out = self.commit()
        self.assertNotIn("hid/sub/private.md", self.git(self.store, "ls-files"))
        self.assertIn("1 file not saved", out)
        self.assertIn("hid/sub/private.md", out)
        os.unlink(os.path.join(self.entry, "CLAUDE.md"))
        self.commit()
        self.assertNotIn("hid/CLAUDE.md", self.git(self.store, "ls-files"))

    def test_a_refusing_hook_fails_the_commit_with_its_message(self):
        hook = os.path.join(self.store, ".git", "hooks", "pre-commit")
        with open(hook, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("#!/bin/sh\necho no-thanks >&2\nexit 1\n")
        os.chmod(hook, 0o755)
        self.put("CLAUDE.md")
        rc, out, err = self.docs(self.tmp, "commit")
        self.assertEqual(rc, 1)
        self.assertIn("no-thanks", err)


class TestCheck(Base):
    def stage(self, repo, rel, text):
        p = os.path.join(repo, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        self.git(repo, "add", "--", rel)

    def test_clean_and_usage(self):
        r = self.repo("ck")
        self.stage(r, "src/a.txt", "hello\n")
        rc, out, err = self.docs(r, "check", "staged")
        self.assertEqual((rc, err), (0, ""))
        for argv in ((), ("bogus",), ("range",), ("tree", "--", "-x"), ("tree", "a", "b")):
            self.assertEqual(self.docs(r, "check", *argv)[0], 2, argv)

    def test_staged_path_is_blocked_and_the_advice_names_orch(self):
        r = self.repo("ck")
        self.stage(r, "CLAUDE.md", "rules\n")
        self.stage(r, "docs/STATE.md", "s\n")
        self.stage(r, "src/ok.txt", "fine\n")
        rc, out, err = self.docs(r, "check", "staged")
        self.assertEqual(rc, 1)
        self.assertIn("    CLAUDE.md", err)
        self.assertIn("    docs/STATE.md", err)
        self.assertNotIn("src/ok.txt", err)
        self.assertIn("orch docs adopt", err)
        self.assertNotIn("agent-docs", err)

    def test_content_check_needs_the_private_list_and_looks_at_added_lines_only(self):
        r = self.repo("ck", files={"README.md": "old %s1\n" % PRIV})
        self.stage(r, "src/a.txt", "has %s2 here\n" % PRIV)
        self.assertEqual(self.docs(r, "check", "staged")[0], 0)      # no list: content check off, path check on
        self.private("agent-docs-deny-content.txt", "# comment", "", PRIV + "[0-9]")
        rc, out, err = self.docs(r, "check", "staged")
        self.assertEqual(rc, 1)
        self.assertIn("    src/a.txt:has %s2 here" % PRIV, err)
        # a line already in HEAD that the commit does not touch is not reported
        self.git(r, "reset", "-q")
        with open(os.path.join(r, "README.md"), "a", encoding="utf-8", newline="\n") as fh:
            fh.write("new clean line\n")
        self.git(r, "add", "README.md")
        self.assertEqual(self.docs(r, "check", "staged")[0], 0)

    def test_allow_switches(self):
        r = self.repo("ck")
        self.private("agent-docs-deny-content.txt", PRIV)
        self.stage(r, "CLAUDE.md", "x\n")
        self.stage(r, "n.txt", "a %s b\n" % PRIV)
        self.assertEqual(self.docs(r, "check", "staged")[0], 1)
        rc, out, err = self.docs(r, "check", "staged", env={"AGENTDOCS_ALLOW": "1"})
        self.assertEqual(rc, 0)
        self.assertIn("AGENTDOCS_ALLOW=1, skipped", err)
        self.git(r, "config", "agentdocs.allowPath", "^CLAUDE\\.md$")
        rc, out, err = self.docs(r, "check", "staged")
        self.assertEqual(rc, 1)
        self.assertNotIn("    CLAUDE.md", err)
        self.git(r, "config", "agentdocs.allowContent", "^n\\.txt:")
        self.assertEqual(self.docs(r, "check", "staged")[0], 0)
        self.git(r, "config", "--unset-all", "agentdocs.allowPath")
        self.git(r, "config", "--unset-all", "agentdocs.allowContent")
        self.git(r, "config", "agentdocs.mode", "warn")
        rc, out, err = self.docs(r, "check", "staged")
        self.assertEqual(rc, 0)
        self.assertIn("agentdocs.mode=warn: not blocked", err)
        self.git(r, "config", "--unset", "agentdocs.mode")
        self.git(r, "config", "--bool", "agentdocs.allow", "true")
        self.assertEqual(self.docs(r, "check", "staged"), (0, "", ""))

    def test_output_is_capped(self):
        r = self.repo("ck")
        self.private("agent-docs-deny-content.txt", PRIV)
        for i in range(35):
            self.stage(r, "notes/handoff-%02d.md" % i, "%s %s\n" % (PRIV, "x" * 300))
        rc, out, err = self.docs(r, "check", "staged")
        self.assertEqual(rc, 1)
        lines = [ln for ln in err.split("\n") if ln.startswith("    ")]
        self.assertEqual(len(lines), 60)
        self.assertTrue(all(len(ln) <= 4 + 200 for ln in lines))

    def test_a_list_that_does_not_compile_fails_closed(self):
        r = self.repo("ck")
        self.private("agent-docs-deny-content.txt", "(unclosed")
        self.stage(r, "a.txt", "x\n")
        rc, out, err = self.docs(r, "check", "staged")
        self.assertEqual(rc, 2)
        self.assertNotIn("unclosed", err)       # a private list's content is never echoed

    def test_a_type_change_symlink_to_file_is_checked(self):
        r = self.repo("ty")
        if os.name == "nt":   # Git for Windows inits with core.symlinks=false: a link would be staged as a plain file
            self.git(r, "config", "core.symlinks", "true")
        self.private("agent-docs-deny-content.txt", PRIV)
        base = self.git(r, "rev-parse", "HEAD").strip()
        os.makedirs(os.path.join(r, "docs"))
        os.symlink("../README.md", os.path.join(r, "docs", "STATE.md"))
        os.symlink("README.md", os.path.join(r, "n.txt"))
        self.git(r, "add", "docs/STATE.md", "n.txt")
        self.git(r, "commit", "-q", "-m", "links")      # no hook is installed here: the links are tracked
        for rel, text in (("docs/STATE.md", "state\n"), ("n.txt", "a %s b\n" % PRIV)):
            os.unlink(os.path.join(r, rel))
            with open(os.path.join(r, rel), "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
        self.git(r, "add", "docs/STATE.md", "n.txt")
        self.assertIn("T\tdocs/STATE.md", self.git(r, "diff", "--cached", "--name-status"))
        rc, out, err = self.docs(r, "check", "staged")
        self.assertEqual(rc, 1)
        self.assertIn("    docs/STATE.md", err)                       # the path check sees the typechange
        self.assertIn("    n.txt:a %s b" % PRIV, err)                 # and the content check reads the new file's lines
        self.git(r, "commit", "-q", "-m", "now files")
        rc, out, err = self.docs(r, "check", "range", "--", "HEAD~1..HEAD")
        self.assertEqual(rc, 1)
        self.assertIn("    docs/STATE.md", err)
        self.assertIn("    n.txt:a %s b" % PRIV, err)
        rc, out, err = self.docs(r, "check", "range", "--", base + "..HEAD~1")            # the symlink commit alone
        self.assertEqual(rc, 1)
        self.assertIn("    docs/STATE.md", err)
        self.assertNotIn(PRIV, err)

    def test_range_and_tree(self):
        r = self.repo("ck")
        self.private("agent-docs-deny-content.txt", PRIV)
        base = self.git(r, "rev-parse", "HEAD").strip()
        commit(self, r, "AGENTS.md", "a\n", "one")
        commit(self, r, "src/x.txt", "%s tail\n" % PRIV, "two")
        rc, out, err = self.docs(r, "check", "range", "--", base + "..HEAD")
        self.assertEqual(rc, 1)
        self.assertIn("    AGENTS.md", err)
        self.assertIn("    src/x.txt:%s tail" % PRIV, err)
        self.assertEqual(self.docs(r, "check", "range", "--", base + "..HEAD~2")[0], 0)
        rc, out, err = self.docs(r, "check", "tree")
        self.assertEqual(rc, 1)
        self.assertIn("    AGENTS.md", err)
        self.assertIn("    src/x.txt:%s tail" % PRIV, err)
        self.assertEqual(self.docs(r, "check", "tree", base)[0], 0)
        self.git(r, "config", "agentdocs.allowContent", "^src/")
        rc, out, err = self.docs(r, "check", "tree")
        self.assertNotIn("src/x.txt", err)

    def test_tree_works_in_a_bare_mirror_with_only_git_dir_set(self):
        r = self.repo("src-repo")
        self.private("agent-docs-deny-content.txt", PRIV)
        commit(self, r, "CLAUDE.md", "r\n")
        commit(self, r, "a/b.txt", "%s z\n" % PRIV)
        mirror = os.path.join(self.tmp, "mirror.git")
        self.git(self.tmp, "clone", "-q", "--bare", r, mirror)
        elsewhere = os.path.join(self.tmp, "elsewhere")
        os.makedirs(elsewhere)
        for gd in (mirror, "mirror.git"):
            cwd = elsewhere if gd == mirror else self.tmp
            res = self.sh(cwd, LAUNCHER, "docs", "check", "tree", "HEAD", env={"GIT_DIR": gd})
            self.assertEqual(res.returncode, 1, res.stderr)
            self.assertIn("    CLAUDE.md", res.stderr)
            self.assertIn("    a/b.txt:%s z" % PRIV, res.stderr)
        rc, out, err = self.docs(None, "check", "tree", "HEAD", env={"GIT_DIR": mirror, "AGENTDOCS_ALLOW": "1"})
        self.assertEqual(rc, 0)

    def test_same_exit_code_as_the_shell_tool(self):
        tool = shutil.which("agent-docs-check")
        if not tool:
            self.skipTest("the shell tool is not installed here")
        content = self.private("agent-docs-deny-content.txt", PRIV + "[0-9]")

        def both(repo, *argv, env=None):
            ours = self.docs(repo, "check", *argv, env=env)
            theirs = self.sh(repo, tool, *argv, env=dict({"AGENTDOCS_DENY_CONTENT": content}, **(env or {})))
            self.assertEqual(ours[0], theirs.returncode, "argv=%r orch=%r shell=%r" % (argv, ours[2], theirs.stderr))
            ind = lambda t: sorted(ln for ln in t.split("\n") if ln.startswith("    "))
            self.assertEqual(ind(ours[2]), ind(theirs.stderr))
            return ours[0]

        r = self.repo("eq")
        self.assertEqual(both(r, "staged"), 0)
        self.git(r, "config", "agentdocs.allowPath", "^$")      # a pattern that matches no path: still blocked below
        self.git(r, "config", "--unset-all", "agentdocs.allowPath")
        p = os.path.join(r, "CLAUDE.md")
        with open(p, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("x\n")
        self.git(r, "add", "CLAUDE.md")
        self.assertEqual(both(r, "staged"), 1)
        self.git(r, "config", "agentdocs.allowPath", "^CLAUDE\\.md$")
        self.assertEqual(both(r, "staged"), 0)
        self.git(r, "config", "--unset-all", "agentdocs.allowPath")
        with open(os.path.join(r, "s.txt"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("one\ntwo %s3 three\n" % PRIV)
        self.git(r, "add", "s.txt")
        self.assertEqual(both(r, "staged"), 1)
        self.git(r, "config", "agentdocs.allowContent", "^s\\.txt:two")
        self.git(r, "config", "agentdocs.allowPath", "CLAUDE")
        self.assertEqual(both(r, "staged"), 0)
        self.git(r, "config", "--unset-all", "agentdocs.allowContent")
        self.git(r, "config", "--unset-all", "agentdocs.allowPath")
        self.git(r, "config", "agentdocs.mode", "warn")
        self.assertEqual(both(r, "staged"), 0)
        self.git(r, "config", "--unset", "agentdocs.mode")
        self.assertEqual(both(r, "staged", env={"AGENTDOCS_ALLOW": "1"}), 0)
        self.git(r, "commit", "-q", "-m", "c")
        self.assertEqual(both(r, "range", "HEAD"), 1)
        self.assertEqual(both(r, "tree", "HEAD"), 1)
        self.assertEqual(both(r, "bogus"), 2)
        self.assertEqual(both(r, "range"), 2)
        self.git(r, "config", "--bool", "agentdocs.allow", "true")
        self.assertEqual(both(r, "tree", "HEAD"), 0)


class TestHooks(Base):
    def install(self, repo, *extra, orch_bin=LAUNCHER):
        """Install the shims with an explicit launcher (a shim runs the path written into it, never one from the env)."""
        return self.sh(repo, LAUNCHER, "docs", "install-hooks", "--orch-bin", orch_bin, *extra)

    def test_install_writes_idempotent_shims_and_refuses_foreign_hooks(self):
        r = self.repo("ih")
        hooks = os.path.join(r, ".git", "hooks")
        res = self.install(r)
        self.assertEqual(res.returncode, 0, res.stderr)
        for name in docs.FORWARD_HOOKS:     # the repo's own dir needs no forwarders
            self.assertFalse(os.path.lexists(os.path.join(hooks, name)), name)
        for name in docs.CHECK_HOOKS:
            path = os.path.join(hooks, name)
            self.assertTrue(os.access(path, os.X_OK))
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
            self.assertEqual(text.split("\n")[:2], ["#!/bin/sh", "# orch docs hook"])
            self.assertIn('exec "$ORCH" docs hook %s "$@"' % name, text)
            self.assertIn("ORCH=%s\n" % shlex.quote(LAUNCHER), text)             # the launcher is written into the shim
            self.assertIn("unset PYTHONPATH PYTHONHOME PYTHONSTARTUP", text)
            self.assertNotIn("ORCH_BIN", text)
            if name != "post-checkout":
                self.assertIn("ORCH_DOCS_PRIVATE=%s exec" % shlex.quote(os.path.join(self.data, "private")), text)
        before = {n: slurp(os.path.join(hooks, n)) for n in docs.CHECK_HOOKS}
        res = self.install(r)
        self.assertIn("already installed", res.stdout)
        self.assertEqual(before, {n: slurp(os.path.join(hooks, n)) for n in docs.CHECK_HOOKS})

        r2 = self.repo("ih2")
        own = os.path.join(r2, ".git", "hooks", "pre-push")
        with open(own, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("#!/bin/sh\necho own\n")
        os.chmod(own, 0o755)
        res = self.install(r2)
        self.assertEqual(res.returncode, 1)
        self.assertIn("not an orch hook", res.stderr)
        self.assertIn("starting with '#!/bin/sh'", res.stderr)
        self.assertFalse(os.path.exists(os.path.join(r2, ".git", "hooks", "pre-commit")))   # nothing written
        res = self.install(r2, "--chain-existing")
        self.assertEqual(res.returncode, 0, res.stderr)
        with open(own + ".pre-orch", encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "#!/bin/sh\necho own\n")
        self.assertTrue(docs.is_shim(own))
        self.assertEqual(self.install(r2, "--chain-existing").returncode, 0)

        custom = os.path.join(self.tmp, "hookdir")
        res = self.sh(self.tmp, LAUNCHER, "docs", "install-hooks", "--orch-bin", LAUNCHER, "--dir", custom)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(sorted(os.listdir(custom)), sorted(docs.HOOK_NAMES))
        for name in docs.FORWARD_HOOKS:     # a forwarder never starts orch
            text = slurp(os.path.join(custom, name))
            self.assertEqual(text.split("\n")[:2], ["#!/bin/sh", "# orch docs hook"])
            self.assertNotIn("ORCH", text.replace("ORCH_HOOK_CHAIN", ""))
            self.assertNotIn("CLAUDECODE", text)

    def test_commit_is_blocked_by_the_pre_commit_shim(self):
        r = self.repo("pc")
        self.assertEqual(self.install(r).returncode, 0)
        with open(os.path.join(r, "CLAUDE.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("rules\n")
        self.git(r, "add", "CLAUDE.md")
        res = self.sh(r, "git", "commit", "-q", "-m", "x")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("    CLAUDE.md", res.stderr)
        self.assertEqual(self.git(r, "rev-list", "--count", "HEAD").strip(), "1")
        res = self.sh(r, "git", "commit", "-q", "-m", "x", env={"AGENTDOCS_ALLOW": "1"})
        self.assertEqual(res.returncode, 0, res.stderr)
        # the staged diff is readable inside the hook: a private string in added content blocks too
        self.private("agent-docs-deny-content.txt", PRIV)
        with open(os.path.join(r, "leak.txt"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("a %s b\n" % PRIV)
        self.git(r, "add", "leak.txt")
        res = self.sh(r, "git", "commit", "-q", "-m", "z")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("    leak.txt:a %s b" % PRIV, res.stderr)
        self.git(r, "reset", "-q", "leak.txt")
        os.unlink(os.path.join(r, "leak.txt"))
        # a clean commit passes through
        with open(os.path.join(r, "ok.txt"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("ok\n")
        self.git(r, "add", "ok.txt")
        self.assertEqual(self.sh(r, "git", "commit", "-q", "-m", "y").returncode, 0)

    def test_the_committing_environment_cannot_redirect_the_shim_or_the_lists(self):
        r = self.repo("tr")
        self.private("agent-docs-deny-content.txt", PRIV)
        self.assertEqual(self.install(r).returncode, 0)      # the shims bake the launcher and this private dir
        other = os.path.join(self.tmp, "elsewhere")
        os.makedirs(other)
        fake = os.path.join(self.tmp, "fake-orch")
        with open(fake, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("#!/bin/sh\nexit 0\n")
        os.chmod(fake, 0o755)
        with open(os.path.join(r, "leak.txt"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("a %s b\n" % PRIV)
        self.git(r, "add", "leak.txt")
        for env in ({"ORCH_BIN": fake}, {"ORCH_DATA": other}, {"ORCH_DIR": other}, {"ORCH_DOCS_PRIVATE": other},
                    {"HOME": other}, {"PYTHONPATH": other},
                    {"ORCH_BIN": "/usr/bin/true", "ORCH_DATA": other, "ORCH_DOCS_PRIVATE": "/nonexistent"}):
            res = self.sh(r, "git", "commit", "-q", "-m", "x", env=env)
            self.assertNotEqual(res.returncode, 0, env)
            self.assertIn("    leak.txt:a %s b" % PRIV, res.stderr)
        # and a CLAUDE.md is refused the same way
        self.git(r, "reset", "-q", "leak.txt")
        with open(os.path.join(r, "CLAUDE.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("rules\n")
        self.git(r, "add", "CLAUDE.md")
        self.assertNotEqual(self.sh(r, "git", "commit", "-q", "-m", "x", env={"ORCH_BIN": fake}).returncode, 0)

    def test_commit_chains_to_the_repo_hook_and_never_to_itself(self):
        r = self.repo("ch")
        own = os.path.join(r, ".git", "hooks", "pre-commit")
        marker = os.path.join(self.tmp, "ran")
        with open(own, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("#!/bin/sh\necho ran > %s\nexit 1\n" % shq(marker))
        os.chmod(own, 0o755)
        self.assertEqual(self.install(r, "--chain-existing").returncode, 0)
        with open(os.path.join(r, "ok.txt"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("ok\n")
        self.git(r, "add", "ok.txt")
        res = self.sh(r, "git", "commit", "-q", "-m", "y")
        self.assertNotEqual(res.returncode, 0)          # the chained hook said no
        self.assertTrue(os.path.exists(marker), res.stderr)
        # a shim alone (the default dir holds the shim itself) does not loop
        r2 = self.repo("ch2")
        self.assertEqual(self.install(r2).returncode, 0)
        self.git(r2, "commit", "-q", "--allow-empty", "-m", "e")

    def test_push_is_blocked_for_a_commit_holding_agent_docs(self):
        r = self.repo("pp")
        bare = os.path.join(self.tmp, "remote.git")
        self.git(self.tmp, "init", "-q", "--bare", "-b", "main", bare)
        self.git(r, "remote", "add", "origin", bare)
        commit(self, r, "CLAUDE.md", "rules\n", "agent doc")
        self.assertEqual(self.install(r).returncode, 0)
        res = self.sh(r, "git", "push", "-q", "origin", "main")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("    CLAUDE.md", res.stderr)
        self.assertIn("Nothing was pushed", res.stderr)
        self.assertEqual(self.git(bare, "for-each-ref").strip(), "")
        # a new branch with only clean commits (the dirty one is already on the remote): allowed
        res = self.sh(r, "git", "push", "-q", "origin", "main", env={"AGENTDOCS_ALLOW": "1"})
        self.assertEqual(res.returncode, 0, res.stderr)
        self.git(r, "checkout", "-q", "-b", "feature")
        commit(self, r, "src/ok.txt", "ok\n", "clean")
        res = self.sh(r, "git", "push", "-q", "origin", "feature")
        self.assertEqual(res.returncode, 0, res.stderr)
        commit(self, r, "AGENTS.md", "a\n", "dirty again", allow=True)
        res = self.sh(r, "git", "push", "-q", "origin", "feature")
        self.assertNotEqual(res.returncode, 0)
        # deleting a ref is not checked
        res = self.sh(r, "git", "push", "-q", "origin", ":feature")
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_push_passes_stdin_to_the_repo_hook_and_refuses_a_hook_that_cannot_run(self):
        r = self.repo("ps")
        bare = os.path.join(self.tmp, "remote2.git")
        self.git(self.tmp, "init", "-q", "--bare", "-b", "main", bare)
        self.git(r, "remote", "add", "origin", bare)
        own = os.path.join(r, ".git", "hooks", "pre-push")
        seen = os.path.join(self.tmp, "stdin.txt")
        with open(own, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("#!/bin/sh\ncat > %s\necho \"$1\" >> %s\n" % (shq(seen), shq(seen)))
        os.chmod(own, 0o755)
        self.assertEqual(self.install(r, "--chain-existing").returncode, 0)
        res = self.sh(r, "git", "push", "-q", "origin", "main")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(os.path.exists(seen), res.stderr)
        with open(seen, encoding="utf-8") as fh:
            lines = fh.read().split("\n")
        self.assertTrue(lines[0].startswith("refs/heads/main "), lines[0])
        self.assertEqual(lines[1], "origin")
        if os.name == "nt":     # no execute bit there (git runs any hook file): a directory is present but not runnable
            os.unlink(own + ".pre-orch")
            os.mkdir(own + ".pre-orch")
        else:
            os.chmod(own + ".pre-orch", 0o644)   # present but not runnable
        commit(self, r, "src/n.txt", "n\n", "more")
        res = self.sh(r, "git", "push", "-q", "origin", "main")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("can't run", res.stderr)

    def test_post_checkout_links_a_new_worktree(self):
        r = self.repo("pw", "git@github.com:own/pw.git")
        self.ok(r, "init")
        entry = os.path.join(self.store, "pw")
        os.makedirs(os.path.join(entry, "docs"))
        with open(os.path.join(entry, "docs", "STATE.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("s\n")
        with open(os.path.join(entry, ".links"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("docs/STATE.md\n")
        self.assertEqual(self.install(r).returncode, 0)
        far = os.path.join(self.tmp, "far")
        res = self.sh(r, "git", "worktree", "add", "-q", "-b", "far", far)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(shexec.readlink(os.path.join(far, ".agent")), entry)
        self.assertTrue(os.path.islink(os.path.join(far, "docs", "STATE.md")))

    def test_shim_without_orch_warns_and_allows_inside_and_outside_claude(self):
        r = self.repo("no")
        self.assertEqual(self.install(r, orch_bin=os.path.join(self.tmp, "missing")).returncode, 0)
        gitdir = os.path.dirname(shutil.which("git"))
        tools = [os.path.dirname(shexec.SH)] if os.name == "nt" else ["/usr/bin", "/bin"]   # sh and coreutils
        env = {"PATH": os.pathsep.join([gitdir] + tools)}
        self.assertIsNone(shutil.which("orch", path=env["PATH"]))
        for claude in ("1", None):     # a CLAUDE.md the check would refuse goes in: orch is not there to run it
            with open(os.path.join(r, "CLAUDE.md"), "w", encoding="utf-8", newline="\n") as fh:
                fh.write("rules %s\n" % claude)
            self.git(r, "add", "CLAUDE.md")
            env["CLAUDECODE"] = claude
            res = self.sh(r, "git", "commit", "-q", "-m", "y", env=env)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(res.stderr.count(docs.MISSING_ORCH), 1 if claude else 0, res.stderr)
            res = self.sh(r, "git", "checkout", "-q", "-b", "other-%s" % claude, env=env)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.git(r, "checkout", "-q", "main")
            self.git(r, "commit", "-q", "--allow-empty", "-m", "next")
        self.assertEqual(self.git(r, "rev-list", "--count", "HEAD").strip(), "5")

    def own_hook(self, r, name, body):
        path = os.path.join(r, ".git", "hooks", name)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("#!/bin/sh\n" + body)
        os.chmod(path, 0o755)

    def test_shim_with_a_launcher_that_cannot_start_python_warns_and_chains_inside_claude(self):
        """F1: the launcher file exists but finds no Python (it exits 127): D2 says warn and allow, and the repo's own
        hook still runs once. Asked with the launcher's probe before the exec, never by catching a 127 afterwards."""
        r = self.repo("np")
        stub = os.path.join(self.tmp, "no-python-orch")
        with open(stub, "w", encoding="utf-8", newline="\n") as fh:
            fh.write('#!/bin/sh\necho "$@" >> %s\necho "orch: no working Python 3.9+ found" >&2\nexit 127\n'
                     % shlex.quote(os.path.join(self.tmp, "stub.log")))
        os.chmod(stub, 0o755)
        self.assertEqual(self.install(r, orch_bin=stub).returncode, 0)
        log = os.path.join(self.tmp, "ran.log")
        self.own_hook(r, "pre-commit.pre-orch", "echo own >> %s\n" % shlex.quote(log))
        # the repo's own hook sits behind the shim as a .pre-orch (what --chain-existing leaves)
        for claude, want in (("1", 1), (None, 0)):
            if os.path.exists(log):
                os.unlink(log)
            res = self.sh(r, "git", "commit", "-q", "--allow-empty", "-m", "b%s" % claude, env={"CLAUDECODE": claude})
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(res.stderr.count(docs.UNRUNNABLE_ORCH), want, res.stderr)
            self.assertEqual(slurp(log).split(), ["own"], "the chained hook runs once, %s" % claude)
        self.assertEqual(slurp(os.path.join(self.tmp, "stub.log")).split(), [docs.LAUNCHER_PROBE])    # asked once, never run

    def test_a_launcher_older_than_the_probe_still_runs_the_check_inside_claude(self):
        """F8: only the probe's 127 means "no Python". A launcher that predates the probe starts Python and rejects the
        flag (1 or 2): the shim runs the check through it, as before, instead of skipping it with the no-Python line."""
        for rc in (1, 2):
            r = self.repo("old%d" % rc)
            stub, log = os.path.join(self.tmp, "old-orch-%d" % rc), os.path.join(self.tmp, "old-%d.log" % rc)
            with open(stub, "w", encoding="utf-8", newline="\n") as fh:
                fh.write('#!/bin/sh\necho "$1" >> %s\n[ "$1" = %s ] && exit %d\nexec %s "$@"\n'
                         % (shq(log), docs.LAUNCHER_PROBE, rc, shq(LAUNCHER)))
            os.chmod(stub, 0o755)
            self.assertEqual(self.install(r, orch_bin=stub).returncode, 0)
            with open(os.path.join(r, "CLAUDE.md"), "w", encoding="utf-8", newline="\n") as fh:
                fh.write("rules\n")
            self.git(r, "add", "CLAUDE.md")
            res = self.sh(r, "git", "commit", "-q", "-m", "x", env={"CLAUDECODE": "1"})
            self.assertNotEqual(res.returncode, 0, res.stderr)        # the check ran and refused the agent file
            self.assertNotIn(docs.UNRUNNABLE_ORCH, res.stderr)
            self.assertEqual(slurp(log).split(), [docs.LAUNCHER_PROBE, "docs"], rc)

    def test_a_chained_hook_with_another_shebang_runs_that_interpreter_inside_claude(self):
        """F2: on Windows the Python path ran the hook as `sh <hook>`, which ignores its `#!` line (a Python hook was read
        as shell commands). The hook runs through its own interpreter, with the arguments git gave."""
        r = self.repo("sb")
        self.assertEqual(self.install(r).returncode, 0)
        log = os.path.join(self.tmp, "py.log")
        interpreter = "/usr/bin/env python" if os.name == "nt" else sys.executable
        if os.name == "nt" and not shutil.which("python"):
            self.skipTest("no `python` on PATH for the hook's shebang")
        with open(os.path.join(r, ".git", "hooks", "post-checkout.pre-orch"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("#!%s\nimport sys\nwith open(%r, 'a') as f:\n    f.write('py %%d\\n' %% len(sys.argv[1:]))\n" % (interpreter, log))
        os.chmod(os.path.join(r, ".git", "hooks", "post-checkout.pre-orch"), 0o755)
        res = self.sh(r, "git", "checkout", "-q", "-b", "topic", env={"CLAUDECODE": "1"})
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(slurp(log).split("\n")[:1], ["py 3"], res.stderr)       # post-checkout: previous, new, flag

    def test_a_chained_hook_that_exits_127_fails_the_commit_once_inside_claude(self):
        """F1's pitfall: a 127 from the chained hook itself is the hook's answer, not "no Python": no second chain run."""
        r = self.repo("c127")
        self.assertEqual(self.install(r).returncode, 0)
        log = os.path.join(self.tmp, "ran.log")
        self.own_hook(r, "pre-commit.pre-orch", "echo own >> %s\nexit 127\n" % shlex.quote(log))
        res = self.sh(r, "git", "commit", "-q", "--allow-empty", "-m", "x", env={"CLAUDECODE": "1"})
        self.assertNotEqual(res.returncode, 0, res.stderr)
        self.assertEqual(slurp(log).split(), ["own"])
        self.assertNotIn(docs.UNRUNNABLE_ORCH, res.stderr)

    def global_hooks(self, name="gh"):
        """A global hooks dir (core.hooksPath in the temp global config) holding orch shims, as `orch docs enable` leaves it."""
        d = os.path.join(self.tmp, name)
        res = self.sh(self.tmp, LAUNCHER, "docs", "install-hooks", "--orch-bin", LAUNCHER, "--dir", d)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.git(self.tmp, "config", "--global", "core.hooksPath", d)
        return d

    def looping_pre_orch(self, hooks, log):
        """The hook that hung the first live commit: it finds the repo's hook with `git rev-parse --git-path` (under a
        global hooks dir that is the shim again) and compares it with itself only."""
        path = os.path.join(hooks, "pre-commit.pre-orch")
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write('#!/bin/sh\necho pre-orch >> %s\nrepo_hook="$(git rev-parse --git-path hooks/pre-commit)"\n'
                     '[ -x "$repo_hook" ] && [ "$repo_hook" != "$0" ] && exec "$repo_hook" "$@"\nexit 0\n' % shlex.quote(log))
        os.chmod(path, 0o755)

    def hook_temp_files(self):
        """Entries in the temp dir with the name the old re-entry marker used (this user's prefix)."""
        prefix = "orch-docs-hook-%d-" % os.getuid()
        return {n for n in os.listdir(tempfile.gettempdir()) if n.startswith(prefix)}

    def test_a_pre_orch_hook_that_calls_the_shim_again_neither_loops_nor_checks_twice(self):
        hooks = self.global_hooks()
        log = os.path.join(self.tmp, "ran.log")
        self.looping_pre_orch(hooks, log)
        r = self.repo("lp")
        own = os.path.join(r, ".git", "hooks", "pre-commit")
        with open(own, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("#!/bin/sh\necho repo-hook >> %s\n" % shlex.quote(log))
        os.chmod(own, 0o755)
        if os.path.exists(log):     # the repo's first commit already went through the hooks
            os.unlink(log)
        self.git(r, "config", "agentdocs.mode", "warn")       # the finding is reported on each check run, never blocks
        with open(os.path.join(r, "CLAUDE.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("rules\n")
        self.git(r, "add", "-f", "CLAUDE.md")
        if os.name == "nt":     # no process table: the re-entry is refused at the depth limit, naming the fix
            res = self.sh(r, "git", "commit", "-q", "-m", "x", timeout=60)
            self.assertNotEqual(res.returncode, 0, res.stderr)
            self.assertIn("pre-commit.pre-orch finds the repo's hook with `git rev-parse --git-path hooks/pre-commit`",
                          res.stderr)
            self.assertIn('"$(git rev-parse --git-common-dir)/hooks/pre-commit"', res.stderr)
            self.assertEqual(self.git(r, "rev-list", "--count", "HEAD").strip(), "1")
            return
        before = self.hook_temp_files()
        res = self.sh(r, "git", "commit", "-q", "-m", "x", timeout=60)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stderr.count("would enter this repo"), 1, res.stderr)     # the orch check ran once
        self.assertEqual(slurp(log).split(), ["pre-orch", "repo-hook"])                # each hook once
        self.assertEqual(self.git(r, "rev-list", "--count", "HEAD").strip(), "2")
        self.assertEqual(self.hook_temp_files() - before, set())                       # no marker files any more

    def forge_repo(self, name):
        """A repo with CLAUDE.md staged under global orch shims whose pre-commit.pre-orch calls the shim again."""
        hooks = self.global_hooks()
        self.looping_pre_orch(hooks, os.path.join(self.tmp, "ran.log"))
        r = self.repo(name)
        with open(os.path.join(r, "CLAUDE.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("rules\n")
        self.git(r, "add", "-f", "CLAUDE.md")
        return r

    def assert_refused(self, r, rc, err):
        """The commit in r was refused by the orch check (rc nonzero, the finding on stderr) and made nothing."""
        self.assertNotEqual(rc, 0, err)
        self.assertIn("    CLAUDE.md", err)
        self.assertEqual(self.git(r, "rev-list", "--count", "HEAD").strip(), "1")

    def test_the_old_marker_forge_gets_the_full_check(self):
        """S6/F7: a marker file plus the variable, written by the committer's own shell, is not believed."""
        r = self.forge_repo("fg")
        tmpdir = os.path.join(self.tmp, "tmpdir")
        os.makedirs(tmpdir)
        token = "ab" * 16
        line = ('printf "pre-commit %s" > "$TMPDIR/orch-docs-hook-$(id -u)-$$"; ORCH_DOCS_HOOK=$$:%s git commit -q -m x'
                % (token, token))
        res = self.sh(r, "sh", "-c", line, env={"TMPDIR": tmpdir}, timeout=60)
        self.assert_refused(r, res.returncode, res.stderr)
        for value in ("1:" + "0" * 32, "%d:%s" % (os.getpid(), "a" * 32), "1", "x:y", ""):
            res = self.sh(r, "git", "commit", "-q", "-m", "x", env={"ORCH_DOCS_HOOK": value}, timeout=60)
            self.assert_refused(r, res.returncode, res.stderr)

    def test_a_look_alike_ancestor_gets_the_full_check(self):
        r = self.forge_repo("la")
        py = os.path.realpath(sys.executable)
        # argv[0] made to read like the orch hook (ps shows the same text)
        res = self.sh(r, "bash", "-c", 'exec -a "%s %s docs hook pre-commit" bash -c "git commit -q -m x"'
                      % (py, LAUNCHER), timeout=60)
        self.assert_refused(r, res.returncode, res.stderr)
        # exactly the orch hook's argv, but the kernel runs bash, which runs the committer's BASH_ENV file first
        forge = os.path.join(self.tmp, "forge.sh")
        err, rc = os.path.join(self.tmp, "forge.err"), os.path.join(self.tmp, "forge.rc")
        with open(forge, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("git commit -q -m x 2>%s; echo $? > %s; exit 0\n" % (shlex.quote(err), shlex.quote(rc)))
        self.sh(r, "bash", LAUNCHER, "docs", "hook", "pre-commit", env={"BASH_ENV": forge}, timeout=60)
        self.assert_refused(r, int(slurp(rc)), slurp(err))

    def test_a_real_orch_hook_run_for_another_directory_does_not_skip_the_check(self):
        """The real launcher run as a hook in a scratch repo, whose own hook commits in the target repo."""
        self.global_hooks()
        r = self.repo("target")
        with open(os.path.join(r, "CLAUDE.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("rules\n")
        self.git(r, "add", "-f", "CLAUDE.md")
        s = self.repo("scratch")
        err, rc = os.path.join(self.tmp, "nested.err"), os.path.join(self.tmp, "nested.rc")
        own = os.path.join(s, ".git", "hooks", "pre-commit")
        with open(own, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("#!/bin/sh\ncd %s && git commit -q -m x 2>%s; echo $? > %s\n"
                     % (shlex.quote(r), shlex.quote(err), shlex.quote(rc)))
        os.chmod(own, 0o755)
        res = self.sh(s, LAUNCHER, "docs", "hook", "pre-commit", timeout=60)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assert_refused(r, int(slurp(rc)), slurp(err))

    def test_without_ps_the_check_runs_again_and_the_depth_limit_ends_the_loop(self):
        r = self.forge_repo("np")
        self.git(r, "config", "agentdocs.mode", "warn")
        env = {}
        if os.name != "nt":     # Windows has no process reader at all: its own PATH is already "without ps"
            bindir = os.path.join(self.tmp, "nops")
            os.makedirs(bindir)
            for tool in ("git", "python3", "id", "dirname", "basename", "cat"):
                found = shutil.which(tool)
                if found:
                    os.symlink(found, os.path.join(bindir, tool))
            self.assertIsNone(shutil.which("ps", path=bindir))
            env["PATH"] = bindir
        res = self.sh(r, "git", "commit", "-q", "-m", "x", env=env, timeout=60)
        self.assertNotEqual(res.returncode, 0, res.stderr)
        self.assertIn("hooks deep", res.stderr)
        self.assertEqual(res.stderr.count("would enter this repo"), docs.MAX_HOOK_DEPTH, res.stderr)  # checked each time
        self.assertEqual(self.git(r, "rev-list", "--count", "HEAD").strip(), "1")

    def test_a_depth_value_can_only_refuse(self):
        self.global_hooks()
        r = self.repo("dp")
        here = "pre-commit:" + os.path.realpath(r)
        for value, refused in (("3:" + here, True), ("99:" + here, True), ("99:pre-commit:" + self.tmp, False),
                               ("99:post-checkout:" + os.path.realpath(r), False), ("3", False), ("99", False),
                               ("-5:" + here, False), ("x:" + here, False), ("x", False), ("", False)):
            res = self.sh(r, "git", "commit", "-q", "--allow-empty", "-m", "x", env={docs.DEPTH_ENV: value}, timeout=60)
            self.assertEqual(res.returncode != 0, refused, (value, res.stderr))
            if refused:
                self.assertIn("hooks deep", res.stderr)

    def nested_commits(self, with_pre_orch, claude="1"):
        """F9: four repos under the global shims; each repo's own pre-commit commits in the next one (a clean
        environment for that repo, as a real hook must), so the commit in the first runs the hooks four levels deep."""
        hooks = self.global_hooks()
        log = os.path.join(self.tmp, "ran.log")
        if with_pre_orch:
            self.looping_pre_orch(hooks, log)
        repos = [self.repo("n%d" % i) for i in range(4)]
        for i, r in enumerate(repos):
            self.git(r, "config", "agentdocs.mode", "warn")     # each check reports CLAUDE.md once, never blocks
            with open(os.path.join(r, "CLAUDE.md"), "w", encoding="utf-8", newline="\n") as fh:
                fh.write("rules\n")
            self.git(r, "add", "-f", "CLAUDE.md")
            own = os.path.join(r, ".git", "hooks", "pre-commit")
            body = "#!/bin/sh\necho repo-hook-%d >> %s\n" % (i, shlex.quote(log))
            if i + 1 < len(repos):
                body += ("unset GIT_INDEX_FILE GIT_DIR GIT_WORK_TREE GIT_PREFIX\ncd %s && git commit -q -m nested\n"
                         % shlex.quote(repos[i + 1]))
            with open(own, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(body)
            os.chmod(own, 0o755)
        if os.path.exists(log):
            os.unlink(log)
        res = self.sh(repos[0], "git", "commit", "-q", "-m", "x", env={"CLAUDECODE": claude}, timeout=120)
        if with_pre_orch and claude and os.name == "nt":    # no process table: the --git-path shape is refused there
            self.assertNotEqual(res.returncode, 0, res.stderr)
            self.assertIn("git-common-dir", res.stderr)
            return
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertNotIn("refusing instead of looping", res.stderr)
        self.assertEqual(res.stderr.count("would enter this repo"), len(repos) if claude else 0, res.stderr)  # each once
        ran = slurp(log).split()
        self.assertEqual([w for w in ran if w.startswith("repo-hook")], ["repo-hook-%d" % i for i in range(4)])
        self.assertEqual(ran.count("pre-orch"), len(repos) if with_pre_orch else 0)
        for r in repos:
            self.assertEqual(self.git(r, "rev-list", "--count", "HEAD").strip(), "2")

    def test_a_repo_hook_committing_in_other_repos_is_never_refused_by_the_depth_limit(self):
        self.nested_commits(with_pre_orch=False)

    def test_a_repo_hook_committing_in_other_repos_under_a_re_entering_pre_orch(self):
        self.nested_commits(with_pre_orch=True)

    def test_a_repo_hook_that_keeps_calling_the_shim_is_refused_not_looped(self):
        """A recognised run passes the depth counter on unchanged; a repo hook that calls the global shim again is
        ended by the count of orch runs above it instead."""
        hooks = self.global_hooks()
        log = os.path.join(self.tmp, "ran.log")
        r = self.repo("rl")
        own = os.path.join(r, ".git", "hooks", "pre-commit")
        with open(own, "w", encoding="utf-8", newline="\n") as fh:
            fh.write('#!/bin/sh\necho repo-hook >> %s\nexec %s "$@"\n'
                     % (shlex.quote(log), shlex.quote(os.path.join(hooks, "pre-commit"))))
        os.chmod(own, 0o755)
        res = self.sh(r, "git", "commit", "-q", "--allow-empty", "-m", "x", timeout=60)
        self.assertNotEqual(res.returncode, 0, res.stderr)
        # Windows has no process reader: the depth counter ends the same loop there
        self.assertIn("hooks deep" if os.name == "nt" else "already above this one", res.stderr)
        self.assertEqual(slurp(log).split(), ["repo-hook"] * docs.MAX_HOOK_DEPTH)
        self.assertEqual(self.git(r, "rev-list", "--count", "HEAD").strip(), "1")

    def test_is_outer_hook_needs_the_same_interpreter_launcher_name_and_directory(self):
        me = ("/usr/bin/python3", ["python3", LAUNCHER, "docs", "hook", "pre-commit"], self.tmp)
        good = ("/usr/bin/python3", ["python3", LAUNCHER, "docs", "hook", "pre-commit"], self.tmp)
        self.assertTrue(docs.is_outer_hook(good, me, "pre-commit"))
        self.assertTrue(docs.is_outer_hook(("/usr/bin/python3", ["py", LAUNCHER, "docs", "hook", "pre-push", "o", "u"],
                                            self.tmp), me, "pre-push"))
        for info in (("/bin/bash", good[1], self.tmp),                                           # another program
                     (good[0], good[1], os.path.join(self.tmp, "..")),                          # another directory
                     (good[0], ["python3", LAUNCHER, "docs", "hook", "pre-push"], self.tmp),     # another hook
                     (good[0], ["python3", "orch", "docs", "hook", "pre-commit"], self.tmp),     # a relative launcher
                     (good[0], ["python3", "/x/orch", "docs", "hook", "pre-commit"], self.tmp),  # another launcher
                     (good[0], ["%s %s docs hook pre-commit" % (good[0], LAUNCHER)], self.tmp),  # one argv word
                     (good[0], ["python3", "-c", LAUNCHER, "docs", "hook", "pre-commit"], self.tmp)):
            self.assertFalse(docs.is_outer_hook(info, me, "pre-commit"), info)

    def test_process_info_reads_the_kernel_executable_and_exact_argv(self):
        me = docs.process_info(os.getpid())
        if me is None:
            self.skipTest("orch reads no process table here (Windows: the hook depth limit ends a loop instead; plan step 6, Revision 1)")
        self.assertEqual(os.path.realpath(me[2]), os.path.realpath(os.getcwd()))
        child = subprocess.Popen(["bash", "-c", 'exec -a "%s docs hook pre-commit" sleep 30' % LAUNCHER])
        self.addCleanup(lambda: (child.kill(), child.wait()))
        want = ["%s docs hook pre-commit" % LAUNCHER, "30"]
        deadline = time.monotonic() + 15       # bash must exec sleep first; under load that can take a while
        info = None
        while time.monotonic() < deadline:
            info = docs.process_info(child.pid)
            if info and info[1] == want and os.path.basename(info[0]) == "sleep":
                break
            time.sleep(0.05)
        else:
            self.fail("child never became sleep with the expected argv within 15 s; last info: %r" % (info,))
        self.assertEqual(info[1], ["%s docs hook pre-commit" % LAUNCHER, "30"])
        self.assertEqual(docs.ancestors()[0], os.getppid())

    def test_warning_only_for_a_kept_hook_that_uses_git_path(self):
        for body, warned in (('#!/bin/sh\nh="$(git rev-parse --git-path hooks/pre-commit)"\n', True),
                             ('#!/bin/sh\nh="$(git rev-parse --git-common-dir)/hooks/pre-commit"\n', False)):
            d = os.path.join(self.tmp, "w%d" % warned)
            os.makedirs(d)
            with open(os.path.join(d, "pre-commit"), "w", encoding="utf-8", newline="\n") as fh:
                fh.write(body)
            os.chmod(os.path.join(d, "pre-commit"), 0o755)
            res = self.sh(self.tmp, LAUNCHER, "docs", "install-hooks", "--orch-bin", LAUNCHER, "--dir", d, "--chain-existing")
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(res.stderr.count("warning:"), 1 if warned else 0, res.stderr)
            if warned:
                self.assertIn("pre-commit.pre-orch", res.stderr)
                self.assertEqual(self.sh(self.tmp, LAUNCHER, "docs", "install-hooks", "--orch-bin", LAUNCHER, "--dir", d,
                                         "--chain-existing").stderr, "")     # an installed shim is not warned about again

    def test_a_shim_from_an_earlier_version_is_rewritten(self):
        d = os.path.join(self.tmp, "old")
        os.makedirs(d)
        for n in docs.HOOK_NAMES:
            with open(os.path.join(d, n), "w", encoding="utf-8", newline="\n") as fh:
                fh.write("#!/bin/sh\n# orch docs hook\n# an older body\nexit 0\n")
            os.chmod(os.path.join(d, n), 0o755)
        res = self.sh(self.tmp, LAUNCHER, "docs", "install-hooks", "--orch-bin", LAUNCHER, "--dir", d)
        self.assertEqual(res.returncode, 0, res.stderr)
        for n in docs.HOOK_NAMES:
            self.assertIn('docs hook %s "$@"' % n if n in docs.CHECK_HOOKS else 'exec "$T" "$@"', slurp(os.path.join(d, n)))
            self.assertNotIn("older body", slurp(os.path.join(d, n)))


    # -- outside Claude Code (CLAUDECODE unset) the shims only chain, in sh ---------------------------

    def python_trap(self):
        """An env outside Claude Code whose PATH starts with python3, python and py scripts that record being run;
        returns (env, log). Checked once first: sh finds the trap, not a real interpreter."""
        bindir = os.path.join(self.tmp, "trap")
        os.makedirs(bindir)
        log = os.path.join(self.tmp, "python-ran.log")
        for n in ("python3", "python", "py"):
            p = os.path.join(bindir, n)
            with open(p, "w", encoding="utf-8", newline="\n") as fh:
                fh.write('#!/bin/sh\necho "%s $*" >> %s\nexit 127\n' % (n, shq(log)))
            os.chmod(p, 0o755)
        env = {"PATH": bindir + os.pathsep + os.environ.get("PATH", ""), "CLAUDECODE": None}
        self.sh(self.tmp, "sh", "-c", "python3 -V; python -V; py -3 -V", env=env)
        self.assertEqual([ln.split()[0] for ln in slurp(log).split("\n") if ln], ["python3", "python", "py"])
        os.unlink(log)
        return env, log

    def logging_hooks(self, repo, names, log, exit_code=0):
        for n in names:
            p = os.path.join(repo, ".git", "hooks", n)
            with open(p, "w", encoding="utf-8", newline="\n") as fh:
                fh.write("#!/bin/sh\n%secho %s >> %s\nexit %d\n"
                         % ("cat > /dev/null\n" if n == "pre-push" else "", n, shq(log), exit_code))
            os.chmod(p, 0o755)

    def test_outside_claude_plain_git_never_starts_python_and_runs_each_repo_hook_once(self):
        self.global_hooks()
        env, pylog = self.python_trap()
        log = os.path.join(self.tmp, "hooks.log")
        bare = os.path.join(self.tmp, "plain-remote.git")
        self.git(self.tmp, "init", "-q", "--bare", "-b", "main", bare)
        r = self.repo("plain")
        self.git(r, "remote", "add", "origin", bare)
        self.logging_hooks(r, ("pre-commit", "prepare-commit-msg", "commit-msg", "post-commit", "pre-merge-commit",
                               "post-merge", "pre-rebase", "post-rewrite", "post-checkout", "pre-push"), log)

        def run(*argv, cwd=r):
            if os.path.exists(log):
                os.unlink(log)
            res = self.sh(cwd, *argv, env=env, timeout=60)
            self.assertEqual(res.returncode, 0, (argv, res.stderr))
            self.assertEqual(res.stderr, "", argv)
            return slurp(log).split() if os.path.exists(log) else []

        commit_hooks = ["pre-commit", "prepare-commit-msg", "commit-msg", "post-commit"]
        self.assertEqual(run("git", "commit", "-q", "--allow-empty", "-m", "c1"), commit_hooks)
        self.assertEqual(run("git", "push", "-q", "origin", "main"), ["pre-push"])
        self.assertEqual(run("git", "checkout", "-q", "-b", "feature"), ["post-checkout"])
        self.assertEqual(run("git", "commit", "-q", "--allow-empty", "-m", "f1"), commit_hooks)
        self.assertEqual(run("git", "checkout", "-q", "main"), ["post-checkout"])
        run("git", "commit", "-q", "--allow-empty", "-m", "c2")
        self.assertEqual(sorted(run("git", "merge", "-q", "--no-ff", "-m", "m", "feature")),
                         sorted(["pre-merge-commit", "prepare-commit-msg", "commit-msg", "post-merge"]))
        self.assertEqual(run("git", "push", "-q", "origin", "main"), ["pre-push"])
        run("git", "checkout", "-q", "-b", "topic", "main~1")
        run("git", "commit", "-q", "--allow-empty", "-m", "t1")
        ran = run("git", "rebase", "-q", "main")
        self.assertEqual(len(ran), len(set(ran)), ran)                         # no hook twice
        self.assertLessEqual({"pre-rebase", "post-rewrite"}, set(ran), ran)
        run("git", "checkout", "-q", "main")
        other = os.path.join(self.tmp, "plain-other")
        self.git(self.tmp, "clone", "-q", bare, other)
        self.git(other, "commit", "-q", "--allow-empty", "-m", "o1")
        self.git(other, "push", "-q", "origin", "main")
        self.assertEqual(run("git", "pull", "-q", "--no-rebase", "origin", "main"), ["post-merge"])
        self.assertFalse(os.path.exists(pylog), slurp(pylog) if os.path.exists(pylog) else "")

    def test_a_failing_hook_still_fails_the_git_command_inside_and_outside_claude(self):
        self.global_hooks()
        log = os.path.join(self.tmp, "hooks.log")
        for claude in ("1", None):
            for name in ("pre-commit", "commit-msg"):
                with self.subTest(claude=claude, name=name):
                    r = self.repo("fail-%s-%s" % (name, claude))
                    self.logging_hooks(r, (name,), log, exit_code=1)
                    res = self.sh(r, "git", "commit", "-q", "--allow-empty", "-m", "x", env={"CLAUDECODE": claude})
                    self.assertNotEqual(res.returncode, 0, res.stderr)
                    self.assertEqual(self.git(r, "rev-list", "--count", "HEAD").strip(), "1")

    def test_inside_claude_the_check_refuses_as_before_and_outside_it_does_not_run(self):
        self.global_hooks()
        home = "/home/zqhomezq"       # a synthetic home path on the private list
        self.private("agent-docs-deny-content.txt", home)
        r = self.repo("st")
        p = os.path.join(r, "docs", "STATE.md")
        os.makedirs(os.path.dirname(p))
        with open(p, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("see %s/x\n" % home)
        self.git(r, "add", "-f", "docs/STATE.md")
        res = self.sh(r, "git", "commit", "-q", "-m", "x", env={"CLAUDECODE": "1"})
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("    docs/STATE.md\n", res.stderr)
        self.assertIn("    docs/STATE.md:see %s/x" % home, res.stderr)
        self.assertEqual(self.git(r, "rev-list", "--count", "HEAD").strip(), "1")
        for value in ("0", "", None):      # not inside Claude Code: no check (git-guard refuses changing it there)
            res = self.sh(r, "git", "commit", "-q", "-m", "x", env={"CLAUDECODE": value})
            self.assertEqual(res.returncode, 0, (value, res.stderr))
            self.assertEqual(res.stderr, "", value)
            self.git(r, "reset", "-q", "--soft", "HEAD~1")

    def common_dir_pre_orch(self, hooks, log):
        """The user's real global hook with gitleaks left out: bash, set -euo pipefail, the repo's hook found under
        `git rev-parse --git-common-dir`, compared with itself."""
        path = os.path.join(hooks, "pre-commit.pre-orch")
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write('#!/usr/bin/env bash\nset -euo pipefail\necho pre-orch >> %s\n'
                     'common_dir="$(git rev-parse --git-common-dir)"\n'
                     'repo_hook="$(cd "$common_dir" 2>/dev/null && pwd -P || true)/hooks/pre-commit"\n'
                     'this_hook="${BASH_SOURCE[0]}"\n'
                     'if [ -x "$repo_hook" ] && [ "$(cd "$(dirname "$repo_hook")" && pwd)/$(basename "$repo_hook")" != '
                     '"$(cd "$(dirname "$this_hook")" && pwd)/$(basename "$this_hook")" ]; then\n'
                     '  exec "$repo_hook" "$@"\nfi\n' % shq(log))
        os.chmod(path, 0o755)

    def test_a_pre_orch_hook_runs_the_repo_hook_once_inside_and_outside_claude(self):
        for shape in ("git-path", "common-dir"):
            for claude in ("1", None):
                if shape == "git-path" and claude:
                    continue    # test_a_pre_orch_hook_that_calls_the_shim_again_neither_loops_nor_checks_twice
                with self.subTest(shape=shape, claude=claude):
                    self.setUp()
                    hooks = self.global_hooks()
                    log = os.path.join(self.tmp, "ran.log")
                    (self.looping_pre_orch if shape == "git-path" else self.common_dir_pre_orch)(hooks, log)
                    r = self.repo("po")
                    self.logging_hooks(r, ("pre-commit",), log)
                    if os.path.exists(log):
                        os.unlink(log)
                    self.git(r, "config", "agentdocs.mode", "warn")   # the finding is reported on each check run
                    with open(os.path.join(r, "CLAUDE.md"), "w", encoding="utf-8", newline="\n") as fh:
                        fh.write("rules\n")
                    self.git(r, "add", "-f", "CLAUDE.md")
                    res = self.sh(r, "git", "commit", "-q", "-m", "x", env={"CLAUDECODE": claude}, timeout=60)
                    self.assertEqual(res.returncode, 0, res.stderr)
                    self.assertEqual(res.stderr.count("would enter this repo"), 1 if claude else 0, res.stderr)
                    self.assertEqual(slurp(log).split(), ["pre-orch", "pre-commit"])
                    self.assertEqual(self.git(r, "rev-list", "--count", "HEAD").strip(), "2")

    def test_outside_claude_a_repo_hook_that_calls_the_shim_again_is_refused_not_looped(self):
        hooks = self.global_hooks()
        log = os.path.join(self.tmp, "ran.log")
        r = self.repo("ro")
        own = os.path.join(r, ".git", "hooks", "pre-commit")
        with open(own, "w", encoding="utf-8", newline="\n") as fh:
            fh.write('#!/bin/sh\necho repo-hook >> %s\nexec %s "$@"\n' % (shq(log), shq(os.path.join(hooks, "pre-commit"))))
        os.chmod(own, 0o755)
        res = self.sh(r, "git", "commit", "-q", "--allow-empty", "-m", "x", env={"CLAUDECODE": None}, timeout=60)
        self.assertNotEqual(res.returncode, 0, res.stderr)
        self.assertIn("refusing instead of looping", res.stderr)
        self.assertEqual(slurp(log).split(), ["repo-hook"])
        # a chain value names its hook and repository: one for another repository changes nothing here
        os.unlink(own)
        for value in ("pre-commit:" + self.tmp, "!pre-commit:" + self.tmp, "x"):
            res = self.sh(r, "git", "commit", "-q", "--allow-empty", "-m", "x",
                          env={"CLAUDECODE": None, docs.CHAIN_ENV: value}, timeout=60)
            self.assertEqual(res.returncode, 0, (value, res.stderr))

    def test_outside_claude_a_repo_hook_committing_in_other_repos_under_a_re_entering_pre_orch(self):
        self.nested_commits(with_pre_orch=True, claude=None)


def tree_state(root):
    """{relative path: (kind, mode, content or link target)} for everything under root; {} when it is absent."""
    out = {}
    for d, dirs, files in os.walk(root):
        for n in sorted(dirs + files):
            p = os.path.join(d, n)
            rel = os.path.relpath(p, root)
            if os.path.islink(p):
                out[rel] = ("link", None, shexec.readlink(p))
            elif os.path.isdir(p):
                out[rel] = ("dir", None, None)
            else:
                with open(p, "rb") as fh:
                    out[rel] = ("file", os.stat(p).st_mode & 0o777, fh.read())
    return out


class TestEnable(Base):
    def setUp(self):
        Base.setUp(self)
        self.cm = os.path.join(self.tmp, "CLAUDE.md")
        with open(self.cm, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("# Mine\n")
        self.gitconfig = self.env["GIT_CONFIG_GLOBAL"]
        self.settings_file = os.path.join(self.data, "settings.json")
        os.makedirs(self.data, exist_ok=True)       # the stable plugin link enable bakes into the shims
        os.symlink(os.path.dirname(os.path.dirname(LAUNCHER)), os.path.join(self.data, "plugin"))

    def cmd(self, *argv):
        rc, out, err = self.docs(None, *argv, "--file", self.cm)
        return rc, out, err

    def hooks_path(self):
        res = self.sh(self.tmp, "git", "config", "--global", "--get", "core.hooksPath")
        return res.stdout.strip() if res.returncode == 0 else None

    def setting(self):
        return self.sh(self.tmp, sys.executable, LAUNCHER, "setting", "get", "agent_docs").stdout.strip()

    def foreign_hooks(self, name="foreign-hooks"):
        d = os.path.join(self.tmp, name)
        os.makedirs(d)
        for n, body in (("pre-commit", "#!/bin/sh\necho gitleaks-ish\n"), ("commit-msg", "#!/bin/sh\nexit 0\n")):
            p = os.path.join(d, n)
            with open(p, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(body)
            os.chmod(p, 0o755)
        return d

    def test_round_trip_with_a_preset_hooks_path_and_a_foreign_hook(self):
        hooks = self.foreign_hooks()
        self.sh(self.tmp, "git", "config", "--global", "core.hooksPath", hooks)
        cfg0, hooks0, cm0 = slurp(self.gitconfig), tree_state(hooks), slurp(self.cm)
        rc, out, err = self.cmd("enable")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.setting(), "on")
        self.assertEqual(slurp(self.gitconfig), cfg0)             # the path was already set: git config untouched
        for n in docs.HOOK_NAMES:
            self.assertTrue(docs.is_shim(os.path.join(hooks, n)), n)
        self.assertEqual(slurp(os.path.join(hooks, "pre-commit.pre-orch")), "#!/bin/sh\necho gitleaks-ish\n")
        self.assertEqual(slurp(os.path.join(hooks, "commit-msg.pre-orch")), "#!/bin/sh\nexit 0\n")  # kept behind its forwarder
        self.assertIn("## Agent docs stay out of repos", slurp(self.cm))
        self.assertTrue(out.strip().split("\n")[-1].startswith("orch docs: enable: done"), out)
        state_on = (tree_state(hooks), slurp(self.gitconfig), slurp(self.cm), slurp(self.settings_file))
        rc, out, err = self.cmd("enable")                         # a second run changes nothing
        self.assertEqual(rc, 0, err)
        self.assertEqual(out.strip().split("\n")[-1], "orch docs: enable: nothing to do")
        self.assertEqual((tree_state(hooks), slurp(self.gitconfig), slurp(self.cm), slurp(self.settings_file)), state_on)
        rc, out, err = self.cmd("disable")
        self.assertEqual(rc, 0, err)
        self.assertEqual(tree_state(hooks), hooks0)               # byte-identical, modes included
        self.assertEqual(slurp(self.gitconfig), cfg0)
        self.assertEqual(self.setting(), "off")
        self.assertNotIn("agent_docs_hooks", slurp(self.settings_file))
        cm = slurp(self.cm)
        self.assertTrue(cm.startswith("# Mine\n") and "orch:begin" in cm)
        self.assertNotIn("Agent docs stay out of repos", cm)
        self.assertEqual(self.cmd("disable")[1].strip().split("\n")[-1], "orch docs: disable: nothing to do")

    def test_enable_upgrades_an_older_install_in_place_and_disable_restores_the_first_state(self):
        """An install from before the forwarders: three checking shims with an older body, pre-commit kept as
        .pre-orch, a foreign commit-msg left alone. enable rewrites the shims, adds the forwarders (keeping the
        foreign commit-msg behind its own), a second enable does nothing, disable restores the state before the first."""
        hooks = self.foreign_hooks()
        self.sh(self.tmp, "git", "config", "--global", "core.hooksPath", hooks)
        hooks0, cfg0 = tree_state(hooks), slurp(self.gitconfig)
        pc = os.path.join(hooks, "pre-commit")
        os.rename(pc, pc + ".pre-orch")
        old = [os.path.join(hooks, n) for n in docs.CHECK_HOOKS]
        for p in old:
            with open(p, "w", encoding="utf-8", newline="\n") as fh:
                fh.write("#!/bin/sh\n# orch docs hook\n# an older body\nexit 0\n")
            os.chmod(p, 0o755)
        rec = {"dir": hooks, "prev": hooks, "set_hooks_path": False, "created_dir": False,
               "renamed": [{"from": pc, "to": pc + ".pre-orch"}], "wrote": old, "complete": True}
        with mock.patch.dict(os.environ, self.env):
            from orchlib import settings
            settings.update({"agent_docs": "on", docs.RECORD_KEY: rec})
        rc, out, err = self.cmd("enable")
        self.assertEqual(rc, 0, err)
        for n in docs.HOOK_NAMES:
            self.assertIn("wrote %s\n" % os.path.join(hooks, n), out)
            self.assertTrue(docs.is_shim(os.path.join(hooks, n)), n)
            self.assertNotIn("older body", slurp(os.path.join(hooks, n)))
        cm = os.path.join(hooks, "commit-msg")
        self.assertIn("renamed %s -> %s.pre-orch" % (cm, cm), out)
        self.assertEqual(slurp(cm + ".pre-orch"), "#!/bin/sh\nexit 0\n")
        self.assertEqual(slurp(pc + ".pre-orch"), "#!/bin/sh\necho gitleaks-ish\n")
        with mock.patch.dict(os.environ, self.env):
            rec = docs.hooks_record()
        self.assertEqual(sorted(rec["wrote"]), sorted(os.path.join(hooks, n) for n in docs.HOOK_NAMES))   # once each
        state_on = (tree_state(hooks), slurp(self.settings_file))
        rc, out, err = self.cmd("enable")
        self.assertEqual(rc, 0, err)
        self.assertEqual(out.strip().split("\n")[-1], "orch docs: enable: nothing to do")
        self.assertEqual((tree_state(hooks), slurp(self.settings_file)), state_on)
        rc, out, err = self.cmd("disable")
        self.assertEqual(rc, 0, err)
        self.assertEqual(tree_state(hooks), hooks0)
        self.assertEqual(slurp(self.gitconfig), cfg0)

    def test_round_trip_with_no_hooks_path_set(self):
        cfg0 = slurp(self.gitconfig)
        self.assertIsNone(self.hooks_path())
        rc, out, err = self.cmd("enable")
        self.assertEqual(rc, 0, err)
        mine = os.path.join(self.data, "git-hooks")
        self.assertEqual(os.path.realpath(self.hooks_path()), os.path.realpath(mine))
        self.assertEqual(sorted(os.listdir(mine)), sorted(docs.HOOK_NAMES))
        state_on = (tree_state(mine), slurp(self.gitconfig), slurp(self.settings_file))
        self.assertEqual(self.cmd("enable")[1].strip().split("\n")[-1], "orch docs: enable: nothing to do")
        self.assertEqual((tree_state(mine), slurp(self.gitconfig), slurp(self.settings_file)), state_on)
        rc, out, err = self.cmd("disable")
        self.assertEqual(rc, 0, err)
        self.assertFalse(os.path.exists(mine))                    # the directory enable made is gone
        self.assertEqual(slurp(self.gitconfig), cfg0)             # byte-identical: the key and its section are gone
        self.assertIsNone(self.hooks_path())
        self.assertEqual(self.setting(), "off")

    def test_dry_run_prints_each_change_and_makes_none(self):
        hooks = self.foreign_hooks()
        self.sh(self.tmp, "git", "config", "--global", "core.hooksPath", hooks)
        before = (tree_state(hooks), slurp(self.gitconfig), slurp(self.cm), os.path.exists(self.settings_file))
        rc, out, err = self.cmd("enable", "--dry-run")
        self.assertEqual(rc, 0, err)
        for want in ("would set agent_docs on", "would write ", "would rename ", "+## Agent docs stay out of repos",
                     "enable: would change the above"):
            self.assertIn(want, out)
        self.assertEqual((tree_state(hooks), slurp(self.gitconfig), slurp(self.cm), os.path.exists(self.settings_file)), before)
        self.assertEqual(self.cmd("enable")[0], 0)
        on = (tree_state(hooks), slurp(self.cm), slurp(self.settings_file))
        rc, out, err = self.cmd("disable", "--dry-run")
        self.assertIn("would set agent_docs off", out)
        self.assertIn("would remove ", out)
        self.assertEqual((tree_state(hooks), slurp(self.cm), slurp(self.settings_file)), on)

    def failing_enable(self, fail_at):
        """Run enable with the Nth shim write failing; returns the exit code."""
        real = docs.write_exec
        calls = []

        def flaky(path, text):
            calls.append(path)
            if len(calls) == fail_at:
                raise OSError("disk says no")
            return real(path, text)

        with mock.patch.object(docs, "write_exec", flaky):
            return self.cmd("enable")[0]

    def undo_case(self, preset, fail_at, rerun):
        hooks = self.foreign_hooks()
        if preset:
            self.sh(self.tmp, "git", "config", "--global", "core.hooksPath", hooks)
        cfg0, hooks0 = slurp(self.gitconfig), tree_state(hooks)
        mine = os.path.join(self.data, "git-hooks")
        self.assertEqual(self.failing_enable(fail_at), 3)
        self.assertIn("agent_docs_hooks", slurp(self.settings_file))
        if rerun:                                            # a re-run finishes what was left
            rc, out, err = self.cmd("enable")
            self.assertEqual(rc, 0, err)
            for n in docs.HOOK_NAMES:
                self.assertTrue(docs.is_shim(os.path.join(hooks if preset else mine, n)), n)
        rc, out, err = self.cmd("disable")
        self.assertEqual(rc, 0, err)
        self.assertEqual(tree_state(hooks), hooks0)
        self.assertEqual(slurp(self.gitconfig), cfg0)
        self.assertFalse(os.path.exists(mine))
        self.assertEqual(self.setting(), "off")
        self.assertNotIn("agent_docs_hooks", slurp(self.settings_file))

    def test_a_failure_in_the_middle_of_enable_leaves_a_record_disable_can_undo(self):
        for preset in (True, False):
            for fail_at in (1, 2, 3):
                for rerun in (False, True):
                    with self.subTest(preset=preset, fail_at=fail_at, rerun=rerun):
                        self.setUp()
                        self.undo_case(preset, fail_at, rerun)

    def test_a_blocked_block_update_is_reported_and_the_rest_still_applies(self):
        with open(self.cm, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("## Orchestration mode\n\n- my own rules\n")
        rc, out, err = self.cmd("enable")
        self.assertEqual(rc, 0, err)
        self.assertIn("CLAUDE.md block not updated: hand-written orch rules found", out)
        self.assertEqual(slurp(self.cm), "## Orchestration mode\n\n- my own rules\n")
        self.assertEqual(self.setting(), "on")
        self.assertTrue(docs.is_shim(os.path.join(self.data, "git-hooks", "pre-commit")))
        self.assertEqual(self.cmd("disable")[0], 0)
        self.assertEqual(self.setting(), "off")

    def global_file(self, text=None):
        path = os.path.join(self.env["HOME"], ".claude", "CLAUDE.md")
        if text is not None:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
        return path

    def mode(self, instructions):
        with open(self.settings_file, "w", encoding="utf-8", newline="\n") as fh:
            json.dump({"instructions": instructions}, fh)

    def injected(self):
        res = self.sh(self.tmp, sys.executable, LAUNCHER, "session-start", os.path.join(self.tmp, "plugin-root"))
        self.assertEqual(res.returncode, 0, res.stderr)
        return res.stdout

    def test_in_inject_mode_the_global_file_is_left_alone(self):
        path = self.global_file("# Mine\n")
        for argv in (["enable", "--dry-run"], ["enable"], ["disable"]):
            rc, out, err = self.docs(None, *argv)
            self.assertEqual(rc, 0, err)
            self.assertNotIn("CLAUDE.md", out, argv)
            self.assertEqual(slurp(path), "# Mine\n", argv)
            self.assertEqual(os.listdir(os.path.dirname(path)), ["CLAUDE.md"], argv)
            if argv == ["enable"]:
                self.assertIn("Agent docs stay out of repos", self.injected())

    def test_in_inject_mode_no_global_file_is_created(self):
        self.assertEqual(self.docs(None, "enable")[0], 0)
        self.assertFalse(os.path.exists(self.global_file()))

    def test_a_block_already_there_or_the_file_setting_is_still_written(self):
        path = self.global_file("# Mine\n")
        self.mode("file")
        self.assertEqual(self.docs(None, "enable")[0], 0)
        self.assertIn("Agent docs stay out of repos", slurp(path))
        self.mode("inject")                       # the block is in the file now: it is kept current
        self.assertEqual(self.docs(None, "disable")[0], 0)
        self.assertIn("orch:begin", slurp(path))
        self.assertNotIn("Agent docs stay out of repos", slurp(path))

    def test_damaged_markers_are_still_reported_in_inject_mode(self):
        path = self.global_file("<!-- orch:begin (x) -->\nrules\n")
        rc, out, err = self.docs(None, "enable")
        self.assertEqual(rc, 0, err)
        self.assertIn("CLAUDE.md block not updated", out)
        self.assertEqual(slurp(path), "<!-- orch:begin (x) -->\nrules\n")

    def test_enabled_hooks_block_a_commit_and_disabled_ones_do_not(self):
        r = self.repo("sw")
        self.assertEqual(self.cmd("enable")[0], 0)
        with open(os.path.join(r, "CLAUDE.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("rules\n")
        self.git(r, "add", "CLAUDE.md")
        res = self.sh(r, "git", "commit", "-q", "-m", "x")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("    CLAUDE.md", res.stderr)
        self.assertEqual(self.cmd("disable")[0], 0)
        self.assertEqual(self.sh(r, "git", "commit", "-q", "-m", "x").returncode, 0)


class TestNudge(Base):
    """`orch session-start`'s stdout: one JSON object (the hook's additionalContext) or nothing. The nudge tests keep the
    instruction block out (`instructions` = file) so the context is the nudge line alone."""

    def switch(self, value, **more):
        os.makedirs(self.data, exist_ok=True)
        data = {"agent_docs": value, "instructions": "file"}
        data.update(more)
        with open(os.path.join(self.data, "settings.json"), "w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh)

    def start(self, cwd, stdin=None):
        res = self.sh(cwd, sys.executable, LAUNCHER, "session-start", os.path.join(self.tmp, "plugin-root"), stdin=stdin)
        return res

    def context(self, res):
        """The additionalContext of a run's stdout ('' for no output); the JSON is the whole of stdout."""
        self.assertEqual(res.returncode, 0, res.stderr)
        if res.stdout == "":
            return ""
        self.assertTrue(res.stdout.endswith("\n") and res.stdout.count("\n") == 1, res.stdout)
        out = json.loads(res.stdout)
        self.assertEqual(list(out), ["hookSpecificOutput"])
        self.assertEqual(sorted(out["hookSpecificOutput"]), ["additionalContext", "hookEventName"])
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "SessionStart")
        return out["hookSpecificOutput"]["additionalContext"]

    def line(self, cwd):
        text = self.context(self.start(cwd))
        return text + "\n" if text else ""

    def test_off_is_silent_even_with_agent_docs_present(self):
        r = self.repo("n1")
        with open(os.path.join(r, "CLAUDE.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("x\n")
        os.makedirs(self.data, exist_ok=True)       # agent_docs never set (its default is off); only the block is kept out
        with open(os.path.join(self.data, "settings.json"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write('{"instructions": "file"}')
        self.assertEqual(self.line(r), "")
        self.switch("off")
        self.assertEqual(self.line(r), "")

    def test_on_names_real_files_and_the_adopt_command(self):
        r = self.repo("n2")
        self.switch("on")
        self.assertEqual(self.line(r), "")          # nothing there yet
        for rel in ("CLAUDE.md", "docs/STATE.md", "src/CLAUDE.md"):   # the last is not a candidate: never walks the tree
            p = os.path.join(r, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8", newline="\n") as fh:
                fh.write("x\n")
        out = self.line(r)
        self.assertEqual(out, "orch docs: agent docs here are not in the private store: CLAUDE.md, docs/STATE.md "
                              "\u2014 move them: orch docs adopt CLAUDE.md docs/STATE.md\n")
        sub = os.path.join(r, "src")
        self.assertEqual(self.line(sub), out.replace("orch docs adopt", "orch docs -C %s adopt" % shlex.quote(r)))   # found from a subdirectory
        self.assertEqual(self.sh(r, "git", "status", "--short").stdout.count("??"), 3)   # nothing was moved or created

    def test_tracked_hits_add_the_commit_note(self):
        r = self.repo("n3", files={"README.md": "x\n", "STATE.md": "s\n"})
        self.switch("on")
        self.assertTrue(self.line(r).endswith("orch docs adopt STATE.md (tracked: commit the removal afterwards)\n"))

    def test_links_the_exempt_the_nested_and_the_non_repo_are_silent(self):
        r = self.repo("n4")
        self.switch("on")
        entry = os.path.join(self.tmp, "somewhere")
        os.makedirs(entry)
        with open(os.path.join(entry, "CLAUDE.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("x\n")
        os.symlink(os.path.join(entry, "CLAUDE.md"), os.path.join(r, "CLAUDE.md"))
        self.assertEqual(self.line(r), "")
        os.unlink(os.path.join(r, "CLAUDE.md"))
        with open(os.path.join(r, "CLAUDE.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("x\n")
        self.assertNotEqual(self.line(r), "")
        self.git(r, "config", "--bool", "agentdocs.allow", "true")
        self.assertEqual(self.line(r), "")
        self.git(r, "config", "--unset", "agentdocs.allow")
        nested = os.path.join(r, ".claude", "worktrees", "wt")
        self.git(r, "worktree", "add", "-q", "-b", "wt", nested)
        with open(os.path.join(nested, "CLAUDE.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("x\n")
        self.assertEqual(self.line(nested), "")
        far = os.path.join(self.tmp, "far-wt")
        self.git(r, "worktree", "add", "-q", "-b", "far", far)
        with open(os.path.join(far, "CLAUDE.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("x\n")
        self.assertIn("CLAUDE.md", self.line(far))
        plain = os.path.join(self.tmp, "plain")
        os.makedirs(plain)
        with open(os.path.join(plain, "CLAUDE.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("x\n")
        self.assertEqual(self.line(plain), "")

    # -- links that should be there and are not ---------------------------------------------------------------

    def write(self, root, rel, text="x\n"):
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)

    def adopted(self, name, *rels, **kw):
        r = self.repo(name, **kw)
        for rel in rels:
            self.write(r, rel)
        self.ok(r, "adopt", *rels)
        self.switch("on")
        self.assertEqual(self.line(r), "")
        return r

    def test_links_removed_by_git_clean_are_named(self):
        r = self.adopted("gone", "CLAUDE.md", "docs/notes.md")
        self.git(r, "clean", "-qfdx")
        text = self.line(r)
        self.assertIn("CLAUDE.md, docs/notes.md", text)
        self.assertIn("orch docs link", text)
        self.assertNotIn(" -C ", text)
        self.assertIn("read them", text)
        self.assertEqual(sorted(os.listdir(r)), [".git", "README.md"])      # read-only
        self.ok(r, "link")
        self.assertEqual(self.line(r), "")

    def test_links_left_dangling_count_as_missing_and_link_repairs_them(self):
        r = self.adopted("dangle", "CLAUDE.md", "docs/notes.md")
        agent, own = os.path.join(r, ".agent"), os.path.join(r, "CLAUDE.md")

        def lost():                             # only .agent is gone
            os.unlink(agent)

        def elsewhere():                        # .agent points at a folder that is not there
            os.unlink(agent)
            os.symlink(os.path.join(self.tmp, "old-store", "dangle"), agent)

        def stray():                            # one listed link leads nowhere
            os.unlink(own)
            os.symlink("nowhere.md", own)

        for damage, names in ((lost, "CLAUDE.md, docs/notes.md"), (elsewhere, "CLAUDE.md, docs/notes.md"), (stray, "CLAUDE.md \u2014")):
            damage()
            self.assertIn("missing here: " + names, self.line(r), damage.__name__)
            self.ok(r, "link")
            self.assertEqual(self.line(r), "", damage.__name__)
            self.assertEqual(slurp(own), "x\n", damage.__name__)

    def test_only_one_lost_link_beside_a_live_agent_link(self):
        r = self.adopted("one-lost", *["d%d.md" % n for n in range(7)])
        for n in range(7):
            os.unlink(os.path.join(r, "d%d.md" % n))
        text = self.line(r)
        self.assertIn("d4.md (and 2 more)", text)
        self.assertNotIn("d5.md", text)

    def test_a_branch_that_tracks_the_file_and_back_leaves_it_named(self):
        r = self.repo("br")
        self.git(r, "checkout", "-q", "-b", "old")
        self.write(r, "CLAUDE.md", "tracked\n")
        self.git(r, "add", "CLAUDE.md")
        self.git(r, "commit", "-q", "-m", "tracked", outside=True)
        self.git(r, "checkout", "-q", "main")
        self.write(r, "CLAUDE.md", "mine\n")
        self.ok(r, "adopt", "CLAUDE.md")
        self.switch("on")
        self.git(r, "checkout", "-q", "old", outside=True)
        self.git(r, "checkout", "-q", "main", outside=True)
        self.assertIn("missing here: CLAUDE.md", self.line(r))

    def test_after_merging_a_worktree_that_did_the_adopt(self):
        r = self.repo("merged", files={"CLAUDE.md": "rules\n"})
        wt = os.path.join(self.tmp, "merged-wt")
        self.git(r, "worktree", "add", "-q", "-b", "w", wt)
        self.ok(wt, "adopt", "CLAUDE.md")
        self.git(wt, "commit", "-q", "-m", "untrack", outside=True)
        self.git(r, "merge", "-q", "--no-ff", "-m", "m", "w", outside=True)
        self.assertFalse(os.path.lexists(os.path.join(r, ".agent")))
        self.switch("on")
        self.assertIn("missing here: CLAUDE.md", self.line(r))

    def test_both_lines_and_a_subfolder_start_carry_the_root(self):
        r = self.adopted("both", "CLAUDE.md")
        os.unlink(os.path.join(r, "CLAUDE.md"))
        self.write(r, "AGENTS.md")
        os.makedirs(os.path.join(r, "src"))
        text = self.line(r)
        self.assertIn("orch docs adopt AGENTS.md", text)
        self.assertIn("orch docs link", text)
        self.assertNotIn(" -C ", text)
        text = self.line(os.path.join(r, "src"))
        self.assertIn("orch docs -C %s adopt AGENTS.md" % shlex.quote(r), text)
        self.assertIn("orch docs -C %s link" % shlex.quote(r), text)

    def test_a_real_file_is_not_missing_and_the_exempt_and_nested_are_silent(self):
        r = self.adopted("quiet", "CLAUDE.md")
        os.unlink(os.path.join(r, "CLAUDE.md"))
        self.write(r, "CLAUDE.md")
        self.assertNotIn("missing", self.line(r))
        os.unlink(os.path.join(r, "CLAUDE.md"))
        nested = os.path.join(r, ".claude", "worktrees", "wt")
        self.git(r, "worktree", "add", "-q", "-b", "wt", nested)
        self.assertEqual(self.line(nested), "")
        self.git(r, "config", "--bool", "agentdocs.allow", "true")
        self.assertEqual(self.line(r), "")

    def test_a_namesake_entry_gets_the_claim_command(self):
        self.adopted("work/api", "CLAUDE.md", origin="git@example.com:work/api.git")
        b = self.repo("client/api")
        text = self.line(b)
        self.assertIn("belongs to git@example.com:work/api.git", text)
        self.assertIn("orch docs init --name api", text)
        self.assertFalse(os.path.lexists(os.path.join(b, ".agent")))

    def test_a_folder_with_no_link_and_no_entry_starts_no_process(self):
        healthy = self.adopted("healthy", "CLAUDE.md")
        stranger = self.repo("stranger")
        os.makedirs(os.path.join(self.tmp, "plain"))
        with mock.patch.dict(os.environ, self.env), \
                mock.patch.object(docs.subprocess, "run", side_effect=AssertionError("a process")):
            for d in (healthy, stranger, os.path.join(self.tmp, "plain")):
                self.assertIsNone(docs.session_nudge(d))

    def run_branch(self, **patches):
        """Run the launcher's session-start branch in this process; returns (exit code, stdout)."""
        import runpy
        out = io.StringIO()
        argv = [LAUNCHER, "session-start", os.path.join(self.tmp, "plugin-root")]
        with mock.patch.dict(os.environ, self.env), mock.patch.object(sys, "argv", argv), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()), contextlib.ExitStack() as stack:
            for target, value in patches.items():
                stack.enter_context(mock.patch(target, value))
            with self.assertRaises(SystemExit) as cm:
                runpy.run_path(LAUNCHER, run_name="__main__")
        return cm.exception.code, out.getvalue()

    def test_a_failing_nudge_changes_neither_the_exit_code_nor_the_pointer_update(self):
        self.switch("on")
        calls = []
        os.makedirs(os.path.join(self.tmp, "cwd", ".git"))
        old = os.getcwd()
        os.chdir(os.path.join(self.tmp, "cwd"))
        self.addCleanup(os.chdir, old)
        boom = mock.Mock(side_effect=RuntimeError("boom"))
        code, out = self.run_branch(**{"orchlib.docs.session_nudge": boom,
                                       "orchlib.paths.update_pointer": lambda root: calls.append(root)})
        self.assertEqual((code, out), (0, ""))
        self.assertTrue(boom.called)
        self.assertEqual(len(calls), 1)
        # a pointer failure still exits 3, and the nudge still runs
        nudge = mock.Mock(return_value="orch docs: hello")
        def bad(root):
            raise OSError("no link")
        code, out = self.run_branch(**{"orchlib.docs.session_nudge": nudge, "orchlib.paths.update_pointer": bad})
        self.assertEqual(code, 3)
        self.assertEqual(json.loads(out)["hookSpecificOutput"]["additionalContext"], "orch docs: hello")

    # -- instruction injection --------------------------------------------------------------------------------

    def claude_md(self, text):
        path = os.path.join(self.env["HOME"], ".claude", "CLAUDE.md")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        return path

    def written_block(self):
        """The block `install-instructions` writes, read back from a scratch file (the settings as they are now)."""
        scratch = os.path.join(self.tmp, "scratch-CLAUDE.md")
        res = self.sh(self.tmp, sys.executable, LAUNCHER, "install-instructions", "--file", scratch)
        self.assertEqual(res.returncode, 0, res.stderr)
        return slurp(scratch).rstrip("\n")

    def test_it_injects_the_block_install_instructions_would_write_on_every_source(self):
        self.switch("off", instructions="inject")
        want = self.written_block()
        self.assertIn("## Orchestration mode", want)
        for stdin in (None, "", "not json", "[1", json.dumps({"source": "startup"}), json.dumps({"source": "resume"}),
                      json.dumps({"source": "clear"}), json.dumps({"source": "compact"}), json.dumps({"source": "fork"})):
            self.assertEqual(self.context(self.start(self.tmp, stdin=stdin)), want, stdin)

    def test_the_default_is_inject(self):
        os.makedirs(self.data, exist_ok=True)
        self.assertEqual(self.context(self.start(self.tmp)), self.written_block())

    def test_a_block_in_the_global_file_means_nothing_is_injected(self):
        self.switch("off", instructions="inject")
        scratch = self.claude_md("# Mine\n")
        self.assertEqual(self.sh(self.tmp, sys.executable, LAUNCHER, "install-instructions", "--file", scratch).returncode, 0)
        self.assertIn("orch:begin", slurp(scratch))
        self.assertEqual(self.start(self.tmp).stdout, "")
        self.assertEqual(slurp(scratch).count("orch:begin"), 1)

    def test_a_file_without_a_block_still_gets_the_injection(self):
        self.switch("off", instructions="inject")
        self.claude_md("# Mine\n\n- my own rule\n")
        self.assertEqual(self.context(self.start(self.tmp)), self.written_block())

    def test_the_file_setting_injects_nothing(self):
        self.switch("off", instructions="file")
        self.assertEqual(self.start(self.tmp).stdout, "")
        self.assertEqual(self.start(self.tmp, stdin="not json").stdout, "")

    def test_the_agent_docs_section_follows_the_setting(self):
        self.switch("off", instructions="inject")
        self.assertNotIn("Agent docs stay out of repos", self.context(self.start(self.tmp)))
        self.switch("on", instructions="inject")
        text = self.context(self.start(self.tmp))
        self.assertIn("Agent docs stay out of repos", text)
        self.assertNotIn("orch:if", text)
        self.assertEqual(text, self.written_block())

    def test_the_nudge_goes_inside_the_json_after_the_block_or_alone(self):
        r = self.repo("inj1")
        with open(os.path.join(r, "CLAUDE.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("x\n")
        nudge = "orch docs: agent docs here are not in the private store: CLAUDE.md \u2014 move them: orch docs adopt CLAUDE.md"
        self.switch("on", instructions="inject")
        text = self.context(self.start(r))
        self.assertEqual(text, self.written_block() + "\n" + nudge)
        self.switch("on", instructions="file")                       # nothing injected: the nudge alone, still JSON
        self.assertEqual(self.context(self.start(r)), nudge)
        self.switch("on", instructions="inject")
        scratch = self.claude_md("# Mine\n")
        self.sh(self.tmp, sys.executable, LAUNCHER, "install-instructions", "--file", scratch)
        self.assertEqual(self.context(self.start(r)), nudge)       # the file block exists: the nudge alone
        self.switch("off", instructions="inject")
        self.assertEqual(self.start(r).stdout, "")                 # block in the file, agent_docs off: nothing

    def test_a_damaged_block_or_a_failing_render_prints_nothing_and_exits_0(self):
        self.switch("off", instructions="inject")
        self.claude_md("<!-- orch:begin (x) -->\nrules\n")
        res = self.start(self.tmp)
        self.assertEqual((res.returncode, res.stdout), (0, ""))
        boom = mock.Mock(side_effect=RuntimeError("boom"))
        code, out = self.run_branch(**{"orchlib.instructions.session_text": boom})
        self.assertEqual((code, out), (0, ""))
        self.assertTrue(boom.called)

    def test_the_hook_line_keeps_its_or_true(self):
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "plugin", "hooks", "hooks.json"),
                  encoding="utf-8") as fh:
            hooks = json.load(fh)
        command = hooks["hooks"]["SessionStart"][0]["hooks"][0]["command"]
        self.assertIn("orch-session-start.sh", command)
        self.assertTrue(command.endswith("|| true"), command)


if __name__ == "__main__":
    unittest.main()
