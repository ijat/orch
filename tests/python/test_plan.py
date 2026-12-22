"""Plan parser, mention matching, unit filtering and `orch plan-check`. Neutral synthetic fixtures only."""
import contextlib
import io
import os
import subprocess
import sys
import unittest
import warnings

HERE = os.path.dirname(os.path.abspath(__file__))
BIN = os.path.join(os.path.dirname(os.path.dirname(HERE)), "plugin", "bin")
sys.path.insert(0, HERE)
sys.path.insert(0, BIN)

import test_core as core  # noqa: E402
from orchlib import plan as pl  # noqa: E402

FIX = os.path.join(HERE, "fixtures", "plans")
REPO = "/home/u/Projects/myapp"


def fixture(name, sha="0123456789abcdef0123456789abcdef01234567"):
    with open(os.path.join(FIX, name), encoding="utf-8") as fh:
        return fh.read().replace("@@SHA@@", sha)


def parse(name):
    return pl.parse_plan(fixture(name))


class TestParser(unittest.TestCase):
    def setUp(self):
        self.p = parse("standard.md")

    def test_steps_ids_titles_and_separators(self):
        self.assertFalse(self.p.legacy)
        self.assertEqual(self.p.ids(), ["1", "2", "3", "3a", "10"])
        self.assertEqual([s.title for s in self.p.steps],
                         ["Auth module", "Session store", "Views", "Views follow-up", "Release notes"])

    def test_step_one_never_matches_step_ten(self):
        self.assertEqual(self.p.step("1").title, "Auth module")
        self.assertEqual(self.p.step("10").title, "Release notes")
        self.assertIsNone(self.p.step("11"))

    def test_fenced_headings_and_fields_are_ignored(self):
        self.assertIsNone(self.p.step("99"))
        titles = [s.title for s in self.p.sections]
        self.assertNotIn("Not a section either", titles)
        s2 = self.p.step("2")
        self.assertEqual(s2.field_text("size"), "M")
        self.assertIn("### Step 99 — not a step (inside a fence)", s2.field_text("do"))
        self.assertIn("- size: XL", s2.field_text("do"))
        self.assertEqual(s2.field_text("contract"), "sessions expire after one hour and are signed.")

    def test_fields_and_continuation(self):
        s1 = self.p.step("1")
        self.assertEqual(s1.order, ["size", "files", "depends", "context", "do", "contract", "sketch", "done when"])
        self.assertEqual(s1.field_text("depends"), "none")
        ctx = s1.field_text("context")
        self.assertIn("/home/u/Projects/myapp/docs/design.md — the sign-in flow", ctx)
        self.assertIn("/home/u/Projects/myapp/src/config.py", ctx)
        self.assertEqual(s1.field_text("done when"), "`pytest tests/test_auth.py` passes.")
        self.assertIsNone(s1.field_text("pilot"))

    def test_files_and_context_paths(self):
        self.assertEqual(self.p.step("1").files(),
                         [REPO + "/src/auth.py", REPO + "/tests/test_auth.py", REPO + "/docs/design.md",
                          REPO + "/src/config.py"])

    def test_header_fields(self):
        self.assertEqual(self.p.header["repo"], REPO)
        self.assertEqual(self.p.planned_against, "0123456789abcdef0123456789abcdef01234567")
        self.assertEqual(pl.parse_plan("# P\n\n- planned against: <sha>\n\n## Summary\n").planned_against, "")

    def test_revisions(self):
        self.assertEqual([r.rev for r in self.p.revisions()], [1, 2])
        self.assertEqual([(n, s.id) for n, s in self.p.rev_steps], [(1, "2"), (1, "3")])
        # revision step blocks are not plan steps
        self.assertEqual(self.p.ids().count("2"), 1)

    def test_section_lookup(self):
        self.assertEqual(self.p.find("summary").title, "Summary")
        self.assertEqual(self.p.find("risks").title, "Risks and unknowns")
        self.assertEqual(self.p.find("files").title, "Files and areas touched")
        self.assertIsNone(self.p.find("nonsense"))
        self.assertEqual([s.title for s in self.p.decision_sections()], ["Decisions"])

    def test_legacy_plan_has_no_step_blocks(self):
        legacy = parse("legacy.md")
        self.assertTrue(legacy.legacy)
        self.assertEqual(legacy.steps, [])
        self.assertEqual([s.title for s in legacy.step_sections], ["Steps"])

    def test_lite_plan_omitted_sections(self):
        lite = parse("lite.md")
        self.assertFalse(lite.legacy)
        self.assertTrue(lite.is_omitted(lite.find("goal")))
        self.assertTrue(lite.is_omitted(lite.find("decisions")))
        self.assertFalse(lite.is_omitted(lite.find("summary")))

    def test_step_blocks_without_a_steps_section_are_tolerated(self):
        p = pl.parse_plan("# Plan\n\n### Step 1 — a\n\n### Step 2 — b\n\n## Revision 1\n\n### Step 2 — changes\n")
        self.assertEqual(p.ids(), ["1", "2"])
        self.assertFalse(p.legacy)

    def test_decision_like_sections_are_all_decisions(self):
        p = pl.parse_plan("# P\n\n## Decisions\n\nd\n\n## User decisions at the plan gate (2026-01-01)\n\nu\n\n"
                          "## Gate (2026-01-02, user)\n\ng\n\n## Goal\n\nx\n")
        self.assertEqual([s.norm for s in p.decision_sections()], ["decisions", "user decisions at the plan gate", "gate"])

    def test_never_raises_on_odd_input(self):
        for text in ("", "\n", "### Step 1", "## Steps\n### Step x — y\n", "```\n### Step 1 — a\n",
                     "## Steps — Phase 1\n### Step 1 — a\n- size: S\n- files:\n", "#\n##\n###\n",
                     b"\xff\xfe## Steps\n### Step 1 \xff\n".decode("utf-8", "surrogateescape")):
            p = pl.parse_plan(text)
            self.assertIsInstance(p.legacy, bool)
            pl.check_plan(p)

    def test_unclosed_fence_swallows_the_rest_without_failing(self):
        p = pl.parse_plan("# P\n\n## Summary\n\n## Steps\n\n```\n### Step 1 — a\n")
        self.assertTrue(p.legacy)

    def test_steps_phase_sections(self):
        p = pl.parse_plan("# P\n\n## Steps — Phase 1\n\n### Step 1 — a\n\n## Steps — Phase 2\n\n### Step 2 — b\n")
        self.assertEqual(p.ids(), ["1", "2"])

    def test_pre_written_blocks_are_byte_exact(self):
        s2 = self.p.step("2")
        text = s2.text()
        self.assertTrue(text.startswith("### Step 2 — Session store (restated; replaces the original block)\n"))
        self.assertIn("  ```\n  ### Step 99 — not a step (inside a fence)\n", text)
        self.assertTrue(text.endswith("- done when: `pytest tests/test_session.py` passes."))


