"""orch hook interrupt: the Interrupt hook journals a stopped turn on the task its session drives.

Tasks live in a scratch ORCH_DIR; the CLI path runs the real launcher with a scrubbed env."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
BIN = os.path.join(os.path.dirname(os.path.dirname(HERE)), "plugin", "bin")
sys.path.insert(0, BIN)

from orchlib import interrupt, journal  # noqa: E402

SID = "11111111-aaaa-bbbb-cccc-222222222222"
OTHER = "99999999-aaaa-bbbb-cccc-222222222222"
PAYLOAD = {"session_id": SID, "transcript_path": "/x/y.jsonl", "prompt_id": "p-1", "source": "user", "reason": "stop",
           "via": "terminal", "hook_event_name": "Interrupt"}


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="orch-interrupt-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "tasks")
        self.data = os.path.join(self.tmp, "data")

    def task(self, slug="task-x", sid=SID, state="implementing", repo="proj-a", extra=""):
        d = os.path.join(self.root, repo, slug)
        os.makedirs(d)
        with open(os.path.join(d, "status.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("# Status: %s\n\n- task_state: %s\n- driver_session: %s\n%s\n| role | state | timestamp (UTC) | last completed step | notes |\n"
                     "|---|---|---|---|---|\n| implementer | in_progress | 2026-12-09T10:00Z | | |\n" % (slug, state, sid, extra))
        return d

    def lines(self, d):
        try:
            with open(os.path.join(d, "journal.jsonl"), encoding="utf-8") as fh:
                return [json.loads(line) for line in fh]
        except OSError:
            return []

    def run_cli(self, stdin, **env):
        e = {k: v for k, v in os.environ.items() if not k.startswith(("ORCH_", "CLAUDE"))}
        e.update(ORCH_DIR=self.root, ORCH_DATA=self.data, **env)
        return subprocess.run([sys.executable, os.path.join(BIN, "orch"), "hook", "interrupt"], input=stdin, env=e,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", errors="replace", timeout=30)


class TestInterrupt(Case):
    def test_a_task_driven_by_the_session_gets_one_interrupt_line(self):
        d = self.task()
        res = self.run_cli(json.dumps(PAYLOAD))
        self.assertEqual((res.returncode, res.stdout, res.stderr), (0, "", ""))
        (line,) = self.lines(d)
        self.assertEqual({k: line[k] for k in ("repo", "task", "kind", "source", "reason", "via", "prompt_id")},
                         {"repo": "proj-a", "task": "task-x", "kind": "interrupt", "source": "user", "reason": "stop",
                          "via": "terminal", "prompt_id": "p-1"})
        self.assertRegex(line["ts"], r"^\d{4}-\d\d-\d\dT\d\d:\d\dZ$")
        self.run_cli(json.dumps(PAYLOAD))
        self.assertEqual(len(self.lines(d)), 2)          # one line per interrupt

    def test_no_task_writes_nothing(self):
        for sid in (SID, OTHER):
            res = self.run_cli(json.dumps(dict(PAYLOAD, session_id=sid)))     # no tasks at all
            self.assertEqual((res.returncode, res.stdout), (0, ""))
        d = self.task(sid=OTHER)
        res = self.run_cli(json.dumps(PAYLOAD))                                # a task of another session
        self.assertEqual((res.returncode, res.stdout), (0, ""))
        self.assertEqual(self.lines(d), [])
        self.assertFalse(os.path.exists(os.path.join(d, "journal.jsonl")))

    def test_a_finished_task_and_an_ambiguous_session_are_left_alone(self):
        done = self.task(slug="old", state="done")
        self.run_cli(json.dumps(PAYLOAD))
        self.assertEqual(self.lines(done), [])
        a, b = self.task(slug="a"), self.task(slug="b")
        self.run_cli(json.dumps(PAYLOAD))
        self.assertEqual((self.lines(a), self.lines(b)), ([], []))

    def test_missing_fields_are_null_and_junk_input_is_ignored_with_exit_0(self):
        d = self.task()
        for stdin in ("", "not json", "[1]", "null", json.dumps({"session_id": 5}), json.dumps({"session_id": "  "}),
                      json.dumps({"session_id": "../x"})):
            res = self.run_cli(stdin)
            self.assertEqual((res.returncode, res.stdout), (0, ""), stdin)
        self.assertEqual(self.lines(d), [])
        self.run_cli(json.dumps({"session_id": SID, "via": 7, "reason": "a\nb"}))
        (line,) = self.lines(d)
        self.assertEqual((line["source"], line["reason"], line["via"], line["prompt_id"]), (None, "a b", None, None))

    def test_a_copy_not_told_where_to_write_writes_nothing(self):
        d = self.task()
        e = {k: v for k, v in os.environ.items() if not k.startswith(("ORCH_", "CLAUDE"))}
        res = subprocess.run([sys.executable, os.path.join(BIN, "orch"), "hook", "interrupt"], input=json.dumps(PAYLOAD), env=e,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", timeout=30)
        self.assertEqual((res.returncode, res.stdout), (0, ""))
        self.assertEqual(self.lines(d), [])

    def test_a_program_task_line_carries_its_milestone(self):
        d = self.task(extra="- shape: roadmap\n- milestone: M2\n")
        self.run_cli(json.dumps(PAYLOAD))
        (line,) = self.lines(d)
        self.assertEqual(line["milestone"], 2)

    def test_the_schema_knows_the_kind_and_the_journal_command_accepts_it(self):
        schema = journal.load_schema()
        self.assertEqual(schema.kinds["interrupt"], {"fields": ["source", "reason", "via", "prompt_id"], "choice": False})
        d = self.task()
        e = {k: v for k, v in os.environ.items() if not k.startswith(("ORCH_", "CLAUDE"))}
        e.update(ORCH_DIR=self.root, ORCH_DATA=self.data)
        res = subprocess.run([sys.executable, os.path.join(BIN, "orch"), "-t", d, "journal", "interrupt", "source=user", "reason=stop"],
                             env=e, stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", timeout=30)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.lines(d)[0]["kind"], "interrupt")

    def test_hooks_json_wires_it(self):
        with open(os.path.join(BIN, "..", "hooks", "hooks.json"), encoding="utf-8") as f:
            hooks = json.load(f)["hooks"]["Interrupt"]
        self.assertEqual(len(hooks), 1)
        self.assertEqual(hooks[0]["hooks"][0]["command"], '"${CLAUDE_PLUGIN_ROOT}/bin/orch" hook interrupt')

    def test_record_returns_the_task_dir(self):
        d = self.task()
        os.environ["ORCH_DIR"] = self.root
        self.addCleanup(os.environ.pop, "ORCH_DIR", None)
        self.assertEqual(interrupt.record(PAYLOAD), d)
        self.assertIsNone(interrupt.record("x"))


if __name__ == "__main__":
    unittest.main()
