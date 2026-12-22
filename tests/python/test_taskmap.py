"""orch map files: path reading, the selection rule and the record, on invented projects. Review files are written by
the real `orch write review` and `orch finding resolve`, the files they name by real git."""
import io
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
from orchlib import merge, taskmap as tm  # noqa: E402

REPO = "/home/u/Projects/teapot"
ENDED = "2026-02-%02dT10:00Z"


class TestRepoPaths(unittest.TestCase):
    def paths(self, value, repos=(REPO,), worktrees=()):
        return tm.repo_paths(value, repos, worktrees)

    def test_worktree_paths_of_both_layouts(self):
        self.assertEqual(self.paths(REPO + "/.claude/worktrees/orch-kettle/src/a.py:12"), ["src/a.py"])
        self.assertEqual(self.paths("/home/u/Projects/teapot-worktrees/orch-kettle/src/a.py:12"), ["src/a.py"])
        self.assertEqual(self.paths("/srv/trees/x/src/a.py", worktrees=["/srv/trees/x"]), ["src/a.py"])
        self.assertEqual(self.paths(".claude/worktrees/orch-kettle/src/a.py"), ["src/a.py"])

    def test_absolute_and_relative_and_line_suffixes(self):
        for value in (REPO + "/src/a.py", REPO + "/src/a.py:12", "src/a.py:12-15", "src/a.py:12\u201315",
                      "src/a.py:12-15, :40 (note)", "src/a.py#L3", "`src/a.py:12`", "./src/a.py", "W/src/a.py:3",
                      ".../src/a.py", "test: src/a.py:9", "called from src/a.py:641", "[src/a.py](src/a.py)",
                      "src/a.py (lines 3-4)."):
            self.assertEqual(self.paths(value), ["src/a.py"], value)

    def test_several_files_on_one_line(self):
        value = "`%s/src/a.py:1`; src/b.py:2 and docs/c.md (also tests/test_a.py:9, :14), README.md" % REPO
        self.assertEqual(self.paths(value), ["src/a.py", "src/b.py", "docs/c.md", "tests/test_a.py", "README.md"])
        self.assertEqual(self.paths("src/a.py:2 (see other.py:5) or so"), ["src/a.py"])   # a bare name in a note

    def test_a_repo_path_with_a_space(self):
        repo = "/home/u/Projects/Project Tea"
        self.assertEqual(self.paths("`%s/src/a.cs:473` (with `:528`)" % repo, [repo]), ["src/a.cs"])
        self.assertEqual(self.paths("%s/.claude/worktrees/orch-x/src/My Views/Pot.cs:8-11" % repo, [repo]),
                         ["src/My Views/Pot.cs"])
        self.assertEqual(self.paths("src/My Views/Pot.cs:8-11"), ["src/My Views/Pot.cs"])
        self.assertEqual(self.paths("src/a.py docs/b.md"), ["src/a.py", "docs/b.md"])

    def test_windows_separators(self):
        self.assertEqual(self.paths("src\\app\\main.rs:3"), ["src/app/main.rs"])
        self.assertEqual(self.paths("C:\\work\\teapot\\src\\a.py:3", ["C:\\work\\teapot"]), ["src/a.py"])
        self.assertEqual(self.paths("C:/work/other/src/a.py:3", ["C:\\work\\teapot"]), [])

    def test_what_cannot_be_read_gives_no_path(self):
        for value in ("", "the session handling", "docs, all of them", "src/*.ts", "/elsewhere/other/src/a.py:3",
                      "/elsewhere/other/.claude/worktrees/x/src/a.py", "../sibling/a.py", "`log.append('x')`",
                      "~/notes/a.py"):
            self.assertEqual(self.paths(value), [], value)

    def test_a_folder_in_brackets_stays_in_the_path(self):
        self.assertEqual(self.paths("app/(auth)/[id]/page.tsx:3"), ["app/(auth)/[id]/page.tsx"])

    def test_command_line_paths(self):
        self.assertEqual(tm.arg_path("./src/a.py:3", [REPO]), "src/a.py")
        self.assertEqual(tm.arg_path(REPO + "/.claude/worktrees/orch-x/src/a.py", [REPO]), "src/a.py")
        self.assertIsNone(tm.arg_path("/elsewhere/a.py", [REPO]))
        self.assertIsNone(tm.arg_path("../a.py", [REPO]))

    def test_a_name_in_a_text(self):
        self.assertTrue(tm.names_file("keep worker.py small", "src/core/worker.py"))
        self.assertTrue(tm.names_file("edit src/core/worker.py.", "src/core/worker.py"))
        self.assertFalse(tm.names_file("other/worker.py stays", "src/core/worker.py"))
        self.assertFalse(tm.names_file("see coworker.py", "src/core/worker.py"))
        self.assertFalse(tm.names_file("a.py is short", "src/a.py"))


