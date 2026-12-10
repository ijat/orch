"""orch sessions: the session store, `orch hook session`, and the readers (`view`, `orch sessions`).

The hook payloads, env and registry files in fixtures/session_hook/ are step 0's real dumps from an interactive
terminal session (startup, /clear, a picker /resume, exit) and one headless `-p` run (sdk-cli); only the prompts are
throwaway words and the paths are scrubbed. In-process tests patch os.environ to a scratch tree; the CLI tests run the
real launcher with a scrubbed env."""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
BIN = os.path.join(os.path.dirname(os.path.dirname(HERE)), "plugin", "bin")
FIX = os.path.join(HERE, "fixtures", "session_hook")
sys.path.insert(0, BIN)

from orchlib import sessionfacts, sessions  # noqa: E402

A = "7088868b-2272-4a28-aad9-d9b3de8df811"     # the first conversation of the interactive run
P = 6112                                       # the interactive claude process
HEADLESS = "880e7146-992b-4cf1-a54b-c9cf6fd8db41"
OLD = "11111111-aaaa-4bbb-8ccc-222222222222"


def fixture(prefix):
    for name in sorted(os.listdir(FIX)):
        if name.startswith(prefix):
            with open(os.path.join(FIX, name), encoding="utf-8") as fh:
                return json.load(fh)
    raise KeyError(prefix)


C = fixture("07-")["payload"]["session_id"]    # the conversation /clear started in the same process


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="orch-sessions-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "tasks")
        self.data = os.path.join(self.tmp, "data")
        self.claude = os.path.join(self.tmp, "claude")
        os.makedirs(os.path.join(self.claude, "sessions"))
        patch = mock.patch.dict(os.environ, {"ORCH_DIR": self.root, "ORCH_USAGE_HOME": self.claude})
        patch.start()
        self.addCleanup(patch.stop)
        for key in [k for k in os.environ if k in ("ORCH_DATA", "ORCH_NOW", "CLAUDE_CODE_SESSION_ID")]:
            del os.environ[key]
        self.clock = 0

    def registry_path(self, pid):
        return os.path.join(self.claude, "sessions", "%d.json" % pid)

    def feed(self, prefix, registry=True, env=None, **payload_extra):
        """Run one fixture event through upsert: its registry file is written (or removed), time moves 10 s on."""
        fx = fixture(prefix)
        pid = int(fx["env"]["CLAUDE_PID"])
        if registry and fx["registry"] is not None:
            with open(self.registry_path(pid), "w", encoding="utf-8") as fh:
                json.dump(fx["registry"], fh)
        elif os.path.exists(self.registry_path(pid)):
            os.unlink(self.registry_path(pid))
        self.clock += 10
        run_env = dict(fx["env"], ORCH_USAGE_HOME=self.claude, ORCH_NOW="2026-12-01T10:%02d:%02dZ" % divmod(self.clock, 60))
        run_env.update(env or {})
        payload = dict(fx["payload"], **payload_extra)
        return sessions.upsert(payload, run_env)

    def record(self, sid):
        with open(os.path.join(sessions.store_dir(), sid + ".json"), encoding="utf-8") as fh:
            return json.load(fh)

    def files(self):
        try:
            return sorted(os.listdir(sessions.store_dir()))
        except OSError:
            return []

    def write_record(self, sid, **fields):
        rec = {"id": sid, "last_active": "2026-12-01T10:00:00Z", "started": "2026-12-01T09:00:00Z"}
        rec.update(fields)
        os.makedirs(sessions.store_dir(), exist_ok=True)
        with open(os.path.join(sessions.store_dir(), sid + ".json"), "w", encoding="utf-8") as fh:
            json.dump(rec, fh)

    def set_setting(self, value):
        with open(os.path.join(self.root, ".orch-settings.json"), "w", encoding="utf-8") as fh:
            json.dump({"session_tracking": value}, fh)

    def task(self, slug, driver, state="implementing", repo="proj-a"):
        d = os.path.join(self.root, repo, slug)
        os.makedirs(d)
        with open(os.path.join(d, "status.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("# Status: %s\n\n- task_state: %s\n- driver_session: %s\n\n| role | state | timestamp (UTC) | last completed step | notes |\n"
                     "|---|---|---|---|---|\n| implementer | in_progress | 2026-12-09T10:00Z | | |\n" % (slug, state, driver))
        return d

    def finish(self, d):
        path = os.path.join(d, "status.md")
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text.replace("task_state: implementing", "task_state: merged"))


