"""orch map files: path reading, the selection rule and the record, on invented projects. Review files are written by
the real `orch write review` and `orch finding resolve`, the files they name by real git."""
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import unittest
from unittest import mock
from urllib.parse import unquote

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
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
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

    def record(self):
        """A digest of the record: everything under the tasks root but the logs."""
        return [(d, f, core.sha(os.path.join(d, f))) for d, _, files in sorted(os.walk(self.root)) for f in sorted(files)
                if os.path.basename(d) != ".logs"]

    def logged(self):
        return json.loads(self.read(self.root, ".logs", "map.jsonl").decode("utf-8").splitlines()[-1])

    def lesson(self, repo_name, title, summary):
        self.ok("lessons", "add", "--scope", "project", "--repo", repo_name, "--title", title, "--role", "implementer",
                "--summary", summary, "--lesson", "Do it.", "--quote", "none (observed: test)", "--review-by", "2027-01-01")

    def plan(self, d, title, goal="x", steps=()):
        text = "# %s\n\n## Summary\n\n%s\n" % (title, goal)
        if steps:
            text += "\n## Steps\n" + "".join("\n### Step %d \u2014 %s\n- files: %s\n" % (n + 1, t, f)
                                             for n, (t, f) in enumerate(steps))
        self.put(d, "plan.md", text)

    def search(self, *argv):
        return self.ok("map", "search", *argv)[0]

    def found(self, out):
        return [l.split(" (")[0] for l in out.splitlines() if l and not l.startswith((" ", "lesson ", "Names", "no "))]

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

    def test_fixed_means_closed_and_the_line(self):
        self.task("kettle")
        self.review("kettle", ("F1", "blocker", "src/a.py:2", "lid  falls\toff " + "x" * 200),
                    ("F2", "should-fix", "src/a.py"), ("F3", "nit", "src/a.py"))
        self.ok("finding", "resolve", "F1", "--text", "hinge added", "-t", "teapot/kettle")
        self.stdin("## Check of round 1\n\n- F1: resolved\n", "write", "review", "-t", "teapot/kettle")
        self.ok("finding", "resolve", "F3", "--text", "not fixed this round", "-t", "teapot/kettle")
        first, second, third = self.bugs()
        self.assertEqual((first["state"], second["state"], third["state"]),
                         ("fixed", "not confirmed fixed", "resolution written"))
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
        before = self.record()
        out = self.map_files(os.path.join(self.repo, "src", "a.py"))
        self.assertEqual(out.splitlines(), [
            "bugs reviews found (newest task first):",
            "- src/a.py: blocker, not confirmed fixed (kettle F1): lid falls off",
            "decisions:",
            "- src/a.py: D1 (kettle): Pot shape \u2014 `src/a.py` keeps one class. Status: decided",
            "- src/a.py: D2 (kettle): Narrow choice \u2014 the handle is bent. Status: decided",
            "finished tasks whose plan names these files:",
            "- kettle (2026-02-04)"])
        self.assertEqual(self.record(), before)
        self.assertEqual(self.logged()["shown"], ["teapot/kettle/F1", "teapot/kettle/D1", "teapot/kettle/D2",
                                                  "teapot/kettle"])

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


