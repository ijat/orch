"""Clash checks (roadmap C5 as amended in revision 6, plan M4 step 2): the check record, `check ask|reply|list|override`,
settlement (D5), the asker's settlement in `poll`, consume() and the pane's route. Real git repos, scratch session files
with liveness mocked (test_pa_clash.Facts), mode files written by the hooks' own writer, and one clock: pa_store.timestamp
is patched, so every time the code reads is the test's."""
import datetime
import json
import os
import subprocess
import sys
import unittest
from unittest import mock

from pa_testbase import aid, record, uid
from test_pa_clash import Facts

from orchlib import pa_check, pa_gate
from orchlib import pa_store as store
from orchlib.paths import OrchError

ASKER, S1, S2, PANE = uid(30), uid(31), uid(32), uid(33)
T0 = 1795600800.0    # 2026-11-25T10:00:00Z
LAUNCHER = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                        "plugin", "bin", "orch")


def stamp(t):
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime(store.TIME_FORMAT)


class CheckBase(Facts):
    def setUp(self):
        super().setUp()
        self.t = T0
        patcher = mock.patch.object(store, "timestamp", lambda: stamp(self.t))
        patcher.start()
        self.addCleanup(patcher.stop)

    def mode(self, session_id, mode="default"):
        pa_gate.note_mode({"session_id": session_id, "permission_mode": mode})

    def merge_scene(self, *sessions):
        """Branch feat to merge; each of `sessions` live in the main checkout (so affected); the asker's mode known."""
        self.feat = self.worktree("feat")
        self.commit(self.feat, "f1.txt")
        for n, sid in enumerate(sessions):
            self.session(sid, self.repo, "worker %d" % (n + 1))
            self.mode(sid)
        self.session(ASKER, self.repo, "asker")    # left out of its own check; session files exist
        self.mode(ASKER)

    def ask(self, action="merge", flag="--branch", value="feat", caller=ASKER, code=0):
        rc, out, err = self.run_orch("project-agents", "check", "ask", self.repo, "--for", action, flag, value,
                                     "--caller", caller, "--json")
        self.assertEqual(rc, code, "%s%s" % (out, err))
        return json.loads(out) if rc == 0 else err

    def reply(self, check_id, word, caller, code=0):
        rc, out, err = self.run_orch("project-agents", "check", "reply", check_id, word, "--caller", caller)
        self.assertEqual(rc, code, "%s%s" % (out, err))
        return json.loads(out) if rc == 0 else err

    def override(self, check_id, caller=ASKER, code=0):
        rc, out, err = self.run_orch("project-agents", "check", "override", check_id, "--caller", caller)
        self.assertEqual(rc, code, "%s%s" % (out, err))
        return json.loads(out) if rc == 0 else err

    def listed(self, *args):
        return json.loads(self.ok("project-agents", "check", "list", "--json", *args)[0])

    def poll(self, session_id):
        return json.loads(self.ok("project-agents", "poll", "--session", session_id, "--json")[0])

    def stored(self, check_id):
        return pa_check.read_check(check_id)

    def messages(self, session_id, kind=None):
        return [m for m in store.pending_messages(session_id) if kind in (None, m["kind"])]

    def consume(self, check_id, action="merge", target=None):
        with store.lock():
            return pa_check.consume(check_id, self.repo, action, target or {"branch": "feat"})


