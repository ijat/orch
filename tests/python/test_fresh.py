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
        self.assertTrue(line.startswith("next: decide this milestone-end boundary once (session 444K): "
                                        "`orch fresh decide clear|clear-cold|compact|keep --reason"), line)
        for phrase in ("clear:", "clear-cold:", "compact:", "keep:", "--saved", "--keep", "at most half", "No decision = keep",
                       "after clear or compact end your turn and spawn nothing", "after clear-cold or keep carry on"):
            self.assertIn(phrase, line)
        self.assertNotIn("\n", line)
        self.assertTrue(self.state()["due"]["told"])
        self.assertEqual(fresh.next_line(SID), line)

    def test_the_bar_is_the_setting(self):
        self.transcript([assistant({"input_tokens": 5, "cache_read_input_tokens": 99000})])
        fresh.mark(TASK, "started")
        self.setting(fresh_boundary_k=50)
        self.assertIn("this started boundary once (session 99K)", fresh.next_line(SID))

    def test_an_unknown_size_is_told_as_question_mark_k(self):
        fresh.mark(TASK, "started")
        self.assertIn("this started boundary once (session ?K)", fresh.next_line(SID))

    def test_approved_and_ended_say_to_answer_first_and_ended_to_give_the_summary(self):
        self.transcript([assistant(REAL_USAGE)])
        fresh.mark(TASK, "approved")
        line = fresh.next_line(SID)
        self.assertTrue(line.startswith("next: after any reply you owe the user, decide this approved boundary"), line)
        self.assertNotIn("summary", line)
        fresh.mark(TASK, "ended")
        line = fresh.next_line(SID)
        self.assertTrue(line.startswith("next: after any reply you owe the user (give the summary first), decide this ended"), line)
        fresh.mark(TASK, "started")
        self.assertTrue(fresh.next_line(SID).startswith("next: decide this started boundary"))

    def test_suggest_and_off(self):
        self.transcript([assistant(REAL_USAGE)])
        fresh.mark(TASK, "milestone-end", milestone=3)
        self.setting(fresh_boundary="suggest")
        line = fresh.next_line(SID)
        self.assertTrue(line.startswith("next: decide this milestone-end boundary once (session 444K)"), line)
        self.assertIn("(a clear or clear-cold becomes an offer to the user)", line)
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
        self.assertTrue(out.splitlines()[-1].startswith("next: decide this started boundary once (session 300K): "
                                                        "`orch fresh decide clear|clear-cold|compact|keep"), out)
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
        self.assertTrue(out.splitlines()[-1].startswith("next: after any reply you owe the user, decide this approved"), out)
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
        self.assertIn("decide this milestone-end boundary once (session 300K)", out.splitlines()[-1])
        self.ok("journal", "milestone_end", "milestone:=1", "outcome=done", "-t", TASK)     # again: marked again only if not done
        self.assertEqual(self.due(), TASK + ":milestone-end:M1")

    def test_end_marks_ended_without_a_wake_promise(self):
        self.transcript(300000)
        self.init()
        out, _ = self.ok("end", "merged", "--force", "-t", TASK)
        self.assertEqual(self.due(), TASK + ":ended")
        self.assertTrue(out.splitlines()[-1].startswith("next: after any reply you owe the user (give the summary first), "
                                                        "decide this ended boundary"), out)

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

    def test_checkpoint_with_nothing_due_marks_and_asks_over_the_checkpoint_bar(self):
        self.init(env={"CLAUDE_CODE_SESSION_ID": ""})
        self.transcript(300000)
        out, _ = self.ok("checkpoint", "-t", TASK)
        self.assertTrue(out.splitlines()[-1].startswith("next: decide this checkpoint boundary once (session 300K): "
                                                        "`orch fresh decide clear|clear-cold|compact|keep"), out)
        self.assertEqual(self.due(), TASK + ":checkpoint:2026-03-01T10:00")
        self.assertEqual(self.state()["due"]["boundary"], "checkpoint")
        out, _ = self.ok("checkpoint", "-t", TASK)             # still due: the ask again
        self.assertIn("decide this checkpoint boundary", out.splitlines()[-1])
        self.transcript(200000)                                # compacted meanwhile: below the bar, cleared as skipped
        self.assertNotIn("next:", self.ok("checkpoint", "-t", TASK)[0])
        self.assertIsNone(self.due())
        self.assertEqual(self.state()["done"], [TASK + ":checkpoint:2026-03-01T10:00"])
        self.transcript(300000)
        self.assertNotIn("next:", self.ok("checkpoint", "-t", TASK)[0])     # that minute's key is done: no second ask
        with open(os.path.join(self.root, ".orch-settings.json"), "w", encoding="utf-8", newline="\n") as fh:
            json.dump({"fresh_checkpoint": "off"}, fh)
        out, _ = self.ok("checkpoint", "-t", TASK, now="2026-03-01T10:05Z")
        line = out.splitlines()[-1]
        self.assertTrue(line.startswith("next: decide this checkpoint boundary once (session 300K): "
                                        "`orch fresh decide compact|keep"), line)
        self.assertIn("a clear is off at checkpoints", line)
        self.assertNotIn("clear-cold", line)
        os.unlink(os.path.join(self.root, ".orch-settings.json"))
        self.assertNotIn("next:", self.ok("checkpoint", "-t", TASK, env={"CLAUDE_CODE_SESSION_ID": ""}, now="2026-03-01T10:09Z")[0])

    def test_a_checkpoint_asks_even_with_fresh_boundary_off(self):
        self.init()
        self.transcript(300000)
        with open(os.path.join(self.root, ".orch-settings.json"), "w", encoding="utf-8", newline="\n") as fh:
            json.dump({"fresh_boundary": "off"}, fh)
        out, _ = self.ok("checkpoint", "-t", TASK)
        self.assertIn("decide this checkpoint boundary", out.splitlines()[-1])
        self.assertEqual(self.due(), TASK + ":checkpoint:2026-03-01T10:00")

    def test_a_pending_clear_cold_does_not_silence_a_later_checkpoint_ask(self):
        self.transcript(300000)
        self.to_gate()
        self.ok("set", "task_state=implementing", "-t", TASK)
        saved = os.path.join(self.tmp, "plan.md")
        with open(saved, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("x" * 4000)
        self.ok("fresh", "decide", "clear-cold", "--reason", "all in files", "--saved", saved)
        out, _ = self.ok("checkpoint", "-t", TASK)
        line = out.splitlines()[-1]
        self.assertTrue(line.startswith("next: a clear-cold decided at the approved boundary is still pending (session 300K"), line)
        self.assertIn("decide again to replace it, or carry on to keep it", line)
        self.assertIn("`orch fresh decide clear|clear-cold|compact|keep", line)
        self.assertEqual(self.due(), TASK + ":approved")                         # no decision: the clear-cold stays
        self.assertEqual(self.state()["due"]["decision"]["action"], "clear-cold")
        rc, out, _ = self.run_orch("return", "implementer", "--outcome", "done", "-t", TASK)   # not a checkpoint: carry on
        self.assertIn("clear-cold decided", out.splitlines()[-1])
        self.transcript(200000)                                                  # under the checkpoint bar: no ask
        self.assertIn("clear-cold decided", self.ok("checkpoint", "-t", TASK)[0].splitlines()[-1])
        self.transcript(300000)
        self.ok("fresh", "decide", "compact", "--reason", "talk to keep", "--keep", "the design talk")
        self.assertEqual(self.state()["due"]["decision"]["action"], "compact")   # a new decision replaces it
        self.assertIn("compact decided", self.ok("checkpoint", "-t", TASK)[0].splitlines()[-1])

    def test_decide_journals_the_decision_in_the_marker_task(self):
        self.init(env={"CLAUDE_CODE_SESSION_ID": ""})
        self.transcript(300000)
        self.ok("checkpoint", "-t", TASK)
        saved = os.path.join(self.tmp, "plan.md")
        with open(saved, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("x" * 4000)
        out, _ = self.ok("fresh", "decide", "clear-cold", "--reason", "all in files", "--saved", saved)
        self.assertEqual(out, "decided: clear-cold (re-read ~2K vs session 300K)\n")
        line = self.journal_lines(self.tdir())[-1]
        self.assertEqual({k: line[k] for k in ("kind", "boundary", "action", "reason", "saved", "tokens", "reread_tokens")},
                         {"kind": "fresh_decision", "boundary": "checkpoint", "action": "clear-cold", "reason": "all in files",
                          "saved": [saved], "tokens": 300000, "reread_tokens": 1200})
        self.assertEqual(self.state()["due"]["decision"]["action"], "clear-cold")
        self.ok("fresh", "decide", "keep", "--reason", "changed my mind")
        self.assertEqual(self.journal_lines(self.tdir())[-1]["action"], "keep")
        self.assertIsNone(self.state()["due"])


class TestDecide(Case):
    def setUp(self):
        super().setUp()
        self.transcript([assistant(REAL_USAGE)])
        fresh.mark(TASK, "milestone-end", milestone=1)
        self.big = os.path.join(self.tmp, "packet.md")
        with open(self.big, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("y" * 4001)            # 1001 tokens + the seed

    def decision(self):
        return self.state()["due"].get("decision")

    def test_clear_cold_stores_the_decision_with_the_documented_shape(self):
        rc, out, _ = self.cli("fresh", "decide", "clear-cold", "--reason", "state is in the files", "--saved", self.big)
        self.assertEqual((rc, out), (0, "decided: clear-cold (re-read ~2K vs session 444K)\n"))
        d = self.decision()
        self.assertEqual({k: d[k] for k in ("action", "reason", "saved", "keep", "at", "reread_tokens", "tokens")},
                         {"action": "clear-cold", "reason": "state is in the files", "saved": [self.big], "keep": None, "at": NOW,
                          "reread_tokens": 1001 + fresh.SEED_TOKENS, "tokens": 443966})
        data = json.loads(self.cli("fresh", "status", "--json")[1])
        self.assertEqual(data["due"]["decision"]["action"], "clear-cold")
        self.assertIn("decided: clear-cold", self.cli("fresh", "status")[1])
        line = fresh.next_line(SID)
        self.assertIn("clear-cold decided", line)
        self.assertIn("carry on", line)

    def test_saved_takes_commas_repeats_and_a_tilde(self):
        other = os.path.join(self.tmp, "b.md")
        with open(other, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("z" * 400)
        with mock.patch.dict(os.environ, {"HOME": self.tmp, "USERPROFILE": self.tmp}):
            rc, out, err = self.cli("fresh", "decide", "clear", "--reason", "r", "--saved", "%s,~/b.md" % self.big,
                                    "--saved", "~/b.md")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.decision()["saved"], [self.big, other, other])
        self.assertEqual(self.decision()["reread_tokens"], 1001 + 100 + 100 + fresh.SEED_TOKENS)

    def test_refusals_write_nothing(self):
        before = self.state()
        missing = os.path.join(self.tmp, "nope.md")
        cases = [
            (("decide", "bogus", "--reason", "r"), "action must be one of"),
            (("decide", "keep", "--reason", "  "), "--reason"),
            (("decide", "clear", "--reason", "r"), "needs --saved"),
            (("decide", "clear-cold", "--reason", "r", "--saved", ","), "needs --saved"),
            (("decide", "clear", "--reason", "r", "--saved", self.big + "," + missing), missing),
            (("decide", "clear", "--reason", "r", "--saved", self.tmp), "is a directory"),
            (("decide", "compact", "--reason", "r"), "needs --keep"),
            (("decide", "compact", "--reason", "r", "--keep", " "), "needs --keep"),
            (("decide",), "usage"),
        ]
        for argv, text in cases:
            rc, out, err = self.cli("fresh", *argv)
            self.assertEqual((rc, out), (1, ""), argv)
            self.assertIn(text, err, argv)
        self.assertEqual(self.state(), before)
        self.assertEqual(self.cli("fresh", "status", "--reason", "x")[0], 1)
        self.assertEqual(self.cli("fresh", "decide", "keep", "--reason", "r", "--json")[0], 1)

    def test_nothing_due_and_no_session(self):
        fresh.done(SID, TASK + ":milestone-end:M1", "swapped")
        rc, _, err = self.cli("fresh", "decide", "keep", "--reason", "r")
        self.assertEqual(rc, 1)
        self.assertIn("nothing due", err)
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": ""}):
            self.assertEqual(self.cli("fresh", "decide", "keep", "--reason", "r")[0], 1)

    def test_a_clear_whose_reread_is_over_half_the_session_is_refused_with_both_numbers(self):
        with open(self.big, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("y" * (4 * 222000))     # 222,000 tokens + the seed > half of 443,966
        before = self.state()
        for action in ("clear", "clear-cold"):
            rc, out, err = self.cli("fresh", "decide", action, "--reason", "r", "--saved", self.big)
            self.assertEqual((rc, out), (1, ""))
            self.assertIn("re-read ~223K vs session 444K", err)
        self.assertEqual(self.state(), before)
        with open(self.big, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("y" * (4 * 221000))     # 221,200 <= 221,983: just inside
        self.assertEqual(self.cli("fresh", "decide", "clear", "--reason", "r", "--saved", self.big)[0], 0)
        # compact and keep do not re-read anything: never refused for size
        self.assertEqual(self.cli("fresh", "decide", "compact", "--reason", "r", "--keep", "the open design talk")[0], 0)
        self.assertEqual(self.decision()["keep"], "the open design talk")
        self.assertEqual(self.decision()["saved"], [])

    def test_an_unknown_size_refuses_a_clear(self):
        os.unlink(os.path.join(self.claude, "projects", "-scratch-proj", SID + ".jsonl"))
        rc, _, err = self.cli("fresh", "decide", "clear", "--reason", "r", "--saved", self.big)
        self.assertEqual(rc, 1)
        self.assertIn("re-read ~2K vs session ?K", err)
        self.assertEqual(self.cli("fresh", "decide", "keep", "--reason", "r")[0], 0)

    def test_the_last_decision_wins_and_each_is_journaled(self):
        patch = mock.patch.dict(os.environ, {"ORCH_NOW": "2026-12-10T12:00Z"})     # the journal's own minute format
        patch.start()
        self.addCleanup(patch.stop)
        task_dir = os.path.join(self.root, "myapp", "add-login")
        os.makedirs(task_dir)
        self.assertEqual(self.cli("fresh", "decide", "compact", "--reason", "first", "--keep", "k")[0], 0)
        self.assertEqual(self.cli("fresh", "decide", "clear", "--reason", "second", "--saved", self.big)[0], 0)
        self.assertEqual((self.decision()["action"], self.decision()["reason"]), ("clear", "second"))
        with open(os.path.join(task_dir, "journal.jsonl"), encoding="utf-8") as fh:
            lines = [json.loads(l) for l in fh]
        self.assertEqual([(l["kind"], l["action"], l["reason"], l["boundary"], l["task"]) for l in lines],
                         [("fresh_decision", "compact", "first", "milestone-end", "add-login"),
                          ("fresh_decision", "clear", "second", "milestone-end", "add-login")])
        self.assertEqual(lines[0]["saved"], [])
        self.assertEqual(lines[1]["reread_tokens"], 1001 + fresh.SEED_TOKENS)
        self.assertEqual(lines[0]["tokens"], 443966)

    def test_no_task_dir_means_no_journal_and_no_failure(self):
        self.assertEqual(self.cli("fresh", "decide", "keep", "--reason", "r")[0], 0)
        self.assertFalse(os.path.exists(os.path.join(self.root, "myapp")))

    def test_keep_closes_the_marker_as_kept(self):
        rc, out, _ = self.cli("fresh", "decide", "keep", "--reason", "still working on it")
        self.assertEqual((rc, out), (0, "decided: keep\n"))
        self.assertIsNone(self.state()["due"])
        self.assertEqual(self.state()["done"], [TASK + ":milestone-end:M1"])
        self.assertIsNone(fresh.next_line(SID))
        self.assertEqual(self.cli("fresh", "done", "k", "--outcome", "compacted")[0], 0)
        self.assertEqual(self.cli("fresh", "done", "k", "--outcome", "kept")[0], 0)

    def test_a_clear_cold_decision_never_expires_but_an_undecided_marker_or_another_decision_does(self):
        self.assertEqual(self.cli("fresh", "decide", "clear-cold", "--reason", "r", "--saved", self.big)[0], 0)
        later = {"ORCH_NOW": "2026-12-10T16:00:00Z"}        # 4 h on
        with mock.patch.dict(os.environ, later):
            self.assertEqual(fresh.pending(SID)["decision"]["action"], "clear-cold")
            self.assertIn("clear-cold decided", fresh.next_line(SID))
        self.assertEqual(self.cli("fresh", "decide", "clear", "--reason", "r", "--saved", self.big)[0], 0)
        with mock.patch.dict(os.environ, later):
            self.assertIsNone(fresh.pending(SID))
        self.assertIsNone(self.state()["due"])
        fresh.mark(TASK, "ended")
        with mock.patch.dict(os.environ, {"ORCH_NOW": "2026-12-10T15:00:01Z"}):
            self.assertIsNone(fresh.pending(SID))

    def test_an_old_marker_without_a_decision_reads_as_undecided_and_a_bad_decision_is_dropped(self):
        path = os.path.join(sessions.store_dir(), "fresh-due", SID + ".json")
        for decision in (3, {"action": "bogus"}):
            data = self.state()
            data["due"]["decision"] = decision
            with open(path, "w", encoding="utf-8", newline="\n") as fh:
                json.dump(data, fh)
            self.assertNotIn("decision", fresh.pending(SID))
        self.assertIn("decide this milestone-end boundary", fresh.next_line(SID))

    def test_at_a_checkpoint_with_fresh_checkpoint_off_a_clear_is_refused_and_a_compact_is_not(self):
        self.setting(fresh_checkpoint="off")
        fresh.mark(TASK, "checkpoint")
        rc, _, err = self.cli("fresh", "decide", "clear", "--reason", "r", "--saved", self.big)
        self.assertEqual(rc, 1)
        self.assertIn("off at a checkpoint", err)
        self.assertEqual(self.cli("fresh", "decide", "clear-cold", "--reason", "r", "--saved", self.big)[0], 1)
        self.assertEqual(self.cli("fresh", "decide", "compact", "--reason", "r", "--keep", "k")[0], 0)
        self.assertIn("compact decided", fresh.next_line(SID))

    def test_the_checkpoint_bar_is_the_threshold_not_the_boundary_bar(self):
        fresh.mark(TASK, "checkpoint")
        self.transcript([assistant({"input_tokens": 200000})])      # over the 100K boundary bar, under the 250K checkpoint bar
        self.assertIsNone(fresh.next_line(SID))
        self.assertIsNone(self.state()["due"])

    def test_decided_lines_in_suggest_mode_and_for_ended(self):
        self.setting(fresh_boundary="suggest")
        self.assertEqual(self.cli("fresh", "decide", "clear", "--reason", "r", "--saved", self.big)[0], 0)
        self.assertIn("offers the user a fresh start", fresh.next_line(SID))
        self.setting(fresh_boundary="auto")
        fresh.mark(TASK, "ended")
        self.assertEqual(self.cli("fresh", "decide", "clear", "--reason", "r", "--saved", self.big)[0], 0)
        line = fresh.next_line(SID)
        self.assertIn("clear decided (ended", line)
        self.assertNotIn("wakes you", line)
        fresh.mark(TASK, "approved")
        self.assertEqual(self.cli("fresh", "decide", "clear", "--reason", "r", "--saved", self.big)[0], 0)
        self.assertIn("wakes you", fresh.next_line(SID))


if __name__ == "__main__":
    unittest.main()
