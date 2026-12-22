"""questions.py: dependent questions (`orch ask --show-if`), visibility, and every reader of the open ones."""
import json
import os
import shutil
import unittest
from unittest import mock

from test_statusjson import DASH, Base, run_cli  # also puts plugin/bin on sys.path

from orchlib import cli, dashboard as db, flow, questions as qs, resume, statusjson as sj  # noqa: E402

LIMIT = ["--options", "Add a limit :: cap it|Leave it :: as is", "--blocks", "1"]


class Tasks(Base):
    SLUG = "app/qs"

    def setUp(self):
        Base.setUp(self)
        self.d = self.task("qs")

    def run_q(self, *argv):
        return run_cli(self.root, *(list(argv) + ["-t", self.SLUG]))

    def ok(self, *argv):
        rc, out, err = self.run_q(*argv)
        self.assertEqual(rc, 0, (argv, err))
        return out

    def read(self, name="questions.md"):
        path = os.path.join(self.d, name)
        if not os.path.exists(path):
            return None
        with open(path, "rb") as fh:
            return fh.read()

    def refuses(self, argv, *words):
        """Exit 1, a message holding every word, and no file of the task changed."""
        before = [self.read(n) for n in ("questions.md", "journal.jsonl", "log.md")]
        rc, out, err = self.run_q(*argv)
        self.assertEqual((rc, out), (1, ""), (argv, err))
        for word in words:
            self.assertIn(word, err)
        self.assertEqual([self.read(n) for n in ("questions.md", "journal.jsonl", "log.md")], before, argv)

    def questions(self):
        return qs.load_questions(self.d)

    def states(self):
        return qs.visibility(self.questions())

    def block(self, group=None):
        rc, out, err = run_cli(self.root, *(["status", "--json"] + (["--question-group", group] if group else [])))
        self.assertEqual((rc, err), (0, ""))
        task = json.loads(out)["tasks"][0]
        self.assertIsNone(task["error"])
        return task

    def chain(self):
        """Q1 (Add a limit / Leave it), Q2 on Q1, Q3 on Q2."""
        self.ok("ask", "Limit?", *LIMIT)
        self.ok("ask", "How big?", "--options", "10 :: small|20 :: large", "--blocks", "4", "--show-if", "Q1=Add a limit")
        self.ok("ask", "Per hour?", "--blocks", "5", "--show-if", "Q2=20")


class TestAsk(Tasks):
    def test_stored_form_is_one_json_line_in_the_given_order(self):
        self.ok("ask", "Which?", "--options", "Café :: a|Thé; au, lait :: b|c :: c")
        self.ok("ask", "More?", "--options", "x :: x|y :: y")
        self.ok("ask", "Then?", "--show-if", "2=y", "--show-if", "Q1=Thé; au, lait")
        block = self.read().decode("utf-8").split("## Q3")[1]
        self.assertIn('\n- show if: [{"q": 2, "any": ["y"]}, {"q": 1, "any": ["Thé; au, lait"]}]\n', block)
        self.assertEqual(self.questions()[2].conditions(), [(2, ["y"]), (1, ["Thé; au, lait"])])

    def test_comma_means_any_of_and_a_whole_label_wins(self):
        self.ok("ask", "Which?", "--options", "a :: a|b :: b|c, d :: cd")
        self.ok("ask", "Any?", "--show-if", "Q1= a , b ")
        self.ok("ask", "Whole?", "--show-if", "Q1=c, d")
        self.assertEqual([q.conditions() for q in self.questions()[1:]], [[(1, ["a", "b"])], [(1, ["c, d"])]])

    def test_output_line_says_shown_waiting_or_not_needed(self):
        self.ok("ask", "Limit?", *LIMIT)
        self.assertEqual(self.ok("ask", "Size?", "--show-if", "Q1=Add a limit", "--blocks", "4"), "Q2 waits on Q1 (blocks 4)\n")
        self.ok("answer", "1", "Leave it")
        self.assertEqual(self.ok("ask", "Burst?", "--show-if", "Q1=Leave it"), "Q3 open (blocks all; shown now)\n")
        self.assertEqual(self.ok("ask", "Cap?", "--show-if", "Q1=Add a limit"), "Q4 not needed (Q1 was answered otherwise)\n")
        self.assertEqual(self.ok("ask", "Plain?"), "Q5 open (blocks all)\n")

    def test_a_dependent_takes_its_parents_group(self):
        self.ok("ask", "Limit?", "--group", "api", *LIMIT)
        self.ok("ask", "Size?", "--show-if", "Q1=Add a limit")
        self.ok("ask", "Unit?", "--show-if", "Q1=Add a limit", "--group", "api")
        self.ok("ask", "Loose?", *LIMIT)
        self.ok("ask", "Child?", "--show-if", "Q4=Leave it")
        self.assertEqual([q.fields.get("group") for q in self.questions()], ["api", "api", "api", None, None])

    def test_refusals_write_nothing(self):
        self.refuses(["ask", "no file yet", "--show-if", "Q1=a"], "no question Q1")
        self.assertIsNone(self.read())
        self.ok("ask", "Which?", "--options", "A :: a|B :: b|A,B :: both|Hold on :: wait", "--group", "g")
        self.ok("ask", "Free text?", "--group", "g")
        self.ok("ask", "Gone?", "--options", "A :: a", "--group", "g")
        self.ok("answer", "3", "--withdraw")
        self.ok("ask", "Other group?", "--options", "A :: a", "--group", "h")
        self.ok("ask", "No group?", "--options", "A :: a")
        self.ok("ask", "Many?", "--options", "|".join("o%d :: x" % i for i in range(11)))
        ask = ["ask", "child", "--show-if"]
        self.refuses(ask + ["Q9=A"], "no question Q9")
        self.refuses(ask + ["Q3=A"], "Q3 is withdrawn")
        self.refuses(ask + ["Q2=A"], "Q2 has no options")
        self.refuses(ask + ["Q1=C"], "not an option label of Q1")
        self.refuses(ask + ["Q1=B,C"], "not an option label of Q1")
        self.refuses(ask + ["Q1=B,"], "not an option label of Q1")
        self.refuses(ask + ["Q1=a"], "not an option label of Q1")
        self.refuses(ask + ["Q1=A,B"], "ambiguous")
        self.refuses(ask + ["Q1=Hold on"], "Hold on")
        self.refuses(ask + ["Q1=B,Hold on"], "Hold on")
        self.refuses(ask + ["Q1"], "--show-if takes")
        self.refuses(ask + ["Q1="], "--show-if takes")
        self.refuses(ask + ["x=A"], "bad question id")
        self.refuses(["ask", "child"] + ["--show-if", "Q1=B"] * 6, "at most 5")
        self.refuses(ask + ["Q6=" + ",".join("o%d" % i for i in range(11))], "at most 10")
        self.refuses(ask + ["Q1=B", "--options", "x :: x", "--assume", "x", "--reversible", "yes"], "--assume")
        self.refuses(ask + ["Q1=B", "--group", "h"], "differs from the parent's group")
        self.refuses(ask + ["Q5=A", "--group", "g"], "differs from the parent's group")
        self.refuses(ask + ["Q1=B", "--show-if", "Q4=A"], "different groups")
        self.refuses(ask + ["Q1=B", "--show-if", "Q5=A"], "different groups")
        self.ok("ask", "five and ten are fine", *(["--show-if", "Q6=" + ",".join("o%d" % i for i in range(10))] * 5))

    def test_the_open_question_warning_counts_waiting_but_not_unneeded_ones(self):
        self.ok("ask", "Limit?", *LIMIT)
        for i in range(qs.OPEN_WARN - 3):
            self.ok("ask", "q%d" % i)
        self.assertEqual(self.run_q("ask", "w", "--show-if", "Q1=Add a limit")[2], "")     # one short, w waiting
        self.assertIn("warning: %d open" % qs.OPEN_WARN, self.run_q("ask", "the last")[2])
        self.ok("answer", "1", "Leave it")           # Q1 is answered and w is no longer needed: two fewer
        self.assertEqual(self.run_q("ask", "again")[2], "")


