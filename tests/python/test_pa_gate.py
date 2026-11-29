"""The gate of `project_agents` (pa_gate.effective, roadmap D26 R1): one rule for the five readers (the two hooks'
`note_mode` and `tool_answer`, the CLI's `open`, `adopt` and `send`) and the verb `orch project-agents gate --json`.
Every test runs on a detected terminal (PABase) unless it removes or spoils the `LUNETERM_*` variables itself."""
import contextlib
import json
import os
import shutil
import stat
import subprocess
import sys
import time
import unittest
from unittest import mock

import pa_testbase as base
from pa_testbase import INSTANCE, PABase, aid, record, uid
from test_project_agents import Env

from orchlib import clash, gitguard, merge, pa_gate, sessionfacts, settings, terminal, usage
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
# (the stored value, the value that reads from it, whether it counts as stored): a missing or invalid one reads as the default
STORED = ((None, "auto", False), ("off", "off", True), ("offer", "offer", True), ("auto", "auto", True),
          ("AUTO", "auto", False), (1, "auto", False), (None, "auto", False), (["auto"], "auto", False),
          (True, "auto", False))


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
            self.assertEqual(pa_gate.effective(obj, os.environ), ("auto", None, None), obj)    # detected terminal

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
        cases = ((None, "auto", "auto", False), ('{"project_agents": "off"}', "off", "off", True),
                 ('{"project_agents": "offer"}', "offer", "offer", True),
                 ('{"project_agents": "auto"}', "auto", "auto", True),
                 ('{"project_agents": "AUTO"}', "auto", "auto", False), ('{"project_agents": 1}', "auto", "auto", False))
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
        self.write_settings('{"project_agents": "off"}')    # stored off: nothing stored is auto now (D28)
        self.spoil("unset")
        with mock.patch.object(store, "load_records", side_effect=AssertionError("registry read")), \
                mock.patch("orchlib.sessionfacts.read", side_effect=AssertionError("ps")):
            got = self.gate()
        self.assertEqual((got["value"], got["why"], got["terminal"], got["detail"]), ("off", "setting", None, None))

    def test_nothing_stored_and_no_terminal_is_off_and_says_why(self):
        """D26 R1 with the default `auto`: the setting's value stays auto, the effective one is off, no registry read."""
        self.write_settings(None)
        self.spoil("unset")
        with mock.patch.object(store, "load_records", side_effect=AssertionError("registry read")), \
                mock.patch("orchlib.sessionfacts.read", side_effect=AssertionError("ps")):
            got = self.gate()
        self.assertEqual((got["value"], got["setting"], got["stored"], got["why"], got["terminal"]),
                         ("off", "auto", False, "no-terminal", None))
        self.assertEqual(got["detail"], terminal.driver(os.environ).reason)

    def test_json_is_required(self):
        rc, _out, _err = self.pa("gate")
        self.assertNotEqual(rc, 0)

    def test_setting_get_is_unchanged(self):
        self.spoil("unset")
        out, _ = self.ok("setting", "get", "project_agents")
        self.assertEqual(out.strip(), "auto")


# -- the Bash hook: the push dialog's facts and the override dialog (M4 step 5) ------------------------------------

LAUNCHER = os.path.join(os.path.dirname(os.path.dirname(base.HERE)), "plugin", "bin", "orch")
PLAIN = "orch: this session is a project agent; a git push needs your OK here"
OVERRIDE = "orch: overriding a clash check needs your OK here"
ME, PEER = uid(2001), uid(2002)


def bash(command, session=ME, **fields):
    out = {"tool_name": "Bash", "tool_input": {"command": command}, "session_id": session}
    out.update(fields)
    return out


def reason(answer):
    out = answer["hookSpecificOutput"]
    assert out["permissionDecision"] == "ask" and out["hookEventName"] == "PreToolUse"
    return out["permissionDecisionReason"]


class HookBase(PABase):
    """A repo on `main`, a registry of live sessions (this process's own pid and its parent's, so liveness is real in
    the hook subprocesses too), and the gate on (PABase's `auto`)."""

    def setUp(self):
        super().setUp()
        self.sessions = os.path.join(self.usage_home, "sessions")
        shutil.rmtree(self.sessions)
        os.makedirs(self.sessions)
        self.repo = self.make_repo("proj")
        self.pids = [os.getpid(), os.getppid()]

    def session(self, session_id, cwd, name):
        pid = self.pids.pop(0)
        with open(os.path.join(self.sessions, "%d.json" % pid), "w", encoding="utf-8", newline="\n") as fh:
            json.dump({"pid": pid, "sessionId": session_id, "cwd": cwd, "name": name}, fh)

    def hook(self, payload, marker=None, extra_env=None, timeout=60):
        env = dict(os.environ)
        if marker is not None:
            env["ORCH_PROJECT_AGENT"] = marker
        env.update(extra_env or {})
        return subprocess.run([sys.executable, LAUNCHER, "hook", "git-guard"], input=json.dumps(payload),
                              capture_output=True, encoding="utf-8", errors="replace", env=env, cwd=self.tmp,
                              timeout=timeout)

    def asked(self, res):
        self.assertEqual((res.returncode, res.stderr), (0, ""))
        return reason(json.loads(res.stdout))


