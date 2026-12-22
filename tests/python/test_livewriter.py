"""orchlib.livewriter: is the earlier implementer pass still writing in the worktree? Neutral fixtures only."""
import json
import os
import subprocess
import sys
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "plugin", "bin"))

import test_flow as tf  # noqa: E402
from orchlib import livewriter as lw  # noqa: E402

T = tf.T
GIT_ENV = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")


QUIET = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def git(wt, *args):
    subprocess.run(("git", "-c", "core.hooksPath=/dev/null", "-C", wt) + args, env=GIT_ENV, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class LiveBase(tf.FlowBase):
    def setUp(self):
        tf.FlowBase.setUp(self)
        self.procs = []
        self.pids = []
        self.wt = os.path.realpath(os.path.join(self.tmp, "wt"))
        os.makedirs(self.wt)
        git(self.wt, "init", "-q")
        git(self.wt, "commit", "-q", "--allow-empty", "-m", "one")
        self.ok("set", "worktree=%s" % self.wt, "-t", T)
        self.addCleanup(self.reap)

    def reap(self):
        for p in self.procs:
            try:
                os.killpg(p.pid, 9)         # the process group: a shell's own `sleep` goes with it
            except OSError:
                pass
            p.wait()
        for pid in self.pids:
            if os.name == "nt":            # Git's sh prints its own ids: os.kill would end whatever Windows process has that number
                continue
            try:
                os.kill(pid, 9)
            except OSError:
                pass

    def own_child(self, cwd):
        """A `sleep` that is a child of this test process (orch's own `git status` is such a process in production)."""
        p = subprocess.Popen(["sleep", "30"], cwd=cwd, start_new_session=True, **QUIET)
        self.procs.append(p)
        return p

    def sleeper(self, cwd):
        """A `sleep` that is not ours (the earlier implementer's `uv`): its shell exits, so it is reparented to init."""
        out = subprocess.run(["sh", "-c", "sleep 30 >/dev/null 2>&1 </dev/null & echo $!"], cwd=cwd,
                             stdout=subprocess.PIPE, encoding="utf-8", check=True).stdout
        pid = int(out.strip())
        self.pids.append(pid)

        class P:
            pass
        P.pid = pid
        return P

    def write(self, name, age=0):
        path = os.path.join(self.wt, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("x\n")
        t = time.time() - age
        os.utime(path, (t, t))
        return path

    def jr(self, *recs):
        out = []
        for i, (kind, role, extra) in enumerate(recs):
            r = {"ts": "2026-03-01T10:%02dZ" % i, "kind": kind, "role": role}
            r.update(extra)
            out.append(r)
        return out

    def check(self, journal, role="implementer", reused=False):
        err = mock.Mock()
        with mock.patch.object(lw, "warn_stderr", err):
            items = lw.check(self.d, journal, role, time.time(), reused=reused, home=os.path.join(self.tmp, "nohome"))
        return items, [c.args[0] for c in err.call_args_list]

    OPEN = (("spawn", "implementer", {}),)


class TestProbes(LiveBase):
    def test_a_done_return_means_no_probe_at_all(self):
        j = self.jr(("spawn", "implementer", {}), ("return", "implementer", {"outcome": "done"}))
        self.write("a.txt")
        with mock.patch.object(lw.subprocess, "run") as run, mock.patch.object(lw, "_cwds") as cwds:
            items, errs = self.check(j)
        self.assertEqual((items, errs), ([], []))
        run.assert_not_called()
        cwds.assert_not_called()

    def test_other_roles_and_reused_are_not_checked(self):
        self.write("a.txt")
        self.assertEqual(self.check(self.jr(("spawn", "code-reviewer", {})), role="code-reviewer")[0], [])
        self.assertEqual(self.check(self.jr(*self.OPEN), reused=True)[0], [])

    def test_a_file_written_now_after_an_open_spawn_is_evidence(self):
        self.write("src/a.txt", age=10)
        items, errs = self.check(self.jr(*self.OPEN))
        self.assertEqual(errs, [])
        self.assertEqual(len(items), 1)
        self.assertRegex(items[0], r"^uncommitted src/a\.txt changed \d+s ago$")

    def test_a_count_of_more_files_is_named(self):
        self.write("a.txt")
        self.write("b.txt", age=5)
        items, _ = self.check(self.jr(*self.OPEN))
        self.assertRegex(items[0], r"^uncommitted a\.txt changed \d+s ago \(\+1 more\)$")

    def test_a_file_older_than_five_minutes_is_nothing(self):
        self.write("a.txt", age=lw.LIVE_SEC + 30)
        self.assertEqual(self.check(self.jr(*self.OPEN))[0], [])

    def test_a_committed_clean_tree_is_nothing(self):
        self.write("a.txt")
        git(self.wt, "add", "a.txt")
        git(self.wt, "commit", "-q", "-m", "two")
        self.assertEqual(self.check(self.jr(*self.OPEN))[0], [])

    def test_a_stopped_return_still_probes_and_a_child_process_is_named_by_pid(self):
        p = self.sleeper(self.wt)
        j = self.jr(("spawn", "implementer", {}), ("return", "implementer", {"outcome": "stopped"}))
        items, errs = self.check(j)
        self.assertEqual(errs, [])
        self.assertIn("process %d sleep in worktree" % p.pid, items)

    def test_a_process_below_the_worktree_counts_and_one_elsewhere_does_not(self):
        sub = os.path.join(self.wt, "deep", "er")
        os.makedirs(sub)
        inside = self.sleeper(sub)
        outside = self.sleeper(self.tmp)
        items, _ = self.check(self.jr(*self.OPEN))
        self.assertTrue(any("process %d " % inside.pid in x for x in items), items)
        self.assertFalse(any("process %d " % outside.pid in x for x in items), items)

    def test_the_test_process_itself_in_the_worktree_is_not_reported(self):
        old = os.getcwd()
        os.chdir(self.wt)
        self.addCleanup(os.chdir, old)
        items, errs = self.check(self.jr(*self.OPEN))
        self.assertEqual((items, errs), ([], []))

    def test_a_child_of_this_process_in_the_worktree_is_not_reported_but_a_stranger_is(self):
        mine = self.own_child(self.wt)
        grand = subprocess.Popen(["sh", "-c", "sleep 30 & wait"], cwd=self.wt, start_new_session=True, **QUIET)       # a grandchild's parent is our child
        self.procs.append(grand)
        stranger = self.sleeper(self.wt)
        time.sleep(0.3)
        items, errs = self.check(self.jr(*self.OPEN))
        self.assertEqual(errs, [])
        self.assertEqual(items, ["process %d sleep in worktree" % stranger.pid])
        self.assertFalse(any(str(mine.pid) in x or str(grand.pid) in x for x in items), items)

    def test_at_most_three_processes(self):
        for _ in range(5):
            self.sleeper(self.wt)
        items, _ = self.check(self.jr(*self.OPEN))
        self.assertEqual(len(items), 3)

    def test_an_implementer_part_uses_the_worktree_on_its_branch(self):
        part = os.path.realpath(os.path.join(self.tmp, "part-c"))
        git(self.wt, "worktree", "add", "-q", "-b", "orch/add-login--c", part)
        p = self.sleeper(part)
        self.write("main-only.txt")           # in the task worktree: not the part's
        j = self.jr(("spawn", "implementer:c", {}))
        items, errs = self.check(j, role="implementer:c")
        self.assertEqual(errs, [])
        self.assertEqual(items, ["process %d sleep in worktree" % p.pid])
        # a part with no worktree: no evidence from files or processes, and it says so
        items, errs = self.check(self.jr(("spawn", "implementer:z", {})), role="implementer:z")
        self.assertEqual(items, [])
        self.assertTrue(any("no worktree found for implementer:z" in e for e in errs), errs)

    def test_lsof_missing_or_timing_out_does_not_raise(self):
        self.write("a.txt")
        with mock.patch.object(lw, "_cwds", side_effect=FileNotFoundError("lsof")):
            items, errs = self.check(self.jr(*self.OPEN))
        self.assertEqual(len(items), 1)                    # the file probe still ran
        self.assertTrue(any("processes unavailable" in e for e in errs), errs)
        with mock.patch.object(lw, "_cwds", side_effect=subprocess.TimeoutExpired("lsof", 4)):
            items, errs = self.check(self.jr(*self.OPEN))
        self.assertTrue(any("processes unavailable (timed out)" in e for e in errs), errs)

    def test_git_failing_adds_nothing_and_says_so(self):
        with mock.patch.object(lw, "probe_files", side_effect=subprocess.TimeoutExpired("git", 5)):
            items, errs = self.check(self.jr(*self.OPEN))
        self.assertEqual(items, [])
        self.assertTrue(any("files unavailable" in e for e in errs), errs)

    def test_transcript_running_is_evidence_finished_is_not(self):
        now = time.time()
        for state, since, n in (("running", now - 10, 1), ("busy", now - 10, 1), ("running", now - 900, 0),
                                ("finished", now - 10, 0), ("job-ended", now - 10, 0), (None, None, 0)):
            with mock.patch("orchlib.usage.harness_state", return_value=(state, since)):
                items, _ = self.check(self.jr(("spawn", "implementer", {"session": "s1", "agent_id": "abc123"})))
            self.assertEqual(len(items), n, (state, items))
            if n:
                self.assertRegex(items[0], r"^transcript written \d+s ago \(agent abc123\)$")

    def test_transcript_waiting_is_evidence(self):
        with mock.patch("orchlib.usage.harness_state", return_value=("waiting", time.time() - 3000)):
            items, _ = self.check(self.jr(*self.OPEN))
        self.assertEqual(items, ["agent waiting on its own background job (agent ?)"])


class TestSpawnIntegration(LiveBase):
    def spawn_impl(self, now, *extra):
        return self.ok("spawn", "implementer", "--agent", "orch:implementer", "--tier", "sonnet/high", *extra,
                       env=dict(self.ok_usage, ORCH_NOW=now))

    def test_the_warning_is_printed_journaled_and_logged_and_the_spawn_goes_ahead(self):
        self.spawn_impl("2026-03-01T10:00Z")
        self.write("a.txt")
        rc, out, err = self.run_orch("spawn", "implementer", "--agent", "orch:implementer", "--tier", "sonnet/high",
                                     env=dict(self.ok_usage, ORCH_NOW="2026-03-01T10:20Z"))
        self.assertEqual(rc, 0, err)
        self.assertIn("live writer: uncommitted a.txt changed", out)
        self.assertIn("live writer: uncommitted a.txt changed", err)
        spawns = [r for r in self.journal() if r["kind"] == "spawn"]
        self.assertEqual(len(spawns), 2)
        self.assertNotIn("live_writer", spawns[0])
        self.assertEqual(len(spawns[1]["live_writer"]), 1)
        self.assertRegex(spawns[1]["live_writer"][0], r"^uncommitted a\.txt changed \d+s ago$")
        with open(os.path.join(self.d, "log.md"), encoding="utf-8") as fh:
            self.assertIn("live writer: uncommitted a.txt", fh.read())

    def test_no_evidence_means_no_field_and_no_line(self):
        self.spawn_impl("2026-03-01T10:00Z")
        rc, out, err = self.run_orch("spawn", "implementer", "--agent", "orch:implementer", "--tier", "sonnet/high",
                                     env=dict(self.ok_usage, ORCH_NOW="2026-03-01T10:20Z"))
        self.assertEqual(rc, 0, err)
        self.assertNotIn("live writer", out + err)
        self.assertNotIn("live_writer", [r for r in self.journal() if r["kind"] == "spawn"][-1])

    def test_a_done_return_skips_the_probe(self):
        self.spawn_impl("2026-03-01T10:00Z")
        self.ok("return", "implementer", "--outcome", "done", env=dict(self.ok_usage, ORCH_NOW="2026-03-01T10:10Z"))
        self.write("a.txt")
        rc, out, err = self.run_orch("spawn", "implementer", "--agent", "orch:implementer", "--tier", "sonnet/high",
                                     env=dict(self.ok_usage, ORCH_NOW="2026-03-01T10:20Z"))
        self.assertEqual(rc, 0, err)
        self.assertNotIn("live writer", out + err)

    def test_reused_skips_the_probe(self):
        self.spawn_impl("2026-03-01T10:00Z")
        self.ok("return", "implementer", "--outcome", "done", env=dict(self.ok_usage, ORCH_NOW="2026-03-01T10:10Z"))
        self.write("a.txt")
        out, err = self.spawn_impl("2026-03-01T10:20Z", "--reused")
        self.assertNotIn("live writer", out + err)


if __name__ == "__main__":
    unittest.main()