class TestSearch(MapBase):
    def test_a_title_beats_a_body_and_all_words_beat_one(self):
        self.plan(self.task("body", ended=5), "Plan: body", "the kettle whistle, once")
        self.plan(self.task("titled", ended=4), "Plan: A kettle whistle")
        self.plan(self.task("half", ended=6), "Plan: A kettle lid")
        out = self.search("kettle", "whistles")
        self.assertEqual(self.found(out), ["teapot/titled", "teapot/body", "teapot/half"])
        self.assertIn("teapot/titled (done, 2026-02-04)\n  A kettle whistle\n  matched: kettle, whistles\n", out)
        self.assertIn("  open: orch map show teapot/titled\n", out)
        self.assertEqual(out.splitlines()[-1], tm.PRIVATE_LINE)

    def test_another_project_a_milestone_title_a_decision_and_lessons_are_found(self):
        d = self.task("mug", repo_name="mugtree", state="abandoned", outcome="abandoned")
        self.plan(os.path.join(d, "m02-glaze"), "Plan: M2 cobalt glazing")
        self.put(d, "roadmap.md", "# Roadmap: mug\n\n## Decisions\n\n- **D1 Glaze oven** \u2014 hot.\n")
        self.put(os.path.join(d, "m02-glaze"), "plan.md", "# Plan: M2 cobalt glazing\n\n## Decisions\n\n"
                 "- **D2 Glaze colour** \u2014 cobalt. Status: decided\n")
        self.lesson("mugtree", "Glaze dries slowly", "Wait a day before firing a cobalt glaze.")
        out = self.search("cobalt glaze")
        self.assertIn("mugtree/mug (abandoned, 2026-02-01)\n", out)
        self.assertIn("  decisions: D2 Glaze colour\n", out)
        self.assertRegex(out, r"lesson mugtree/\d{4}-\d\d-\d\d-glaze-dries-slowly: Glaze dries slowly\n  Wait a day")

    def test_at_most_eight_tasks_and_three_lessons(self):
        for n in range(1, 11):
            self.task("kettle-%02d" % n, ended=n)
        for n in range(1, 5):
            self.lesson("teapot", "Kettle rule %d" % n, "About the kettle.")
        out = self.search("kettle")
        self.assertEqual(len(self.found(out)), 8)
        self.assertEqual(out.count("\nlesson "), 3)

    def test_the_current_task_is_left_out_and_the_search_is_logged(self):
        self.plan(self.now, "Plan: kettle")
        self.plan(self.task("old"), "Plan: kettle")
        self.assertEqual(self.found(self.search("kettle", "-t", "teapot/asker")), ["teapot/old"])
        line = self.logged()
        self.assertEqual((line["task"], line["verb"], line["query"], line["shown"]),
                         ("teapot/asker", "search", ["kettle"], ["teapot/old"]))
        self.assertEqual(line["ts"], core.DEFAULT_NOW)
        self.assertEqual(sorted(self.found(self.search("kettle"))), ["teapot/asker", "teapot/old"])
        self.assertIsNone(self.logged()["task"])

    def test_no_match_and_no_words(self):
        self.assertTrue(self.search("saucer").startswith("no task or lesson matches: saucer\n"))
        for argv in ((), ("an", "of"), ("42",)):
            self.assertIn("3 letters", self.refuse(1, "map", "search", *argv))

    def test_a_log_that_cannot_be_written_does_not_fail_the_command(self):
        self.put(self.root, ".logs", "a file where the log folder belongs")
        self.assertIn("teapot/asker", self.search("asker"))