class Override(HookBase):
    def test_what_counts(self):
        for cmd in ("orch project-agents check override ck-0123456789ab", "orch project-agents check override ck-x --caller y",
                    "orch 'project-agents' \"check\" over'ride' ck-x", "orch project-agents \\\ncheck override ck-x",
                    "ORCH PROJECT-AGENTS CHECK OVERRIDE", "bash -c 'orch project-agents check override ck-x'",
                    "x=1 orch project-agents check\noverride ck-x"):
            self.assertTrue(pa_gate.is_override(cmd), cmd)

    def test_what_does_not(self):
        for cmd in ("rg override", "orch project-agents check list", "orch project-agents check reply ck-x ok",
                    "orch project-agents poll", "orch merge x --clash-check ck-x", "git check-ignore overrides",
                    "orch check override", "orch project-agents override", ""):
            self.assertFalse(pa_gate.is_override(cmd), cmd)

    def test_an_override_asks_in_every_session_whatever_the_setting(self):
        cmd = "orch project-agents check override ck-0123456789ab --caller " + ME
        for setting in ("off", "offer", "auto"):
            self.ok("setting", "set", "project_agents", setting)
            for marker in (None, aid(1)):
                self.assertEqual(self.asked(self.hook(bash(cmd), marker=marker)), OVERRIDE, (setting, marker))

    def test_an_override_asks_without_a_terminal_and_for_a_subagent(self):
        cmd = "orch project-agents check override ck-0123456789ab"
        res = self.hook(bash(cmd, agent_id="x"), extra_env={"LUNETERM_BIN": "", "LUNETERM_INSTANCE": ""})
        self.assertEqual(self.asked(res), OVERRIDE)

    def test_a_command_that_is_neither_gets_no_answer(self):
        for cmd in ("ls", "orch project-agents check list --json", "rg override"):
            res = self.hook(bash(cmd))
            self.assertEqual((res.returncode, res.stdout, res.stderr), (0, "", ""), cmd)

    def test_an_override_and_a_push_in_one_command_is_one_ask_with_both_reasons(self):
        cmd = "git push origin main && orch project-agents check override ck-0123456789ab"
        res = self.hook(bash(cmd, cwd=self.repo), marker=aid(1))
        text = self.asked(res)
        self.assertEqual(text.count(OVERRIDE), 1)
        self.assertIn(PLAIN, text)
        self.assertEqual(len(res.stdout.strip().splitlines()), 1)
        self.assertEqual(self.asked(self.hook(bash(cmd, cwd=self.repo))), OVERRIDE)    # unmanaged: the override only

    def test_in_process_answer(self):
        cmd = "orch project-agents check override ck-0123456789ab"
        self.assertEqual(reason(pa_gate.bash_answer(bash(cmd), {})), OVERRIDE)
        self.assertIsNone(pa_gate.bash_answer(bash("ls"), {}))
        self.assertIsNone(pa_gate.bash_answer(None, {}))
        self.assertEqual(reason(pa_gate.bash_answer(None, {"ORCH_PROJECT_AGENT": ""})), PLAIN)


