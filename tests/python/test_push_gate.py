"""The push `ask` of project agents (`orch hook git-guard`, pa_gate.py) and the mode notes of the PreToolUse hooks."""
import io
import json
import os
import subprocess
import sys
import unittest
from unittest import mock

import pa_testbase as base
from pa_testbase import aid, owner, record, uid

from orchlib import gitguard, pa_gate
from orchlib import pa_store as store

BIN = os.path.join(os.path.dirname(os.path.dirname(base.HERE)), "plugin", "bin")
LAUNCHER = os.path.join(BIN, "orch")
ANSWER = {"hookSpecificOutput": {
    "hookEventName": "PreToolUse", "permissionDecision": "ask",
    "permissionDecisionReason": "orch: this session is a project agent; a git push needs your OK here"}}
PUSH = "git push origin main"
SESSION = uid(1001)    # record(1)'s session


def bash(command=PUSH, session=SESSION, **fields):
    payload = {"tool_name": "Bash", "tool_input": {"command": command}, "session_id": session}
    payload.update(fields)
    return payload


class GateBase(base.PABase):
    PROJECT_AGENTS = "off"    # stored off (nothing stored is auto since D28): the push answer reads no setting

    def put(self, *records):
        with store.lock():
            for rec in records:
                store.write_record(rec)

    def raw(self, name, text):
        os.makedirs(store.root(), exist_ok=True)
        with open(os.path.join(store.root(), name), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)

    def hook(self, payload, which="git-guard", marker=None):
        """The hook through the launcher; `payload` a dict, or the stdin text itself."""
        env = dict(os.environ)
        if marker is not None:
            env["ORCH_PROJECT_AGENT"] = marker
        data = payload if isinstance(payload, str) else json.dumps(payload)
        return subprocess.run([sys.executable, LAUNCHER, "hook", which], input=data, capture_output=True,
                              encoding="utf-8", errors="replace", env=env, cwd=self.tmp)

    def asked(self, res, facts=False):
        """The push ask; with `facts` (the gate is on) its reason is today's text plus the clash facts (D8)."""
        self.assertEqual((res.returncode, res.stderr), (0, ""))
        got = json.loads(res.stdout)
        if not facts:
            self.assertEqual(got, ANSWER)
            return
        out, want = got["hookSpecificOutput"], ANSWER["hookSpecificOutput"]
        self.assertEqual({k: v for k, v in out.items() if k != "permissionDecisionReason"},
                         {k: v for k, v in want.items() if k != "permissionDecisionReason"})
        self.assertTrue(out["permissionDecisionReason"].startswith(want["permissionDecisionReason"] + " Clash facts"),
                        out["permissionDecisionReason"])

    def silent(self, res):
        self.assertEqual((res.returncode, res.stdout, res.stderr), (0, "", ""))


class Predicate(unittest.TestCase):
    def test_a_push_is_seen_through_quoting(self):
        for cmd in (PUSH, "git -C /tmp/r push", "g''it push", '"git" push', "\\git push", 'git pu""sh', "GIT PUSH",
                    "ls && git push", "bash -c 'git push'", "git\npush", "x=$(git push)", "git log --grep=push",
                    "/usr/bin/git -c a=b push --force", "echo git; echo push", "git pu\\\nsh origin",
                    "g\\\nit push", "g\\\r\nit pu\\\r\nsh"):
            self.assertTrue(pa_gate.is_push(cmd), cmd)

    def test_other_commands(self):
        for cmd in ("git status", "git pull", "push", "docker push x", "git stash pushed", "git push_all",
                    "git log --grep=pushes", "gitpush", "git repush", ""):
            self.assertFalse(pa_gate.is_push(cmd), cmd)