class TestRenames(unittest.TestCase):
    def test_a_chain_is_followed_and_a_cycle_stops(self):
        self.assertEqual(tm.present_path("a", {"a": "b", "b": "c"}), "c")
        self.assertEqual(tm.present_path("b", {"a": "b", "b": "a"}), "a")

    def test_a_git_failure_means_no_renames(self):
        self.assertEqual(tm.renames("/no/such/folder"), {})
        with mock.patch.object(merge, "_exec", lambda argv, timeout: (124, "", "timed out")):
            self.assertEqual(tm.renames(HERE), {})


class MapBase(core.Base):
    def setUp(self):
        core.Base.setUp(self)
        self.env["ORCH_TASK"] = ""
        self.projects = os.path.join(self.tmp, "Projects")
        self.repo = os.path.join(self.projects, "teapot")
        os.makedirs(self.repo)
        self.git("init", "-q", "-b", "main")
        self.commit_file("src/a.py")
        self.now = self.task("asker", ended=None)

    # -- fixtures --------------------------------------------------------------------------------

    def git(self, *argv):
        env = dict(os.environ, HOME=self.home, GIT_CONFIG_NOSYSTEM="1", GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@x.test",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@x.test")
        subprocess.run(["git", "-C", self.repo] + list(argv), env=env, check=True, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)

    def commit_file(self, rel, body="one\ntwo\nthree\n"):
        path = os.path.join(self.repo, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(body)
        self.git("add", rel)
        self.git("commit", "-q", "-m", "add " + rel)

    def put(self, folder, name, text):
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, name), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)

    def task(self, slug, ended=1, repo_name="teapot", state="done", outcome="merged"):
        """A task made by `orch init`; `ended` is the February day its task_end is journalled on (None: still active)."""
        self.ok("init", repo_name, slug, "--repo-path", self.repo, "--base", "main", "--mode", "standard",
                "--request", "Brew")
        d = self.tdir(repo_name, slug)
        self.put(d, "plan.md", "# Plan: %s\n\n## Summary\n\nx\n" % slug)
        if ended is not None:
            self.ok("journal", "task_end", "outcome=%s" % outcome, "--ts", ENDED % ended, "-t", "%s/%s" % (repo_name, slug))
            self.ok("set", "task_state=%s" % state, "-t", "%s/%s" % (repo_name, slug))
        return d

    def stdin(self, body, *argv):
        with mock.patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(body.encode("utf-8")))):
            return self.ok(*argv)

    def review(self, slug, *findings, **kw):
        """findings: (id, severity, file[, summary]); written by `orch write review` (into `ms` for a milestone)."""
        repo_name = kw.get("repo_name", "teapot")
        security = kw.get("security", False)
        blocks = []
        for row in findings:
            fid, severity, file = row[:3]
            summary = row[3] if len(row) > 3 else "thing %s" % fid
            origin = "" if security else "- origin: introduced\n"
            blocks.append("### %s \u2014 %s\n- severity: %s\n%s- file: %s\n- resolution:\n" % (fid, summary, severity, origin, file))
        self.stdin("\n".join(blocks), "write", "review", *(["--security"] if security else []),
                   "-t", "%s/%s" % (repo_name, slug))

    def bugs(self, files=("src/a.py",), **kw):
        reader = tm.Reader(os.path.join(self.root, "teapot"), self.repo)
        with mock.patch.dict(os.environ, self.env):
            return reader.bugs(list(files), kw.pop("before", None), **kw)

    def decisions(self, files=("src/a.py",), **kw):
        reader = tm.Reader(os.path.join(self.root, "teapot"), self.repo)
        with mock.patch.dict(os.environ, self.env):
            return reader.decisions(list(files), None, **kw)

    def ids(self, bugs):
        return [(b["slug"], b["id"]) for b in bugs]

    def map_files(self, *paths):
        return self.ok("map", "files", *(list(paths) + ["-t", "teapot/asker"]))[0]