class PushFacts(HookBase):
    def push(self, env=None, **fields):
        env = dict(os.environ, ORCH_PROJECT_AGENT=aid(1)) if env is None else env
        return pa_gate.push_answer(bash("git push origin main", cwd=self.repo, **fields), env)

    def test_off_is_todays_text_and_runs_nothing(self):
        self.ok("setting", "set", "project_agents", "off")
        with mock.patch.object(clash, "facts") as facts, mock.patch.object(clash, "hook_line") as line, \
                mock.patch("subprocess.run") as run:
            answer = self.push()
        self.assertEqual(answer, gitguard.PUSH_ASK)
        self.assertEqual(reason(answer), PLAIN)
        for fake in (facts, line, run):
            fake.assert_not_called()

    def test_no_terminal_is_off_too(self):
        env = dict(os.environ, ORCH_PROJECT_AGENT=aid(1))
        del env["LUNETERM_BIN"]
        with mock.patch.object(clash, "hook_line") as line, mock.patch("subprocess.run") as run:
            self.assertEqual(self.push(env), gitguard.PUSH_ASK)
        line.assert_not_called()
        run.assert_not_called()

    def test_on_names_the_other_session_in_the_checkout(self):
        self.session(PEER, self.repo, "peer\x1b[31m\u202ename")
        text = reason(self.push(session_id=ME))
        self.assertTrue(text.startswith(PLAIN + " Clash facts: "), text)
        self.assertIn("peer[31mname", text)    # cleaned: no escape, no bidi control
        for c in text:
            self.assertGreaterEqual(ord(c), 32, text)
            self.assertNotEqual(c, "\u202e")
        self.assertLessEqual(len(text) - len(PLAIN), 500)

    def test_the_pusher_itself_is_left_out(self):
        self.session(ME, self.repo, "me")
        text = reason(self.push(session_id=ME))
        self.assertIn("no other live session or orch task found for main", text)
        self.assertNotIn("me", text.split("Clash facts: ")[1].replace("found for main", ""))

    def test_a_task_on_the_branch_is_named(self):
        d = os.path.join(self.root, "proj", "slug")
        os.makedirs(d)
        with open(os.path.join(d, "status.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("# Status: slug\n\n- repo: %s\n- worktree: %s\n- task_state: in_progress\n- driver_session: %s\n"
                     % (self.repo, self.repo, PEER))
        self.assertIn("orch task(s): proj/slug", reason(self.push(session_id=ME)))

    def test_facts_that_raise_give_unknown_and_the_ask_stands(self):
        with mock.patch.object(clash, "facts", side_effect=RuntimeError("boom")):
            text = reason(self.push())
        self.assertTrue(text.startswith(PLAIN + " Clash facts unknown: "), text)
        with mock.patch.object(clash, "hook_line", side_effect=RuntimeError("boom")):
            text = reason(self.push())
        self.assertEqual(text, PLAIN + " Clash facts unknown: RuntimeError")

    def test_a_cwd_with_no_branch_is_unknown(self):
        self.git(self.repo, "checkout", "-q", "--detach")
        text = reason(self.push())
        self.assertEqual(text, PLAIN + " Clash facts unknown: no branch is checked out here")

    def test_a_cwd_outside_git_is_unknown(self):
        outside = os.path.join(self.tmp, "plain")
        os.makedirs(outside)
        answer = pa_gate.push_answer(bash("git push", cwd=outside), dict(os.environ, ORCH_PROJECT_AGENT=aid(1)))
        self.assertTrue(reason(answer).startswith(PLAIN + " Clash facts unknown: "))

    def test_a_cwd_that_is_not_a_directory_falls_back_to_the_hooks_own(self):
        self.session(ME, self.repo, "me")
        here = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, here)
        answer = pa_gate.push_answer(bash("git push", cwd=os.path.join(self.tmp, "nowhere")),
                                     dict(os.environ, ORCH_PROJECT_AGENT=aid(1)))
        self.assertTrue(reason(answer).startswith(PLAIN + " Clash facts: "), reason(answer))

    def test_the_facts_are_capped(self):
        names = ["n%s%s" % (i, "x" * 70) for i in range(40)]
        entries = [{"kind": "session", "id": uid(3000 + i), "name": name, "why": "w", "ask": None}
                   for i, name in enumerate(names)]
        got = {"v": 1, "affected": entries, "unknown": []}
        with mock.patch.object(clash, "facts", return_value=got):
            text = reason(self.push())
        self.assertEqual(len(text) - len(PLAIN), 500)

    def test_a_non_managed_push_gets_no_answer(self):
        self.assertIsNone(self.push(env=dict(os.environ)))
        self.assertIsNone(pa_gate.bash_answer(bash("git push", cwd=self.repo), dict(os.environ)))

    def test_a_managed_push_through_the_hook_process(self):
        self.session(PEER, self.repo, "peer")
        text = self.asked(self.hook(bash("git push origin main", cwd=self.repo), marker=aid(1)))
        self.assertTrue(text.startswith(PLAIN + " Clash facts: "), text)
        self.assertIn("peer", text)

    def test_off_through_the_hook_process_is_byte_for_byte_today(self):
        self.ok("setting", "set", "project_agents", "off")
        res = self.hook(bash("git push origin main", cwd=self.repo), marker=aid(1))
        self.assertEqual(json.loads(res.stdout), gitguard.PUSH_ASK)

    def test_an_ordinary_call_imports_no_clash(self):
        code = ("import runpy, sys\n"
                "sys.argv = [sys.argv[1], 'hook', 'git-guard']\n"
                "try:\n    runpy.run_path(sys.argv[0], run_name='__main__')\n"
                "except SystemExit:\n    pass\n"
                "print('orchlib.clash' in sys.modules)\n")
        for cmd in ("ls", "git status", "orch project-agents check override ck-0123456789ab"):
            res = subprocess.run([sys.executable, "-c", code, LAUNCHER], input=json.dumps(bash(cmd)),
                                 capture_output=True, encoding="utf-8", env=dict(os.environ, ORCH_PROJECT_AGENT=aid(1)))
            self.assertEqual(res.stdout.strip().splitlines()[-1], "False", (cmd, res.stdout, res.stderr))
        res = subprocess.run([sys.executable, "-c", code, LAUNCHER], input=json.dumps(bash("git push", cwd=self.repo)),
                             capture_output=True, encoding="utf-8", env=dict(os.environ, ORCH_PROJECT_AGENT=aid(1)))
        self.assertEqual(res.stdout.strip().splitlines()[-1], "True", (res.stdout, res.stderr))