class TestShow(MapBase):
    def test_the_page_of_a_single_plan_task(self):
        d = self.task("kettle", ended=4)
        self.plan(d, "Plan: kettle", steps=[("lid", "src/a.py, src/b.py")])
        with open(os.path.join(d, "plan.md"), "a", encoding="utf-8", newline="\n") as fh:
            fh.write("\n## Decisions\n\n- **D1 Pot shape** \u2014 round. Status: decided\n")
        self.review("kettle", ("F1", "nit", "src/b.py:2", "small"), ("F2", "blocker", "src/a.py:2", "lid falls off"))
        for slug in ("spout", "other1", "other2", "other3", "other4", "other5", "other6", "other7"):
            files = "src/a.py" if slug == "spout" else "lib/%s.py" % slug
            self.plan(self.task(slug, ended=2), "Plan: " + slug, steps=[("s", files)])
        self.plan(self.task("mug", repo_name="mugtree"), "Plan: mug", "as teapot/kettle did")
        out = self.ok("map", "show", "teapot/kettle")[0]
        lines = out.splitlines()
        self.assertEqual(lines[0], "# teapot/kettle \u2014 Brew")
        self.assertIn("- outcome: done, 2026-02-04", lines)
        for want in ("## Request", "Brew", "- 1. lid \u2014 `src/a.py`, `src/b.py`", "- D1 Pot shape", "### src/a.py",
                     "- blocker, not confirmed fixed (F2): lid falls off",
                     "- [teapot/spout](../spout/status.md) \u2014 shares src/a.py",    # no page built yet
                     "- [mugtree/mug](../../mugtree/mug/status.md) \u2014 names this task",
                     "- [plan.md](plan.md)", "- [review.md](review.md)"):
            self.assertIn(want, lines)
        self.assertLess(lines.index("### src/a.py"), lines.index("### src/b.py"))       # the blocker's file first
        self.assertEqual(lines[-1], tm.PRIVATE_LINE)

    def test_the_page_of_a_program_and_its_length(self):
        d = self.task("kettle", ended=None)
        self.put(d, "roadmap.md", "# Roadmap: A kettle in two parts\n")
        for n, part in ((1, "lid"), (2, "handle")):
            folder = os.path.join(d, "m%02d-%s" % (n, part))
            self.plan(folder, "Plan: " + part, steps=[("make the %s" % part, "src/%s.py" % part)] * 30)
            self.put(folder, "review.md", "".join("### F%d \u2014 bug %d\n- severity: nit\n- file: src/%s%d.py\n\n"
                                                  % (i, i, part, i) for i in range(1, 60)))
        lines = self.ok("map", "show", "teapot/kettle")[0].splitlines()
        self.assertEqual(lines[0], "# teapot/kettle \u2014 A kettle in two parts")
        self.assertLessEqual(len(lines), 120 + 2)                                       # the page, then the private line
        for want in ("- m01 1. make the lid \u2014 `src/lid.py`", "## Bugs by file",
                     "- [m02/plan.md](m02-handle/plan.md)", "- [roadmap.md](roadmap.md)"):
            self.assertIn(want, lines)
        self.assertTrue(any("more lines in the record" in l for l in lines))

    def test_an_unknown_task_is_refused(self):
        for name in ("teapot/saucer", "teapot", "../x", "teapot/asker/x"):
            self.assertIn("map show", self.refuse(1, "map", "show", name))

