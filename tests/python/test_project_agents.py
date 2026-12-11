"""orch project-agents open, close, focus, forget, report and take-task (roadmap C2), against temp repos, the fake
`luneterm` and a fake `claude`; never the real terminal, session registry or store."""
import json
import os
import sys
import unittest
from unittest import mock

import pa_testbase as base
from pa_testbase import INSTANCE, PABase, aid, owner, record, uid

from orchlib import pa_gate, paths, sessionfacts, terminal
from orchlib import pa_store as store
from orchlib import project_agents as pa

MAIN = uid(1)
OTHER_MAIN = uid(2)


class Env(PABase):
    def setUp(self):
        PABase.setUp(self)
        self.need_fake()
        self.state = os.path.join(self.tmp, "lt-state.json")
        self.log = os.path.join(self.tmp, "lt-log.jsonl")
        self.put_tabs([{"id": 1, "origin": "user", "group": None, "title": "main", "cwd": self.tmp, "active": True,
                        "pid": 1, "input_idle_ms": None}])
        fakebin = os.path.join(self.tmp, "fakebin")
        os.makedirs(fakebin)
        self.claude = os.path.join(fakebin, "claude.exe" if os.name == "nt" else "claude")    # D2'; never run
        with open(self.claude, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("#!/bin/sh\nexit 0\n")
        os.chmod(self.claude, 0o755)
        os.environ.update({"FAKE_LUNETERM_STATE": self.state, "FAKE_LUNETERM_LOG": self.log,
                           "PATH": fakebin + os.pathsep + os.environ.get("PATH", "")})
        self.main = self.make_repo("main")
        self.proj = self.make_repo("proj")
        self.lib = self.make_repo("lib")
        here = os.getcwd()
        os.chdir(self.main)
        self.addCleanup(os.chdir, here)

    # -- helpers ---------------------------------------------------------------------------------------------

    def put_tabs(self, tabs, next_id=2):
        with open(self.state, "w", encoding="utf-8", newline="\n") as fh:
            json.dump({"instance": INSTANCE, "next_id": next_id, "tabs": tabs}, fh)

    def tabs(self):
        with open(self.state, encoding="utf-8") as fh:
            return json.load(fh)["tabs"]

    def calls(self, *head):
        if not os.path.exists(self.log):
            return []
        with open(self.log, encoding="utf-8") as fh:
            lines = [json.loads(line) for line in fh if line.strip()]
        return [c for c in lines if c[:len(head)] == list(head)]

    def pa(self, *argv, **kw):
        return self.run_orch("project-agents", *argv, **kw)

    def known(self, session_id, mode="default"):
        """Write the session's mode first when it has none: an unknown session sends nothing (D24)."""
        if store.session_class(session_id) is None:
            pa_gate.note_mode({"session_id": session_id, "permission_mode": mode})
        return session_id

    def open(self, repo, *args, caller=MAIN, code=0, known=True):
        if known and ("--for" in args or "--for-file" in args):
            self.known(caller)
        rc, out, err = self.pa("open", repo, "--caller", caller, *args)
        self.assertEqual(rc, code, "open %s: %s%s" % (repo, out, err))
        return json.loads(out) if rc in (0, 4) and out.strip() else err

    def records(self):
        return store.load_records()[0]

    def rec(self, agent_id):
        return store.load_record(agent_id)

    def stop_check(self, agent_id):
        """The --check arguments of `close --force` (D10): a clear check, nobody being affected in these scenes."""
        return self.check_args("stop", "--agent", agent_id, self.rec(agent_id)["repo_root"])

    def forget_check(self, agent_id):
        return self.check_args("forget", "--agent", agent_id, self.rec(agent_id)["repo_root"])

    def branches(self, repo):
        return self.git(repo, "branch", "--list", "pa/*", "--format=%(refname:short)").split()

    def chain(self):
        """main -> A (proj) -> B (lib)."""
        a = self.open(self.proj)["id"]
        b = self.open(self.lib, caller=self.rec(a)["session_id"])["id"]
        return a, b

    def report(self, agent_id, *args):
        if "question" in args:
            self.known(self.rec(agent_id)["session_id"])    # else its owners are not told (D24)
        self.ok("project-agents", "report", "--session", self.rec(agent_id)["session_id"], *args)


class TestOpen(Env):
    def test_chain_root_and_group(self):
        a, b = self.chain()
        ra, rb = self.rec(a), self.rec(b)
        self.assertEqual(ra["root"], {"session_id": MAIN, "repo_root": self.main})
        self.assertEqual(rb["root"], {"session_id": MAIN, "repo_root": self.main})
        self.assertEqual(rb["owners"], [owner(ra["session_id"], agent_id=a, repo_root=self.proj,
                                              since=rb["owners"][0]["since"])])
        self.assertEqual((rb["origin"], rb["terminal"]["by_orch"], rb["state"]), ("opened", True, "starting"))
        news = self.calls("ctl", "tab", "new")
        self.assertEqual(len(news), 2)
        words = news[1]
        self.assertEqual(words[words.index("--group") + 1], "orch: main")
        self.assertEqual(words[words.index("--title") + 1], "lib: general")
        self.assertEqual(words[words.index("--cwd") + 1], os.path.join(self.lib, ".claude", "worktrees", "pa-general"))
        self.assertEqual(rb["terminal"]["tab_id"], max(t["id"] for t in self.tabs()))
        self.assertEqual(rb["worktree"], {"path": rb["cwd"], "branch": "pa/general", "base": "main"})

    def test_question_report_notifies_root_and_messages_owner(self):
        a, b = self.chain()
        self.report(b, "--state", "question", "--question", "ask", "--text", "which\x1b[2J branch?")
        rb = self.rec(b)
        self.assertEqual(rb["state"], "question")
        self.assertEqual(rb["question"]["text"], "which[2J branch?")
        notes = store.read_notices(MAIN)
        self.assertEqual([(n["kind"], n["agent"]) for n in notes], [("question", b)])
        folder = store.inbox_dir(self.rec(a)["session_id"])
        with open(os.path.join(folder, "1.json"), encoding="utf-8") as fh:
            msg = json.load(fh)
        self.assertEqual((msg["kind"], msg["text"]), ("message", "lib: general is asking (ask): which[2J branch?"))
        self.assertEqual(msg["from"]["agent_id"], b)
        self.report(b, "--state", "idle")
        self.assertIsNone(self.rec(b)["question"])

    def test_close_waits_for_busy_descendant(self):
        a, b = self.chain()
        self.report(b, "--state", "working")
        self.report(a, "--state", "idle")
        tab_a = self.rec(a)["terminal"]["tab_id"]
        err = self.refuse(2, "project-agents", "close", a)
        self.assertIn(b, err)
        self.env["LUNETERM_TAB_ID"] = str(tab_a)
        self.refuse(2, "project-agents", "close", a, "--self")
        self.assertEqual(self.rec(a)["state"], "idle")
        self.report(b, "--state", "idle")
        self.ok("project-agents", "close", a, "--self")
        ra = self.rec(a)
        self.assertEqual((ra["state"], ra["closed_reason"]), ("closed", "self"))
        self.assertNotIn(tab_a, [t["id"] for t in self.tabs()])
        self.assertEqual([n["kind"] for n in store.read_notices(MAIN)], ["closed-idle"])
        rb = self.rec(b)    # descendants and their owner entries are untouched
        self.assertEqual((rb["state"], rb["owners"][0]["agent_id"]), ("idle", a))

    def test_close_waits_for_a_held_descendant(self):
        """D21: an idle child with background work in flight keeps its opener from closing, as a working one does."""
        a, b = self.chain()
        self.report(b, "--state", "idle", "--background", "on")
        self.report(a, "--state", "idle")
        self.env["LUNETERM_TAB_ID"] = str(self.rec(a)["terminal"]["tab_id"])
        self.assertIn("has busy agents below it: %s" % b, self.refuse(2, "project-agents", "close", a))
        self.assertIn("has busy agents below it: %s" % b, self.refuse(2, "project-agents", "close", a, "--self"))
        self.assertEqual(self.rec(a)["state"], "idle")
        self.ok("project-agents", "close", b, *self.stop_check(b))    # its own plain close needs no stop check
        self.assertEqual(self.rec(b)["state"], "closed")

    def test_close_over_a_held_descendant_by_force_and_after_it_is_off(self):
        a, b = self.chain()
        self.report(b, "--state", "idle", "--background", "on")
        self.report(a, "--state", "idle")
        self.ok("project-agents", "close", a, "--force", *self.stop_check(a))
        self.assertEqual(self.rec(a)["closed_reason"], "force")
        c, d = self.chain()
        self.report(d, "--state", "idle", "--background", "on")
        self.report(d, "--background", "off")
        self.ok("project-agents", "close", c, *self.stop_check(c))
        self.assertEqual(self.rec(c)["closed_reason"], "user")

    def test_plain_close_passes_once_descendant_is_idle(self):
        a, b = self.chain()
        self.report(b, "--state", "question", "--question", "permission", "--text", "x")
        self.refuse(2, "project-agents", "close", a)
        self.report(b, "--state", "idle")
        self.ok("project-agents", "close", a, *self.stop_check(a))
        self.assertEqual(self.rec(a)["closed_reason"], "user")
        close = self.calls("ctl", "tab", "close")
        self.assertEqual(close, [["ctl", "tab", "close", str(self.rec(a)["terminal"]["tab_id"])]])

    def test_force_closes_over_busy_descendant(self):
        a, b = self.chain()
        self.report(b, "--state", "working")
        self.ok("project-agents", "close", a, "--force", *self.stop_check(a))
        self.assertEqual(self.rec(a)["closed_reason"], "force")
        self.assertEqual(self.rec(b)["state"], "working")

    def test_self_close_from_another_tab_is_refused(self):
        a = self.open(self.proj)["id"]
        self.env["LUNETERM_TAB_ID"] = "999"
        self.refuse(2, "project-agents", "close", a, "--self")
        ra = self.rec(a)
        self.assertEqual((ra["state"], ra["close_blocked"]["why"]), ("idle", "tab-mismatch"))
        self.assertEqual(self.calls("ctl", "tab", "close"), [])
        self.assertIn("close blocked: tab-mismatch", self.ok("project-agents", "status")[0])

    def test_use_root_and_use_agent_add_no_owner(self):
        a, b = self.chain()
        sb = self.rec(b)["session_id"]
        before = self.records()
        self.assertEqual(self.open(self.main, caller=sb), {"use": "root", "session_id": MAIN})
        self.assertEqual(self.open(self.proj, "--task", "other", caller=sb), {"use": "agent", "id": a})
        self.assertEqual(self.records(), before)
        self.assertEqual(len(self.calls("ctl", "tab", "new")), 2)

    def test_own_repo_is_refused(self):
        self.open(self.main, code=2)
        a = self.open(self.proj)["id"]
        self.open(self.proj, "--task", "x", caller=self.rec(a)["session_id"], code=2)

    def test_two_keys_two_records_worktrees_branches(self):
        x = self.open(self.proj, "--task", "x")["id"]
        y = self.open(self.proj, "--task", "y")["id"]
        self.assertNotEqual(x, y)
        self.assertEqual(sorted(self.branches(self.proj)), ["pa/x", "pa/y"])
        for key in ("x", "y"):
            self.assertTrue(os.path.isdir(os.path.join(self.proj, ".claude", "worktrees", "pa-" + key)))
        self.assertEqual(len(self.records()), 2)

    def test_same_key_twice_is_shared(self):
        first = self.open(self.proj, "--task", "x")
        self.assertEqual(first["opened"], "new")
        second = self.open(self.proj, "--task", "x", "--for", "do the thing", caller=OTHER_MAIN)
        self.assertEqual(second, {"use": "agent", "id": first["id"]})
        rec = self.rec(first["id"])
        self.assertEqual([o["session_id"] for o in rec["owners"]], [MAIN, OTHER_MAIN])
        self.assertEqual(len(self.records()), 1)
        self.assertEqual(len(self.calls("ctl", "tab", "new")), 1)
        with open(os.path.join(store.inbox_dir(rec["session_id"]), "1.json"), encoding="utf-8") as fh:
            msg = json.load(fh)
        self.assertEqual((msg["kind"], msg["text"], msg["from"]["session_id"]), ("task", "do the thing", OTHER_MAIN))
        again = self.open(self.proj, "--task", "x")    # an owner already: not added twice
        self.assertEqual(again["id"], first["id"])
        self.assertEqual(len(self.rec(first["id"])["owners"]), 2)

    def test_unmanaged_session_exits_4_and_new_opens(self):
        facts = sessionfacts.Facts(sessionfacts.OK, (sessionfacts.Entry(4242, uid(50), self.proj, "busy one"),),
                                   frozenset())
        with mock.patch.object(sessionfacts, "read", return_value=facts):
            got = self.open(self.proj, code=4)
            self.assertEqual(got, {"unmanaged": [{"session_id": uid(50), "name": "busy one", "cwd": self.proj}]})
            self.assertEqual(self.records(), {})
            self.assertEqual(self.branches(self.proj), [])
            self.assertEqual(self.open(self.proj, "--new")["opened"], "new")

    def test_an_unmanaged_session_that_owns_agents_is_marked_not_adoptable(self):
        """F10: a main session in proj's main checkout that owns an agent elsewhere: still the exit-4 stop, but marked
        as one `adopt` refuses, and the line points to --new."""
        lib = self.open(self.lib, caller=OTHER_MAIN)["id"]
        facts = sessionfacts.Facts(sessionfacts.OK, (sessionfacts.Entry(4242, OTHER_MAIN, self.proj, "theirs"),),
                                   frozenset())
        with mock.patch.object(sessionfacts, "read", return_value=facts):
            rc, out, err = self.pa("open", self.proj, "--caller", MAIN)
            self.assertEqual(rc, 4, err)
            self.assertEqual(json.loads(out), {"unmanaged": [{"session_id": OTHER_MAIN, "name": "theirs",
                                                              "cwd": self.proj, "adoptable": False}]})
            self.assertIn("orch: session %s is part of project agent %s's chain, so adopt refuses it; open with --new"
                          % (OTHER_MAIN, lib), err)
            rc, _out, err = self.pa("adopt", OTHER_MAIN, "--caller", MAIN)
            self.assertEqual(rc, 2, err)
            self.assertIn("already named by project agent %s" % lib, err)
            self.assertEqual(self.open(self.proj, "--new")["opened"], "new")

    def test_cap_refuses_and_notifies_every_root(self):
        self.ok("setting", "set", "project_agents_max", "2")
        a = self.open(self.proj)["id"]
        self.open(self.lib)
        self.open(self.proj, caller=OTHER_MAIN)    # shares A: A has two roots
        third = self.make_repo("third")
        rc, out, err = self.pa("open", third, "--caller", self.rec(a)["session_id"])
        self.assertEqual(rc, 3)
        self.assertIn("orch: project agent limit reached (2/2): ", err)
        for root in (MAIN, OTHER_MAIN):
            self.assertEqual([n["kind"] for n in store.read_notices(root)], ["limit"])
        self.assertEqual(self.branches(third), [])
        self.assertEqual(len(self.records()), 2)

    def test_non_uuid_caller_writes_nothing(self):
        for bad in ("not-a-uuid", "", "../x"):
            rc, out, err = self.pa("open", self.proj, "--caller", bad)
            self.assertEqual(rc, 2)
        os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
        self.assertEqual(self.pa("open", self.proj)[0], 2)
        self.assertFalse(os.path.exists(store.root()))
        self.assertEqual(self.calls("ctl"), [])

    def test_launch_argv_is_d2_prime(self):
        got = self.open(self.proj, "--for", "SECRET TASK TEXT")
        rec = self.rec(got["id"])
        words = self.calls("ctl", "tab", "new")[0]
        program = words[words.index("--") + 1:]
        self.assertEqual(program, [sys.executable, "-I", pa.PA_EXEC, "--agent", rec["id"],
                                   "--env", "ORCH_DIR=%s" % os.environ["ORCH_DIR"], "--", self.claude,
                                   "--session-id", rec["session_id"], "-n", "proj: general",
                                   "--append-system-prompt-file", pa.ROLE_FILE])
        self.assertNotIn("SECRET TASK TEXT", " ".join(words))
        with open(store.task_path(rec["id"]), encoding="utf-8") as fh:    # the task travels in its file (TestFirstTask)
            self.assertEqual(json.load(fh)["text"], "SECRET TASK TEXT")

    def test_launch_argv_passes_only_the_variables_set(self):
        self.assertEqual(pa.launch_argv("/py", "/claude", aid(1), ["-x"], env={"ORCH_DATA": "/d"}),
                         ["/py", "-I", pa.PA_EXEC, "--agent", aid(1), "--env", "ORCH_DATA=/d", "--", "/claude", "-x",
                          "--append-system-prompt-file", pa.ROLE_FILE])
        self.assertEqual(pa.launch_argv("/py", "/claude", aid(1), [], env={"ORCH_DIR": ""}),
                         ["/py", "-I", pa.PA_EXEC, "--agent", aid(1), "--", "/claude",
                          "--append-system-prompt-file", pa.ROLE_FILE])

    def test_data_root_without_orch_dir_passes_orch_data_only(self):
        del self.env["ORCH_DIR"]    # run_orch lays self.env over os.environ
        os.environ.pop("ORCH_DIR")
        self.env["ORCH_DATA"] = os.environ["ORCH_DATA"] = os.path.join(self.tmp, "data")
        self.ok("setting", "set", "project_agents", "auto")
        self.open(self.proj)
        words = self.calls("ctl", "tab", "new")[0]
        self.assertIn("ORCH_DATA=%s" % os.environ["ORCH_DATA"], words)
        self.assertFalse(any(w.startswith("ORCH_DIR=") for w in words))

    def test_only_claude_cmd_on_windows_is_refused(self):
        def which(name):
            return "C:\\tools\\claude.cmd" if name in ("claude.cmd", "claude") else None
        with mock.patch.object(pa.os, "name", "nt"), mock.patch.object(pa.paths, "which", side_effect=which):
            rc, out, err = self.pa("open", self.proj, "--caller", MAIN)
        self.assertEqual(rc, 2)
        self.assertIn("a native Claude Code install (claude.exe) is needed", err)
        self.assertFalse(os.path.exists(store.root()))
        self.assertEqual(self.calls("ctl", "tab", "new"), [])

    def test_ctl_failure_after_worktree_add_leaves_no_branch(self):
        boom = terminal.TerminalError("failed", "tab new", "boom")
        with mock.patch.object(terminal.Luneterm, "tab_new", side_effect=boom):
            self.open(self.proj, "--for", "t", code=2)
        self.assertEqual(self.branches(self.proj), [])
        self.assertFalse(os.path.lexists(os.path.join(self.proj, ".claude", "worktrees", "pa-general")))
        self.assertEqual(self.records(), {})
        self.assertEqual([n for n in os.listdir(store.root()) if n.endswith(".task")], [])
        self.assertEqual(self.open(self.proj)["opened"], "new")    # nothing left behind blocks the next open

    def test_ctl_failure_with_a_kept_worktree_keeps_a_closed_record(self):
        boom = terminal.TerminalError("failed", "tab new", "boom")
        real_create = pa.pa_worktree.create

        def create(repo, key, records=()):
            made = real_create(repo, key, records)
            with open(os.path.join(made["path"], "dirt.txt"), "w", encoding="utf-8", newline="\n") as fh:
                fh.write("x")
            return made
        with mock.patch.object(pa.pa_worktree, "create", side_effect=create), \
                mock.patch.object(terminal.Luneterm, "tab_new", side_effect=boom):
            self.open(self.proj, code=2)
        recs = list(self.records().values())
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["state"], "closed")
        self.assertTrue(recs[0]["closed_reason"].startswith("open-failed: "))
        self.assertEqual(self.branches(self.proj), ["pa/general"])    # owned by that record
        os.unlink(os.path.join(recs[0]["cwd"], "dirt.txt"))
        again = self.open(self.proj)    # an open-failed record starts with --session-id again
        self.assertEqual((again["id"], again["opened"]), (recs[0]["id"], "reopened"))
        words = self.calls("ctl", "tab", "new")[-1]
        self.assertIn("--session-id", words)

    # -- what happens to the reservation while its tab opens (F1, F8, F9, F11) ---------------------------------------

    def while_tab_opens(self, change):
        """Open proj with `change(record id)` run after the fake made the tab and before `tab new` returns."""
        real = terminal.Luneterm.tab_new

        def tab_new(drv, *args, **kw):
            tab_id = real(drv, *args, **kw)
            (agent_id,) = self.records()
            change(agent_id)
            return tab_id
        with mock.patch.object(terminal.Luneterm, "tab_new", autospec=True, side_effect=tab_new):
            rc, out, err = self.pa("open", self.proj, "--caller", MAIN)
        return rc, out, err

    def test_a_report_before_the_tab_id_is_stored_keeps_the_agent(self):
        """F1: Luneterm starts claude before `tab new` answers, so its first report can come before phase C."""
        for state in ("working", "idle"):
            with self.subTest(state=state):
                closes = len(self.calls("ctl", "tab", "close"))
                rc, out, err = self.while_tab_opens(lambda i: self.report(i, "--state", state))
                self.assertEqual(rc, 0, out + err)
                rec = self.rec(json.loads(out)["id"])
                self.assertEqual(rec["state"], state)
                self.assertEqual(rec["terminal"]["tab_id"], max(t["id"] for t in self.tabs()))
                self.assertEqual(len(self.calls("ctl", "tab", "close")), closes)    # its tab was not closed
                self.ok("project-agents", "close", rec["id"], "--force", *self.stop_check(rec["id"]))
                self.ok("project-agents", "forget", rec["id"], *self.forget_check(rec["id"]))

    def close_by_hand(self, agent_id):
        with store.lock():
            cur = store.load_record(agent_id)
            pa._finish_close(cur, "user")

    def test_a_reservation_closed_while_its_tab_opens_gets_that_tab_closed(self):
        """F9: the stale branch of phase C closes the tab it opened, and says so."""
        rc, _out, err = self.while_tab_opens(self.close_by_hand)
        self.assertEqual(rc, 2, err)
        self.assertIn("was closed or changed while its tab opened; the new tab was closed", err)
        (new,) = self.calls("ctl", "tab", "new")
        self.assertEqual(self.calls("ctl", "tab", "close"), [["ctl", "tab", "close", "2"]])
        self.assertEqual([t["id"] for t in self.tabs()], [1])    # the new tab (2) is gone, the user's stays
        (rec,) = self.records().values()
        self.assertEqual((rec["state"], rec["closed_reason"], rec["terminal"]["tab_id"]), ("closed", "user", None))

    def test_a_reservation_taken_by_a_later_open_is_stale_too(self):
        """Closed and reopened meanwhile (the same session, instance and no tab): only the token tells them apart."""
        def reopened(agent_id):
            with store.lock():
                cur = store.load_record(agent_id)
                cur["terminal"]["reservation"] = "0" * 16
                store.write_record(cur)
        rc, _out, err = self.while_tab_opens(reopened)
        self.assertEqual(rc, 2, err)
        self.assertEqual(len(self.calls("ctl", "tab", "close")), 1)
        (rec,) = self.records().values()
        self.assertIsNone(rec["terminal"]["tab_id"])

    def test_a_stray_tab_that_is_the_only_one_is_not_closed(self):
        def alone(agent_id):    # the user's tab went meanwhile: the new tab is the window's last one
            self.put_tabs([t for t in self.tabs() if t["id"] != 1], next_id=3)
            self.close_by_hand(agent_id)
        rc, _out, err = self.while_tab_opens(alone)
        self.assertEqual(rc, 2, err)
        self.assertEqual(self.calls("ctl", "tab", "close"), [])
        self.assertEqual(len(self.tabs()), 1)

    def test_a_tab_new_without_a_readable_answer_keeps_the_worktree(self):
        """F8: after a timeout or an unreadable answer a tab may be running there; the worktree stays and the record
        is closed `open-failed`, so a reopen starts the session id again."""
        for n, kind in enumerate(("timeout", "bad-output")):
            with self.subTest(kind=kind):
                key = "k%d" % n
                self.known(MAIN)
                boom = terminal.TerminalError(kind, "tab new", "no answer")
                with mock.patch.object(terminal.Luneterm, "tab_new", side_effect=boom):
                    rc, _out, err = self.pa("open", self.proj, "--task", key, "--for", "t", "--caller", MAIN)
                self.assertEqual(rc, 2, err)
                self.assertIn("may have opened", err)
                self.assertIn("already in use", err)
                (rec,) = [r for r in self.records().values() if r["task"] == key]
                self.assertEqual(rec["state"], "closed")
                self.assertTrue(rec["closed_reason"].startswith("open-failed: "), rec["closed_reason"])
                self.assertTrue(os.path.isdir(rec["cwd"]))
                self.assertIn("pa/" + key, self.branches(self.proj))
                again = self.open(self.proj, "--task", key)
                self.assertEqual((again["id"], again["opened"]), (rec["id"], "reopened"))
                self.assertIn("--session-id", self.calls("ctl", "tab", "new")[-1])

    def test_a_worktree_made_by_someone_else_after_the_reservation_stays(self):
        """F11: the path or branch appears between phase A and `git worktree add`; the undo leaves it alone."""
        real_create = pa.pa_worktree.create
        path = os.path.join(self.proj, ".claude", "worktrees", "pa-general")

        def with_branch(repo, key, records=()):
            self.git(self.proj, "branch", "pa/general")
            return real_create(repo, key, records)

        def with_worktree(repo, key, records=()):
            self.git(self.proj, "worktree", "add", "-q", path, "-b", "pa/general", "main")
            return real_create(repo, key, records)
        for create, branch_only in ((with_branch, True), (with_worktree, False)):
            with self.subTest(branch_only=branch_only):
                with mock.patch.object(pa.pa_worktree, "create", side_effect=create):
                    rc, _out, err = self.pa("open", self.proj, "--caller", MAIN)
                self.assertEqual(rc, 2, err)
                self.assertIn("no project agent owns it", err)
                self.assertEqual(self.branches(self.proj), ["pa/general"])
                self.assertEqual(os.path.isdir(path), not branch_only)
                self.assertEqual(self.records(), {})
                self.assertEqual(self.calls("ctl", "tab", "new"), [])
                if not branch_only:
                    self.git(self.proj, "worktree", "remove", path)
                self.git(self.proj, "branch", "-d", "pa/general")

    def test_reopen_resumes_the_same_session(self):
        a = self.open(self.proj, "--task", "x")["id"]
        self.report(a, "--state", "idle")
        self.ok("project-agents", "close", a)
        sid = self.rec(a)["session_id"]
        got = self.open(self.proj, "--task", "x")
        self.assertEqual(got, {"use": "agent", "id": a, "opened": "reopened"})
        ra = self.rec(a)
        self.assertEqual((ra["session_id"], ra["state"], ra["closed_reason"]), (sid, "starting", None))
        words = self.calls("ctl", "tab", "new")[-1]
        self.assertEqual(words[-5:], [self.claude, "--resume", sid, "--append-system-prompt-file", pa.ROLE_FILE])
        self.assertEqual(ra["terminal"]["tab_id"], max(t["id"] for t in self.tabs()))

    def test_a_reopened_agents_task_names_the_session_that_reopened_it(self):
        """The first owner may have ended long ago: the reply must go to the one that sent this task."""
        a = self.open(self.proj, "--task", "x")["id"]
        self.report(a, "--state", "idle")
        self.ok("project-agents", "close", a)
        self.assertEqual(self.open(self.proj, "--task", "x", "--for", "again", caller=OTHER_MAIN)["opened"], "reopened")
        ra = self.rec(a)
        self.assertEqual([o["session_id"] for o in ra["owners"]], [MAIN, OTHER_MAIN])
        self.known(ra["session_id"])
        out = self.ok("project-agents", "take-task", "--session", ra["session_id"], "--json")[0]
        self.assertEqual(json.loads(out)["from"], {"session_id": OTHER_MAIN, "agent_id": None})

    def unmanaged_here(self):
        facts = sessionfacts.Facts(sessionfacts.OK, (sessionfacts.Entry(4242, uid(50), self.proj, "busy one"),),
                                   frozenset())
        return mock.patch.object(sessionfacts, "read", return_value=facts)

    def test_a_closed_record_is_reopened_whatever_is_unmanaged_here(self):
        """L3, D11: step (6) comes before the unmanaged question; no `--new` is needed to reopen."""
        a = self.open(self.proj, "--task", "x")["id"]
        self.report(a, "--state", "idle")
        self.ok("project-agents", "close", a)
        sid = self.rec(a)["session_id"]
        with self.unmanaged_here():
            got = self.open(self.proj, "--task", "x")
        self.assertEqual(got, {"use": "agent", "id": a, "opened": "reopened"})
        self.assertEqual(self.calls("ctl", "tab", "new")[-1][-5:],
                         [self.claude, "--resume", sid, "--append-system-prompt-file", pa.ROLE_FILE])

    def test_no_record_and_an_unmanaged_session_still_exits_4_and_new_opens(self):
        with self.unmanaged_here():
            got = self.open(self.proj, "--task", "x", code=4)
            self.assertEqual(got, {"unmanaged": [{"session_id": uid(50), "name": "busy one", "cwd": self.proj}]})
            self.assertEqual(self.records(), {})
            self.assertEqual(self.open(self.proj, "--task", "x", "--new")["opened"], "new")

    def test_a_closed_record_under_another_key_does_not_suppress_the_question(self):
        a = self.open(self.proj, "--task", "x")["id"]
        self.report(a, "--state", "idle")
        self.ok("project-agents", "close", a)
        with self.unmanaged_here():
            got = self.open(self.proj, "--task", "y", code=4)
        self.assertEqual([u["session_id"] for u in got["unmanaged"]], [uid(50)])
        self.assertEqual(sorted(r["task"] for r in self.records().values()), ["x"])

    # -- the opener's model and effort (D12) ------------------------------------------------------------------------

    def program(self):
        words = self.calls("ctl", "tab", "new")[-1]
        return words[words.index("--") + 1:]

    def test_a_new_agent_launches_with_the_given_model_and_effort(self):
        got = self.open(self.proj, "--model=claude-opus-5-5", "--effort=high")
        rec = self.rec(got["id"])
        self.assertEqual(self.program()[self.program().index(self.claude):],
                         [self.claude, "--session-id", rec["session_id"], "-n", "proj: general", "--model", "claude-opus-5-5",
                          "--effort", "high", "--append-system-prompt-file", pa.ROLE_FILE])

    def test_one_of_the_two_alone_and_none(self):
        self.open(self.proj, "--task", "a", "--model", "sonnet")
        words = self.program()
        self.assertEqual(words[words.index("--model"):words.index("--model") + 2], ["--model", "sonnet"])
        self.assertNotIn("--effort", words)
        self.open(self.proj, "--task", "b", "--effort", "max")
        words = self.program()
        self.assertEqual(words[words.index("--effort"):words.index("--effort") + 2], ["--effort", "max"])
        self.assertNotIn("--model", words)
        self.open(self.proj, "--task", "c")
        self.assertNotIn("--model", self.program())
        self.assertNotIn("--effort", self.program())

    def test_a_resume_reopen_gets_neither_and_an_open_failed_one_gets_both(self):
        a = self.open(self.proj, "--task", "x")["id"]
        self.report(a, "--state", "idle")
        self.ok("project-agents", "close", a)
        self.open(self.proj, "--task", "x", "--model", "sonnet", "--effort", "low")
        words = self.program()
        self.assertIn("--resume", words)
        self.assertNotIn("--model", words)
        self.assertNotIn("--effort", words)
        # an open-failed record starts a session again: both go in
        boom = terminal.TerminalError("failed", "tab new", "boom")
        with mock.patch.object(terminal.Luneterm, "tab_new", side_effect=boom):
            self.open(self.proj, "--task", "y", code=2)
        self.open(self.proj, "--task", "y", "--model", "sonnet", "--effort", "low")
        words = self.program()
        self.assertIn("--session-id", words)
        self.assertEqual((words[words.index("--model") + 1], words[words.index("--effort") + 1]), ("sonnet", "low"))

    def test_use_agent_launches_nothing(self):
        self.open(self.proj, "--task", "x")
        before = len(self.calls("ctl", "tab", "new"))
        got = self.open(self.proj, "--task", "x", "--model", "sonnet")
        self.assertEqual(got["use"], "agent")
        self.assertNotIn("opened", got)
        self.assertEqual(len(self.calls("ctl", "tab", "new")), before)

    def test_a_bad_model_or_effort_is_exit_2_with_nothing_written(self):
        for flag in ("--model=-x", "--model=a b", "--model=" + "m" * 81, "--model=", "--model=a\nb", "--effort=ultra",
                     "--effort=7", "--effort="):
            err = self.open(self.proj, flag, code=2)
            self.assertIn("nothing opened", err, flag)
            self.assertEqual(self.records(), {}, flag)
            self.assertEqual(self.branches(self.proj), [], flag)
            self.assertEqual(self.calls("ctl", "tab", "new"), [], flag)
        self.open(self.proj, "--model=" + "m" * 80)    # 80 is the longest

    def test_reopen_of_a_missing_folder_is_refused(self):
        rec = record(5, repo_root=self.proj, task="gone", cwd=os.path.join(self.tmp, "nope"), state="closed")
        with store.lock():
            store.write_record(rec)
        self.open(self.proj, "--task", "gone", code=2)
        self.assertEqual(self.rec(aid(5))["state"], "closed")

    # -- the worktree's place: nothing goes through a link on the way (S1) ------------------------------------------

    def test_open_refuses_a_linked_worktrees_folder_and_writes_nothing_where_it_points(self):
        target = os.path.join(self.tmp, "elsewhere")
        os.makedirs(target)
        os.makedirs(os.path.join(self.proj, ".claude"))
        paths.link_dir(target, os.path.join(self.proj, ".claude", "worktrees"))
        err = self.open(self.proj, "--for", "t", code=2)
        self.assertIn("is a link or junction", err)
        self.assertEqual(os.listdir(target), [])
        self.assertEqual(self.records(), {})
        self.assertEqual(self.branches(self.proj), [])
        self.assertEqual(self.calls("ctl", "tab", "new"), [])
        self.assertEqual([n for n in os.listdir(store.root()) if n.endswith(".task")], [])

    def test_reopen_refuses_a_worktree_reached_through_a_link(self):
        a = self.open(self.proj, "--task", "x")["id"]
        self.report(a, "--state", "idle")
        self.ok("project-agents", "close", a)
        claude = os.path.join(self.proj, ".claude")
        moved = os.path.join(self.tmp, "claude-moved")
        os.rename(claude, moved)
        paths.link_dir(moved, claude)
        news = len(self.calls("ctl", "tab", "new"))
        err = self.open(self.proj, "--task", "x", code=2)
        self.assertIn("%s not reopened" % a, err)
        self.assertIn("is a link or junction", err)
        self.assertEqual(self.rec(a)["state"], "closed")
        self.assertEqual(len(self.calls("ctl", "tab", "new")), news)
        self.refuse(2, "project-agents", "forget", a)    # nor removed through it
        self.assertTrue(os.path.isdir(os.path.join(moved, "worktrees", "pa-x")))

    def test_task_text_over_64_kib_is_refused(self):
        path = os.path.join(self.tmp, "big.txt")
        with open(path, "wb") as fh:
            fh.write(b"x" * (64 * 1024 + 1))
        self.open(self.proj, "--for-file", path, code=2, known=False)
        with open(path, "wb") as fh:
            fh.write(b"\xff")
        self.open(self.proj, "--for-file", path, code=2, known=False)
        self.assertFalse(os.path.exists(store.root()))

    def test_off_refuses_open(self):
        self.ok("setting", "set", "project_agents", "off")
        err = self.open(self.proj, code=2)
        self.assertIn("project agents are off", err)
        self.assertFalse(os.path.exists(store.root()))

    def test_bad_key_and_bad_repo(self):
        self.open(self.proj, "--task", "Bad/Key", code=2)
        self.open(os.path.join(self.tmp, "nowhere"), code=2)
        plain = os.path.join(self.tmp, "plain")
        os.makedirs(plain)
        self.open(plain, code=2)

    def test_a_missing_role_file_refuses_open_and_makes_nothing(self):
        missing = os.path.join(self.tmp, "no-such-dir", "agent.md")
        with mock.patch.object(pa, "ROLE_FILE", missing):
            err = self.open(self.proj, code=2)
        self.assertIn("role text", err)
        self.assertEqual(self.branches(self.proj), [])
        self.assertFalse(os.path.exists(store.root()))
        self.assertEqual(self.calls("ctl", "tab", "new"), [])

    def test_the_role_file_is_the_one_in_the_skill_folder_and_is_short(self):
        self.assertEqual(pa.ROLE_FILE, os.path.join(os.path.dirname(os.path.dirname(base.HERE)), "plugin", "skills", "project-agents", "agent.md"))
        with open(pa.ROLE_FILE, encoding="utf-8") as fh:
            self.assertLess(len(fh.read()), 6000)

    def test_terminal_control_off_is_refused(self):
        os.environ["FAKE_LUNETERM_CONTROL"] = "off"
        self.open(self.proj, code=2)
        self.assertFalse(os.path.exists(store.root()))


