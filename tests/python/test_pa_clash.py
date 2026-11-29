"""Clash facts (roadmap contract C5, plan M4 step 1): who an action could hurt. Real git repos and worktrees, scratch
session files (Claude Code's registry) with liveness mocked, hand-made orch tasks and project-agent records. The facts
only read: a test shows nothing is written."""
import json
import os
import shutil
import time
import unittest
from unittest import mock

import pa_testbase as base
from pa_testbase import PABase, aid, owner, record, uid

from orchlib import clash, merge, pa_store as store, pa_worktree, sessionfacts, usage
from orchlib.paths import OrchError

S_MAIN, S_OVER, S_DISJ, S_FEAT, S_SIB, ASKER, DRV_LIVE, DRV_DEAD = [uid(n) for n in range(10, 18)]


class Facts(PABase):
    def setUp(self):
        super().setUp()
        self.sessions = os.path.join(self.usage_home, "sessions")
        shutil.rmtree(self.sessions)
        os.makedirs(self.sessions)
        self.pids = {}
        self.rows = {}    # pid -> the (STAT, TTY) of its `ps` row; none: a row of only the start
        for name, value in (("pid_alive", lambda pid: pid in self.pids),
                            ("proc_facts", lambda asked, timeout=5: {p: usage.ProcFact(0.0, *self.rows.get(p, (None, None))) for p in asked if p in self.pids})):
            patcher = mock.patch.object(usage, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.repo = self.make_repo("proj")
        self.nextpid = 99991000

    # -- fixtures -------------------------------------------------------------------------------------------------

    def session(self, session_id, cwd, name="probe", ps=None):
        """A live session in `cwd` (one registry file, its pid live). `ps`: the (STAT, TTY) of its `ps` row; with it the
        entry is a terminal one (kind interactive, entrypoint cli), as Claude Code writes them."""
        self.nextpid += 1
        self.pids[self.nextpid] = True
        entry = {"pid": self.nextpid, "sessionId": session_id, "cwd": cwd, "startedAt": 1767225600000, "name": name}
        if ps is not None:
            entry.update(kind="interactive", entrypoint="cli")
            self.rows[self.nextpid] = ps
        with open(os.path.join(self.sessions, "%d.json" % self.nextpid), "w", encoding="utf-8", newline="\n") as fh:
            json.dump(entry, fh)

    def worktree(self, branch, base_dir=None):
        path = os.path.join(base_dir or os.path.join(self.repo, ".claude", "worktrees"), branch)
        self.git(self.repo, "worktree", "add", "-q", "-b", branch, path)
        return os.path.realpath(path)

    def commit(self, wt, name, text="x\n"):
        with open(os.path.join(wt, name), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        self.git(wt, "add", name)
        self.git(wt, "commit", "-q", "-m", "add " + name)

    def task(self, slug, worktree, driver, repo=None):
        d = os.path.join(self.root, "proj", slug)
        os.makedirs(d)
        with open(os.path.join(d, "status.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("# Status: %s\n\n- repo: %s\n- worktree: %s\n- task_state: in_progress\n- driver_session: %s\n"
                     % (slug, repo or self.repo, worktree, driver))

    def facts(self, action, target, asker=None):
        return clash.facts(self.repo, action, target, asker)

    def verb(self, action, flag, value, *extra, code=0):
        rc, out, err = self.run_orch("project-agents", "clash", self.repo, "--for", action,
                                     flag, value, *extra, "--json")
        self.assertEqual(rc, code, "%s%s" % (out, err))
        return json.loads(out) if rc == 0 else err

    def ids(self, got, kind=None):
        return sorted(e["id"] for e in got["affected"] if kind in (None, e["kind"]))

    def entry(self, got, ident):
        found = [e for e in got["affected"] if e["id"] == ident]
        self.assertEqual(len(found), 1, "%s in %r" % (ident, got["affected"]))
        return found[0]

    def put_record(self, rec):
        with store.lock():
            store.write_record(rec)

    def scene(self):
        """feat (the branch merged, changes f1.txt), over (also changes f1.txt), disj (changes d.txt)."""
        self.feat, self.over, self.disj = self.worktree("feat"), self.worktree("over"), self.worktree("disj")
        self.commit(self.feat, "f1.txt")
        self.commit(self.over, "f1.txt", "y\n")
        self.commit(self.disj, "d.txt")


class Merge(Facts):
    def test_who_a_merge_reaches(self):
        self.scene()
        sib = self.make_repo("proj2")     # a sibling folder whose name starts with the repo's
        os.makedirs(os.path.join(self.over, "sub"))
        self.session(S_MAIN, self.repo, "in main")
        self.session(S_OVER, os.path.join(self.over, "sub"), "in over")    # in a nested worktree, not the main checkout
        self.session(S_DISJ, self.disj)
        self.session(S_FEAT, self.feat)
        self.session(S_SIB, sib)
        self.session(ASKER, self.repo)
        got = self.facts("merge", {"branch": "feat"}, ASKER)
        self.assertEqual(self.ids(got, "session"), sorted([S_MAIN, S_OVER]))
        self.assertIn("main checkout", self.entry(got, S_MAIN)["why"])
        self.assertEqual(self.entry(got, S_MAIN)["name"], "in main")
        self.assertEqual(self.entry(got, S_MAIN)["ask"], S_MAIN)
        self.assertIn("f1.txt", self.entry(got, S_OVER)["why"])
        self.assertEqual(self.entry(got, S_OVER)["ask"], S_OVER)
        self.assertEqual(got["unknown"], [])
        self.assertEqual(got["target"], {"branch": "feat"})
        self.assertEqual((got["v"], got["repo"], got["action"]), (1, self.repo, "merge"))

    def test_at_most_five_shared_files_named(self):
        self.scene()
        for n in range(7):
            self.commit(self.feat, "m%d.txt" % n)
            self.commit(self.over, "m%d.txt" % n, "z\n")
        self.session(S_OVER, self.over)
        why = self.entry(self.facts("merge", {"branch": "feat"}), S_OVER)["why"]
        self.assertIn("more", why)
        self.assertEqual(sum(1 for n in range(7) if "m%d.txt" % n in why) + ("f1.txt" in why), 5)

    def test_an_uncommitted_overlap_counts(self):
        self.scene()
        with open(os.path.join(self.disj, "f1.txt"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("untracked in disj\n")
        self.session(S_DISJ, self.disj)
        self.assertEqual(self.ids(self.facts("merge", {"branch": "feat"}), "session"), [S_DISJ])

    def test_tasks(self):
        self.scene()
        self.session(DRV_LIVE, self.tmp)
        self.task("t-over-live", self.over, DRV_LIVE)
        self.task("t-over-dead", self.over, DRV_DEAD)
        self.task("t-over-asker", self.over, ASKER)
        self.task("t-feat", self.feat, DRV_DEAD)
        self.task("t-disj", self.disj, DRV_DEAD)
        self.task("t-elsewhere", self.over, DRV_DEAD, repo=self.make_repo("other"))
        got = self.facts("merge", {"branch": "feat"}, ASKER)
        self.assertEqual(self.ids(got, "task"), ["proj/t-over-dead", "proj/t-over-live"])
        self.assertEqual(self.entry(got, "proj/t-over-live")["ask"], DRV_LIVE)
        self.assertIsNone(self.entry(got, "proj/t-over-dead")["ask"])
        self.assertEqual(got["unknown"], [])

    def test_the_repo_blocks(self):
        self.scene()
        with open(os.path.join(self.repo, "a.txt"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("changed\n")
        with open(os.path.join(self.git(self.repo, "rev-parse", "--absolute-git-dir"), "MERGE_HEAD"), "w",
                  encoding="utf-8", newline="\n") as fh:
            fh.write(self.git(self.repo, "rev-parse", "HEAD") + "\n")
        got = self.facts("merge", {"branch": "feat"})
        text = " ".join(e["why"] for e in got["affected"] if e["kind"] == "repo")
        self.assertIn("changed tracked", text)
        self.assertIn("MERGE_HEAD", text)
        self.assertTrue(all(e["ask"] is None for e in got["affected"] if e["kind"] == "repo"))

    def test_a_detached_main_checkout_blocks(self):
        self.scene()
        self.git(self.repo, "checkout", "-q", "--detach")
        got = self.facts("merge", {"branch": "feat"})
        self.assertIn("no branch", self.entry(got, self.repo)["why"])

    def test_a_vanished_worktree_is_unknown(self):
        self.scene()
        self.session(S_OVER, self.over)
        shutil.rmtree(self.over)
        got = self.facts("merge", {"branch": "feat"})
        self.assertEqual([u["kind"] for u in got["unknown"]][:1], ["git"])
        self.assertNotIn(S_OVER, self.ids(got))

    def test_a_bad_branch_is_exit_2(self):
        self.assertIn("no branch", self.verb("merge", "--branch", "nope", code=2))
        self.assertIn("not a branch name", self.verb("merge", "--branch", "a b", code=2))
        rc, out, err = self.run_orch("project-agents", "clash", self.repo, "--for", "push", "--branch=-x", "--json")
        self.assertEqual(rc, 2)
        self.assertIn("not a branch name", err)

    def test_the_deadline_stops_gathering(self):
        self.scene()
        self.session(S_MAIN, self.repo)
        got = clash.facts(self.repo, "merge", {"branch": "feat"}, None, deadline=time.monotonic() - 1)
        self.assertEqual(got["affected"], [])
        self.assertEqual(got["unknown"], [{"kind": "git", "id": "", "why": "time limit"}])
        with mock.patch.object(merge, "git", wraps=merge.git) as run:
            clash.facts(self.repo, "merge", {"branch": "feat"}, None, deadline=time.monotonic() + 30)
        self.assertTrue(all(0 < c.kwargs["timeout"] <= 30 for c in run.call_args_list))


class Push(Facts):
    def test_another_session_in_the_same_worktree(self):
        self.scene()
        self.session(S_FEAT, self.feat)
        self.session(S_DISJ, self.disj)
        self.session(S_MAIN, self.repo)
        self.session(ASKER, self.feat)
        self.task("t-feat", self.feat, DRV_DEAD)
        self.task("t-disj", self.disj, DRV_DEAD)
        got = self.facts("push", {"branch": "feat"}, ASKER)
        self.assertEqual(self.ids(got), sorted(["proj/t-feat", S_FEAT]))
        self.assertIn("feat", self.entry(got, S_FEAT)["why"])

    def test_a_rebase_in_the_checkout_blocks(self):
        self.scene()
        os.makedirs(os.path.join(self.git(self.feat, "rev-parse", "--absolute-git-dir"), "rebase-merge"))
        got = self.facts("push", {"branch": "feat"})
        self.assertIn("rebase-merge", self.entry(got, self.feat)["why"])
        self.assertEqual(self.entry(got, self.feat)["kind"], "repo")


class Forget(Facts):
    def agent(self, **fields):
        path, branch = pa_worktree.names(self.repo, "general")
        self.git(self.repo, "worktree", "add", "-q", "-b", branch, path)
        rec = record(1, repo_root=self.repo, task="general", worktree={"path": path, "branch": branch, "base": "main"}, **fields)
        self.put_record(rec)
        return rec, os.path.realpath(path)

    def test_a_session_inside_and_an_untracked_file(self):
        rec, path = self.agent()
        self.session(S_MAIN, os.path.join(path))
        self.session(S_DISJ, self.repo)
        self.task("t-in", path, DRV_DEAD)
        with open(os.path.join(path, "scratch.txt"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("keep\n")
        got = self.facts("forget", {"agent": rec["id"]})
        self.assertEqual(self.ids(got), sorted([path, "proj/t-in", S_MAIN]))
        self.assertEqual(self.entry(got, path)["kind"], "repo")
        self.assertIn("uncommitted or untracked", self.entry(got, path)["why"])

    def test_a_closed_agents_stuck_process_is_asked_about_no_one(self):
        """L5: the closed tab's claude (`?Es ??`) can never answer; a session of it with a usable process still is asked
        (D9: the user may have resumed it by hand in another tab)."""
        rec, path = self.agent(state="closed")
        self.session(rec["session_id"], path, ps=("?Es", "??"))
        self.assertEqual(self.facts("forget", {"agent": rec["id"]})["affected"], [])
        self.session(rec["session_id"], path, ps=("S+", "ttys004"))
        got = self.facts("forget", {"agent": rec["id"]})
        self.assertEqual(self.ids(got), [rec["session_id"]])
        self.assertIn("works in", self.entry(got, rec["session_id"])["why"])

    def test_a_headless_session_in_the_worktree_is_still_asked(self):
        """S1: a `claude -p` run (kind interactive, entrypoint sdk-cli, `Ss ??`) works in the worktree forget removes: asked."""
        rec, path = self.agent()
        self.session(S_MAIN, path)
        pid = self.nextpid
        entry_file = os.path.join(self.sessions, "%d.json" % pid)
        with open(entry_file, encoding="utf-8") as fh:
            entry = json.load(fh)
        entry.update(kind="interactive", entrypoint="sdk-cli")
        with open(entry_file, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(entry, fh)
        self.rows[pid] = ("Ss", "??")
        self.assertEqual(self.ids(self.facts("forget", {"agent": rec["id"]})), [S_MAIN])

    def test_a_row_ps_could_not_read_still_asks(self):
        """A live session whose `ps` row carried no STAT or TTY is asked, as before."""
        rec, path = self.agent()
        self.session(S_MAIN, path)
        self.assertEqual(self.ids(self.facts("forget", {"agent": rec["id"]})), [S_MAIN])

    def test_a_clean_worktree_nobody_is_in(self):
        rec, path = self.agent()
        self.session(S_DISJ, self.repo)
        got = self.verb("forget", "--agent", rec["id"])
        self.assertEqual(got["affected"], [])

    def test_an_agent_without_a_worktree_has_nobody(self):
        self.put_record(record(1, repo_root=self.repo))
        self.assertEqual(self.facts("forget", {"agent": aid(1)})["affected"], [])

    def test_the_agent_must_be_this_repos(self):
        self.put_record(record(1, repo_root=os.path.join(self.tmp, "else")))
        self.assertIn("not in", self.verb("forget", "--agent", aid(1), code=2))
        self.assertIn("no readable record", self.verb("forget", "--agent", aid(9), code=2))
        self.assertIn("no readable record", self.verb("forget", "--agent", "../x", code=2))


class Stop(Facts):
    def test_busy_and_idle(self):
        self.put_record(record(1, repo_root=self.repo, state="working"))
        self.put_record(record(2, owners=[owner(uid(1001), agent_id=aid(1))], state="question"))
        self.put_record(record(3, owners=[owner(uid(1001), agent_id=aid(1))], state="idle"))
        self.put_record(record(4, owners=[owner(uid(1002), agent_id=aid(2))], state="working"))    # below a busy one
        for n in (1, 2, 3, 4):
            self.session(uid(1000 + n), self.repo, "agent %d" % n)
        got = self.facts("stop", {"agent": aid(1)})
        self.assertEqual(self.ids(got), sorted([uid(1001), uid(1002), uid(1004)]))
        self.assertIn("would be stopped", self.entry(got, uid(1001))["why"])
        self.assertIn("with it", self.entry(got, uid(1002))["why"])
        self.assertEqual(self.entry(got, uid(1004))["ask"], uid(1004))

    def test_an_idle_agent_stops_nobody(self):
        self.put_record(record(1, repo_root=self.repo, state="idle"))
        self.session(uid(1001), self.repo)
        self.assertEqual(self.facts("stop", {"agent": aid(1)})["affected"], [])

    def test_a_busy_agent_whose_session_is_gone(self):
        self.put_record(record(1, repo_root=self.repo, state="working"))
        self.session(S_MAIN, self.repo)
        self.assertEqual(self.facts("stop", {"agent": aid(1)})["affected"], [])


class Adopt(Facts):
    def test_a_live_session(self):
        self.session(S_MAIN, self.repo, "the user's")
        got = self.verb("adopt", "--session", S_MAIN)
        self.assertEqual(self.ids(got), [S_MAIN])
        self.assertEqual(got["target"], {"session": S_MAIN})
        self.assertEqual(got["unknown"], [])

    def test_a_dead_session_is_unknown(self):
        self.session(S_DISJ, self.repo)
        got = self.facts("adopt", {"session": S_MAIN})
        self.assertEqual(got["affected"], [])
        self.assertEqual([(u["kind"], u["id"]) for u in got["unknown"]], [("session", S_MAIN)])

    def test_a_session_in_another_repo_is_exit_2(self):
        self.session(S_MAIN, self.make_repo("other"))
        self.assertIn("is not in", self.verb("adopt", "--session", S_MAIN, code=2))

    def test_not_a_uuid_is_exit_2(self):
        self.assertIn("not a session id", self.verb("adopt", "--session", "nope", code=2))


class Unknowns(Facts):
    def test_unreadable_session_files(self):
        self.scene()
        self.session(S_MAIN, self.repo)
        shutil.rmtree(self.sessions)
        os.makedirs(self.sessions)
        got = self.facts("merge", {"branch": "feat"})
        self.assertEqual(got["affected"], [])
        self.assertEqual(got["unknown"], [{"kind": "sessions", "id": "",
                                          "why": "cannot read Claude Code's session files"}])

    def test_the_verb_works_whatever_the_gate(self):
        self.ok("setting", "set", "project_agents", "off")
        self.assertEqual(self.verb("merge", "--branch", "main")["unknown"][0]["kind"], "sessions")


class Rules(Facts):
    def test_one_target_exactly(self):
        for args in (("merge", "--agent", aid(1)), ("push", "--session", S_MAIN), ("forget", "--branch", "x"),
                     ("stop", "--session", S_MAIN), ("adopt", "--branch", "x")):
            self.assertIn("takes exactly", self.verb(*args, code=2))
        rc, out, err = self.run_orch("project-agents", "clash", self.repo, "--for", "merge", "--json")
        self.assertEqual(rc, 2)
        rc, out, err = self.run_orch("project-agents", "clash", self.repo, "--for", "merge", "--branch", "main",
                                     "--agent", aid(1), "--json")
        self.assertEqual(rc, 2)
        with self.assertRaises(OrchError):
            clash.facts(self.repo, "merge", {"agent": aid(1)}, None)

    def test_a_bad_caller_is_exit_2(self):
        self.assertIn("not a session id", self.verb("merge", "--branch", "main", "--caller", "x", code=2))

    def test_the_caller_is_left_out(self):
        self.scene()
        self.session(ASKER, self.repo)
        self.session(S_MAIN, self.repo)
        got = self.verb("merge", "--branch", "feat", "--caller", ASKER)
        self.assertEqual(self.ids(got), [S_MAIN])

    def test_names_are_cleaned(self):
        self.scene()
        raw = sessionfacts.Entry(99991999, S_MAIN, self.repo, "ev\x07il ‮gnp.exe\x1b[31m")
        facts = sessionfacts.Facts("ok", (raw,), frozenset())
        with mock.patch.object(sessionfacts, "read", return_value=facts):
            got = self.facts("merge", {"branch": "feat"})
        name = self.entry(got, S_MAIN)["name"]
        self.assertEqual(name, "evil gnp.exe[31m")
        self.assertNotIn("\x07", json.dumps(got))

    def test_the_session_files_name_with_controls(self):
        self.scene()
        self.session(S_MAIN, self.repo, "a\x07b‮c")
        self.assertEqual(self.entry(self.facts("merge", {"branch": "feat"}), S_MAIN)["name"], "abc")

    def test_nothing_is_written(self):
        self.scene()
        self.session(S_MAIN, self.repo)
        self.task("t", self.over, DRV_DEAD)

        def snapshot():
            out = {}
            for top in (self.home, self.usage_home):
                for dirpath, _, files in os.walk(top):
                    for name in files:
                        path = os.path.join(dirpath, name)
                        out[path] = (os.path.getmtime(path), os.path.getsize(path))
            return out, sorted(os.listdir(store.root())) if os.path.isdir(store.root()) else None
        before = snapshot()
        self.facts("merge", {"branch": "feat"})
        self.facts("push", {"branch": "feat"})
        self.verb("merge", "--branch", "feat")
        self.assertEqual(snapshot(), before)

    def test_a_link_as_a_worktree_name_is_just_data(self):
        self.assertEqual(clash.parse_target("merge", branch="x"), {"branch": "x"})
        self.assertEqual(clash.parse_target("forget", agent="x"), {"agent": "x"})
        with self.assertRaises(OrchError):
            clash.parse_target("sing", branch="x")


if __name__ == "__main__":
    unittest.main()
