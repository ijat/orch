"""orch project-agents send and poll (roadmap C2 "Messages", "Permission classes", twins): the pair rule, the class
rule, one message at a time. Hand-made records, mode files written by the hooks' own writer and scratch session files;
the reopen case runs against temp repos and the fake `luneterm`."""
import json
import os
import unittest
from unittest import mock

from pa_testbase import PABase, aid, owner, record, uid
from test_project_agents import Env

from orchlib import pa_check, pa_gate, sessionfacts
from orchlib import pa_store as store

MAIN = uid(1)
OTHER_MAIN = uid(2)
A, B, C = uid(1001), uid(1002), uid(1003)    # record(n)'s session id is uid(1000 + n)


def agent_owner(n):
    return owner(uid(1000 + n), agent_id=aid(n))


class Inbox(object):
    """Helpers for any PABase subclass."""

    def put(self, *records):
        with store.lock():
            for rec in records:
                store.write_record(rec)

    def tree(self):
        """main -> A -> B -> C, each owned by the one above; D owned by main."""
        self.put(record(1), record(2, owners=[agent_owner(1)]), record(3, owners=[agent_owner(2)]), record(4))

    def mode(self, session_id, mode="default"):
        pa_gate.note_mode({"session_id": session_id, "permission_mode": mode})
        self.assertTrue(os.path.isfile(store.mode_path(session_id)))

    def modes(self, *session_ids):
        for session_id in session_ids:
            self.mode(session_id)

    def send(self, to, caller, text="hello", code=0, known=True):
        """`known`: write the caller's mode first when it has none (an unknown sender queues nothing, D24)."""
        if code == 0 and known and store.session_class(caller) is None:
            self.mode(caller)
        rc, out, err = self.run_orch("project-agents", "send", to, "--text", text, "--caller", caller)
        self.assertEqual(rc, code, "send %s: %s%s" % (to, out, err))
        return json.loads(out) if rc == 0 else err

    def poll(self, session_id, *args):
        """`poll --json` without `self` and `mode` (the fields have their own tests)."""
        out = json.loads(self.ok("project-agents", "poll", "--session", session_id, "--json", *args)[0])
        out.pop("self")
        out.pop("mode")
        return out

    def stamp(self, receiver, seq, cls):
        """Make queued message `seq` carry sender class `cls`, as one written before D24 does."""
        path = os.path.join(store.inbox_dir(receiver), "%d.json" % seq)
        with open(path, encoding="utf-8") as fh:
            msg = json.load(fh)
        msg["from"]["class"] = cls
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(msg, fh)

    def inbox_files(self):
        base = os.path.join(store.root(), "inbox")
        found = []
        for folder, _, names in os.walk(base):
            found += [os.path.relpath(os.path.join(folder, n), base) for n in names]
        return sorted(found)

    def kinds(self, root_session_id):
        return [n["kind"] for n in store.read_notices(root_session_id)]


class Hand(Inbox, PABase):
    pass