class TestSelection(MapBase):
    def test_a_nit_on_code_is_shown_and_one_on_a_document_is_not(self):
        self.task("kettle")
        self.review("kettle", ("F1", "nit", "src/a.py:1"), ("F2", "nit", "docs/guide.md:3"),
                    ("F3", "should-fix", "docs/guide.md:9"))
        self.assertEqual(self.ids(self.bugs(["src/a.py", "docs/guide.md"])), [("kettle", "F3"), ("kettle", "F1")])

    def test_four_per_file_and_six_in_all(self):
        self.task("kettle")
        self.review("kettle", *[("F%d" % n, "should-fix", "src/a.py:%d" % n) for n in range(1, 6)])
        self.assertEqual([b["id"] for b in self.bugs()], ["F1", "F2", "F3", "F4"])
        self.task("spout", ended=2)
        self.review("spout", ("F1", "nit", "src/b.py"), ("F2", "nit", "src/b.py"), ("F3", "nit", "src/c.py"))
        got = self.bugs(["src/a.py", "src/b.py", "src/c.py"])
        self.assertEqual(self.ids(got), [("spout", "F1"), ("spout", "F2"), ("spout", "F3"), ("kettle", "F1"),
                                         ("kettle", "F2"), ("kettle", "F3")])

    def test_newest_task_first_then_severity_then_number(self):
        self.task("older", ended=3)
        self.task("newer", ended=9)
        self.review("older", ("F1", "blocker", "src/a.py"))
        self.review("newer", ("F1", "nit", "src/a.py"), ("F2", "should-fix", "src/a.py"), ("F3", "nit", "src/a.py"))
        self.assertEqual(self.ids(self.bugs()), [("newer", "F2"), ("newer", "F1"), ("newer", "F3"), ("older", "F1")])
        self.assertEqual(self.ids(self.bugs(before=tm.prune._epoch(ENDED % 5))), [("older", "F1")])

    def test_abandoned_unfinished_and_disputed_are_left_out(self):
        self.task("dropped", state="abandoned", outcome="abandoned")
        self.task("running", ended=None)
        self.task("kettle")
        for slug in ("dropped", "running", "kettle"):
            self.review(slug, ("F1", "blocker", "src/a.py"))
        self.review("kettle", ("F2", "blocker", "src/a.py"))
        self.stdin("## Round 2\n\n- F2: disputed \u2014 not real\n", "write", "review", "-t", "teapot/kettle")
        self.assertEqual(self.ids(self.bugs()), [("kettle", "F1")])

    def test_fixed_means_closed_or_resolved_and_the_line(self):
        self.task("kettle")
        self.review("kettle", ("F1", "blocker", "src/a.py:2", "lid  falls\toff " + "x" * 200),
                    ("F2", "should-fix", "src/a.py"))
        self.ok("finding", "resolve", "F1", "--text", "hinge added", "-t", "teapot/kettle")
        first, second = self.bugs()
        self.assertEqual((first["fixed"], second["fixed"]), (True, False))
        line = tm.bug_line(first)
        self.assertTrue(line.startswith("- src/a.py: blocker, fixed (kettle F1): lid falls off xxx"), line)
        self.assertEqual(len(first["summary"]), 150)
        self.assertEqual(tm.bug_line(second), "- src/a.py: should-fix, not confirmed fixed (kettle F2): thing F2")

    def test_a_security_low_on_code_is_shown(self):
        self.task("kettle")
        self.review("kettle", ("S1", "low", "src/a.py:2"), security=True)
        self.assertEqual(self.ids(self.bugs()), [("kettle", "S1")])

    def test_earlier_milestones_of_the_own_program_but_not_its_own_or_later_ones(self):
        for n in (1, 2, 3):
            folder = os.path.join(self.now, "m%02d-part" % n)
            self.put(folder, "plan.md", "# Plan\n\n## Summary\n\nx\n")
            self.put(folder, "review.md", "### F%d \u2014 milestone %d\n- severity: nit\n- file: src/a.py\n" % (n, n))
        self.task("kettle", ended=9)
        self.review("kettle", ("F7", "blocker", "src/a.py"))
        got = self.bugs(own_slug="asker", own_ms=3)
        self.assertEqual([(b["ref"], b["id"]) for b in got], [("asker/m02", "F2"), ("asker/m01", "F1"), ("kettle", "F7")])
        self.assertEqual(self.ids(self.bugs(own_slug="asker")), [("kettle", "F7")])

    def test_another_folder_with_the_same_repo_counts_and_another_repo_does_not(self):
        self.task("kettle", repo_name="teapot-0a1b")
        self.review("kettle", ("F1", "blocker", "src/a.py"), repo_name="teapot-0a1b")
        other = self.task("mug", repo_name="teapot-9f9f")
        self.review("mug", ("F1", "blocker", "src/a.py"), repo_name="teapot-9f9f")
        with open(os.path.join(other, "status.md"), encoding="utf-8") as fh:
            text = fh.read()
        self.put(other, "status.md", text.replace(self.repo, os.path.join(self.projects, "mugtree")))
        self.assertEqual(self.ids(self.bugs()), [("kettle", "F1")])
        # a brief's reader looks only at folders of this name; the command also finds one under any other name
        self.task("jug", repo_name="jugtree")
        self.review("jug", ("F1", "blocker", "src/a.py"), repo_name="jugtree")
        with mock.patch.dict(os.environ, self.env):
            near = tm.Reader(os.path.join(self.root, "teapot"), self.repo, near=True).bugs(["src/a.py"])
        self.assertEqual(self.ids(near), [("kettle", "F1")])
        self.assertEqual(self.ids(self.bugs()), [("jug", "F1"), ("kettle", "F1")])

    def test_a_renamed_file_shows_the_bugs_of_its_old_path(self):
        self.task("kettle")
        self.review("kettle", ("F1", "blocker", self.repo + "/.claude/worktrees/orch-kettle/src/a.py:2"))
        self.git("mv", "src/a.py", "src/b.py")
        self.git("commit", "-q", "-m", "rename")
        self.git("mv", "src/b.py", "src/pot.py")
        self.git("commit", "-q", "-m", "rename again")
        got = self.bugs(["src/pot.py"])
        self.assertEqual([(b["file"], b["id"]) for b in got], [("src/pot.py", "F1")])

    def test_a_broken_review_or_task_leaves_the_rest(self):
        d = self.task("kettle")
        self.review("kettle", ("F1", "blocker", "src/a.py"))
        os.makedirs(os.path.join(d, "security-review.md"))
        broken = self.task("cracked")
        os.makedirs(os.path.join(broken, "review.md"))
        with open(os.path.join(broken, "plan.md"), "wb") as fh:
            fh.write(b"\xff\x00## Decisions\n")
        self.assertEqual(self.ids(self.bugs()), [("kettle", "F1")])
        self.assertEqual(self.decisions(), [])


