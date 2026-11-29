"""Clash checks (roadmap C5 as amended in revision 6, plan M4 step 2): the check record, `check ask|reply|list|override`,
settlement (D5), the asker's settlement in `poll`, consume() and the pane's route. Real git repos, scratch session files
with liveness mocked (test_pa_clash.Facts), mode files written by the hooks' own writer, and one clock: pa_store.timestamp
is patched, so every time the code reads is the test's."""
import datetime
import json
import os
import re
import shlex
import subprocess
import sys
import unittest
from unittest import mock

from pa_testbase import INSTANCE, aid, owner, record, uid
from test_pa_clash import Facts

from orchlib import pa_check, pa_gate, pa_worktree, paths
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

    def ask(self, action="merge", flag="--branch", value="feat", caller=ASKER, code=0, no_result=False):
        rc, out, err = self.run_orch("project-agents", "check", "ask", self.repo, "--for", action, flag, value,
                                     "--caller", caller, *(["--no-result"] if no_result else []), "--json")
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

    def test_no_result_clear_by_reply_sends_no_check_result(self):
        """D18: a pane ask (--no-result) stores `result: false`; its settle queues no check-result for the asker."""
        self.merge_scene(S1)
        got = self.ask(no_result=True)
        self.assertEqual((got["state"], got["result"]), ("open", False))
        self.assertIs(self.stored(got["id"])["result"], False)
        self.assertEqual(len(self.messages(S1, "check")), 1)    # the asked session is asked all the same
        self.assertEqual(self.reply(got["id"], "ok", S1), {"id": got["id"], "state": "clear"})
        self.assertEqual(self.messages(ASKER), [])
        self.listed()
        self.poll(ASKER)
        self.assertEqual(self.messages(ASKER), [])
        self.assertEqual(self.stored(got["id"])["state"], "clear")

    def no_result_timeout(self, route):
        self.merge_scene(S1)
        got = self.ask(no_result=True)
        before = len(store.read_notices(ASKER))
        self.t += 301
        if route == "poll":
            self.assertEqual(self.poll(ASKER)["inbox"], [])
        else:
            self.assertEqual([c["state"] for c in self.listed()["checks"] if c["id"] == got["id"]], ["clash"])
        self.assertEqual(self.stored(got["id"])["state"], "clash")
        self.assertEqual(self.messages(ASKER), [])
        notices = store.read_notices(ASKER)
        self.assertEqual(len(notices), before + 1)    # one `check` notice for the asker's roots
        self.assertEqual(notices[-1]["kind"], "check")
        self.assertIn("clash", notices[-1]["text"])

    def test_no_result_timeout_by_the_askers_poll_is_clash_with_the_notice_and_no_message(self):
        self.no_result_timeout("poll")

    def test_no_result_timeout_by_check_list_is_clash_with_the_notice_and_no_message(self):
        self.no_result_timeout("list")

    def test_a_check_without_result_is_valid_and_sends_one(self):
        self.merge_scene(S1)
        got = self.ask()
        self.assertNotIn("result", got)    # a model's ask leaves the key out
        self.assertEqual(self.reply(got["id"], "ok", S1)["state"], "clear")
        self.assertEqual(len(self.messages(ASKER, "check-result")), 1)

    def test_no_result_when_nobody_is_asked_sends_nothing_either_way(self):
        self.merge_scene()
        for flag in (False, True):
            self.assertEqual(self.ask(no_result=flag)["state"], "clear")
        self.assertEqual(self.messages(ASKER), [])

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