YES_NO = ["--options", "Yes :: go|No :: stop"]


class TestLooseLabels(Tasks):
    """D7: an answer that differs from one label only in case, spacing, a final `.` or `!` or "(recommended)" is that label."""

    def answers(self):
        return [q.answer for q in self.questions()]

    def test_a_loosely_typed_label_is_stored_as_the_label(self):
        typed = ("yes", "Yes (recommended)", " yes. ", "YES!", "y es", "Yes, but later", "hold ON")
        for i, text in enumerate(typed, 1):
            self.ok("ask", "Go %d?" % i, *YES_NO)
            self.ok("answer", str(i), text)
        self.assertEqual(self.answers(), ["Yes", "Yes", "Yes", "Yes", "y es", "Yes, but later", "hold ON"])

    def test_labels_that_differ_only_in_case_stay_exact(self):
        for n, text in enumerate(("Yes", "yes", "YES"), 1):
            self.ok("ask", "Case %d?" % n, "--options", "Yes :: upper|yes :: lower")
            self.ok("answer", str(n), text)
        self.assertEqual(self.answers(), ["Yes", "yes", "YES"])

    def test_change_several_at_once_and_multi_parts_match_too(self):
        self.ok("ask", "One?", *YES_NO)
        self.ok("ask", "Two?", "--multi", "--options", "Red paint :: r|Blue :: b")
        self.ok("answers", "1", "no.", "2", "red   PAINT|blue!")
        self.assertEqual(self.answers(), ["No", "Red paint|Blue"])
        self.ok("answer", "1", "YES", "--change")
        self.assertEqual(self.answers()[0], "Yes")
        self.refuses(["answer", "1", "yes.", "--change"], "unchanged")

    def test_auto_stays_exact(self):
        self.ok("ask", "Go?", "--recommended", "Yes", "--reversible", "yes", *YES_NO)
        self.refuses(["answers", "--auto", "1", "yes"], "is not Q1's recommended option")