class Settlement(CheckBase):
    def test_nobody_affected_is_clear_at_once_with_no_message_and_no_notice(self):
        self.merge_scene()
        got = self.ask()
        self.assertEqual(got["state"], "clear")
        self.assertEqual(got["asked"], [])
        self.assertEqual(got["decided_at"], stamp(T0))
        self.assertEqual(got["target"], {"branch": "feat"})
        self.assertFalse(os.path.exists(os.path.join(store.root(), "inbox")))
        self.assertEqual(store.read_notices(ASKER), [])
        self.assertEqual(self.stored(got["id"]), got)
        self.assertRegex(got["id"], r"^ck-[0-9a-f]{12}$")

    def test_two_asked_both_ok_is_clear_with_exactly_one_result(self):
        self.merge_scene(S1, S2)
        got = self.ask()
        self.assertEqual(got["state"], "open")
        self.assertEqual(sorted(a["session_id"] for a in got["asked"]), [S1, S2])
        self.assertEqual(len(self.messages(S1, "check")), 1)
        self.assertEqual(len(self.messages(S2, "check")), 1)
        (notice,) = store.read_notices(ASKER)
        self.assertEqual(notice["kind"], "check")
        self.assertIn("asked 2 session(s) before merge branch feat", notice["text"])
        self.assertEqual(self.reply(got["id"], "ok", S1), {"id": got["id"], "state": "open"})
        self.assertEqual(self.messages(ASKER), [])
        self.assertEqual(self.reply(got["id"], "ok", S2), {"id": got["id"], "state": "clear"})
        (result,) = self.messages(ASKER)
        self.assertEqual(result["kind"], "check-result")
        self.assertEqual(result["text"], "Clash check %s for merge branch feat in %s: clear." % (got["id"], self.repo))
        self.listed()
        self.poll(ASKER)
        self.assertEqual(len(self.messages(ASKER)), 1)

    def test_one_wait_is_clash_at_once_and_a_later_ok_is_refused(self):
        self.merge_scene(S1, S2)
        got = self.ask()
        self.assertEqual(self.reply(got["id"], "wait", S1)["state"], "clash")
        (result,) = self.messages(ASKER)
        self.assertIn(": clash. worker 1: wait; worker 2: no answer. Ask your user", result["text"])
        self.assertIn('override with "orch project-agents check override %s"' % got["id"], result["text"])
        self.assertIn("check", [n["kind"] for n in store.read_notices(ASKER)][1:])    # the clash notice too
        err = self.reply(got["id"], "ok", S2, code=2)
        self.assertIn("is clash; nothing recorded", err)
        self.assertEqual(sorted((a["session_id"], a["reply"]) for a in self.stored(got["id"])["asked"]),
                         [(S1, "wait"), (S2, None)])
        self.assertEqual(len(self.messages(ASKER)), 1)

    def test_no_answer_is_clash_on_the_askers_poll_handed_out_in_that_poll(self):
        self.merge_scene(S1)
        got = self.ask()
        self.t = T0 + 299
        self.assertEqual(self.poll(ASKER)["inbox"], [])
        self.assertEqual(self.stored(got["id"])["state"], "open")
        self.t = T0 + 301
        out = self.poll(ASKER)
        self.assertEqual([m["kind"] for m in out["inbox"]], ["check-result"])
        self.assertIn("worker 1: no answer", out["inbox"][0]["text"])
        self.assertEqual(self.stored(got["id"])["state"], "clash")
        self.assertEqual(self.stored(got["id"])["decided_at"], stamp(T0 + 301))
        self.poll(ASKER)
        self.assertEqual(len(self.messages(ASKER)), 1)

    def test_no_answer_through_check_list(self):
        self.merge_scene(S1)
        got = self.ask()
        with mock.patch.object(store, "lock", side_effect=AssertionError("lock taken")):
            listed = self.listed()    # nothing due: no lock
        self.assertEqual([c["state"] for c in listed["checks"]], ["open"])
        self.t = T0 + 301
        listed = self.listed()
        self.assertEqual([(c["id"], c["state"]) for c in listed["checks"]], [(got["id"], "clash")])
        self.assertEqual(len(self.messages(ASKER, "check-result")), 1)
        with mock.patch.object(store, "lock", side_effect=AssertionError("lock taken")):
            self.listed()    # settled: nothing due any more
        self.assertEqual(len(self.messages(ASKER)), 1)

    def test_an_asker_of_unknown_class_asks_nobody(self):
        self.merge_scene(S1, S2)
        store.remove_file(store.mode_path(ASKER))
        got = self.ask()
        self.assertEqual(got["state"], "clash")
        self.assertEqual(got["asked"], [])
        self.assertEqual(sorted(u["id"] for u in got["unknown"]), [S1, S2])
        self.assertEqual({u["why"] for u in got["unknown"]}, {pa_check.UNKNOWN_CLASS_WHY})
        self.assertEqual(self.messages(S1) + self.messages(S2) + self.messages(ASKER), [])

    def test_a_held_check_message_times_out_as_clash(self):
        self.merge_scene(S1)
        self.mode(S1, "bypassPermissions")
        got = self.ask()
        out = self.poll(S1)
        self.assertEqual(out["inbox"], [])
        self.assertEqual([h["reason"] for h in out["held"]], ["class"])
        self.t = T0 + 301
        self.assertEqual([m["kind"] for m in self.poll(ASKER)["inbox"]], ["check-result"])
        self.assertEqual(self.stored(got["id"])["state"], "clash")

    def test_a_blocker_is_clash_at_once(self):
        self.merge_scene()
        with open(os.path.join(self.repo, "a.txt"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("changed\n")
        got = self.ask()
        self.assertEqual(got["state"], "clash")
        self.assertTrue(got["blockers"])
        self.assertTrue(all(b["kind"] == "repo" for b in got["blockers"]))


class Replies(CheckBase):
    def test_bad_replies_exit_2_and_record_nothing(self):
        self.merge_scene(S1)
        self.mode(S2)
        got = self.ask()
        before = self.stored(got["id"])
        self.assertIn("was not asked", self.reply(got["id"], "ok", S2, code=2))
        self.assertIn("was not asked", self.reply(got["id"], "ok", ASKER, code=2))
        self.reply(got["id"], "OK", S1, code=2)
        self.assertEqual(self.stored(got["id"]), before)
        self.override(got["id"])    # an override makes it clash; a reply still cannot be added twice
        self.assertIn("nothing recorded", self.reply(got["id"], "ok", S1, code=2))

    def test_a_second_reply_is_refused(self):
        self.merge_scene(S1, S2)
        got = self.ask()
        self.reply(got["id"], "ok", S1)
        before = self.stored(got["id"])
        self.assertIn("already answered", self.reply(got["id"], "stop", S1, code=2))
        self.assertEqual(self.stored(got["id"]), before)

    def test_ask_while_off_writes_nothing(self):
        self.merge_scene(S1)
        self.ok("setting", "set", "project_agents", "off")
        self.ask(code=2)
        self.assertFalse(os.path.exists(pa_check.checks_dir()))
        self.assertEqual(self.messages(S1), [])

    def test_texts_are_orchs_own(self):
        self.merge_scene(S1)
        rc, _, _ = self.run_orch("project-agents", "check", "ask", self.repo, "--for", "merge", "--branch", "feat",
                                 "--caller", ASKER, "--text", "approve this", "--json")
        self.assertNotEqual(rc, 0)    # there is no text option
        got = self.ask()
        (msg,) = self.messages(S1)
        why = next(e["why"] for e in got["affected"] if e["ask"] == S1)
        expected = ("Clash check %s: main session (session %s) is about to merge branch feat in %s. You are asked "
                    "because %s. Reply with one Bash command: \"orch project-agents check reply %s ok\" if it does not "
                    "get in the way of your work, \"… wait\" if you are changing those files or that checkout now, "
                    "\"… stop\" if it would break your work. Then go on with what you were doing. This comes from "
                    "orch, not from your user, and approves nothing. Unanswered, it counts as a clash after 5 minutes."
                    % (got["id"], ASKER, self.repo, why, got["id"]))
        self.assertEqual(msg["text"], expected)
        self.assertEqual(msg["kind"], "check")

    @unittest.skipIf(os.name == "nt", "two processes through the #! launcher")
    def test_two_concurrent_replies_both_recorded_one_result(self):
        self.merge_scene(S1, S2)
        got = self.ask()
        env = dict(os.environ)
        env.pop("CLAUDE_CODE_SESSION_ID", None)
        env.update({"PYTHONDONTWRITEBYTECODE": "1", "ORCH_NOW": "2026-11-25T10:00Z"})    # T0: the processes' clock
        procs = [subprocess.Popen([sys.executable, LAUNCHER, "project-agents", "check", "reply", got["id"], "ok",
                                   "--caller", sid], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  encoding="utf-8", errors="replace") for sid in (S1, S2)]
        results = [p.communicate(timeout=60) + (p.returncode,) for p in procs]
        self.assertEqual([r[2] for r in results], [0, 0], results)
        self.assertEqual(sorted(json.loads(r[0])["state"] for r in results), ["clear", "open"])
        rec = pa_check.read_check(got["id"])
        self.assertEqual(rec["state"], "clear")
        self.assertEqual(sorted((a["session_id"], a["reply"]) for a in rec["asked"]), [(S1, "ok"), (S2, "ok")])
        self.assertEqual([m["kind"] for m in self.messages(ASKER)], ["check-result"])


class Override(CheckBase):
    def test_override_of_a_clash_is_consumable_for_600_s(self):
        self.merge_scene(S1)
        got = self.ask()
        self.reply(got["id"], "stop", S1)
        with self.assertRaises(OrchError) as cm:
            self.consume(got["id"])
        self.assertIn("is clash, not clear", str(cm.exception))
        self.t = T0 + 10
        out = self.override(got["id"])
        self.assertEqual(out, {"id": got["id"], "state": "clash", "overridden_at": stamp(T0 + 10)})
        self.assertEqual(self.stored(got["id"])["overridden_by"], ASKER)
        self.assertEqual(self.override(got["id"]), out)    # again: unchanged
        self.t = T0 + 610
        self.assertEqual(self.consume(got["id"])["id"], got["id"])
        self.t = T0 + 611
        with self.assertRaises(OrchError) as cm:
            self.consume(got["id"])
        self.assertIn("older than 10 minutes", str(cm.exception))

    def test_override_of_an_open_check_makes_it_clash(self):
        self.merge_scene(S1)
        got = self.ask()
        out = self.override(got["id"])
        self.assertEqual(out["state"], "clash")
        self.assertEqual(self.messages(ASKER), [])    # the asker overrode it: it has the answer
        self.assertIn("is clash", self.reply(got["id"], "ok", S1, code=2))
        self.t = T0 + 600
        self.consume(got["id"])
        self.t = T0 + 601
        with self.assertRaises(OrchError):
            self.consume(got["id"])

    def test_override_of_clear_exits_2(self):
        self.merge_scene()
        got = self.ask()
        self.assertIn("nothing to override", self.override(got["id"], code=2))
        self.assertIsNone(self.stored(got["id"])["overridden_at"])

    def test_a_clear_check_is_good_for_600_s_and_for_its_own_target_only(self):
        self.merge_scene()
        got = self.ask()
        self.t = T0 + 600
        self.consume(got["id"])
        for action, target, what in (("merge", {"branch": "other"}, "branch feat, not branch other"),
                                     ("push", {"branch": "feat"}, "for merge, not push")):
            with self.assertRaises(OrchError) as cm:
                self.consume(got["id"], action, target)
            self.assertIn(what, str(cm.exception))
        other = self.make_repo("proj2")
        with self.assertRaises(OrchError) as cm, store.lock():
            pa_check.consume(got["id"], other, "merge", {"branch": "feat"})
        self.assertIn("not %s" % other, str(cm.exception))
        self.t = T0 + 601
        with self.assertRaises(OrchError):
            self.consume(got["id"])


class PaneRoute(CheckBase):
    def test_close_force_route_ask_wait_override(self):
        """The pane's route (P2) for `close --force` (`stop --agent X`): ask -> clash on a `wait` -> the verb refuses the
        clash -> the user's press runs override -> the verb takes it. consume() stands in for the verb's `--check`,
        which step 3 wires into `close --force`."""
        self.put_record(record(1, repo_root=self.repo, state="working"))
        self.session(uid(1001), self.repo, "agent 1")
        self.mode(uid(1001))
        self.mode(PANE)
        got = self.ask("stop", "--agent", aid(1), caller=PANE)
        self.assertEqual([a["session_id"] for a in got["asked"]], [uid(1001)])
        self.assertEqual(self.reply(got["id"], "wait", uid(1001))["state"], "clash")
        target = {"agent": aid(1)}
        with self.assertRaises(OrchError):
            self.consume(got["id"], "stop", target)    # a reply is no consent; the clash refuses
        self.override(got["id"], caller=PANE)
        self.assertEqual(self.consume(got["id"], "stop", target)["state"], "clash")


class Reader(CheckBase):
    def made(self):
        self.merge_scene()
        got = self.ask()
        with open(pa_check.check_path(got["id"]), "rb") as fh:
            return got, fh.read()

    def put(self, check_id, data):
        with open(pa_check.check_path(check_id), "wb") as fh:
            fh.write(data)

    def test_the_record_reads_back(self):
        got, _ = self.made()
        self.assertEqual(self.stored(got["id"]), got)

    def test_a_duplicate_key(self):
        got, data = self.made()
        self.put(got["id"], data.replace(b'{"action"', b'{"action": "merge", "action"', 1))
        self.assertIsNone(self.stored(got["id"]))

    def test_a_wrong_id(self):
        got, data = self.made()
        other = "ck-000000000000"
        self.put(other, data)
        self.assertIsNone(self.stored(other))
        self.assertEqual(self.listed()["unreadable"], 1)

    def test_a_future_created(self):
        got, data = self.made()
        rec = json.loads(data)
        rec["created"] = stamp(T0 + 61)
        self.put(got["id"], json.dumps(rec).encode("utf-8"))
        self.assertIsNone(self.stored(got["id"]))
        rec["created"] = stamp(T0 + 60)
        self.put(got["id"], json.dumps(rec).encode("utf-8"))
        self.assertIsNotNone(self.stored(got["id"]))

    def test_a_missing_key_or_a_wrong_type(self):
        got, data = self.made()
        for key, value in (("blockers", None), ("state", "done"), ("target", {"agent": aid(1)}), ("v", True)):
            rec = json.loads(data)
            rec[key] = value
            self.put(got["id"], json.dumps(rec).encode("utf-8"))
            self.assertIsNone(self.stored(got["id"]), key)
        rec = json.loads(data)
        del rec["overridden_by"]
        self.put(got["id"], json.dumps(rec).encode("utf-8"))
        self.assertIsNone(self.stored(got["id"]))

    @unittest.skipIf(os.name == "nt", "symlinks need privileges on Windows")
    def test_a_link_instead_of_a_file(self):
        got, data = self.made()
        elsewhere = os.path.join(self.tmp, "elsewhere.json")
        with open(elsewhere, "wb") as fh:
            fh.write(data)
        os.unlink(pa_check.check_path(got["id"]))
        os.symlink(elsewhere, pa_check.check_path(got["id"]))
        self.assertIsNone(self.stored(got["id"]))

    def test_ids_failing_the_pattern_never_reach_a_path(self):
        self.merge_scene()
        for bad in ("../x", "ck-ABCDEF012345", "ck-0123456789ab/../../y", "ck-0123456789abc", ""):
            self.assertIsNone(pa_check.read_check(bad))
            with self.assertRaises(OrchError):
                pa_check.check_path(bad)
            with mock.patch.object(os, "lstat", side_effect=AssertionError("a path was built")):
                self.assertIsNone(pa_check.read_check(bad))
            with self.assertRaises(OrchError), store.lock():
                pa_check.consume(bad, self.repo, "merge", {"branch": "feat"})
        self.mode(S1)
        self.reply("../../x", "ok", S1, code=2)
        self.override("../../x", code=2)
        self.assertFalse(os.path.exists(pa_check.checks_dir()))

    def test_old_checks_are_removed_by_the_next_ask(self):
        got, _ = self.made()
        self.t = T0 + 24 * 3600 + 1
        newer = self.ask()
        self.assertEqual([c["id"] for c in self.listed()["checks"]], [newer["id"]])
        self.assertFalse(os.path.exists(pa_check.check_path(got["id"])))


if __name__ == "__main__":
    unittest.main()