class TestClose(Env):
    def put(self, rec, tab_origin="control", only=False):
        tab = {"id": rec["terminal"]["tab_id"], "origin": tab_origin, "group": None, "title": "t", "cwd": self.tmp,
               "active": False, "pid": 2, "input_idle_ms": None}
        self.put_tabs([tab] if only else [self.tabs()[0], tab], next_id=50)
        with store.lock():
            store.write_record(rec)

    def test_any_origin_exactly_when_not_by_orch(self):
        adopted = record(1, origin="adopted", served_at="2026-03-01T10:00:00Z")
        adopted["terminal"]["by_orch"] = False
        self.put(adopted, tab_origin="user")
        self.ok("project-agents", "close", aid(1))
        self.assertEqual(self.calls("ctl", "tab", "close"), [["ctl", "tab", "close", "2", "--any-origin"]])
        opened = record(2)
        self.put(opened)
        self.ok("project-agents", "close", aid(2))
        self.assertEqual(self.calls("ctl", "tab", "close")[-1], ["ctl", "tab", "close", "3"])

    def test_only_tab_is_never_closed(self):
        self.put(record(1), only=True)
        self.refuse(2, "project-agents", "close", aid(1))
        rec = self.rec(aid(1))
        self.assertEqual((rec["state"], rec["close_blocked"]["why"]), ("idle", "last-tab"))
        self.assertEqual(self.calls("ctl", "tab", "close"), [])
        self.assertEqual(len(self.tabs()), 1)
        self.assertIn("close blocked: last-tab", self.ok("project-agents", "status", aid(1))[0])

    def test_tab_gone_and_session_not_live_closes_without_ctl(self):
        with store.lock():
            store.write_record(record(1))    # tab 2 is not in the terminal
        self.ok("project-agents", "close", aid(1))
        self.assertEqual(self.rec(aid(1))["closed_reason"], "tab-gone")
        self.assertEqual(self.calls("ctl", "tab", "close"), [])

    def test_tab_gone_but_session_live_is_refused(self):
        with store.lock():
            store.write_record(record(1))
        facts = sessionfacts.Facts(sessionfacts.OK, (sessionfacts.Entry(7, uid(1001), "/tmp/x", ""),), frozenset())
        with mock.patch.object(sessionfacts, "read", return_value=facts):
            self.refuse(2, "project-agents", "close", aid(1))
        rec = self.rec(aid(1))
        self.assertEqual((rec["state"], rec["close_blocked"]["why"]), ("idle", "tab-missing"))

    def test_stalled_starting_record_closes_and_loses_its_task(self):
        rec = record(1, state="starting", state_at="2026-01-01T00:00:00Z")
        rec["terminal"]["tab_id"] = None
        with store.lock():
            store.write_record(rec)
            store.write_task(aid(1), "t", self.known(MAIN))
        self.ok("project-agents", "close", aid(1))
        self.assertEqual(self.rec(aid(1))["state"], "closed")
        self.assertFalse(os.path.exists(store.task_path(aid(1))))

    def test_adopted_unserved_does_not_close_itself(self):
        rec = record(1, origin="adopted")
        rec["terminal"]["by_orch"] = False
        self.put(rec, tab_origin="user")
        self.env["LUNETERM_TAB_ID"] = "2"
        self.refuse(2, "project-agents", "close", aid(1), "--self")
        self.assertEqual(self.rec(aid(1))["state"], "idle")

    def test_focus(self):
        self.put(record(1))
        self.ok("project-agents", "focus", aid(1))
        self.assertEqual(self.calls("ctl", "tab", "focus"), [["ctl", "tab", "focus", "2"]])
        other = record(2)
        other["terminal"]["instance"] = "another-instance-0002"
        with store.lock():
            store.write_record(other)
        self.refuse(2, "project-agents", "focus", aid(2))
        self.refuse(2, "project-agents", "focus", "nope")