class TestRefs(unittest.TestCase):
    def hit(self, text, *wanted):
        return pl.refs_hit(text, set(wanted))

    def test_ids_do_not_prefix_match(self):
        self.assertTrue(self.hit("see Step 1 now", "1"))
        self.assertFalse(self.hit("see Step 10 now", "1"))
        self.assertTrue(self.hit("see Step 10 now", "10"))
        self.assertFalse(self.hit("step 3a only", "3"))
        self.assertTrue(self.hit("step 3a only", "3a"))
        self.assertFalse(self.hit("substep 6", "6"))
        self.assertFalse(self.hit("step 6th", "6"))

    def test_spellings(self):
        for text in ("Step 6", "step 6.", "STEP 6:", "step-6.md", "sketches/step_6.md", "(steps 6)"):
            self.assertTrue(self.hit(text, "6"), text)

    def test_ranges_and_lists(self):
        self.assertTrue(self.hit("steps 3–5", "4"))
        self.assertTrue(self.hit("steps 3-5", "5"))
        self.assertFalse(self.hit("steps 3-5", "6"))
        self.assertTrue(self.hit("steps 3, 5 and 6", "6"))
        self.assertTrue(self.hit("Steps 3 / 5", "5"))
        self.assertTrue(self.hit("steps 3–5", "4a"))
        self.assertFalse(self.hit("steps 5 and 7", "6"))

    def test_a_separator_before_a_word_is_not_a_second_id(self):
        self.assertTrue(self.hit("Step 1 — Stage, stagectl", "1"))
        self.assertFalse(self.hit("Step 1 — Stage, stagectl", "2"))

    def test_parse_depends(self):
        self.assertEqual(pl.parse_depends("none"), ([], []))
        self.assertEqual(pl.parse_depends(None), ([], []))
        self.assertEqual(pl.parse_depends("3"), (["3"], []))
        self.assertEqual(pl.parse_depends("1, 2"), (["1", "2"], []))
        self.assertEqual(pl.parse_depends("3 (CLI core)"), (["3"], []))
        self.assertEqual(pl.parse_depends("Steps 1 and 2"), (["1", "2"], []))
        ids, ranges = pl.parse_depends("1-3")
        self.assertEqual(ranges, [(1, 3)])
        self.assertEqual(pl.parse_depends("the CLI"), ([], []))


class TestKeys(unittest.TestCase):
    def keys(self, ids=(), paths=(), roots=(REPO,)):
        return pl.Keys(ids, paths, roots)

    def test_absolute_relative_and_basename(self):
        k = self.keys(paths=[REPO + "/src/auth_module.py"])
        self.assertTrue(k.matches("edits %s/src/auth_module.py today" % REPO))
        self.assertTrue(k.matches("the file src/auth_module.py"))
        self.assertTrue(k.matches("`auth_module.py` is odd"))
        self.assertTrue(k.matches("about auth_module.py."))
        self.assertFalse(k.matches("the file xauth_module.py"))
        self.assertFalse(k.matches("the file auth_module.pyc"))

    def test_short_basenames_do_not_count(self):
        k = self.keys(paths=[REPO + "/src/a.py"])
        self.assertFalse(k.matches("a.py is everywhere"))
        self.assertTrue(k.matches("src/a.py is named"))

    def test_six_character_basename_counts(self):
        k = self.keys(paths=[REPO + "/src/cli.py"])
        self.assertTrue(k.matches("cli.py"))

    def test_directories_match_files_below(self):
        k = self.keys(paths=[REPO + "/tests/fixtures/"])
        self.assertTrue(k.matches("%s/tests/fixtures/plans/x.md" % REPO))
        self.assertFalse(k.matches("tests/fixtures_old/x.md"))

    def test_case_insensitive_ids_and_paths(self):
        k = self.keys(ids=["3A"], paths=[REPO + "/README.md"])
        self.assertTrue(k.matches("STEP 3a"))
        self.assertTrue(k.matches("see readme.md"))

    def test_step_one_vs_ten_in_keys(self):
        k = self.keys(ids=["1"])
        self.assertTrue(k.matches("Step 1"))
        self.assertFalse(k.matches("Step 10"))
        self.assertFalse(k.matches("nothing"))


class TestNamedPath(unittest.TestCase):
    def test_none_before_punctuation_is_no_file_and_backticks_come_off(self):
        for value in ("none", "none.", "n/a.", "None, see the step", "-"):
            self.assertIsNone(pl.named_path(value), value)
        self.assertEqual(pl.named_path("none.md"), "none.md")
        for value in ("`guides/a.md`,", "`guides/a.md`.", "`guides/a.md.`", "guides/a.md;"):
            self.assertEqual(pl.named_path(value), "guides/a.md", value)


class TestUnits(unittest.TestCase):
    def units(self, text):
        p = pl.parse_plan(text)
        return [p.block(a, b) for a, b in pl.split_units(p.lines, p.mask, 0, len(p.lines))]

    def test_paragraphs_and_bullets(self):
        us = self.units("para one\nstill one\n\n- bullet a\n  continues\n\n  after a blank\n- bullet b\n\ntail\n")
        self.assertEqual(us, ["para one\nstill one", "- bullet a\n  continues\n\n  after a blank", "- bullet b", "tail"])

    def test_fence_stays_in_its_unit(self):
        us = self.units("- item\n  ```\n  code\n\n  more\n  ```\n- next\n")
        self.assertEqual(us, ["- item\n  ```\n  code\n\n  more\n  ```", "- next"])

    def test_numbered_items(self):
        self.assertEqual(self.units("1. one\n2. two\n"), ["1. one", "2. two"])

    def test_label_segments(self):
        segs = pl.label_segments("- Step 1: a. Step 2: b `x`. Step 10: c.")
        self.assertEqual(segs, ["Step 1: a.", "Step 2: b `x`.", "Step 10: c."])
        self.assertTrue(segs[1].startswith("Step 2:"))
        self.assertIsNone(pl.label_segments("- Step 1: only one label"))

    def test_filter_section_keeps_matching_units_and_each_heading_once(self):
        p = parse("standard.md")
        k = pl.Keys(["1"], [REPO + "/src/auth.py"], (REPO,))
        text = pl.filter_section(p, p.find("findings"), k)
        self.assertIn("### Verified", text)
        self.assertEqual(text.count("### Verified"), 1)
        self.assertIn("src/auth.py", text)
        self.assertNotIn("session cookie", text)
        self.assertNotIn("step 10", text)
        self.assertNotIn("Assumptions", text)

    def test_filter_section_matches_step_references(self):
        p = parse("standard.md")
        text = pl.filter_section(p, p.find("findings"), pl.Keys(["10"], [], (REPO,)))
        self.assertIn("step 10", text)
        self.assertNotIn("sha256", text)
        text = pl.filter_section(p, p.find("findings"), pl.Keys(["3"], [], (REPO,)))
        self.assertIn("Step 3 assumes", text)
        self.assertIn("### Assumptions (not verified)", text)

    def test_verification_labels_are_split(self):
        p = parse("standard.md")
        sec = p.find("verification")
        k = pl.Keys(["10"], [], (REPO,))
        text = pl.filter_section(p, sec, k, keep_paras=True, split_labels=True)
        self.assertIn("Run from the repo root.", text)
        self.assertIn("- Step 10: `grep -c entry CHANGELOG.md`.", text)
        self.assertNotIn("Step 3a", text)
        self.assertNotIn("test_auth", text)


