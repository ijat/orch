"""orch project-agents adopt and release (roadmap C2 "Adoption"), against temp repos, scratch session files and the
fake `luneterm`; never the real terminal or session registry."""
import json
import os
import unittest
from unittest import mock

from pa_testbase import INSTANCE, aid, owner, record, uid
from test_project_agents import Env

from orchlib import pa_store as store
from orchlib import terminal

MAIN = uid(1)
OTHER_MAIN = uid(2)
THEIRS = uid(60)       # the session the user opened
THEIR_TAB = 2


class AdoptEnv(Env):
    def setUp(self):
        Env.setUp(self)
        self.sessions = os.path.join(self.usage_home, "sessions")
        for name in os.listdir(self.sessions):
            os.unlink(os.path.join(self.sessions, name))
        self.put_tabs([self.tabs()[0], self.tab(THEIR_TAB, "mine")], next_id=3)
        self.live(THEIRS, self.proj)

    def gone(self, session_id=THEIRS):
        os.unlink(os.path.join(self.sessions, "%d-%s.json" % (os.getpid(), session_id)))

    def tab(self, tab_id, group):
        return {"id": tab_id, "origin": "user", "group": group, "title": "theirs", "cwd": self.tmp, "active": False,
                "pid": 2, "input_idle_ms": None}

    def live(self, session_id, cwd, pid=None):
        """A session file for a live process (this one by default)."""
        pid = os.getpid() if pid is None else pid
        path = os.path.join(self.sessions, "%d-%s.json" % (pid, session_id))
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            json.dump({"pid": pid, "sessionId": session_id, "cwd": cwd, "name": "probe"}, fh)

    def group_of(self, tab_id):
        return [t["group"] for t in self.tabs() if t["id"] == tab_id][0]

    def adopt(self, session_id=THEIRS, *args, caller=MAIN, repo=None):
        self.known(caller)
        out, _ = self.ok("project-agents", "adopt", session_id, "--caller", caller, *self.adopt_check(session_id, repo), *args)
        return json.loads(out)["id"]

    def adopt_check(self, session_id=THEIRS, repo=None):
        """The --check arguments of a plain adopt (D10). The adopted session is itself asked, and no mode is known for
        the asker here, so the check is a clash that the user's override takes past."""
        return self.check_args("adopt", "--session", session_id, repo or self.proj, override=True)

    def confirm(self, session_id=THEIRS, tab_id=THEIR_TAB, code=0):
        return self.pa_code(code, "adopt", "--confirm", "--session", session_id,
                            env={"LUNETERM_TAB_ID": str(tab_id)})

    def adopt_self(self, session_id=THEIRS, tab_id=THEIR_TAB, code=0):
        return self.pa_code(code, "adopt", "--self", "--caller", session_id, env={"LUNETERM_TAB_ID": str(tab_id)})

    def pa_code(self, code, *argv, **kw):
        rc, out, err = self.pa(*argv, **kw)
        self.assertEqual(rc, code, "%r: %s%s" % (argv, out, err))
        return json.loads(out) if rc == 0 and out.strip() else err

    def messages(self, session_id):
        folder = store.inbox_dir(session_id)
        if not os.path.isdir(folder):
            return []
        out = []
        for name in sorted((n for n in os.listdir(folder) if n.endswith(".json")), key=lambda n: int(n[:-5])):
            with open(os.path.join(folder, name), encoding="utf-8") as fh:
                out.append(json.load(fh))
        return out