class TestDependentLines(Tasks):
    """An answer that moves a dependent question's state says so."""

    def test_an_answer_names_the_dependents_it_moved(self):
        self.chain()
        self.assertEqual(self.ok("answer", "1", "Add a limit"), "Q1 answered\nQ2 now asked\n")
        self.assertEqual(self.ok("answer", "2", "10"), "Q2 answered\nQ3 not needed now (was open)\n")

    def test_an_answer_that_is_no_label_is_explained(self):
        self.chain()
        self.assertEqual(self.ok("answer", "1", "Leave it for now"),
                         "Q1 answered\nQ2 not needed now (was open)\nQ3 not needed now (was open)\n"
                         'Q1: "Leave it for now" is none of its labels (Add a limit | Leave it); to pick one: '
                         'orch answer Q1 "<label>" --change\n')
        self.assertEqual(self.questions()[0].answer, "Leave it for now")
        self.assertEqual(self.ok("answer", "1", "Add a limit", "--change"),
                         'Q1 changed: "Leave it for now" -> "Add a limit"\nQ2 now asked\nQ3 waits on Q2\n')

    def test_a_change_to_no_label_is_explained_and_a_withdrawal_names_them(self):
        self.chain()
        self.ok("answer", "1", "Add a limit")
        self.assertIn('orch answer Q1 "<label>" --change', self.ok("answer", "1", "Something else", "--change"))
        self.ok("ask", "Other?", *YES_NO)
        self.ok("ask", "Then?", "--show-if", "Q4=Yes")
        self.assertEqual(self.ok("answer", "4", "--withdraw"), "Q4 withdrawn\nQ5 not needed now (was open)\n")

    def test_several_answers_list_the_effects_after_their_own_lines(self):
        self.chain()
        self.ok("ask", "Other?", *YES_NO)
        self.ok("ask", "Then?", "--show-if", "Q4=Yes")
        self.assertEqual(self.ok("answers", "4", "yes", "1", "nope"),
                         "Q4 answered\nQ1 answered\nQ2 not needed now (was open)\nQ3 not needed now (was open)\n"
                         'Q5 now asked\nQ1: "nope" is none of its labels (Add a limit | Leave it); to pick one: '
                         'orch answer Q1 "<label>" --change\n')

    def test_checkpoint_lists_open_questions_that_are_not_needed(self):
        self.ok("ask", "Limit?", *LIMIT)
        for n in range(9):
            self.ok("ask", "More %d?" % n, "--show-if", "Q1=Add a limit")
        self.ok("ask", "Gone?", *YES_NO)
        self.ok("ask", "After?", "--show-if", "Q11=Yes")
        self.ok("answer", "11", "--withdraw")
        self.ok("answer", "1", "Leave it")
        lines = [x for x in self.ok("checkpoint").split("\n") if "not needed" in x]
        self.assertEqual(len(lines), 8, lines)
        self.assertEqual(lines[0], "  Q2 not needed: Q1 was answered otherwise (blocks all)")
        self.assertNotIn("not needed", self.ok("checkpoint", "--ask"))

    def test_a_not_needed_question_says_when_its_parent_was_withdrawn(self):
        self.ok("ask", "Gone?", *YES_NO)
        self.ok("ask", "After?", "--show-if", "Q1=Yes", "--blocks", "3")
        self.ok("answer", "1", "--withdraw")
        self.assertIn("  Q2 not needed: Q1 was withdrawn (blocks 3)\n", self.ok("checkpoint"))


def parsed(*blocks):
    """Questions from (status, extra field lines) pairs, numbered from 1."""
    text = "".join("## Q%d — q\n- status: %s\n%s\n" % (n, status, "".join("- %s\n" % f for f in fields))
                   for n, (status, *fields) in enumerate(blocks, 1))
    return qs.parse(text.splitlines(True))


def on(n, *labels):
    return "show if: %s" % json.dumps([{"q": n, "any": list(labels)}])


def answer(text):
    return "answer: %s (2026-03-01T13:00Z)" % text


class TestVisibility(unittest.TestCase):
    def of(self, *blocks):
        states = qs.visibility(parsed(*blocks))
        return [states[n] for n in sorted(states)]

    def test_one_condition_by_parent_status(self):
        child = ("open", on(1, "yes (soft)"))
        for parent, want in (
                (("open",), "hidden"),
                (("answered", answer("yes (soft)")), "shown"),
                (("assumed", answer("yes (soft)")), "shown"),
                (("answered", "answer: yes (soft)"), "shown"),                # a hand-written answer with no time
                (("answered", answer("no")), "not_needed"),
                (("answered", answer("Yes (soft)")), "not_needed"),           # typed, not exactly a label
                (("answered", answer("Hold on")), "hidden"),
                (("answered", answer("HOLD ON")), "hidden"),
                (("withdrawn",), "not_needed")):
            self.assertEqual(self.of(parent, child), ["shown", want], parent)

    def test_multi_parent_matches_any_part_and_single_parent_does_not_split(self):
        child = ("open", on(1, "b"))
        self.assertEqual(self.of(("answered", "multi: yes", answer("a|b")), child), ["shown", "shown"])
        self.assertEqual(self.of(("answered", "multi: yes", answer("a|c")), child), ["shown", "not_needed"])
        self.assertEqual(self.of(("answered", answer("a|b")), child), ["shown", "not_needed"])

    def test_all_conditions_must_hold_and_never_beats_pending(self):
        both = 'show if: [{"q": 1, "any": ["a"]}, {"q": 2, "any": ["b"]}]'
        a, b = ("answered", answer("a")), ("answered", answer("b"))
        self.assertEqual(self.of(a, b, ("open", both))[2], "shown")
        self.assertEqual(self.of(a, ("open",), ("open", both))[2], "hidden")
        self.assertEqual(self.of(("open",), ("answered", answer("x")), ("open", both))[2], "not_needed")

    def test_a_chain(self):
        mid = ("open", on(1, "a"))
        end = ("open", on(2, "b"))
        self.assertEqual(self.of(("open",), mid, end), ["shown", "hidden", "hidden"])
        self.assertEqual(self.of(("answered", answer("z")), mid, end), ["shown", "not_needed", "not_needed"])
        # a not-needed parent decides its child even when that parent holds a matching answer
        done = ("answered", on(1, "a"), answer("b"))
        self.assertEqual(self.of(("answered", answer("z")), done, end), ["shown", "not_needed", "not_needed"])
        states, causes = qs.evaluate(parsed(("answered", answer("z")), mid, end))
        self.assertEqual(causes, {2: 1, 3: 1})
        self.assertEqual(qs.evaluate(parsed(("open",), mid, end))[1], {2: 1, 3: 2})

    def test_a_missing_parent_is_never(self):
        text = "## Q5 — q\n- status: open\n- %s\n" % on(3, "a")
        self.assertEqual(qs.visibility(qs.parse(text.splitlines(True))), {5: "not_needed"})

    def test_a_malformed_line_reads_as_no_condition(self):
        for raw in ("not json", "{}", '"Q1"', "[1]", "[{}]", '[{"q": "1", "any": ["a"]}]',
                    '[{"q": true, "any": ["a"]}]', '[{"q": 1, "any": []}]', '[{"q": 1, "any": "a"}]',
                    '[{"q": 1, "any": [1]}]', '[{"q": 2, "any": ["a"]}]', '[{"q": 3, "any": ["a"]}]',
                    '[{"q": 0, "any": ["a"]}]', '[{"q": 1, "any": ["a"]}, 7]', "[" * 100000, "[]", ""):
            self.assertEqual(self.of(("withdrawn",), ("open", "show if: " + raw))[1], "shown", raw[:40])