class TestRecording(Case):
    def test_a_cli_session_gets_a_record_with_the_real_hook_facts(self):
        rec = self.feed("01-SessionStart-startup")
        self.assertEqual(self.files(), [A + ".json"])
        self.assertEqual(self.record(A), rec)
        self.assertEqual({k: rec[k] for k in ("id", "pid", "proc_started", "title", "cwd", "source", "last_event", "hidden", "ended")},
                         {"id": A, "pid": P, "proc_started": 1796878936314, "title": "probe-cwd-43", "cwd": "/tmp/probe-cwd",
                          "source": "startup", "last_event": "SessionStart", "hidden": False, "ended": None})
        self.assertIsNone(rec["repo"])      # /tmp/probe-cwd is no repo
        self.assertTrue(rec["transcript"].endswith(A + ".jsonl"))

    def test_the_prompts_title_and_activity_follow_the_events(self):
        self.feed("01-SessionStart-startup")
        self.feed("02-UserPromptSubmit")
        rec = self.feed("03-Stop")
        self.assertEqual((rec["first_prompt"], rec["last_prompt"], rec["title"], rec["last_event"]),
                         ("Say the word alpha.", "Say the word alpha.", "Alpha word request", "Stop"))
        started = rec["started"]
        self.feed("04-UserPromptSubmit")
        rec = self.feed("05-Stop")
        self.assertEqual((rec["first_prompt"], rec["last_prompt"], rec["started"]), ("Say the word alpha.", "Say the word beta.", started))
        self.assertGreater(rec["last_active"], started)

    def test_a_headless_run_records_nothing(self):
        for prefix in ("15-", "16-", "17-", "18-"):
            self.assertIsNone(self.feed(prefix))
        self.assertEqual(self.files(), [])

    def test_without_the_env_the_registry_entrypoint_decides(self):
        no_env = {"CLAUDE_CODE_ENTRYPOINT": ""}
        self.assertIsNotNone(self.feed("01-SessionStart-startup", env=no_env))
        os.unlink(os.path.join(sessions.store_dir(), A + ".json"))
        self.assertIsNone(self.feed("01-SessionStart-startup", registry=False, env=no_env))     # no registry file at all
        self.assertIsNone(self.feed("15-SessionStart-startup", env=no_env))                       # registry says sdk-cli
        with open(self.registry_path(P), "w", encoding="utf-8") as fh:                          # a registry file of another session
            json.dump(dict(fixture("01-")["registry"], sessionId=C), fh)
        payload = fixture("01-")["payload"]
        self.assertIsNone(sessions.upsert(payload, {"CLAUDE_PID": str(P), "ORCH_USAGE_HOME": self.claude}))
        self.assertEqual(self.files(), [])

    def test_a_subagent_event_records_nothing(self):
        self.assertIsNone(self.feed("02-UserPromptSubmit", agent_id="agent-1"))
        self.assertIsNone(self.feed("03-Stop", agent_type="orch:explorer"))
        self.assertEqual(self.files(), [])

    def test_a_bad_id_or_event_records_nothing(self):
        self.assertIsNone(self.feed("01-SessionStart-startup", session_id="../x"))
        self.assertIsNone(self.feed("01-SessionStart-startup", session_id="not-a-uuid"))
        self.assertIsNone(self.feed("01-SessionStart-startup", hook_event_name="PreToolUse"))
        self.assertIsNone(sessions.upsert(["x"], {}))
        self.assertEqual(self.files(), [])

    def test_with_tracking_off_nothing_is_written_or_listed(self):
        self.feed("01-SessionStart-startup")
        self.set_setting("off")
        self.assertIsNone(self.feed("02-UserPromptSubmit"))
        self.assertEqual(self.record(A)["last_event"], "SessionStart")
        self.assertEqual(sessions.load_all(), [])
        self.set_setting("on")
        self.assertEqual([r["id"] for r in sessions.load_all()], [A])

    def test_a_development_copy_without_a_write_target_records_nothing(self):
        with mock.patch.dict(os.environ):
            del os.environ["ORCH_DIR"]
            self.assertIsNone(self.feed("01-SessionStart-startup"))

    def test_the_store_follows_orch_dir_or_orch_data_with_owner_only_modes(self):
        self.feed("01-SessionStart-startup")
        self.assertEqual(sessions.store_dir(), os.path.join(self.root, ".sessions"))
        self.assertEqual(stat.S_IMODE(os.stat(sessions.store_dir()).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(sessions.store_dir(), A + ".json")).st_mode), 0o600)
        with mock.patch.dict(os.environ, {"ORCH_DATA": self.data}):
            self.assertEqual(sessions.store_dir(), os.path.join(self.data, "sessions"))
            self.feed("01-SessionStart-startup")
            self.assertEqual(self.files(), [A + ".json"])

    def test_a_long_prompt_is_stored_cut_to_300_characters_on_one_line(self):
        rec = self.feed("02-UserPromptSubmit", prompt="word  " * 200 + "\n\x07tail")
        self.assertEqual(len(rec["first_prompt"]), 300)
        self.assertEqual(rec["first_prompt"], ("word " * 200)[:300])

    def test_hidden_and_first_prompt_survive_later_events(self):
        self.feed("02-UserPromptSubmit")
        sessions.hide(A[:8])
        self.feed("04-UserPromptSubmit")
        rec = self.feed("05-Stop")
        self.assertEqual((rec["hidden"], rec["first_prompt"]), (True, "Say the word alpha."))
        sessions.hide(A, False)
        self.assertFalse(self.record(A)["hidden"])

    def test_session_end_sets_ended_and_a_later_event_clears_it(self):
        self.feed("02-UserPromptSubmit")
        self.assertEqual(self.feed("06-SessionEnd-clear")["ended"], "clear")
        self.assertEqual(self.feed("04-UserPromptSubmit")["ended"], None)

    def test_pane_and_plugin_prompts_leave_the_prompt_fields_but_move_last_active(self):
        before = self.feed("02-UserPromptSubmit")
        for text in ("orch-pane: make this an orch task", "The orch plugin sent a message:\nwake up",
                     "orch started this conversation fresh to save tokens (cache expired)"):
            rec = self.feed("04-UserPromptSubmit", prompt=text)
            self.assertEqual((rec["first_prompt"], rec["last_prompt"]), (before["first_prompt"], before["last_prompt"]), text)
            self.assertGreater(rec["last_active"], before["last_active"])
            before = rec
        self.assertEqual(self.feed("04-UserPromptSubmit", prompt="The orchestra sent a message")["last_prompt"], "The orchestra sent a message")

    def test_a_stop_while_the_session_drives_exactly_one_active_task_sets_task_for_good(self):
        d = self.task("task-x", A)
        self.feed("02-UserPromptSubmit")
        self.assertNotIn("task", self.record(A))
        self.assertEqual(self.feed("03-Stop")["task"], "proj-a/task-x")
        self.finish(d)
        self.assertEqual(self.feed("05-Stop")["task"], "proj-a/task-x")

    def test_no_task_when_the_session_drives_none_or_two(self):
        self.task("task-x", C)
        self.assertNotIn("task", self.feed("03-Stop"))
        self.task("task-y", A)
        self.task("task-z", A)
        self.assertNotIn("task", self.feed("05-Stop"))

    def test_the_repo_is_the_git_toplevel_of_the_cwd(self):
        repo = os.path.realpath(os.path.join(self.tmp, "proj"))
        os.makedirs(os.path.join(repo, "sub"))
        subprocess.run(["git", "init", "-q", repo], check=True)
        rec = self.feed("01-SessionStart-startup", cwd=os.path.join(repo, "sub"))
        self.assertEqual((rec["repo"], rec["cwd"]), (repo, os.path.join(repo, "sub")))

    def test_the_session_start_hook_prunes_old_records(self):
        self.write_record(OLD, last_active="2026-09-01T10:00:00Z")
        self.feed("02-UserPromptSubmit")
        self.assertIn(OLD + ".json", self.files())
        self.feed("01-SessionStart-startup")
        self.assertEqual(self.files(), [A + ".json"])