class TestBuild(MapBase):
    def pages(self):
        out = {}
        for d, _, files in os.walk(self.root):
            if "map.md" in files:
                path = os.path.join(d, "map.md")
                out[os.path.relpath(path, self.root).replace(os.sep, "/")] = (core.sha(path), os.stat(path).st_mtime_ns)
        return out

    def page(self, *parts):
        return self.read(self.root, *(parts + ("map.md",))).decode("utf-8")

    def build(self, *argv):
        return self.ok("map", "build", *(argv or ("-t", "teapot/asker")))[0]

    def assert_links_resolve(self):
        links = 0
        for rel in self.pages():
            page = os.path.join(self.root, rel)
            with open(page, encoding="utf-8") as fh:
                text = fh.read()
            for target in re.findall(r"\]\(([^)]*)\)", text):
                self.assertNotIn(" ", target)
                self.assertTrue(os.path.exists(os.path.join(os.path.dirname(page), unquote(target))), (rel, target))
                links += 1
        return links

    def test_a_task_page_and_the_project_page(self):
        d = self.task("kettle", ended=4)
        self.plan(d, "Plan: A kettle", steps=[("lid", "src/a.py")])
        self.review("kettle", ("F1", "blocker", "src/a.py:2", "lid falls off"), ("F2", "nit", "src/b.py"))
        self.review("kettle", ("S1", "high", "src/a.py"), security=True)
        self.plan(self.task("spout", ended=6), "Plan: spout", steps=[("s", "src/a.py")])
        self.lesson("teapot", "Warm the pot", "Warm it first.")
        out = self.build()
        self.assertIn("map build: 3 of 3 pages written", out)
        self.assertEqual(sorted(self.pages()), ["teapot/kettle/map.md", "teapot/map.md", "teapot/spout/map.md"])
        lines = self.page("teapot", "kettle").splitlines()
        self.assertEqual(lines[0], tm.GENERATED)
        shown = self.ok("map", "show", "teapot/kettle")[0].splitlines()[:-2]      # without the private-names line
        self.assertEqual(lines[1:], shown)
        self.assertIn("- [teapot/spout](../spout/map.md) \u2014 shares src/a.py", lines)
        lines = self.page("teapot").splitlines()
        self.assertEqual(lines[0], tm.GENERATED)
        rows = lines[lines.index("## Tasks") + 2:lines.index("## Files with the most bugs") - 1]
        self.assertEqual([r for r in rows if "asker" not in r],
                         ["- 2026-02-06, done: [spout](spout/map.md) \u2014 Brew",
                          "- 2026-02-04, done: [kettle](kettle/map.md) \u2014 A kettle"])
        self.assertIn("(asker/status.md)", rows[0] + rows[-1])
        self.assertEqual(lines[lines.index("## Files with the most bugs") + 2:][:2],
                         ["- `src/a.py` \u2014 2", "- `src/b.py` \u2014 1"])
        self.assertIn("- [lessons](LESSONS.md)", lines)
        self.assert_links_resolve()

    def test_links_across_projects_and_a_space_in_a_name(self):
        self.plan(self.task("kettle", repo_name="tea pot"), "Plan: kettle", "as teapot/mug did", [("s", "src/a.py")])
        self.plan(self.task("mug", ended=2), "Plan: mug", steps=[("s", "src/a.py")])
        self.build()
        self.assertNotIn("tea pot/map.md", self.pages())                          # the other folder: not this build's
        self.assertIn("(../../tea%20pot/kettle/status.md)", self.page("teapot", "mug"))
        self.assertIn("[tea pot](../tea%20pot) \u2014 the same checkout", self.page("teapot"))
        self.assert_links_resolve()
        self.build("--all")
        self.assertIn("- [tea pot/kettle](../../tea%20pot/kettle/map.md) \u2014 names this task",
                      self.page("teapot", "mug").splitlines())
        self.assertIn("- [teapot/mug](../../teapot/mug/map.md) \u2014 named here", self.page("tea pot", "kettle").splitlines())
        self.assertIn("[tea pot](../tea%20pot/map.md) \u2014 the same checkout", self.page("teapot"))
        self.assertGreater(self.assert_links_resolve(), 8)

    def test_a_second_build_changes_nothing_and_a_rename_is_followed(self):
        d = self.task("kettle", ended=4)
        self.plan(d, "Plan: kettle", steps=[("lid", "src/a.py")])
        self.plan(self.task("spout", ended=2), "Plan: spout", steps=[("s", "src/a.py")])
        os.makedirs(os.path.join(d, "artifacts"))
        self.put(os.path.join(d, "artifacts"), "dump.md", "big\n")
        self.build("--all")
        first = self.pages()
        self.assertIn("map build: 0 of 3 pages written", self.build("--all"))
        self.assertEqual(self.pages(), first)
        shutil.rmtree(os.path.join(d, "artifacts"))
        self.build("--all")
        self.assertEqual(self.pages(), first)
        os.rename(d, self.tdir("teapot", "urn"))
        self.build()
        self.assertIn("(../urn/map.md)", self.page("teapot", "spout"))
        self.assertIn("[urn](urn/map.md)", self.page("teapot"))
        self.assert_links_resolve()

    def test_a_file_that_most_tasks_name_links_nothing_only_in_a_large_project(self):
        for slug in ("kettle", "spout", "mug"):
            self.plan(self.task(slug, ended=2), "Plan: " + slug, steps=[("s", "src/a.py")])
        self.build()
        self.assertIn("(../spout/map.md) \u2014 shares src/a.py", self.page("teapot", "kettle"))
        for slug in ("urn", "jug"):
            self.plan(self.task(slug, ended=2), "Plan: " + slug, steps=[("s", "src/a.py")])
        self.build()                                                              # 5 of the 6 tasks name it now
        self.assertNotIn("shares src/a.py", self.page("teapot", "kettle"))

    def test_a_file_orch_did_not_write_is_left_alone(self):
        d = self.task("kettle")
        self.put(d, "map.md", "my own drawing\n")
        rc, out, err = self.run_orch("map", "build", "-t", "teapot/asker")
        self.assertEqual(rc, 1)
        self.assertIn("not a page orch generated", err)
        self.assertEqual(self.read(d, "map.md"), b"my own drawing\n")
        self.assertIn("teapot/map.md", self.pages())                              # the others are still written

    def test_a_copy_that_may_not_write_builds_nothing(self):
        d = self.task("kettle")
        with mock.patch.object(tm, "writes_allowed", return_value=False), mock.patch.dict(os.environ, self.env):
            tm.build_project(d, self.fail)
        self.assertEqual(self.pages(), {})