class TestAdopt(AdoptEnv):
    def test_plain_adopt_by_an_unknown_caller_makes_no_record_and_no_message(self):
        """D24: the `adopted` message would never be handed out, so nothing is written."""
        rc, out, err = self.pa("adopt", THEIRS, "--caller", MAIN, *self.adopt_check())
        self.assertEqual(rc, 2, err)
        self.assertIn("permission mode is not known to orch yet", err)
        self.assertEqual(self.records(), {})
        self.assertEqual(self.messages(THEIRS), [])
        self.known(MAIN)
        self.adopt()    # known now: the same call goes through

    def test_adopt_writes_an_adopting_record_and_queues_a_message(self):
        sub = os.path.join(self.proj, "sub")
        os.makedirs(sub)
        self.gone()
        self.live(THEIRS, sub)
        got = self.adopt()
        rec = self.rec(got)
        self.assertEqual((rec["origin"], rec["state"], rec["repo_root"], rec["cwd"], rec["task"], rec["session_id"]),
                         ("adopted", "adopting", self.proj, sub, "general", THEIRS))
        self.assertIsNone(rec["worktree"])
        self.assertEqual(rec["root"], {"session_id": MAIN, "repo_root": self.main})
        self.assertEqual([o["session_id"] for o in rec["owners"]], [MAIN])
        self.assertEqual(rec["terminal"], {"kind": "luneterm", "instance": None, "tab_id": None, "group": "orch: main",
                                           "prev_group": None, "by_orch": False})
        msg = self.messages(THEIRS)
        self.assertEqual([(m["kind"], m["from"]["session_id"]) for m in msg], [("adopted", MAIN)])
        self.assertIn(MAIN, msg[0]["text"])
        self.assertEqual(self.calls("ctl"), [])
        self.assertEqual(self.branches(self.proj), [])

    def test_confirm_then_release_restores_the_group_and_tells_the_sender(self):
        got = self.adopt()
        self.confirm()
        rec = self.rec(got)
        self.assertEqual((rec["state"], rec["terminal"]["by_orch"], rec["terminal"]["prev_group"],
                          rec["terminal"]["tab_id"], rec["terminal"]["instance"]),
                         ("idle", False, "mine", THEIR_TAB, INSTANCE))
        self.assertEqual(self.group_of(THEIR_TAB), "orch: main")
        with store.lock():
            store.queue_message(THEIRS, {"session_id": MAIN, "agent_id": None, "name": "m"}, "message", "second")
        self.ok("project-agents", "release", got, "--all")
        self.assertEqual(self.group_of(THEIR_TAB), "mine")
        self.assertIsNone(self.rec(got))
        self.assertFalse(os.path.lexists(store.record_path(got)))
        self.assertEqual(os.listdir(store.inbox_dir(THEIRS)), [".next"])    # D15: the messages go, the seq counter stays
        self.assertEqual(store.pending_messages(THEIRS), [])
        # one notice per sender, naming the first undelivered seq; a notice, so no permission class can hold it (F4)
        self.assertEqual(self.messages(MAIN), [])
        told = [(n["kind"], n["text"]) for n in store.read_notices(MAIN)]
        self.assertEqual(told, [("held", "proj: general was released; your message 1 was not delivered")])
        out, _ = self.ok("project-agents", "poll", "--session", MAIN, "--json")
        self.assertEqual([n["text"] for n in json.loads(out)["notices"]], [told[0][1]])
        self.assertEqual(self.calls("ctl", "tab", "close"), [])
        self.assertEqual(len(self.tabs()), 2)

    def ask_and_adopt(self):
        """check ask --for adopt --session THEIRS (a model's ask) -> THEIRS replies ok -> adopt --check -> confirm."""
        self.known(MAIN)
        self.known(THEIRS)
        out, _ = self.ok("project-agents", "check", "ask", self.proj, "--for", "adopt", "--session", THEIRS,
                         "--caller", MAIN, "--json")
        check = json.loads(out)["id"]
        self.ok("project-agents", "check", "reply", check, "ok", "--caller", THEIRS)
        out, _ = self.ok("project-agents", "adopt", THEIRS, "--caller", MAIN, "--check", check)
        got = json.loads(out)["id"]
        self.confirm()
        return got

    def serve_all(self, session_id):
        """Poll and ack every queued message of the session, as its mod does; returns their seqs."""
        seqs = []
        while True:
            out, _ = self.ok("project-agents", "poll", "--session", session_id, "--json")
            inbox = json.loads(out)["inbox"]
            if not inbox:
                return seqs
            seqs.append(inbox[0]["seq"])
            self.ok("project-agents", "poll", "--session", session_id, "--ack", str(inbox[0]["seq"]), "--json")

    def test_seqs_are_not_reused_after_a_release_over_the_live_sequence(self):
        """The live L6 sequence, through the real verbs: check ask, reply, adopt, send, three acks, release, check
        ask again. The second lifetime's seqs all exceed the first's (D15)."""
        got = self.ask_and_adopt()
        with store.lock():
            store.queue_message(THEIRS, {"session_id": MAIN, "agent_id": None, "name": "m"}, "message", "hello")
        first = self.serve_all(THEIRS)
        self.assertEqual(first, [1, 2, 3])
        self.assertEqual(sorted(os.listdir(store.inbox_dir(THEIRS))), [".next"])
        self.ok("project-agents", "release", got, "--all")
        self.assertEqual(os.listdir(store.inbox_dir(THEIRS)), [".next"])
        with open(os.path.join(store.inbox_dir(THEIRS), ".next"), encoding="ascii") as fh:
            self.assertEqual(fh.read(), "4\n")
        self.assertEqual(store.pending_messages(THEIRS), [])
        out, _ = self.ok("project-agents", "check", "ask", self.proj, "--for", "adopt", "--session", THEIRS,
                         "--caller", MAIN, "--json")
        again = store.pending_messages(THEIRS)
        self.assertEqual([(m["seq"], m["kind"]) for m in again], [(4, "check")])
        self.assertGreater(again[0]["seq"], max(first))

    def test_release_of_an_inbox_with_undelivered_messages_keeps_the_counter_past_them(self):
        got = self.adopt()
        self.confirm()
        with store.lock():
            store.queue_message(THEIRS, {"session_id": MAIN, "agent_id": None, "name": "m"}, "message", "second")
        self.ok("project-agents", "release", got, "--all")
        with store.lock():
            msg = store.queue_message(THEIRS, {"session_id": MAIN, "agent_id": None, "name": "m"}, "message", "later")
        self.assertEqual(msg["seq"], 3)    # 1 (adopted) and 2 were queued before the release

    def test_release_ungroups_a_tab_that_had_no_group(self):
        self.put_tabs([self.tabs()[0], self.tab(THEIR_TAB, None)], next_id=3)
        got = self.adopt()
        self.confirm()
        self.assertEqual(self.group_of(THEIR_TAB), "orch: main")
        self.ok("project-agents", "release", got, "--all")
        self.assertIsNone(self.group_of(THEIR_TAB))
        self.assertEqual(self.calls("ctl", "tab", "ungroup"), [["ctl", "tab", "ungroup", "2"]])

    def test_refusals_write_nothing(self):
        self.live(uid(61), self.main)                       # in the caller's own repo
        self.live(uid(62), self.tmp)                        # in no git work tree
        self.live(uid(63), os.path.join(self.proj, ".git"))  # inside the repo, outside its work tree
        self.live(MAIN, self.proj)
        for target in (uid(99), uid(61), uid(62), uid(63), MAIN, "not-a-uuid"):    # uid(99) is not live
            self.refuse(2, "project-agents", "adopt", target, "--caller", MAIN)
        self.refuse(2, "project-agents", "adopt", THEIRS, "--caller", "nope")
        self.refuse(2, "project-agents", "adopt", THEIRS, "--caller", MAIN, "--task", "Bad/Key")
        self.refuse(2, "project-agents", "adopt", "--caller", MAIN)
        self.refuse(2, "project-agents", "adopt", THEIRS, "--self", "--caller", MAIN)
        self.refuse(2, "project-agents", "adopt", "--confirm")
        self.assertEqual(self.records(), {})

    def test_off_refuses_every_form(self):
        self.ok("setting", "set", "project_agents", "off")
        for argv in ((THEIRS, "--caller", MAIN), ("--confirm", "--session", THEIRS), ("--self", "--caller", THEIRS)):
            self.assertIn("project agents are off", self.refuse(2, "project-agents", "adopt", *argv))
        self.assertFalse(os.path.exists(store.root()))

    def test_unknown_session_files_are_refused(self):
        for name in os.listdir(self.sessions):
            os.unlink(os.path.join(self.sessions, name))
        self.assertIn("cannot be read", self.refuse(2, "project-agents", "adopt", THEIRS, "--caller", MAIN))
        self.assertIn("cannot be read", self.adopt_self(code=2))
        self.assertEqual(self.records(), {})

    def test_one_session_in_two_folders_is_refused(self):
        self.live(THEIRS, self.lib, pid=os.getppid())
        self.refuse(2, "project-agents", "adopt", THEIRS, "--caller", MAIN)
        self.assertEqual(self.records(), {})

    def test_a_session_any_record_names_is_refused(self):
        closed = record(1, session_id=THEIRS, state="closed")
        owned = record(2, owners=[owner(uid(70))])
        rooted = record(3, root={"session_id": uid(71), "repo_root": self.lib}, owners=[])
        with store.lock():
            for rec in (closed, owned, rooted):
                store.write_record(rec)
        for sid in (THEIRS, uid(70), uid(71)):
            self.live(sid, self.proj)
            self.assertIn("already named", self.refuse(2, "project-agents", "adopt", sid, "--caller", MAIN))
            self.assertIn("already named", self.adopt_self(sid, code=2))
        self.assertEqual(len(self.records()), 3)

    def test_chain_repos_and_a_taken_pair_are_refused(self):
        self.gone()    # else open of proj offers to adopt it
        a, b = self.chain()    # main -> A (proj) -> B (lib)
        self.live(THEIRS, self.proj)
        sb = self.rec(b)["session_id"]
        third = self.make_repo("third")
        for sid, repo in ((uid(61), self.main), (uid(62), self.proj), (uid(63), third), (uid(64), self.lib)):
            self.live(sid, repo)
        self.refuse(2, "project-agents", "adopt", uid(61), "--caller", sb, "--task", "x")    # the root's repo
        self.refuse(2, "project-agents", "adopt", uid(62), "--caller", sb, "--task", "x")    # an ancestor's repo
        self.assertIn("own repo", self.refuse(2, "project-agents", "adopt", uid(64), "--caller", sb, "--task", "x"))
        err = self.refuse(2, "project-agents", "adopt", THEIRS, "--caller", OTHER_MAIN)    # (proj, general) is A's
        self.assertIn(a, err)
        got = self.adopt(uid(63), caller=sb, repo=third)    # an agent adopts: its chain's root and group
        rec = self.rec(got)
        self.assertEqual((rec["root"]["session_id"], rec["terminal"]["group"], rec["owners"][0]["agent_id"]),
                         (MAIN, "orch: main", b))

    def test_adopted_sessions_do_not_count_toward_the_cap(self):
        self.ok("setting", "set", "project_agents_max", "1")
        self.adopt()
        self.assertEqual(self.open(self.lib)["opened"], "new")