class TestCheck(unittest.TestCase):
    def check(self, text, lite=False):
        return pl.check_plan(pl.parse_plan(text), lite)

    def fails(self, text, lite=False):
        return [m for l, m in self.check(text, lite) if l == "FAIL"]

    def warns(self, text, lite=False):
        return [m for l, m in self.check(text, lite) if l == "WARN"]

    def test_standard_fixture_has_no_fail(self):
        self.assertEqual(self.fails(fixture("standard.md")), [])

    def test_no_summary_and_no_steps(self):
        base = fixture("standard.md")
        no_summary = base.replace("## Summary", "## Overview")
        self.assertTrue(any("Summary" in m for m in self.fails(no_summary)))
        no_steps = base.replace("## Steps\n", "## Work\n")
        self.assertIn("no Steps section", self.fails(no_steps))
        self.assertTrue(any("no `### Step" in m or "no Steps" in m for m in self.fails("# P\n\n## Summary\n\nx\n\n## Steps\n\nprose\n")))

    def test_missing_step_fields(self):
        base = fixture("standard.md")
        s, e = base.index("### Step 1 "), base.index("### Step 2 ")
        block = base[s:e]
        for field in ("size", "files", "do", "contract", "done when"):
            lines = block.split("\n")
            kept = [l for l in lines if not l.startswith("- %s:" % field)]
            self.assertEqual(len(kept), len(lines) - 1, field)
            msgs = self.fails(base[:s] + "\n".join(kept) + base[e:])
            self.assertIn("step 1 lacks: %s" % field, msgs)

    def test_duplicate_ids(self):
        text = fixture("standard.md").replace("### Step 3a: Views follow-up", "### Step 3 — Views again")
        self.assertTrue(any("duplicate step id 3" in m for m in self.fails(text)))

    def test_depends_unknown_and_later(self):
        text = fixture("standard.md").replace("- depends: 3\n", "- depends: 7\n")
        self.assertIn("step 3a depends on unknown step 7", self.fails(text))
        text = fixture("standard.md").replace("- depends: none\n", "- depends: 3\n")
        self.assertIn("step 1 depends on step 3, which is not earlier", self.fails(text))
        text = fixture("standard.md").replace("- depends: none\n", "- depends: 1\n")
        self.assertIn("step 1 depends on step 1, which is not earlier", self.fails(text))
        text = fixture("standard.md").replace("- depends: 1-3\n", "- depends: 1-4\n")
        self.assertEqual([m for m in self.fails(text) if "depends" in m], ["step 10 depends on unknown step 4"])

    def test_depends_prose_is_not_checked(self):
        text = fixture("standard.md").replace("- depends: 1, 2\n", "- depends: the CLI core\n")
        self.assertEqual([m for m in self.fails(text) if "depends" in m], [])

    def test_warn_non_absolute_paths(self):
        original = "/home/u/Projects/myapp/src/session.py\n- depends: 1\n- do: cookie"
        superseded = fixture("standard.md").replace(original, "src/session.py\n- depends: 1\n- do: cookie")
        self.assertEqual([m for m in self.warns(superseded) if "non-absolute" in m], [])   # a revision restates step 2
        binding = "/home/u/Projects/myapp/src/session.py\n- depends: 1\n- do: signed"
        text = fixture("standard.md").replace(binding, "src/session.py\n- depends: 1\n- do: signed")
        self.assertTrue(any("step 2: non-absolute" in m and "src/session.py" in m for m in self.warns(text)))
        self.assertEqual([m for m in self.warns(fixture("standard.md")) if "non-absolute" in m], [])

    def test_warn_missing_planned_against(self):
        text = fixture("standard.md").replace("- planned against: 0123456789abcdef0123456789abcdef01234567\n", "")
        self.assertTrue(any("planned against" in m for m in self.warns(text)))
        self.assertEqual([m for m in self.warns(fixture("standard.md")) if "planned against" in m], [])

    def test_warn_summary_count(self):
        text = fixture("standard.md").replace("  5. Release notes (S)\n", "")
        self.assertIn("Summary lists 4 step(s), Steps has 5 block(s)", self.warns(text))
        self.assertEqual([m for m in self.warns(fixture("standard.md")) if m.startswith("Summary lists")], [])
        # inline index on one line
        inline = fixture("standard.md").replace("- steps:\n  1. Auth module — password check (S)\n  2. Session store — cookie sessions (M)\n  3. Views — login page and logout (M)\n  4. Docs — README section (S)\n  5. Release notes (S)\n",
                                               "- steps: 1. a (S); 2. b (S)\n")
        self.assertIn("Summary lists 2 step(s), Steps has 5 block(s)", self.warns(inline))

    def gate_warns(self, text):
        return [m for m in self.warns(text) if "whole gate" in m]

    def test_warn_done_when_asks_for_whole_gate(self):
        base = fixture("standard.md")
        # last step: not exempt
        last = base.replace("- done when: the file has an entry.", "- done when: final gate green.")
        w = self.gate_warns(last)
        self.assertEqual(len(w), 1)
        self.assertIn("step 10:", w[0])
        self.assertIn("orchestrator runs the gate", w[0])
        # middle step
        mid = base.replace("- done when: the views test passes.", "- done when: the gate is green.")
        w = self.gate_warns(mid)
        self.assertEqual(len(w), 1)
        self.assertIn("step 3:", w[0])
        # project-specific gate names and targeted tests are not asks
        self.assertEqual(self.gate_warns(base.replace("- done when: the views test passes.", "- done when: dump gate 18/18.")), [])
        self.assertEqual(self.gate_warns(base), [])
        # explicit exception
        ok = base.replace("- done when: the views test passes.", "- done when: the gate is green.\n- full-gate: this step changes the gate itself.")
        self.assertEqual(self.gate_warns(ok), [])
        self.assertEqual(self.fails(ok), self.fails(base))
        # WARN never FAIL
        self.assertEqual([m for m in self.fails(mid) if "gate" in m], [])
        # other spellings of the ask
        for phrase in ("full test suite passes", "all tests pass", "the entire gate passes", "repo suite is clean"):
            self.assertEqual(len(self.gate_warns(base.replace("- done when: the views test passes.", "- done when: %s." % phrase))), 1, phrase)

    def test_gate_warning_reads_the_binding_block_of_a_revised_step(self):
        base = fixture("standard.md")
        # a revision restating step 2 with a gate ask warns once, on the binding block
        restated = base.replace("""- contract: sessions expire after one hour and are signed.
- done when: `pytest tests/test_session.py` passes.""", """- contract: sessions expire after one hour and are signed.
- done when: final gate green.""")
        self.assertNotEqual(restated, base)
        w = self.gate_warns(restated)
        self.assertEqual(len(w), 1, w)
        self.assertIn("step 2:", w[0])
        # a revision-added step warns too
        added = base.rstrip("\n") + """

## Revision 3 — 2026-03-04

- trigger: review

### Step 99 — late step

- size: S
- files: /home/u/Projects/myapp/x.py
- do: x.
- contract: y.
- done when: all tests pass.
"""
        w = self.gate_warns(added)
        self.assertEqual(len(w), 1, w)
        self.assertIn("step 99:", w[0])
        # the original block's ask is superseded by a restatement: the warning follows the binding block only
        orig_ask = base.replace("- contract: sessions expire after one hour.\n- done when: `pytest tests/test_session.py` passes.",
                                "- contract: sessions expire after one hour.\n- done when: final gate green.")
        self.assertNotEqual(orig_ask, base)
        self.assertEqual(self.gate_warns(orig_ask), [])
        # and a restatement that adds `full-gate:` over an original that asked for the gate does not warn
        both = orig_ask.replace("- contract: sessions expire after one hour and are signed.\n- done when: `pytest tests/test_session.py` passes.",
                                "- contract: sessions expire after one hour and are signed.\n- done when: final gate green.\n- full-gate: why")
        self.assertNotEqual(both, orig_ask)
        self.assertEqual(self.gate_warns(both), [])

    def suite_warns(self, text):
        return [m for m in self.warns(text) if "runs the whole suite" in m]

    def test_warn_whole_suite_command_in_a_step(self):
        base = fixture("standard.md")
        for cmd in ("scripts/gate.sh --fast", "bash scripts/dump-gate.sh", "make test", "just ci", "pnpm run check", "npm test",
                    "cargo test --workspace", "cargo test", "pytest", "pytest -q", "python3 -m unittest discover -s tests",
                    "go test ./...", "dotnet test", "cd x && make check",
                    "scripts/pixel-gate.sh --base d8fbfd6", 'scripts/pixel-gate.sh --base "$(git merge-base HEAD main)"',
                    "scripts/pixel-gate.sh --allow <ids\u2026>", "./scripts/gate.sh", "gate.sh", "scripts/dump-gate.sh --fast"):
            for field, old in (("done when", "- done when: the views test passes."),):
                w = self.suite_warns(base.replace(old, "- done when: `%s` passes." % cmd))
                self.assertEqual(len(w), 1, cmd)
                self.assertIn("step 3: `", w[0])
                self.assertIn("full-gate: <why>", w[0])
        w = self.suite_warns(base.replace("- do: write the password check.", "- do: write the check; run `make test` after.", 1))
        self.assertEqual(len(w), 1, w)

    def test_no_whole_suite_warn_for_targeted_commands_prose_or_full_gate(self):
        base = fixture("standard.md")
        old = "- done when: the views test passes."
        for cmd in ("python3 -m unittest tests.python.test_brief", "cargo test -p foo", "pnpm vitest run src/a.test.ts",
                    "pytest tests/test_a.py", "pytest -k login", "python3 -m unittest discover -s tests -p 'test_a.py'", "go test ./pkg/auth", "make test-unit", "npm test -- a.test.js",
                    "dotnet test App.Tests.csproj", "cargo test login",
                    "scripts/aggregate.sh", "scripts/propagate.sh --all", "./gate.sh tests/test_a.py", "scripts/gate.sh test_a.py",
                    "scripts/gate.sh --only tests/test_a.py", "scripts/investigate.sh"):
            self.assertEqual(self.suite_warns(base.replace(old, "- done when: `%s` passes." % cmd)), [], cmd)
        # prose outside backticks never triggers the matcher
        self.assertEqual(self.suite_warns(base.replace(old, "- done when: make test passes and pytest is green.")), [])
        self.assertEqual(self.suite_warns(base.replace(old, "- done when: `x` passes.\n- full-gate: why\n- tier: x").replace("`x`", "`make test`")), [])
        ok = base.replace(old, "- done when: `make test` passes.\n- full-gate: this step changes the gate.")
        self.assertEqual(self.suite_warns(ok), [])

    def test_the_prose_gate_warn_and_the_command_warn_print_one_line_per_step(self):
        base = fixture("standard.md")
        both = base.replace("- done when: the views test passes.", "- done when: final gate green via `make test`.")
        self.assertEqual(len(self.gate_warns(both)), 1)
        self.assertEqual(self.suite_warns(both), [])

    def test_warn_whole_suite_command_in_per_step_verification(self):
        base = fixture("standard.md")
        text = base.replace("Run from the repo root.\n", "Run from the repo root. A step commits only after `scripts/gate.sh --fast` passes.\n", 1)
        w = self.suite_warns(text)
        self.assertEqual(len(w), 1, w)
        self.assertIn("Verification \u203a Per step: `scripts/gate.sh --fast` runs the whole suite per step", w[0])
        # the same command in Final gate, Findings and Files never warns
        gate = base.replace("`pytest -q` and `ruff check src`.", "`scripts/gate.sh --fast` and `make test`.")
        self.assertEqual(self.suite_warns(gate), [])
        self.assertEqual(self.suite_warns(base.replace("## Findings\n", "## Findings\n\nThe `scripts/gate.sh` and `make test` exist.\n", 1)), [])
        self.assertEqual(self.suite_warns(base.replace("## Files and areas touched\n", "## Files and areas touched\n\n`make test`\n", 1)), [])
        self.assertEqual(self.suite_warns(base), [])

    def reuse_warns(self, text):
        return [m for m in self.warns(text) if "is a Final-gate command" in m]

    def test_warn_final_gate_command_reused_in_a_step_or_per_step(self):
        base = fixture("standard.md").replace("`pytest -q` and `ruff check src`.", "`just miniapp-screens` and `ruff check src`.")
        old = "- done when: the views test passes."
        self.assertEqual(self.reuse_warns(base), [])
        # M14 shape: the gate command, unchanged, in a step's done when; extra spaces do not hide it
        for written in ("`just miniapp-screens`", "`just  miniapp-screens `", "`cd app && just miniapp-screens`"):
            w = self.reuse_warns(base.replace(old, "- done when: %s passes." % written))
            self.assertEqual(len(w), 1, written)
            self.assertIn("step 3: `just miniapp-screens`", w[0])
            self.assertIn("run it filtered, or add `full-gate: <why>`", w[0])
        # a filtered form is a different command
        self.assertEqual(self.reuse_warns(base.replace(old, "- done when: `just miniapp-screens --only S11` passes.")), [])
        # full-gate: lets the step run it
        ok = base.replace(old, "- done when: `just miniapp-screens` passes.\n- full-gate: this step changes the screens.")
        self.assertEqual(self.reuse_warns(ok), [])
        # the gate command named in Per step
        text = base.replace("Run from the repo root.\n", "Run from the repo root. After step 3 run `just miniapp-screens`.\n", 1)
        w = self.reuse_warns(text)
        self.assertEqual(len(w), 1, w)
        self.assertIn("Verification \u203a Per step: `just miniapp-screens` is a Final-gate command", w[0])
        # a filtered form in Per step is fine
        self.assertEqual(self.reuse_warns(base.replace("Run from the repo root.\n", "Run `just miniapp-screens --only S11`.\n", 1)), [])

    def test_reuse_warning_ignores_a_directory_prefix_in_the_gate(self):
        base = fixture("standard.md").replace("`pytest -q` and `ruff check src`.", "`cd app && just miniapp-screens` and `ruff check src`.")
        old = "- done when: the views test passes."
        for filtered in ("`cd app && just miniapp-screens --only S11`", "`just miniapp-screens --only S11`",
                         "`cd app && pnpm vitest run src/x.test.ts`", "`pushd app && cargo build`"):
            self.assertEqual(self.reuse_warns(base.replace(old, "- done when: %s passes." % filtered)), [], filtered)
        # the unfiltered command still warns once, naming the command and not the `cd`
        w = self.reuse_warns(base.replace(old, "- done when: `cd app && just miniapp-screens` passes."))
        self.assertEqual(len(w), 1, w)
        self.assertIn("`just miniapp-screens`", w[0])
        self.assertNotIn("`cd app`", w[0])

    def test_per_step_reuse_warning_skips_a_step_with_full_gate(self):
        base = fixture("standard.md").replace("`pytest -q` and `ruff check src`.", "`just miniapp-screens` and `ruff check src`.")
        old = "- Step 3: `pytest tests/test_views.py`. Step 3a: `pytest tests/test_redirect.py`."
        self.assertIn(old, base)
        # step 3 names the gate command: warns without `full-gate:`, silent with it
        text = base.replace(old, "- Step 3: `just miniapp-screens`. Step 3a: `pytest tests/test_redirect.py`.")
        self.assertEqual(len(self.reuse_warns(text)), 1)
        done = "- done when: the views test passes."
        with_fg = text.replace(done, done + "\n- full-gate: this step changes the screens.")
        self.assertEqual(self.reuse_warns(with_fg), [])
        # a list item form, and another step's mention still warns
        listed = base.replace(old, "- 3: `just miniapp-screens`\n- 3a: `just miniapp-screens`")
        self.assertEqual(len(self.reuse_warns(listed)), 1)
        self.assertEqual(self.reuse_warns(listed.replace(done, done + "\n- full-gate: why")).__len__(), 1)  # step 3a still names it
        # text before any step reference is kept
        pre = base.replace("Run from the repo root.\n", "Run from the repo root. Never run `just miniapp-screens` here.\n", 1)
        self.assertEqual(len(self.reuse_warns(pre.replace(done, done + "\n- full-gate: why"))), 1)

    def test_no_reuse_warning_without_a_final_gate_or_for_a_suite_command(self):
        base = fixture("standard.md")
        old = "- done when: the views test passes."
        no_gate = base.replace("### Final gate (once, before review)\n\n`pytest -q` and `ruff check src`.\n", "")
        self.assertNotIn("Final gate", no_gate)
        self.assertEqual(self.reuse_warns(no_gate.replace(old, "- done when: `just miniapp-screens` passes.")), [])
        # a suite command that is also in Final gate keeps only the existing warning
        text = base.replace(old, "- done when: `pytest -q` passes.")
        self.assertEqual(self.reuse_warns(text), [])
        self.assertEqual(len(self.suite_warns(text)), 1)
        cargo = base.replace("`pytest -q` and `ruff check src`.", "`cargo test` and `ruff check src`.").replace(old, "- done when: `cargo test` passes.")
        self.assertEqual(self.reuse_warns(cargo), [])
        self.assertEqual(len(self.suite_warns(cargo)), 1)
        # the same command with a suite-gate warning plus a reused non-suite gate command: one line each
        both = base.replace(old, "- done when: `pytest -q` and `ruff check src` pass.")
        self.assertEqual(len(self.reuse_warns(both)), 1)
        self.assertEqual(len(self.suite_warns(both)), 1)

    def test_full_gate_is_a_known_field(self):
        text = fixture("standard.md").replace("- done when: the views test passes.", "- done when: x.\n- full-gate: why")
        st = [s for s in pl.parse_plan(text).steps if s.id == "3"][0]
        self.assertEqual(st.field_text("full-gate"), "why")
        self.assertEqual(st.field_text("done when"), "x.")

    def test_lite(self):
        text = fixture("lite.md")
        self.assertEqual(self.fails(text, lite=True), [])
        self.assertEqual([m for m in self.warns(text, lite=True) if "omitted" in m], [])
        self.assertTrue(any("Goal is `Lite: omitted.`" in m for m in self.warns(text, lite=False)))
        # a lite plan still needs its steps' contract
        broken = text.replace("- contract: one handler per element.\n", "")
        self.assertIn("step 1 lacks: contract", self.fails(broken, lite=True))

    def test_missing_standard_section_is_a_warning(self):
        text = fixture("standard.md").replace("## Approach", "## Notes")
        self.assertTrue(any("no Approach section" in m for m in self.warns(text)))

    def test_fenced_step_does_not_count(self):
        self.assertEqual([m for m in self.fails(fixture("standard.md")) if "99" in m], [])