PLAN = """# Plan: %(slug)s

## Summary

x

## Decisions

- **D1 Pot shape** \u2014 `src/a.py` keeps one class. Status: decided
- **D2 Narrow choice** \u2014 the handle is bent. Status: decided
- **D3 Wide choice** \u2014 every file is blue. Status: decided
- **D4 Unrelated** \u2014 nothing. Status: decided

## Steps

### Step 1 \u2014 narrow
- files: src/a.py, src/b.py
- do: as D2 says.

### Step 2 \u2014 wide
- files: src/a.py, src/b.py, src/c.py, src/d.py
- do: as D3 says.
"""


class TestDecisions(MapBase):
    def test_named_first_then_cited_by_a_narrow_step(self):
        d = self.task("kettle")
        self.put(d, "plan.md", PLAN % {"slug": "kettle"})
        got = self.decisions()
        self.assertEqual([x["id"] for x in got], ["D1", "D2"])
        self.assertEqual(tm.decision_line(got[0]),
                         "- src/a.py: D1 (kettle): Pot shape \u2014 `src/a.py` keeps one class. Status: decided")
        self.assertEqual(self.decisions(["src/d.py"]), [])          # D3: cited only by the wide step

    def test_two_at_most_and_the_latest_text(self):
        for day, slug in ((3, "older"), (9, "newer")):
            d = self.task(slug, ended=day)
            self.put(d, "plan.md", PLAN % {"slug": slug} + "\n## Revision 1\n\n### Decisions amended\n"
                     "- **D1 (amended) Pot shape** \u2014 `src/a.py` holds two. Status: decided\n")
        got = self.decisions()
        self.assertEqual([(x["slug"], x["id"]) for x in got], [("newer", "D1"), ("older", "D1")])
        self.assertIn("holds two", got[0]["text"])