class VerbBase(CheckBase):
    """The verbs that need a check while the gate is on (D10): forget, close --force, plain adopt."""

    def setUp(self):
        super().setUp()
        self.need_fake()
        state = os.path.join(self.tmp, "lt-state.json")
        with open(state, "w", encoding="utf-8", newline="\n") as fh:
            json.dump({"instance": INSTANCE, "next_id": 2, "tabs": [
                {"id": 1, "origin": "user", "group": None, "title": "main", "cwd": self.tmp, "active": True,
                 "pid": 1, "input_idle_ms": None}]}, fh)
        os.environ["FAKE_LUNETERM_STATE"] = state    # the test's os.environ is scratch (PABase patches it)
        self.session(PANE, self.tmp, "pane")    # the asker; the session files must exist to be read
        self.mode(PANE)

    def verb(self, argv, code=0, **kw):
        rc, out, err = self.run_orch("project-agents", *argv, **kw)
        self.assertEqual(rc, code, "%r: %s%s" % (argv, out, err))
        return out + err

    def run_hint(self, out):
        """F1/S2: the `check ask` command a refusal prints runs as printed (through shlex.split) and prints a check."""
        cmd = out.split("run `", 1)[1].split("`", 1)[0] if "run `" in out else out.split("`")[1]
        argv = shlex.split(cmd)
        self.assertEqual(argv[:3], ["orch", "project-agents", "check"], cmd)
        rc, text, err = self.run_orch(*argv[1:], env={"CLAUDE_CODE_SESSION_ID": PANE})
        self.assertEqual(rc, 0, "%s: %s%s" % (cmd, text, err))
        got = json.loads(text)
        self.assertRegex(got["id"], r"^ck-[0-9a-f]{12}$")
        return got

    def ask_for(self, action, flag, value, caller=PANE, repo=None):
        rc, out, err = self.run_orch("project-agents", "check", "ask", repo or self.repo, "--for", action, flag, value,
                                     "--caller", caller, "--json")
        self.assertEqual(rc, 0, out + err)
        return json.loads(out)

    def refusals(self, argv, action, flag, value, other, same=None):
        """`argv` (the verb with no --check) is refused with no check, an unknown id, a check for another target, a
        check for another action, an expired one; each time `same()` shows nothing changed."""
        before = same()
        wrong = [self.ask_for(*other)["id"]]
        keep = self.ask_for(action, flag, value)
        wrong.append(keep["id"])
        cases = [(None, "needs a clear clash check"), ("ck-000000000000", "not a readable check")]
        for other_check, why in ((wrong[0], "is for"),):
            cases.append((other_check, why))
        for check_id, why in cases:
            with self.subTest(check=check_id):
                extra = [] if check_id is None else ["--check", check_id]
                out = self.verb(argv + extra, code=2)
                self.assertIn(why, out)
                self.assertIn("check ask", out)
                got = self.run_hint(out)
                self.assertEqual((got["action"], got["target"]), (action, {flag[2:]: value}))
                self.assertEqual(same(), before)
        self.t = T0 + 601
        out = self.verb(argv + ["--check", keep["id"]], code=2)
        self.assertIn("older than 10 minutes", out)
        self.assertEqual(same(), before)
        self.t = T0