class TestPrune(Case):
    def test_it_removes_a_61_day_record_keeps_a_59_day_one_and_leaves_other_files_alone(self):
        os.environ["ORCH_NOW"] = "2026-12-10T00:00:00Z"
        self.write_record("aaaaaaaa-0000-4000-8000-000000000061", last_active="2026-10-10T00:00:00Z")     # 61 days
        self.write_record("aaaaaaaa-0000-4000-8000-000000000059", last_active="2026-10-12T00:00:00Z")     # 59 days
        folder = sessions.store_dir()
        with open(os.path.join(folder, "notes.txt"), "w") as fh:
            fh.write("x")
        outside = os.path.join(self.tmp, "outside.json")
        with open(outside, "w") as fh:
            json.dump({"id": "x", "last_active": "2020-01-01T00:00:00Z"}, fh)
        try:
            os.symlink(outside, os.path.join(folder, "bbbbbbbb-0000-4000-8000-000000000001.json"))
        except (OSError, NotImplementedError):
            self.skipTest("no symlinks")
        os.makedirs(os.path.join(folder, "cccccccc-0000-4000-8000-000000000001.json"))
        self.assertEqual(sessions.prune(60), 1)
        self.assertEqual(self.files(), ["aaaaaaaa-0000-4000-8000-000000000059.json", "bbbbbbbb-0000-4000-8000-000000000001.json",
                                        "cccccccc-0000-4000-8000-000000000001.json", "notes.txt"])
        self.assertTrue(os.path.exists(outside))

    def test_a_record_without_last_active_ages_by_its_mtime(self):
        path = os.path.join(sessions.store_dir(), OLD + ".json")
        os.makedirs(sessions.store_dir())
        with open(path, "w") as fh:
            fh.write("{}")
        os.utime(path, (0, 0))
        self.assertEqual(sessions.prune(60), 1)