class TestDecisionTitle(unittest.TestCase):
    def test_the_title_only(self):
        for did, entry, title in (("D1", "- **D1 Pot shape** \u2014 one class. Status: decided", "Pot shape"),
                                  ("D12", "- **D12** Overlap: build now, merge later. Then more.",
                                   "Overlap: build now, merge later"),
                                  ("D2", "### D2 \u2014 Task inference\nOnly the verbs.", "Task inference"),
                                  ("D3", "- **D3 (amended) Lid** \u2014 new.", "Lid")):
            self.assertEqual(tm.decision_title(entry, did), title)


class TestMapFiles(MapBase):
    def test_nothing_found(self):
        self.assertEqual(self.map_files("src/a.py"), "nothing found in earlier tasks for src/a.py\n")

    def test_prints_bugs_decisions_and_tasks_and_writes_nothing(self):
        d = self.task("kettle", ended=4)
        self.put(d, "plan.md", PLAN % {"slug": "kettle"})
        self.review("kettle", ("F1", "blocker", "src/a.py:2", "lid falls off"))
        before = core.tree_hash(self.root)
        out = self.map_files(os.path.join(self.repo, "src", "a.py"))
        self.assertEqual(out.splitlines(), [
            "bugs reviews found (newest task first):",
            "- src/a.py: blocker, not confirmed fixed (kettle F1): lid falls off",
            "decisions:",
            "- src/a.py: D1 (kettle): Pot shape \u2014 `src/a.py` keeps one class. Status: decided",
            "- src/a.py: D2 (kettle): Narrow choice \u2014 the handle is bent. Status: decided",
            "finished tasks whose plan names these files:",
            "- kettle (2026-02-04)"])
        self.assertEqual(core.tree_hash(self.root), before)

    def test_the_command_is_not_cut_to_four_of_one_file(self):
        self.task("kettle")
        self.review("kettle", *[("F%d" % n, "nit", "src/a.py:%d" % n) for n in range(1, 15)])
        self.assertEqual(sum(1 for l in self.map_files("src/a.py").splitlines() if ", " in l and l.startswith("- ")), 12)

    def test_the_newest_five_tasks_that_name_the_file(self):
        for day in range(1, 8):
            d = self.task("t%d" % day, ended=day)
            self.put(d, "plan.md", "# Plan\n\n## Summary\n\nsee src/a.py\n")
        out = self.map_files("src/a.py")
        self.assertEqual([l.split()[1] for l in out.splitlines()[1:]], ["t7", "t6", "t5", "t4", "t3"])

    def test_a_task_with_milestones_is_named_once(self):
        d = self.task("kettle")
        for folder in (d, os.path.join(d, "m01-lid"), os.path.join(d, "m02-handle")):
            self.put(folder, "plan.md", "# Plan\n\n## Summary\n\nsee src/a.py\n")
        self.assertEqual(self.map_files("src/a.py").splitlines()[1:], ["- kettle (2026-02-01)"])

    def test_a_finished_task_named_by_t_is_an_earlier_one(self):
        self.task("kettle")
        self.review("kettle", ("F1", "blocker", "src/a.py"))
        out = self.ok("map", "files", "src/a.py", "-t", "teapot/kettle")[0]
        self.assertIn("(kettle F1)", out)

    def test_refusals(self):
        self.assertIn("is not a path inside", self.refuse(1, "map", "files", "/elsewhere/a.py", "-t", "teapot/asker"))
        self.assertIn("map takes an action", self.refuse(1, "map", "-t", "teapot/asker"))


if __name__ == "__main__":
    unittest.main()