class TestUnknownClassAndClosedReport(Env):
    def test_a_question_by_an_agent_with_no_mode_notifies_the_root_and_queues_nothing(self):
        a, b = self.chain()
        sid = self.rec(b)["session_id"]
        self.assertIsNone(store.session_class(sid))
        rc, _out, err = self.pa("report", "--session", sid, "--state", "question", "--question", "ask", "--text", "q?")
        self.assertEqual(rc, 0, err)
        self.assertIn("orch: %s's question was not sent to its owners: this session's permission mode is not known "
                      "to orch yet" % b, err)
        self.assertEqual(self.rec(b)["state"], "question")
        self.assertEqual([(n["kind"], n["agent"]) for n in store.read_notices(MAIN)], [("question", b)])
        self.assertEqual(store.pending_messages(self.rec(a)["session_id"]), [])

    def test_a_second_closed_report_keeps_the_first_reason(self):
        for how, reason in (("--force", "force"), ("--self", "self")):
            with self.subTest(how=how):
                a = self.open(self.proj, "--task", "t" + reason)["id"]
                if how == "--self":
                    self.report(a, "--state", "idle")
                    self.env["LUNETERM_TAB_ID"] = str(self.rec(a)["terminal"]["tab_id"])
                self.ok("project-agents", "close", a, how, *(self.stop_check(a) if how == "--force" else []))
                self.assertEqual(self.rec(a)["closed_reason"], reason)
                at = self.rec(a)["state_at"]
                self.report(a, "--state", "closed", "--reason", "user")
                self.report(a, "--state", "closed")
                rec = self.rec(a)
                self.assertEqual((rec["closed_reason"], rec["state_at"]), (reason, at))
                self.refuse(2, "project-agents", "report", "--session", rec["session_id"], "--state", "idle")

    @unittest.skipIf(os.name == "nt", "a #! fake luneterm and SIGHUP are POSIX only")
    def test_close_self_survives_the_hangup_its_own_tab_close_causes(self):
        """D7 (2): without `signal.signal(SIGHUP, SIG_IGN)` in cmd_close the process dies before _finish_close."""
        import subprocess
        a = self.open(self.proj)["id"]
        self.report(a, "--state", "idle")
        env = dict(os.environ)
        env.update(self.env)
        env.update({"LUNETERM_TAB_ID": str(self.rec(a)["terminal"]["tab_id"]), "FAKE_LUNETERM_HUP_PARENT": "1",
                    "PYTHONDONTWRITEBYTECODE": "1"})
        launcher = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                                "plugin", "bin", "orch")
        proc = subprocess.run([sys.executable, launcher, "project-agents", "close", a, "--self"], cwd=self.main,
                              env=env, capture_output=True, encoding="utf-8", errors="replace", timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        rec = self.rec(a)
        self.assertEqual((rec["state"], rec["closed_reason"]), ("closed", "self"))
        self.assertNotIn(rec["terminal"]["tab_id"], [t["id"] for t in self.tabs()])


class TestForgetReportTask(Env):
    def test_forget_removes_a_clean_merged_closed_agent(self):
        a = self.open(self.proj)["id"]
        self.refuse(2, "project-agents", "forget", a)    # not closed
        ra = self.rec(a)
        self.report(a, "--state", "question", "--question", "ask", "--text", "q")    # a message for main
        self.report(a, "--state", "idle")
        self.known(MAIN)
        with store.lock():
            store.queue_message(ra["session_id"], {"session_id": MAIN, "agent_id": None, "name": "m"}, "message", "hi")
        self.ok("project-agents", "close", a)
        self.ok("project-agents", "forget", a, *self.forget_check(a))
        self.assertIsNone(self.rec(a))
        self.assertFalse(os.path.lexists(store.record_path(a)))
        self.assertEqual(store.pending_messages(ra["session_id"]), [])    # D15: the seq counter stays
        self.assertEqual(os.listdir(store.inbox_dir(ra["session_id"])), [".next"])
        self.assertEqual(self.branches(self.proj), [])
        self.assertFalse(os.path.lexists(ra["cwd"]))

    def test_forget_refuses_a_dirty_worktree_and_keeps_everything(self):
        a = self.open(self.proj)["id"]
        self.ok("project-agents", "close", a, *self.stop_check(a))
        check = self.forget_check(a)    # asked while the worktree is clean; a dirty one makes the check a clash
        with open(os.path.join(self.rec(a)["cwd"], "new.txt"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("x")
        err = self.refuse(2, "project-agents", "forget", a, *check)
        self.assertIn("not forgotten", err)
        self.assertIsNotNone(self.rec(a))
        self.assertEqual(self.branches(self.proj), ["pa/general"])

    def test_forget_of_an_adopted_record_loses_only_files(self):
        with store.lock():
            store.write_record(record(1, origin="adopted", state="closed", repo_root=self.proj))
        self.ok("project-agents", "forget", aid(1), *self.forget_check(aid(1)))
        self.assertIsNone(self.rec(aid(1)))

    def test_report_rules(self):
        with store.lock():
            store.write_record(record(1, state="closed"))
        sid = uid(1001)
        self.refuse(2, "project-agents", "report", "--session", uid(77), "--state", "idle")
        self.refuse(2, "project-agents", "report", "--session", "x", "--state", "idle")
        self.refuse(2, "project-agents", "report", "--session", sid, "--state", "working")
        self.refuse(2, "project-agents", "report", "--session", sid, "--user-input")
        self.ok("project-agents", "report", "--session", sid, "--state", "closed", "--reason", "exit")
        self.assertIsNone(self.rec(aid(1))["closed_reason"])    # D7 (1): a closed record is not written again
        with store.lock():
            store.write_record(record(2))
        s2 = uid(1002)
        self.refuse(2, "project-agents", "report", "--session", s2)
        self.refuse(2, "project-agents", "report", "--session", s2, "--state", "question")
        self.refuse(2, "project-agents", "report", "--session", s2, "--state", "idle", "--reason", "r")
        self.ok("project-agents", "report", "--session", s2, "--user-input", "--compacted")
        rec = self.rec(aid(2))
        self.assertIsNotNone(rec["user_input_at"])
        self.assertIsNotNone(rec["compacted_at"])
        self.ok("project-agents", "report", "--session", s2, "--state", "working")
        self.assertEqual(self.rec(aid(2))["state"], "working")

    def test_report_background(self):
        """D21: the flag is stored as a boolean, alone or with --state; it is checked like every report."""
        with store.lock():
            store.write_record(record(2))
            store.write_record(record(3, state="closed"))
        sid = uid(1002)
        self.ok("project-agents", "report", "--session", sid, "--background", "on")
        rec = self.rec(aid(2))
        self.assertIs(rec["background"], True)
        self.assertEqual(rec["state"], "idle")
        self.ok("project-agents", "report", "--session", sid, "--background", "off")
        self.assertIs(self.rec(aid(2))["background"], False)
        self.ok("project-agents", "report", "--session", sid, "--state", "idle", "--background", "on")
        self.assertIs(self.rec(aid(2))["background"], True)
        self.ok("project-agents", "report", "--session", sid, "--state", "working", "--background", "off")
        rec = self.rec(aid(2))
        self.assertEqual((rec["state"], rec["background"]), ("working", False))
        self.refuse(2, "project-agents", "report", "--session", sid, "--background", "maybe")
        self.assertIs(self.rec(aid(2))["background"], False)
        before = self.rec(aid(3))
        self.refuse(2, "project-agents", "report", "--session", uid(1003), "--background", "on")
        self.assertEqual(self.rec(aid(3)), before)    # a closed record refuses it and stays unchanged

    def test_report_background_keeps_adopting(self):
        with store.lock():
            store.write_record(record(2, state="adopting"))
        self.ok("project-agents", "report", "--session", uid(1002), "--background", "on")
        rec = self.rec(aid(2))
        self.assertEqual((rec["state"], rec["background"]), ("adopting", True))
        self.assertFalse(store.held(rec))

    def test_take_task_without_a_file_prints_nothing(self):
        self.assertEqual(self.ok("project-agents", "take-task", "--session", uid(1001))[0], "")
        self.refuse(2, "project-agents", "take-task", "--session", "../x")

    def test_status_has_a_driver_line(self):
        lines = self.ok("project-agents", "status")[0].splitlines()
        self.assertEqual(lines[-1], "terminal: luneterm %s, protocol 1, control on, version 0.0-fake" % INSTANCE)


class TestFirstTask(Env):
    """S2: the first task keeps the inbox's class rule. It is stamped with the opener's class when written and handed
    out only to a session of that class; otherwise it stays, nothing is printed, and each root hears of it once."""

    def mode(self, session_id, mode):
        pa_gate.note_mode({"session_id": session_id, "permission_mode": mode})    # the hooks' own writer
        self.assertTrue(os.path.isfile(store.mode_path(session_id)))

    def take(self, session_id):
        rc, out, err = self.pa("take-task", "--session", session_id)
        self.assertEqual(rc, 0, err)
        return out, err

    def held(self):
        return [n["text"] for n in store.read_notices(MAIN) if n["kind"] == "held"]

    def test_the_task_reaches_only_a_session_of_the_openers_class(self):
        self.mode(MAIN, "bypassPermissions")
        a = self.open(self.proj, "--for", "do the thing")["id"]
        sid = self.rec(a)["session_id"]
        with open(store.task_path(a), encoding="utf-8") as fh:
            task = json.load(fh)
        self.assertEqual((task["v"], task["class"], task["text"]), (1, "bypassing", "do the thing"))
        for agent_mode, why in ((None, "a permission class is unknown"), ("auto", "permission classes differ")):
            with self.subTest(agent_mode=agent_mode):
                if agent_mode:
                    self.mode(sid, agent_mode)
                for _ in range(2):
                    out, err = self.take(sid)
                    self.assertEqual(out, "")
                    self.assertIn("%s's first task is held (%s)" % (a, why), err)
                self.assertTrue(os.path.isfile(store.task_path(a)))
                self.assertEqual(sum(why in t for t in self.held()), 1)    # once per root, however often it is asked
        self.mode(sid, "bypassPermissions")
        self.assertEqual(self.take(sid), ("do the thing", ""))
        self.assertFalse(os.path.lexists(store.task_path(a)))
        self.assertEqual(self.take(sid), ("", ""))

    def test_json_prints_the_text_with_the_openers_class_stamp(self):
        self.mode(MAIN, "bypassPermissions")
        a = self.open(self.proj, "--for", "do it\nthen --this")["id"]
        sid = self.rec(a)["session_id"]
        self.mode(sid, "auto")    # prompting: the stamp is bypassing, so it is held, with --json as without
        rc, out, err = self.pa("take-task", "--session", sid, "--json")
        self.assertEqual((rc, out), (0, ""))
        self.assertIn("is held", err)
        self.mode(sid, "bypassPermissions")
        rc, out, err = self.pa("take-task", "--session", sid, "--json")
        self.assertEqual((rc, json.loads(out), err), (0, {"text": "do it\nthen --this", "class": "bypassing",
                                                         "from": {"session_id": MAIN, "agent_id": None}}, ""))
        self.assertFalse(os.path.lexists(store.task_path(a)))    # taken as ever
        self.assertEqual(self.pa("take-task", "--session", sid, "--json")[:2], (0, ""))

    def test_an_opener_whose_class_is_unknown_makes_nothing(self):
        """D24: `open --for` by a caller with no mode file exits 2 before anything is written or run."""
        self.open(self.proj, "--for", "t", code=2, known=False)    # MAIN has run no hooked tool: no mode file
        self.assertEqual(self.records(), {})
        self.assertEqual(self.calls(), [])
        self.assertEqual([n for n in os.listdir(store.root()) if n.endswith(".task")] if os.path.isdir(store.root())
                         else [], [])
        self.assertEqual(self.branches(self.proj), [])
        self.assertFalse(os.path.lexists(os.path.join(self.proj, ".claude", "worktrees", "pa-general")))
        err = self.open(self.proj, "--for", "t", code=2, known=False)
        self.assertIn("permission mode is not known to orch yet", err)

    def test_a_shared_agent_gets_no_new_owner_from_an_unknown_caller(self):
        a = self.open(self.proj)["id"]
        before = self.rec(a)["owners"]
        self.open(self.proj, "--for", "t", caller=OTHER_MAIN, code=2, known=False)
        self.assertEqual(self.rec(a)["owners"], before)
        self.assertEqual(store.pending_messages(self.rec(a)["session_id"]), [])

    def test_an_unknown_stamp_already_on_disk_is_never_handed_out(self):
        self.mode(MAIN, "default")
        a = self.open(self.proj, "--for", "t")["id"]
        sid = self.rec(a)["session_id"]
        self.mode(sid, "default")
        with open(store.task_path(a), encoding="utf-8") as fh:
            task = json.load(fh)
        task["class"] = "unknown"    # as a task written before D24 may be
        with open(store.task_path(a), "w", encoding="utf-8", newline="\n") as fh:
            json.dump(task, fh)
        out, err = self.take(sid)
        self.assertEqual(out, "")
        self.assertIn("a permission class is unknown", err)
        self.assertTrue(os.path.isfile(store.task_path(a)))

    def test_a_file_without_the_stamped_shape_is_held_never_printed(self):
        self.mode(MAIN, "default")
        a = self.open(self.proj)["id"]
        sid = self.rec(a)["session_id"]
        self.mode(sid, "default")
        path = store.task_path(a)
        for data in (b"plain text, as tasks were written before", b'{"v":1,"at":"x","text":"no class"}',
                     b'{"v":1,"at":"x","class":"prompting","class":"prompting","text":"twice"}',
                     b'{"v":true,"at":"x","class":"prompting","text":"a bool v"}',
                     b'{"v":1,"at":"x","class":"prompting","text":"\\ud800"}', b"\xff"):
            with self.subTest(data=data):
                with open(path, "wb") as fh:
                    fh.write(data)
                out, err = self.take(sid)
                self.assertEqual(out, "")
                self.assertIn("no permission class stamp or cannot be read", err)
                with open(path, "rb") as fh:
                    self.assertEqual(fh.read(), data)
        if os.name != "nt":    # a link is never followed, even to a well-stamped task
            real = os.path.join(self.tmp, "real.task")
            os.unlink(path)
            with store.lock():
                store.write_task(a, "through a link", MAIN)
            os.rename(path, real)
            os.symlink(real, path)
            out, err = self.take(sid)
            self.assertEqual(out, "")
            self.assertIn("cannot be read", err)
            self.assertTrue(os.path.islink(path))
        self.assertEqual(len(self.held()), 1)
        os.unlink(path)
        with store.lock():
            store.write_task(a, "well stamped", MAIN)
        self.assertEqual(self.take(sid)[0], "well stamped")

    def test_a_task_with_no_opener_or_an_odd_one_is_still_handed_out(self):
        a = self.open(self.proj, "--for", "t")["id"]
        sid = self.known(self.rec(a)["session_id"])
        path = store.task_path(a)
        with open(path, encoding="utf-8") as fh:
            task = json.load(fh)
        for odd in (None, "x", {}, {"session_id": "nope", "agent_id": None}, {"session_id": MAIN, "agent_id": "pa-x"}):
            with self.subTest(odd=odd):
                with open(path, "w", encoding="utf-8", newline="\n") as fh:
                    json.dump(dict(task, **{"from": odd}), fh)
                rc, out, _err = self.pa("take-task", "--session", sid, "--json")
                self.assertEqual((rc, json.loads(out)), (0, {"text": "t", "class": "prompting", "from": None}))

    def test_close_takes_a_held_task_away(self):
        a = self.open(self.proj, "--for", "t")["id"]
        self.take(self.rec(a)["session_id"])
        self.assertTrue(os.path.isfile(store.task_path(a)))
        self.ok("project-agents", "close", a, *self.stop_check(a))
        self.assertFalse(os.path.lexists(store.task_path(a)))


if __name__ == "__main__":
    unittest.main()
