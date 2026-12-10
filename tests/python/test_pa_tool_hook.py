"""`orch hook project-agents` (pa_gate.py): the permission answer for orch's two session tools, and its mode note."""
import io
import json
import os
import subprocess
import sys
import unittest
from unittest import mock

import pa_testbase as base
from pa_testbase import uid

from orchlib import gitguard, pa_gate
from orchlib import pa_store as store

PLUGIN = os.path.join(os.path.dirname(os.path.dirname(base.HERE)), "plugin")
LAUNCHER = os.path.join(PLUGIN, "bin", "orch")
OPEN, SEND = "mcp__orch__orch_open", "mcp__orch__orch_send"
SESSION = uid(1)


def reply(decision, reason):
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision,
                                   "permissionDecisionReason": reason}}


ALLOW = reply("allow", "orch: a project-agents tool between sessions orch manages")
ASK = reply("ask", "orch: opening a project agent (project_agents is offer)")


def call(tool=SEND, **fields):
    payload = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": {"to": "x", "text": "hello"},
               "session_id": SESSION, "permission_mode": "auto"}
    payload.update(fields)
    return payload


class ToolHookBase(base.PABase):
    def hook(self, payload):
        """pa_gate.run() on `payload`, a dict or the stdin bytes: what it printed, parsed, or None for nothing."""
        data = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
        out = io.StringIO()
        self.assertEqual(pa_gate.run(io.BytesIO(data), out), 0)
        return json.loads(out.getvalue()) if out.getvalue() else None

    def mode(self):
        try:
            with open(store.mode_path(SESSION), "rb") as fh:
                return fh.read()
        except FileNotFoundError:
            return None

    def setting(self, value):
        self.ok("setting", "set", "project_agents", value)