class ForgetChecks(VerbBase):
    def setUp(self):
        super().setUp()
        self.made = pa_worktree.create(self.repo, "x")
        self.rec = record(1, repo_root=self.repo, task="x", worktree=self.made, cwd=self.made["path"], state="closed")
        self.put_record(self.rec)
        self.put_record(record(2, repo_root=self.repo, state="closed"))    # another agent, no worktree

    def same(self):
        return (os.path.lexists(store.record_path(aid(1))), os.path.lexists(self.made["path"]),
                self.git(self.repo, "branch", "--list"))

    def gone(self):
        self.assertFalse(os.path.lexists(store.record_path(aid(1))))
        self.assertFalse(os.path.lexists(self.made["path"]))
        self.assertEqual(self.git(self.repo, "branch", "--list", "pa/*"), "")

    def test_refused_without_a_usable_check_and_nothing_changes(self):
        self.refusals(["forget", aid(1)], "forget", "--agent", aid(1), ("forget", "--agent", aid(2)), self.same)
        self.assertTrue(self.same()[0])

    def test_a_check_for_another_action_is_refused(self):
        got = self.ask_for("stop", "--agent", aid(1))
        self.assertEqual(got["state"], "clear")
        self.assertIn("is for stop, not forget", self.verb(["forget", aid(1), "--check", got["id"]], code=2))
        self.assertTrue(self.same()[0])

    def test_an_open_check_is_refused(self):
        self.session(uid(1001), self.made["path"], "in the worktree")
        self.mode(uid(1001))
        got = self.ask_for("forget", "--agent", aid(1))
        self.assertEqual(got["state"], "open")
        self.assertIn("is open, not clear", self.verb(["forget", aid(1), "--check", got["id"]], code=2))
        self.assertTrue(all(self.same()[:2]))

    def test_a_clear_check_lets_it_go(self):
        got = self.ask_for("forget", "--agent", aid(1))
        self.assertEqual(got["state"], "clear")
        self.verb(["forget", aid(1), "--check", got["id"]])
        self.gone()

    def test_an_overridden_check_lets_it_go(self):
        self.session(uid(1001), self.made["path"], "in the worktree")
        self.mode(uid(1001))
        got = self.ask_for("forget", "--agent", aid(1))
        self.reply(got["id"], "wait", uid(1001))
        self.assertIn("is clash, not clear", self.verb(["forget", aid(1), "--check", got["id"]], code=2))
        self.assertTrue(self.same()[0])
        self.override(got["id"], caller=PANE)
        self.verb(["forget", aid(1), "--check", got["id"]])
        self.gone()

    def test_off_it_runs_as_built_and_ignores_a_check(self):
        self.ok("setting", "set", "project_agents", "off")
        self.verb(["forget", aid(1), "--check", "ck-000000000000"])
        self.gone()

    def test_no_terminal_it_runs_as_built(self):
        self.verb(["forget", aid(1)], code=2)
        self.verb(["forget", aid(1)], env={"LUNETERM_INSTANCE": "bad"})
        self.gone()

    # A clear check lifts no other refusal: each case asks while forget would go, then the world changes.

    def clear_check(self):
        got = self.ask_for("forget", "--agent", aid(1))
        self.assertEqual(got["state"], "clear")
        return ["--check", got["id"]]

    def refused_with_check(self, extra, why):
        out = self.verb(["forget", aid(1)] + extra, code=2)
        self.assertIn(why, out)
        self.assertTrue(self.same()[0] and self.same()[1])
        self.assertIn("pa/x", self.git(self.repo, "branch", "--list", "pa/x"))

    def test_f16_a_detached_commit_on_no_ref_is_refused(self):
        self.git(self.made["path"], "checkout", "-q", "--detach")
        with open(os.path.join(self.made["path"], "d.txt"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("d\n")
        self.git(self.made["path"], "add", "d.txt")
        self.git(self.made["path"], "commit", "-q", "-m", "detached")
        check = self.clear_check()
        self.refused_with_check(check, "no branch, tag or other ref holds that commit")

    def test_f16_merged_only_into_a_detached_main_head_is_refused(self):
        with open(os.path.join(self.made["path"], "b.txt"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("b\n")
        self.git(self.made["path"], "add", "b.txt")
        self.git(self.made["path"], "commit", "-q", "-m", "on pa/x")
        self.git(self.repo, "checkout", "-q", "--detach")
        self.git(self.repo, "merge", "-q", "--no-ff", "--no-edit", "pa/x")
        check = self.clear_check()
        self.refused_with_check(check, "merged only into the main checkout's detached HEAD")

    def test_an_unmerged_branch_is_refused(self):
        with open(os.path.join(self.made["path"], "u.txt"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("u\n")
        self.git(self.made["path"], "add", "u.txt")
        self.git(self.made["path"], "commit", "-q", "-m", "unmerged")
        check = self.clear_check()
        self.refused_with_check(check, "not fully merged")

    def test_a_dirty_worktree_is_refused(self):
        check = self.clear_check()
        with open(os.path.join(self.made["path"], "new.txt"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("x")
        self.refused_with_check(check, "not forgotten")

    def test_s1_a_link_on_the_way_is_refused(self):
        check = self.clear_check()
        claude = os.path.join(self.repo, ".claude")
        moved = os.path.join(self.tmp, "claude-moved")
        os.rename(claude, moved)
        paths.link_dir(moved, claude)
        out = self.verb(["forget", aid(1)] + check, code=2)
        self.assertIn("is a link or junction", out)
        self.assertTrue(os.path.isdir(os.path.join(moved, "worktrees", "pa-x")))
        self.assertTrue(os.path.lexists(store.record_path(aid(1))))

    def test_a_record_that_is_not_closed_is_refused_with_a_clear_check(self):
        self.put_record(dict(self.rec, state="idle"))
        check = self.clear_check()
        self.assertIn("is not closed", self.verb(["forget", aid(1)] + check, code=2))
        self.assertTrue(all(self.same()[:2]))


class CloseChecks(VerbBase):
    def setUp(self):
        super().setUp()
        self.put_record(record(1, repo_root=self.repo, state="starting", state_at=stamp(T0)))    # pending: closes
        self.put_record(record(2, repo_root=self.repo, state="starting", state_at=stamp(T0)))    # with no tab

    def same(self):
        rec = store.load_record(aid(1))
        return (rec["state"], rec["closed_reason"])

    def test_refused_without_a_usable_check_and_nothing_changes(self):
        self.refusals(["close", aid(1), "--force"], "stop", "--agent", aid(1), ("stop", "--agent", aid(2)), self.same)
        self.assertEqual(self.same(), ("starting", None))

    def test_a_check_for_another_action_is_refused(self):
        got = self.ask_for("forget", "--agent", aid(1))
        self.assertIn("is for forget, not stop", self.verb(["close", aid(1), "--force", "--check", got["id"]], code=2))
        self.assertEqual(self.same(), ("starting", None))

    def test_an_open_check_is_refused(self):
        self.session(uid(1001), self.repo, "agent 1")
        self.mode(uid(1001))
        got = self.ask_for("stop", "--agent", aid(1))
        self.assertEqual(got["state"], "open")
        self.assertIn("is open, not clear", self.verb(["close", aid(1), "--force", "--check", got["id"]], code=2))
        self.assertEqual(self.same(), ("starting", None))

    def test_a_clear_and_an_overridden_check_let_it_go(self):
        got = self.ask_for("stop", "--agent", aid(1))
        self.assertEqual(got["state"], "clear")
        self.verb(["close", aid(1), "--force", "--check", got["id"]])
        self.assertEqual(self.same(), ("closed", "force"))
        self.session(uid(1002), self.repo, "agent 2")    # a session of agent 2 is live and would be stopped
        self.put_record(record(2, repo_root=self.repo, state="starting", state_at=stamp(T0), session_id=uid(1002)))
        self.mode(uid(1002))
        two = self.ask_for("stop", "--agent", aid(2))
        self.assertEqual(two["state"], "open")
        self.override(two["id"], caller=PANE)
        self.verb(["close", aid(2), "--force", "--check", two["id"]])
        self.assertEqual(store.load_record(aid(2))["closed_reason"], "force")

    def test_off_it_runs_as_built_and_ignores_a_check(self):
        self.ok("setting", "set", "project_agents", "off")
        self.verb(["close", aid(1), "--force", "--check", "ck-000000000000"])
        self.assertEqual(self.same(), ("closed", "force"))

    def test_no_terminal_it_runs_as_built(self):
        self.verb(["close", aid(1), "--force"], env={"LUNETERM_INSTANCE": "bad"})
        self.assertEqual(self.same(), ("closed", "force"))

    def test_plain_close_of_an_idle_record_needs_no_check(self):
        self.put_record(record(1, repo_root=self.repo, state="idle"))
        self.verb(["close", aid(1)])
        self.assertEqual(self.same()[0], "closed")

    def busy_one(self):
        self.put_record(record(1, repo_root=self.repo, state="working"))
        self.assertTrue(store.busy(store.load_record(aid(1))))

    def test_s1_plain_close_of_a_busy_record_is_a_stop_and_needs_a_check(self):
        self.busy_one()
        out = self.verb(["close", aid(1)], code=2)
        self.assertIn("needs a clear clash check", out)
        self.assertEqual(self.run_hint(out)["action"], "stop")
        self.assertEqual(self.same(), ("working", None))
        self.assertIn("is for forget, not stop", self.verb(
            ["close", aid(1), "--check", self.ask_for("forget", "--agent", aid(1))["id"]], code=2))
        self.assertEqual(self.same(), ("working", None))

    def test_s1_a_clear_stop_check_lets_a_plain_close_of_a_busy_record_go(self):
        self.busy_one()
        got = self.ask_for("stop", "--agent", aid(1))
        self.assertEqual(got["state"], "clear")    # no live session of agent 1: nobody to ask
        self.verb(["close", aid(1), "--check", got["id"]])
        self.assertEqual(self.same()[0], "closed")

    def test_s1_gate_off_a_plain_close_of_a_busy_record_runs_as_built(self):
        self.busy_one()
        self.ok("setting", "set", "project_agents", "off")
        self.verb(["close", aid(1)])
        self.assertEqual(self.same()[0], "closed")

    def test_a_clear_check_lifts_neither_the_tab_missing_nor_the_last_tab_refusal(self):
        # tab-missing: the session may be live, its tab is not in the terminal
        self.put_record(record(1, repo_root=self.repo, state="working"))
        self.session(uid(1001), self.repo, "agent 1")
        self.mode(uid(1001))
        got = self.ask_for("stop", "--agent", aid(1))
        self.reply(got["id"], "ok", uid(1001))
        self.assertEqual(self.stored(got["id"])["state"], "clear")
        self.assertIn("its tab is not in this terminal", self.verb(["close", aid(1), "--force", "--check", got["id"]],
                                                                    code=2))
        self.assertEqual(self.same()[0], "working")
        # last-tab: its tab is the terminal's only one
        rec = record(1, repo_root=self.repo, state="working")
        rec["terminal"]["tab_id"] = 1
        rec["session_id"] = uid(1009)    # no live session: nobody to ask
        self.put_record(rec)
        got = self.ask_for("stop", "--agent", aid(1))
        self.assertEqual(got["state"], "clear")
        self.assertIn("last one", self.verb(["close", aid(1), "--force", "--check", got["id"]], code=2))
        self.assertNotEqual(self.same()[0], "closed")


PANE_TS = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                       "plugin", "hooks", "pane", "agents.ts")


def pane_prefixes():
    """The refusal prefixes the pane's card classifies (plugin/hooks/pane/agents.ts), read from that file: (the
    needs-a-check text, the busy-below text, the driver-family prefixes)."""
    with open(PANE_TS, encoding="utf-8") as fh:
        text = fh.read()
    one = lambda name: re.search(r"export const %s = (?:'([^']*)'|\"([^\"]*)\")" % name, text)    # noqa: E731
    needs, below = one("NEEDS_CHECK"), one("BUSY_BELOW")
    block = re.search(r"export const DRIVER_PREFIXES = \[(.*?)\n\]", text, re.S)
    drivers = [a or b for a, b in re.findall(r"'([^']*)'|\"([^\"]*)\"", block.group(1))] if block else []
    return (needs and (needs.group(1) or needs.group(2))), (below and (below.group(1) or below.group(2))), drivers


class PaneRefusals(VerbBase):
    """M5 D5: the pane runs the verb the user pressed and classifies the refusal by its first words. These are the CLI's
    real stderr for the three cases it relies on; a rewording there fails here instead of turning the route off."""

    def stderr(self, argv, **kw):
        rc, out, err = self.run_orch("project-agents", *argv, **kw)
        self.assertEqual(rc, 2, "%r: %s%s" % (argv, out, err))
        self.assertTrue(err.startswith("orch: "), err)
        return err[len("orch: "):]

    def test_the_prefixes_come_from_the_panes_own_table(self):
        needs, below, drivers = pane_prefixes()
        self.assertEqual(needs, "this needs a clear clash check")
        self.assertEqual(below, "has busy agents below it")
        self.assertEqual(len(drivers), 6, drivers)

    def test_a_plain_close_of_a_busy_agent_without_a_check_starts_with_the_needs_check_text(self):
        needs, _below, _drivers = pane_prefixes()
        self.put_record(record(3, repo_root=self.repo, state="working"))
        self.assertTrue(self.stderr(["close", aid(3)]).startswith(needs))

    def test_close_with_a_busy_agent_below_and_no_force_starts_with_the_agent_id_and_the_busy_below_text(self):
        _needs, below, _drivers = pane_prefixes()
        self.put_record(record(3, repo_root=self.repo, state="idle"))
        self.put_record(record(4, repo_root=self.repo, state="working", owners=[owner(uid(1), aid(3))]))
        self.assertTrue(self.stderr(["close", aid(3)]).startswith("%s %s" % (aid(3), below)))

    def test_focus_with_no_terminal_starts_with_a_driver_family_prefix(self):
        _needs, _below, drivers = pane_prefixes()
        self.put_record(record(3, repo_root=self.repo, state="idle"))
        err = self.stderr(["focus", aid(3)], env={"LUNETERM_INSTANCE": "bad"})
        self.assertEqual([p for p in drivers if err.startswith(p)], ["no terminal:"], err)

    def test_a_ctl_failure_message_starts_with_ctl(self):
        from orchlib.terminal import TerminalError
        _needs, _below, drivers = pane_prefixes()
        self.assertIn("ctl ", drivers)
        self.assertTrue(str(TerminalError("exit", "tab focus", "no such tab")).startswith("ctl tab focus: "))


class PaneOverrideSource(unittest.TestCase):
    """M5 R1: `check override` is the user's own press. The pane builds its argv in one place (agents.ts `overrideArgv`) and calls
    it from one function (`paGoAhead`), whose one caller is the `Go ahead anyway` button's onPress; it never runs the verbs
    that would speak or forget for the user."""

    def setUp(self):
        with open(PANE_TS.replace("agents.ts", "register.tsx"), encoding="utf-8") as fh:
            self.src = fh.read()

    def test_overrideargv_is_called_once_and_paGoAhead_has_one_caller(self):
        self.assertEqual(len(re.findall(r"\boverrideArgv\(", self.src)), 1)
        self.assertEqual(len(re.findall(r"\bpaGoAhead\(", self.src)), 2)    # its definition and the button
        self.assertIn("paChoice(`pa:go:${id}`, 'Go ahead anyway', () => paGoAhead($))", self.src)    # in paGoCancel, the pair's one builder

    def test_the_pane_builds_no_reply_forget_send_or_ack(self):
        for word in ("'reply'", "'forget'", "'send'", "'--ack'", "'override'"):
            self.assertNotIn(word, self.src)


class AdoptChecks(VerbBase):
    def setUp(self):
        super().setUp()
        self.session(S1, self.repo, "theirs")
        self.session(S2, self.repo, "theirs 2")
        self.mode(S1)
        self.mode(S2)

    def adopt(self, check_id=None, session=S1, code=0, caller=PANE, task="general"):
        extra = [] if check_id is None else ["--check", check_id]
        return self.verb(["adopt", session, "--caller", caller, "--task", task] + extra, code=code)

    def records(self):
        return sorted(store.load_records()[0])

    def asked_ok(self, session=S1):
        got = self.ask_for("adopt", "--session", session)
        self.assertEqual(got["state"], "open")
        self.reply(got["id"], "ok", session)
        self.assertEqual(self.stored(got["id"])["state"], "clear")
        return got["id"]

    def test_refused_without_a_usable_check_and_nothing_is_written(self):
        keep = self.asked_ok()
        other = self.asked_ok(S2)
        for check_id, why in ((None, "needs a clear clash check"), ("ck-000000000000", "not a readable check"),
                              (other, "is for")):
            with self.subTest(check=check_id):
                out = self.adopt(check_id, code=2)
                self.assertIn(why, out)
                self.assertEqual(self.run_hint(out)["target"], {"session": S1})    # F1: the hint runs as printed
                self.assertEqual(self.records(), [])
        self.assertEqual(store.pending_messages(S1), [m for m in store.pending_messages(S1) if m["kind"] == "check"])
        self.t = T0 + 601
        self.assertIn("older than 10 minutes", self.adopt(keep, code=2))
        self.assertEqual(self.records(), [])

    def test_an_open_check_is_refused(self):
        got = self.ask_for("adopt", "--session", S1)
        self.assertEqual(got["state"], "open")
        self.assertIn("is open, not clear", self.adopt(got["id"], code=2))
        self.assertEqual(self.records(), [])

    def test_a_clear_check_lets_it_go_and_an_overridden_one_too(self):
        self.adopt(self.asked_ok())
        (rec,) = store.load_records()[0].values()
        self.assertEqual((rec["session_id"], rec["state"]), (S1, "adopting"))
        got = self.ask_for("adopt", "--session", S2)
        self.reply(got["id"], "stop", S2)
        self.assertIn("is clash, not clear", self.adopt(got["id"], session=S2, code=2, task="two"))
        self.override(got["id"], caller=PANE)
        self.adopt(got["id"], session=S2, task="two")
        self.assertEqual(len(self.records()), 2)

    def test_off_it_runs_as_built_and_ignores_a_check(self):
        self.ok("setting", "set", "project_agents", "off")
        self.adopt("ck-000000000000", code=2)    # off: refused by the gate itself, as before
        self.assertEqual(self.records(), [])

    def test_a_clear_check_lifts_no_other_refusal(self):
        check = self.asked_ok()
        self.put_record(record(1, repo_root=self.repo, session_id=S1))    # the session is already named
        self.assertIn("already named", self.adopt(check, code=2))
        self.assertEqual(self.records(), [aid(1)])
        self.assertIn("caller's own session", self.adopt(check, caller=S1, code=2))
        self.assertEqual(self.records(), [aid(1)])


class PaneRoute(VerbBase):
    def test_close_force_route_ask_wait_override(self):
        """The pane's route (P2) for `close --force` (`stop --agent X`): ask -> clash on a `wait` -> the verb refuses
        the clash -> the user's press runs override -> the verb takes it."""
        self.put_record(record(1, repo_root=self.repo, state="starting", state_at=stamp(T0)))
        self.session(uid(1001), self.repo, "agent 1")
        self.mode(uid(1001))
        got = self.ask("stop", "--agent", aid(1), caller=PANE)
        self.assertEqual([a["session_id"] for a in got["asked"]], [uid(1001)])
        self.assertEqual(self.reply(got["id"], "wait", uid(1001))["state"], "clash")
        out = self.verb(["close", aid(1), "--force", "--check", got["id"]], code=2)    # no consent
        self.assertIn("is clash, not clear", out)
        self.assertEqual(store.load_record(aid(1))["state"], "starting")
        self.override(got["id"], caller=PANE)
        self.verb(["close", aid(1), "--force", "--check", got["id"]])
        rec = store.load_record(aid(1))
        self.assertEqual((rec["state"], rec["closed_reason"]), ("closed", "force"))


class HintQuoting(VerbBase):
    def test_f1_a_repo_with_a_space_and_a_quote_makes_a_hint_that_splits_back(self):
        from orchlib import project_agents
        repo = "/tmp/a b/it's"
        with self.assertRaises(OrchError) as ctx:
            project_agents._need_check(True, None, repo, "forget", "--agent", aid(1))
        cmd = str(ctx.exception).split("run `", 1)[1].split("`", 1)[0]
        self.assertEqual(shlex.split(cmd), ["orch", "project-agents", "check", "ask", repo, "--for", "forget",
                                            "--agent", aid(1), "--json"])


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

    def test_result_is_a_boolean_or_the_check_is_unusable(self):
        got, data = self.made()
        for value in ("no", 1, 0, None, [], {}):
            rec = json.loads(data)
            rec["result"] = value
            self.put(got["id"], json.dumps(rec).encode("utf-8"))
            self.assertIsNone(self.stored(got["id"]), repr(value))
        for value in (True, False):
            rec = json.loads(data)
            rec["result"] = value
            self.put(got["id"], json.dumps(rec).encode("utf-8"))
            self.assertIsNotNone(self.stored(got["id"]), repr(value))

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