class TestIds(MapBase):
    """Every id orch prints, pasted into a shell, is read back by `orch cite` and `orch map show`, and counts when a plan
    writes it: a project with a space, one with a 4-hex ending, a part of a split milestone."""

    def record_of_ids(self):
        self.task("asker", ended=None, repo_name="tea pot")
        self.task("kettle", ended=2, repo_name="tea pot")
        self.review("kettle", ("F1", "blocker", "src/a.py", "lid falls off"), repo_name="tea pot")
        self.task("mug", ended=3, repo_name="mugtree-0e2f")                        # the same checkout, another name
        self.review("mug", ("F1", "nit", "src/a.py", "lid is loose"), repo_name="mugtree-0e2f")
        urn = self.task("urn", ended=4, repo_name="tea pot")
        for name, fid in (("m10-handle", "F2"), ("m10a-lid", "F3")):
            self.put(os.path.join(urn, name), "plan.md", "# Plan: %s\n\n## Summary\n\nsteamer\n" % name)
            self.put(os.path.join(urn, name), "review.md",
                     "### %s \u2014 lid of %s\n- severity: should-fix\n- file: src/a.py\n" % (fid, name))
        self.plan(self.tdir("tea pot", "asker"), "Plan: asker", steps=[("pour", "src/a.py")])
        return urn

    def show(self, name):
        return self.ok("map", "show", name)[0].splitlines()[0]

    def cite(self, ref):
        self.ok("cite", ref, "--for", "kept", "--as", "implementer", "-t", "tea pot/asker")

    def test_what_a_brief_and_a_search_print_can_be_pasted(self):
        self.record_of_ids()
        self.ok("set", "worktree=none", "-t", "tea pot/asker")
        self.ok("brief", "implement", "1", "-t", "tea pot/asker")
        briefs = os.path.join(self.tdir("tea pot", "asker"), "briefs")
        name, = os.listdir(briefs)
        section = tm.HINT_SECTION_RE.search(self.read(briefs, name).decode("utf-8")).group(0)
        command = re.search(r"`([^`]* cite [^`]*)`", section).group(1)
        words = shlex.split(command)
        template = words[words.index("cite") + 1]
        self.assertTrue(template.startswith("map/tea pot/"), command)
        printed = [m.group(1, 2) for m in re.finditer(r"\((\S+) ([FS]\d+)\): ", section)]
        self.assertEqual(sorted(printed), [("kettle", "F1"), ("urn/m10", "F2"), ("urn/m10a", "F3")])
        for ref, ident in printed:
            slug, _, milestone = ref.partition("/")
            full = (template.replace("<slug>", slug).replace("[/<mNN-name>]", "/" + milestone if milestone else "")
                    .replace("<id>", ident))
            self.cite(full)
            self.assertIn("/" + slug + " ", self.show(full))
            self.assertIn("/" + slug + " ", self.show(full[len("map/"):]))
        listed = self.ok("map", "files", "src/a.py", "-t", "tea pot/asker")[0]     # also reads the same checkout
        self.assertIn("(mug F1)", listed)
        self.cite("map/tea pot/mug/F1")                                            # a brief names its own project
        self.assertIn("mugtree-0e2f/mug", self.show("map/tea pot/mug/F1"))
        out = self.search("lid")
        opens = [shlex.split(l.split("open: ", 1)[1]) for l in out.splitlines() if "open: orch" in l]
        self.assertEqual(len(opens), 3, out)
        for argv in opens:
            self.assertEqual(argv[:3], ["orch", "map", "show"])
            self.show(argv[3])
        for ref in re.findall(r"cited (.*)", self.ok("cite", "map/tea pot/urn/m10a/F3", "--for", "x", "-t", "tea pot/asker")[0]):
            self.assertEqual(ref, "map/tea pot/urn/m10a-lid/F3")
            self.cite(ref)
            self.assertIn("urn", self.show(ref))
        text = self.ok("map", "usage")[0]
        refs = [w for l in text.splitlines() if " map/" in l or " 'map/" in l
                for w in shlex.split(l.split(" \u2014 ")[0]) if w.startswith("map/")]
        self.assertTrue(len(refs) >= 5, text)
        for ref in refs:
            self.cite(ref)
            self.show(ref)

    def test_every_written_form_counts_as_a_mention(self):
        self.record_of_ids()
        names = tm.Names(tm.dashboard.task_dirs(self.root))
        kettle, mug, urn = ("tea pot", "kettle"), ("mugtree-0e2f", "mug"), ("tea pot", "urn")
        for text, want in (("like tea pot/kettle.", kettle), ("`map/tea pot/kettle/F1`", kettle),
                           ("map/tea pot/urn/m10a-lid/F3", urn), ("see mugtree-0e2f/mug", mug), ("map/mugtree-0e2f/mug/F1", mug),
                           ("as mugtree/mug did", mug), ("(map/mugtree/mug)", mug),
                           ("~/.claude/orch-data/tasks/tea pot/kettle/plan.md", kettle)):
            self.assertEqual(names.mentioned(text), {want}, text)
        for text in ("tea pot/kettles", "xtea pot/kettle", "teapot/kettle", "map/mugtree/mug.md", "src/mugtree/mug"):
            self.assertEqual(names.mentioned(text), set(), text)
        self.task("jug", ended=5, repo_name="tea pot-1a2b")                        # a space and a 4-hex ending
        names = tm.Names(tm.dashboard.task_dirs(self.root))
        for text in ("map/tea pot-1a2b/jug", "tea pot-1a2b/jug", "as tea pot/jug did"):
            self.assertEqual(names.mentioned(text), {("tea pot-1a2b", "jug")}, text)
        for ref in ("map/tea pot-1a2b/jug", "map/tea pot/jug"):
            self.cite(ref)
            self.assertIn("tea pot-1a2b/jug", self.show(ref))
        other = os.path.join(self.projects, "birch")                              # a project on its own checkout
        os.makedirs(other)
        self.ok("init", "birch", "asker", "--repo-path", other, "--base", "main", "--mode", "standard", "--request", "x")
        asker = self.tdir("birch", "asker")
        self.plan(asker, "Plan: asker, like map/tea pot/kettle and map/mugtree/mug/F1")
        with mock.patch.dict(os.environ, self.env):
            self.assertEqual(tm.private_names(asker), ["mugtree", "mugtree-0e2f", "tea pot"])

    def test_a_part_of_a_split_milestone_is_read_in_its_order(self):
        self.record_of_ids()
        reader = tm.Reader(os.path.join(self.root, "tea pot"), self.repo)
        with mock.patch.dict(os.environ, self.env):
            later = lambda ms: [b["milestone"] for b in reader.bugs(["src/a.py"], None, "urn", ms) if b["slug"] == "urn"]
            self.assertEqual(later(11), ["m10", "m10a"])                       # newest first
            self.assertEqual(later(10), ["m10a"])                             # a finished part is earlier work
            self.assertEqual(later("m10a"), [])                               # and the bare number comes after it
            self.assertEqual([label for label, _ in tm.Index(self.root).by_name[("tea pot", "urn")].folders()],
                             ["", "m10a", "m10"])
        names = ["m11-e", "m10-d", "m10b-c", "m9-a", "m10a-b"]
        self.assertEqual(sorted(names, key=tm.milestone_order), ["m9-a", "m10a-b", "m10b-c", "m10-d", "m11-e"])
        self.assertIn("- should-fix, not confirmed fixed (m10a F3): lid of m10a-lid",
                      self.ok("map", "show", "tea pot/urn")[0].splitlines())

    def test_a_hyphenated_word_is_found_whole_and_by_its_parts(self):
        self.task("auto-update", ended=2)
        self.plan(self.task("spout", ended=3), "Plan: spout", "the windows tray-app and its installer")
        for query, want in (("auto-update", "teapot/auto-update"), ("update", "teapot/auto-update"),
                            ("tray-app", "teapot/spout"), ("tray", "teapot/spout")):
            self.assertEqual(self.found(self.search(query))[:1], [want], query)
        self.assertIn("matched: auto-update, auto, update", self.search("auto-update"))