class TestPair(Hand):
    def test_main_and_its_agent_both_ways(self):
        self.tree()
        got = self.send(aid(1), MAIN, "down")
        self.assertEqual(got, {"queued": True, "seq": 1, "state": "idle"})
        self.assertEqual(self.send(MAIN, A, "up"), {"queued": True, "seq": 1, "state": "main"})
        self.assertEqual(self.send(A, MAIN, "by session id")["seq"], 2)

    def test_a_main_session_that_is_not_running_is_said(self):
        """It still queues (the session may be resumed), but the sender hears that nobody reads it now."""
        self.put(record(1, owners=[owner(MAIN), owner(OTHER_MAIN)]))
        self.mode(A)

        def said(*live, state=sessionfacts.OK):
            entries = tuple(sessionfacts.Entry(40 + i, s, "/tmp/x", "") for i, s in enumerate(live))
            with mock.patch.object(sessionfacts, "read", return_value=sessionfacts.Facts(state, entries, frozenset())):
                rc, out, err = self.run_orch("project-agents", "send", MAIN, "--text", "up", "--caller", A)
            self.assertEqual((rc, json.loads(out)["queued"]), (0, True))
            return err
        self.assertEqual(said(MAIN, A), "")
        self.assertEqual(said(state=sessionfacts.UNKNOWN), "")
        err = said(A)
        self.assertIn("main session %s is not running" % MAIN, err)
        self.assertNotIn(OTHER_MAIN, err)
        self.assertIn("your owners that are running: %s" % OTHER_MAIN, said(A, OTHER_MAIN))

    def test_a_root_reaches_every_agent_below_and_is_reached(self):
        self.tree()
        self.send(aid(3), MAIN)    # main -> A -> B -> C: main is C's root
        self.send(MAIN, C)

    def test_agents_pair_by_direct_ownership_only(self):
        self.tree()
        self.send(aid(2), A)    # A owns B
        self.send(aid(1), B)    # and B answers its owner
        self.send(aid(3), B)
        for to, caller in ((aid(3), A), (aid(1), C), (aid(4), A), (aid(2), uid(1004))):
            self.send(to, caller, code=5)

    def test_a_rootless_agent_that_is_a_root_still_needs_direct_ownership(self):
        top = record(1, origin="adopted", owners=[], root=None)
        child = record(2, owners=[agent_owner(1)], root={"session_id": A, "repo_root": "/tmp/x/repo1"})
        grandchild = record(3, owners=[agent_owner(2)], root={"session_id": A, "repo_root": "/tmp/x/repo1"})
        self.put(top, child, grandchild)
        self.send(aid(2), A)
        self.send(aid(3), A, code=5)

    def test_outside_a_pair_exits_5_and_writes_nothing(self):
        self.tree()
        for to, caller in ((aid(1), OTHER_MAIN), (OTHER_MAIN, A), (OTHER_MAIN, MAIN), (aid(99), MAIN),
                           (A, A), (MAIN, MAIN), (uid(99), MAIN)):
            self.assertIn("SendMessage", self.send(to, caller, code=5))
        self.assertEqual(self.inbox_files(), [])

    def test_an_owner_entry_of_a_released_agent_pairs_nobody(self):
        # B's owner entry names agent pa-…1, whose record is gone: its session is a plain one now
        self.put(record(2, owners=[agent_owner(1)]))
        self.send(aid(2), A, code=5)
        self.send(A, B, code=5)

    def test_send_refusals(self):
        self.tree()
        big = os.path.join(self.tmp, "big")
        with open(big, "wb") as fh:
            fh.write(b"x" * (64 * 1024 + 1))
        bad = os.path.join(self.tmp, "bad")
        with open(bad, "wb") as fh:
            fh.write(b"\xff")
        for argv in ((aid(1), "--file", big, "--caller", MAIN), (aid(1), "--file", bad, "--caller", MAIN),
                     (aid(1), "--file", big + "-missing", "--caller", MAIN),
                     (aid(1), "--text", "x" * (64 * 1024 + 1), "--caller", MAIN),
                     (aid(1), "--text", "\udcff", "--caller", MAIN), ("../x", "--text", "t", "--caller", MAIN),
                     (aid(1), "--text", "t", "--caller", "nope")):
            self.refuse(2, "project-agents", "send", *argv)
        self.ok("setting", "set", "project_agents", "off")
        self.assertIn("project agents are off", self.send(aid(1), MAIN, code=2))
        self.assertEqual(self.inbox_files(), [])

    def test_the_message_has_the_contract_shape(self):
        self.tree()
        self.mode(MAIN, "bypassPermissions")
        path = os.path.join(self.tmp, "text")
        with open(path, "wb") as fh:
            fh.write("x".encode("utf-8") * (64 * 1024))
        self.ok("project-agents", "send", aid(1), "--file", path, "--caller", MAIN)
        self.send(aid(2), A, "from an agent")
        with open(os.path.join(store.inbox_dir(A), "1.json"), encoding="utf-8") as fh:
            msg = json.load(fh)
        self.assertEqual(sorted(msg), ["at", "from", "kind", "seq", "text", "v"])
        self.assertEqual((msg["v"], msg["seq"], msg["kind"], len(msg["text"])), (1, 1, "message", 64 * 1024))
        self.assertEqual(msg["from"], {"session_id": MAIN, "agent_id": None, "name": "main session",
                                       "class": "bypassing"})
        self.assertEqual(store.pending_messages(B)[0]["from"],
                         {"session_id": A, "agent_id": aid(1), "name": "repo1: general", "class": "prompting"})


