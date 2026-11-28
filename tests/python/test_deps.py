"""orch deps add|list|check|remove: the store, the pin line orch reads itself, stale detection, refusals."""
import json
import os
import subprocess
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "plugin", "bin"))

import test_core as core  # noqa: E402

MANIFEST = "[deps]\nlib = { git = \"https://example.invalid/lib\", rev = \"abc123\" }\nother = 1\n"


class TestDeps(core.Base):
    def setUp(self):
        super().setUp()
        gitconfig = os.path.join(self.tmp, "gitconfig")
        with open(gitconfig, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("[user]\n\tname = t\n\temail = t@example.invalid\n[commit]\n\tgpgsign = false\n"
                     "[core]\n\thooksPath = %s\n" % os.path.join(self.tmp, "nohooks").replace("\\", "/"))
        patcher = mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": gitconfig, "GIT_CONFIG_NOSYSTEM": "1",
                                               "HOME": self.home})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.repo = os.path.realpath(self.make_repo("app"))
        self.dep = os.path.join(self.tmp, "lib")
        os.makedirs(self.dep)

    def git(self, cwd, *args):
        res = subprocess.run(["git", "-C", cwd] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             encoding="utf-8", errors="replace")
        self.assertEqual(res.returncode, 0, res.stderr)
        return res.stdout.strip()

    def make_repo(self, name):
        path = os.path.join(self.tmp, name)
        os.makedirs(path)
        self.git(path, "init", "-q", "-b", "main")
        self.put(path, "Cargo.toml", MANIFEST)
        self.git(path, "add", "Cargo.toml")
        self.git(path, "commit", "-q", "-m", "first")
        return path

    def put(self, repo, rel, text):
        with open(os.path.join(repo, rel), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)

    def store(self):
        return os.path.join(self.root, ".orch-deps", "deps.json")

    def add(self, *extra, repo=None, name="lib", **kw):
        return self.run_orch("deps", "add", repo or self.repo, name, "--path", self.dep, "--file", "Cargo.toml",
                             "--line", "2", *extra, **kw)

    def check(self, *argv, **kw):
        out, _ = self.ok("deps", "check", *argv, "--json", **kw)
        return json.loads(out)

    def test_add_then_check_unchanged_then_changed_then_missing(self):
        rc, out, err = self.add("--remote", "https://example.invalid/lib")
        self.assertEqual(rc, 0, err)
        with open(self.store(), encoding="utf-8") as fh:
            data = json.load(fh)
        e = data["repos"][self.repo]["lib"]
        self.assertEqual((data["v"], e["file"], e["line"], e["path"], e["remote"]),
                         (1, "Cargo.toml", 2, self.dep, "https://example.invalid/lib"))
        self.assertEqual(e["value"], MANIFEST.splitlines()[1])
        self.assertEqual(len(e["sha256"]), 64)
        first = self.check(self.repo)["entries"]
        self.assertEqual([(x["name"], x["status"], x["path_exists"]) for x in first], [("lib", "unchanged", True)])
        self.put(self.repo, "Cargo.toml", MANIFEST.replace("abc123", "def456"))
        self.assertEqual(self.check(self.repo, "lib")["entries"][0]["status"], "changed")
        os.remove(os.path.join(self.repo, "Cargo.toml"))
        self.assertEqual(self.check(self.repo)["entries"][0]["status"], "missing")

    def test_check_writes_nothing(self):
        self.add()
        before = self.read(self.store())
        self.put(self.repo, "Cargo.toml", "x\n")
        self.check(self.repo)
        self.assertEqual(self.read(self.store()), before)

    def test_value_must_occur_on_the_line_and_is_stored(self):
        rc, _, err = self.add("--value", "abc123")
        self.assertEqual(rc, 0, err)
        with open(self.store(), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["repos"][self.repo]["lib"]["value"], "abc123")
        before = self.read(self.store())
        rc, _, err = self.add("--value", "nothere", name="other")
        self.assertEqual(rc, 2, err)
        self.assertEqual(self.read(self.store()), before)

    def test_line_out_of_range_and_bad_line_refuse(self):
        for line in ("0", "99", "x", "-1"):
            rc, _, err = self.run_orch("deps", "add", self.repo, "lib", "--path", self.dep, "--file", "Cargo.toml",
                                       "--line", line)
            self.assertEqual(rc, 2, (line, err))
        self.assertFalse(os.path.exists(self.store()))

    def test_default_value_is_the_line_stripped_and_capped(self):
        self.put(self.repo, "Cargo.toml", "  " + "z" * 400 + "  \n")
        rc, _, err = self.run_orch("deps", "add", self.repo, "lib", "--path", self.dep, "--file", "Cargo.toml",
                                   "--line", "1")
        self.assertEqual(rc, 0, err)
        with open(self.store(), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["repos"][self.repo]["lib"]["value"], "z" * 300)

    def test_file_outside_the_repo_refuses(self):
        outside = os.path.join(self.tmp, "x")
        with open(outside, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("a\nb\n")
        link = os.path.join(self.repo, "out.toml")
        try:
            os.symlink(outside, link)
        except (OSError, NotImplementedError):
            link = None
        files = ["../x", outside, "sub/../../x", "", "missing.toml", "."]
        if link:
            files.append("out.toml")
        for rel in files:
            rc, _, err = self.run_orch("deps", "add", self.repo, "lib", "--path", self.dep, "--file", rel, "--line", "1")
            self.assertEqual(rc, 2, (rel, err))
        self.assertFalse(os.path.exists(self.store()))

    def test_a_subfolder_file_is_stored_normalised(self):
        os.makedirs(os.path.join(self.repo, "sub"))
        self.put(self.repo, os.path.join("sub", "pin.txt"), "v1\n")
        rc, _, err = self.run_orch("deps", "add", self.repo, "lib", "--path", self.dep, "--file", "sub/./pin.txt",
                                   "--line", "1")
        self.assertEqual(rc, 0, err)
        with open(self.store(), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["repos"][self.repo]["lib"]["file"], "sub/pin.txt")

    def test_bad_name_refuses(self):
        for name in ("", "a b", "x;y", "a" * 101, "é"):
            rc, _, err = self.run_orch("deps", "add", self.repo, name, "--path", self.dep, "--file", "Cargo.toml",
                                       "--line", "2")
            self.assertEqual(rc, 2, (name, err))

    def test_control_characters_in_path_and_remote_refuse(self):
        rc, _, _ = self.add("--remote", "https://a\nb")
        self.assertEqual(rc, 2)
        rc, _, _ = self.run_orch("deps", "add", self.repo, "lib", "--path", "/x\ty", "--file", "Cargo.toml", "--line", "2")
        self.assertEqual(rc, 2)
        rc, _, _ = self.add("--remote", "r" * 301)
        self.assertEqual(rc, 2)

    def test_a_worktree_path_keys_to_the_main_checkout(self):
        wt = os.path.join(self.tmp, "app-wt")
        self.git(self.repo, "worktree", "add", "-q", "-b", "side", wt)
        rc, _, err = self.add(repo=wt)
        self.assertEqual(rc, 0, err)
        with open(self.store(), encoding="utf-8") as fh:
            self.assertEqual(list(json.load(fh)["repos"]), [self.repo])
        self.assertEqual(self.check(wt)["repo"], self.repo)

    def test_not_a_git_repo_refuses_add(self):
        plain = os.path.join(self.tmp, "plain")
        os.makedirs(plain)
        self.put(plain, "Cargo.toml", MANIFEST)
        rc, _, err = self.add(repo=plain)
        self.assertEqual(rc, 2, err)

    def test_add_replaces_an_entry_of_the_same_name(self):
        self.add()
        rc, _, err = self.run_orch("deps", "add", self.repo, "lib", "--path", self.dep, "--file", "Cargo.toml",
                                   "--line", "3")
        self.assertEqual(rc, 0, err)
        entries = self.check(self.repo)["entries"]
        self.assertEqual([(x["name"], x["line"]) for x in entries], [("lib", 3)])

    def test_list_all_and_one_repo_and_remove(self):
        other = os.path.realpath(self.make_repo("app2"))
        self.add()
        self.add(repo=other, name="two")
        out, _ = self.ok("deps", "list", "--json")
        self.assertEqual(sorted(json.loads(out)["repos"]), sorted([self.repo, other]))
        out, _ = self.ok("deps", "list", other, "--json")
        self.assertEqual(list(json.loads(out)["repos"]), [other])
        out, _ = self.ok("deps", "list")
        self.assertIn("lib", out)
        self.ok("deps", "remove", self.repo, "lib")
        out, _ = self.ok("deps", "list", self.repo, "--json")
        self.assertEqual(json.loads(out)["repos"], {})
        self.assertEqual(self.refuse(2, "deps", "remove", self.repo, "lib").count("not remembered"), 1)
        self.assertEqual(self.refuse(2, "deps", "check", other, "nope").count("not remembered"), 1)

    def test_orch_dir_alone_writes_under_orch_deps_and_orch_data_moves_it(self):
        self.add()
        self.assertTrue(os.path.isfile(self.store()))
        data = os.path.join(self.tmp, "data")
        rc, _, err = self.add(env={"ORCH_DATA": data})
        self.assertEqual(rc, 0, err)
        self.assertTrue(os.path.isfile(os.path.join(data, "deps", "deps.json")))
        real = os.path.join(self.home, ".claude", "orch-data", "deps", "deps.json")
        self.assertFalse(os.path.exists(real))

    def test_store_is_owner_only(self):
        if os.name == "nt":
            self.skipTest("POSIX modes")
        self.add()
        self.assertEqual(os.stat(self.store()).st_mode & 0o077, 0)
        self.assertEqual(os.stat(os.path.dirname(self.store())).st_mode & 0o077, 0)

    def test_a_corrupt_store_stops_writers_and_is_left_alone(self):
        os.makedirs(os.path.dirname(self.store()))
        for text in ("{not json", json.dumps({"v": 2, "repos": {}}), json.dumps({"v": 1, "repos": {"a": 1}})):
            with open(self.store(), "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
            rc, _, err = self.add()
            self.assertEqual(rc, 2, err)
            self.refuse(2, "deps", "remove", self.repo, "lib")
            self.refuse(2, "deps", "list")
            self.refuse(2, "deps", "check", self.repo)
            self.assertEqual(self.read(self.store()).decode("utf-8"), text)

    def test_development_copy_without_a_target_refuses_writes(self):
        rc, _, err = self.add(env={"ORCH_DIR": ""})
        self.assertEqual(rc, 1, err)

    def test_a_missing_store_lists_nothing(self):
        out, _ = self.ok("deps", "list", "--json")
        self.assertEqual(json.loads(out), {"repos": {}})
        self.assertEqual(self.check(self.repo)["entries"], [])


if __name__ == "__main__":
    unittest.main()