class TestConfirm(AdoptEnv):
    def test_a_report_before_confirm_leaves_the_record_adopting(self):
        """F3: the adopted session's mod reports at a turn's start and confirms on its next poll."""
        got = self.adopt()
        self.known(THEIRS)    # else the question is not sent to its owners (D24)
        at = self.rec(got)["state_at"]
        for args in (("--state", "working"), ("--state", "idle"), ("--user-input",),
                     ("--question", "ask", "--text", "which branch?")):
            self.ok("project-agents", "report", "--session", THEIRS, *args)
        rec = self.rec(got)
        self.assertEqual((rec["state"], rec["state_at"], rec["question"]), ("adopting", at, None))
        self.assertIsNotNone(rec["user_input_at"])
        self.assertEqual([n["kind"] for n in store.read_notices(MAIN)], ["question"])    # still passed on
        self.assertIn("which branch?", self.messages(MAIN)[-1]["text"])
        self.confirm()
        self.assertEqual((self.rec(got)["state"], self.group_of(THEIR_TAB)), ("idle", "orch: main"))
        self.ok("project-agents", "report", "--session", THEIRS, "--state", "working")
        self.assertEqual(self.rec(got)["state"], "working")

    def test_closed_is_still_taken_while_adopting(self):
        got = self.adopt()
        self.ok("project-agents", "report", "--session", THEIRS, "--state", "closed")
        self.assertEqual(self.rec(got)["state"], "closed")

    def test_confirm_refusals_change_nothing(self):
        got = self.adopt()
        before = self.rec(got)
        for tab in ("", "x", "02", "-1", str(2 ** 64), "9"):    # "9" is no tab of this terminal
            self.confirm(tab_id=tab, code=2)
        self.pa_code(2, "adopt", "--confirm", "--session", THEIRS, env={"LUNETERM_INSTANCE": "bad"})
        self.pa_code(2, "adopt", "--confirm", "--session", THEIRS,
                     env={"LUNETERM_INSTANCE": "another-instance-0002"})
        self.confirm(session_id=uid(99), code=2)
        boom = terminal.TerminalError("failed", "tab group", "boom")
        with mock.patch.object(terminal.Luneterm, "tab_group", side_effect=boom):
            self.confirm(code=2)
        self.assertEqual(self.rec(got), before)
        self.assertEqual(self.group_of(THEIR_TAB), "mine")
        self.confirm()
        self.confirm(code=2)    # not adopting any more

    def test_close_of_a_confirmed_adopted_record_passes_any_origin(self):
        got = self.adopt()
        self.confirm()
        self.env["LUNETERM_TAB_ID"] = str(THEIR_TAB)
        err = self.refuse(2, "project-agents", "close", got, "--self")    # nothing served yet
        self.assertIn("served nothing", err)
        self.assertEqual(self.calls("ctl", "tab", "close"), [])
        self.ok("project-agents", "close", got)
        self.assertEqual(self.calls("ctl", "tab", "close"), [["ctl", "tab", "close", "2", "--any-origin"]])