class TestReplaced(Case):
    def view(self, live_ids=(), **kw):
        live = tuple(sessionfacts.Entry(P, sid, "/tmp/probe-cwd", "") for sid in live_ids)
        return {r["id"]: r for r in sessions.view(sessions.load_all(), live, **kw)}

    def test_a_clear_replaces_the_old_conversation_alive_or_gone(self):
        for prefix in ("01-", "02-", "03-", "06-", "07-", "08-", "09-"):
            self.feed(prefix)
        for live in ((C,), ()):
            rows = self.view(live)
            self.assertEqual((rows[A]["replaced"], rows[C]["replaced"]), (True, False), live)

    def test_a_resume_in_the_same_process_replaces_the_newer_conversation_alive_or_gone(self):
        for prefix in ("01-", "02-", "03-", "06-", "07-", "08-", "09-", "10-", "11-", "12-", "13-"):
            self.feed(prefix)
        self.assertEqual(self.record(C)["pid"], self.record(A)["pid"])
        self.assertEqual(self.record(C)["proc_started"], self.record(A)["proc_started"])
        for live in ((A,), ()):
            rows = self.view(live)
            self.assertEqual((rows[A]["replaced"], rows[C]["replaced"]), (False, True), live)
        self.assertEqual((self.view((A,))[A]["live"], self.view((A,))[C]["live"]), (True, False))

    def test_records_of_other_processes_or_without_a_process_are_never_replaced(self):
        self.write_record(OLD, pid=P, proc_started=1)                                 # same pid, another start
        self.write_record("22222222-aaaa-4bbb-8ccc-222222222222")                      # no pid
        self.write_record("33333333-aaaa-4bbb-8ccc-222222222222", pid=P, proc_started=1796878936314)
        self.feed("01-SessionStart-startup")
        rows = self.view()
        self.assertEqual({sid: r["replaced"] for sid, r in rows.items()},
                         {OLD: False, "22222222-aaaa-4bbb-8ccc-222222222222": False,
                          "33333333-aaaa-4bbb-8ccc-222222222222": True, A: False})

    def test_orchestrated_this_session_and_in_cwd(self):
        repo = os.path.realpath(os.path.join(self.tmp, "proj"))
        os.makedirs(repo)
        self.write_record(A, repo=repo, cwd=repo)
        self.write_record(C, task="proj-a/t")
        self.write_record(OLD, repo=None, cwd="/elsewhere")
        rows = self.view(drivers={OLD}, this_session=A, cwd=repo)
        self.assertEqual({sid: (r["orchestrated"], r["this_session"], r["in_cwd"]) for sid, r in rows.items()},
                         {A: (False, True, True), C: (True, False, None), OLD: (True, False, False)})
        self.assertIsNone(self.view()[A]["in_cwd"])

    def test_drivers_of_finished_tasks_are_collected(self):
        d = self.task("task-x", A)
        self.task("task-y", C)
        self.finish(d)
        self.assertEqual(sessions.all_drivers(), {A, C})


