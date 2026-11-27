"""The terminal driver (Luneterm control protocol 1) against the fake `luneterm`: when it is unavailable, the calls it
makes, every answer it refuses, the timeout, and the name rules."""
import json
import os
import subprocess
import time
import unittest
from unittest import mock

import pa_testbase as base

from orchlib import terminal
from orchlib.paths import OrchError

PROG = base.DRIVE + "/bin/true"    # an absolute path no call ever runs


def user_tab(n, **fields):
    tab = {"id": n, "origin": "user", "group": None, "title": "zsh", "cwd": "/tmp/x", "active": n == 1, "pid": 100 + n,
           "input_idle_ms": 5}
    tab.update(fields)
    return tab


class TerminalBase(base.PABase):
    def setUp(self):
        super().setUp()
        self.need_fake()
        self.state_file = os.path.join(self.tmp, "luneterm-state.json")
        self.log_file = os.path.join(self.tmp, "luneterm-log.jsonl")
        os.environ.update({"FAKE_LUNETERM_STATE": self.state_file, "FAKE_LUNETERM_LOG": self.log_file})
        self.write_state([user_tab(1)])
        self.term = terminal.driver(os.environ)

    def write_state(self, tabs):
        with open(self.state_file, "w", encoding="utf-8", newline="\n") as fh:
            json.dump({"instance": base.INSTANCE, "next_id": 2, "tabs": tabs}, fh)

    def state(self):
        with open(self.state_file, encoding="utf-8") as fh:
            return json.load(fh)["tabs"]

    def calls(self):
        if not os.path.exists(self.log_file):
            return []
        with open(self.log_file, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh]

    def fails(self, kind, fn, *args):
        with self.assertRaises(terminal.TerminalError) as ctx:
            fn(*args)
        self.assertEqual(ctx.exception.kind, kind, str(ctx.exception))
        self.assertEqual(ctx.exception.code, 2)
        return ctx.exception

    def new_tab(self, argv=(PROG,), group="orch: main", title="repo: general"):
        return self.term.tab_new(self.tmp, group, title, list(argv))