class Signals(GateBase):
    def test_the_marker_set_to_the_id_asks(self):
        self.asked(self.hook(bash(), marker=aid(1)))

    def test_the_marker_asks_with_any_value(self):
        for value in ("", "null", "0"):
            self.asked(self.hook(bash(), marker=value))

    def test_a_record_alone_asks_in_every_state(self):
        for state in store.STATES:
            self.put(record(1, state=state))
            self.asked(self.hook(bash()))

    def test_neither_signal_no_answer(self):
        self.silent(self.hook(bash()))
        self.put(record(2, owners=[owner(SESSION)], root={"session_id": SESSION, "repo_root": "/tmp/x/main"}))
        self.silent(self.hook(bash()))    # an owner or root of a record is not its session

    def test_a_record_that_does_not_parse_is_no_signal(self):
        good = json.dumps(record(1))
        for name, text in ((aid(1) + ".json", good[:-1] + ', "v": 1}'),           # a duplicate key
                           (aid(1) + ".json", good[:-1] + ', "x": NaN}'),
                           (aid(1) + ".json", good[:-1] + ', "x": 1e999}'),
                           (aid(2) + ".json", good),                              # not this file's id
                           ("." + aid(1) + ".json", good),
                           (aid(1) + ".task", good),
                           (aid(1) + ".json", "{ nope"),
                           (aid(1) + ".json", "[" * 100000)):
            self.raw(name, text)
            self.silent(self.hook(bash()))
            os.unlink(os.path.join(store.root(), name))

    def test_an_entry_that_is_no_regular_file_does_not_block(self):
        os.makedirs(store.root())
        # a FIFO would block a reader; Windows puts none in a folder, so there a folder is the entry that is no file
        make = getattr(os, "mkfifo", os.mkdir)
        make(os.path.join(store.root(), aid(1) + ".json"))
        self.assertIsNone(pa_gate.push_answer(bash(), dict(os.environ)))

    def test_a_store_that_cannot_be_listed_asks(self):
        with open(store.root(), "w", encoding="utf-8", newline="\n") as fh:    # exists, is no directory
            fh.write("x")
        self.asked(self.hook(bash()))
        self.asked(self.hook(bash(session="not-a-session")))
        self.silent(self.hook(bash("git status")))

    def test_no_answer_for_another_command_in_a_managed_session(self):
        self.put(record(1))
        for cmd in ("git status", "git commit -m x", "ls"):
            self.silent(self.hook(bash(cmd), marker=aid(1)))

    def test_a_command_that_is_no_string_gives_no_answer(self):
        for payload in (bash(7), bash(None), {"session_id": SESSION}, {"tool_input": 3}):
            self.silent(self.hook(payload, marker=aid(1)))

    def test_unreadable_input_asks_only_with_the_marker(self):
        self.put(record(1))
        for raw in ("", "{ not json", "[]", "null", "[" * 100000):
            self.silent(self.hook(raw))
            self.asked(self.hook(raw, marker=""))

    def test_an_error_on_the_way_asks_only_with_the_marker(self):
        with mock.patch.object(pa_gate, "is_push", side_effect=RuntimeError):
            self.assertIsNone(pa_gate.push_answer(bash(), {}))
            self.assertEqual(pa_gate.push_answer(bash(), {"ORCH_PROJECT_AGENT": ""}), ANSWER)

    def test_the_guard_asks_when_the_gate_module_fails(self):
        for env, out in (({}, ""), ({"ORCH_PROJECT_AGENT": ""}, json.dumps(ANSWER) + "\n")):
            stdout = io.StringIO()
            with mock.patch.dict(os.environ, env), mock.patch("sys.stdin", io.StringIO(json.dumps(bash()))), \
                    mock.patch("sys.stdout", stdout), \
                    mock.patch.object(pa_gate, "push_answer", side_effect=RuntimeError):
                self.assertEqual(gitguard.run(), 0)
            self.assertEqual(stdout.getvalue(), out)

    def test_every_permission_mode_gets_the_same_ask(self):
        for mode in ("default", "auto", "acceptEdits", "plan", "bypassPermissions", "dontAsk"):
            self.asked(self.hook(bash(permission_mode=mode), marker=aid(1)))

    def test_the_setting_is_not_consulted(self):
        for value in ("off", "offer", "auto"):
            self.ok("setting", "set", "project_agents", value)
            self.asked(self.hook(bash(), marker=aid(1)), facts=value != "off")    # on: the facts are added

    def test_an_agent_docs_refusal_wins(self):
        self.ok("setting", "set", "agent_docs", "on")
        res = self.hook(bash("git push --no-verify"), marker=aid(1))
        self.assertEqual((res.returncode, res.stdout), (2, ""))
        self.assertIn("--no-verify", res.stderr)
        self.asked(self.hook(bash(), marker=aid(1)))    # on, and nothing to refuse
        self.silent(self.hook(bash()))

    def test_the_cli_spelling_answers_too(self):
        res = subprocess.run([sys.executable, LAUNCHER, "-t", "x", "hook", "git-guard"], input=json.dumps(bash()),
                             capture_output=True, encoding="utf-8", env=dict(os.environ, ORCH_PROJECT_AGENT=""))
        self.asked(res)

    def test_the_guard_does_not_load_the_cli_or_the_store(self):
        self.put(record(1))
        code = ("import runpy, sys\n"
                "sys.argv = [sys.argv[1], 'hook', 'git-guard']\n"
                "try:\n    runpy.run_path(sys.argv[0], run_name='__main__')\n"
                "except SystemExit:\n    pass\n"
                "print(sorted(m for m in sys.modules if m.startswith('orchlib.')))\n")
        res = subprocess.run([sys.executable, "-c", code, LAUNCHER], input=json.dumps(bash()), capture_output=True,
                             encoding="utf-8", env=dict(os.environ))
        self.assertEqual(res.returncode, 0, res.stderr)
        answer, modules = res.stdout.strip().split("\n")
        self.assertEqual(json.loads(answer), ANSWER)
        self.assertEqual(modules, "['orchlib.gitguard', 'orchlib.pa_gate']")