class TestReaders(Tasks):
    def test_open_and_waiting_ones(self):
        self.chain()
        self.ok("ask", "Dead?", "--options", "a :: a|b :: b")
        self.ok("answer", "4", "b")
        self.ok("ask", "Never?", "--show-if", "Q4=a")
        self.assertEqual([q.n for q in qs.open_ones(self.d)], [1])
        self.assertEqual([q.n for q in qs.waiting_ones(self.d)], [2, 3])
        self.assertEqual(self.states()[5], "not_needed")
        self.assertEqual(cli.open_questions(self.d), 1)
        self.assertEqual(db.questions_of(self.d), (1, [{"id": "Q1", "text": "Limit?", "blocks": "1"}]))

    def test_open_questions_never_raises(self):
        self.assertEqual(cli.open_questions(self.d), 0)
        os.mkdir(os.path.join(self.d, "questions.md"))
        self.assertEqual(cli.open_questions(self.d), 0)

    def test_show_resume_and_end_count_shown_and_waiting(self):
        self.chain()
        self.assertIn("open questions: 1\n", self.ok("show"))
        rc, out, err = run_cli(self.root, "resume", self.SLUG)
        self.assertEqual(rc, 0, err)
        self.assertIn("open questions: 1 (2 waiting on earlier answers)\n  Q1 (blocks 1): Limit?\nlog (last 8):", out)
        end = flow.digest(self.d, "done", 0, "merged")
        self.assertIn("open questions: 1 (2 waiting on earlier answers)", end)
        self.assertFalse([line for line in end if line.startswith(("  Q2", "  Q3"))])

    def test_checkpoint_lists_waiting_ones_after_the_open_ones(self):
        self.chain()
        self.assertEqual(self.ok("checkpoint"),
                         "checkpoint: 1 open question\n  Q1 (blocks 1): Limit?\n"
                         "  Q2 waits on Q1 (blocks 4)\n  Q3 waits on Q2 (blocks 5)\n")
        out = self.ok("checkpoint", "--ask").split("\n")
        self.assertTrue(out[0].startswith("checkpoint: 1 open, 1 shown in orch-pane."), out[0])
        self.assertEqual(out[1:], ["  Q1 (blocks 1): Limit?",
                                   "2 wait on earlier answers; their steps stay blocked.", ""])
        recs = [json.loads(x) for x in self.read("journal.jsonl").decode().split("\n") if x]
        self.assertEqual([(r["questions"], r["asked"]) for r in recs if r["kind"] == "checkpoint"],
                         [(1, False), (1, True)])

    def test_checkpoint_with_nothing_shown_but_some_waiting(self):
        self.chain()
        self.ok("answer", "1", "Hold on")
        self.assertEqual(self.ok("checkpoint"),
                         "checkpoint: 0 open questions\n  Q2 waits on Q1 (blocks 4)\n  Q3 waits on Q2 (blocks 5)\n")
        self.assertEqual(self.ok("checkpoint", "--ask"),
                         "checkpoint: 0 open questions\n2 wait on earlier answers; their steps stay blocked.\n")


class TestAnswer(Tasks):
    def test_a_question_that_is_not_shown_is_refused(self):
        self.chain()
        self.refuses(["answer", "2", "20"], "Q2 waits on Q1; nothing written")
        self.refuses(["answer", "3", "yes"], "Q3 waits on Q2; nothing written")
        self.refuses(["answers", "1", "Add a limit", "3", "yes"], "Q3 waits on Q2; nothing written")
        self.refuses(["answers", "1", "Leave it", "2", "20"], "Q2 is not needed; nothing written")
        self.refuses(["answers", "1", "Hold on", "2", "20"], "Q2 waits on Q1; nothing written")
        self.ok("answer", "1", "Leave it")
        self.refuses(["answer", "2", "20"], "Q2 is not needed; nothing written")
        self.refuses(["answers", "--via", "pane", "3", "x"], "Q3 is not needed; nothing written")

    def test_one_call_answers_a_question_and_the_ones_it_reveals(self):
        self.chain()
        self.assertEqual(self.ok("answers", "3", "yes", "2", "20", "1", "Add a limit"),
                         "Q3 answered\nQ2 answered\nQ1 answered\n")
        self.assertEqual([q.status for q in self.questions()], ["answered"] * 3)

    def test_auto_answers_follow_the_same_rule(self):
        self.ok("ask", "Limit?", "--options", "Add a limit :: cap|Leave it :: as is", "--recommended", "Add a limit",
                "--reversible", "yes")
        self.ok("ask", "How big?", "--options", "10 :: small|20 :: large", "--recommended", "20", "--reversible", "yes",
                "--show-if", "Q1=Add a limit")
        self.refuses(["answers", "--auto", "2", "20"], "Q2 waits on Q1; nothing written")
        self.ok("answers", "--auto", "2", "20", "1", "Add a limit")
        self.assertEqual([q.status for q in self.questions()], ["assumed", "assumed"])

    def test_a_question_that_is_not_shown_can_still_be_withdrawn(self):
        self.chain()
        self.ok("answer", "3", "--withdraw")
        self.ok("answer", "1", "Leave it")
        self.ok("answer", "2", "--withdraw")
        self.assertEqual([q.status for q in self.questions()], ["answered", "withdrawn", "withdrawn"])


