"""orch fresh: the marker file, expiry, the transcript size reader, the `next:` line, the command, the prune.

In-process tests over a scratch tree (ORCH_DIR, ORCH_CLAUDE_HOME); the clock is ORCH_NOW. The transcript rows are
built from the usage fields of a real assistant row (input_tokens, cache_read_input_tokens, cache_creation_input_tokens:
443,966 tokens in total, the figure a real big session showed); the transcript itself is private and not copied."""
import contextlib
import io
import json
import os
import shutil
import stat
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "plugin", "bin"))

import test_core as core  # noqa: E402
from orchlib import cli, fresh, sessions  # noqa: E402

SID = "25e6a244-0b1c-4d2e-8f30-a1b2c3d4e5f6"
OTHER = "7088868b-2272-4a28-aad9-d9b3de8df811"
NOW = "2026-12-10T12:00:00Z"
TASK = "myapp/add-login"
# The usage object of the 09:48:20Z row of the real session, split as the API reports it; the three counted fields sum to 443,966.
REAL_USAGE = {"input_tokens": 6, "cache_creation_input_tokens": 3960, "cache_read_input_tokens": 440000, "output_tokens": 812}


def assistant(usage, sidechain=False, **extra):
    row = {"type": "assistant", "isSidechain": sidechain, "timestamp": "2026-12-10T09:48:20Z",
           "message": {"role": "assistant", "model": "claude-opus", "usage": usage}}
    row.update(extra)
    return json.dumps(row)


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="orch-fresh-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "tasks")
        self.claude = os.path.join(self.tmp, "claude")
        os.makedirs(self.root)
        patch = mock.patch.dict(os.environ, {"ORCH_DIR": self.root, "ORCH_CLAUDE_HOME": self.claude, "ORCH_NOW": NOW,
                                                 "CLAUDE_CODE_SESSION_ID": SID})
        patch.start()
        self.addCleanup(patch.stop)
        for key in [k for k in os.environ if k == "ORCH_DATA"]:
            del os.environ[key]

    def setting(self, **values):
        with open(os.path.join(self.root, ".orch-settings.json"), "w", encoding="utf-8", newline="\n") as fh:
            json.dump(values, fh)

    def transcript(self, rows, sid=SID, raw=None):
        folder = os.path.join(self.claude, "projects", "-scratch-proj")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, sid + ".jsonl")
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(raw if raw is not None else "".join(r + "\n" for r in rows))
        return path

    def state(self, sid=SID):
        with open(os.path.join(sessions.store_dir(), "fresh-due", sid + ".json"), encoding="utf-8") as fh:
            return json.load(fh)

    def cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(list(argv))
        return rc, out.getvalue(), err.getvalue()