class Answers(ToolHookBase):
    def test_auto_allows_both(self):
        for tool in (OPEN, SEND):
            self.assertEqual(self.hook(call(tool)), ALLOW, tool)

    def test_offer_asks_before_an_open_and_allows_a_send(self):
        self.setting("offer")
        self.assertEqual(self.hook(call(OPEN)), ASK)
        self.assertEqual(self.hook(call(SEND)), ALLOW)

    def test_off_gives_no_answer_and_notes_nothing(self):
        self.setting("off")
        for tool in (OPEN, SEND):
            self.assertIsNone(self.hook(call(tool)), tool)
        self.assertFalse(os.path.exists(store.root()))

    def test_no_setting_file_or_no_valid_value_reads_as_the_default_auto(self):
        """D28: nothing stored, or a stored value that is none of the three, is `auto` (in a detected terminal)."""
        for text in (None, "{ nope", "[]", "{}", '{"project_agents": "yes"}', '{"project_agents": ["auto"]}',
                     '{"project_agents": true}', '{"agent_docs": "on"}', '{"project_agents": "AUTO"}'):
            if text is None:
                os.unlink(gitguard.settings_file())
            else:
                with open(gitguard.settings_file(), "w", encoding="utf-8", newline="\n") as fh:
                    fh.write(text)
            for tool in (OPEN, SEND):
                self.assertEqual(self.hook(call(tool)), ALLOW, (text, tool))

    def test_no_setting_file_and_no_terminal_gives_no_answer(self):
        os.unlink(gitguard.settings_file())
        del os.environ["LUNETERM_BIN"]
        for tool in (OPEN, SEND):
            self.assertIsNone(self.hook(call(tool)), tool)
        self.assertFalse(os.path.exists(store.root()))

    def test_no_supported_terminal_gives_no_answer_and_notes_nothing(self):
        """The setting says `auto`, but the hook's own environment names no Luneterm (roadmap D26 R1)."""
        del os.environ["LUNETERM_BIN"]
        for tool in (OPEN, SEND):
            self.assertIsNone(self.hook(call(tool)), tool)
        self.assertFalse(os.path.exists(store.root()))

    def test_a_subagents_call_gets_no_answer_and_notes_nothing(self):
        for value in ("a1", "", None, 0, False):
            for tool in (OPEN, SEND):
                self.assertIsNone(self.hook(call(tool, agent_id=value)), (tool, value))
        self.assertFalse(os.path.exists(store.root()))

    def test_only_the_two_exact_names_are_answered(self):
        for tool in (SEND + "2", SEND + " ", " " + SEND, SEND + "\n", SEND.upper(), "mcp__other__orch_send",
                     "orch_send", OPEN + "|" + SEND, "mcp__orch__orch_(open|send)", "Bash", "", None, 7, True,
                     [SEND], {SEND: 1}):
            self.assertIsNone(self.hook(call(tool)), tool)
        payload = call()
        del payload["tool_name"]
        self.assertIsNone(self.hook(payload))

    def test_input_that_is_no_clean_json_object(self):
        good = json.dumps(call())
        for raw in (good[:-1] + ', "tool_name": "%s"}' % SEND,              # a duplicate key
                    good[:-1] + ', "agent_id": "a", "agent_id": null}',
                    good.replace('"text": "hello"', '"text": "a", "text": "b"'),    # nested
                    good[:-1] + ', "x": NaN}', good[:-1] + ', "x": 1e999}', good + good, good[:-1],
                    "[%s]" % good, json.dumps(good), "null", "7", "", "   ", "[" * 100000):
            self.assertIsNone(self.hook(raw.encode("utf-8")), raw[:200])
        for raw in (good.encode("utf-8").replace(b"hello", b"\xff"), good.encode("utf-16"),
                    b"\xef\xbb\xbf" + good.encode("utf-8")):
            self.assertIsNone(self.hook(raw), raw[:40])
        self.assertFalse(os.path.exists(store.root()))

    def test_the_tool_input_has_no_say(self):
        for value in (None, 7, "x", [], {"agent_id": "a", "tool_name": "Bash"}):
            self.assertEqual(self.hook(call(tool_input=value)), ALLOW, value)
        payload = call("Bash", tool_input={"tool_name": SEND})
        self.assertIsNone(self.hook(payload))

    def test_the_answer_needs_no_session_id_or_mode(self):
        payload = call()
        del payload["session_id"], payload["permission_mode"]
        self.assertEqual(self.hook(payload), ALLOW)
        self.assertFalse(os.path.exists(store.root()))

    def test_an_error_on_the_way_gives_no_answer(self):
        for target, name in ((pa_gate, "tool_answer"), (pa_gate, "note_mode"), (gitguard, "load_settings")):
            for error in (RuntimeError, KeyboardInterrupt):
                with mock.patch.object(target, name, side_effect=error):
                    self.assertIsNone(self.hook(call()), (name, error))
        for stdin in (mock.Mock(**{"read.side_effect": OSError}), io.StringIO(json.dumps(call()))):
            out = io.StringIO()
            self.assertEqual((pa_gate.run(stdin, out), out.getvalue()), (0, ""))
        with mock.patch("sys.stdin", None):
            out = io.StringIO()
            self.assertEqual((pa_gate.run(stdout=out), out.getvalue()), (0, ""))

    def test_an_answer_that_cannot_be_written_still_returns_0(self):
        out = mock.Mock(**{"write.side_effect": BrokenPipeError})
        self.assertEqual(pa_gate.run(io.BytesIO(json.dumps(call()).encode("utf-8")), out), 0)


class ModeNote(ToolHookBase):
    def test_written_when_new_kept_when_equal_rewritten_on_a_change(self):
        self.hook(call())
        self.assertEqual(self.mode(), b"auto\n")
        with mock.patch("orchlib.paths.write_atomic", side_effect=AssertionError("written again")) as write:
            self.assertEqual(self.hook(call()), ALLOW)
        write.assert_not_called()
        self.hook(call(permission_mode="bypassPermissions"))
        self.assertEqual(self.mode(), b"bypassPermissions\n")

    def test_a_mode_that_is_no_mode_name_is_not_written_and_changes_no_answer(self):
        for value in ("Auto ", "auto\n", "", "x" * 33):
            self.assertEqual(self.hook(call(permission_mode=value)), ALLOW, value)
        self.assertFalse(os.path.exists(store.root()))

    def test_an_unknown_mode_name_is_written_and_has_no_class(self):
        self.hook(call(permission_mode="dontAsk"))
        self.assertEqual(self.mode(), b"dontAsk\n")
        self.assertIsNone(store.session_class(SESSION))

    def test_no_supported_terminal_writes_no_mode(self):
        os.environ["LUNETERM_INSTANCE"] = "bad"    # the setting is `auto`; the terminal is not one
        self.hook(call())
        self.hook(call("Bash", permission_mode="plan"))
        self.assertIsNone(self.mode())
        self.assertFalse(os.path.exists(store.root()))

    def test_noted_before_the_answer_and_for_a_call_that_gets_none(self):
        with mock.patch.object(pa_gate, "tool_answer", side_effect=RuntimeError):
            self.assertIsNone(self.hook(call()))
        self.assertEqual(self.mode(), b"auto\n")
        self.assertIsNone(self.hook(call("Bash", permission_mode="plan")))
        self.assertEqual(self.mode(), b"plan\n")