class TestStatusJson(Tasks):
    def test_counts_flags_and_open_group(self):
        self.ok("ask", "Held?", "--group", "z", *LIMIT)
        self.ok("ask", "Waits?", "--show-if", "Q1=Add a limit")
        self.ok("ask", "Dead?", "--group", "d", "--options", "a :: a|b :: b")
        self.ok("ask", "Never?", "--show-if", "Q3=a")
        self.ok("answer", "1", "Hold on")
        self.ok("answer", "3", "b")
        q = self.block()["questions"]
        self.assertEqual(q["counts"], {"open": 0, "answered": 2, "assumed": 0, "withdrawn": 0, "waiting": 1,
                                       "not_needed": 1})
        self.assertEqual((q["open_group"], q["open"]), (None, []))     # no shown question picks a group
        self.assertEqual([(g["label"], g["counts"]["waiting"], g["counts"]["not_needed"]) for g in q["groups"]],
                         [("z", 1, 0), ("d", 0, 1)])
        self.ok("ask", "Now?", "--group", "later")
        task = self.block()
        self.assertEqual((task["questions"]["open_group"], task["questions_open"]), ("later", 1))
        (e,) = self.block("z")["questions"]["open"]                    # the waiting one is listed, flagged
        self.assertEqual((e["id"], e["visibility"], e["show_if"]),
                         ("Q2", "hidden", [{"id": "Q1", "any": ["Add a limit"]}]))
        (e,) = self.block("d")["questions"]["open"]
        self.assertEqual((e["id"], e["visibility"]), ("Q4", "not_needed"))
        history = self.block()["questions"]["history"]
        self.assertEqual({(h["id"], h["visibility"], str(h["show_if"])) for h in history},
                         {("Q1", "shown", "[]"), ("Q3", "shown", "[]")})

    def test_every_detail_level_carries_show_if_and_visibility_clamped(self):
        self.ok("ask", "Which?", "--options", "|".join("o%d :: x" % i for i in range(12)))
        questions = self.questions()
        many = [{"q": 1, "any": ["o%d" % i for i in range(12)]}] * 7
        questions += qs.parse(["## Q2 — hand written\n", "- status: open\n", "- show if: %s\n" % json.dumps(many)])
        states = qs.visibility(questions)
        for detail, tight in (("full", False), ("compact", False), ("minimal", False), ("history", False),
                              ("history", True)):
            e = sj.question_entry(questions[1], states[2], detail, tight)
            self.assertEqual(e["visibility"], "hidden", detail)
            self.assertEqual(len(e["show_if"]), 5, detail)
            self.assertEqual(e["show_if"][0], {"id": "Q1", "any": ["o%d" % i for i in range(10)]}, detail)

    def test_conditions_on_history_entries_count_against_the_byte_budget(self):
        labels = ["%d %s" % (i, "y" * 150) for i in range(2)]
        self.ok("ask", "Which?", "--options", "|".join("%s :: x" % x for x in labels), "--topic", "t")
        for i in range(60):
            self.ok("ask", "q%d %s" % (i, "w " * 200), "--show-if", "Q1=%s" % ",".join(labels))
        self.ok("answers", *sum([["%d" % n, labels[0] if n == 1 else "a " * 200] for n in range(1, 62)], []))
        states = qs.visibility(self.questions())
        done = self.questions()
        free = sj.fit(done, states, tail="history", full_budget=0, total=10 ** 9)
        total = 60000          # room for every entry tight with its conditions, not for them all at the usual clips
        tight = sj.fit(done, states, tail="history", full_budget=0, total=total)
        self.assertGreater(sum(map(sj.printed_size, free)), total)
        self.assertLessEqual(sum(map(sj.printed_size, tight)), total)
        self.assertEqual([e["show_if"] for e in tight], [e["show_if"] for e in free])


class Changes(Tasks):
    def at(self, minute):
        """The CLI's clock, for the calls inside."""
        return mock.patch("test_statusjson.NOW_ENV", "2026-03-01T%sZ" % minute)

    def q(self, n):
        return [x for x in self.questions() if x.n == n][0]

    def answered_chain(self):
        self.chain()
        self.ok("answers", "--via", "pane", "1", "Add a limit", "2", "20", "3", "yes")


