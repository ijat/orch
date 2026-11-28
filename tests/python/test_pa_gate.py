"""The gate of `project_agents` (pa_gate.effective, roadmap D26 R1): one rule for the five readers (the two hooks'
`note_mode` and `tool_answer`, the CLI's `open`, `adopt` and `send`) and the verb `orch project-agents gate --json`.
Every test runs on a detected terminal (PABase) unless it removes or spoils the `LUNETERM_*` variables itself."""
import contextlib
import json
import os
import stat
import unittest
from unittest import mock

from pa_testbase import INSTANCE, aid, record, uid
from test_project_agents import Env

from orchlib import gitguard, pa_gate, settings, terminal
from orchlib import pa_store as store

OPEN, SEND = "mcp__orch__orch_open", "mcp__orch__orch_send"
SESSION = uid(1)
NO_TERMINAL = "project agents work only in a supported terminal (Luneterm): "


def payload(tool=SEND, **fields):
    out = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": {}, "session_id": SESSION,
           "permission_mode": "auto"}
    out.update(fields)
    return out


class GateBase(Env):
    def spoil(self, how):
        """Make this test's terminal undetected in the way `how` names: the process's environment and the one the CLI
        calls run in (`self.env`) both change."""
        bin_path = self.env["LUNETERM_BIN"]
        if how == "unset":
            for name in ("LUNETERM_BIN", "LUNETERM_INSTANCE"):
                self.env.pop(name, None)
                os.environ.pop(name, None)
            return
        if how == "no-instance":
            self.env.pop("LUNETERM_INSTANCE")
            os.environ.pop("LUNETERM_INSTANCE")
            return
        if how == "relative":
            value = os.path.relpath(bin_path)
        elif how == "not-executable":
            copy = os.path.join(self.tmp, "plain-file")
            with open(copy, "w", encoding="utf-8", newline="\n") as fh:
                fh.write("x")
            os.chmod(copy, stat.S_IRUSR | stat.S_IWUSR)
            value = copy
        elif how == "directory":
            value = os.path.join(self.tmp, "bin")
        elif how == "missing":
            value = os.path.join(self.tmp, "no-such-luneterm")
        for env in (self.env, os.environ):
            if how == "bad-instance":
                env["LUNETERM_INSTANCE"] = "short"
            else:
                env["LUNETERM_BIN"] = value

    @contextlib.contextmanager
    def spoiled(self, how):
        """The terminal undetected in the way `how` names, for the block only."""
        saved = dict(os.environ), dict(self.env)
        self.spoil(how)
        try:
            yield
        finally:
            os.environ.clear()
            os.environ.update(saved[0])
            self.env.clear()
            self.env.update(saved[1])

    def write_settings(self, text):
        if text is None:
            if os.path.exists(gitguard.settings_file()):
                os.unlink(gitguard.settings_file())
        else:
            with open(gitguard.settings_file(), "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)

    def tree(self):
        """Every file under the data root, with its bytes."""
        out = {}
        for folder, _dirs, names in os.walk(self.root):
            for name in names:
                path = os.path.join(folder, name)
                with open(path, "rb") as fh:
                    out[os.path.relpath(path, self.root)] = fh.read()
        return out

    def gate(self):
        rc, out, err = self.pa("gate", "--json")
        self.assertEqual((rc, err), (0, ""))
        return json.loads(out)


SPOILS = ("unset", "relative", "not-executable", "directory", "missing", "no-instance", "bad-instance")
STORED = ((None, "off", False), ("off", "off", True), ("offer", "offer", True), ("auto", "auto", True),
          ("AUTO", "off", False), (1, "off", False), (None, "off", False), (["auto"], "off", False),
          (True, "off", False))


class TestEffective(GateBase):
    def test_every_stored_value_detected(self):
        for stored, value, was_stored in STORED:
            with self.subTest(stored=stored):
                settings_obj = {} if stored is None else {"project_agents": stored}
                got = pa_gate.effective(settings_obj, os.environ)
                self.assertEqual(got, (value, "setting" if value == "off" else None, None))
                self.assertEqual(pa_gate.stored_value(settings_obj), (value, was_stored))

    def test_a_key_that_is_no_object_or_is_missing_reads_as_the_default(self):
        for obj in ({}, {"agent_docs": "on"}, [], None, "auto"):
            self.assertEqual(pa_gate.effective(obj, os.environ), ("off", "setting", None), obj)

    def test_an_on_value_without_a_supported_terminal_is_off(self):
        for how in SPOILS:
            for stored in ("auto", "offer"):
                with self.subTest(how=how, stored=stored), self.spoiled(how):
                    value, why, detail = pa_gate.effective({"project_agents": stored}, os.environ)
                    self.assertEqual((value, why), ("off", "no-terminal"))
                    self.assertEqual(detail, terminal.driver(os.environ).reason)
                    # an off setting stays "setting", whatever the terminal says
                    self.assertEqual(pa_gate.effective({"project_agents": "off"}, os.environ),
                                     ("off", "setting", None))

    def test_the_terminal_rule_is_the_drivers(self):
        """pa_gate repeats terminal.driver's checks so a hook need not load the store: same answer, same reason."""
        cases = [dict(os.environ)]
        for how in SPOILS:
            with self.spoiled(how):
                cases.append(dict(os.environ))
        cases.append({"LUNETERM_BIN": os.environ["LUNETERM_BIN"], "LUNETERM_INSTANCE": "x" * 65})
        cases.append({"LUNETERM_BIN": "", "LUNETERM_INSTANCE": INSTANCE})
        for env in cases:
            drv = terminal.driver(env)
            problem = pa_gate.terminal_problem(env)
            self.assertEqual(problem is None, drv.available, env)
            if not drv.available:
                self.assertEqual(problem, drv.reason, env)

    def test_the_default_has_one_definition(self):
        self.assertEqual(settings.SETTINGS["project_agents"], (pa_gate.DEFAULT, pa_gate.VALUES))
        self.assertEqual(settings.get("project_agents"), "auto")    # PABase stored it
        self.write_settings("{}")
        self.assertEqual(settings.get("project_agents"), pa_gate.DEFAULT)


class TestHooksFollowTheGate(GateBase):
    def decision(self, answer):
        return None if answer is None else answer["hookSpecificOutput"]["permissionDecision"]

    def test_acts_when_detected_with_auto(self):
        self.assertEqual(self.decision(pa_gate.tool_answer(payload(OPEN), {"project_agents": "auto"})), "allow")
        self.assertEqual(self.decision(pa_gate.tool_answer(payload(OPEN), {"project_agents": "offer"})), "ask")
        pa_gate.note_mode(payload(), {"project_agents": "auto"})
        self.assertEqual(store.session_class(SESSION), "prompting")

    def test_does_nothing_when_not_detected_with_auto_stored(self):
        for how in SPOILS:
            with self.subTest(how=how), self.spoiled(how):
                for tool in (OPEN, SEND):
                    self.assertIsNone(pa_gate.tool_answer(payload(tool), {"project_agents": "auto"}), tool)
                pa_gate.note_mode(payload(), {"project_agents": "auto"})
                self.assertFalse(os.path.exists(store.mode_path(SESSION)))

    def test_the_hook_reads_its_own_environment(self):
        """tool_answer takes the environment it is given, not the process's."""
        env = dict(os.environ)
        del env["LUNETERM_BIN"]
        self.assertIsNone(pa_gate.tool_answer(payload(), {"project_agents": "auto"}, env))
        self.assertIsNotNone(pa_gate.tool_answer(payload(), {"project_agents": "auto"}))

    def test_a_changed_default_reaches_the_hooks_and_the_cli(self):
        """The defect this step fixes: the hooks read the raw settings object, so a missing key read as off whatever
        the default was. With the shared default `auto` and no stored key every reader follows it."""
        self.write_settings(None)
        with mock.patch.object(pa_gate, "DEFAULT", "auto"):
            self.assertEqual(self.decision(pa_gate.tool_answer(payload(OPEN), gitguard.load_settings())), "allow")
            pa_gate.note_mode(payload(), gitguard.load_settings())
            self.assertEqual(store.session_class(SESSION), "prompting")
            with store.lock():
                store.write_record(record(1))
            self.known(uid(1))
            rc, out, err = self.pa("send", aid(1), "--text", "hi", "--caller", uid(1))
            self.assertEqual(rc, 0, out + err)
            self.assertEqual(len(store.pending_messages(uid(1001))), 1)
        with mock.patch.object(pa_gate, "DEFAULT", "off"):
            self.assertIsNone(pa_gate.tool_answer(payload(OPEN), gitguard.load_settings()))


class TestVerbsFollowTheGate(GateBase):
    def test_open_adopt_send_refuse_without_a_terminal_and_write_nothing(self):
        with store.lock():
            store.write_record(record(1))
        self.known(uid(1))
        before = self.tree()
        for how in SPOILS:
            with self.subTest(how=how), self.spoiled(how):
                for argv in (("open", self.proj, "--for", "t", "--caller", uid(1)),
                             ("adopt", uid(60), "--caller", uid(1)),
                             ("adopt", "--self", "--caller", uid(1)),
                             ("adopt", "--confirm", "--session", uid(60)),
                             ("send", aid(1), "--text", "x", "--caller", uid(1))):
                    rc, out, err = self.pa(*argv)
                    self.assertEqual((rc, out), (2, ""), argv)
                    self.assertTrue(err.startswith("orch: " + NO_TERMINAL), (argv, err))
                    self.assertIn(terminal.driver(os.environ).reason, err)
        self.assertEqual(self.tree(), before)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.records().keys(), {aid(1)})

    def test_off_keeps_its_own_text(self):
        self.setting_off()
        err = self.refuse(2, "project-agents", "send", aid(1), "--text", "x", "--caller", uid(1))
        self.assertIn("project agents are off: orch setting set project_agents auto", err)
        self.spoil("unset")    # off wins over a missing terminal
        err = self.refuse(2, "project-agents", "send", aid(1), "--text", "x", "--caller", uid(1))
        self.assertIn("project agents are off", err)

    def setting_off(self):
        self.ok("setting", "set", "project_agents", "off")

    def test_acts_when_detected(self):
        with store.lock():
            store.write_record(record(1))
        self.known(uid(1))
        rc, out, err = self.pa("send", aid(1), "--text", "x", "--caller", uid(1))
        self.assertEqual(rc, 0, out + err)
        self.open(self.proj)    # `open` needs the terminal too: it works here

    def test_the_other_verbs_have_no_gate(self):
        """poll, report, take-task, close, release, forget, focus, status and list work while off or without a
        terminal, as built."""
        with store.lock():
            store.write_record(record(1))
        self.setting_off()
        self.spoil("unset")
        for argv in (("poll", "--session", uid(1001), "--json"), ("list", "--json"), ("status",),
                     ("take-task", "--session", uid(1001)),
                     ("report", "--session", uid(1001), "--state", "working")):
            rc, out, err = self.pa(*argv)
            self.assertEqual(rc, 0, (argv, out, err))
        rc, out, err = self.pa("gate", "--json")
        self.assertEqual(rc, 0, err)