class TestUnknownSender(Hand):
    def test_an_unknown_sender_queues_nothing(self):
        """D24: nothing is queued that the read side could never hand out."""
        self.tree()
        err = self.send(aid(1), MAIN, code=2, known=False)
        self.assertIn("permission mode is not known to orch yet", err)
        self.assertEqual(self.inbox_files(), [])
        self.send(aid(1), MAIN)    # its mode is known now
        self.assertEqual(len(store.pending_messages(A)), 1)


class TestPollSelf(Hand):
    def poll_all(self, session_id, *args):
        return json.loads(self.ok("project-agents", "poll", "--session", session_id, "--json", *args)[0])

    def test_a_main_session_has_no_self(self):
        self.tree()
        self.assertIsNone(self.poll_all(MAIN)["self"])
        self.assertEqual(sorted(self.poll_all(A)), ["held", "inbox", "mode", "notices", "self"])

    def test_mode_is_the_mode_file_as_poll_read_it(self):
        """S1: the mod lets another session's text in only when `mode` is what the engine reported; a name outside the
        class map, or no file, reads null."""
        self.tree()
        self.assertIsNone(self.poll_all(A)["mode"])
        self.mode(A, "bypassPermissions")
        got = self.poll_all(A)
        self.assertEqual((got["mode"], got["self"]["class"]), ("bypassPermissions", "bypassing"))
        self.mode(A, "auto")
        self.assertEqual(self.poll_all(A)["mode"], "auto")
        with open(store.mode_path(A), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("dontAsk\n")
        got = self.poll_all(A)
        self.assertEqual((got["mode"], got["self"]["class"]), (None, None))

    def test_the_own_record_as_registry_facts(self):
        self.put(record(1, owners=[owner(MAIN), owner(OTHER_MAIN)]),
                 record(2, owners=[agent_owner(1)], state="working"))
        got = self.poll_all(A)["self"]
        self.assertEqual(sorted(got), ["busy", "class", "id", "origin", "owners", "served", "shown", "state", "task"])
        self.assertEqual((got["id"], got["state"], got["shown"], got["origin"]), (aid(1), "idle", "idle", "opened"))
        self.assertEqual(got["owners"], [{"session_id": MAIN, "agent_id": None},
                                         {"session_id": OTHER_MAIN, "agent_id": None}])
        self.assertEqual((got["task"], got["class"], got["served"]), (False, None, False))
        self.assertTrue(got["busy"])    # B, owned by A, is working
        self.assertFalse(self.poll_all(B)["self"]["busy"])

    def test_a_held_descendant_is_busy_below(self):
        """D21, the L9 replay: main -> A -> B -> C. B idle with `background` true holds A's `busy`; held at depth 2
        does too; a closed record's stale flag does not."""
        self.tree()
        self.assertFalse(self.poll_all(A)["self"]["busy"])
        self.put(record(2, owners=[agent_owner(1)], background=True))
        self.assertTrue(self.poll_all(A)["self"]["busy"])    # fails on the old code: false
        self.assertFalse(self.poll_all(B)["self"]["busy"])    # C, below B, is not held
        self.put(record(2, owners=[agent_owner(1)], background=False))
        self.assertFalse(self.poll_all(A)["self"]["busy"])
        self.put(record(2, owners=[agent_owner(1)]))    # no flag
        self.assertFalse(self.poll_all(A)["self"]["busy"])
        self.put(record(3, owners=[agent_owner(2)], background=True))    # held at depth 2
        self.assertTrue(self.poll_all(A)["self"]["busy"])
        self.assertTrue(self.poll_all(B)["self"]["busy"])
        self.put(record(3, owners=[agent_owner(2)], state="closed", background=True))
        self.assertFalse(self.poll_all(A)["self"]["busy"])

    def test_task_class_and_served(self):
        self.tree()
        self.modes(MAIN, A)
        self.mode(A, "bypassPermissions")
        self.mode(MAIN, "bypassPermissions")
        with store.lock():
            store.write_task(aid(1), "do it", MAIN)
        got = self.poll_all(A)["self"]
        self.assertEqual((got["task"], got["class"], got["served"]), (True, "bypassing", False))
        with store.lock():
            store.remove_file(store.task_path(aid(1)))
        self.assertFalse(self.poll_all(A)["self"]["task"])
        self.send(aid(1), MAIN)
        self.assertEqual([m["seq"] for m in self.poll(A)["inbox"]], [1])
        self.assertFalse(self.poll_all(A)["self"]["served"])    # handed out, not yet acked
        self.assertTrue(self.poll_all(A, "--ack", "1")["self"]["served"])

    def test_a_task_that_is_no_regular_file_still_counts(self):
        self.tree()
        os.makedirs(store.task_path(aid(1)))
        self.assertTrue(self.poll_all(A)["self"]["task"])

    def test_self_is_there_under_a_twin_and_for_a_closed_record(self):
        self.put(record(1), record(2, state="closed"))
        for pid in (os.getpid(), os.getppid()):
            path = os.path.join(self.usage_home, "sessions", "%d.json" % pid)
            with open(path, "w", encoding="utf-8", newline="\n") as fh:
                json.dump({"pid": pid, "sessionId": A, "cwd": self.tmp}, fh)
        got = self.poll_all(A)
        self.assertEqual((got["inbox"], got["self"]["id"]), ([], aid(1)))
        got = self.poll_all(B)
        self.assertEqual((got["inbox"], got["held"], got["self"]["state"]), ([], [], "closed"))


class TestPoll(Hand):
    def test_one_message_until_acked(self):
        self.tree()
        self.modes(MAIN, A)
        for text in ("one", "two"):
            self.send(aid(1), MAIN, text)
        first = self.poll(A)
        self.assertEqual([m["text"] for m in first["inbox"]], ["one"])
        self.assertEqual((first["held"], first["notices"]), ([], []))
        self.assertNotIn("sessions", first)
        self.assertEqual(self.poll(A), first)    # at least once: the same again
        self.assertIn("ack in order", self.refuse(2, "project-agents", "poll", "--session", A, "--ack", "2", "--json"))
        self.assertEqual(len(store.pending_messages(A)), 2)
        self.assertIsNone(store.load_record(aid(1))["served_at"])
        self.assertEqual([m["text"] for m in self.poll(A, "--ack", "1")["inbox"]], ["two"])
        self.assertIsNotNone(store.load_record(aid(1))["served_at"])
        self.assertEqual([m["seq"] for m in self.poll(A, "--ack", "1")["inbox"]], [2])    # a missing seq: no-op
        self.assertEqual(self.poll(A, "--ack", "2")["inbox"], [])
        self.assertEqual(self.poll(A, "--ack", "7")["inbox"], [])
        self.assertEqual(self.send(aid(1), MAIN)["seq"], 3)    # never reused

    def test_a_poll_with_no_due_check_of_its_own_takes_no_extra_lock(self):
        """M4 step 2: poll settles only the polling session's own due checks, and takes the lock only for one."""
        self.tree()
        self.modes(MAIN, A)

        def check(n, by, unknown):
            return {"v": 1, "id": "ck-%012x" % n, "by": by, "repo": self.tmp, "action": "merge",
                    "target": {"branch": "feat"}, "unknown": unknown, "affected": [], "blockers": [],
                    "asked": [{"session_id": A, "at": store.timestamp(), "reply": None, "reply_at": None}],
                    "state": "open", "created": store.timestamp(), "decided_at": None, "overridden_at": None,
                    "overridden_by": None}
        with store.lock():
            pa_check.write_check(check(1, MAIN, []))                                      # MAIN's, not due
            pa_check.write_check(check(2, OTHER_MAIN, [{"kind": "git", "id": "", "why": "x"}]))    # due, not MAIN's
        with mock.patch.object(store, "lock", side_effect=AssertionError("lock taken")):
            self.assertEqual(self.poll(MAIN)["inbox"], [])
        self.assertEqual([pa_check.read_check("ck-%012x" % n)["state"] for n in (1, 2)], ["open", "open"])

    def test_served_at_follows_message_and_task_only(self):
        self.tree()
        self.modes(MAIN, A)    # one class at both ends: an ack takes only what poll hands out
        sender = {"session_id": MAIN, "agent_id": None, "name": "m"}
        with store.lock():
            for kind in ("adopted", "task"):
                store.queue_message(A, sender, kind, "t")
        self.poll(A, "--ack", "1")
        self.assertIsNone(store.load_record(aid(1))["served_at"])
        self.poll(A, "--ack", "2")
        self.assertIsNotNone(store.load_record(aid(1))["served_at"])

    def test_different_classes_hold_notify_once_and_release(self):
        self.tree()
        self.mode(MAIN, "bypassPermissions")
        self.mode(A, "auto")
        self.send(aid(1), MAIN, "one")
        self.mode(MAIN, "plan")
        self.send(aid(1), MAIN, "two")    # same class as A, behind a held one: it gets through (Q26)
        for _ in range(2):
            got = self.poll(A)
            self.assertEqual([m["text"] for m in got["inbox"]], ["two"])
            held = got["held"]
            self.assertEqual([(h["seq"], h["from"], h["reason"]) for h in held],
                             [(1, {"name": "main session", "session_id": MAIN}, "class")])
            with open(os.path.join(store.inbox_dir(A), "1.json"), encoding="utf-8") as fh:
                self.assertEqual(held[0]["at"], json.load(fh)["at"])    # the identity the mod keys its held line by (D16)
        self.assertEqual(self.kinds(MAIN), ["held"])    # main is the root of both ends: once
        notice = store.read_notices(MAIN)[0]
        self.assertEqual((notice["agent"], notice["name"]), (aid(1), "repo1: general"))
        self.assertIn("message 1 held, permission classes differ", notice["text"])
        got = self.poll(A, "--ack", "2")
        self.assertEqual((got["inbox"], [h["seq"] for h in got["held"]]), ([], [1]))
        self.mode(A, "bypassPermissions")    # the receiver's class now matches the held message's
        self.assertEqual([m["text"] for m in self.poll(A)["inbox"]], ["one"])

    def test_a_held_message_never_blocks_a_later_one(self):
        self.tree()
        self.mode(A)
        self.mode(MAIN, "bypassPermissions")
        self.send(aid(1), MAIN, "held one")
        self.send(aid(1), MAIN, "held two")
        self.mode(MAIN)
        for text in ("three", "four"):
            self.send(aid(1), MAIN, text)
        self.mode(MAIN, "bypassPermissions")
        self.send(aid(1), MAIN, "held five")
        got = self.poll(A)
        self.assertEqual(([m["seq"] for m in got["inbox"]], [h["seq"] for h in got["held"]]), ([3], [1, 2, 5]))
        self.assertIn("ack in order", self.refuse(2, "project-agents", "poll", "--session", A, "--ack", "4", "--json"))
        self.assertEqual([m["text"] for m in self.poll(A)["inbox"]], ["three"])    # unacked: the same again
        self.assertEqual([m["text"] for m in self.poll(A, "--ack", "3")["inbox"]], ["four"])
        got = self.poll(A, "--ack", "4")
        self.assertEqual((got["inbox"], [h["seq"] for h in got["held"]]), ([], [1, 2, 5]))
        self.assertEqual([m["seq"] for m in store.pending_messages(A)], [1, 2, 5])
        held = [n["text"] for n in store.read_notices(MAIN)]    # one per held message, once over four polls
        self.assertEqual([t.split(",")[0] for t in held], ["message 1 held", "message 2 held", "message 5 held"])

    def test_an_ack_never_deletes_a_held_message(self):
        self.tree()
        self.mode(A)
        self.mode(MAIN, "bypassPermissions")
        self.send(aid(1), MAIN)
        rc, out, err = self.run_orch("project-agents", "poll", "--session", A, "--ack", "1", "--json")
        self.assertEqual(rc, 0, err)
        self.assertIn("message 1 is held now", err)
        self.assertEqual(([h["seq"] for h in json.loads(out)["held"]], len(store.pending_messages(A))), ([1], 1))
        self.assertIsNone(store.load_record(aid(1))["served_at"])

    def test_a_mode_change_between_poll_and_ack(self):
        self.tree()
        self.mode(A)
        self.mode(MAIN)
        self.send(aid(1), MAIN, "prompting")
        self.mode(MAIN, "bypassPermissions")
        self.send(aid(1), MAIN, "bypassing")
        self.assertEqual([m["seq"] for m in self.poll(A)["inbox"]], [1])    # handed out
        self.mode(A, "bypassPermissions")    # before its ack
        got = self.poll(A, "--ack", "1")    # 1 is held now: not deleted, it comes again
        self.assertEqual(([m["seq"] for m in got["inbox"]], [h["seq"] for h in got["held"]]), ([2], [1]))
        self.assertEqual([m["seq"] for m in store.pending_messages(A)], [1, 2])
        self.assertEqual(self.poll(A, "--ack", "2")["inbox"], [])
        self.mode(A)
        self.assertEqual([m["text"] for m in self.poll(A)["inbox"]], ["prompting"])    # at least once
        self.assertEqual(self.poll(A, "--ack", "1"), {"inbox": [], "notices": [], "held": []})
        self.assertEqual(store.pending_messages(A), [])

    def test_unknown_receiver_class_holds_until_its_mode_is_written(self):
        self.tree()
        self.mode(MAIN)
        self.send(aid(1), MAIN)
        got = self.poll(A)
        self.assertEqual((got["inbox"], got["held"][0]["reason"]), ([], "class-unknown"))
        self.poll(A)
        self.assertEqual(self.kinds(MAIN), ["held"])
        self.mode(A, "dontAsk")    # no class either
        self.assertEqual(self.poll(A)["held"][0]["reason"], "class-unknown")
        self.mode(A, "acceptEdits")
        self.assertEqual(len(self.poll(A)["inbox"]), 1)

    def test_an_unknown_sender_class_stays_held(self):
        self.tree()
        self.send(aid(1), MAIN)
        self.stamp(A, 1, "unknown")    # the sender's mode was not known when it was written
        self.modes(MAIN, A)
        got = self.poll(A)
        self.assertEqual((got["inbox"], got["held"][0]["reason"]), ([], "class-unknown"))
        self.assertEqual(self.poll(A, "--ack", "1")["held"][0]["seq"], 1)    # never handed out, so never acked
        self.send(aid(1), MAIN)    # the sender's mode is known now: this one gets past it
        self.assertEqual([m["seq"] for m in self.poll(A)["inbox"]], [2])

    def test_two_unknown_classes_are_not_equal(self):
        self.tree()
        self.send(aid(1), MAIN)
        self.stamp(A, 1, "unknown")
        self.assertEqual(self.poll(A)["inbox"], [])

    def test_held_notices_go_to_the_roots_of_both_ends(self):
        shared = record(1, owners=[owner(MAIN), owner(OTHER_MAIN, since="2026-03-02T10:00:00Z")])
        other = record(2, owners=[owner(uid(3)), agent_owner(1)])
        self.put(shared, other)
        self.mode(A)
        self.mode(B, "bypassPermissions")
        self.send(aid(1), B)    # B answers its owner A; only B's chain reaches uid(3), only A's reaches the others
        got = self.poll(A)
        self.assertEqual(got["held"][0]["reason"], "class")
        for root in (MAIN, OTHER_MAIN, uid(3)):
            self.assertEqual(self.kinds(root), ["held"], root)
        self.assertEqual(self.kinds(A), [])

    def test_a_main_receiver_sees_its_notices(self):
        self.tree()
        self.mode(MAIN)
        self.mode(A, "bypassPermissions")
        self.send(MAIN, A)
        got = self.poll(MAIN)
        self.assertEqual([n["kind"] for n in got["notices"]], ["held"])
        self.assertEqual(got["held"][0]["from"], {"name": "repo1: general", "session_id": A})

    def test_a_closed_receiver_gets_nothing(self):
        self.put(record(1, state="closed"))
        self.modes(MAIN, A)
        self.assertEqual(self.send(aid(1), MAIN), {"queued": True, "seq": 1, "state": "closed"})
        got = self.poll(A)
        self.assertEqual((got["inbox"], got["held"]), ([], []))
        self.poll(A, "--ack", "1")
        self.assertEqual(len(store.pending_messages(A)), 1)

    def test_a_twin_gets_nothing(self):
        self.tree()
        self.modes(MAIN, A)
        self.send(aid(1), MAIN)
        for pid in (os.getpid(), os.getppid()):
            path = os.path.join(self.usage_home, "sessions", "%d.json" % pid)
            with open(path, "w", encoding="utf-8", newline="\n") as fh:
                json.dump({"pid": pid, "sessionId": A, "cwd": self.tmp}, fh)
        for _ in range(2):
            got = self.poll(A)
            self.assertEqual(got["inbox"], [])
            self.assertEqual([(h["seq"], h["from"], h["reason"]) for h in got["held"]],
                             [(1, {"name": "main session", "session_id": MAIN}, "twin")])
        self.assertEqual(self.kinds(MAIN), ["twin"])
        self.assertEqual(store.read_notices(MAIN)[0]["agent"], aid(1))
        self.assertEqual(self.kinds(A), [])
        self.poll(A, "--ack", "1")    # nothing was handed out, so nothing is acked
        self.assertEqual(len(store.pending_messages(A)), 1)

    def test_unknown_session_files_are_said_and_do_not_hold(self):
        self.tree()
        self.modes(MAIN, A)
        self.send(aid(1), MAIN)
        folder = os.path.join(self.usage_home, "sessions")
        for name in os.listdir(folder):
            os.unlink(os.path.join(folder, name))
        got = self.poll(A)
        self.assertEqual((got["sessions"], len(got["inbox"])), ("unknown", 1))

    def test_bad_session_and_off(self):
        for bad in ("nope", "../x", ""):
            self.refuse(2, "project-agents", "poll", "--session", bad, "--json")
        self.assertFalse(os.path.exists(os.path.join(store.root(), "inbox")))
        self.ok("setting", "set", "project_agents", "off")    # what was queued can still be read
        self.assertEqual(self.poll(MAIN), {"inbox": [], "notices": [], "held": []})

    def test_a_file_that_is_no_message_is_left_out(self):
        self.tree()
        self.modes(MAIN, A)
        self.send(aid(1), MAIN, "real")
        folder = store.inbox_dir(A)
        with open(os.path.join(folder, "1.json"), encoding="utf-8") as fh:
            good = json.load(fh)
        bad = {"2": "{", "3": json.dumps(dict(good, seq=9)), "4": json.dumps(dict(good, seq=4, kind="order")),
               "5": json.dumps(dict(good, seq=5, text=7)), "6": json.dumps(dict(good, seq=6, **{"from": "me"})),
               "²": "x"}    # a digit to str.isdigit, not to int()
        for stem, body in bad.items():
            with open(os.path.join(folder, stem + ".json"), "w", encoding="utf-8", newline="\n") as fh:
                fh.write(body)
        os.mkdir(os.path.join(folder, "7.json"))
        self.assertEqual([m["seq"] for m in store.pending_messages(A)], [1])
        self.assertEqual(self.send(aid(1), MAIN)["seq"], 8)
        self.assertEqual([m["text"] for m in self.poll(A)["inbox"]], ["real"])

    def test_an_odd_class_in_a_file_is_unknown(self):
        self.tree()
        self.modes(A, MAIN)
        with store.lock():
            msg = store.queue_message(A, {"session_id": MAIN, "agent_id": None, "name": "m"}, "message", "t")
        msg["from"]["class"] = ["prompting"]
        with open(os.path.join(store.inbox_dir(A), "1.json"), "w", encoding="utf-8", newline="\n") as fh:
            json.dump(msg, fh)
        self.assertEqual(self.poll(A)["held"][0]["reason"], "class-unknown")


class TestReopen(Inbox, Env):
    def test_a_message_to_a_closed_agent_is_delivered_after_a_reopen(self):
        a = self.open(self.proj)["id"]
        sid = self.rec(a)["session_id"]
        self.modes(MAIN, sid)
        self.ok("project-agents", "close", a, *self.stop_check(a))    # a starting agent: a plain close is a stop (S1)
        self.assertEqual(self.send(a, MAIN, "later"), {"queued": True, "seq": 1, "state": "closed"})
        self.assertEqual(self.poll(sid)["inbox"], [])
        self.assertEqual(self.open(self.proj)["opened"], "reopened")
        self.assertEqual([m["text"] for m in self.poll(sid)["inbox"]], ["later"])


if __name__ == "__main__":
    unittest.main()