class TestPlanCheckCommand(core.Base):
    def write(self, name, text):
        path = os.path.join(self.tmp, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        return path

    def test_exit_codes_and_output(self):
        good = self.write("good/plan.md", fixture("standard.md"))
        rc, out, err = self.run_orch("plan-check", good)
        self.assertEqual(rc, 0, out + err)
        last = out.strip().splitlines()[-1]
        self.assertEqual(last, "plan-check: OK (0 fail, 0 warn; 5 step(s))")
        bad = self.write("bad/plan.md", fixture("standard.md").replace("## Summary", "## Overview"))
        rc, out, err = self.run_orch("plan-check", bad)
        self.assertEqual(rc, 1)
        self.assertIn("FAIL: no Summary section", out)
        self.assertIn("plan-check: FAIL (1 fail", out.splitlines()[-1])
        rc, out, err = self.run_orch("plan-check", os.path.join(self.tmp, "missing.md"))
        self.assertEqual(rc, 2)
        self.assertIn("ERROR", out)

    def test_lite_flag(self):
        path = self.write("lite/plan.md", fixture("lite.md"))
        rc, out, _ = self.run_orch("plan-check", path, "--lite")
        self.assertEqual(rc, 0)
        self.assertNotIn("omitted", out)
        rc, out, _ = self.run_orch("plan-check", path)
        self.assertEqual(rc, 0)
        self.assertIn("Lite: omitted", out)

    def test_task_plan_is_found_from_the_task(self):
        d = self.init()
        with open(os.path.join(d, "plan.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(fixture("standard.md"))
        rc, out, err = self.run_orch("plan-check", "-t", "myapp/add-login")
        self.assertEqual(rc, 0, out + err)
        rc, out, err = self.run_orch("plan-check")
        self.assertEqual(rc, 1)
        self.assertIn("plan-check needs", err)

    def test_plan_check_writes_nothing(self):
        d = self.init()
        with open(os.path.join(d, "plan.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(fixture("standard.md"))
        before = core.tree_hash(self.home)
        self.run_orch("plan-check", "-t", "myapp/add-login")
        self.assertEqual(core.tree_hash(self.home), before)

    def test_roadmap_goes_to_the_program_checker(self):
        checker = os.path.join(BIN, "orch-program-check.py")
        for name, text in (("garbage/roadmap.md", "# Roadmap\n\nno table here\n"),
                           ("other/anything.md", "# Roadmap\n\n## Milestones\n\n| M | goal | depends on | mode | tiers | sensitive | review | merge | you | size | confidence |\n|---|---|---|---|---|---|---|---|---|---|---|\n| 1 | auth | - | standard | opus/high | none | skip | merge | merge | S | high |\n")):
            path = self.write(name, text)
            direct = subprocess.run([sys.executable, checker, path], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    encoding="utf-8", errors="replace")
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                rc, out, err = self.run_orch("plan-check", path)
            self.assertEqual(rc, direct.returncode, (name, out, direct.stdout))
            self.assertEqual(out, direct.stdout, name)
        # a path named roadmap.md is a roadmap even without a table; a plan with steps is not
        rc, out, _ = self.run_orch("plan-check", self.write("x/plan.md", fixture("standard.md")))
        self.assertNotIn("milestone", out)

    def test_program_checker_warns_on_the_milestone_planner_tier(self):
        checker = os.path.join(BIN, "orch-program-check.py")
        head = ("# Roadmap\n\n## Milestones\n\n| M | goal | depends on | mode | tiers | sensitive | review | merge | you | size | confidence |\n"
                "|---|---|---|---|---|---|---|---|---|---|---|\n")

        def warns(mode, tiers):
            row = f"| 1 | auth | - | {mode} | {tiers} | - | skip | yes | merge | M | high |\n"
            path = self.write("tier/roadmap.md", head + row)
            r = subprocess.run([sys.executable, checker, path], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               encoding="utf-8", errors="replace")
            self.assertEqual(r.returncode, 0, r.stdout)
            return [l for l in r.stdout.splitlines() if "milestone planner tier" in l]

        for tiers in ("opus/max → sonnet/high", "fable/high → sonnet/high"):
            w = warns("standard", tiers)
            self.assertEqual(len(w), 1, (tiers, w))
            self.assertIn("M1: milestone planner tier " + tiers.split(" ")[0], w[0])
            self.assertIn("run at opus/high", w[0])
        self.assertEqual(warns("standard", "opus/high → sonnet/high"), [])
        self.assertEqual(warns("standard", "opus/high → opus/max"), [])
        self.assertEqual(warns("lite", "lite opus/medium"), [])

    def test_program_checker_warns_when_the_shape_line_gives_no_roadmap_test(self):
        checker = os.path.join(BIN, "orch-program-check.py")
        table = ("## Milestones\n\n| M | goal | depends on | mode | tiers | sensitive | review | merge | you | size | confidence |\n"
                 "|---|---|---|---|---|---|---|---|---|---|---|\n"
                 "| 1 | auth | - | standard | opus/high | - | code | yes | merge | M | high |\n"
                 "| 2 | ui | 1 | standard | opus/high | - | code | yes | merge | M | high |\n"
                 "| 3 | api | 2 | standard | opus/high | - | code | yes | merge | M | high |\n")

        def shape_warns(head):
            path = self.write("shape/roadmap.md", head + table)
            r = subprocess.run([sys.executable, checker, path], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               encoding="utf-8", errors="replace")
            self.assertEqual(r.returncode, 0, r.stdout)
            return [l for l in r.stdout.splitlines() if "shape" in l.lower() and l.startswith("WARN")]

        bad = shape_warns("# Roadmap: x\n\n- shape: roadmap \u2014 it is a big feature\n\n")
        self.assertEqual(len(bad), 1, bad)
        self.assertIn("neither 'user asked' nor 'premise:'", bad[0])
        self.assertEqual(len(shape_warns("# Roadmap: x\n\n")), 1)                                   # no shape line at all
        self.assertEqual(shape_warns('# Roadmap: x\n\n- shape: roadmap \u2014 user asked: "plan it in milestones"\n\n'), [])
        self.assertEqual(shape_warns("# Roadmap: x\n\n- shape: roadmap \u2014 premise: the wire format is only known after M1\n\n"), [])
        # the template's own placeholder carries both tests, so a filled-in copy passes
        with open(os.path.join(BIN, "..", "skills", "orchestrate", "templates", "roadmap.md"), encoding="utf-8") as fh:
            self.assertIn("user asked:", fh.read().split("- shape:")[1].splitlines()[0])

    def test_program_checker_shape_warns_are_unchanged(self):
        checker = os.path.join(BIN, "orch-program-check.py")
        head = ("# Roadmap\n\n- shape: roadmap \u2014 user asked: \"milestones\"\n\n## Milestones\n\n| M | goal | depends on | mode | tiers | sensitive | review | merge | you | size | confidence |\n"
                "|---|---|---|---|---|---|---|---|---|---|---|\n")
        path = self.write("keep/roadmap.md", head + "| 1 | auth | - | standard | opus/high | - | code | yes | merge | M | high |\n")
        r = subprocess.run([sys.executable, checker, path], stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", errors="replace")
        self.assertIn("WARN only 1 milestone(s) \u2014 consider a single plan", r.stdout)
        self.assertNotIn("neither", r.stdout)

    SPLIT_HEAD = ("# Roadmap\n\n- shape: roadmap \u2014 user asked: \"milestones\"\n\n## Milestones\n\n"
                  "| M | goal | depends on | mode | tiers | sensitive | review | merge | you | size | confidence | split |\n"
                  "|---|---|---|---|---|---|---|---|---|---|---|---|\n")

    def split_check(self, rows, contracts=""):
        """Run the program checker on a 12-column roadmap; rows are (review, merge, you, size, split) per milestone."""
        checker = os.path.join(BIN, "orch-program-check.py")
        body = "".join(f"| {i} | g | {'-' if i == 1 else i - 1} | standard | opus/high | - | {rv} | {mg} | {you} | {sz} | high | {sp} |\n"
                       for i, (rv, mg, you, sz, sp) in enumerate(rows, 1))
        text = self.SPLIT_HEAD + body + ("\n## Contracts between milestones\n\n" + contracts if contracts else "")
        r = subprocess.run([sys.executable, checker, self.write("split/roadmap.md", text)], stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, encoding="utf-8", errors="replace")
        return r.returncode, [l for l in r.stdout.splitlines() if l.startswith(("FAIL ", "WARN "))]

    def test_program_checker_accepts_valid_split_reasons(self):
        rc, lines = self.split_check([
            ("code", "-", "-", "M", "premise: the wire format is only known after M1"),
            ("code", "yes", "mock", "L", "see: the mock before the UI is built"),
            ("code", "yes", "-", "M", "ship: the API goes live"),
            ("code", "yes", "-", "M", "span: the next milestone is too large to review with this one"),
            ("code", "yes", "-", "L", "-")])
        self.assertEqual((rc, [l for l in lines if "split" in l]), (0, []), lines)

    def test_program_checker_split_reason_rules(self):
        base = [("code", "yes", "-", "M", "premise: x"), ("code", "yes", "-", "M", "-")]

        def first(split, row=0, **kw):
            rows = [list(r) for r in base]
            rows[row][4] = split
            for k, v in kw.items():
                rows[row][{"review": 0, "merge": 1, "you": 2, "size": 3}[k]] = v
            return self.split_check([tuple(r) for r in rows])

        for bad in ("-", "", "because", "see the mock", "ship", "span:", "premise"):
            rc, lines = first(bad)
            self.assertEqual(rc, 1, bad)
            self.assertTrue(any(l.startswith("FAIL M1:") and "split" in l for l in lines), (bad, lines))
        rc, lines = first("see: the mock")                           # you = -
        self.assertEqual(rc, 1); self.assertTrue(any("`you` cell is `-`" in l for l in lines), lines)
        rc, lines = first("see: the mock", you="mock")
        self.assertEqual(rc, 0, lines)
        rc, lines = first("ship: goes live", merge="-", review="skip")   # not a merge point
        self.assertTrue(any("not a merge point" in l for l in lines), lines)
        rc, lines = first("span: too big")                              # neither row is L: WARN, not FAIL
        self.assertEqual(rc, 0)
        self.assertTrue(any(l.startswith("WARN M1: split `span:`") for l in lines), lines)
        rc, lines = first("span: too big", size="L")
        self.assertFalse(any("split" in l for l in lines), lines)
        rc, lines = first("-", row=1)                                    # last row `-` is fine
        self.assertFalse(any("(last)" in l for l in lines), lines)
        rc, lines = first("premise: x", row=1)                          # last row not `-`: WARN
        self.assertEqual(rc, 0)
        self.assertTrue(any(l.startswith("WARN M2 (last): split") for l in lines), lines)

    def test_program_checker_premise_contract_must_be_produced_by_the_row(self):
        contracts = "- C1 (M1 \u2192 M2): the wire format\n"
        rows = lambda s1: [("code", "yes", "-", "M", s1), ("code", "yes", "-", "M", "-")]
        self.assertEqual(self.split_check(rows("premise C1"), contracts)[0], 0)
        self.assertEqual(self.split_check(rows("premise: C1 fixes the format"), contracts)[0], 0)
        rc, lines = self.split_check(rows("premise C2"), contracts)
        self.assertEqual(rc, 1)
        self.assertTrue(any("C2, a contract M1 does not produce" in l for l in lines), lines)
        rc, lines = self.split_check([("code", "yes", "-", "M", "premise C1"), ("code", "yes", "-", "M", "-")],
                                     "- C1 (M2 \u2192 M3): other\n")
        self.assertTrue(any("C1, a contract M1 does not produce" in l for l in lines), lines)

    def test_program_checker_old_header_warns_once_and_skips_split_checks(self):
        checker = os.path.join(BIN, "orch-program-check.py")
        head = ("# Roadmap\n\n- shape: roadmap \u2014 user asked: \"milestones\"\n\n## Milestones\n\n| M | goal | depends on | mode | tiers | sensitive | review | merge | you | size | confidence |\n"
                "|---|---|---|---|---|---|---|---|---|---|---|\n")
        rows = "".join(f"| {i} | g | {'-' if i == 1 else i - 1} | standard | opus/high | - | code | yes | merge | M | high |\n" for i in (1, 2, 3))
        r = subprocess.run([sys.executable, checker, self.write("old/roadmap.md", head + rows)], stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, encoding="utf-8", errors="replace")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual([l for l in r.stdout.splitlines() if "split" in l],
                         ["WARN milestone table has no `split` column \u2014 old format; add it so each milestone names what forces the split"])
        self.assertTrue(r.stdout.splitlines()[-1].startswith("OK: 3 milestones"), r.stdout)

    def test_roadmap_template_passes_the_header_check(self):
        checker = os.path.join(BIN, "orch-program-check.py")
        tpl = os.path.join(BIN, "..", "skills", "orchestrate", "templates", "roadmap.md")
        r = subprocess.run([sys.executable, checker, tpl], stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", errors="replace")
        self.assertNotIn("header must be", r.stdout)
        self.assertNotIn("no `split` column", r.stdout)
        self.assertNotIn("split", "".join(l for l in r.stdout.splitlines() if l.startswith("FAIL")))

    def test_main_restores_argv(self):
        saved = list(sys.argv)
        with warnings.catch_warnings(), contextlib.redirect_stdout(io.StringIO()):
            warnings.simplefilter("ignore")
            pl.program_check_main(self.write("r/roadmap.md", "# R\n"))
        self.assertEqual(sys.argv, saved)


GUIDE_OK = """# Guide: demo — step 1

## Approach
- login handler → `src/auth/login.py` (new): model it on `src/auth/logout.py` `handle` (copy its error mapping)

## Checklist
- [ ] help text in `docs/usage.md`

## Verify
- `pytest tests/test_login.py` → all pass

## Do / Don't
- Don't touch `src/session/store.py`
"""


class TestGuides(core.Base):
    """`orch plan-check` on steps with a `guide:` file."""

    def setUp(self):
        core.Base.setUp(self)
        self.repo = os.path.join(self.tmp, "repo")
        for f in ("src/auth/logout.py", "docs/usage.md", "src/session/store.py"):
            os.makedirs(os.path.dirname(os.path.join(self.repo, f)), exist_ok=True)
            open(os.path.join(self.repo, f), "w", encoding="utf-8", newline="\n").close()
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        self.pdir = os.path.join(self.tmp, "task")
        os.makedirs(os.path.join(self.pdir, "guides"))
        self.plan = os.path.join(self.pdir, "plan.md")
        with open(self.plan, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(fixture("standard.md").replace("### Step 1 — Auth module\n\n", "### Step 1 — Auth module\n\n- guide: guides/step-1.md\n", 1))

    def guide(self, text):
        with open(os.path.join(self.pdir, "guides", "step-1.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)

    def check(self, *extra):
        rc, out, err = self.run_orch("plan-check", self.plan, *extra)
        return rc, [l for l in out.splitlines() if "guide" in l]

    def test_a_guide_with_a_real_pattern_passes(self):
        self.guide(GUIDE_OK)
        rc, lines = self.check("--repo", self.repo)
        self.assertEqual(rc, 0, lines)
        self.assertEqual(lines, [])

    def test_missing_guide_file_fails(self):
        rc, lines = self.check("--repo", self.repo)
        self.assertEqual(rc, 1)
        self.assertEqual(lines, ["FAIL: step 1: guide guides/step-1.md does not exist"])

    def test_missing_sections_fail(self):
        self.guide(GUIDE_OK.replace("## Verify", "## Testing").replace("## Do / Don't", "## Notes"))
        rc, lines = self.check("--repo", self.repo)
        self.assertEqual(rc, 1)
        self.assertIn("FAIL: step 1: guide lacks section(s): verify, do / don't", lines)

    def test_no_existing_pattern_fails_and_unknown_paths_warn(self):
        # signout.py on its own line (a line saying "new" is exempt: the step may create what it names)
        self.guide(GUIDE_OK.replace(": model it on `src/auth/logout.py` `handle`", "\n- model it on `src/auth/signout.py` `handle`")
                   .replace("`src/session/store.py`", "`src/session/cache.py`"))
        rc, lines = self.check("--repo", self.repo)
        self.assertEqual(rc, 1)
        self.assertTrue(any(l.startswith("FAIL: step 1: guide's Approach cites no existing file") for l in lines), lines)
        self.assertTrue(any(l.startswith("WARN") and "src/auth/signout.py" in l and "src/session/cache.py" in l
                            and "src/auth/login.py" not in l for l in lines), lines)

    def test_symbols_commands_and_routes_are_not_paths(self):
        self.guide(GUIDE_OK.replace("(copy its error mapping)", "(`config.Config`, `s.Items`, `/v1/accounts`, `^[0-9]+$`, `Desktop/...Tests.cs`)"))
        rc, lines = self.check("--repo", self.repo)
        self.assertEqual((rc, lines), (0, []))

    def test_suffix_and_bare_names_resolve(self):
        self.guide(GUIDE_OK.replace("`src/auth/logout.py` `handle`", "`auth/logout.py` `handle`, beside `store.py`"))
        rc, lines = self.check("--repo", self.repo)
        self.assertEqual((rc, lines), (0, []))

    def test_no_repo_warns_instead_of_checking(self):
        self.guide(GUIDE_OK)
        rc, lines = self.check()
        self.assertEqual(rc, 0)
        self.assertEqual(lines, ["WARN: step 1: guide paths not checked (no worktree or repo to check against)"])

    def test_the_binding_block_is_checked_and_counted(self):
        self.guide(GUIDE_OK)
        with open(self.plan, encoding="utf-8") as fh:
            text = fh.read()
        with open(self.plan, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text + "\n## Revision 9\n\n### Step 12 — added\n\n- size: S\n- files: /a/c.py\n- do: z\n"
                     "- contract: c\n- done when: d\n- guide: guides/step-12.md\n- sketch: sketches/step-12.md\n")
        rc, out, err = self.run_orch("plan-check", self.plan, "--repo", self.repo)
        self.assertEqual(rc, 1, out)
        self.assertIn("FAIL: step 12: guide guides/step-12.md does not exist", out)
        self.assertIn("WARN: step 12: sketch sketches/step-12.md", out)
        self.assertIn("6 step(s))", out.splitlines()[-1])

    def test_a_sketch_beside_the_plan_or_in_the_task_dir_is_found(self):
        self.guide(GUIDE_OK)
        plan = os.path.join(self.pdir, "m01-x", "plan.md")
        os.makedirs(os.path.dirname(plan))
        with open(plan, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(fixture("standard.md").replace("- sketch: none", "- sketch: m01-x/sketches/step-1.md", 1))
        rc, out, err = self.run_orch("plan-check", plan)
        self.assertIn("WARN: step 1: sketch m01-x/sketches/step-1.md", out)
        os.makedirs(os.path.join(self.pdir, "m01-x", "sketches"))
        open(os.path.join(self.pdir, "m01-x", "sketches", "step-1.md"), "w", encoding="utf-8", newline="\n").close()
        rc, out, err = self.run_orch("plan-check", plan)
        self.assertNotIn("sketch", out)

    def test_guide_none_is_ignored_and_long_guides_warn(self):
        with open(self.plan, encoding="utf-8") as fh:
            text = fh.read()
        with open(self.plan, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text.replace("- guide: guides/step-1.md", "- guide: none"))
        self.assertEqual(self.check("--repo", self.repo), (0, []))
        with open(self.plan, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        self.guide(GUIDE_OK + "\n" + " word" * 700)
        rc, lines = self.check("--repo", self.repo)
        self.assertEqual(rc, 0)
        self.assertTrue(any(l.startswith("WARN: step 1: guide is ") for l in lines), lines)


class TestSuffixedRevisionHeadings(unittest.TestCase):
    """`Step <id> (…)` headings, amendments beside the step, and plan-check over the binding blocks."""

    BLOCK = "### %s\n\n- size: S\n- files: /a/b.py\n- depends: %s\n- do: %s\n- contract: c\n- done when: d\n\n"

    def plan(self, steps, *revisions):
        text = "# Plan\n\n- planned against: 0123abc\n\n## Summary\n\n- steps: 1. a 2. b\n\n## Steps\n\n" + "".join(
            self.BLOCK % s for s in steps)
        for n, body in enumerate(revisions, 1):
            text += "## Revision %d\n\n%s" % (n, body)
        return text

    def fails(self, text):
        return [m for level, m in pl.check_plan(pl.parse_plan(text)) if level == "FAIL"]

    def warns(self, text):
        return [m for level, m in pl.check_plan(pl.parse_plan(text)) if level == "WARN"]

    def test_the_heading_forms_parse_with_their_suffix(self):
        heads = (("Step 1 (rev 1) — Alpha", "1", "rev 1", "Alpha"), ("Step 0 (rev 1)", "0", "rev 1", ""),
                 ("Step 9 (R2 amendment)", "9", "R2 amendment", ""), ("Step 15 (amended)", "15", "amended", ""),
                 ("Step 4 (Revision 1, supersedes Step 4) — Beta", "4", "Revision 1, supersedes Step 4", "Beta"),
                 ("Step 11 (R1) — Gamma", "11", "R1", "Gamma"), ("Step 3: Delta (with a note)", "3", "", "Delta (with a note)"),
                 ("Step 5 — Epsilon", "5", "", "Epsilon"), ("Step 6", "6", "", ""))
        for head, sid, suffix, title in heads:
            p = pl.parse_plan("# P\n\n## Steps\n\n### %s\n\n- do: x\n" % head)
            step = p.step(sid)
            self.assertIsNotNone(step, head)
            self.assertEqual((step.suffix, step.title), (suffix, title), head)
        for head in ("Step 2 (a (nested) one)", "Step 2 (unclosed", "Step 2 (a) (b)", "Step 2 and then"):
            self.assertEqual(pl.parse_plan("# P\n\n## Steps\n\n### %s\n\n- do: x\n" % head).ids(), [], head)

    def test_a_suffixed_block_replaces_the_step_unless_it_amends(self):
        steps = [("Step 1 — one", "none", "old one"), ("Step 2 — two", "none", "old two")]
        rev = self.BLOCK % ("Step 1 (rev 1) — one again", "none", "new one") + \
            self.BLOCK % ("Step 2 (R1 amendment)", "none", "more two")
        p = pl.parse_plan(self.plan(steps, rev))
        self.assertEqual(p.step("1").field_text("do"), "new one")
        self.assertEqual(p.step("2").field_text("do"), "old two")
        self.assertEqual([(n, s.id) for n, s in p.amendments("2")], [(1, "2")])
        self.assertEqual(p.amendments("1"), [])

    def test_a_revision_added_step_without_contract_and_done_when_fails(self):
        text = self.plan([("Step 1 — a", "none", "x"), ("Step 2 — b", "1", "y")],
                         "### Step 3 — added\n\n- size: S\n- files: /a/c.py\n- do: z\n")
        self.assertIn("step 3 lacks: contract, done when", self.fails(text))

    def test_unknown_depends_and_cycles(self):
        steps = [("Step 1 — a", "none", "x"), ("Step 2 — b", "1", "y")]
        added = self.BLOCK % ("Step 3 — c", "2", "z")
        self.assertIn("step 3 depends on unknown step 9",
                      self.fails(self.plan(steps, self.BLOCK % ("Step 3 — c", "9", "z"))))
        # a restated step may depend on a step added later: no cycle, no fail
        self.assertEqual(self.fails(self.plan(steps, self.BLOCK % ("Step 3 — c", "1", "z") +
                                              self.BLOCK % ("Step 2 — b again", "3", "y2"))), [])
        cycle = self.fails(self.plan(steps, added + self.BLOCK % ("Step 1 — a again", "3", "x2")))
        self.assertEqual(len(cycle), 1, cycle)
        self.assertIn("cycle", cycle[0])
        self.assertIn("cycle", self.fails(self.plan(steps, self.BLOCK % ("Step 2 — b again", "2", "y2")))[0])
        # two blocks of the Steps section keep the older rule
        early = self.fails(self.plan([("Step 1 — a", "2", "x"), ("Step 2 — b", "none", "y")]))
        self.assertEqual(early, ["step 1 depends on step 2, which is not earlier"])

    def test_summary_matches_the_steps_section_or_the_whole_plan(self):
        steps = [("Step 1 — a", "none", "x"), ("Step 2 — b", "none", "y")]
        text = self.plan(steps, self.BLOCK % ("Step 3 — c", "none", "z"))
        self.assertFalse([w for w in self.warns(text) if "Summary lists" in w])
        self.assertFalse([w for w in self.warns(text.replace("2. b", "2. b 3. c")) if "Summary lists" in w])

    def test_points_back(self):
        for text in ("as the original step 6, with one change", "keep the original step 10 contract",
                     "unchanged from Revision 1", "as in step 8", "Edge cases as in the original.",
                     "unchanged since the original block", "- files: as Revision 1's step 8"):
            self.assertTrue(pl.points_back(text), text)
        for text in ("the file stays unchanged", "unchanged", "the original file is kept", "as in the code today",
                     "run it as the original caller did"):
            self.assertFalse(pl.points_back(text), text)

    def test_a_restated_step_that_points_back_warns_once(self):
        steps = [("Step 1 — a", "none", "x")]
        text = self.plan(steps, self.BLOCK % ("Step 1 — a again", "none", "as the original step 1, and y"))
        self.assertEqual(len([w for w in self.warns(text) if "points back" in w]), 1)
        self.assertFalse([w for w in self.warns(self.plan([("Step 1 — a", "none", "as in step 8")])) if "points back" in w])


class TestRevisionReplacesStep(unittest.TestCase):
    PLAN = ("# Plan\n\n## Steps\n\n### Step 1 — old\n\n- do: old work\n- done when: old\n\n"
            "### Step 2 — keep\n\n- do: keep\n- done when: keep\n\n"
            "## Revision 1\n\n### Step 1 — new\n\n- do: new work\n- done when: new\n\n"
            "### Step 2 — changes (amends)\n\n- do: more\n- done when: more\n\n"
            "## Revision 2\n\n### Step 1 — newest\n\n- do: newest work\n- done when: newest\n")

    def test_the_latest_full_block_binds(self):
        self.assertEqual(pl.parse_plan(self.PLAN).step("1").title, "newest")

    def test_an_amendment_does_not_replace(self):
        self.assertEqual(pl.parse_plan(self.PLAN).step("2").title, "keep")

    def test_a_block_without_done_when_does_not_replace(self):
        p = pl.parse_plan("# Plan\n\n## Steps\n\n### Step 1 — old\n\n- do: a\n- done when: a\n\n"
                          "## Revision 1\n\n### Step 1 — extra\n\n- do: b\n")
        self.assertEqual(p.step("1").title, "old")

    def test_order_and_count_keep_the_step_once(self):
        p = pl.parse_plan(self.PLAN)
        self.assertEqual(p.ids(), ["1", "2"])
        self.assertEqual(p.step_count(), 2)
        self.assertEqual([s.title for s in p.current_steps()], ["newest", "keep"])


if __name__ == "__main__":
    unittest.main()