class Available(TerminalBase):
    def unavailable(self, **env):
        values = dict(os.environ)
        for key, value in env.items():
            if value is None:
                values.pop(key, None)
            else:
                values[key] = value
        got = terminal.driver(values)
        self.assertIsInstance(got, terminal.Unavailable, env)
        self.assertFalse(got.available)
        return got.reason

    def test_the_driver(self):
        self.assertIsInstance(self.term, terminal.Luneterm)
        self.assertEqual((self.term.available, self.term.kind, self.term.path, self.term.instance),
                         (True, "luneterm", self.luneterm, base.INSTANCE))

    def test_unavailable_for_a_missing_variable_or_a_bad_instance(self):
        self.assertIn("LUNETERM_BIN is not set", self.unavailable(LUNETERM_BIN=None))
        self.unavailable(LUNETERM_BIN="")
        self.assertIn("LUNETERM_INSTANCE is not set", self.unavailable(LUNETERM_INSTANCE=None))
        self.unavailable(LUNETERM_INSTANCE="")
        for bad in ("short12", "a" * 65, "has space 1", "instance.0001", base.INSTANCE + "\n"):
            self.assertIn("not an instance token", self.unavailable(LUNETERM_INSTANCE=bad))
        for good in ("a" * 8, "a" * 64, "A-_09azZ"):
            self.assertTrue(terminal.driver(dict(os.environ, LUNETERM_INSTANCE=good)).available, good)

    def test_a_relative_path_is_not_searched_for(self):
        folder = os.path.dirname(self.luneterm)
        with mock.patch.dict(os.environ, {"PATH": folder + os.pathsep + os.environ["PATH"]}):
            self.assertIn("absolute", self.unavailable(LUNETERM_BIN="luneterm"))
        old = os.getcwd()
        self.addCleanup(os.chdir, old)
        os.chdir(self.tmp)
        self.assertIn("absolute", self.unavailable(LUNETERM_BIN=os.path.join("bin", "luneterm")))

    def test_unavailable_for_a_path_that_is_no_executable_file(self):
        self.assertIn("names no file", self.unavailable(LUNETERM_BIN=os.path.join(self.tmp, "missing")))
        self.assertIn("not an executable file", self.unavailable(LUNETERM_BIN=self.tmp))
        plain = os.path.join(self.tmp, "plain")
        with open(plain, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("#!/bin/sh\n")
        os.chmod(plain, 0o644)
        if os.name == "nt":    # no execute bit: an existing file passes the driver's check, and cannot be run
            self.fails("not-run", terminal.driver(dict(os.environ, LUNETERM_BIN=plain)).status)
        else:
            self.assertIn("not an executable file", self.unavailable(LUNETERM_BIN=plain))

    def test_a_program_that_cannot_be_run_is_a_failure(self):
        junk = os.path.join(self.tmp, "junk")
        with open(junk, "wb") as fh:
            fh.write(b"\x00\x01 not a program")
        os.chmod(junk, 0o755)
        self.fails("not-run", terminal.driver(dict(os.environ, LUNETERM_BIN=junk)).status)


class Calls(TerminalBase):
    def test_status(self):
        self.assertEqual(self.term.status(), {"protocol": 1, "version": "0.0-fake", "instance": base.INSTANCE,
                                              "control": "on"})
        os.environ["FAKE_LUNETERM_CONTROL"] = "off"
        self.assertEqual(self.term.status()["control"], "off")
        self.fails("control-off", self.term.tab_list)
        self.fails("control-off", self.new_tab)
        for fn in (self.term.tab_close, self.term.tab_focus, self.term.tab_ungroup):
            self.fails("control-off", fn, 1)
        self.fails("control-off", self.term.tab_group, 1, "g")

    def test_the_calls_and_their_argument_lists(self):
        program = [base.DRIVE + "/usr/bin/env", "ORCH_PROJECT_AGENT=pa-1", "/bin/true", "--any-origin", "two words",
                   "$(x)", "--"]
        tab_id = self.term.tab_new(self.tmp, "orch: main", "repo: general", program)
        self.assertEqual(tab_id, 2)
        tabs = self.term.tab_list()
        self.assertEqual(tabs[1], terminal.Tab(2, True, "control", "orch: main", "repo: general", self.tmp, False,
                                               40002, None))
        self.assertEqual(self.term.tab_focus(2), 2)
        self.assertEqual(self.term.tab_group(1, "mine  twice"), 1)
        self.assertEqual(self.term.tab_ungroup(1), 1)
        self.assertEqual(self.term.tab_close(2), 2)
        self.assertEqual(self.calls(), [
            ["ctl", "tab", "new", "--cwd", self.tmp, "--group", "orch: main", "--title", "repo: general", "--"]
            + program,
            ["ctl", "tab", "list"], ["ctl", "tab", "focus", "2"], ["ctl", "tab", "group", "1", "mine  twice"],
            ["ctl", "tab", "ungroup", "1"], ["ctl", "tab", "close", "2"]])
        self.assertEqual([t["id"] for t in self.state()], [1])

    def test_group_and_title_are_optional(self):
        self.term.tab_new(self.tmp, None, None, [PROG])
        self.assertEqual(self.calls(), [["ctl", "tab", "new", "--cwd", self.tmp, "--", PROG]])

    def test_a_user_tab_closes_only_with_any_origin(self):
        self.new_tab()
        for value in (False, None, 1, "yes"):    # only True asks for it
            self.fails("refused", self.term.tab_close, 1, value)
        self.assertEqual(self.term.tab_close(1, any_origin=True), 1)
        self.assertEqual(self.calls()[-1], ["ctl", "tab", "close", "1", "--any-origin"])
        self.assertNotIn("--any-origin", self.calls()[-2])
        self.assertEqual([t["id"] for t in self.state()], [2])

    def test_the_callers_instance_reaches_the_cli(self):
        other = terminal.Luneterm(self.luneterm, "another-instance-0002")
        self.fails("no-instance", other.status)

    def test_a_missing_tab_and_a_bad_directory(self):
        self.fails("no-tab", self.term.tab_focus, 9)
        self.fails("usage", self.term.tab_new, "relative", None, None, [PROG])
        self.fails("usage", self.term.tab_new, os.path.join(self.tmp, "gone"), None, None, [PROG])

    def test_the_exit_codes_and_the_reason_line(self):
        names = {1: "failed", 2: "usage", 3: "control-off", 4: "no-instance", 5: "no-tab", 6: "refused", 7: "exit",
                 127: "exit"}
        for code, kind in names.items():
            os.environ["FAKE_LUNETERM_BAD"] = "exit:%d" % code
            error = self.fails(kind, self.term.status)
            self.assertEqual(error.reason, ("luneterm: made[31m to fail " + "x" * 400)[:300])
            self.assertNotIn("\n", str(error))

    def test_refused_before_the_call(self):
        batches = [base.DRIVE + name for name in ("/x/claude.cmd", "/x/claude.CMD", "/x/run.bat. ")]
        invalid = [[], [PROG] + ["a"] * 256, [PROG, "a" * (64 * 1024 - len(PROG) + 1)], ["true"], ["bin/true"],
                   ["C.cmd"]] + [[name] for name in batches] + [[PROG, "a\0b"], [PROG, 5], [PROG, "\udcff"]]
        for argv in invalid:
            self.fails("invalid", self.term.tab_new, self.tmp, None, None, argv)
        self.fails("invalid", self.term.tab_new, "/tmp/\0", None, None, [PROG])
        for bad in (True, -1, "1", 1.0, None, 2 ** 64):
            for fn in (self.term.tab_close, self.term.tab_focus, self.term.tab_ungroup):
                self.fails("invalid", fn, bad)
            self.fails("invalid", self.term.tab_group, bad, "g")
        self.assertEqual(self.calls(), [])

    def test_the_limits_themselves_pass(self):
        self.new_tab([PROG] + ["a"] * 255)
        longest = [PROG, "a" * (64 * 1024 - len(PROG))]
        if os.name == "nt":    # a command line there ends at 32767 characters: the driver lets it by, the call fails
            self.fails("not-run", self.new_tab, longest)
        else:
            self.new_tab(longest)
        self.assertEqual(len(self.calls()), 1 if os.name == "nt" else 2)


class Answers(TerminalBase):
    def every_call(self):
        return {"status": (self.term.status, ()), "list": (self.term.tab_list, ()), "new": (self.new_tab, ()),
                "close": (self.term.tab_close, (2,)), "focus": (self.term.tab_focus, (1,)),
                "group": (self.term.tab_group, (1, "g")), "ungroup": (self.term.tab_ungroup, (1,))}

    def spoiled(self, how, names):
        for name in names:
            os.environ.pop("FAKE_LUNETERM_BAD", None)
            self.write_state([user_tab(1), user_tab(2, origin="control")])
            fn, args = self.every_call()[name]
            os.environ["FAKE_LUNETERM_BAD"] = how
            with self.subTest(how=how, call=name):
                self.fails("bad-output", fn, *args)

    def test_each_call_works_unspoiled(self):
        for name, (fn, args) in self.every_call().items():
            self.write_state([user_tab(1), user_tab(2, origin="control")])
            with self.subTest(call=name):
                fn(*args)

    def test_output_that_is_not_one_json_object(self):
        for how in ("duplicate", "two", "array", "text", "empty", "non-utf8", "huge"):
            self.spoiled(how, self.every_call())

    def test_an_id_that_is_a_bool(self):
        self.spoiled("bool-id", ("new", "close", "focus", "group", "ungroup"))
        self.write_state([user_tab(1)])
        os.environ["FAKE_LUNETERM_BAD"] = "bool-id"
        self.assertEqual(self.term.tab_list(), [terminal._unknown(None)])

    def test_an_id_other_than_the_one_asked_for(self):
        self.spoiled("other-id", ("close", "focus", "group", "ungroup"))

    def test_another_instance(self):
        self.spoiled("instance", ("status", "list"))

    def test_status_and_list_without_their_keys(self):
        for answer in ({}, {"instance": base.INSTANCE}, {"instance": base.INSTANCE, "protocol": True,
                       "control": "on", "tabs": {}}, {"instance": base.INSTANCE, "protocol": 1, "control": "maybe"}):
            with mock.patch.object(terminal.Luneterm, "_call", return_value=answer):
                self.fails("bad-output", self.term.status)
                self.fails("bad-output", self.term.tab_list)

    def test_unknown_keys_are_ignored(self):
        answer = {"instance": base.INSTANCE, "protocol": 1, "version": 9, "control": "on", "new": [1],
                  "tabs": [user_tab(1, colour="red")]}
        with mock.patch.object(terminal.Luneterm, "_call", return_value=answer):
            self.assertEqual(self.term.status()["version"], "")
            self.assertNotIn("new", self.term.status())
            self.assertTrue(self.term.tab_list()[0].known)

    def test_a_tab_with_a_bad_shape_is_unknown_and_kept(self):
        missing = user_tab(7)
        del missing["active"]
        bad = [user_tab(2, origin="orch"), user_tab(3, group=4), user_tab(4, title=None), user_tab(5, cwd=1),
               user_tab(6, active=1), missing, user_tab(8, pid="1"), user_tab(9, input_idle_ms=True)]
        self.write_state([user_tab(1)] + bad + ["tab", user_tab(10, id="10"), user_tab(11, id=-1), user_tab(12), user_tab(12)])
        tabs = self.term.tab_list()
        self.assertEqual(len(tabs), 14)
        self.assertEqual([t.id for t in tabs], [1, 2, 3, 4, 5, 6, 7, 8, 9, None, None, None, 12, 12])
        self.assertEqual([t.known for t in tabs], [True] + [False] * 13)
        self.assertTrue(all(t.origin is None for t in tabs[1:]))


class Timeout(TerminalBase):
    def test_a_call_that_gets_no_answer_returns_after_the_timeout(self):
        os.environ["FAKE_LUNETERM_DELAY"] = "6"
        start = time.monotonic()
        self.fails("timeout", self.term.status)
        took = time.monotonic() - start
        self.assertTrue(4.9 <= took < 6.0, took)


class Fake(TerminalBase):
    """What later tests rely on the fake for."""

    def run_fake(self, *words):
        argv = base.fake_argv(self.luneterm) + ["ctl"] + list(words)
        return subprocess.run(argv, capture_output=True, timeout=10).returncode

    def test_usage_errors(self):
        new = ("tab", "new", "--cwd", self.tmp)
        for words in (new + ("--cwd", self.tmp), new + ("--group", "a", "--group", "b"), new + ("--focus", "--focus"),
                      new + ("--bad",), ("tab", "new", "--cwd", "rel"), ("tab", "new"),
                      ("tab", "new", "--cwd", self.luneterm), new + ("--title", "a" * 129), new + ("--group", " a"),
                      new + ("--",), ("tab", "close", "1", "--any-origin", "--any-origin"),
                      ("tab", "close", "1", "--force"), ("tab", "close", "01"), ("tab", "type", "1", "x")):
            self.assertEqual(self.run_fake(*words), 2, words)
        self.assertEqual([t["id"] for t in self.state()], [1])

    def test_a_new_tab_joins_its_group_in_the_background_and_ids_are_not_reused(self):
        self.write_state([user_tab(1, group="g"), user_tab(2)])
        first = self.new_tab(group="g")
        self.assertEqual([(t["id"], t["active"]) for t in self.state()], [(1, True), (first, False), (2, False)])
        self.term.tab_close(first)
        self.assertGreater(self.new_tab(group="g"), first)

    def test_an_app_without_a_tab_has_quit(self):
        self.term.tab_close(1, any_origin=True)
        self.fails("no-instance", self.term.status)


class Names(unittest.TestCase):
    def test_cleaned(self):
        self.assertEqual((terminal.GROUP_CAP, terminal.TITLE_CAP), (64, 128))
        bidi = "".join(map(chr, [0x061C, 0x200E, 0x200F] + list(range(0x202A, 0x202F)) + list(range(0x2066, 0x206A))))
        self.assertEqual(terminal.clean_name("a" + bidi + "b", 64), "a b")
        self.assertEqual(terminal.clean_name("  orch:\n\tmain\r\n repo\x00 \x1b[1m\x9b ", 64), "orch: main repo [1m")
        self.assertEqual(terminal.clean_name("a b c\xa0　d\udcffe", 64), "a b c d e")
        self.assertEqual(terminal.clean_name("é\U0001F600 x", 64), "é\U0001F600 x")

    def test_cut_to_the_cap_without_a_trailing_space(self):
        long = "n" * 200
        self.assertEqual(terminal.clean_name(long, 64), "n" * 64)
        self.assertEqual(terminal.clean_name(long, 128), "n" * 128)
        self.assertEqual(terminal.clean_name("a" * 63 + " b", 64), "a" * 63)
        self.assertEqual(terminal.clean_name("\U0001F600" * 70, 64), "\U0001F600" * 64)

    def test_nothing_left(self):
        for empty in ("", "   ", "\n\t\x00\x1b", "‮⁦ "):
            with self.assertRaises(OrchError) as ctx:
                terminal.clean_name(empty, 64)
            self.assertEqual(ctx.exception.code, 2, repr(empty))


if __name__ == "__main__":
    unittest.main()