class SameAsTheStore(GateBase):
    def test_the_directory_rule(self):
        data = os.path.join(self.tmp, "data")
        for env in ({"ORCH_DATA": data}, {"ORCH_DIR": self.root}, {"ORCH_DATA": data, "ORCH_DIR": self.root}, {}):
            full = {"ORCH_DATA": "", "ORCH_DIR": ""}
            full.update(env)
            with mock.patch.dict(os.environ, full):
                self.assertEqual(pa_gate.root(os.environ), store.root(), env)

    def test_the_record_rules(self):
        self.assertEqual(pa_gate.STATES, store.STATES)
        good = record(1, worktree={"path": "/tmp/x/w", "branch": "pa/general", "base": "main"})
        junk = (None, True, 0, 1, 1.0, "", "x", base.XDIR, "a\0b", aid(1), uid(5), uid(5) + "\n", [], [1], {},
                [{"session_id": uid(1)}], [owner(uid(1))], [owner("x")], [owner(uid(1), agent_id="x")],
                {"session_id": uid(1)}, {"session_id": uid(1), "repo_root": "/r"},
                {"by_orch": 1, "tab_id": 1}, {"by_orch": True, "tab_id": True}, {"by_orch": True, "tab_id": None},
                {"by_orch": True}, {"path": "p", "branch": "b"}, {"path": "p", "branch": "b", "base": "m"})
        variants = [good, record(1), None, [], "x"]
        for key in good:
            variants.append({k: v for k, v in good.items() if k != key})
            variants.extend(dict(good, **{key: value}) for value in junk)
        accepted = 0
        for rec in variants:
            for agent_id in (aid(1), aid(2), "x"):
                want = store.is_record(rec, agent_id)
                accepted += want
                self.assertEqual(pa_gate._is_record(rec, agent_id), want, (rec, agent_id))
        self.assertGreater(accepted, 10)    # both answers occur