class TestMarker(Case):
    def test_mark_writes_the_file_with_the_documented_shape_and_modes(self):
        self.assertEqual(fresh.mark(TASK, "approved"), TASK + ":approved")
        data = self.state()
        self.assertEqual(data["done"], [])
        self.assertEqual(data["due"], {"key": TASK + ":approved", "task": TASK, "boundary": "approved", "milestone": None,
                                       "at": NOW, "told": False})
        if os.name != "nt":
            folder = os.path.join(sessions.store_dir(), "fresh-due")
            self.assertEqual(stat.S_IMODE(os.stat(folder).st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(folder, SID + ".json")).st_mode), 0o600)

    def test_a_milestone_key_and_a_newer_mark_replaces_the_pending_one(self):
        self.assertEqual(fresh.mark(TASK, "milestone-end", milestone=2), TASK + ":milestone-end:M2")
        self.assertEqual(self.state()["due"]["milestone"], 2)
        fresh.mark(TASK, "ended")
        self.assertEqual(self.state()["due"]["key"], TASK + ":ended")

    def test_no_session_writes_nothing_and_a_bad_id_is_no_session(self):
        for value in ("", "../x", "not-a-uuid"):
            with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": value}):
                self.assertIsNone(fresh.mark(TASK, "ended"))
        self.assertFalse(os.path.exists(os.path.join(sessions.store_dir(), "fresh-due")))

    def test_off_is_a_no_op(self):
        self.setting(fresh_boundary="off")
        self.assertIsNone(fresh.mark(TASK, "ended"))
        self.assertFalse(os.path.exists(os.path.join(sessions.store_dir(), "fresh-due")))

    def test_a_done_key_is_never_marked_again(self):
        key = fresh.mark(TASK, "approved")
        fresh.done(SID, key, "swapped")
        self.assertIsNone(fresh.pending(SID))
        self.assertIsNone(fresh.mark(TASK, "approved"))
        self.assertIsNone(fresh.pending(SID))
        self.assertEqual(fresh.mark(TASK, "ended"), TASK + ":ended")

    def test_done_clears_only_a_matching_key_remembers_unknown_ones_and_keeps_the_last_50(self):
        fresh.mark(TASK, "approved")
        fresh.done(SID, "other/task:ended", "skipped")
        self.assertEqual(self.state()["due"]["key"], TASK + ":approved")
        self.assertEqual(self.state()["done"], ["other/task:ended"])
        for n in range(60):
            fresh.done(SID, "t/%d:ended" % n, "offered")
        self.assertEqual(len(self.state()["done"]), 50)
        self.assertEqual(self.state()["done"][-1], "t/59:ended")
        self.assertIsNotNone(fresh.pending(SID))
        with self.assertRaises(Exception):
            fresh.done(SID, "x", "bogus")

    def test_a_bad_file_reads_as_empty_and_the_next_write_replaces_it(self):
        folder = os.path.join(sessions.store_dir(), "fresh-due")
        os.makedirs(folder)
        path = os.path.join(folder, SID + ".json")
        for body in ("not json", "[1]", '{"due": 3, "done": "x"}', '{"due": {"key": 5}}'):
            with open(path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(body)
            self.assertIsNone(fresh.pending(SID), body)
        fresh.mark(TASK, "ended")
        self.assertEqual(self.state()["due"]["key"], TASK + ":ended")

    def test_a_marker_older_than_3_hours_is_dropped_unacted(self):
        fresh.mark(TASK, "approved")
        with mock.patch.dict(os.environ, {"ORCH_NOW": "2026-12-10T14:59:59Z"}):
            self.assertIsNotNone(fresh.pending(SID))
        with mock.patch.dict(os.environ, {"ORCH_NOW": "2026-12-10T15:00:01Z"}):
            self.assertIsNone(fresh.pending(SID))
            self.assertIsNone(fresh.next_line(SID))
        self.assertIsNone(self.state()["due"])
        self.assertEqual(self.state()["done"], [TASK + ":approved"])

    def test_a_development_copy_told_nowhere_to_write_only_reads_the_marker(self):
        self.transcript([assistant({"input_tokens": 10000})])
        fresh.mark(TASK, "approved")
        before = self.state()
        with mock.patch.object(fresh, "writes_allowed", return_value=False):
            self.assertIsNone(fresh.next_line(SID))                # small: would be cleared as skipped
            with mock.patch.dict(os.environ, {"ORCH_NOW": "2026-12-10T15:00:01Z"}):
                self.assertIsNone(fresh.pending(SID))              # expired: would be written as done
            self.assertEqual(fresh.prune_files(now=sessions._epoch(NOW) + 30 * 86400), 0)
        self.assertEqual(self.state(), before)
        self.transcript([assistant({"input_tokens": 300000})])
        with mock.patch.object(fresh, "writes_allowed", return_value=False):
            self.assertTrue(fresh.next_line(SID).startswith("next:"))
        self.assertFalse(self.state()["due"]["told"])


class TestTokens(Case):
    def test_the_real_usage_row_gives_443966(self):
        self.transcript([assistant(REAL_USAGE)])
        self.assertEqual(fresh.session_tokens(SID), 443966)

    def test_the_last_non_sidechain_assistant_row_wins(self):
        small = {"input_tokens": 1, "cache_read_input_tokens": 10, "cache_creation_input_tokens": 4}
        self.transcript([assistant(REAL_USAGE), assistant(small),
                         assistant({"input_tokens": 999999}, sidechain=True),
                         json.dumps({"type": "user", "message": {"role": "user", "content": "hi"}}),
                         assistant({"input_tokens": 0, "output_tokens": 0}),       # a synthetic row: no usage to count
                         "not json at all"])
        self.assertEqual(fresh.session_tokens(SID), 15)

    def test_only_the_tail_is_read_and_a_cut_first_line_is_ignored(self):
        filler = json.dumps({"type": "user", "message": {"role": "user", "content": "x" * 5000}})
        rows = [assistant(REAL_USAGE)] + [filler] * 300      # the usage row is beyond the last 1 MiB
        path = self.transcript(rows)
        self.assertGreater(os.path.getsize(path), fresh.TAIL_MAX)
        self.assertIsNone(fresh.session_tokens(SID))
        self.transcript([filler] * 300 + [assistant(REAL_USAGE)])
        self.assertEqual(fresh.session_tokens(SID), 443966)

    def test_unreadable_is_none(self):
        self.assertIsNone(fresh.session_tokens(SID))           # no transcript
        self.assertIsNone(fresh.session_tokens(None))
        self.assertIsNone(fresh.session_tokens("nothex"))
        self.transcript([], raw="")
        self.assertIsNone(fresh.session_tokens(SID))


class TestNextLine(Case):
    def test_nothing_due_is_none(self):
        self.assertIsNone(fresh.next_line(SID))
        self.assertIsNone(fresh.next_line(None))

    def test_a_small_session_clears_the_marker_as_skipped(self):
        self.transcript([assistant({"input_tokens": 5, "cache_read_input_tokens": 99000, "cache_creation_input_tokens": 0})])
        fresh.mark(TASK, "milestone-end", milestone=1)
        self.assertIsNone(fresh.next_line(SID))
        self.assertIsNone(self.state()["due"])
        self.assertEqual(self.state()["done"], [TASK + ":milestone-end:M1"])

    def test_a_big_session_is_told_once_marked_and_the_marker_stays(self):
        self.transcript([assistant(REAL_USAGE)])
        fresh.mark(TASK, "milestone-end", milestone=1)
        line = fresh.next_line(SID)
        self.assertEqual(line, "next: a fresh start is due (milestone-end, 444K tokens): end your turn now and spawn nothing; "
                               "orch-pane starts this session fresh and wakes you")
        self.assertTrue(self.state()["due"]["told"])
        self.assertEqual(fresh.next_line(SID), line)

    def test_the_bar_is_the_setting(self):
        self.transcript([assistant({"input_tokens": 5, "cache_read_input_tokens": 99000})])
        fresh.mark(TASK, "started")
        self.setting(fresh_boundary_k=50)
        self.assertIn("(started, 99K tokens)", fresh.next_line(SID))

    def test_an_unknown_size_is_told_as_question_mark_k(self):
        fresh.mark(TASK, "started")
        self.assertIn("(started, ?K tokens)", fresh.next_line(SID))

    def test_approved_and_ended_say_to_answer_first_and_ended_does_not_promise_a_wake(self):
        self.transcript([assistant(REAL_USAGE)])
        fresh.mark(TASK, "approved")
        line = fresh.next_line(SID)
        self.assertTrue(line.startswith("next: after any reply you owe the user, end your turn"), line)
        self.assertTrue(line.endswith("and wakes you"), line)
        fresh.mark(TASK, "ended")
        line = fresh.next_line(SID)
        self.assertTrue(line.startswith("next: after any reply you owe the user, end your turn"), line)
        self.assertNotIn("wakes you", line)

    def test_suggest_and_off(self):
        self.transcript([assistant(REAL_USAGE)])
        fresh.mark(TASK, "milestone-end", milestone=3)
        self.setting(fresh_boundary="suggest")
        self.assertEqual(fresh.next_line(SID), "next: this session is 444K at a boundary; the user may start fresh from "
                                               "orch-pane; carry on")
        self.setting(fresh_boundary="off")
        self.assertIsNone(fresh.next_line(SID))


class TestCommand(Case):
    def test_status_text_and_json(self):
        self.assertEqual(self.cli("fresh", "status")[1], "due: none\n")
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": ""}):
            self.assertEqual(self.cli("fresh", "status")[1], "due: none (no session)\n")
            rc, out, _ = self.cli("fresh", "status", "--json")
            self.assertEqual((rc, json.loads(out)), (0, {"session": None, "due": None, "tokens": None, "bar": 100000}))
        self.transcript([assistant(REAL_USAGE)])
        fresh.mark(TASK, "ended")
        rc, out, _ = self.cli("fresh", "status")
        self.assertEqual((rc, out), (0, "due: %s:ended (ended, 444K tokens, bar 100K, not told)\n" % TASK))
        rc, out, _ = self.cli("fresh", "status", "--session", SID, "--json")
        data = json.loads(out)
        self.assertEqual((rc, data["session"], data["due"]["key"], data["tokens"], data["bar"]),
                         (0, SID, TASK + ":ended", 443966, 100000))
        self.assertEqual(json.loads(self.cli("fresh", "status", "--session", OTHER, "--json")[1])["due"], None)

    def test_done_clears_and_validates(self):
        fresh.mark(TASK, "approved")
        rc, out, _ = self.cli("fresh", "done", TASK + ":approved", "--outcome", "swapped")
        self.assertEqual((rc, out), (0, "done: %s:approved (swapped)\n" % TASK))
        self.assertIsNone(self.state()["due"])
        for argv in (("fresh", "done"), ("fresh", "done", "k"), ("fresh", "done", "k", "--outcome", "expired"),
                     ("fresh", "done", "k", "--outcome", "swapped", "--session", "../x"),
                     ("fresh", "status", "--session", "nothex"), ("fresh", "status", "extra")):
            self.assertEqual(self.cli(*argv)[0], 1, argv)
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": ""}):
            rc, _, err = self.cli("fresh", "done", "k", "--outcome", "skipped")
            self.assertEqual(rc, 1)
            self.assertIn("no session", err)


class TestPrune(Case):
    def test_old_marker_files_go_and_recent_ones_stay(self):
        fresh.mark(TASK, "ended", session=SID)
        fresh.mark(TASK, "ended", session=OTHER)
        folder = os.path.join(sessions.store_dir(), "fresh-due")
        now = sessions._epoch(NOW)
        os.utime(os.path.join(folder, OTHER + ".json"), (now - 8 * 86400,) * 2)
        os.utime(os.path.join(folder, SID + ".json"), (now - 6 * 86400,) * 2)
        open(os.path.join(folder, "notes.json"), "w", encoding="utf-8", newline="\n").close()
        self.assertEqual(fresh.prune_files(), 1)
        self.assertEqual(sorted(os.listdir(folder)), sorted(["notes.json", SID + ".json"]))

    def test_session_start_prunes_them(self):
        fresh.mark(TASK, "ended", session=OTHER)
        folder = os.path.join(sessions.store_dir(), "fresh-due")
        now = sessions._epoch(NOW)
        os.utime(os.path.join(folder, OTHER + ".json"), (now - 8 * 86400,) * 2)
        stamp = os.path.join(self.root, ".cache", "prune-auto.stamp")
        os.makedirs(os.path.dirname(stamp))
        open(stamp, "w", encoding="utf-8", newline="\n").close()
        payload = json.dumps({"session_id": SID, "hook_event_name": "SessionStart", "source": "startup"})
        env = {"CLAUDE_CODE_ENTRYPOINT": "cli", "ORCH_NOW": NOW}
        self.assertEqual(sessions.run(io.StringIO(payload), env), 0)
        self.assertEqual(os.listdir(folder), [])

    def test_session_start_prunes_them_with_tracking_off(self):
        self.setting(session_tracking="off")
        fresh.mark(TASK, "ended", session=OTHER)
        folder = os.path.join(sessions.store_dir(), "fresh-due")
        stamp = os.path.join(self.root, ".cache", "prune-auto.stamp")
        os.makedirs(os.path.dirname(stamp))
        open(stamp, "w", encoding="utf-8", newline="\n").close()
        os.utime(os.path.join(folder, OTHER + ".json"), (sessions._epoch(NOW) - 8 * 86400,) * 2)
        payload = json.dumps({"session_id": SID, "hook_event_name": "SessionStart", "source": "startup"})
        self.assertEqual(sessions.run(io.StringIO(payload), {"CLAUDE_CODE_ENTRYPOINT": "cli", "ORCH_NOW": NOW}), 0)
        self.assertEqual(os.listdir(folder), [])


class TestBoundaries(core.Base):
    """The four boundary commands mark once and print the `next:` line; `checkpoint` and `return` print it too."""

    def setUp(self):
        super().setUp()
        self.claude = os.path.join(self.tmp, "claude")
        self.env.update({"ORCH_CLAUDE_HOME": self.claude, "CLAUDE_CODE_SESSION_ID": SID})

    def transcript(self, tokens):
        folder = os.path.join(self.claude, "projects", "-scratch-proj")
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, SID + ".jsonl"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(assistant({"input_tokens": 1, "cache_read_input_tokens": tokens - 1, "cache_creation_input_tokens": 0}) + "\n")

    def state(self):
        path = os.path.join(self.root, ".sessions", "fresh-due", SID + ".json")
        if not os.path.exists(path):
            return None
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)

    def due(self):
        state = self.state()
        return state and state["due"] and state["due"]["key"]

    def to_gate(self):
        self.init()
        self.ok("set", "task_state=awaiting_approval", "-t", TASK)

    def test_init_marks_started_and_a_big_session_is_told(self):
        self.transcript(300000)
        out, _ = self.ok("init", "myapp", "add-login", "--repo-path", "/home/u/Projects/myapp", "--base", "main",
                         "--request", "Add a login page")
        self.assertEqual(self.due(), TASK + ":started")
        self.assertEqual(out.splitlines()[-1], "next: a fresh start is due (started, 300K tokens): end your turn now and "
                                              "spawn nothing; orch-pane starts this session fresh and wakes you")
        self.assertTrue(self.state()["due"]["told"])

    def test_a_small_session_clears_the_marker_and_prints_nothing(self):
        self.transcript(40000)
        self.to_gate()
        out, _ = self.ok("set", "task_state=implementing", "-t", TASK)
        self.assertEqual(out, "set: task_state=implementing\n")
        self.assertEqual(self.state()["due"], None)
        self.assertEqual(self.state()["done"], [TASK + ":started", TASK + ":approved"])

    def test_approval_marks_once_a_revision_does_not(self):
        self.transcript(300000)
        self.to_gate()
        self.ok("set", "task_state=planning", "-t", TASK)           # the revision gate
        self.assertEqual(self.due(), TASK + ":started")
        self.ok("set", "task_state=awaiting_approval", "-t", TASK)
        out, _ = self.ok("set", "task_state=implementing", "-t", TASK)
        self.assertEqual(self.due(), TASK + ":approved")
        self.assertTrue(out.splitlines()[-1].startswith("next: after any reply you owe the user, end your turn"), out)
        self.ok("set", "task_state=reviewing", "-t", TASK)           # not from awaiting_approval
        self.assertEqual(self.state()["due"]["boundary"], "approved")

    def test_approval_in_a_program_carries_the_milestone_and_works_through_journal(self):
        self.transcript(300000)
        self.init()
        self.ok("set", "shape=roadmap", "milestone=M2", "task_state=awaiting_approval", "-t", TASK)
        self.ok("set", "task_state=implementing", "-t", TASK)
        self.assertEqual(self.due(), TASK + ":approved:M2")

    def test_journal_set_approval_and_milestone_end(self):
        self.transcript(300000)
        self.init()
        self.ok("set", "shape=roadmap", "milestone=M1", "task_state=awaiting_approval", "-t", TASK)
        self.ok("journal", "milestone_start", "milestone:=1", "--set", "task_state=implementing", "-t", TASK)
        self.assertEqual(self.due(), TASK + ":approved:M1")
        out, _ = self.ok("journal", "milestone_end", "milestone:=1", "outcome=done", "-t", TASK)
        self.assertEqual(self.due(), TASK + ":milestone-end:M1")
        self.assertIn("(milestone-end, 300K tokens)", out.splitlines()[-1])
        self.ok("journal", "milestone_end", "milestone:=1", "outcome=done", "-t", TASK)     # again: marked again only if not done
        self.assertEqual(self.due(), TASK + ":milestone-end:M1")

    def test_end_marks_ended_without_a_wake_promise(self):
        self.transcript(300000)
        self.init()
        out, _ = self.ok("end", "merged", "--force", "-t", TASK)
        self.assertEqual(self.due(), TASK + ":ended")
        self.assertTrue(out.splitlines()[-1].startswith("next: after any reply you owe the user"), out)
        self.assertNotIn("wakes you", out.splitlines()[-1])

    def test_no_session_marks_nothing_and_off_marks_nothing(self):
        self.transcript(300000)
        out, _ = self.ok("init", "myapp", "add-login", "--repo-path", "/home/u/Projects/myapp", "--base", "main",
                         "--request", "x", env={"CLAUDE_CODE_SESSION_ID": ""})
        self.assertNotIn("next:", out)
        self.assertIsNone(self.state())
        with open(os.path.join(self.root, ".orch-settings.json"), "w", encoding="utf-8", newline="\n") as fh:
            json.dump({"fresh_boundary": "off"}, fh)
        self.ok("set", "task_state=awaiting_approval", "-t", TASK)
        out, _ = self.ok("set", "task_state=implementing", "-t", TASK)
        self.assertNotIn("next:", out)
        self.assertIsNone(self.state())

    def test_a_failure_in_fresh_changes_neither_the_exit_code_nor_the_output(self):
        self.init()
        self.ok("set", "task_state=awaiting_approval", "-t", TASK)
        with mock.patch.object(fresh, "mark", side_effect=RuntimeError("disk full")):
            rc, out, err = self.run_orch("set", "task_state=implementing", "-t", TASK)
        self.assertEqual((rc, out), (0, "set: task_state=implementing\n"))
        self.assertEqual(err, "warning: fresh start: disk full\n")

    def test_return_and_checkpoint_print_a_pending_line(self):
        self.transcript(300000)
        self.to_gate()
        self.ok("set", "task_state=implementing", "-t", TASK)
        self.assertEqual(self.due(), TASK + ":approved")
        out, _ = self.ok("checkpoint", "-t", TASK)
        self.assertTrue(out.splitlines()[-1].startswith("next: after any reply you owe the user"), out)
        rc, out, _ = self.run_orch("return", "implementer", "--outcome", "done", "-t", TASK)
        self.assertEqual(rc, 0)
        self.assertTrue(out.splitlines()[-1].startswith("next: after any reply you owe the user"), out)

    def test_checkpoint_with_nothing_due_prints_the_size_line_over_the_checkpoint_bar(self):
        self.init(env={"CLAUDE_CODE_SESSION_ID": ""})
        self.transcript(300000)
        out, _ = self.ok("checkpoint", "-t", TASK)
        self.assertEqual(out.splitlines()[-1], "next: this session is 300K: call mcp__orch__fresh_when_idle (everything needed "
                                              "is in the task files) or compact_when_idle with what to keep, then end the turn")
        self.transcript(200000)
        self.assertNotIn("next:", self.ok("checkpoint", "-t", TASK)[0])
        self.transcript(300000)
        with open(os.path.join(self.root, ".orch-settings.json"), "w", encoding="utf-8", newline="\n") as fh:
            json.dump({"fresh_checkpoint": "off"}, fh)
        out, _ = self.ok("checkpoint", "-t", TASK)
        self.assertEqual(out.splitlines()[-1], "next: this session is 300K: call mcp__orch__compact_when_idle with what to keep "
                                              "if useful talk is not in the task files, then end the turn")
        os.unlink(os.path.join(self.root, ".orch-settings.json"))
        self.assertNotIn("next:", self.ok("checkpoint", "-t", TASK, env={"CLAUDE_CODE_SESSION_ID": ""})[0])


if __name__ == "__main__":
    unittest.main()