class TestGateVerb(GateBase):
    def test_shape_for_each_case(self):
        base_keys = ["detail", "setting", "stored", "terminal", "v", "value", "why"]
        cases = ((None, "off", "off", False), ('{"project_agents": "off"}', "off", "off", True),
                 ('{"project_agents": "offer"}', "offer", "offer", True),
                 ('{"project_agents": "auto"}', "auto", "auto", True),
                 ('{"project_agents": "AUTO"}', "off", "off", False), ('{"project_agents": 1}', "off", "off", False))
        for text, value, setting, stored in cases:
            with self.subTest(text=text):
                self.write_settings(text)
                before = self.tree()
                got = self.gate()
                self.assertEqual(sorted(got), base_keys)
                self.assertEqual(got, {"v": 1, "value": value, "setting": setting, "stored": stored,
                                       "terminal": "luneterm", "why": "setting" if value == "off" else None,
                                       "detail": None})
                self.assertEqual(self.tree(), before)
        self.assertFalse(os.path.exists(self.log))    # no `ctl` call

    def test_no_terminal(self):
        self.write_settings('{"project_agents": "auto"}')
        for how in SPOILS:
            with self.subTest(how=how), self.spoiled(how):
                got = self.gate()
                self.assertEqual((got["value"], got["setting"], got["stored"], got["terminal"], got["why"]),
                                 ("off", "auto", True, None, "no-terminal"))
                self.assertEqual(got["detail"], terminal.driver(os.environ).reason)
        self.assertFalse(os.path.exists(self.log))

    def test_it_works_while_off_without_a_terminal_and_reads_no_registry(self):
        self.write_settings(None)
        self.spoil("unset")
        with mock.patch.object(store, "load_records", side_effect=AssertionError("registry read")), \
                mock.patch("orchlib.sessionfacts.read", side_effect=AssertionError("ps")):
            got = self.gate()
        self.assertEqual((got["value"], got["why"], got["terminal"], got["detail"]), ("off", "setting", None, None))

    def test_json_is_required(self):
        rc, _out, _err = self.pa("gate")
        self.assertNotEqual(rc, 0)

    def test_setting_get_is_unchanged(self):
        self.spoil("unset")
        out, _ = self.ok("setting", "get", "project_agents")
        self.assertEqual(out.strip(), "auto")


if __name__ == "__main__":
    unittest.main()
