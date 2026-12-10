"""orch current and orch install-instructions. Neutral fixtures only."""
import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
BIN = os.path.join(os.path.dirname(os.path.dirname(HERE)), "plugin", "bin")
sys.path.insert(0, BIN)

from orchlib import current, instructions  # noqa: E402

LAUNCHER = os.path.join(BIN, "orch")


def run(args, cwd, orch_dir):
    env = dict(os.environ, ORCH_DIR=orch_dir)
    return subprocess.run([sys.executable, LAUNCHER] + args, cwd=cwd, env=env, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, encoding="utf-8", errors="replace")


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", cwd] + list(args),
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.orch = os.path.join(self.tmp, "orch")
        os.makedirs(self.orch)


class Current(Base):
    def setUp(self):
        Base.setUp(self)
        self.repo = os.path.join(self.tmp, "proj")
        os.makedirs(self.repo)
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "x")

    def task(self, repo_name, slug, repo_path, state="implementing", worktree="none", age_days=1):
        d = os.path.join(self.orch, repo_name, slug)
        os.makedirs(d)
        p = os.path.join(d, "status.md")
        with open(p, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("# Status: %s\n\n- task_state: %s\n- repo: %s\n- worktree: %s\n" % (slug, state, repo_path, worktree))
        then = time.time() - age_days * 86400
        os.utime(p, (then, then))

    def action(self, cwd):
        res = run(["current"], cwd, self.orch)
        self.assertEqual(res.returncode, 0, res.stderr)
        return next(l for l in res.stdout.splitlines() if l.startswith("action:")).split(" ", 1)[1], res.stdout

    def test_one_live_task_resumes(self):
        self.task("proj", "a", self.repo)
        self.assertEqual(self.action(self.repo)[0], "resume proj/a")

    def test_subdirectory_resumes(self):
        self.task("proj", "a", self.repo)
        sub = os.path.join(self.repo, "src")
        os.makedirs(sub)
        self.assertEqual(self.action(sub)[0], "resume proj/a")

    def test_linked_worktree_picks_its_own_task(self):
        wt = os.path.join(self.tmp, "wt")
        git(self.repo, "worktree", "add", "-q", "-b", "orch/b", wt)
        self.task("proj", "a", self.repo)
        self.task("proj", "b", self.repo, worktree=wt)
        self.assertEqual(self.action(wt)[0], "resume proj/b")
        self.assertEqual(self.action(self.repo)[0], "ask")

    def test_several_live_tasks_ask(self):
        self.task("proj", "a", self.repo)
        self.task("proj", "b", self.repo)
        self.assertEqual(self.action(self.repo)[0], "ask")

    def test_only_stale_task_asks(self):
        self.task("proj", "a", self.repo, age_days=8)
        self.assertEqual(self.action(self.repo)[0], "ask")

    def test_stale_leftover_does_not_block_the_live_task(self):
        self.task("proj", "a", self.repo)
        self.task("proj", "old", self.repo, age_days=8)
        self.assertEqual(self.action(self.repo)[0], "resume proj/a")

    def test_task_touched_minutes_ago_asks(self):
        self.task("proj", "a", self.repo, age_days=0)
        action, out = self.action(self.repo)
        self.assertEqual(action, "ask")
        self.assertIn("another session may be active", out)

    def test_a_task_the_user_paused_is_never_resumed(self):
        self.task("proj", "a", self.repo, state="paused_user")
        action, out = self.action(self.repo)
        self.assertEqual(action, "ask")
        self.assertIn("proj/a was paused by the user: ask before going on", out)
        self.task("proj", "b", self.repo)                         # another live task: that one is taken, never the paused one
        self.assertEqual(self.action(self.repo)[0], "resume proj/b")

    def test_finished_task_is_not_pending(self):
        self.task("proj", "a", self.repo, state="done")
        self.assertEqual(self.action(self.repo)[0], "none")

    def test_other_repo_is_listed_not_taken(self):
        other = os.path.join(self.tmp, "other")
        os.makedirs(other)
        self.task("other", "z", other)
        action, out = self.action(self.repo)
        self.assertEqual(action, "none")
        self.assertIn("other/z", out)

    def test_same_folder_name_elsewhere_is_not_this_repo(self):
        twin = os.path.join(self.tmp, "elsewhere", "proj")
        os.makedirs(twin)
        self.task("proj", "a", twin)
        self.assertEqual(self.action(self.repo)[0], "none")

    def test_moved_repo_matches_by_name_and_asks(self):
        self.task("proj", "a", os.path.join(self.tmp, "gone", "proj"))
        action, out = self.action(self.repo)
        self.assertEqual(action, "ask")
        self.assertIn("[name]", out)

    def record_root(self, folder, repo=None):
        root = subprocess.run(["git", "-C", repo or self.repo, "rev-list", "--max-parents=0", "HEAD"], check=True,
                              stdout=subprocess.PIPE, encoding="utf-8", errors="replace").stdout.split()[0]
        with open(os.path.join(self.orch, folder, "repo.json"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write('{"root_commit": "%s"}\n' % root)

    def test_moved_repo_with_recorded_root_resumes(self):
        self.task("proj", "a", os.path.join(self.tmp, "gone", "proj"))
        self.record_root("proj")
        action, out = self.action(self.repo)
        self.assertEqual(action, "resume proj/a")
        self.assertIn("[repo]", out)

    def test_moved_repo_that_merged_an_older_unrelated_history_still_resumes(self):
        self.task("proj", "a", os.path.join(self.tmp, "gone", "proj"))
        self.record_root("proj")  # the root recorded before the import
        branch = subprocess.run(["git", "-C", self.repo, "symbolic-ref", "--short", "HEAD"], check=True,
                                stdout=subprocess.PIPE, encoding="utf-8", errors="replace").stdout.strip()
        git(self.repo, "checkout", "-q", "--orphan", "vendored")
        old = "2001-01-01T00:00:00Z"
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", self.repo, "commit", "-q",
                        "--allow-empty", "-m", "vendored"], check=True,
                       env=dict(os.environ, GIT_AUTHOR_DATE=old, GIT_COMMITTER_DATE=old))
        git(self.repo, "checkout", "-q", "-f", branch)
        git(self.repo, "merge", "-q", "--allow-unrelated-histories", "-m", "import", "vendored")
        roots = subprocess.run(["git", "-C", self.repo, "rev-list", "--max-parents=0", "HEAD"], check=True,
                               stdout=subprocess.PIPE, encoding="utf-8", errors="replace").stdout.split()
        self.assertEqual(len(roots), 2)
        action, out = self.action(self.repo)
        self.assertEqual(action, "resume proj/a")
        self.assertIn("[repo]", out)

    def test_moved_repo_with_a_renamed_folder_resumes(self):
        self.task("proj-ab12", "a", os.path.join(self.tmp, "gone", "proj"))
        self.record_root("proj-ab12")
        self.assertEqual(self.action(self.repo)[0], "resume proj-ab12/a")

    def test_moved_checkout_via_worktree_resumes(self):
        wt = os.path.join(self.tmp, "wt")
        git(self.repo, "worktree", "add", "-q", "-b", "orch/b", wt)
        self.task("proj", "a", os.path.join(self.tmp, "gone", "proj"))
        self.record_root("proj")
        self.assertEqual(self.action(wt)[0], "resume proj/a")  # the worktree shares the main repo's root

    def test_clashing_folder_name_of_another_repo_is_not_this_repo(self):
        other = os.path.join(self.tmp, "elsewhere", "proj")
        os.makedirs(other)
        git(other, "init", "-q", "-b", "main")
        git(other, "commit", "-q", "--allow-empty", "-m", "different")
        self.task("proj", "a", os.path.join(self.tmp, "gone", "proj"))
        self.record_root("proj", other)
        self.assertEqual(self.action(self.repo)[0], "none")  # same name, other history: not this repo

    def test_nested_repo_is_not_its_parent(self):
        inner = os.path.join(self.repo, "inner")
        os.makedirs(inner)
        git(inner, "init", "-q", "-b", "main")
        self.task("proj", "a", self.repo)
        self.assertEqual(self.action(inner)[0], "none")

    def test_outside_git_uses_the_repo_path(self):
        plain = os.path.join(self.tmp, "plain")
        os.makedirs(os.path.join(plain, "sub"))
        self.task("plain", "a", plain)
        self.assertEqual(self.action(os.path.join(plain, "sub"))[0], "resume plain/a")

    def test_writes_nothing(self):
        self.task("proj", "a", self.repo)
        before = sorted(os.path.join(d, f) for d, _, fs in os.walk(self.orch) for f in fs)
        self.action(self.repo)
        self.assertEqual(before, sorted(os.path.join(d, f) for d, _, fs in os.walk(self.orch) for f in fs))


class CurrentSessions(Base):
    """D9: the non-task sessions of this directory in `orch current`. Records live in <orch>/.sessions (ORCH_DIR alone)."""
    A = "aaaaaaaa-0000-4000-8000-000000000001"
    B = "bbbbbbbb-0000-4000-8000-000000000002"

    task = Current.task

    def setUp(self):
        Base.setUp(self)
        self.repo = os.path.join(self.tmp, "proj")
        os.makedirs(self.repo)
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "x")
        self.claude = os.path.join(self.tmp, "claude")
        os.makedirs(os.path.join(self.claude, "sessions"))

    def record(self, sid, hours_ago=2.0, repo=None, **fields):
        stamp = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
        rec = {"id": sid, "repo": repo or self.repo, "cwd": repo or self.repo, "title": "Session " + sid[:1], "started": stamp,
               "last_active": stamp, "hidden": False}
        rec.update(fields)
        folder = os.path.join(self.orch, ".sessions")
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, sid + ".json"), "w", encoding="utf-8", newline="\n") as fh:
            json.dump(rec, fh)

    def go(self, cwd=None, **env):
        e = {k: v for k, v in os.environ.items() if not k.startswith(("ORCH_", "CLAUDE"))}
        e.update(ORCH_DIR=self.orch, ORCH_USAGE_HOME=self.claude, ORCH_CLAUDE_HOME=self.claude, **env)
        res = subprocess.run([sys.executable, LAUNCHER, "current"], cwd=cwd or self.repo, env=e, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, encoding="utf-8", errors="replace")
        self.assertEqual(res.returncode, 0, res.stderr)
        return res.stdout

    def action_of(self, out):
        return next(l for l in out.splitlines() if l.startswith("action:")).split(" ", 1)[1]

    def live(self, sid):
        with open(os.path.join(self.claude, "sessions", "%d.json" % os.getpid()), "w", encoding="utf-8", newline="\n") as fh:
            json.dump({"pid": os.getpid(), "sessionId": sid, "cwd": self.repo, "kind": "interactive", "entrypoint": "cli"}, fh)

    def test_one_recent_idle_session_is_resumed(self):
        self.record(self.A)
        out = self.go()
        self.assertEqual(self.action_of(out), "resume-session " + self.A)
        self.assertIn("sessions here (not orch tasks):\n  aaaaaaaa 2h Session a\n", out)
        self.assertIn("next: `orch resume --session %s`" % self.A, out)

    def test_two_sessions_ask_and_are_listed_with_their_age(self):
        self.record(self.A)
        self.record(self.B, hours_ago=5)
        out = self.go()
        self.assertEqual(self.action_of(out), "ask")
        self.assertIn("  aaaaaaaa 2h Session a\n  bbbbbbbb 5h Session b\n", out)
        self.assertIn("next: ask the user which session to resume", out)

    def test_a_session_live_in_another_terminal_asks(self):
        self.record(self.A)
        self.live(self.A)
        out = self.go()
        self.assertEqual(self.action_of(out), "ask")
        self.assertIn("Session a [live]", out)

    def test_only_an_older_than_a_day_session_asks(self):
        self.record(self.A, hours_ago=30)
        self.assertEqual(self.action_of(self.go()), "ask")

    def test_a_session_older_than_a_week_is_not_offered(self):
        self.record(self.A, hours_ago=24 * 8)
        self.assertEqual(self.go(), self.go_without())

    def go_without(self):
        shutil.rmtree(os.path.join(self.orch, ".sessions"), ignore_errors=True)
        return self.go()

    def test_this_session_hidden_replaced_other_repos_and_task_drivers_are_left_out(self):
        other = os.path.join(self.tmp, "other")
        os.makedirs(other)
        git(other, "init", "-q", "-b", "main")
        self.record(self.A)
        self.record("cccccccc-0000-4000-8000-000000000003", hidden=True)
        self.record("dddddddd-0000-4000-8000-000000000004", repo=other)
        self.record("eeeeeeee-0000-4000-8000-000000000005", task="proj/gone")
        self.record("ffffffff-0000-4000-8000-000000000006", pid=4242, proc_started=7, hours_ago=3)
        self.record("12121212-0000-4000-8000-000000000007", pid=4242, proc_started=7, hours_ago=1)     # newer in the same process
        d = os.path.join(self.orch, "proj", "finished")
        os.makedirs(d)
        with open(os.path.join(d, "status.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("# Status: finished\n\n- task_state: merged\n- driver_session: 99999999-0000-4000-8000-000000000008\n")
        self.record("99999999-0000-4000-8000-000000000008")
        out = self.go(CLAUDE_CODE_SESSION_ID="12121212-0000-4000-8000-000000000007")
        self.assertEqual(self.action_of(out), "resume-session " + self.A)
        self.assertEqual([l for l in out.splitlines() if l.startswith("  ") and "Session" in l], ["  aaaaaaaa 2h Session a"])

    def test_this_session_alone_changes_nothing(self):
        self.record(self.A)
        self.assertEqual(self.go(CLAUDE_CODE_SESSION_ID=self.A), self.go_without())

    def test_a_sure_task_match_wins_and_the_output_is_unchanged(self):
        self.task("proj", "a", self.repo)
        without = self.go()
        self.record(self.A)
        self.assertEqual(self.go(), without)
        self.assertEqual(self.action_of(without), "resume proj/a")

    def test_with_the_task_in_doubt_the_sessions_are_listed_too(self):
        self.task("proj", "a", self.repo)
        self.task("proj", "b", self.repo)
        self.record(self.A)
        out = self.go()
        self.assertEqual(self.action_of(out), "ask")
        self.assertIn("sessions here (not orch tasks):\n  aaaaaaaa 2h Session a\n", out)
        self.assertIn("next: ask the user which task", out)

    def test_tracking_off_or_no_records_is_byte_identical_to_before(self):
        self.task("proj", "a", self.repo, age_days=8)
        before = self.go()
        self.record(self.A)
        self.assertNotEqual(self.go(), before)
        with open(os.path.join(self.orch, ".orch-settings.json"), "w", encoding="utf-8", newline="\n") as fh:
            json.dump({"session_tracking": "off"}, fh)
        self.assertEqual(self.go(), before)

    def test_at_most_five_rows_then_a_count(self):
        for n in range(7):
            self.record("%08x-0000-4000-8000-00000000000%d" % (n + 1, n), hours_ago=1 + n)
        out = self.go()
        self.assertEqual(self.action_of(out), "ask")
        rows = [l for l in out.splitlines() if l.startswith("  0000000")]
        self.assertEqual(len(rows), 5)
        self.assertIn("  \u2026 (2 more)", out)


class Instructions(Base):
    def setUp(self):
        Base.setUp(self)
        self.file = os.path.join(self.tmp, "CLAUDE.md")

    def write(self, text):
        with open(self.file, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)

    def read(self):
        with open(self.file, encoding="utf-8") as fh:
            return fh.read()

    def cmd(self, *args):
        return run(["install-instructions", "--file", self.file] + list(args), self.tmp, self.orch)

    def backups(self):
        return [n for n in os.listdir(self.tmp) if ".orch-backup-" in n]

    def test_creates_a_missing_file(self):
        self.assertEqual(self.cmd().returncode, 0)
        self.assertTrue(self.read().startswith(instructions.BEGIN))
        self.assertEqual(self.backups(), [])

    def test_appends_keeps_text_and_backs_up(self):
        self.write("# Mine\n\nKeep this.\n")
        self.assertEqual(self.cmd().returncode, 0)
        text = self.read()
        self.assertTrue(text.startswith("# Mine\n\nKeep this.\n\n" + instructions.BEGIN))
        self.assertEqual(len(self.backups()), 1)

    def test_second_run_changes_nothing(self):
        self.write("# Mine\n")
        self.cmd()
        first = self.read()
        res = self.cmd()
        self.assertIn("nothing to do", res.stdout)
        self.assertEqual(self.read(), first)
        self.assertEqual(len(self.backups()), 1)

    def test_rerun_replaces_the_block_in_place(self):
        self.write("# Top\n\n<!-- orch:begin old -->\nold rule\n<!-- orch:end -->\n\n# Bottom\n")
        self.assertEqual(self.cmd().returncode, 0)
        text = self.read()
        self.assertNotIn("old rule", text)
        self.assertLess(text.index("# Top"), text.index(instructions.BEGIN))
        self.assertLess(text.index(instructions.END), text.index("# Bottom"))

    def test_dry_run_writes_nothing(self):
        self.write("# Mine\n")
        res = self.cmd("--dry-run")
        self.assertIn("+" + instructions.BEGIN, res.stdout)
        self.assertEqual(self.read(), "# Mine\n")
        self.assertEqual(self.backups(), [])

    def test_uninstall_restores_the_text(self):
        self.write("# Top\n\nText.\n\n# Bottom\n")
        before = self.read()
        self.cmd()
        self.assertEqual(self.cmd("--uninstall").returncode, 0)
        self.assertEqual(self.read(), before)

    def test_uninstall_without_a_block(self):
        self.write("# Top\n")
        self.assertIn("nothing to do", self.cmd("--uninstall").stdout)

    def test_damaged_markers_refuse(self):
        self.write("<!-- orch:begin x -->\nno end\n")
        res = self.cmd()
        self.assertEqual(res.returncode, 2)
        self.assertEqual(self.read(), "<!-- orch:begin x -->\nno end\n")

    LEGACY = ("# Always\n\n## Git\n\n- Rule.\n\n## Orchestration mode — offer it\n\n- Offer it.\n- Skip it.\n\n"
              "# When\n\n- **Fonts** — use mine.\n- **Resuming** — read `~/.claude/orchestrations/ACTIVE.md` first\n"
              "- **Other** — thing.\n\n## Subagents\n\n- **No worktree.**\n"
              "- **`orch-explorer`** and **`orch-executor`** are general.\n")

    def test_handwritten_rules_refuse_without_the_flag(self):
        self.write(self.LEGACY)
        res = self.cmd()
        self.assertEqual(res.returncode, 2)
        self.assertIn("--replace-existing", res.stderr)
        self.assertEqual(self.read(), self.LEGACY)

    def test_replace_existing_swaps_only_orch_rules(self):
        self.write(self.LEGACY)
        self.assertEqual(self.cmd("--replace-existing").returncode, 0)
        text = self.read()
        for gone in ("Offer it.\n- Skip it.", "orchestrations/ACTIVE.md` first", "are general."):
            self.assertNotIn(gone, text)
        for kept in ("- Rule.", "- **Fonts** — use mine.", "- **Other** — thing.", "- **No worktree.**", "# When"):
            self.assertIn(kept, text)
        self.assertLess(text.index("- Rule."), text.index(instructions.BEGIN))
        self.assertLess(text.index(instructions.END), text.index("# When"))
        self.assertEqual(self.cmd().returncode, 0)  # the block's own lines do not count as hand-written

    def test_follows_a_symlink(self):
        real = os.path.join(self.tmp, "real.md")
        with open(real, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("# Mine\n")
        os.symlink(real, self.file)
        self.assertEqual(self.cmd().returncode, 0)
        self.assertTrue(os.path.islink(self.file))
        with open(real, encoding="utf-8") as fh:
            self.assertIn(instructions.BEGIN, fh.read())

    def test_block_is_well_formed(self):
        with open(instructions.TEMPLATE, encoding="utf-8") as fh:
            lines = fh.read().rstrip("\n").split("\n")
        self.assertEqual(instructions.block_span(lines), (0, len(lines)))


class Decide(unittest.TestCase):
    def test_unknown_state_is_not_certain(self):
        hit = {"task": "r/a", "match": "repo", "stale": False, "busy": False, "state": "unknown"}
        self.assertEqual(current.decide([hit]), ("ask", None))


if __name__ == "__main__":
    unittest.main()