class TestUsage(MapBase):
    """A small invented record whose numbers are known: the asker had two hint lines, both about src/a.py."""

    def classed(self, slug, *findings):
        """findings: (id, class or None, file), written by `orch write review`."""
        body = "".join("### %s \u2014 thing %s\n- severity: should-fix\n- origin: introduced\n- file: %s\n%s- resolution:\n\n"
                       % (fid, fid, file, "- class: %s\n" % cls if cls else "") for fid, cls, file in findings)
        self.stdin(body, "write", "review", "-t", "teapot/" + slug)

    def record_of_use(self):
        self.task("kettle", ended=2)
        self.classed("kettle", ("F1", "race", "src/a.py"), ("F2", "race", "src/b.py"))
        self.task("spout", ended=3)
        self.classed("spout", ("F1", None, "src/a.py"))
        self.task("mug", ended=4)
        self.classed("mug", ("F1", "race", "src/a.py"))                             # no hints: not a later finding
        self.ok("set", "task_state=abandoned", "-t", "teapot/mug")
        self.plan(self.now, "Plan: asker, after teapot/kettle", steps=[("pour", "src/a.py")])
        self.ok("set", "worktree=none", "-t", "teapot/asker")
        self.ok("brief", "implement", "1", "-t", "teapot/asker")
        briefs = os.path.join(self.now, "briefs")
        name, = os.listdir(briefs)
        brief = self.read(briefs, name).decode("utf-8")
        section = tm.HINT_SECTION_RE.search(brief).group(0).rstrip()
        self.put(briefs, "review-code-r1.md", "# Brief: code review\n\n" + section + "\n\n## Task\n\nreview it\n")
        self.put(briefs, "review-security-r1.md", "# Brief: security review\n")        # not one that gets hints
        self.classed("asker", ("F1", "race", "src/a.py"), ("F2", "race", "src/b.py"), ("F3", "leak", "src/a.py"),
                     ("F4", None, "src/a.py"))
        self.search("kettle", "-t", "teapot/asker")
        self.search("spout", "-t", "teapot/spout")
        self.ok("cite", "map/teapot/kettle/F1", "--for", "kept the lid", "--as", "implementer", "-t", "teapot/asker")
        return section

    def usage(self, *argv):
        return json.loads(self.ok("map", "usage", "--json", *argv)[0])

    def test_each_number(self):
        section = self.record_of_use()
        rows = [l for l in section.split("\n") if l.startswith("- ")]
        self.assertEqual(len(rows), 2, section)
        size = len(section.encode("utf-8"))
        before = self.record()
        log = self.read(self.root, ".logs", "map.jsonl")
        r = self.usage()
        self.assertEqual(r["hints"], {"briefs": 2, "with_section": 2, "tasks": 1, "lines": {"median": 2, "largest": 2},
                                      "bytes": {"median": size, "largest": size}})
        self.assertEqual(r["searches"], {"count": 2, "tasks": 2})
        self.assertEqual(r["plans_using_a_search"], [{"task": "teapot/asker", "names": ["teapot/kettle"]}])
        self.assertEqual(r["citations"], [{"date": core.DEFAULT_NOW[:10], "task": "teapot/asker", "role": "implementer",
                                           "ref": "map/teapot/kettle/F1", "for": "kept the lid"}])
        self.assertEqual(r["repeats"], {"later": 3, "shown": 1, "not_shown": 1})
        text = self.ok("map", "usage")[0]
        for want in ("briefs with hints: 2 of 2", "searches: 2, by 2 tasks",
                     "plans that name a task their search showed: 1", "citations of older work: 1", "kept the lid",
                     "same class and file as an older one: 2 (shown in the task's briefs: 1, not shown: 1)", "limits: "):
            self.assertIn(want, text)
        self.assertEqual((self.record(), self.read(self.root, ".logs", "map.jsonl")), (before, log))     # reads only

    def test_since_leaves_out_what_is_older_and_a_bad_date_is_refused(self):
        self.record_of_use()
        r = self.usage("--since", "2099-01-01")
        self.assertEqual((r["hints"]["briefs"], r["hints"]["lines"], r["searches"]["count"], r["citations"],
                          r["repeats"]["later"]), (0, None, 0, [], 0))
        self.assertEqual(self.usage("--since", "2000-01-01")["hints"]["briefs"], 2)
        self.assertIn("YYYY-MM-DD", self.refuse(1, "map", "usage", "--since", "yesterday"))


if __name__ == "__main__":
    unittest.main()