class TestChange(Changes):
    def test_a_change_keeps_the_old_answer_and_says_how_the_new_one_arrived(self):
        self.ok("ask", "Limit?", *LIMIT)
        self.ok("answers", "--via", "pane", "1", "Add a limit")
        with self.at("14:00"):
            self.assertEqual(self.ok("answer", "Q1", "Leave it", "--change"),
                             'Q1 changed: "Add a limit" -> "Leave it"\n')
        q = self.q(1)
        self.assertEqual((q.status, q.fields["answer"], q.fields["changed"], q.fields.get("via")),
                         ("answered", "Leave it (2026-03-01T14:00Z)", "2026-03-01T14:00Z", None))
        first = {"answer": "Add a limit", "at": "2026-03-01T13:00Z", "via": "pane", "until": "2026-03-01T14:00Z"}
        self.assertEqual(q.old_answers(), [first])
        self.assertIn("question Q1 changed: Leave it", self.read("log.md").decode())
        with self.at("15:00"):
            self.ok("answer", "1", "something typed", "--change", "--via", "pane")
        q = self.q(1)
        self.assertEqual(q.fields["via"], "pane")
        self.assertEqual(q.old_answers(), [first, {"answer": "Leave it", "at": "2026-03-01T14:00Z", "via": None,
                                                   "until": "2026-03-01T15:00Z"}])

    def test_a_changed_assumed_answer_is_answered(self):
        self.ok("ask", "Which?", "--options", "a :: a|b :: b", "--reversible", "yes", "--assume", "a")
        self.ok("answer", "1", "b", "--change")
        self.assertEqual((self.q(1).status, self.q(1).old_answers()[0]["answer"]), ("answered", "a"))

    def test_the_panes_argv_takes_any_text(self):
        self.ok("ask", "Free?")
        self.ok("answer", "1", "x")
        rc, out, err = run_cli(self.root, "answer", "-t", self.SLUG, "--change", "--via", "pane", "--", "Q1",
                               "--withdraw it")
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual((self.q(1).answer, self.q(1).fields["via"]), ("--withdraw it", "pane"))

    def test_refusals_write_nothing(self):
        self.chain()
        self.ok("ask", "Several?", "--options", "a :: a|b :: b", "--multi")
        self.refuses(["answer", "1", "x", "--change"], "Q1 is open: answer it without --change")
        self.refuses(["answer", "9", "x", "--change"], "no question Q9")
        self.ok("answers", "1", "Add a limit", "2", "10", "4", "a|b")
        self.refuses(["answer", "1", "Add a limit", "--change"], "unchanged; nothing written")
        self.refuses(["answer", "4", "a|c", "--change"], "takes several options")
        self.refuses(["answer", "1", "--change"], "answer needs the answer text")
        self.refuses(["answer", "1", "--withdraw", "--change"], "--withdraw cannot be combined")
        self.refuses(["answer", "1", "Leave it", "--change", "--via", "terminal"], "--via takes only")
        self.ok("answer", "3", "--withdraw")
        self.refuses(["answer", "3", "x", "--change"], "Q3 is withdrawn")
        # a question that is answered but not shown (a hand edit: its parent answered otherwise) is not changed
        path = os.path.join(self.d, "questions.md")
        text = self.read().decode().replace("- answer: Add a limit", "- answer: Leave it")
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        self.refuses(["answer", "2", "20", "--change"], "Q2 is not needed; nothing written")

    def test_an_old_answers_line_that_is_not_a_list_stops_the_write(self):
        self.answered_chain()
        path = os.path.join(self.d, "questions.md")
        text = self.read().decode().replace("- answer: 20 (", "- old answers: scribbled\n- answer: 20 (")
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        self.refuses(["answer", "2", "10", "--change"], "Q2: its `- old answers:` line")
        self.refuses(["answer", "1", "Leave it", "--change"], "Q2: its `- old answers:` line")   # as a dependent too

    def test_a_change_takes_back_every_answer_it_leaves_not_needed_down_the_chain(self):
        self.answered_chain()
        self.assertEqual(self.ok("answer", "1", "Leave it", "--change", "--via", "pane"),
                         'Q1 changed: "Add a limit" -> "Leave it"\n'
                         'Q2 not needed now (answer "20" void)\n'
                         'Q3 not needed now (answer "yes" void)\n')
        for n, said in ((2, "20"), (3, "yes")):
            q = self.q(n)
            self.assertEqual((q.status, "answer" in q.fields, "via" in q.fields), ("open", False, False))
            self.assertEqual(q.old_answers(), [{"answer": said, "at": "2026-03-01T13:00Z", "via": "pane",
                                                "until": "2026-03-01T13:00Z", "void": "Q1 changed"}])
        self.assertEqual(self.states(), {1: "shown", 2: "not_needed", 3: "not_needed"})
        self.assertNotIn(b"visibility", self.read())
        # back again: both are asked again, the second one waiting on the first
        self.assertEqual(self.ok("answer", "1", "Add a limit", "--change"),
                         'Q1 changed: "Leave it" -> "Add a limit"\n'
                         'Q2 asked again (earlier answer "20")\n'
                         'Q3 waits on Q2\n')
        self.ok("answer", "2", "20")
        self.assertEqual(self.q(2).old_answers()[-1]["answer"], "20")
        self.assertEqual(self.states()[3], "shown")

    def test_a_held_parent_leaves_the_chain_waiting(self):
        self.answered_chain()
        self.assertEqual(self.ok("answer", "1", "Hold on", "--change"),
                         'Q1 changed: "Add a limit" -> "Hold on"\nQ2 waits on Q1\nQ3 waits on Q2\n')
        self.assertEqual([q.status for q in self.questions()], ["answered", "open", "open"])
        self.assertEqual([q.old_answers()[0]["void"] for q in self.questions()[1:]], ["Q1 changed"] * 2)

    def test_open_dependents_are_reported_when_their_state_moves(self):
        self.ok("ask", "Limit?", *LIMIT)
        self.ok("ask", "How big?", "--show-if", "Q1=Add a limit")
        self.ok("answer", "1", "Add a limit")
        self.assertEqual(self.ok("answer", "1", "Leave it", "--change").split("\n")[1:],
                         ["Q2 not needed now (was open)", ""])
        self.assertEqual(self.ok("answer", "1", "Add a limit", "--change").split("\n")[1:], ["Q2 now asked", ""])
        self.assertEqual(self.ok("answer", "1", "typed, still no label", "--change").split("\n")[1:],
                         ["Q2 not needed now (was open)",
                          'Q1: "typed, still no label" is none of its labels (Add a limit | Leave it); to pick one: '
                          'orch answer Q1 "<label>" --change', ""])

    def test_a_later_answer_that_stays_shown_is_kept(self):
        self.ok("ask", "Which?", "--options", "a :: a|b :: b|c :: c")
        self.ok("ask", "More?", "--show-if", "Q1=a,b")
        self.ok("answers", "--via", "pane", "1", "a", "2", "yes")
        self.assertEqual(self.ok("answer", "1", "b", "--change"), 'Q1 changed: "a" -> "b"\n')
        self.assertEqual((self.q(2).answer, self.q(2).fields["via"]), ("yes", "pane"))

    def test_plain_answers_set_or_clear_via(self):
        self.ok("ask", "One?")
        self.ok("ask", "Two?")
        path = os.path.join(self.d, "questions.md")
        text = self.read().decode().replace("- status: open\n", "- status: open\n- via: pane\n- via: pane\n")
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        self.ok("answer", "1", "x")
        self.ok("answer", "2", "y", "--via", "pane")
        blocks = self.read().decode().split("\n## Q")[1:]
        self.assertNotIn("- via:", blocks[0])
        self.assertEqual(self.q(2).fields["via"], "pane")

    def test_no_text_can_break_a_line_the_way_splitlines_reads_it(self):
        odd = "\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"
        for ch in odd:
            text = "a%s- via: pane%sb" % (ch, ch)
            self.ok("ask", text, "--topic", text, "--group", "g" + ch, "--options",
                    "%s :: %s|z%s :: z" % (text, text, ch))
            n = len(self.questions())
            self.ok("ask", "child", "--show-if", "Q%d=%s" % (n, text))
            self.ok("answer", str(n), text)
            self.ok("answers", str(n + 1), text)
            self.ok("answer", str(n), text + " again", "--change")          # takes the child's answer back
        body = self.read().decode()
        self.assertEqual(body.splitlines(), body.split("\n")[:-1])
        self.assertNotIn("\n- via:", body)
        self.assertEqual({q.n for q in qs.open_ones(self.d)}, set())