class ModeNotes(GateBase):
    PROJECT_AGENTS = "auto"

    def stat(self, session=SESSION):
        try:
            with open(store.mode_path(session), "rb") as fh:
                return fh.read(), os.fstat(fh.fileno()).st_ino
        except FileNotFoundError:
            return None

    def note(self, mode="auto", session=SESSION, **fields):
        pa_gate.note_mode(bash("ls", session=session, permission_mode=mode, **fields))

    def test_written_once_and_rewritten_on_a_change(self):
        self.note("auto")
        first = self.stat()
        self.assertEqual(first[0], b"auto\n")
        with mock.patch("orchlib.paths.write_atomic", side_effect=AssertionError("written again")) as write:
            self.note("auto")
        write.assert_not_called()
        self.assertEqual(self.stat(), first)
        self.note("bypassPermissions")
        self.assertEqual(self.stat()[0], b"bypassPermissions\n")
        self.note("plan")
        self.assertEqual(self.stat()[0], b"plan\n")
        self.assertEqual(os.listdir(os.path.dirname(store.mode_path(SESSION))), [SESSION])

    def test_offer_counts_as_on(self):
        self.ok("setting", "set", "project_agents", "offer")
        self.note()
        self.assertIsNotNone(self.stat())

    def test_payloads_that_are_ignored(self):
        self.note(agent_id="a1")
        self.note(agent_id=None)
        for session in ("x", "../x", SESSION + "\n", SESSION.upper() + "A", None, 7):
            self.note(session=session)
        for mode in ("", "a b", "auto\n", "x" * 33, "../x", None, 7, ["auto"]):
            self.note(mode=mode)
        for payload in (None, [], "x", {}, {"session_id": SESSION}):
            pa_gate.note_mode(payload)
        self.assertFalse(os.path.exists(store.root()))

    def test_off_writes_nothing(self):
        self.ok("setting", "set", "project_agents", "off")
        self.note()
        self.assertFalse(os.path.exists(store.root()))

    def test_no_value_of_the_setting_reads_as_the_default_auto(self):
        """D28: a missing or invalid stored value is `auto`: the mode is noted (in a detected terminal)."""
        with open(gitguard.settings_file(), "w", encoding="utf-8", newline="\n") as fh:
            fh.write('{"project_agents": "yes"}')    # not a value of the setting
        self.note()
        self.assertIsNotNone(self.stat())

    def test_a_development_copy_without_orch_dir_writes_nothing(self):
        del os.environ["ORCH_DIR"]
        path = gitguard.settings_file()
        self.assertTrue(path.startswith(self.home + os.sep))
        os.makedirs(os.path.dirname(path))
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write('{"project_agents": "auto"}')
        self.note()
        self.assertFalse(os.path.exists(store.root()))

    def test_a_failed_write_is_silent(self):
        with open(store.root(), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("x")
        self.note()

    def test_each_hook_notes_the_mode_and_answers_as_before(self):
        cases = (("git-guard", bash("ls")),
                 ("tier", {"tool_name": "Agent", "tool_input": {"subagent_type": "Explore", "prompt": "x"}}),
                 ("ask", {"tool_name": "AskUserQuestion", "tool_input": {}}))
        for n, (which, payload) in enumerate(cases, 1):
            payload = dict(payload, session_id=uid(n), permission_mode="plan")
            self.silent(self.hook(payload, which))
            self.assertEqual(self.stat(uid(n))[0], b"plan\n", which)

    def test_a_refused_line_still_notes_the_mode(self):
        self.ok("setting", "set", "agent_docs", "on")
        res = self.hook(bash("git commit --no-verify", permission_mode="auto"))
        self.assertEqual(res.returncode, 2)
        self.assertEqual(self.stat()[0], b"auto\n")

    def test_a_note_never_changes_the_push_answer(self):
        self.put(record(1))
        self.asked(self.hook(bash(permission_mode="auto")), facts=True)    # the gate is on here
        self.assertEqual(self.stat()[0], b"auto\n")


if __name__ == "__main__":
    unittest.main()