@unittest.skipIf(os.name == "nt", "the fake git is a shell script")
class Deadline(HookBase):
    """P4: the deadline is passed to every child as its timeout, so a hung git is killed, not left behind."""

    def fake_git(self):
        folder = os.path.join(self.tmp, "fakegit")
        os.makedirs(folder)
        self.pidfile = os.path.join(self.tmp, "fakegit.pid")
        path = os.path.join(folder, "git")
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("#!/bin/sh\necho $$ > '%s'\nexec sleep 30\n" % self.pidfile)
        os.chmod(path, 0o755)
        return folder

    def test_a_hung_git_is_killed_and_the_ask_is_given_in_time(self):
        folder = self.fake_git()
        for _ in range(2):
            if os.path.exists(self.pidfile):
                os.unlink(self.pidfile)
            start = time.monotonic()
            res = self.hook(bash("git push origin main", cwd=self.repo), marker=aid(1),
                            extra_env={"PATH": folder + os.pathsep + os.environ["PATH"]}, timeout=30)
            took = time.monotonic() - start
            text = self.asked(res)
            self.assertIn(" Clash facts unknown", text)
            self.assertLess(took, 6, "the hook took %.1f s" % took)
            with open(self.pidfile, encoding="utf-8") as fh:
                pid = int(fh.read().strip())
            with self.assertRaises(OSError):    # nothing outlives the hook
                os.kill(pid, 0)

    def test_facts_stop_gathering_at_the_deadline(self):
        calls = []
        real = merge._exec
        with mock.patch.object(merge, "_exec", side_effect=lambda argv, timeout: calls.append(argv) or real(argv, timeout)):
            got = clash.facts(self.repo, "push", {"branch": "main"}, None, deadline=time.monotonic() - 1)
        self.assertEqual(calls, [])
        self.assertIn({"kind": "git", "id": "", "why": "time limit"}, got["unknown"])

    def test_each_git_call_gets_what_is_left_as_its_timeout(self):
        seen = []
        real = merge._exec
        with mock.patch.object(merge, "_exec", side_effect=lambda argv, timeout: seen.append(timeout) or real(argv, timeout)):
            clash.facts(self.repo, "push", {"branch": "main"}, None, deadline=time.monotonic() + 3)
        self.assertTrue(seen)
        for timeout in seen:
            self.assertLessEqual(timeout, 3)
        self.assertEqual(seen, sorted(seen, reverse=True))

    def test_the_ps_run_gets_the_time_left(self):
        seen = []
        started = [{"pid": os.getpid(), "sessionId": ME, "cwd": self.repo, "startedAt": 1767225600000}]
        with open(os.path.join(self.sessions, "a.json"), "w", encoding="utf-8", newline="\n") as fh:
            json.dump(started[0], fh)
        def fake(pids, timeout=5):
            seen.append(timeout)
            return None
        with mock.patch.object(usage, "proc_facts", fake):
            sessionfacts.read()
            sessionfacts.read(timeout=1.5)
        self.assertEqual(seen, [5, 1.5])

    def test_the_default_ps_call_is_unchanged(self):
        with open(os.path.join(self.sessions, "a.json"), "w", encoding="utf-8", newline="\n") as fh:
            json.dump({"pid": os.getpid(), "sessionId": ME, "cwd": self.repo, "startedAt": 1767225600000}, fh)
        calls = []
        with mock.patch.object(usage, "proc_facts", lambda asked: calls.append(asked) or {}):    # a one-argument mock
            sessionfacts.read()
        self.assertEqual(calls, [[os.getpid()]])
        with mock.patch("subprocess.run", side_effect=subprocess.TimeoutExpired("ps", 1)):
            self.assertIsNone(usage.proc_starts([os.getpid()], timeout=1))


if __name__ == "__main__":
    unittest.main()