class ModeWriter(ToolHookBase):
    """`orch hook mode` (pa_gate.mode_run): the mod's writer; note_mode stays the only validation."""
    def run_mode(self, payload):
        data = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            self.assertEqual(pa_gate.mode_run(io.BytesIO(data)), 0)
        self.assertEqual(out.getvalue(), "")

    @staticmethod
    def note(**fields):
        payload = {"session_id": SESSION, "permission_mode": "auto"}
        payload.update(fields)
        return payload

    def test_writes_from_a_good_payload_once(self):
        self.run_mode(self.note())
        self.assertEqual(self.mode(), b"auto\n")
        with mock.patch("orchlib.paths.write_atomic", side_effect=AssertionError("written again")) as write:
            self.run_mode(self.note())
        write.assert_not_called()
        self.run_mode(self.note(permission_mode="bypassPermissions"))
        self.assertEqual(self.mode(), b"bypassPermissions\n")

    def test_odd_payloads_write_nothing(self):
        for fields in ({"permission_mode": "Auto "}, {"permission_mode": "auto\n"}, {"permission_mode": ""},
                       {"permission_mode": "x" * 33}, {"permission_mode": 7}, {"permission_mode": None},
                       {"permission_mode": ["auto"]}, {"session_id": "not-a-uuid"}, {"session_id": "ABCDEF00-0000-4000-8000-000000000001"},
                       {"session_id": 7}, {"agent_id": "a1"}, {"agent_id": None}, {"agent_id": ""}):
            self.run_mode(self.note(**fields))
            self.assertIsNone(self.mode(), fields)
        for key in ("session_id", "permission_mode"):
            payload = self.note()
            del payload[key]
            self.run_mode(payload)
        self.assertFalse(os.path.exists(store.root()))

    def test_another_sessions_id_writes_that_sessions_file_only(self):
        other = uid(2)
        self.run_mode(self.note(session_id=other))
        self.assertIsNone(self.mode())
        self.assertTrue(os.path.isfile(store.mode_path(other)))

    def test_no_terminal_or_the_setting_off_writes_nothing(self):
        self.setting("off")
        self.run_mode(self.note())
        self.setting("auto")
        del os.environ["LUNETERM_BIN"]
        self.run_mode(self.note())
        os.environ["LUNETERM_INSTANCE"] = "bad"
        self.run_mode(self.note())
        self.assertFalse(os.path.exists(store.root()))

    def test_garbage_exits_0_and_writes_nothing(self):
        good = json.dumps(self.note())
        for raw in (good[:-1] + ', "session_id": "x"}', good[:-1] + ', "x": NaN}', good[:-1], "[%s]" % good, "null",
                    "7", "", "   ", "[" * 100000):
            self.run_mode(raw.encode("utf-8"))
        for raw in (good.encode("utf-8") + b"\xff", b"\xff", good.encode("utf-16")):
            self.run_mode(raw)
        self.assertFalse(os.path.exists(store.root()))
        for stdin in (mock.Mock(**{"read.side_effect": OSError}),):
            self.assertEqual(pa_gate.mode_run(stdin), 0)
        with mock.patch("sys.stdin", None):
            self.assertEqual(pa_gate.mode_run(), 0)

    def test_it_never_answers_a_permission(self):
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            pa_gate.mode_run(io.BytesIO(json.dumps(call()).encode("utf-8")))
        self.assertEqual(out.getvalue(), "")

    def test_through_the_launcher(self):
        data = json.dumps(self.note()).encode("utf-8")
        for argv in ((LAUNCHER, "hook", "mode"), (LAUNCHER, "-t", "x", "hook", "mode")):    # the early path, then the CLI's
            os.makedirs(os.path.dirname(store.mode_path(SESSION)), exist_ok=True)
            if os.path.exists(store.mode_path(SESSION)):
                os.unlink(store.mode_path(SESSION))
            res = subprocess.run([sys.executable] + list(argv), input=data, capture_output=True, env=dict(os.environ),
                                 cwd=self.tmp, timeout=60)
            self.assertEqual((res.returncode, res.stdout, res.stderr), (0, b"", b""), argv)
            self.assertEqual(self.mode(), b"auto\n", argv)
        res = subprocess.run([sys.executable, LAUNCHER, "hook", "mode"], input=b"\xff{", capture_output=True,
                             env=dict(os.environ), cwd=self.tmp, timeout=60)
        self.assertEqual((res.returncode, res.stdout, res.stderr), (0, b"", b""))

    def test_hooks_json_is_unchanged_by_the_mode_writer(self):
        with open(os.path.join(PLUGIN, "hooks", "hooks.json"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertNotIn("hook mode", text)
        # The mode writer stays an engine listener, never a hook. The one UserPromptSubmit entry hooks.json may hold is the
        # session recorder (`orch hook session`: exit 0, prints nothing, so it adds no context and rewrites no prompt).
        for entry in json.loads(text)["hooks"].get("UserPromptSubmit", []):
            for hook in entry["hooks"]:
                self.assertTrue(hook["command"].endswith('/bin/orch" hook session'), hook["command"])


class Launcher(ToolHookBase):
    def launch(self, data, *argv):
        return subprocess.run([sys.executable] + list(argv or (LAUNCHER, "hook", "project-agents")), input=data,
                              capture_output=True, env=dict(os.environ), cwd=self.tmp, timeout=60)

    def test_the_hook_through_the_launcher(self):
        data = json.dumps(call()).encode("utf-8")
        for argv in ((), (LAUNCHER, "-t", "x", "hook", "project-agents")):    # the early path, then the CLI's
            res = self.launch(data, *argv)
            self.assertEqual((res.returncode, res.stderr), (0, b""), argv)
            self.assertEqual(json.loads(res.stdout), ALLOW, argv)
        self.assertEqual(self.mode(), b"auto\n")
        res = self.launch(b"\xff{")
        self.assertEqual((res.returncode, res.stdout, res.stderr), (0, b"", b""))

    def test_it_loads_neither_the_cli_nor_the_store(self):
        code = ("import runpy, sys\n"
                "sys.argv = [sys.argv[1], 'hook', 'project-agents']\n"
                "try:\n    runpy.run_path(sys.argv[0], run_name='__main__')\n"
                "except SystemExit:\n    pass\n"
                "print(sorted(m for m in sys.modules if m.startswith('orchlib.')))\n")
        payload = call()
        del payload["permission_mode"]    # writing a mode is what loads orchlib.paths
        res = self.launch(json.dumps(payload).encode("utf-8"), "-c", code, LAUNCHER)
        self.assertEqual(res.returncode, 0, res.stderr)
        answer, modules = res.stdout.decode("utf-8").splitlines()
        self.assertEqual(json.loads(answer), ALLOW)
        self.assertEqual(modules, "['orchlib.gitguard', 'orchlib.pa_gate']")

    def test_hooks_json_sends_exactly_the_two_tools_here(self):
        with open(os.path.join(PLUGIN, "hooks", "hooks.json"), encoding="utf-8") as fh:
            entries = json.load(fh)["hooks"]["PreToolUse"]
        mine = [e for e in entries if any(h["command"].endswith(" hook project-agents") for h in e["hooks"])]
        self.assertEqual(mine, [{"matcher": OPEN + "|" + SEND, "hooks": [
            {"type": "command", "command": '"${CLAUDE_PLUGIN_ROOT}/bin/orch" hook project-agents'}]}])


if __name__ == "__main__":
    unittest.main()
