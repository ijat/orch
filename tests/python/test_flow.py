"""Composite commands: spawn, return, end, ask, answer, checkpoint, resume. Neutral fixtures only."""
import json
import os
import re
import shutil
import subprocess
import sys
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "plugin", "bin"))

import shexec  # noqa: E402
import test_core as core  # noqa: E402
from orchlib import flow, questions as qs, status as st, taskmap  # noqa: E402

T = "myapp/add-login"


class FlowBase(core.Base):
    auto_brief = True       # a spawn of a briefed role finds a fresh brief; the TestSpawnBrief cases turn this off

    def setUp(self):
        core.Base.setUp(self)
        # In-process calls (tierguard.decide) write their log under ORCH_DATA: keep it in the temp dir, never the live orch-data.
        # Only here: test_core.Base must leave ORCH_DATA unset, other suites assert the ORCH_DIR-only paths.
        self.data = os.path.join(self.tmp, "orch-data")
        patch = mock.patch.dict(os.environ, {"ORCH_DATA": self.data})
        patch.start()
        self.addCleanup(patch.stop)
        self.usage_n = 0
        self.d = self.init()

    def put_brief(self, role, mtime=None):
        """A brief file of the kind `orch brief` writes for `role` (the spawn guard reads only names and mtimes)."""
        name = {"implementer": "implement-s1.md", "code-reviewer": "review-code-r1.md",
                "security-reviewer": "review-security-r1.md", "director": "director-s1.md"}[role]
        path = os.path.join(self.d, "briefs", name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("# Brief\n")
        self.brief_n = getattr(self, "brief_n", 0) + 1
        if mtime is None:
            mtime = time.time() + self.brief_n          # each call newer than the one before, whatever the clock resolution
        os.utime(path, (mtime, mtime))
        return path

    def run_orch(self, *argv, **kw):
        """Task commands default to -t T."""
        argv = list(argv)
        if self.auto_brief and argv[:1] == ["spawn"] and len(argv) > 1 and argv[1] in flow.BRIEF_PREFIXES:
            self.put_brief(argv[1])
        if "-t" not in argv and argv and argv[0] in ("spawn", "return", "end", "ask", "answer", "answers", "checkpoint"):
            argv += ["-t", T]
        return core.Base.run_orch(self, *argv, **kw)

    def fake_usage(self, code, line):
        self.usage_n += 1
        path = os.path.join(self.tmp, "usage%d.sh" % self.usage_n)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("#!/bin/sh\necho '%s'\nexit %d\n" % (line, code))
        os.chmod(path, 0o755)
        if os.name == "nt":   # CreateProcess cannot run a `#!` script: name Git's sh, quoted (its path has a space)
            return {"ORCH_USAGE_CMD": '"%s" "%s"' % (shexec.SH, path)}
        return {"ORCH_USAGE_CMD": path}

    @property
    def ok_usage(self):
        return self.fake_usage(0, "state=OK 5h=31 5h_age=4 7d=60 7d_age=4 reset_in=1h")

    def spawn(self, *args, **kw):
        kw.setdefault("env", self.ok_usage)
        return self.ok("spawn", *args, **kw)

    def journal(self):
        return self.journal_lines(self.d)

    def kinds(self):
        return [r["kind"] for r in self.journal()]

    def log_lines(self):
        return self.read(self.d, "log.md").decode().splitlines()

    def snapshot(self):
        return core.tree_hash(self.d)


class TestSpawn(FlowBase):
    def test_each_usage_exit_code(self):
        cases = [(0, "state=OK 5h=31 5h_age=4 7d=60 7d_age=4", False),
                 (1, "state=WARN 5h=91 5h_age=4 7d=60 7d_age=4", True),
                 (3, "state=STALE 5h=40 5h_age=900 7d=60 7d_age=900", True),
                 (4, "state=UNKNOWN 5h=? 5h_age=? reason=no-cache-sample", True)]
        for code, line, warns in cases:
            before = len(self.journal())
            out, err = self.spawn("implementer", "--agent", "orch:implementer", "--tier", "sonnet/high",
                                  env=self.fake_usage(code, line))
            self.assertIn("usage: " + line, out)
            self.assertEqual(err.count("warning:") if warns else err, 1 if warns else "", (code, err))
            if warns:
                self.assertIn(line, err)
            rec = self.journal()[-1]
            self.assertEqual((rec["kind"], len(self.journal()) - before), ("spawn", 1))
            want5 = int(re.search(r"5h=(\d+)", line).group(1)) if re.search(r"5h=(\d+)", line) else None
            self.assertEqual(rec["usage_5h"], want5)
        self.assertIsNone(self.journal()[-1]["usage_5h"])
        self.assertEqual(self.journal()[-1]["usage_7d"], None)

    def test_stop_refuses_and_writes_only_a_log_line(self):
        journal_before = self.read(self.d, "journal.jsonl")
        status_before = self.read(self.d, "status.md")
        err = self.refuse(2, "spawn", "implementer", "--agent", "orch:implementer", "--tier", "sonnet/high",
                          "--reason", "r", "--tradeoff", "t",
                          env=self.fake_usage(2, "state=STOP 5h=96 5h_age=2 7d=70 7d_age=2"))
        self.assertIn("spawn refused: usage STOP (5h 96%) est=? line=?", err)
        self.assertEqual(self.read(self.d, "journal.jsonl"), journal_before)
        self.assertEqual(self.read(self.d, "status.md"), status_before)
        self.assertTrue(self.log_lines()[-1].endswith("orchestrator: spawn refused: usage STOP (5h 96%) est=? line=?"))
        err = self.refuse(2, "spawn", "implementer", "--agent", "orch:implementer", "--tier", "sonnet/high",
                          env=self.fake_usage(2, "state=STOP 5h=96 5h_age=2 7d=70 7d_age=2 reset_5h=1 "
                                                 "reset_in=1h0m est=97.2 line=96.5"))
        self.assertIn("spawn refused: usage STOP (5h 96%) est=97.2 line=96.5 — state=STOP", err)

    def test_usage_command_that_cannot_run_is_unknown_not_fatal(self):
        out, err = self.spawn("planner", "--agent", "orch:planner", "--tier", "opus/high",
                              env={"ORCH_USAGE_CMD": os.path.join(self.tmp, "no-such-script")})
        self.assertIn("state=UNKNOWN", out)
        self.assertIn("warning: usage UNKNOWN", err)
        self.assertIsNone(self.journal()[-1]["usage_5h"])

    def test_default_usage_check_is_the_in_process_estimator(self):
        home = os.path.join(self.tmp, "usage-home")
        os.makedirs(home)
        now = int(time.time())
        with open(os.path.join(home, ".statusline-usage-log"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("%d 12 %d 34 %d sess-x\n" % (now - 5, now + 3600, now + 86400))
        env = {"ORCH_USAGE_HOME": home, "ORCH_USAGE_STATE": os.path.join(self.tmp, "usage-state")}
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ORCH_USAGE_CMD", None)
            out, _ = self.ok("spawn", "planner", "--agent", "orch:planner", "--tier", "opus/high", env=env)
        rec = self.journal()[-1]
        self.assertEqual((rec["usage_5h"], rec["usage_7d"]), (12, 34))
        self.assertIn("usage: state=OK 5h=12 ", out)
        self.assertIn("usage wait: not armed — run in background: orch -t myapp/add-login usage wait", out)
        from orchlib import usage
        with mock.patch.dict(os.environ, {}, clear=False), \
                mock.patch.object(usage, "safe_estimate", side_effect=RuntimeError("boom")):
            os.environ.pop("ORCH_USAGE_CMD", None)
            self.assertEqual(flow.run_usage(), (4, None, None, "state=UNKNOWN reason=RuntimeError"))

    def test_tier_choice_escalation_spawn_in_that_order(self):
        out, _ = self.spawn("implementer", "--agent", "orch:implementer", "--tier", "opus/high", "--steps", "3,4",
                            "--reason", "concurrency in step 3", "--alt", "sonnet/high, opus/medium",
                            "--tradeoff", "slower, fewer reviews", "--escalation", "post-failure",
                            "--from", "sonnet/high", "--trigger", "prior_tier_failed", "--note", "round 2",
                            "--basis", "failure | prior_tier_failed")
        self.assertEqual(self.kinds()[-3:], ["tier_choice", "escalation", "spawn"])
        tc, esc, sp = self.journal()[-3:]
        self.assertEqual((tc["role"], tc["tier"], tc["tradeoff"], tc["reason"], tc["alternatives"]),
                         ("implementer", "opus/high", "slower, fewer reviews", "concurrency in step 3",
                          ["sonnet/high", "opus/medium"]))
        self.assertEqual((esc["from"], esc["to"], esc["trigger"], esc["tradeoff"]),
                         ("sonnet/high", "opus/high", "prior_tier_failed", "slower, fewer reviews"))
        self.assertEqual(esc["alternatives"], ["sonnet/high", "opus/medium"])
        self.assertTrue(esc["reason"])
        self.assertEqual((sp["agent"], sp["steps"], sp["usage_5h"], sp["usage_7d"]), ("orch:implementer", [3, 4], 31, 60))
        self.assertEqual(sp["basis"], "failure | prior_tier_failed")
        self.assertIn("journal tier_choice, escalation, spawn", out)
        self.assertLessEqual(len(out.splitlines()), 3)
        self.assertIn("round 2", self.log_lines()[-1])

    def test_no_reason_means_no_tier_choice_and_none_means_no_escalation(self):
        self.spawn("director", "--agent", "orch:director", "--tier", "opus/high", "--escalation", "none")
        self.assertEqual(self.kinds(), ["task_start", "spawn"])
        self.assertEqual(self.journal()[-1]["steps"], None)
        self.assertEqual(self.journal()[-1]["alternatives"] if "alternatives" in self.journal()[-1] else [], [])

    def test_alt_may_be_empty_and_steps_may_be_strings(self):
        self.spawn("implementer", "--agent", "orch:implementer", "--tier", "sonnet/high", "--steps", "M1 phase 1",
                   "--reason", "default", "--tradeoff", "none")
        self.assertEqual(self.journal()[-2]["alternatives"], [])
        self.assertEqual(self.journal()[-1]["steps"], ["M1 phase 1"])

    def test_validation_errors_write_nothing(self):
        self.put_brief("implementer")
        before = self.snapshot()
        base = ["spawn", "implementer", "--agent", "orch:implementer", "--tier", "sonnet/high"]
        env = self.ok_usage
        for extra in (["--reason", "r"],                                         # reason needs tradeoff
                      ["--escalation", "proactive", "--trigger", "plan_flag", "--tradeoff", "t"],   # no --from
                      ["--escalation", "proactive", "--from", "sonnet/high", "--tradeoff", "t"],    # no --trigger
                      ["--escalation", "proactive", "--from", "sonnet/high", "--trigger", "x"],     # no --tradeoff
                      ["--escalation", "sometimes"], ["--tier", "sonnet-high"]):
            argv = list(base)
            if "--tier" in extra:
                argv[argv.index("--tier") + 1] = extra[1]
            else:
                argv += extra
            self.refuse(1, *argv, env=env)
        self.refuse(1, "spawn", "Bad Role", "--agent", "a", "--tier", "sonnet/high", env=env)
        self.refuse(1, "spawn", "planner", "--tier", "sonnet/high", env=env)
        self.assertEqual(self.snapshot(), before)

    def test_program_spawn_carries_the_milestone(self):
        self.ok("set", "shape=roadmap", "milestone=M2 — implementing", "-t", T)
        self.spawn("implementer", "--agent", "orch:implementer", "--tier", "sonnet/high")
        self.assertEqual(self.journal()[-1]["milestone"], 2)


class TestReturn(FlowBase):
    def test_outcome_defaults_to_the_row_state(self):
        self.spawn("implementer", "--agent", "orch:implementer", "--tier", "sonnet/high", "--steps", "1")
        for state in ("done", "blocked", "failed"):
            self.ok("role", "implementer", state, "--step", "1", "--note", "need: a decision" if state == "blocked" else "n", "-t", T)
            out, _ = self.ok("return", "implementer", "--tokens", "5000", "--tool-uses", "40", "--duration-ms", "90000", "-t", T)
            rec = self.journal()[-1]
            self.assertEqual((rec["kind"], rec["outcome"], rec["agent"], rec["tokens"], rec["tool_uses"], rec["duration_ms"]),
                             ("return", state, "orch:implementer", 5000, 40, 90000))
            self.assertIn("row: %s | step: 1" % state, out)
            self.assertEqual("need: a decision" in out, state == "blocked")

    def test_a_row_still_working_is_refused_unless_outcome_is_given(self):
        self.spawn("implementer", "--agent", "orch:implementer", "--tier", "sonnet/high")
        for state in ("in_progress", "waiting", "pending"):
            self.ok("role", "implementer", state, "-t", T)
            before = self.snapshot()
            err = self.refuse(1, "return", "implementer", "-t", T)
            self.assertIn("row not final", err)
            self.assertEqual(self.snapshot(), before)
        self.ok("return", "implementer", "--outcome", "stopped", "-t", T)
        self.assertEqual(self.journal()[-1]["outcome"], "stopped")
        self.assertIsNone(self.journal()[-1]["tokens"])
        self.refuse(1, "return", "implementer", "--outcome", "great", "-t", T)

    def test_unknown_row_needs_an_outcome(self):
        self.refuse(1, "return", "implementer:ui", "-t", T)
        _, err = self.ok("return", "implementer:ui", "--outcome", "done", "-t", T)
        self.assertIn("no earlier spawn", err)
        self.assertIsNone(self.journal()[-1]["agent"])

    def test_matches_the_last_spawn_of_that_role(self):
        self.spawn("implementer", "--agent", "agent-one", "--tier", "sonnet/high")
        self.spawn("implementer", "--agent", "agent-two", "--tier", "sonnet/high")
        self.spawn("planner", "--agent", "agent-three", "--tier", "opus/high")
        self.ok("return", "implementer", "--outcome", "done", "-t", T)
        self.assertEqual(self.journal()[-1]["agent"], "agent-two")

    def test_lists_files_changed_since_the_spawn_minute(self):
        self.spawn("implementer", "--agent", "orch:implementer", "--tier", "sonnet/high", now="2026-03-01T10:30Z")
        old = os.path.join(self.d, "plan.md")
        new = os.path.join(self.d, "notes.md")
        deep = os.path.join(self.d, "artifacts", "out.txt")
        os.makedirs(os.path.dirname(deep))
        for p in (old, new, deep):
            with open(p, "w", encoding="utf-8", newline="\n") as fh:
                fh.write("x")
        t0 = flow.ts_epoch("2026-03-01T10:30Z")
        os.utime(old, (t0 - 120, t0 - 120))
        os.utime(new, (t0 + 600, t0 + 600))
        os.utime(deep, (t0 + 30, t0 + 30))
        self.ok("role", "implementer", "done", "-t", T)
        out, _ = self.ok("return", "implementer", "-t", T)
        line = [l for l in out.splitlines() if l.startswith("changed since spawn")][0]
        self.assertIn("(2026-03-01T10:30Z)", line)
        self.assertIn("notes.md", line)
        self.assertIn(os.path.join("artifacts", "out.txt"), line)
        self.assertNotIn("plan.md", line)
        self.assertNotIn("status.md", line)
        self.assertNotIn(".orch.lock", line)

    NOTES = ("# Notes\n\n## implementer — step 3\n\ncontract-check: step 3\n- [x] item one — evidence one\n"
             "- [ ] item two — not done\n\ncontract-check: step 4\n- [x] other step\n\nTrailing prose.\n")

    def test_haiku_return_prints_the_contract_check_blocks_verbatim(self):
        with open(os.path.join(self.d, "notes.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(self.NOTES)
        self.spawn("implementer", "--agent", "orch:implementer", "--tier", "haiku/medium", "--steps", "3")
        self.ok("role", "implementer", "done", "-t", T)
        out, _ = self.ok("return", "implementer", "-t", T)
        self.assertIn("contract-check: step 3\n- [x] item one — evidence one\n- [ ] item two — not done\n", out)
        self.assertNotIn("step 4", out)
        self.assertNotIn("Trailing prose", out)

    def test_haiku_return_says_when_a_block_is_missing_and_other_tiers_print_none(self):
        with open(os.path.join(self.d, "notes.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(self.NOTES)
        self.spawn("implementer", "--agent", "orch:implementer", "--tier", "haiku/medium", "--steps", "3,9")
        self.ok("role", "implementer", "done", "-t", T)
        out, _ = self.ok("return", "implementer", "-t", T)
        self.assertIn("contract-check: step 3", out)
        self.assertIn("no contract-check block in notes.md for step 9", out)
        self.spawn("implementer", "--agent", "orch:implementer", "--tier", "sonnet/high", "--steps", "3")
        out, _ = self.ok("return", "implementer", "-t", T)
        self.assertNotIn("contract-check", out)


class TestEnd(FlowBase):
    def write_retro(self, body="# Retro: add-login\n\n- outcome: merged\n"):
        with open(os.path.join(self.d, "retro.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(body)

    def test_retro_must_exist_and_differ_from_the_template(self):
        before = self.snapshot()
        self.assertIn("missing", self.refuse(1, "end", "merged", "-t", T))
        with open(os.path.join(core.BIN, "..", "skills", "orchestrate", "templates", "retro.md"), encoding="utf-8") as fh:
            self.write_retro(fh.read().replace("<task-slug>", "add-login"))
        before = self.snapshot()
        self.assertIn("template", self.refuse(1, "end", "merged", "-t", T))
        self.assertEqual(self.snapshot(), before)
        self.write_retro()
        self.ok("end", "merged", "-t", T)

    def test_force_skips_the_retro_check(self):
        self.ok("end", "declined", "--force", "-t", T)
        self.assertEqual(self.journal()[-1]["outcome"], "declined")

    def test_end_writes_task_end_and_final_state(self):
        self.write_retro()
        self.ok("set", "review_round=2/3", "-t", T)
        out, _ = self.ok("end", "merged", "-t", T)
        rec = self.journal()[-1]
        self.assertEqual((rec["kind"], rec["outcome"], rec["rounds"]), ("task_end", "merged", 2))
        self.assertEqual(st.Status.load(os.path.join(self.d, "status.md")).get("task_state"), "done")
        self.assertIn("ended: merged (task_state done); review rounds 2/3", out)

    def test_end_writes_the_map_pages(self):
        self.write_retro()
        self.ok("end", "merged", "-t", T)
        for folder in (self.d, os.path.dirname(self.d)):
            self.assertIn(b"Generated by orch map build", self.read(folder, "map.md"))

    def test_a_map_build_error_is_only_a_warning(self):
        self.write_retro()
        with mock.patch.object(taskmap, "build", side_effect=RuntimeError("boom")):
            out, err = self.ok("end", "merged", "-t", T)
        self.assertIn("ended: merged", out)
        self.assertNotIn("map", out)
        self.assertIn("map pages not built: boom", err)
        self.assertEqual(self.journal()[-1]["kind"], "task_end")

    def test_abandoned_sets_abandoned_and_every_outcome_is_accepted(self):
        self.write_retro()
        self.ok("end", "abandoned", "-t", T)
        self.assertEqual(st.Status.load(os.path.join(self.d, "status.md")).get("task_state"), "abandoned")
        for i, outcome in enumerate(("declined", "failed_merge", "handed_to_user")):
            self.init(slug="t%d" % i)
            with open(os.path.join(self.tdir(slug="t%d" % i), "retro.md"), "w", encoding="utf-8", newline="\n") as fh:
                fh.write("# Retro\n- outcome: %s\n" % outcome)
            self.ok("end", outcome, "-t", "myapp/t%d" % i)
        self.refuse(1, "end", "finished", "-t", T)

    def test_ending_twice_is_refused_unless_forced(self):
        self.write_retro()
        self.ok("end", "merged", "-t", T)
        before = self.snapshot()
        self.assertIn("already ended", self.refuse(2, "end", "merged", "-t", T))
        self.assertEqual(self.snapshot(), before)
        self.ok("end", "merged", "--force", "-t", T)
        self.assertEqual(self.kinds().count("task_end"), 2)

    def test_digest_content_and_size(self):
        self.write_retro()
        self.spawn("implementer", "--agent", "orch:implementer", "--tier", "sonnet/high",
                   env=self.fake_usage(0, "state=OK 5h=20 5h_age=1 7d=50 7d_age=1"))
        self.ok("return", "implementer", "--outcome", "done", "--tokens", "1000", "-t", T)
        self.spawn("code-reviewer", "--agent", "orch:code-reviewer", "--tier", "sonnet/high",
                   env=self.fake_usage(1, "state=WARN 5h=92 5h_age=1 7d=61 7d_age=1"))
        self.ok("return", "code-reviewer", "--outcome", "done", "--tokens", "2500", "-t", T)
        self.ok("journal", "auto_merge", "sha=abc1234567890", "base=main", "branch=orch/add-login",
                "revert=git revert -m 1 abc1234567890", "-t", T)
        self.ok("journal", "merge_point", "milestone:=1", "sha=def4567890123", "backmerge:=null", "tree_equal:=null", "-t", T)
        self.ok("journal", "auto_security", "areas=auth,parser", "ran:=true", "rule=step5", "-t", T)
        self.ok("journal", "auto_security", "areas=", "ran:=false", "rule=late", "-t", T)
        self.ok("ask", "Pick a colour", "--options", "red :: warm|blue :: cool", "--recommended", "blue", "--reversible", "yes",
                "--assume", "blue", "-t", T)
        self.ok("ask", "Drop the old API?", "--blocks", "2", "-t", T)
        out, _ = self.ok("end", "merged", "-t", T)
        lines = out.splitlines()
        self.assertLessEqual(len(lines), 25)
        self.assertIn("merge (auto): abc123456789 into main; revert: git revert -m 1 abc1234567890", out)
        self.assertIn("backmerge: null: task branch not caught up — next merge point will ask", out)
        self.assertIn("assumed decisions: 1", out)
        self.assertIn("blue (orchestrator, reversible true)", out)
        self.assertIn("open questions: 1", out)
        self.assertIn("Q2 (blocks 2): Drop the old API?", out)
        self.assertIn("security: ran (rule step5; areas auth, parser)", out)
        self.assertIn("security: skipped (rule late", out)
        self.assertIn("agent tokens reported: 3500 over 2 returns (reported context sizes, not spend)", out)
        self.assertIn("5h 20%→92%, 7d 50%→61%", out)

    def test_digest_shows_a_changed_assumed_answer_with_its_present_value(self):
        self.write_retro()
        for i in range(4):
            self.ok("ask", "Colour %d?" % i, "--options", "red :: warm|blue :: cool", "--recommended", "blue",
                    "--reversible", "yes", "--assume", "blue", "-t", T)
        self.ok("answer", "4", "red", "--change", "-t", T)
        out, _ = self.ok("end", "merged", "--force", "-t", T)
        self.assertIn("assumed decisions: 4", out)
        self.assertIn("  red (orchestrator, reversible true) (changed by the user)\n", out)
        self.assertEqual(out.count("(changed by the user)"), 1)

    def test_digest_has_no_token_line_when_no_return_reports_tokens(self):
        self.write_retro()
        self.ok("return", "implementer", "--outcome", "done", "-t", T)
        self.ok("journal", "return", "role=code-reviewer", "outcome=done", "tokens:=null", "-t", T)
        out, _ = self.ok("end", "merged", "-t", T)
        self.assertNotIn("agent tokens", out)
        self.assertNotIn("0 over", out)
        self.assertIn("usage: no spawn lines", out)

    def gate_line(self, verdict, **kw):
        """A final_gate line written straight into the journal (these tests have no git repo for `orch journal` to check)."""
        rec = {"ts": "2026-12-20T10:00Z", "repo": "myapp", "task": "add-login", "kind": "final_gate", "verdict": verdict,
               "sha": "a" * 40, "command": "make"}
        rec.update(kw)
        with open(os.path.join(self.d, "journal.jsonl"), "a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(rec) + "\n")

    def merge_line(self):
        self.ok("journal", "auto_merge", "sha=abc1234567890", "base=main", "branch=orch/add-login", "revert=git revert x", "-t", T)

    def test_digest_names_a_merge_that_used_base_red(self):
        self.write_retro()
        names = ["t%d.py: Case%d" % (i, i) for i in range(5)]
        self.gate_line("base_red", base_sha="b" * 40, failures=names, base_failures=names)
        self.merge_line()
        out, _ = self.ok("end", "merged", "-t", T)
        line = [l for l in out.splitlines() if l.startswith("merged on a red base")]
        self.assertEqual(len(line), 1)
        self.assertIn("5 failure(s)", line[0])
        self.assertIn("t0.py: Case0; t1.py: Case1; t2.py: Case2 (+2 more)", line[0])
        self.assertNotIn("t3.py", line[0])
        self.assertIn("bbbbbbbbb", line[0])

    def test_digest_names_every_base_red_merge_of_a_program_once(self):
        self.write_retro()
        for i, sha in ((1, "b" * 40), (2, "c" * 40)):
            names = ["m%d_%d.py: Case" % (i, k) for k in range(2)] + ["shared.py: Same"]
            self.gate_line("base_red", base_sha=sha, failures=names, base_failures=names)
            self.merge_line()                                                  # one merge writes both lines
            self.ok("journal", "merge_point", "milestone:=%d" % i, "sha=def4567890123", "backmerge:=null", "tree_equal:=null", "-t", T)
        out, _ = self.ok("end", "merged", "-t", T)
        line = [l for l in out.splitlines() if l.startswith("merged on a red base")]
        self.assertEqual(len(line), 1)
        self.assertIn("(bbbbbbbbb, ccccccccc)", line[0])
        self.assertIn("5 failure(s)", line[0])                                 # shared.py counted once, each gate line once
        self.assertIn("m1_0.py: Case; m1_1.py: Case; shared.py: Same (+2 more)", line[0])
        self.assertLessEqual(len(out.splitlines()), 25)

    def test_digest_ignores_a_base_red_line_whose_failures_are_not_a_list(self):
        self.write_retro()
        for bad in (5, "abc", None, {"a": 1}, [7, None]):
            self.gate_line("base_red", base_sha="b" * 40, failures=bad)
            self.merge_line()
            out = flow.digest(self.d, "merged", 1, "done")
            line = [l for l in out if l.startswith("merged on a red base")]
            self.assertEqual(len(line), 1, bad)
            self.assertIn("0 failure(s)", line[0], bad)
        self.gate_line("base_red", base_sha="b" * 40, failures=["x.py: Ok", 3])
        self.merge_line()
        self.assertIn("1 failure(s) also red there: x.py: Ok", [l for l in flow.digest(self.d, "merged", 1, "done") if "red base" in l][0])

    def test_digest_has_no_base_red_line_without_such_a_merge(self):
        self.write_retro()
        self.gate_line("base_red", base_sha="b" * 40, failures=["t.py: C"], base_failures=["t.py: C"])
        self.gate_line("pass")                         # the latest gate line before the merge decides
        self.merge_line()
        out, _ = self.ok("end", "merged", "-t", T)
        self.assertNotIn("red base", out)

    def test_digest_has_no_base_red_line_when_the_red_gate_had_no_merge(self):
        self.write_retro()
        self.gate_line("base_red", base_sha="b" * 40, failures=["t.py: C"], base_failures=["t.py: C"])
        out, _ = self.ok("end", "abandoned", "-t", T)
        self.assertNotIn("red base", out)

    def test_digest_is_capped_at_25_lines(self):
        self.write_retro()
        for i in range(8):
            self.ok("ask", "question %d" % i, "--options", "a :: first|b :: second", "--reversible", "yes", "--assume", "a", "-t", T)
            self.ok("ask", "open %d" % i, "-t", T)
            self.ok("journal", "auto_merge", "sha=s%d" % i, "base=main", "branch=b", "revert=r", "-t", T)
            self.ok("journal", "auto_security", "areas=x", "ran:=true", "rule=step5", "-t", T)
        self.ok("return", "implementer", "--outcome", "done", "--tokens", "10", "-t", T)
        out, _ = self.ok("end", "merged", "-t", T)
        self.assertLessEqual(len(out.splitlines()), 25)
        self.assertIn("agent tokens reported", out)  # the closing lines survive a busy task
        self.assertIn("usage: no spawn lines", out)


class TestFollowUp(FlowBase):
    def path(self):
        return os.path.join(os.path.dirname(self.d), "follow-ups.md")

    def add(self, text="Rename the helper", finding="F3", severity="should-fix", *more):
        return self.ok("follow-up", text, "--finding", finding, "--severity", severity, *(list(more) + ["-t", T]))

    def rows(self):
        return [l for l in self.text().splitlines() if l.startswith("| 20")]

    def text(self):
        with open(self.path(), encoding="utf-8") as fh:
            return fh.read()

    def test_the_first_add_creates_the_file_from_the_template(self):
        self.assertFalse(os.path.exists(self.path()))
        self.add("Rename the helper", "F3", "should-fix", "--file", "src/auth.py")
        text = self.text()
        self.assertTrue(text.startswith("# Follow-ups: myapp\n"), text[:40])
        self.assertIn("| date (UTC) | task | finding | severity | file | text |", text)
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        self.assertRegex(rows[0], r"^\| \d{4}-\d\d-\d\dT\d\d:\d\dZ \| add-login \| F3 \| should-fix \| src/auth.py \| Rename the helper \|$")
        rec = self.journal()[-1]
        self.assertEqual((rec["kind"], rec["finding"], rec["severity"], rec["file"], rec["text"]),
                         ("follow_up", "F3", "should-fix", "src/auth.py", "Rename the helper"))

    def test_a_second_add_appends_and_never_rewrites(self):
        self.add()
        first = self.text()
        self.add("Trim the log line", "F4", "nit")
        self.assertTrue(self.text().startswith(first))
        self.assertEqual(len(self.rows()), 2)
        self.assertIn("| F4 | nit | - | Trim the log line |", self.rows()[1])
        self.assertEqual(self.kinds().count("follow_up"), 2)
        self.assertIsNone(self.journal()[-1]["file"])

    def test_text_stays_on_one_line_and_cannot_break_the_table(self):
        self.assertIn("single line", self.refuse(1, "follow-up", "two\nlines", "--finding", "F1", "--severity", "nit", "-t", T))
        self.assertFalse(os.path.exists(self.path()))
        self.add("a | b", "F1", "nit")
        self.assertTrue(self.rows()[0].endswith("| a / b |"), self.rows()[0])

    def test_bad_severity_and_missing_finding_are_refused(self):
        before = self.snapshot()
        self.refuse(1, "follow-up", "x", "--finding", "F1", "--severity", "blocker", "-t", T)
        self.refuse(1, "follow-up", "x", "--severity", "nit", "-t", T)       # --finding is required
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(os.path.exists(self.path()))

    def test_severity_low_is_only_for_an_optional_security_finding(self):
        before = self.snapshot()
        err = self.refuse(1, "follow-up", "x", "--finding", "F1", "--severity", "low", "-t", T)
        self.assertIn("not an S<n> id", err)
        self.assertIn("`- fix: optional`", self.refuse(1, "follow-up", "x", "--finding", "F1", "--severity", "major", "-t", T))
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(os.path.exists(self.path()))

    def test_the_digest_lists_this_tasks_follow_ups_and_prints_nothing_without_any(self):
        retro = "# Retro\n\n- outcome: merged\n"
        for slug in ("quiet", "other"):
            self.init(slug=slug)
            with open(os.path.join(self.tdir(slug=slug), "retro.md"), "w", encoding="utf-8", newline="\n") as fh:
                fh.write(retro)
        with open(os.path.join(self.d, "retro.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(retro)
        self.ok("follow-up", "Other task's row", "--finding", "F9", "--severity", "nit", "-t", "myapp/other")
        out, _ = self.ok("end", "merged", "-t", "myapp/quiet")          # none of its own: no line
        self.assertNotIn("follow-up", out)
        self.add("Rename the helper", "F3", "should-fix")
        self.add("Trim the log line", "F4", "nit")
        out, _ = self.ok("end", "merged", "-t", T)
        self.assertIn("follow-ups parked: 2", out)
        self.assertIn("F3 should-fix: Rename the helper", out)
        self.assertIn("F4 nit: Trim the log line", out)
        self.assertNotIn("Other task's row", out)
        self.assertLessEqual(len(out.splitlines()), 25)


class TestQuestions(FlowBase):
    def qpath(self):
        return os.path.join(self.d, "questions.md")

    def test_ask_creates_the_file_from_the_template_and_numbers_questions(self):
        out, _ = self.ok("ask", "Use SQLite?", "--options", "yes :: use it|no :: skip it", "--recommended", "no", "--blocks", "3,4",
                         "--reversible", "no", "--as", "implementer", "-t", T)
        self.assertIn("Q1 open (blocks 3, 4)", out)
        self.ok("ask", "Second?", "-t", T)
        text = self.read(self.qpath()).decode()
        self.assertTrue(text.startswith("# Questions: add-login\n"))
        self.assertIn("\n## Q1 — Use SQLite?\n- status: open\n- asked by: implementer at 2026-03-01T10:00Z\n"
                      "- blocks: 3, 4\n- reversible: no\n- topic: Use SQLite?\n- options: yes :: use it | no (recommended) :: skip it\n\n## Q2 — Second?\n"
                      "- status: open\n", text)
        self.assertIn("- blocks: all\n- reversible: unknown\n- topic: Second?\n", text.split("## Q2")[1])
        self.assertNotIn("options:", text.split("## Q2")[1])
        self.assertEqual(len(re.findall(r"^## Q\d+ ", text, re.M)), 2)

    def test_ask_logs_exactly_one_line(self):
        n = len(self.log_lines())
        self.ok("ask", "Use SQLite?", "-t", T)
        self.assertEqual(len(self.log_lines()), n + 1)
        self.assertIn("question Q1 parked", self.log_lines()[-1])

    def test_show_and_resume_count_the_questions_ask_writes(self):
        self.ok("ask", "one", "-t", T)
        self.ok("ask", "two", "-t", T)
        self.ok("answer", "1", "done", "-t", T)
        self.assertIn("open questions: 1", self.ok("show", "-t", T)[0])
        self.assertIn("open questions: 1", self.ok("resume", T)[0])

    def test_assume_needs_reversible_yes_and_an_option(self):
        before = self.snapshot()
        self.assertIn("--reversible yes", self.refuse(1, "ask", "Colour?", "--options", "red :: warm|blue :: cool", "--assume", "red", "-t", T))
        self.refuse(1, "ask", "Colour?", "--options", "red :: warm|blue :: cool", "--reversible", "unknown", "--assume", "red", "-t", T)
        self.refuse(1, "ask", "Colour?", "--options", "red :: warm|blue :: cool", "--reversible", "yes", "--assume", "pink", "-t", T)
        self.assertEqual(self.snapshot(), before)

    def test_assume_records_status_answer_and_journal_line(self):
        self.ok("ask", "Colour?", "--options", "red :: warm|blue :: cool", "--recommended", "blue", "--reversible", "yes", "--assume",
                "blue", "--as", "orchestrator", "-t", T)
        text = self.read(self.qpath()).decode()
        self.assertIn("- status: assumed\n", text)
        self.assertIn("- answer: blue (2026-03-01T10:00Z)\n", text)
        rec = self.journal()[-1]
        self.assertEqual((rec["kind"], rec["decision"], rec["reversible"], rec["role"], rec["question"]),
                         ("assumed_decision", "blue", True, "orchestrator", "Q1: Colour?"))
        self.assertIn("assumed blue", self.log_lines()[-1])
        self.assertEqual(qs.open_ones(self.d), [])

    def test_ask_validation(self):
        before = self.snapshot()
        for argv in (["ask", "", "-t", T], ["ask", "x", "--recommended", "a", "-t", T],
                     ["ask", "x", "--options", "a :: one|b :: two", "--recommended", "c", "-t", T],
                     ["ask", "x", "--options", "a :: one||b :: two", "-t", T], ["ask", "x", "--options", "a :: one|a :: two", "-t", T],
                     ["ask", "x", "--blocks", "3;4", "-t", T], ["ask", "x", "--reversible", "maybe", "-t", T],
                     ["ask", "x", "--as", "bad|role", "-t", T]):
            self.refuse(1, *argv)
        self.assertEqual(self.snapshot(), before)

    def test_newlines_in_text_become_spaces(self):
        self.ok("ask", "line one\nline two", "-t", T)
        self.assertIn("## Q1 — line one line two\n", self.read(self.qpath()).decode())

    def test_answer_resolves_only_open_questions(self):
        self.ok("ask", "first", "-t", T)
        self.ok("ask", "second", "-t", T)
        self.ok("ask", "third", "-t", T)
        out, _ = self.ok("answer", "Q2", "go with B\nplease", "-t", T)
        self.assertEqual(out.strip(), "Q2 answered")
        text = self.read(self.qpath()).decode()
        self.assertIn("## Q2 — second\n- status: answered\n", text)
        self.assertIn("- answer: go with B please (2026-03-01T10:00Z)\n", text.split("## Q2")[1].split("## Q3")[0])
        self.assertIn("- status: open", text.split("## Q3")[1])
        self.ok("answer", "3", "--withdraw", "-t", T)
        self.assertIn("- status: withdrawn", self.read(self.qpath()).decode().split("## Q3")[1])
        before = self.snapshot()
        for argv in (["answer", "Q2", "again"], ["answer", "3", "x"], ["answer", "Q9", "x"], ["answer", "Q1"],
                     ["answer", "Q1", "x", "--withdraw"], ["answer", "two", "x"]):
            self.refuse(1, *(argv + ["-t", T]))
        self.assertEqual(self.snapshot(), before)
        self.assertEqual([q.n for q in qs.open_ones(self.d)], [1])

    def test_answer_keeps_every_other_byte_of_the_file(self):
        self.ok("ask", "first", "--options", "a :: one|b :: two", "-t", T)
        self.ok("ask", "second", "-t", T)
        before = self.read(self.qpath()).decode()
        self.ok("answer", "1", "a", "-t", T)
        after = self.read(self.qpath()).decode()
        expect = before.replace("## Q1 \u2014 first\n- status: open\n", "## Q1 \u2014 first\n- status: answered\n")
        expect = expect.replace("- options: a :: one | b :: two\n", "- options: a :: one | b :: two\n- answer: a (2026-03-01T10:00Z)\n")
        self.assertEqual(after, expect)


class TestAskOptions(FlowBase):
    """Step 2: `--options "Label :: explanation|Label !! reason"`, --topic, --group, no caps, the volume warning."""

    def qpath(self):
        return os.path.join(self.d, "questions.md")

    def questions(self):
        return qs.load_questions(self.d)

    def refused_untouched(self, *argv):
        before = self.snapshot()
        err = self.refuse(1, "ask", "x", *argv)
        self.assertEqual(self.snapshot(), before)
        return err

    def test_explanations_and_reasons_are_stored_and_recoverable(self):
        self.ok("ask", "Pick", "--options", "A :: does a|B !! this is deliberately left to you|C (x) :: does c",
                "--recommended", "A", "--reversible", "yes")
        text = self.read(self.qpath()).decode()
        self.assertIn("- options: A (recommended) :: does a | B !! this is deliberately left to you | C (x) :: does c\n", text)
        q = self.questions()[0]
        self.assertEqual(q.options(), [("A", True), ("B", False), ("C (x)", False)])
        self.assertEqual([(o.label, o.kind, o.text, o.recommended) for o in q.option_details()],
                         [("A", "explanation", "does a", True),
                          ("B", "reason", "this is deliberately left to you", False),
                          ("C (x)", "explanation", "does c", False)])

    def test_each_option_needs_exactly_one_separator(self):
        for opts in ("A|B :: x", "A :: x|B", "A :: x !! y words here|B :: z", "A :: x :: y|B :: z",
                     "A !! no way to say more !! twice|B :: z", " :: x|B :: z", "A ::|B :: z", "A !!|B :: z"):
            self.refused_untouched("--options", opts)

    def test_separators_inside_text_are_refused_never_split(self):
        self.refused_untouched("--options", "A :: runs a::b|B :: z")
        self.refused_untouched("--options", "std::vector :: a vector|B :: z")
        self.refused_untouched("--options", "A :: loud!! words|B :: z")

    def test_reason_must_be_real(self):
        for reason in ("", "two words", "n/a", "None", "obvious", "Self-Explanatory", "not needed", "N/A", "not needed obvious none"):
            self.refused_untouched("--options", "A :: x|B !! %s" % reason)
        self.ok("ask", "ok", "--options", "A :: x|B !! the user alone knows this value")
        self.assertEqual(self.questions()[0].option_details()[1].kind, "reason")

    def test_recommended_cannot_use_a_reason(self):
        self.refused_untouched("--options", "A !! only the user can say|B :: z", "--recommended", "A")

    def test_reversible_no_cannot_use_a_reason(self):
        self.refused_untouched("--options", "A :: x|B !! only the user can say", "--reversible", "no")
        self.ok("ask", "fine", "--options", "A :: x|B :: y", "--reversible", "no")
        self.ok("ask", "unknown fine", "--options", "A :: x|B !! only the user can say")
        self.ok("ask", "yes fine", "--options", "A :: x|B !! only the user can say", "--reversible", "yes")

    def test_recommended_and_assume_compare_against_labels_only(self):
        self.refused_untouched("--options", "A :: first|B :: second", "--recommended", "A :: first")
        self.refused_untouched("--options", "A :: first|B :: second", "--recommended", "first")
        self.refused_untouched("--options", "A :: first|B :: second", "--reversible", "yes", "--assume", "second")
        self.ok("ask", "ok", "--options", "A :: first|B :: second", "--recommended", "B", "--reversible", "yes",
                "--assume", "B")
        self.assertIn("- answer: B (", self.read(self.qpath()).decode())

    def test_the_skills_own_ask_example_is_accepted(self):   # F5
        here = os.path.dirname(os.path.abspath(__file__))
        skill = os.path.join(here, "..", "..", "plugin", "skills", "orchestrate", "SKILL.md")
        with open(skill, encoding="utf-8") as fh:
            text = re.sub(r"\s*\n\s*", " ", fh.read())
        m = re.search(r'`orch ask "<question>" --options "([^"]+)" --recommended (\S+) --blocks <steps> --reversible (\w+)`',
                      text)
        self.assertIsNotNone(m)
        self.ok("ask", "example", "--options", m.group(1), "--recommended", m.group(2), "--reversible", m.group(3))

    def test_newline_in_an_option_text_never_loses_a_later_option(self):   # F6
        self.ok("ask", "multi", "--options", "a :: line one\nline two|b :: other\n  more|c\n:: third")
        q = self.questions()[0]
        self.assertEqual([(o.label, o.text) for o in q.option_details()],
                         [("a", "line one line two"), ("b", "other more"), ("c", "third")])
        self.assertEqual(self.read(self.qpath()).decode().count("\n- options:"), 1)

    def test_a_label_over_the_limit_is_refused(self):   # F7: status --json never clips a label
        self.refused_untouched("--options", "%s :: x|B :: y" % ("L" * (qs.LABEL_MAX + 1)))
        self.ok("ask", "fine", "--options", "%s :: x|B :: y" % ("L" * qs.LABEL_MAX))

    def test_label_cannot_end_in_the_recommended_marker(self):
        self.refused_untouched("--options", "A (recommended) :: x|B :: y")

    def test_duplicate_labels_refused(self):
        self.refused_untouched("--options", "A :: x|A :: y")

    def test_old_bare_options_still_read(self):
        os.makedirs(self.d, exist_ok=True)
        with open(self.qpath(), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("# Questions: t\n\n## Q1 \u2014 old\n- status: open\n- options: red | blue (recommended) | std::vector\n")
        q = self.questions()[0]
        self.assertEqual(q.options(), [("red", False), ("blue", True), ("std::vector", False)])
        self.assertEqual([o.kind for o in q.option_details()], [None, None, None])
        out, _ = self.ok("checkpoint", "--ask")
        self.assertIn("old", out)
        self.ok("ask", "new one", "--options", "A :: x|B :: y")   # appending to an old file works
        self.assertEqual([q.n for q in self.questions()], [1, 2])

    def test_no_options_is_allowed(self):
        self.ok("ask", "free text?")
        self.assertNotIn("\n- options:", self.read(self.qpath()).decode().split("## Q1")[1])

    def test_topic_defaults_to_a_clip_and_group_is_optional(self):
        long = "word " * 40
        self.ok("ask", long.strip())
        self.ok("ask", "second", "--topic", "Short title", "--group", "design")
        q1, q2 = self.questions()
        self.assertEqual(len(q1.fields["topic"]), 60)
        self.assertTrue(q1.fields["topic"].endswith("\u2026"))
        self.assertNotIn("group", q1.fields)
        self.assertEqual((q2.fields["topic"], q2.fields["group"]), ("Short title", "design"))

    def test_empty_topic_or_group_refused(self):
        self.refused_untouched("--topic", " ")
        self.refused_untouched("--group", "")

    def test_no_cap_on_options_or_questions(self):
        opts = "|".join("opt%d :: does %d" % (i, i) for i in range(9))
        self.ok("ask", "many", "--options", opts, "--recommended", "opt4")
        self.assertEqual(len(self.questions()[0].options()), 9)
        for i in range(6):
            self.ok("ask", "q%d" % i)
        out, _ = self.ok("checkpoint", "--ask")
        self.assertIn("checkpoint: 7 open, 7 shown", out)

    def test_volume_warning_at_twenty_open_and_still_parks(self):
        for i in range(19):
            rc, out, err = self.run_orch("ask", "q%d" % i, "-t", T)
            self.assertEqual((rc, err), (0, ""))
        rc, out, err = self.run_orch("ask", "q19", "-t", T)
        self.assertEqual(rc, 0)
        self.assertIn("warning: 20 open questions", err)
        self.assertEqual(len(self.questions()), 20)
        rc, out, err = self.run_orch("ask", "q20", "-t", T)
        self.assertEqual(rc, 0)
        self.assertIn("warning: 21 open questions", err)
        self.assertEqual(len(self.questions()), 21)
        self.assertIn("Q21 open", out)

    def test_assumed_questions_do_not_count_toward_the_warning(self):
        for i in range(25):
            rc, out, err = self.run_orch("ask", "a%d" % i, "--options", "x :: ex|y :: why", "--reversible", "yes",
                                         "--assume", "x", "-t", T)
            self.assertEqual((rc, err), (0, ""))


class TestCheckpoint(FlowBase):
    def numbered(self, out):
        """The topics of the listed questions, in order."""
        return [re.match(r"^  Q\d+ \([^)]*\): (.*)$", l).group(1) for l in out.splitlines() if re.match(r"^  Q\d+ \(", l)]

    def test_no_open_questions(self):
        out, _ = self.ok("checkpoint", "--ask", "-t", T)
        self.assertIn("0 open", out)
        rec = self.journal()[-1]
        self.assertEqual((rec["kind"], rec["questions"], rec["asked"]), ("checkpoint", 0, False))

    def test_without_ask_it_lists_and_journals_asked_false(self):
        self.ok("ask", "one", "-t", T)
        out, _ = self.ok("checkpoint", "-t", T)
        self.assertIn("1 open question", out)
        self.assertNotIn("{", out)
        rec = self.journal()[-1]
        self.assertEqual((rec["questions"], rec["asked"]), (1, False))

    def test_order_all_first_then_first_blocked_step_then_none(self):
        self.ok("ask", "none-q", "--blocks", "none", "-t", T)
        self.ok("ask", "ten", "--blocks", "10,11", "-t", T)
        self.ok("ask", "two", "--blocks", "2", "-t", T)
        self.ok("ask", "all-q", "--blocks", "all", "-t", T)
        self.ok("ask", "named", "--blocks", "M1", "-t", T)
        self.ok("ask", "all-too", "--blocks", "all", "-t", T)
        out, _ = self.ok("checkpoint", "--ask", "-t", T)
        self.assertEqual(self.numbered(out), ["all-q", "all-too", "two", "ten", "named", "none-q"])
        self.assertNotIn("stay parked", out)
        rec = self.journal()[-1]
        self.assertEqual((rec["questions"], rec["asked"]), (6, True))

    def test_shows_ten_and_counts_the_rest(self):
        for i in range(13):
            self.ok("ask", "q%02d" % i, "-t", T)
        out, _ = self.ok("checkpoint", "--ask", "-t", T)
        self.assertEqual(self.numbered(out), ["q%02d" % i for i in range(10)])
        self.assertIn("3 more stay parked.", out)
        self.assertIn("10 shown", out)
        rec = self.journal()[-1]
        self.assertEqual((rec["kind"], rec["questions"], rec["asked"]), ("checkpoint", 13, True))
        self.assertEqual(set(rec) - {"ts", "kind", "repo", "slug", "task"}, {"questions", "asked"})   # the line keeps its shape

    def test_ask_points_to_the_panel_and_prints_no_options(self):
        self.ok("ask", "colour", "--options", "red :: warm|blue :: cool", "--recommended", "blue", "--topic", "Colour", "-t", T)
        self.ok("ask", "pick", "--options", "a :: x|b :: y", "--multi", "-t", T)
        out, _ = self.ok("checkpoint", "--ask", "-t", T)
        self.assertIn("Q1 (blocks all): Colour", out)
        self.assertIn("Q2 (blocks all, multi): pick", out)
        self.assertIn("orch-pane", out)
        for gone in ("warm", "cool", "recommended", "Hold on", "`1a", "`ok`", "AskUserQuestion"):
            self.assertNotIn(gone, out.replace("do not open a dialog", ""))

    def test_only_open_questions_are_asked(self):
        self.ok("ask", "a", "-t", T)
        self.ok("ask", "b", "-t", T)
        self.ok("ask", "c", "--options", "x :: ex|y :: why", "--reversible", "yes", "--assume", "x", "-t", T)
        self.ok("answer", "1", "ok", "-t", T)
        out, _ = self.ok("checkpoint", "--ask", "-t", T)
        self.assertEqual(self.numbered(out), ["b"])


class TestAnswers(FlowBase):
    def qpath(self):
        return os.path.join(self.d, "questions.md")

    def setUp(self):
        FlowBase.setUp(self)
        for i in range(1, 5):
            self.ok("ask", "question %d" % i)

    def test_answers_several_at_once_like_answer_does(self):
        n = len(self.log_lines())
        out, _ = self.ok("answers", "Q1", "yes please", "3", "no\nthanks", "Q4", "later")
        self.assertEqual(out.split("\n")[:3], ["Q1 answered", "Q3 answered", "Q4 answered"])
        text = self.read(self.qpath()).decode()
        for q, ans in (("Q1", "yes please"), ("Q3", "no thanks"), ("Q4", "later")):
            block = text.split("## %s " % q)[1].split("\n## ")[0]
            self.assertIn("- status: answered\n", block)
            self.assertIn("- answer: %s (2026-03-01T10:00Z)\n" % ans, block)
        self.assertIn("- status: open\n", text.split("## Q2 ")[1].split("\n## ")[0])
        self.assertEqual([q.n for q in qs.open_ones(self.d)], [2])
        new = self.log_lines()[n:]
        self.assertEqual(len(new), 3)
        self.assertIn("orchestrator: question Q1 answered: yes please", new[0])
        self.assertEqual(text.split("## Q1 ")[1].count("\n- answer:"), 3)

    def test_multi_select_question_takes_labels_joined_by_a_bar(self):
        self.ok("ask", "pick any", "--options", "A :: x|B :: y|C :: z", "--multi")
        self.assertIn("- multi: yes\n", self.read(self.qpath()).decode())
        self.refuse(1, "answer", "Q5", "A|D")
        self.refuse(1, "answer", "Q5", "A|A")
        self.refuse(1, "answers", "Q5", "free text")
        self.ok("answers", "Q5", "A | C")
        self.ok("ask", "pause me", "--options", "A :: x|B :: y", "--multi")
        self.ok("answers", "Q6", "Hold on")
        self.assertIn("- answer: Hold on (", self.read(self.qpath()).decode().split("## Q6 ")[1])
        self.assertIn("- answer: A|C (2026-03-01T10:00Z)\n", self.read(self.qpath()).decode())

    def test_multi_needs_two_options_and_no_assume(self):
        self.refuse(1, "ask", "x", "--multi")
        self.refuse(1, "ask", "x", "--options", "A :: x|B :: y", "--multi", "--reversible", "yes", "--assume", "A")

    def test_after_double_dash_every_text_is_an_answer_even_one_that_looks_like_a_flag(self):
        """The pane passes `-t <task> -- <qid> <text> ...`: no answer text can be read as an option."""
        self.ok("answers", "-t", T, "--", "1", "--auto", "3", "-t other")
        text = self.read(self.qpath()).decode()
        self.assertIn("- answer: --auto (2026-03-01T10:00Z)\n", text.split("## Q1 ")[1].split("\n## ")[0])
        self.assertIn("- answer: -t other (2026-03-01T10:00Z)\n", text.split("## Q3 ")[1].split("\n## ")[0])
        self.assertIn("- status: answered\n", text.split("## Q1 ")[1].split("\n## ")[0])

    def test_via_pane_marks_each_answer_and_old_blocks_still_parse(self):
        self.ok("answers", "--via", "pane", "Q1", "yes please", "3", "no")
        text = self.read(self.qpath()).decode()
        for q in ("Q1", "Q3"):
            block = text.split("## %s " % q)[1].split("\n## ")[0]
            self.assertIn("- status: answered\n", block)
            self.assertIn("- via: pane\n", block)
        self.assertNotIn("via:", text.split("## Q2 ")[1].split("\n## ")[0])
        self.ok("answers", "Q4", "plain")
        self.assertNotIn("via:", self.read(self.qpath()).decode().split("## Q4 ")[1])
        self.assertEqual([q.n for q in qs.load_questions(self.d)], [1, 2, 3, 4])    # blocks with and without the field parse
        self.assertEqual(qs.load_questions(self.d)[0].fields.get("via"), "pane")

    def test_via_takes_only_pane_and_refuses_auto(self):
        before = self.read(self.qpath())
        self.refuse(1, "answers", "--via", "terminal", "Q1", "x")
        self.refuse(1, "answers", "--auto", "--via", "pane", "Q1", "x")
        self.assertEqual(self.read(self.qpath()), before)
        self.refuse(1, "answer", "Q1", "x", "--via", "terminal")
        self.refuse(1, "answer", "Q1", "--withdraw", "--via", "pane")
        self.assertEqual(self.read(self.qpath()), before)

    def test_same_file_as_single_answers(self):
        with open(self.qpath(), "rb") as fh:
            original = fh.read()
        self.ok("answer", "1", "a")
        self.ok("answer", "3", "c")
        one_by_one = self.read(self.qpath())
        with open(self.qpath(), "wb") as fh:
            fh.write(original)
        self.ok("answers", "1", "a", "3", "c")
        self.assertEqual(self.read(self.qpath()), one_by_one)

    def test_any_failure_writes_nothing(self):
        before, log = self.read(self.qpath()), self.read(self.d, "log.md")
        self.ok("answer", "2", "done")   # Q2 is no longer open
        before, log = self.read(self.qpath()), self.read(self.d, "log.md")
        for argv in (["answers", "1", "ok", "2", "again"],        # a closed question
                     ["answers", "1", "ok", "9", "x"],            # an unknown one
                     ["answers", "1", "ok", "1", "twice"],        # a duplicate
                     ["answers", "1", "ok", "3", "   "],          # an empty text
                     ["answers", "1", "ok", "three", "x"],        # a bad id
                     ["answers", "1", "ok", "3"],                 # an odd count
                     ["answers"]):
            self.refuse(1, *argv)
            self.assertEqual(self.read(self.qpath()), before, argv)
            self.assertEqual(self.read(self.d, "log.md"), log, argv)

    def test_a_blocker_in_the_last_pair_leaves_the_file_byte_identical(self):
        before = self.read(self.qpath())
        self.refuse(1, "answers", "1", "a", "2", "b", "3", "c", "99", "z")
        self.assertEqual(self.read(self.qpath()), before)
        self.assertEqual(len(qs.open_ones(self.d)), 4)


class TestAnswersAuto(FlowBase):
    """`orch answers --auto`: the pane's Auto-answer, only for an open `--reversible yes` question's recommended option."""

    def qpath(self):
        return os.path.join(self.d, "questions.md")

    def setUp(self):
        FlowBase.setUp(self)
        self.ok("ask", "Colour?", "--options", "red :: warm|blue :: cool", "--recommended", "blue", "--reversible", "yes")
        self.ok("ask", "Size?", "--options", "s :: small|m :: medium", "--recommended", "m", "--reversible", "yes")
        self.ok("ask", "Delete?", "--options", "yes :: gone|no :: kept", "--recommended", "no", "--reversible", "no")
        self.ok("ask", "Where?", "--options", "a :: here|b :: there", "--recommended", "a")   # reversible unknown
        self.ok("ask", "Free text?", "--reversible", "yes")                                     # no options

    def test_auto_records_assumed_status_answer_journal_and_log_like_ask_assume(self):
        n, j = len(self.log_lines()), len(self.journal())
        out, _ = self.ok("answers", "--auto", "1", "blue", "2", "m", "--as", "pane")
        self.assertEqual(out.split("\n")[:2], ["Q1 assumed blue", "Q2 assumed m"])
        text = self.read(self.qpath()).decode()
        for q, ans in (("Q1", "blue"), ("Q2", "m")):
            block = text.split("## %s " % q)[1].split("\n## ")[0]
            self.assertIn("- status: assumed\n", block)
            self.assertIn("- answer: %s (2026-03-01T10:00Z)\n" % ans, block)
        self.assertEqual([q.n for q in qs.open_ones(self.d)], [3, 4, 5])
        recs = self.journal()[j:]
        self.assertEqual([(r["kind"], r["decision"], r["reversible"], r["role"], r["question"]) for r in recs],
                         [("assumed_decision", "blue", True, "pane", "Q1: Colour?"),
                          ("assumed_decision", "m", True, "pane", "Q2: Size?")])
        new = self.log_lines()[n:]
        self.assertEqual(len(new), 2)
        self.assertIn("pane: question Q1 assumed blue", new[0])

    def test_same_question_file_as_ask_assume(self):
        self.ok("ask", "Colour?", "--options", "red :: warm|blue :: cool", "--recommended", "blue", "--reversible", "yes",
                "--assume", "blue")
        assumed = self.read(self.qpath()).decode().split("## Q6 ")[1]
        self.ok("answers", "--auto", "1", "blue")
        auto = self.read(self.qpath()).decode().split("## Q1 ")[1].split("\n## ")[0]
        key = lambda block: [l.split(" (")[0] for l in block.splitlines() if l.startswith(("- status", "- answer"))]  # noqa: E731
        self.assertEqual(key(auto), key(assumed.split("\n## ")[0]))

    def test_anything_not_recommended_reversible_or_open_refuses_and_writes_nothing(self):
        self.ok("answer", "5", "done")   # closed (no options, reversible yes)
        before, log, jour = self.read(self.qpath()), self.read(self.d, "log.md"), len(self.journal())
        for argv in (["answers", "--auto", "1", "blue", "2", "s"],         # Q2: s is not the recommended option
                     ["answers", "--auto", "1", "blue", "3", "no"],        # Q3: --reversible no
                     ["answers", "--auto", "1", "blue", "4", "a"],         # Q4: reversible unknown
                     ["answers", "--auto", "1", "red"],                    # not recommended
                     ["answers", "--auto", "1", "Blue"],                   # label must match exactly
                     ["answers", "--auto", "1", "blue", "5", "x"],         # no options, already answered
                     ["answers", "--auto", "1", "blue", "9", "x"],         # unknown id
                     ["answers", "--auto", "1", "blue", "1", "blue"]):     # duplicate
            self.refuse(1, *argv)
            self.assertEqual(self.read(self.qpath()), before, argv)
            self.assertEqual(self.read(self.d, "log.md"), log, argv)
            self.assertEqual(len(self.journal()), jour, argv)

    def test_a_question_without_options_is_never_auto_answered(self):
        before = self.read(self.qpath())
        self.refuse(1, "answers", "--auto", "5", "anything")
        self.assertEqual(self.read(self.qpath()), before)

    def test_without_auto_answers_still_closes_as_answered(self):
        self.ok("answers", "1", "blue")
        self.assertIn("- status: answered\n", self.read(self.qpath()).decode().split("## Q1 ")[1].split("\n## ")[0])


class TestResume(FlowBase):
    def put(self, name, text):
        with open(os.path.join(self.d, name), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)

    def test_resume_is_read_only(self):
        self.ok("ask", "q", "-t", T)
        self.put("plan.md", "# Plan\n\n### Step 1 — a\n")
        # no lock file is created by a read: remove the one the setup commands left
        os.unlink(os.path.join(self.d, ".orch.lock"))
        before = core.tree_hash(self.root)
        self.ok("resume", T)
        self.ok("resume", "add-login")
        self.ok("resume", self.d)
        self.ok("-t", T, "resume")
        self.assertEqual(core.tree_hash(self.root), before)

    def test_every_state_has_a_suggestion_and_unknown_falls_back(self):
        want = {"planning": "spawn planner", "awaiting_approval": "plan gate", "implementing": "orch brief implement",
                "reviewing": "review", "awaiting_merge": "orch merge", "paused_usage_limit": "usage wait --until-reset",
                "paused_user": "ask before going on", "done": "nothing to resume", "abandoned": "nothing to resume"}
        for state, text in want.items():
            self.ok("set", "task_state=%s" % state, "-t", T)
            out, _ = self.ok("resume", T)
            self.assertIn("state: %s" % state, out)
            line = [l for l in out.splitlines() if l.startswith("suggested next (verify):")]
            self.assertEqual(len(line), 1)
            self.assertIn(text, line[0], state)
        with open(os.path.join(self.d, "status.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("# Status\n\n- task_state: holding_at_gate\n\n| role | state |\n|---|---|\n| orchestrator | in_progress |\n")
        out, _ = self.ok("resume", T)
        self.assertIn("state: holding_at_gate", out)
        self.assertIn("suggested next (verify): read status.md and log.md", out)

    def test_packet_content(self):
        self.ok("role", "implementer", "in_progress", "--step", "2", "--note", "working", "-t", T)
        self.ok("ask", "Use SQLite?", "--blocks", "3", "-t", T)
        self.put("plan.md", "# Plan\n\n### Step 1 — a\n\n### Step 2 — b\n\n## Revision 1\n\n### Step 2 — changes\n\n### Step 3 — c\n")
        out, _ = self.ok("resume", T)
        self.assertLessEqual(len(out.splitlines()), 40)
        self.assertIn("task: myapp/add-login", out)
        self.assertIn("state: planning  mode: standard  shape: tbd (planner decides)  milestone: n/a", out)
        self.assertIn("plan: %s (3 steps)" % os.path.join(self.d, "plan.md"), out)
        self.assertIn("  implementer | in_progress | 2 | working", out)
        self.assertIn("open questions: 1", out)
        self.assertIn("  Q1 (blocks 3): Use SQLite?", out)
        self.assertIn("log (last 8):", out)
        self.assertIn("orchestrator: question Q1 parked", out)

    def test_the_packet_stays_within_40_lines(self):
        for i in range(14):
            self.ok("role", "implementer:p%d" % i, "pending", "-t", T)
            self.ok("log", "event %d" % i, "-t", T)
            self.ok("ask", "question %d" % i, "-t", T)
        out, _ = self.ok("resume", T)
        lines = out.splitlines()
        self.assertLessEqual(len(lines), 40)
        self.assertIn("suggested next (verify):", lines[-1])
        self.assertIn("event 13", out)
        self.assertNotIn("event 5\n", out)

    def test_value_rule_patterns(self):
        real = os.path.join(self.tmp, "Projects", "My App")
        os.makedirs(real)
        cases = [
            ({"repo": "/home/u/Projects/myapp (main, no worktree)", "worktree": "none (user: no worktree)",
              "base_branch": "main (direct, no worktree)"},
             ["repo: /home/u/Projects/myapp (missing)", "worktree: none", "base: main"]),
            ({"repo": real, "worktree": "<pending>|not yet created", "base_branch": "<branch>"},
             ["repo: %s" % real, "worktree: unknown", "base: unknown"]),
            ({"repo": real + " (main)", "worktree": "not yet created", "base_branch": "main"},
             ["repo: %s" % real, "worktree: not yet created", "base: main"]),
            ({"repo": "/abs/path/to/repo", "worktree": "/home/u/Projects/My App/.claude/worktrees/orch-x",
              "base_branch": "main"},
             ["repo: /abs/path/to/repo (missing)", "worktree: /home/u/Projects/My App/.claude/worktrees/orch-x (missing)"]),
        ]
        for fields, expect in cases:
            self.ok("set", *["%s=%s" % kv for kv in fields.items()] + ["-t", T])
            out, _ = self.ok("resume", T)
            for line in expect:
                self.assertIn(line + "\n", out)
            self.assertNotIn("(main", out)

    def git(self, repo, *args):
        env = {"PATH": os.environ.get("PATH", ""), "HOME": self.home, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x",
               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@x"}
        subprocess.run(["git", "-C", repo] + list(args), env=env, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def test_branch_tip_and_commits_ahead(self):
        if not shutil.which("git"):
            self.skipTest("git not installed")
        repo = os.path.join(self.tmp, "Projects", "My App")
        os.makedirs(repo)
        self.git(repo, "init", "-q", "-b", "main")
        self.git(repo, "commit", "-q", "--allow-empty", "-m", "one")
        self.ok("set", "repo=%s (main)" % repo, "base_branch=main", "-t", T)
        out, _ = self.ok("resume", T)
        self.assertIn("branch: orch/add-login does not exist in the repo yet", out)
        self.git(repo, "checkout", "-q", "-b", "orch/add-login")
        self.git(repo, "commit", "-q", "--allow-empty", "-m", "two")
        self.git(repo, "commit", "-q", "--allow-empty", "-m", "three")
        out, _ = self.ok("resume", T)
        tip = subprocess.run(["git", "-C", repo, "rev-parse", "--short=10", "HEAD"], stdout=subprocess.PIPE,
                             encoding="utf-8", errors="replace").stdout.strip()
        self.assertIn("branch: orch/add-login tip %s, 2 commit(s) ahead of main" % tip, out)
        self.ok("set", "base_branch=nope", "-t", T)
        self.assertIn("base nope not found", self.ok("resume", T)[0])

    def test_task_branch_none_is_reported_as_not_recorded(self):
        self.ok("set", "task_branch=none (no branch)", "-t", T)
        self.assertIn("branch: no task branch recorded (task_branch: none)", self.ok("resume", T)[0])

    def test_hostile_branch_names_are_not_passed_to_git(self):
        repo = os.path.join(self.tmp, "repo")
        os.makedirs(repo)
        self.ok("set", "repo=%s" % repo, "task_branch=--output=x", "base_branch=main", "-t", T)
        out, _ = self.ok("resume", T)
        self.assertIn("branch: --output=x does not exist", out)
        self.assertFalse(os.path.exists(os.path.join(repo, "x")))

    def test_age_and_the_other_session_warning(self):
        t0 = flow.ts_epoch("2026-03-01T10:00Z")
        for secs, expect_warning, text in ((5 * 60, True, "5 min ago"), (3 * 3600 + 120, False, "3 h 2 min ago"),
                                           (3 * 86400, False, "4320 min")):
            for name in ("status.md", "log.md", "journal.jsonl"):
                os.utime(os.path.join(self.d, name), (t0 - secs, t0 - secs))
            out, _ = self.ok("resume", T)
            line = [l for l in out.splitlines() if l.startswith("last activity:")][0]
            self.assertEqual("another session may be active" in line, expect_warning, line)
            if secs < 86400:
                self.assertIn(text, line)
            else:
                self.assertIn("3 days ago", line)

    def test_bare_slug_resolution(self):
        self.init(repo="other", slug="add-login")
        err = self.refuse(1, "resume", "add-login")
        self.assertIn("myapp/add-login", err)
        self.assertIn("other/add-login", err)
        self.ok("resume", "other/add-login")
        self.init(repo="other", slug="fix-menu")
        out, _ = self.ok("resume", "fix-menu")
        self.assertIn("task: other/fix-menu", out)
        self.assertIn("no task with slug", self.refuse(1, "resume", "nothing-here"))

    def test_task_without_status_md_is_an_error(self):
        os.unlink(os.path.join(self.d, "status.md"))
        self.assertIn("no status.md", self.refuse(1, "resume", self.d))
        self.refuse(1, "resume")


class TestRegistered(FlowBase):
    def test_commands_list_has_every_composite_and_the_dev_guard_applies(self):
        out, _ = self.ok("commands")
        for name in ("spawn", "return", "end", "ask", "answer", "checkpoint", "resume"):
            self.assertIn(name, out.split())
        before = core.tree_hash(self.home)
        e = {"PATH": os.environ.get("PATH", ""), "HOME": self.home, "PYTHONDONTWRITEBYTECODE": "1"}
        for argv in (["spawn", "planner", "--agent", "a", "--tier", "opus/high", "-t", T], ["return", "planner", "-t", T],
                     ["end", "merged", "-t", T], ["ask", "q", "-t", T], ["answer", "1", "x", "-t", T],
                     ["checkpoint", "-t", T]):
            r = subprocess.run([sys.executable, core.LAUNCHER] + argv, env=e, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, encoding="utf-8", errors="replace")
            self.assertEqual(r.returncode, 1, argv)
            self.assertIn("development copy: set ORCH_DIR", r.stderr)
        self.assertEqual(core.tree_hash(self.home), before)


class TestReuse(FlowBase):
    BASE = ("implementer", "--agent", "orch:implementer")

    def at(self, ts):
        env = dict(self.ok_usage)
        env["ORCH_NOW"] = ts
        return env

    def first(self, tier="sonnet/high", outcome="done"):
        self.ok("spawn", *self.BASE, "--tier", tier, env=self.at("2026-03-01T10:00Z"))
        self.ok("return", "implementer", "--outcome", outcome, env=self.at("2026-03-01T10:10Z"))

    def reuse(self, ts, tier="sonnet/high"):
        basis = ("--basis", "signal | flag") if tier == "opus/medium" else ()
        return ("spawn",) + self.BASE + ("--tier", tier, "--reused") + basis, self.at(ts)

    def test_a_warm_implementer_is_reused_and_journaled(self):
        self.first()
        argv, env = self.reuse("2026-03-01T11:05Z")      # 55 minutes idle
        self.ok(*argv, env=env)
        self.assertIs(self.journal()[-1]["reused"], True)

    def test_a_fresh_spawn_has_no_reused_field(self):
        self.first()
        self.assertNotIn("reused", [r for r in self.journal() if r["kind"] == "spawn"][-1])

    def test_a_reused_spawn_records_the_agent_id(self):
        self.first()
        argv, env = self.reuse("2026-03-01T10:20Z")
        self.ok(*argv, "--agent-id", "a1e4c52b3c64b081d", env=env)
        spawn = self.journal()[-1]
        self.assertEqual((spawn["agent_id"], spawn["reused"]), ("a1e4c52b3c64b081d", True))

    def test_a_bad_agent_id_exits_2_and_writes_nothing(self):
        self.first()
        before = self.snapshot()
        for bad in ("../x", "", "abc12", "A1e4c52b3c64", "a1e4c52b3c64\n", "a" * 65):
            argv, env = self.reuse("2026-03-01T10:20Z")
            self.assertIn("--agent-id", self.refuse(2, *argv, "--agent-id", bad, env=env), repr(bad))
        self.assertEqual(self.snapshot(), before)

    def test_a_spawn_without_agent_id_has_no_agent_id_key(self):
        self.first()
        argv, env = self.reuse("2026-03-01T10:20Z")
        self.ok(*argv, env=env)
        for rec in self.journal():
            self.assertNotIn("agent_id", rec)

    def test_each_refusal_writes_nothing(self):
        cases = [("sonnet/high", "done", "2026-03-01T11:06Z", "sonnet/high", "idle"),
                 ("sonnet/high", "blocked", "2026-03-01T10:20Z", "sonnet/high", "returned blocked"),
                 ("sonnet/high", "done", "2026-03-01T10:20Z", "opus/medium", "ran at"),
                 ("haiku/medium", "done", "2026-03-01T10:20Z", "haiku/medium", "haiku")]
        for tier, outcome, ts, want, text in cases:
            self.setUp()
            self.first(tier, outcome)
            before = self.snapshot()
            argv, env = self.reuse(ts, want)
            self.assertIn(text, self.refuse(1, *argv, env=env))
            self.assertEqual(self.snapshot(), before)

    def test_nothing_to_reuse_is_refused(self):
        argv, env = self.reuse("2026-03-01T10:20Z")
        self.assertIn("no returned implementer", self.refuse(1, *argv, env=env))

    def test_a_running_implementer_is_not_reused(self):
        self.ok("spawn", *self.BASE, "--tier", "sonnet/high", env=self.at("2026-03-01T10:00Z"))
        argv, env = self.reuse("2026-03-01T10:05Z")
        self.assertIn("no returned implementer", self.refuse(1, *argv, env=env))

    def reviewer_first(self, role, agent, tier="opus/high"):
        self.ok("spawn", role, "--agent", agent, "--tier", tier, env=self.at("2026-03-01T10:00Z"))
        self.ok("return", role, "--outcome", "done", env=self.at("2026-03-01T10:10Z"))

    def test_a_warm_reviewer_is_reused_and_its_return_is_journaled_normally(self):
        for role, agent in (("code-reviewer", "orch:code-reviewer"), ("security-reviewer", "orch:security-reviewer")):
            self.setUp()
            self.reviewer_first(role, agent)
            self.ok("spawn", role, "--agent", agent, "--tier", "opus/high", "--reused", env=self.at("2026-03-01T11:05Z"))
            spawn = [r for r in self.journal() if r["kind"] == "spawn"][-1]
            self.assertEqual((spawn["role"], spawn["reused"]), (role, True))
            self.ok("return", role, "--outcome", "done", env=self.at("2026-03-01T11:30Z"))
            ret = [r for r in self.journal() if r["kind"] == "return"][-1]
            self.assertEqual((ret["role"], ret["outcome"], ret["agent"]), (role, "done", agent))

    def test_a_reviewer_refusal_names_the_role_and_writes_nothing(self):
        self.reviewer_first("code-reviewer", "orch:code-reviewer")
        self.put_brief("security-reviewer")
        before = self.snapshot()
        err = self.refuse(1, "spawn", "code-reviewer", "--agent", "orch:code-reviewer", "--tier", "opus/high", "--reused",
                          env=self.at("2026-03-01T11:06Z"))
        self.assertIn("idle", err)
        err = self.refuse(1, "spawn", "code-reviewer", "--agent", "orch:code-reviewer", "--tier", "sonnet/high", "--reused",
                          env=self.at("2026-03-01T10:20Z"))
        self.assertIn("last code-reviewer ran at opus/high", err)
        err = self.refuse(1, "spawn", "security-reviewer", "--agent", "orch:security-reviewer", "--tier", "opus/high",
                          "--reused", env=self.at("2026-03-01T10:20Z"))
        self.assertIn("no returned security-reviewer", err)
        self.assertEqual(self.snapshot(), before)

    def test_every_other_role_is_refused(self):
        from orchlib import flow
        for role in ("explorer", "executor", "graph", "implementer:part-a", "reviewer"):
            journal = [{"kind": "spawn", "role": role, "tier": "opus/high"},
                       {"kind": "return", "role": role, "outcome": "done", "ts": "2026-03-01T10:10Z"}]
            self.assertIn("only the implementer, code-reviewer, security-reviewer, planner, plan-reviewer, director, init roles",
                          flow.reuse_refusal(journal, role, "opus/high", "2026-03-01T10:20Z", None))

    def test_planner_and_plan_reviewer_are_reused_under_the_same_conditions(self):
        for role, tier in (("planner", "opus/high"), ("plan-reviewer", "sonnet/high")):
            self.setUp()
            agent = "orch:" + role
            self.ok("spawn", role, "--agent", agent, "--tier", tier, env=self.at("2026-03-01T10:00Z"))
            self.ok("return", role, "--outcome", "done", env=self.at("2026-03-01T10:10Z"))
            self.ok("spawn", role, "--agent", agent, "--tier", tier, "--reused", env=self.at("2026-03-01T11:05Z"))
            spawn = [r for r in self.journal() if r["kind"] == "spawn"][-1]
            self.assertEqual((spawn["role"], spawn["reused"]), (role, True))

    def test_a_planner_at_another_tier_is_refused_and_writes_nothing(self):
        self.ok("spawn", "planner", "--agent", "orch:planner", "--tier", "opus/high", env=self.at("2026-03-01T10:00Z"))
        self.ok("return", "planner", "--outcome", "done", env=self.at("2026-03-01T10:10Z"))
        before = self.snapshot()
        err = self.refuse(1, "spawn", "planner", "--agent", "orch:planner", "--tier", "fable/high", "--reused",
                          "--basis", "failure | need_escalate", env=self.at("2026-03-01T10:20Z"))
        self.assertIn("last planner ran at opus/high", err)
        self.assertEqual(self.snapshot(), before)

    def test_another_milestone_is_refused(self):
        from orchlib import flow
        journal = [{"kind": "spawn", "role": "implementer", "tier": "sonnet/high", "milestone": 1},
                   {"kind": "return", "role": "implementer", "outcome": "done", "ts": "2026-03-01T10:10Z", "milestone": 1}]
        self.assertIn("another milestone", flow.reuse_refusal(journal, "implementer", "sonnet/high", "2026-03-01T10:20Z", 2))
        self.assertIsNone(flow.reuse_refusal(journal, "implementer", "sonnet/high", "2026-03-01T10:20Z", 1))


class TestSpawnBrief(FlowBase):
    """`orch spawn` of an implementer, code-reviewer, security-reviewer or director needs a brief newer than its last spawn."""
    auto_brief = False
    AT = "2026-03-01T10:00Z"
    AGENTS = {"implementer": "orch:implementer", "code-reviewer": "orch:code-reviewer",
              "security-reviewer": "orch:security-reviewer", "director": "orch:director"}

    def sp(self, role, *extra, **kw):
        kw.setdefault("env", dict(self.ok_usage, ORCH_NOW=kw.pop("now", self.AT)))
        return ("spawn", role, "--agent", self.AGENTS.get(role, "orch:" + role), "--tier", "opus/high", "--basis",
                "user | \"opus\"") + extra, kw

    def spawn_ok(self, role, *extra, **kw):
        argv, kw = self.sp(role, *extra, **kw)
        return self.ok(*argv, **kw)

    def spawn_refused(self, role, *extra, **kw):
        argv, kw = self.sp(role, *extra, **kw)
        return self.refuse(2, *argv, **kw)

    def test_each_briefed_role_is_refused_without_a_brief_and_nothing_is_written(self):
        before = self.snapshot()
        for role in self.AGENTS:
            err = self.spawn_refused(role)
            self.assertIn("no fresh brief for %s" % role, err)
            self.assertIn("--no-brief", err)
            self.assertIn("orch brief", err)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.kinds(), ["task_start"])

    def test_a_brief_of_the_roles_own_kind_lets_it_spawn_and_another_roles_does_not(self):
        self.put_brief("code-reviewer")
        self.spawn_refused("implementer")
        self.spawn_refused("security-reviewer")
        self.spawn_ok("code-reviewer")
        self.put_brief("implementer")
        self.spawn_ok("implementer")
        self.assertEqual(self.kinds()[-2:], ["spawn", "spawn"])

    def test_a_fix_brief_counts_for_the_implementer(self):
        os.makedirs(os.path.join(self.d, "briefs"), exist_ok=True)
        with open(os.path.join(self.d, "briefs", "fix-r1.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("# Brief\n")
        self.spawn_ok("implementer")

    def done(self, role, now="2026-03-01T10:10Z"):
        self.ok("return", role, "--outcome", "done", env=dict(self.ok_usage, ORCH_NOW=now))

    def test_the_spawn_line_records_the_brief_it_used(self):
        path = self.put_brief("implementer", mtime=1000.5)
        self.spawn_ok("implementer")
        self.assertEqual([r for r in self.journal() if r["kind"] == "spawn"][-1]["brief_mtime"], os.path.getmtime(path))

    def test_a_spawn_after_a_done_run_needs_a_brief_newer_than_the_one_it_used(self):
        self.put_brief("implementer")
        self.spawn_ok("implementer")
        self.done("implementer")
        err = self.spawn_refused("implementer", now="2026-03-01T10:20Z")
        self.assertIn("no fresh brief for implementer", err)
        self.assertIn("returned done", err)
        self.assertEqual(self.kinds().count("spawn"), 1)
        self.put_brief("implementer")
        self.spawn_ok("implementer", now="2026-03-01T10:20Z")

    def test_a_brief_rewritten_in_the_minute_of_the_previous_spawn_counts(self):
        """Journal times are minute-precise; the recorded mtime is not. Everything here sits inside the spawn's minute
        (ORCH_NOW 10:00Z), so a minute-based floor would refuse the rewrite (or, comparing the other way, pass the spent brief)."""
        at = flow.ts_epoch(self.AT)
        path = self.put_brief("implementer", mtime=at + 10)
        self.spawn_ok("implementer")
        self.done("implementer")
        self.assertIn("no fresh brief", self.spawn_refused("implementer", now="2026-03-01T10:20Z"))   # the spent brief, in its minute
        os.utime(path, (at + 30, at + 30))                                                            # rewritten 20 s later, same minute
        self.spawn_ok("implementer", now="2026-03-01T10:20Z")

    def test_a_respawn_after_a_run_that_did_not_end_done_goes_on_the_brief_it_has(self):
        self.put_brief("implementer")
        self.spawn_ok("implementer")
        self.spawn_ok("implementer")                                  # no return at all: the spawn was cut off
        for outcome in ("failed", "stopped", "blocked"):
            self.ok("return", "implementer", "--outcome", outcome, env=dict(self.ok_usage, ORCH_NOW="2026-03-01T10:10Z"))
            self.spawn_ok("implementer", now="2026-03-01T10:20Z")
        self.assertEqual(self.kinds().count("spawn"), 5)

    def test_a_respawn_with_no_brief_at_all_is_still_refused_after_a_failed_run(self):
        self.spawn_ok("implementer", "--no-brief", "fallback")
        self.ok("return", "implementer", "--outcome", "failed", env=dict(self.ok_usage, ORCH_NOW="2026-03-01T10:10Z"))
        self.assertIn("no fresh brief", self.spawn_refused("implementer", now="2026-03-01T10:20Z"))

    def test_a_previous_spawn_without_a_recorded_brief_is_compared_by_its_minute(self):
        self.spawn_ok("implementer", "--no-brief", "fallback")        # 10:00Z, nothing recorded
        self.done("implementer")
        at = flow.ts_epoch(self.AT)
        self.put_brief("implementer", mtime=at - 5)
        self.assertIn("no fresh brief", self.spawn_refused("implementer", now="2026-03-01T10:20Z"))
        self.put_brief("implementer", mtime=at + 30)                  # inside the spawn's minute: at or after it
        self.spawn_ok("implementer", now="2026-03-01T10:20Z")

    def test_reused_spawn_needs_a_fresh_brief_too(self):
        self.put_brief("implementer")
        self.spawn_ok("implementer")
        self.done("implementer")
        late = {"now": "2026-03-01T10:20Z"}
        err = self.spawn_refused("implementer", "--reused", **late)
        self.assertIn("no fresh brief", err)
        self.assertEqual(self.kinds().count("spawn"), 1)
        self.put_brief("implementer")
        self.spawn_ok("implementer", "--reused", **late)
        self.assertTrue([r for r in self.journal() if r["kind"] == "spawn"][-1]["reused"])

    def test_a_failed_reused_send_then_a_fresh_spawn_needs_no_new_brief(self):
        self.put_brief("code-reviewer")
        self.spawn_ok("code-reviewer")
        self.done("code-reviewer")
        self.put_brief("code-reviewer")
        self.spawn_ok("code-reviewer", "--reused", now="2026-03-01T10:20Z")      # the send then failed
        self.ok("return", "code-reviewer", "--outcome", "failed", env=dict(self.ok_usage, ORCH_NOW="2026-03-01T10:25Z"))
        self.spawn_ok("code-reviewer", now="2026-03-01T10:30Z")

    def test_a_lite_tasks_implementer_is_not_checked_but_other_roles_and_standard_mode_are(self):
        self.ok("set", "mode=lite", "-t", T)
        self.spawn_ok("implementer")                                  # phase 1 has no plan to brief
        self.done("implementer")
        self.spawn_ok("implementer", now="2026-03-01T10:20Z")         # a fresh phase-2 spawn
        self.spawn_refused("code-reviewer")
        self.ok("set", "mode=standard", "-t", T)
        self.spawn_refused("implementer", now="2026-03-01T10:30Z")

    def test_no_brief_skips_the_check_and_journals_the_reason(self):
        self.spawn_ok("implementer", "--no-brief", "orch brief failed: old-format task")
        line = [r for r in self.journal() if r["kind"] == "spawn"][-1]
        self.assertEqual(line["no_brief"], "orch brief failed: old-format task")

    def test_no_brief_needs_a_reason(self):
        argv, kw = self.sp("implementer", "--no-brief", "  ")
        self.refuse(1, *argv, **kw)
        self.assertEqual(self.kinds(), ["task_start"])

    def test_other_roles_are_never_checked(self):
        for role, agent in (("planner", "orch:planner"), ("plan-reviewer", "orch:plan-reviewer"), ("init", "orch:init"),
                            ("lookup", "orch:explorer"), ("run", "orch:executor"), ("graph", "orch:graph")):
            self.ok("spawn", role, "--agent", agent, "--tier", "sonnet/high", env=dict(self.ok_usage))
            self.assertNotIn("no_brief", self.journal()[-1])

    def test_a_usage_stop_still_refuses_first_with_nothing_but_its_log_line(self):
        err = self.refuse(2, "spawn", "implementer", "--agent", "orch:implementer", "--tier", "sonnet/high",
                          env=self.fake_usage(2, "state=STOP 5h=96 5h_age=4 7d=60 7d_age=4"))
        self.assertIn("usage STOP", err)
        self.assertEqual(self.kinds(), ["task_start"])


class TestSpawnBasis(FlowBase):
    """`orch spawn` refuses a tier above the role's default without a basis that fits (form and token table only)."""

    def sp(self, role, tier, *extra, **kw):
        return ("spawn", role, "--agent", "orch:" + role, "--tier", tier) + extra

    def test_at_or_below_default_the_basis_is_optional(self):
        self.ok(*self.sp("implementer", "sonnet/high"))
        self.assertNotIn("basis", self.journal()[-1])
        self.ok(*self.sp("planner", "sonnet/high"))
        self.ok(*self.sp("implementer", "haiku/medium"))
        self.ok(*self.sp("implementer", "sonnet/high", "--basis", "signal | flag"))      # given: journaled
        self.assertEqual(self.journal()[-1]["basis"], "signal | flag")

    def test_above_default_needs_a_fitting_basis(self):
        before = self.read(self.d, "journal.jsonl")
        err = self.refuse(1, *self.sp("implementer", "opus/medium"))
        self.assertIn("no `basis:` line", err)
        self.assertIn("Or spawn at the default tier (sonnet/high).", err)
        for basis, want in (("plan | step 1 | flag", "malformed"), ("signal | because", "not a token"),
                            ("failure | need_escalate", "does not apply to orch:implementer"),
                            ("signal | boundary_declined", "at most opus/high"), ("user | unquoted", "malformed"),
                            ("lesson | ../x", "malformed")):
            tier = "fable/high" if basis.startswith("signal | boundary") else "opus/medium"
            self.assertIn(want, self.refuse(1, *self.sp("implementer", tier, "--basis", basis)), basis)
        self.assertEqual(self.read(self.d, "journal.jsonl"), before)

    def test_each_allowed_form_is_journaled_on_the_spawn_line(self):
        for role, tier, basis in (("implementer", "opus/medium", "signal | flag | s3"),
                                  ("planner", "fable/high", "failure | need_escalate"),
                                  ("code-reviewer", "opus/xhigh", "rule | large_diff"),
                                  ("implementer", "fable/xhigh", 'user | "use fable xhigh for the implementer"'),
                                  ("planner", "fable/high", "lesson | global/2026-11-01-some-lesson"),
                                  ("planner", "fable/high", 'claude-md | /w/CLAUDE.md | "fable for roadmaps only"')):
            self.ok(*self.sp(role, tier, "--basis", basis))
            self.assertEqual(self.journal()[-1]["basis"], basis)
            self.assertEqual(self.journal()[-1]["tier"], tier)

    def test_effort_max_needs_a_user_basis_even_below_the_default_rank(self):
        before = self.read(self.d, "journal.jsonl")
        for role, tier in (("implementer", "haiku/max"), ("implementer", "sonnet/max"), ("planner", "sonnet/max"),
                           ("implementer", "opus/max")):
            err = self.refuse(1, *self.sp(role, tier))
            self.assertIn("needs the user's own words", err, (role, tier))
            self.assertNotIn("above its default", err, (role, tier))
            err = self.refuse(1, *self.sp(role, tier, "--basis", "failure | prior_tier_failed"))
            self.assertIn("takes a `user` basis only", err, (role, tier))
        self.assertEqual(self.read(self.d, "journal.jsonl"), before)
        self.ok(*self.sp("implementer", "sonnet/max", "--basis", 'user | "run this one at sonnet max"'))

    def test_a_basis_text_may_carry_the_prefix(self):
        self.ok(*self.sp("implementer", "opus/medium", "--basis", "basis: signal | flag"))
        self.assertEqual(self.journal()[-1]["basis"], "signal | flag")

    def test_no_transcript_is_read_here(self):
        self.ok(*self.sp("planner", "fable/high", "--basis", 'user | "words that appear in no transcript"'))

    def test_mythos_takes_a_user_basis_only(self):
        err = self.refuse(1, "spawn", "security-reviewer", "--agent", "orch:security-reviewer-mythos",
                          "--tier", "mythos/high", "--basis", "rule | large_diff")
        self.assertIn("`user` basis only", err)
        self.ok("spawn", "security-reviewer", "--agent", "orch:security-reviewer-mythos", "--tier", "mythos/high",
                "--basis", 'user | "yes, run the mythos security review"')

    def test_other_agents_and_cheap_roles_are_untouched(self):
        self.ok("spawn", "helper", "--agent", "general-purpose", "--tier", "opus/max")
        self.ok("spawn", "lookup", "--agent", "orch:explorer", "--tier", "haiku/low")

    def test_the_hook_and_the_command_agree(self):
        """Same verdict for the same spawn: the command is the hook's form check."""
        from orchlib import tierguard
        for role, tier, basis in (("implementer", "opus/medium", None), ("implementer", "opus/medium", "signal | flag"),
                                  ("planner", "fable/high", "failure | need_escalate"), ("planner", "fable/high", "rule | large_diff"),
                                  ("code-reviewer", "opus/xhigh", "rule | large_diff"), ("planner", "opus/xhigh", "signal | flag")):
            model, effort = tier.split("/")
            payload = {"tool_name": "Agent", "tool_input": {"subagent_type": "orch:" + role, "model": model, "effort": effort,
                                                             "prompt": ("basis: %s\n" % basis if basis else "") + "x"}}
            hook = tierguard.decide(payload, {})
            argv = self.sp(role, tier) + (("--basis", basis) if basis else ())
            rc, out, err = self.run_orch(*argv)
            self.assertEqual(rc == 0, hook is None, (role, tier, basis))


class TestSpawnHead(FlowBase):
    """`orch spawn` records head=<sha> on the spawn line when status.md `worktree` is a git worktree."""

    def worktree(self):
        wt = os.path.join(self.tmp, "wt")
        os.makedirs(wt)
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
        for args in (("init", "-q"), ("commit", "-q", "--allow-empty", "-m", "one")):
            subprocess.run(("git", "-c", "core.hooksPath=/dev/null", "-C", wt) + args, env=env, check=True)
        sha = subprocess.run(("git", "-C", wt, "rev-parse", "HEAD"), check=True, stdout=subprocess.PIPE).stdout.decode().strip()
        return wt, sha

    def spawn_line(self):
        return [r for r in self.journal() if r["kind"] == "spawn"][-1]

    def test_a_git_worktree_gives_its_head(self):
        wt, sha = self.worktree()
        self.ok("set", "worktree=%s (sparse: plugin)" % wt, "-t", T)
        self.spawn("implementer", "--agent", "orch:implementer", "--tier", "sonnet/high")
        self.assertEqual(self.spawn_line()["head"], sha)

    def test_a_reused_spawn_records_it_too(self):
        wt, sha = self.worktree()
        self.ok("set", "worktree=%s" % wt, "-t", T)
        env = dict(self.ok_usage, ORCH_NOW="2026-03-01T10:00Z")
        self.ok("spawn", "implementer", "--agent", "orch:implementer", "--tier", "sonnet/high", env=env)
        self.ok("return", "implementer", "--outcome", "done", env=dict(self.ok_usage, ORCH_NOW="2026-03-01T10:10Z"))
        self.ok("spawn", "implementer", "--agent", "orch:implementer", "--tier", "sonnet/high", "--reused",
                env=dict(self.ok_usage, ORCH_NOW="2026-03-01T10:20Z"))
        self.assertEqual((self.spawn_line()["head"], self.spawn_line()["reused"]), (sha, True))

    def test_no_worktree_means_no_field_and_the_spawn_still_works(self):
        for value in ("removed after merge", "not yet created", "none (user: no worktree)", os.path.join(self.tmp, "gone")):
            self.ok("set", "worktree=%s" % value, "-t", T)
            self.spawn("implementer", "--agent", "orch:implementer", "--tier", "sonnet/high")
            self.assertNotIn("head", self.spawn_line(), value)

    def test_a_directory_that_is_not_a_git_worktree_gives_no_field(self):
        plain = os.path.join(self.tmp, "plain")
        os.makedirs(plain)
        self.ok("set", "worktree=%s" % plain, "-t", T)
        self.spawn("implementer", "--agent", "orch:implementer", "--tier", "sonnet/high")
        self.assertNotIn("head", self.spawn_line())


if __name__ == "__main__":
    unittest.main()


SID = "9f2c1a6e-3b7d-4c58-8a10-5d2e7b4f6a01"
SID2 = "11111111-2222-3333-4444-555555555555"


class TestDriverSession(FlowBase):
    """driver_session in status.md: written by init, spawn and resume from CLAUDE_CODE_SESSION_ID."""

    def field(self, d=None):
        return st.Status.load(os.path.join(d or self.d, "status.md")).get("driver_session")

    def test_init_without_the_variable_writes_nothing(self):
        self.assertIsNone(self.field())
        self.assertNotIn(b"\n- driver_session:", self.read(self.d, "status.md"))
        d2 = self.init(slug="other")
        self.assertIsNone(self.field(d2))

    def test_init_with_the_variable_writes_it(self):
        d2 = self.init(slug="other", env={"CLAUDE_CODE_SESSION_ID": SID})
        self.assertEqual(self.field(d2), SID)
        self.assertEqual(self.field(), None)   # the setUp task was made without it

    def test_odd_ids_are_not_written(self):
        for bad in ("two words", "a\nb", "-lead", "x" * 200):
            d2 = self.init(slug="s%d" % abs(hash(bad)), env={"CLAUDE_CODE_SESSION_ID": bad})
            self.assertIsNone(self.field(d2), bad)

    def test_spawn_records_and_last_writer_wins(self):
        self.spawn("planner", "--agent", "orch:planner", "--tier", "opus/high", env=dict(self.ok_usage, CLAUDE_CODE_SESSION_ID=SID))
        self.assertEqual(self.field(), SID)
        self.spawn("implementer", "--agent", "orch:implementer", "--tier", "sonnet/high",
                   env=dict(self.ok_usage, CLAUDE_CODE_SESSION_ID=SID2))
        self.assertEqual(self.field(), SID2)
        self.assertEqual(self.read(self.d, "status.md").count(b"\n- driver_session:"), 1)

    def test_spawn_without_the_variable_leaves_the_field_alone(self):
        self.spawn("planner", "--agent", "orch:planner", "--tier", "opus/high", env=dict(self.ok_usage, CLAUDE_CODE_SESSION_ID=SID))
        self.spawn("implementer", "--agent", "orch:implementer", "--tier", "sonnet/high",
                   env=dict(self.ok_usage, CLAUDE_CODE_SESSION_ID=""))
        self.assertEqual(self.field(), SID)

    def test_resume_records_and_keeps_the_file_times(self):
        path = os.path.join(self.d, "status.md")
        old = flow.ts_epoch("2026-03-01T10:00Z") - 4 * 3600   # ORCH_NOW fixes the packet's clock
        for name in ("status.md", "log.md", "journal.jsonl"):
            os.utime(os.path.join(self.d, name), (old, old))
        before = os.stat(path)
        out, _ = self.ok("resume", T, env={"CLAUDE_CODE_SESSION_ID": SID})
        after = os.stat(path)      # before field() reads the file: NTFS sets the access time on a read
        self.assertEqual(self.field(), SID)
        self.assertEqual((after.st_mtime_ns, after.st_atime_ns), (before.st_mtime_ns, before.st_atime_ns))
        self.assertIn("last activity: 4 h", out)   # the write did not make the task look freshly active
        self.assertNotIn("another session may be active", out)
        self.assertNotIn(SID, out)
        # the second resume changes nothing (same id), the third (other id) takes over
        self.ok("resume", T, env={"CLAUDE_CODE_SESSION_ID": SID})
        self.ok("resume", T, env={"CLAUDE_CODE_SESSION_ID": SID2})
        self.assertEqual(self.field(), SID2)
        self.assertEqual(os.stat(path).st_mtime_ns, before.st_mtime_ns)

    def test_resume_writes_only_status_md(self):
        names = lambda: sorted((os.path.relpath(os.path.join(a, f), self.d), core.sha(os.path.join(a, f)))
                               for a, _, fs in os.walk(self.d) for f in fs if f != ".orch.lock")
        before = dict(names())
        self.ok("resume", T, env={"CLAUDE_CODE_SESSION_ID": SID})
        after = dict(names())
        self.assertEqual([k for k in after if after[k] != before.get(k)], ["status.md"])

    def test_resume_without_the_variable_stays_read_only(self):
        os.unlink(os.path.join(self.d, ".orch.lock"))
        before = core.tree_hash(self.root)
        self.ok("resume", T, env={"CLAUDE_CODE_SESSION_ID": ""})
        self.assertEqual(core.tree_hash(self.root), before)
        self.assertFalse(os.path.exists(os.path.join(self.d, ".orch.lock")))


class TestResumeInterrupted(FlowBase):
    """`orch resume` lists roles an earlier session left running, with what the worktree shows; `orch spawn` records `session`."""

    def worktree(self):
        wt = os.path.join(self.tmp, "wt")
        os.makedirs(wt)
        self.git_env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
        self.git(wt, "init", "-q")
        self.git(wt, "commit", "-q", "--allow-empty", "-m", "one")
        self.ok("set", "worktree=%s" % wt, "-t", T)
        return wt

    def git(self, wt, *args):
        subprocess.run(("git", "-c", "core.hooksPath=/dev/null", "-C", wt) + args, env=self.git_env, check=True)

    def spawn_by(self, sid, role="implementer", **kw):
        env = dict(self.ok_usage, CLAUDE_CODE_SESSION_ID=sid, ORCH_NOW=kw.pop("now", "2026-03-01T10:00Z"))
        self.spawn(role, "--agent", "orch:" + role, "--tier", "sonnet/high", "--steps", "2,3", env=env)

    def packet(self, sid=SID2):
        return self.ok("resume", T, env={"CLAUDE_CODE_SESSION_ID": sid})[0]

    def spawn_line(self):
        return [r for r in self.journal() if r["kind"] == "spawn"][-1]

    def test_a_role_from_another_session_is_listed_with_the_worktree_evidence(self):
        wt = self.worktree()
        self.spawn_by(SID)
        self.ok("role", "implementer", "in_progress", "--step", "2", "--note", "working", "-t", T)
        self.git(wt, "commit", "-q", "--allow-empty", "-m", "two")
        self.git(wt, "commit", "-q", "--allow-empty", "-m", "three")
        for name in ("a.py", "b.py", "c.py", "d.py", "e.py", "f.py"):
            with open(os.path.join(wt, name), "w", encoding="utf-8", newline="\n") as fh:
                fh.write("x\n")
        self.ok("log", "step 2 half done", "--as", "implementer", "-t", T)
        self.ok("journal", "interrupt", "source=user", "reason=stop", "-t", T)
        out = self.packet()
        lines = out.splitlines()
        at = next(i for i, l in enumerate(lines) if l.startswith("interrupted:"))
        row, last = lines[at + 1], lines[at + 2]
        self.assertIn("implementer (steps 2,3): started 2026-03-01T10:00Z by session %s" % SID[:8], row)
        self.assertIn("2 commit(s) since the spawn", row)
        self.assertIn("6 uncommitted file(s): a.py, b.py, c.py, d.py, e.py, …", row)
        self.assertNotIn("f.py", row)
        self.assertIn("1 interrupt(s), last", row)
        self.assertIn("implementer: step 2 half done", last)
        self.assertLessEqual(len(lines), 40)
        self.assertIn("suggested next (verify):", lines[-1])

    def test_the_first_changed_file_keeps_all_its_name(self):
        # `git status --porcelain` starts its first line with a status space (' M alpha.txt'); the row must not eat it or a letter.
        wt = self.worktree()
        for name in ("alpha.txt", "zeta.txt"):
            with open(os.path.join(wt, name), "w", encoding="utf-8", newline="\n") as fh:
                fh.write("one\n")
        self.git(wt, "add", "alpha.txt", "zeta.txt")
        self.git(wt, "commit", "-q", "-m", "files")
        self.spawn_by(SID)
        self.ok("role", "implementer", "in_progress", "-t", T)
        with open(os.path.join(wt, "alpha.txt"), "a", encoding="utf-8", newline="\n") as fh:
            fh.write("two\n")                                   # modified, tracked: ' M alpha.txt', the first entry
        with open(os.path.join(wt, "new file.txt"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("x\n")                                     # untracked, with a space in its name
        self.git(wt, "mv", "zeta.txt", "omega.txt")             # a staged rename: one file, under its new name
        row = next(l for l in self.packet().splitlines() if "uncommitted file(s)" in l)
        self.assertIn("3 uncommitted file(s): alpha.txt, omega.txt, new file.txt", row)
        self.assertNotIn("zeta.txt", row)

    def test_a_role_this_session_spawned_is_not_listed(self):
        self.worktree()
        self.spawn_by(SID)
        self.ok("role", "implementer", "in_progress", "-t", T)
        self.assertNotIn("interrupted:", self.packet(SID))
        self.assertIn("interrupted:", self.packet(SID2))

    def test_a_spawn_line_without_session_counts_as_another_sessions(self):
        self.worktree()
        self.spawn_by("")
        self.assertNotIn("session", self.spawn_line())
        self.ok("role", "implementer", "waiting", "-t", T)
        out = self.packet(SID)
        self.assertIn("by session unknown", out)
        self.assertIn("no uncommitted files", out)

    def test_no_worktree_is_said_and_finished_roles_are_not_listed(self):
        self.spawn_by(SID)
        self.ok("role", "implementer", "in_progress", "-t", T)
        out = self.packet()
        self.assertRegex(out, r"implementer \(steps 2,3\): started .* by session %s; no worktree \(" % SID[:8])
        self.ok("return", "implementer", "--outcome", "done", env=dict(self.ok_usage, ORCH_NOW="2026-03-01T10:30Z"))
        self.ok("role", "implementer", "done", "-t", T)
        self.assertNotIn("interrupted:", self.packet())

    def test_pending_blocked_and_never_spawned_roles_are_not_listed(self):
        self.ok("role", "planner", "pending", "-t", T)
        self.ok("role", "implementer", "in_progress", "-t", T)       # a row with no spawn line: nothing to compare
        self.assertNotIn("interrupted:", self.packet())

    def test_the_packet_writes_nothing_beyond_the_driver_field(self):
        self.worktree()
        self.spawn_by(SID)
        self.ok("role", "implementer", "in_progress", "-t", T)
        names = lambda: dict((os.path.relpath(os.path.join(a, f), self.d), core.sha(os.path.join(a, f)))
                             for a, _, fs in os.walk(self.d) for f in fs if f != ".orch.lock")
        before = names()
        self.packet()
        after = names()
        self.assertEqual([k for k in after if after[k] != before.get(k)], ["status.md"])

    def test_spawn_writes_session_only_when_the_variable_is_set(self):
        self.spawn_by(SID)
        line = self.spawn_line()
        self.assertEqual(line["session"], SID)
        self.assertEqual([k for k in line if k not in ("session", "head", "brief_mtime")],
                         ["ts", "repo", "task", "kind", "role", "agent", "tier", "steps", "usage_5h", "usage_7d"])
        self.spawn_by("")
        self.assertNotIn("session", self.spawn_line())

    def test_the_journal_command_accepts_a_session_field_on_a_spawn_line(self):
        self.ok("journal", "spawn", "role=implementer", "agent=orch:implementer", "tier=sonnet/high", "session=%s" % SID, "-t", T)
        self.assertEqual(self.spawn_line()["session"], SID)