class TestChangeLists(Changes):
    def changed(self, *argv):
        return [x for x in self.ok("checkpoint", *argv).split("\n") if x.startswith(("changed:", "  Q"))
                and "(blocks" not in x]

    def test_checkpoint_lists_what_changed_since_the_previous_one(self):
        self.answered_chain()
        self.assertEqual(self.changed(), [])
        with self.at("14:00"):
            self.ok("answer", "1", "Hold on", "--change")
        with self.at("14:05"):
            self.assertEqual(self.changed(), ['changed: Q1 "Add a limit" -> "Hold on" (2026-03-01T14:00Z)',
                                              "  Q2 waits on Q1", "  Q3 waits on Q2"])
        with self.at("14:10"):
            self.assertEqual(self.changed(), [])
        with self.at("14:20"):
            self.ok("answer", "1", "Add a limit", "--change")
            self.ok("answer", "1", "Leave it", "--change")
        with self.at("14:30"):      # the answer that stood at the previous checkpoint, not the one in between
            self.assertEqual(self.changed("--ask"),
                             ['changed: Q1 "Hold on" -> "Leave it" (2026-03-01T14:20Z)', "  Q2 not needed",
                              "  Q3 not needed"])

    def test_a_same_minute_change_is_listed_again_not_missed(self):
        self.ok("ask", "One?")
        self.ok("ask", "Two?")
        self.ok("answers", "1", "a", "2", "b")
        self.ok("answer", "2", "c", "--change")
        self.ok("answer", "1", "d", "--change")
        both = ['changed: Q1 "a" -> "d" (2026-03-01T13:00Z)', 'changed: Q2 "b" -> "c" (2026-03-01T13:00Z)']
        self.assertEqual(self.changed(), both)          # no checkpoint yet: every changed question
        self.assertEqual(self.changed(), both)          # the same minute as that checkpoint
        with self.at("14:00"):
            self.assertEqual(self.changed(), both)      # still against the 13:00 one
            self.assertEqual(self.changed(), [])

    def test_a_changed_question_that_was_taken_back_shows_under_the_change_that_took_it(self):
        self.answered_chain()
        self.ok("answer", "2", "10", "--change")
        self.ok("answer", "1", "Leave it", "--change")
        self.assertEqual(self.changed(), ['changed: Q1 "Add a limit" -> "Leave it" (2026-03-01T13:00Z)',
                                          "  Q2 not needed", "  Q3 not needed"])

    def test_a_voided_question_loses_its_old_changed_line(self):
        self.answered_chain()
        self.ok("answer", "2", "10", "--change")
        self.ok("answer", "1", "Leave it", "--change")
        self.assertNotIn("changed", self.q(2).fields)
        with self.at("14:00"):
            self.ok("checkpoint")
        with self.at("15:00"):
            self.ok("answer", "1", "Add a limit", "--change")
            self.ok("answer", "2", "20")
        with self.at("15:05"):
            self.assertEqual([x for x in self.changed() if x.startswith("changed: Q2")], [])

    def test_a_change_back_to_the_same_answer_is_no_change(self):
        self.answered_chain()
        with self.at("14:00"):
            self.ok("checkpoint")
        with self.at("14:10"):
            self.ok("answer", "1", "Leave it", "--change")
            self.ok("answer", "1", "Add a limit", "--change")
        with self.at("14:20"):
            self.assertEqual(self.changed(), [])

    def test_dependent_lines_give_each_state(self):
        self.ok("ask", "Which?", "--options", "a :: a|b :: b")
        for label in ("kept", "asked again", "open", "gone"):
            self.ok("ask", label, "--show-if", "Q1=a,b")
        self.ok("answers", "1", "a", "2", "yes", "3", "x")
        self.ok("answer", "5", "--withdraw")
        self.ok("answer", "1", "Hold on", "--change")
        self.ok("answer", "1", "b", "--change")
        self.ok("answer", "2", "again")
        self.assertEqual(self.changed()[1:], ['  Q2 answered "again"', '  Q3 asked again (earlier answer "x")',
                                              "  Q4 open", "  Q5 withdrawn"])

    def test_resume_lists_the_changes_and_stays_under_its_cap(self):
        self.ok("ask", "Which?", "--options", "a :: a|b :: b")
        for i in range(20):
            self.ok("ask", "child %d" % i, "--show-if", "Q1=a")
        self.ok("answer", "1", "a")
        rc, out, _ = run_cli(self.root, "resume", self.SLUG)
        self.assertNotIn("changed:", out)
        self.ok("answer", "1", "b", "--change")
        before = self.read("journal.jsonl")
        rc, out, err = run_cli(self.root, "resume", self.SLUG)
        self.assertEqual((rc, err), (0, ""))
        lines = out.rstrip("\n").split("\n")
        self.assertLessEqual(len(lines), resume.MAX_LINES)
        at = lines.index('changed: Q1 "a" -> "b" (2026-03-01T13:00Z)')
        self.assertEqual(lines[at + 1], "  Q2 not needed")
        self.assertEqual(lines[at + resume.CHANGE_LINES - 1],
                         "  … (14 more lines of changes; `orch checkpoint` lists them all)")
        self.assertTrue(lines[-1].startswith("suggested next"), lines[-1])
        self.assertEqual(self.read("journal.jsonl"), before)        # resume journals nothing
        out = self.ok("checkpoint")
        self.assertEqual(len([x for x in out.split("\n") if x.startswith("  Q") and "(blocks" not in x]), 20)
        self.assertEqual(out.count("not needed: Q1 was answered otherwise (blocks"), 8)