class TestAdoptSelf(AdoptEnv):
    def test_self_then_first_share_sets_the_root_and_groups_the_tab(self):
        got = self.adopt_self()["id"]
        rec = self.rec(got)
        self.assertEqual((rec["origin"], rec["state"], rec["owners"], rec["root"]), ("adopted", "idle", [], None))
        self.assertEqual(rec["terminal"], {"kind": "luneterm", "instance": INSTANCE, "tab_id": THEIR_TAB,
                                           "group": None, "prev_group": "mine", "by_orch": False})
        self.assertEqual(self.calls("ctl", "tab", "group"), [])
        self.assertEqual(self.open(self.proj), {"use": "agent", "id": got})
        rec = self.rec(got)
        self.assertEqual(rec["root"], {"session_id": MAIN, "repo_root": self.main})
        self.assertEqual([o["session_id"] for o in rec["owners"]], [MAIN])
        self.assertEqual(rec["terminal"]["group"], "orch: main")
        self.assertEqual(self.group_of(THEIR_TAB), "orch: main")
        self.open(self.proj, caller=OTHER_MAIN)    # a later share moves nothing
        self.assertEqual(len(self.calls("ctl", "tab", "group")), 1)
        self.assertEqual(self.rec(got)["root"]["session_id"], MAIN)
        self.assertEqual(self.calls("ctl", "tab", "new"), [])
        self.ok("project-agents", "release", got, "--all")
        self.assertEqual(self.group_of(THEIR_TAB), "mine")

    def test_a_failed_regroup_keeps_the_share(self):
        got = self.adopt_self()["id"]
        boom = terminal.TerminalError("failed", "tab group", "boom")
        with mock.patch.object(terminal.Luneterm, "tab_group", side_effect=boom):
            rc, out, err = self.pa("open", self.proj, "--caller", MAIN)
        self.assertEqual((rc, json.loads(out)), (0, {"use": "agent", "id": got}))
        self.assertIn("could not move tab 2", err)
        self.assertEqual(self.rec(got)["root"]["session_id"], MAIN)

    def test_self_refusals(self):
        self.adopt_self(tab_id=9, code=2)    # no such tab
        self.adopt_self(uid(99), code=2)     # the caller is not live
        self.assertEqual(self.records(), {})
        self.open(self.proj, "--new")
        self.assertIn("already has", self.adopt_self(code=2))    # the pair is taken
        self.assertEqual(len(self.records()), 1)