class TestCli(Case):
    def run_cli(self, *argv, stdin=None, **env):
        e = {k: v for k, v in os.environ.items() if not k.startswith(("ORCH_", "CLAUDE"))}
        e.update(ORCH_DIR=self.root, ORCH_USAGE_HOME=self.claude, **env)
        return subprocess.run([sys.executable, os.path.join(BIN, "orch")] + list(argv), input=stdin, env=e,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", errors="replace", timeout=60)

    def test_the_hook_survives_bad_input_silently(self):
        for stdin in ("", "not json", "[1]", "{}", json.dumps({"session_id": 5})):
            res = self.run_cli("hook", "session", stdin=stdin)
            self.assertEqual((res.returncode, res.stdout, res.stderr), (0, "", ""), stdin)
        self.assertEqual(self.files(), [])

    def test_the_hook_through_the_launcher_records_and_stays_silent(self):
        fx = fixture("01-SessionStart-startup")
        with open(self.registry_path(P), "w", encoding="utf-8") as fh:
            json.dump(fx["registry"], fh)
        res = self.run_cli("hook", "session", stdin=json.dumps(fx["payload"]), **fx["env"])
        self.assertEqual((res.returncode, res.stdout, res.stderr), (0, "", ""))
        self.assertEqual(self.record(A)["title"], "probe-cwd-43")
        sdk = fixture("15-")
        res = self.run_cli("hook", "session", stdin=json.dumps(sdk["payload"]), **sdk["env"])
        self.assertEqual((res.returncode, res.stdout, res.stderr), (0, "", ""))
        self.assertEqual(self.files(), [A + ".json"])

    def test_a_malformed_settings_file_prints_nothing_from_the_hook(self):
        os.makedirs(self.root)
        with open(os.path.join(self.root, ".orch-settings.json"), "w") as fh:
            fh.write("{broken")
        fx = fixture("01-SessionStart-startup")
        res = self.run_cli("hook", "session", stdin=json.dumps(fx["payload"]), **fx["env"])
        self.assertEqual((res.returncode, res.stdout, res.stderr), (0, "", ""))
        self.assertEqual(self.files(), [A + ".json"])

    def test_sessions_lists_hides_and_unhides(self):
        self.write_record(A, title="Alpha", cwd="/tmp/a", last_active="2099-01-01T00:00:00Z")
        self.write_record(C, title="Task driver", cwd="/tmp/c", task="proj-a/t", last_active="2099-01-01T00:00:00Z")
        res = self.run_cli("sessions", "--json")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual([r["id"] for r in json.loads(res.stdout)], [A])
        self.assertEqual(sorted(r["id"] for r in json.loads(self.run_cli("sessions", "--json", "--all").stdout)), sorted([A, C]))
        text = self.run_cli("sessions").stdout
        self.assertIn(A, text)
        self.assertNotIn(C, text)
        self.assertEqual(self.run_cli("sessions", "hide", A[:6]).stdout, A + "\n")
        self.assertEqual(json.loads(self.run_cli("sessions", "--json").stdout), [])
        self.assertTrue(self.record(A)["hidden"])
        self.run_cli("sessions", "unhide", A)
        self.assertEqual([r["id"] for r in json.loads(self.run_cli("sessions", "--json").stdout)], [A])

    def test_sessions_refuses_an_unknown_or_ambiguous_prefix(self):
        self.write_record("aaaa0000-0000-4000-8000-000000000001")
        self.write_record("aaaa0000-0000-4000-8000-000000000002")
        for argv in (["hide", "bbbb"], ["hide", "aaaa"], ["hide"], ["frob"]):
            self.assertEqual(self.run_cli("sessions", *argv).returncode, 1, argv)

    def test_sessions_lists_nothing_with_tracking_off(self):
        self.write_record(A, last_active="2099-01-01T00:00:00Z")
        self.set_setting("off")
        self.assertEqual(json.loads(self.run_cli("sessions", "--json", "--all").stdout), [])

    def test_the_hook_is_wired_in_hooks_json_for_the_four_events(self):
        with open(os.path.join(os.path.dirname(BIN), "hooks", "hooks.json"), encoding="utf-8") as fh:
            hooks = json.load(fh)["hooks"]
        for event in sessions.EVENTS:
            commands = [h["command"] for group in hooks[event] for h in group["hooks"]]
            self.assertIn('"${CLAUDE_PLUGIN_ROOT}/bin/orch" hook session', commands, event)


if __name__ == "__main__":
    unittest.main()