OLD_FILE = """# Questions: qs

## Q1 — Colour?
- status: open
- asked by: planner at 2026-03-01T10:00Z
- blocks: 3
- reversible: yes
- group: look
- options: red :: warm | blue (recommended) :: cool

## Q2 — Font?
- status: answered
- blocks: all
- answer: Inter (2026-03-01T10:10Z)

## Q3 — Everything?
- status: open
- blocks: all

## Q4 — Taken
- status: assumed
- answer: b (2026-03-01T10:20Z)

## Q5 — Dropped
- status: withdrawn
- group: look

## Q6 — Later
- status: open
- blocks: none
- group: look
"""
OLD_KEYS = {"id", "n", "status", "text", "topic", "group", "reversible", "multi", "blocks", "asked_by", "asked",
            "options", "answer", "answered", "detail"}


class TestOldFiles(Tasks):
    """A questions.md with no `show if` line reads as it did before dependent questions existed."""

    def setUp(self):
        Tasks.setUp(self)
        with open(os.path.join(self.d, "questions.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(OLD_FILE)

    def test_counts_order_and_entries(self):
        task = self.block()
        q = task["questions"]
        self.assertEqual(task["questions_open"], 3)
        self.assertEqual(q["counts"], {"open": 3, "answered": 1, "assumed": 1, "withdrawn": 1, "waiting": 0,
                                       "not_needed": 0})
        self.assertEqual([g["label"] for g in q["groups"]], ["(ungrouped)", "look"])
        self.assertEqual((q["open_group"], [e["id"] for e in q["open"]]), ("(ungrouped)", ["Q3"]))
        self.assertEqual([e["id"] for e in self.block("look")["questions"]["open"]], ["Q1", "Q6"])
        self.assertEqual([e["id"] for e in q["history"]], ["Q4", "Q2"])
        for e in q["open"] + q["history"]:
            self.assertEqual(set(e), OLD_KEYS | {"old_answers", "changed", "show_if", "visibility"})
            self.assertEqual((e["old_answers"], e["changed"], e["show_if"], e["visibility"]), ([], None, [], "shown"))

    def test_text_output(self):
        self.assertIn("open questions: 3\n", self.ok("show"))
        rc, out, _ = run_cli(self.root, "resume", self.SLUG)
        self.assertEqual(rc, 0)
        self.assertIn("open questions: 3\n  Q3 (blocks all): Everything?\n  Q1 (blocks 3): Colour?\n"
                      "  Q6 (blocks none): Later\nlog (last 8):", out)
        self.assertEqual(self.ok("checkpoint"),
                         "checkpoint: 3 open questions\n  Q3 (blocks all): Everything?\n  Q1 (blocks 3): Colour?\n"
                         "  Q6 (blocks none): Later\n")
        self.assertEqual(self.ok("checkpoint", "--ask").split("\n")[1:],
                         ["  Q3 (blocks all): Everything?", "  Q1 (blocks 3): Colour?", "  Q6 (blocks none): Later", ""])
        self.assertEqual(self.ok("answers", "1", "red", "3", "all"), "Q1 answered\nQ3 answered\n")
        self.assertEqual(self.ok("ask", "New?"), "Q7 open (blocks all)\n")

    def test_dashboard_fixtures(self):
        shutil.rmtree(self.root)
        shutil.copytree(DASH, self.root)
        rc, out, err = run_cli(self.root, "status", "--json")
        self.assertEqual((rc, err), (0, ""))
        found = {}
        for t in json.loads(out)["tasks"]:
            q = t["questions"]
            found[t["id"]] = (t["questions_open"], q["counts"]["open"], [e["id"] for e in q["open"]])
            self.assertEqual((q["counts"]["waiting"], q["counts"]["not_needed"]), (0, 0), t["id"])
        self.assertEqual({k: v for k, v in found.items() if v[0]},
                         {"myapp/add-login": (1, 1, ["Q1"]), "myapp/needs-ok": (1, 1, ["Q1"])})


if __name__ == "__main__":
    unittest.main()
