"""orch prune: the keep rule, merged detection, the 30-day age, the daily trigger (stamp, lock, setting), the refusals
(fake mount table, devices, links) and the hook staying silent. Everything runs in a scratch ORCH_DIR with an injected mount
table: no test needs root and none touches the real data root."""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
BIN = os.path.join(os.path.dirname(os.path.dirname(HERE)), "plugin", "bin")
sys.path.insert(0, BIN)

from orchlib import prune, rename, sessions  # noqa: E402

NOW = 1_800_000_000.0     # a fixed "now" passed to every function that takes one
DAY = 86400
MOUNTS = ["/", "/System/Volumes/Data"]


def ts(days_ago):
    return prune._utc(NOW - days_ago * DAY)


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="orch-prune-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "tasks")
        os.makedirs(self.root)
        patch = mock.patch.dict(os.environ, {"ORCH_DIR": self.root})
        patch.start()
        self.addCleanup(patch.stop)
        for key in ("ORCH_DATA", "CLAUDE_CODE_SESSION_ID", "ORCH_NOW"):
            os.environ.pop(key, None)
        self.outside = os.path.join(self.tmp, "outside")
        os.makedirs(self.outside)
        with open(os.path.join(self.outside, "keep.txt"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("outside")

    def task(self, slug, state="merged", journal=None, files=None, repo="proj"):
        """A task dir with status.md, a journal and artifacts files ({relative path: size})."""
        d = os.path.join(self.root, repo, slug)
        os.makedirs(os.path.join(d, "artifacts"))
        with open(os.path.join(d, "status.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("# Status: %s\n\n- task_state: %s\n" % (slug, state))
        if journal is not None:
            with open(os.path.join(d, "journal.jsonl"), "w", encoding="utf-8", newline="\n") as fh:
                for line in journal:
                    fh.write((line if isinstance(line, str) else json.dumps(line)) + "\n")
        for rel, size in (files or {"run.log": 10}).items():
            path = os.path.join(d, "artifacts", rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as fh:
                fh.write(b"x" * size)
        return d

    def tree(self, d):
        out = []
        for here, dirs, names in os.walk(d, followlinks=False):
            out += [os.path.relpath(os.path.join(here, n), d) for n in dirs + names]
        return sorted(out)

    def log_lines(self):
        try:
            with open(prune.log_path(), encoding="utf-8") as fh:
                return [json.loads(l) for l in fh if l.strip()]
        except FileNotFoundError:
            return []

    def info(self, d, repo="proj"):
        return prune.task_facts(repo, os.path.basename(d), d)

    def run_auto(self, now=NOW, mounts=MOUNTS):
        out = []
        code = prune.auto_run(now, mounts, out=out.append)
        self.assertEqual(code, 0)
        return out


class TestKeepRule(Case):
    def test_md_files_stay_with_their_folders_everything_else_goes(self):
        d = self.task("t", files={"a/x.txt": 5, "a/b/NOTES.MD": 7, "a/b/c.bin": 11, "c/readme.md": 3, "d/e/f.bin": 13, "top.log": 17})
        os.symlink(self.outside, os.path.join(d, "artifacts", "link-to-dir"))
        os.symlink(os.path.join(self.outside, "keep.txt"), os.path.join(d, "artifacts", "link-to-file.md"))   # a link named .md is not a kept file
        got, reason = prune.erase(self.info(d), "manual", MOUNTS, NOW)
        self.assertIsNone(reason)
        self.assertEqual(self.tree(os.path.join(d, "artifacts")), ["a", "a/b", "a/b/NOTES.MD", "c", "c/readme.md"])
        self.assertEqual((got["bytes"], got["kept_md"]), (5 + 11 + 13 + 17, 2))
        self.assertEqual(got["files"], 4 + 2)        # four files and the two links
        self.assertEqual(os.listdir(self.outside), ["keep.txt"])
        line = self.log_lines()[0]
        self.assertEqual((line["mode"], line["task"], line["bytes"], line["files"], line["kept_md"]), ("manual", "proj/t", 46, 6, 2))

    def test_the_dry_run_counts_what_the_erase_removes(self):
        d = self.task("t", files={"a/x.txt": 5, "n/y.md": 9, "z.bin": 100})
        real = os.path.join(d, "artifacts")
        dry = prune.walk(real, False)
        self.assertEqual(self.tree(real), ["a", "a/x.txt", "n", "n/y.md", "z.bin"])
        self.assertEqual(prune.walk(real, True), dry)

    def test_only_md_files_removes_and_logs_nothing(self):
        d = self.task("t", files={"a/x.md": 5, "b.MD": 6})
        got, reason = prune.erase(self.info(d), "manual", MOUNTS, NOW)
        self.assertEqual((got, reason), (None, None))
        self.assertEqual(self.tree(os.path.join(d, "artifacts")), ["a", "a/x.md", "b.MD"])
        self.assertEqual(self.log_lines(), [])

    def test_an_artifacts_folder_with_no_md_goes_whole(self):
        d = self.task("t", files={"a/b/x.bin": 5})
        prune.erase(self.info(d), "manual", MOUNTS, NOW)
        self.assertFalse(os.path.exists(os.path.join(d, "artifacts")))
        self.assertTrue(os.path.exists(os.path.join(d, "status.md")))


class TestMerged(Case):
    def merged(self, d):
        info = self.info(d)
        return info["merged"], info["end"]

    def test_a_kind_line_and_an_old_event_line(self):
        d = self.task("new", journal=[{"ts": ts(40), "kind": "task_start"}, {"ts": ts(35), "kind": "task_end", "outcome": "merged"}])
        self.assertEqual(self.merged(d), (True, NOW - 35 * DAY))
        d = self.task("old", journal=[{"ts": ts(50), "event": "task_end", "outcome": "merged"}])
        self.assertEqual(self.merged(d), (True, NOW - 50 * DAY))

    def test_the_latest_merged_line_gives_the_end(self):
        d = self.task("two", journal=[{"ts": ts(60), "kind": "task_end", "outcome": "merged"}, "not json", {"ts": ts(45), "kind": "task_end", "outcome": "merged"}])
        self.assertEqual(self.merged(d), (True, NOW - 45 * DAY))

    def test_declined_or_reopened_is_never_merged(self):
        d = self.task("declined", state="done", journal=[{"ts": ts(60), "kind": "task_end", "outcome": "declined"}])
        self.assertEqual(self.merged(d)[0], False)
        d = self.task("later", state="done", journal=[{"ts": ts(60), "kind": "task_end", "outcome": "merged"}, {"ts": ts(40), "kind": "task_end", "outcome": "abandoned"}])
        self.assertEqual(self.merged(d)[0], False)
        d = self.task("open", state="implementing", journal=[{"ts": ts(60), "kind": "task_end", "outcome": "merged"}])
        self.assertEqual(self.merged(d)[0], False)

    def test_without_a_journal_line_status_merged_counts_with_its_mtime(self):
        d = self.task("nojournal", state="merged")
        then = NOW - 33 * DAY
        os.utime(os.path.join(d, "status.md"), (then, then))
        self.assertEqual(self.merged(d), (True, then))
        d = self.task("justdone", state="done")
        self.assertEqual(self.merged(d)[0], False)

    def test_age_29_days_is_skipped_31_is_pruned(self):
        young = self.task("young", journal=[{"ts": ts(29), "kind": "task_end", "outcome": "merged"}])
        old = self.task("old", journal=[{"ts": ts(31), "kind": "task_end", "outcome": "merged"}])
        declined = self.task("declined", state="done", journal=[{"ts": ts(90), "kind": "task_end", "outcome": "declined"}])
        self.run_auto()
        self.assertEqual(os.listdir(os.path.join(young, "artifacts")), ["run.log"])
        self.assertEqual(os.listdir(os.path.join(declined, "artifacts")), ["run.log"])
        self.assertFalse(os.path.exists(os.path.join(old, "artifacts")))
        self.assertEqual([(l["mode"], l["task"]) for l in self.log_lines()], [("auto", "proj/old")])


class TestAutoGates(Case):
    def test_the_setting_off_does_nothing(self):
        d = self.task("old", journal=[{"ts": ts(40), "kind": "task_end", "outcome": "merged"}])
        with open(os.path.join(self.root, ".orch-settings.json"), "w", encoding="utf-8", newline="\n") as fh:
            json.dump({"artifact_autoprune": "off"}, fh)
        out = self.run_auto()
        self.assertIn("off", out[0])
        self.assertEqual(os.listdir(os.path.join(d, "artifacts")), ["run.log"])
        calls = []
        self.assertFalse(prune.auto_trigger({"hook_event_name": "SessionStart"}, spawn=lambda: calls.append(1), now=NOW))
        self.assertEqual(calls, [])

    def test_a_failing_link_clean_changes_neither_the_prune_nor_its_code(self):
        d = self.task("old", journal=[{"ts": ts(40), "kind": "task_end", "outcome": "merged"}], files={"a.bin": 9})
        with mock.patch.object(rename, "clean", side_effect=OSError("boom")) as clean:
            out = self.run_auto()       # asserts exit 0
        self.assertEqual(clean.call_count, 1)
        self.assertIn("not looked at: boom", out[0])
        self.assertFalse(os.path.exists(os.path.join(d, "artifacts")))

    def test_a_held_lock_exits_without_erasing_and_a_stale_one_is_replaced(self):
        d = self.task("old", journal=[{"ts": ts(40), "kind": "task_end", "outcome": "merged"}])
        lock = prune.lock_path()
        os.makedirs(os.path.dirname(lock))
        with open(lock, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("")
        os.utime(lock, (NOW - 60, NOW - 60))
        out = self.run_auto()
        self.assertIn("lock", out[0])
        self.assertEqual(os.listdir(os.path.join(d, "artifacts")), ["run.log"])
        self.assertTrue(os.path.exists(lock))                  # the holder's lock is not ours to remove
        os.utime(lock, (NOW - 2 * 3600, NOW - 2 * 3600))
        self.run_auto()
        self.assertFalse(os.path.exists(os.path.join(d, "artifacts")))
        self.assertFalse(os.path.exists(lock))                 # taken and released

    def test_the_stamp_gate_launches_once_a_day(self):
        calls = []
        start = {"hook_event_name": "SessionStart", "session_id": "x"}
        self.assertTrue(prune.auto_trigger(start, spawn=lambda: calls.append(1), now=NOW))
        self.assertFalse(prune.auto_trigger(start, spawn=lambda: calls.append(1), now=NOW + 3600))
        self.assertFalse(prune.auto_trigger(start, spawn=lambda: calls.append(1), now=NOW + 23 * 3600))
        self.assertEqual(len(calls), 1)
        self.assertTrue(prune.auto_trigger(start, spawn=lambda: calls.append(1), now=NOW + 25 * 3600))
        self.assertEqual(len(calls), 2)

    def test_only_a_session_start_of_this_session_triggers(self):
        calls = []
        for payload in ({"hook_event_name": "UserPromptSubmit"}, {"hook_event_name": "Stop"}, {"hook_event_name": "SessionEnd"},
                        {"hook_event_name": "SessionStart", "agent_id": "a1"}, {"hook_event_name": "SessionStart", "agent_type": "orch:explorer"}, [1], None):
            self.assertFalse(prune.auto_trigger(payload, spawn=lambda: calls.append(1), now=NOW))
        self.assertEqual(calls, [])
        self.assertFalse(os.path.exists(prune.stamp_path()))

    def test_no_mount_table_platform_never_starts_the_daily_run(self):
        calls = []
        with mock.patch.object(prune.sys, "platform", "win32"):
            self.assertFalse(prune.auto_trigger({"hook_event_name": "SessionStart"}, spawn=lambda: calls.append(1), now=NOW))
        self.assertEqual(calls, [])
        self.assertFalse(os.path.exists(prune.stamp_path()))

    def test_no_writes_allowed_no_trigger(self):
        del os.environ["ORCH_DIR"]
        calls = []
        self.assertFalse(prune.auto_trigger({"hook_event_name": "SessionStart"}, spawn=lambda: calls.append(1), now=NOW))
        self.assertEqual(calls, [])

    def test_the_trigger_ignores_session_tracking(self):
        with open(os.path.join(self.root, ".orch-settings.json"), "w", encoding="utf-8", newline="\n") as fh:
            json.dump({"session_tracking": "off"}, fh)
        calls = []
        self.assertTrue(prune.auto_trigger({"hook_event_name": "SessionStart"}, spawn=lambda: calls.append(1), now=NOW))

    def test_the_stamp_and_log_stay_in_the_scratch_dir_in_a_dev_copy(self):
        self.assertTrue(prune.stamp_path().startswith(self.root + os.sep))
        self.assertTrue(prune.log_path().startswith(self.root + os.sep))

    def test_the_hook_exits_0_silently_when_the_spawn_fails(self):
        payload = json.dumps({"hook_event_name": "SessionStart", "session_id": "7088868b-2272-4a28-aad9-d9b3de8df811", "cwd": self.tmp})
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(prune.subprocess, "Popen", side_effect=OSError("no fork")), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = sessions.run(io.StringIO(payload), {})
        self.assertEqual((code, out.getvalue(), err.getvalue()), (0, "", ""))
        self.assertTrue(os.path.exists(prune.stamp_path()))     # the stamp was written first

    def test_the_hook_starts_the_run_detached_with_its_own_session(self):
        payload = json.dumps({"hook_event_name": "SessionStart", "session_id": "7088868b-2272-4a28-aad9-d9b3de8df811", "cwd": self.tmp})
        with mock.patch.object(prune.subprocess, "Popen") as popen:
            self.assertEqual(sessions.run(io.StringIO(payload), {}), 0)
        args, kwargs = popen.call_args
        self.assertEqual(args[0][-2:], ["prune", "--auto"])
        self.assertTrue(kwargs["start_new_session"])
        self.assertEqual((kwargs["stdin"], kwargs["stdout"], kwargs["stderr"]), (subprocess.DEVNULL,) * 3)

    def test_the_other_hook_events_never_start_it(self):
        for event in ("UserPromptSubmit", "Stop", "SessionEnd"):
            payload = json.dumps({"hook_event_name": event, "session_id": "7088868b-2272-4a28-aad9-d9b3de8df811", "cwd": self.tmp})
            with mock.patch.object(prune.subprocess, "Popen") as popen:
                sessions.run(io.StringIO(payload), {})
            popen.assert_not_called()


class TestRefusals(Case):
    def setUp(self):
        Case.setUp(self)
        self.d = self.task("t", state="done", files={"a/x.txt": 5, "keep.md": 3})
        self.real = os.path.join(self.d, "artifacts")

    def refused(self, mounts, old=True):
        info = self.info(self.d)
        got, reason = prune.erase(info, "manual", mounts, NOW)
        self.assertEqual(self.tree(self.real), ["a", "a/x.txt", "keep.md"] if reason else ["keep.md"])
        return got, reason

    def test_a_clean_target_passes_the_checks(self):
        self.assertIsNone(prune.check_target(self.d, MOUNTS))

    def test_a_mount_point_under_the_target_refuses_and_logs(self):
        got, reason = self.refused(MOUNTS + [os.path.join(self.real, "a")])
        self.assertIn("mount point", reason)
        self.assertIsNone(got)
        self.assertEqual([(l["mode"], l["task"], "refused" in l) for l in self.log_lines()], [("manual", "proj/t", True)])

    def test_a_mount_point_equal_to_the_target_refuses(self):
        self.assertIn("mount point", self.refused(MOUNTS + [self.real])[1])

    def test_a_mount_point_above_the_target_is_fine(self):
        self.assertIsNone(prune.check_target(self.d, MOUNTS + [self.root, self.tmp]))

    def test_an_unreadable_mount_table_refuses(self):
        self.assertIn("mount table", self.refused(None)[1])

    def test_artifacts_itself_a_link_refuses(self):
        shutil.rmtree(self.real)
        os.symlink(self.outside, self.real)
        reason = prune.check_target(self.d, MOUNTS)
        self.assertIn("link", reason)
        prune.erase(self.info(self.d), "manual", MOUNTS, NOW)
        self.assertEqual(os.listdir(self.outside), ["keep.txt"])

    def test_a_task_dir_reached_through_a_link_that_leaves_the_task_refuses(self):
        other = os.path.join(self.tmp, "other-artifacts")
        os.makedirs(other)
        with open(os.path.join(other, "f"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("1")
        shutil.rmtree(self.real)
        os.symlink(other, self.real)
        self.assertIsNotNone(prune.check_target(self.d, MOUNTS))
        self.assertTrue(os.path.exists(os.path.join(other, "f")))

    def test_another_device_under_the_target_refuses_before_anything_is_removed(self):
        real_lstat = os.lstat
        sub = os.path.join(self.real, "a")

        def lstat(path, *a, **k):
            res = real_lstat(path, *a, **k)
            if os.fspath(path) == sub:
                vals = list(res)
                vals[2] = res.st_dev + 1
                return os.stat_result(vals)
            return res
        with mock.patch.object(prune.os, "lstat", side_effect=lstat):
            reason = prune.check_target(self.d, MOUNTS)
            self.assertIn("another file system", reason)
            got, reason = prune.erase(self.info(self.d), "manual", MOUNTS, NOW)
        self.assertIn("another file system", reason)
        self.assertIsNone(got)
        self.assertEqual(self.tree(self.real), ["a", "a/x.txt", "keep.md"])

    def test_a_device_change_during_the_walk_stops_it(self):
        real_lstat = os.lstat
        other = os.path.join(self.real, "z")
        os.makedirs(other)
        with open(os.path.join(other, "gone.txt"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("z")

        def lstat(path, *a, **k):
            res = real_lstat(path, *a, **k)
            if os.fspath(path) == os.path.join(self.real, "a"):
                vals = list(res)
                vals[2] = res.st_dev + 1
                return os.stat_result(vals)
            return res
        with mock.patch.object(prune, "check_target", return_value=None), mock.patch.object(prune.os, "lstat", side_effect=lstat):
            got, reason = prune.erase(self.info(self.d), "manual", MOUNTS, NOW)
        self.assertIn("another file system", reason)
        self.assertTrue(os.path.exists(os.path.join(self.real, "a", "x.txt")))      # the folder on the other device is untouched
        self.assertEqual([("refused" in l) for l in self.log_lines()][-1], True)

    def test_a_link_inside_is_unlinked_and_its_target_stays(self):
        os.symlink(self.outside, os.path.join(self.real, "a", "out"))
        got, reason = prune.erase(self.info(self.d), "manual", MOUNTS, NOW)
        self.assertIsNone(reason)
        self.assertEqual(os.listdir(self.outside), ["keep.txt"])
        self.assertEqual(self.tree(self.real), ["keep.md"])

    def test_auto_logs_the_refusal_and_goes_on_to_the_next_task(self):
        bad = self.task("bad", journal=[{"ts": ts(40), "kind": "task_end", "outcome": "merged"}])
        good = self.task("good", journal=[{"ts": ts(40), "kind": "task_end", "outcome": "merged"}])
        out = self.run_auto(mounts=MOUNTS + [os.path.join(bad, "artifacts", "m")])
        self.assertTrue(os.path.exists(os.path.join(bad, "artifacts", "run.log")))
        self.assertFalse(os.path.exists(os.path.join(good, "artifacts")))
        self.assertTrue(any(o.startswith("refused proj/bad") for o in out))
        lines = self.log_lines()
        self.assertEqual(sorted(("refused" in l, l["task"]) for l in lines), [(False, "proj/good"), (True, "proj/bad")])


class TestMountParsers(unittest.TestCase):
    def test_macos_mount_output(self):
        text = ("/dev/disk3s1s1 on / (apfs, sealed, local, read-only, journaled)\n"
                "map auto_home on /System/Volumes/Data/home (autofs, automounted, nobrowse)\n"
                "/dev/disk4s1 on /Volumes/Back on (the) Drive (hfs, local)\n")
        self.assertEqual(prune.parse_mount_output(text), ["/", "/System/Volumes/Data/home", "/Volumes/Back on (the) Drive"])

    def test_linux_mountinfo(self):
        text = ("22 28 0:21 / /proc rw,nosuid shared:13 - proc proc rw\n"
                "40 28 8:1 / /mnt/with\\040space rw,relatime shared:2 - ext4 /dev/sda1 rw\n")
        self.assertEqual(prune.parse_mountinfo(text), ["/proc", "/mnt/with space"])

    @unittest.skipIf(sys.platform == "win32", "no mount table reader on Windows (--apply refuses there)")
    def test_the_real_table_is_read_on_this_machine(self):
        points = prune.read_mounts()
        self.assertIsNotNone(points)
        self.assertIn("/", points)

    def test_other_platforms_refuse(self):
        with mock.patch.object(prune.sys, "platform", "win32"):
            self.assertIsNone(prune.read_mounts())


class TestGitRepos(Case):
    def test_repos_are_reported_outside_artifacts_to_depth_four(self):
        for rel in ("proj/t1/checkout/.git", "proj/t2/artifacts/inner/.git", "a/b/c/d/.git", "a/b/c/d/e/.git"):
            os.makedirs(os.path.join(self.root, rel))
        found = [os.path.relpath(p, self.root) for p in prune.git_repos(self.root)]
        self.assertEqual(sorted(found), ["a/b/c/d", "proj/t1/checkout"])


class TestCli(Case):
    def run_cli(self, *argv):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("ORCH_", "CLAUDE"))}
        env["ORCH_DIR"] = self.root
        return subprocess.run([sys.executable, os.path.join(BIN, "orch")] + list(argv), env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, encoding="utf-8", errors="replace", timeout=60)

    def snapshot(self):
        out = {}
        for here, dirs, names in os.walk(self.root):
            for n in dirs + names:
                p = os.path.join(here, n)
                info = os.lstat(p)
                out[os.path.relpath(p, self.root)] = (info.st_size, info.st_mtime_ns)
        return out

    def test_the_dry_run_lists_sizes_marks_the_auto_ones_and_writes_nothing(self):
        real_now = time.time()
        old = self.task("old", journal=[{"ts": prune._utc(real_now - 40 * DAY), "kind": "task_end", "outcome": "merged"}], files={"a.bin": 2048, "k.md": 5})
        self.task("fresh", journal=[{"ts": prune._utc(real_now - 3 * DAY), "kind": "task_end", "outcome": "merged"}], files={"b.bin": 100})
        self.task("live", state="implementing", files={"c.bin": 100})
        self.task("mdonly", journal=[{"ts": prune._utc(real_now - 40 * DAY), "kind": "task_end", "outcome": "merged"}], files={"n.md": 4})
        os.makedirs(os.path.join(self.root, "proj", "old", "clone", ".git"))
        before = self.snapshot()
        res = self.run_cli("prune")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.snapshot(), before)
        lines = res.stdout.splitlines()
        self.assertTrue(any(l.startswith("proj/old  2.0 KB  merged  40d") and l.endswith("[auto]") for l in lines), res.stdout)
        self.assertTrue(any(l.startswith("proj/fresh  100 B  merged  3d") and "[auto]" not in l for l in lines), res.stdout)
        self.assertFalse(any("proj/live" in l for l in lines))
        self.assertIn("not touched: %s" % os.path.join(self.root, "proj", "old", "clone"), lines)
        self.assertTrue(lines[-1].startswith("total: 2 task(s), 2.1 KB removable; the auto run would erase 1 task(s), 2.0 KB; 1 more hold only .md files"), lines[-1])
        res = self.run_cli("prune", "--json")
        data = json.loads(res.stdout)
        self.assertEqual(data["auto_tasks"], ["proj/old"])
        self.assertEqual(data["md_only"], 1)
        self.assertEqual(os.path.exists(os.path.join(old, "artifacts", "a.bin")), True)

    def test_apply_needs_a_task_and_a_finished_one(self):
        d = self.task("t", files={"a.bin": 9, "k.md": 1})
        live = self.task("live", state="implementing", files={"c.bin": 9})
        before = self.snapshot()
        res = self.run_cli("prune", "--apply")
        self.assertEqual(res.returncode, 2)
        res = self.run_cli("prune", "--apply", "--task", "proj/t", "--task", "proj/live")
        self.assertEqual(res.returncode, 2)
        self.assertIn("proj/live: not finished", res.stderr)
        res = self.run_cli("prune", "--apply", "--task", "proj/t", "--task", "proj/missing")
        self.assertEqual(res.returncode, 2)
        res = self.run_cli("prune", "--apply", "--task", "../x")
        self.assertEqual(res.returncode, 1)
        self.assertEqual({k: v for k, v in self.snapshot().items() if not k.startswith(".logs")}, {k: v for k, v in before.items()})
        self.assertTrue(os.path.exists(os.path.join(live, "artifacts", "c.bin")))

    @unittest.skipIf(sys.platform == "win32", "--apply refuses on Windows")
    def test_apply_erases_the_named_task_only_and_keeps_md(self):
        d = self.task("t", files={"a.bin": 9, "sub/k.md": 1, "sub/z.bin": 4})
        other = self.task("other", files={"b.bin": 9})
        res = self.run_cli("prune", "--apply", "--task", "proj/t")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("erased proj/t: 13 B in 2 file(s), kept 1 .md", res.stdout)
        self.assertEqual(self.tree(os.path.join(d, "artifacts")), ["sub", "sub/k.md"])
        self.assertTrue(os.path.exists(os.path.join(d, "status.md")))
        self.assertTrue(os.path.exists(os.path.join(other, "artifacts", "b.bin")))
        self.assertEqual([l["task"] for l in self.log_lines()], ["proj/t"])

    @unittest.skipIf(sys.platform == "win32", "--auto refuses on Windows")
    def test_auto_through_the_launcher(self):
        real_now = time.time()
        d = self.task("old", journal=[{"ts": prune._utc(real_now - 40 * DAY), "kind": "task_end", "outcome": "merged"}], files={"a.bin": 9})
        res = self.run_cli("prune", "--auto")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertFalse(os.path.exists(os.path.join(d, "artifacts")))
        res = self.run_cli("prune", "--auto", "--apply")
        self.assertEqual(res.returncode, 1)

    def test_the_hook_launcher_stays_silent_with_the_setting_off(self):
        with open(os.path.join(self.root, ".orch-settings.json"), "w", encoding="utf-8", newline="\n") as fh:
            json.dump({"artifact_autoprune": "off"}, fh)
        payload = json.dumps({"hook_event_name": "SessionStart", "session_id": "7088868b-2272-4a28-aad9-d9b3de8df811", "cwd": self.tmp})
        env = {k: v for k, v in os.environ.items() if not k.startswith(("ORCH_", "CLAUDE"))}
        env["ORCH_DIR"] = self.root
        res = subprocess.run([sys.executable, os.path.join(BIN, "orch"), "hook", "session"], input=payload, env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", timeout=60)
        self.assertEqual((res.returncode, res.stdout, res.stderr), (0, "", ""))
        self.assertFalse(os.path.exists(prune.stamp_path()))


if __name__ == "__main__":
    unittest.main()