class TestRelease(AdoptEnv):
    def test_owner_removes_only_that_entry(self):
        with store.lock():
            store.write_record(record(1, owners=[owner(MAIN), owner(OTHER_MAIN)]))
        self.refuse(2, "project-agents", "release", aid(1), "--owner", uid(55))
        self.refuse(2, "project-agents", "release", aid(1), "--owner", "x")
        self.ok("project-agents", "release", aid(1), "--owner", MAIN)
        self.assertEqual([o["session_id"] for o in self.rec(aid(1))["owners"]], [OTHER_MAIN])
        self.assertEqual(self.calls("ctl"), [])

    def test_release_arguments(self):
        with store.lock():
            store.write_record(record(1))    # opened, not adopted
        self.assertIn("not adopted", self.refuse(2, "project-agents", "release", aid(1), "--all"))
        self.assertIsNotNone(self.rec(aid(1)))
        self.assertNotEqual(self.pa_exit("release", aid(1)), 0)
        self.assertNotEqual(self.pa_exit("release", aid(1), "--all", "--owner", MAIN), 0)
        self.refuse(2, "project-agents", "release", "nope", "--all")

    def pa_exit(self, *argv):
        try:
            return self.pa(*argv)[0]
        except SystemExit as exc:
            return exc.code

    def test_a_tab_that_cannot_be_moved_back_changes_nothing(self):
        got = self.adopt()
        self.confirm()
        before = self.rec(got)
        boom = terminal.TerminalError("failed", "tab group", "boom")
        with mock.patch.object(terminal.Luneterm, "tab_group", side_effect=boom):
            self.refuse(2, "project-agents", "release", got, "--all")
        self.assertEqual(self.rec(got), before)
        self.assertEqual(len(self.messages(THEIRS)), 1)
        self.assertEqual(self.messages(MAIN), [])
        bad = self.tabs()
        del bad[1]["title"]    # listed, but unreadable: never acted on
        self.put_tabs(bad, next_id=3)
        self.refuse(2, "project-agents", "release", got, "--all")
        self.assertEqual(self.rec(got), before)

    def test_a_tab_that_is_not_listed_is_skipped(self):
        got = self.adopt()
        self.confirm()
        self.put_tabs([self.tabs()[0]], next_id=3)
        self.ok("project-agents", "release", got, "--all")
        self.assertIsNone(self.rec(got))
        self.assertEqual(len(self.calls("ctl", "tab", "group")), 1)    # the confirm's

    def test_an_unconfirmed_record_is_released_without_the_terminal(self):
        got = self.adopt()
        self.ok("setting", "set", "project_agents", "off")    # release works while off
        self.ok("project-agents", "release", got, "--all")
        self.assertIsNone(self.rec(got))
        self.assertEqual(self.calls("ctl"), [])
        self.assertEqual([n["kind"] for n in store.read_notices(MAIN)], ["held"])    # the adopted message's sender


if __name__ == "__main__":
    unittest.main()
