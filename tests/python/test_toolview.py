"""orch hook view: the PostToolUse hook that shortens a whole-file Read of a big task .md file and long grep output. Runs the real launcher with ORCH_DIR and ORCH_DATA on a temp dir."""
import json
import re
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
BIN = os.path.join(os.path.dirname(os.path.dirname(HERE)), "plugin", "bin")


def plan_text(n=300):
    """A plan.md of n lines: a 3-line preamble, then `## Section k` blocks of 10 lines (line 4 is the first heading)."""
    lines = ["Title line", "", "Preamble text"]
    k = 0
    while len(lines) < n:
        k += 1
        lines.append("## Section %d" % k)
        lines.extend("body %d.%d" % (k, j) for j in range(9))
    return lines[:n]


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="orch-view-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "tasks")
        self.task = os.path.join(self.root, "repo", "slug")
        os.makedirs(os.path.join(self.task, "briefs"))
        self.data = os.path.join(self.tmp, "data")
        os.makedirs(self.data)

    def write(self, path, lines):
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(lines) + "\n")
        return path

    def run_hook(self, text, **env):
        base = {k: v for k, v in os.environ.items() if not k.startswith("ORCH_")}
        base.update(ORCH_DIR=self.root, ORCH_DATA=self.data, **env)
        return subprocess.run([sys.executable, os.path.join(BIN, "orch"), "hook", "view"], input=text,
                              capture_output=True, encoding="utf-8", errors="replace", env=base)

    def read_payload(self, path, lines, **tool_input):
        tool_input["file_path"] = path
        return {"tool_name": "Read", "tool_input": tool_input,
                "tool_response": {"type": "text", "file": {
                    "filePath": path, "content": "\n".join(lines), "numLines": len(lines), "startLine": 1,
                    "totalLines": len(lines)}}}

    def view(self, path, lines, **tool_input):
        res = self.run_hook(json.dumps(self.read_payload(path, lines, **tool_input)))
        self.assertEqual(res.returncode, 0, res.stderr)
        return res.stdout

    def outline_of(self, out):
        self.assertTrue(out, "expected an outline")
        h = json.loads(out)["hookSpecificOutput"]
        self.assertEqual(h["hookEventName"], "PostToolUse")
        return h["updatedToolOutput"]

    def set_setting(self, name, value):
        path = os.path.join(self.data, "settings.json")
        data = {}
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        data[name] = value
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh)


class ReadOutline(Case):
    def test_outline_of_a_300_line_plan(self):
        lines = plan_text()
        path = self.write(os.path.join(self.task, "plan.md"), lines)
        new = self.outline_of(self.view(path, lines))
        self.assertEqual(new["type"], "text")
        f = new["file"]
        self.assertEqual((f["filePath"], f["startLine"], f["totalLines"]), (path, 1, 300))
        rows = f["content"].split("\n")
        self.assertEqual(f["numLines"], len(rows))
        self.assertTrue(rows[0].startswith("[orch view: outline of plan.md, 300 lines;"), rows[0])
        self.assertIn("setting outline_reads", rows[0])
        self.assertIn("Read with offset 1 and limit 300 for the whole file.]", rows[0])
        self.assertEqual(rows[1:4], ["Title line", "", "Preamble text"])
        self.assertEqual(rows[4], "L4-13 ## Section 1")
        self.assertEqual(rows[5], "L14-23 ## Section 2")
        self.assertEqual(rows[-1], "L294-300 ## Section 30")    # the last section ends at the last line
        self.assertEqual(len(rows), 1 + 3 + 30)

    def test_ranges_match_what_read_offset_returns(self):
        lines = plan_text()
        path = self.write(os.path.join(self.task, "plan.md"), lines)
        rows = self.outline_of(self.view(path, lines))["file"]["content"].split("\n")
        for row in rows[4:]:
            span, _, text = row.partition(" ")
            start, end = (int(x) for x in span[1:].split("-"))
            self.assertEqual(lines[start - 1], text)      # Read offset=start begins at the heading line
            self.assertTrue(end == len(lines) or lines[end].startswith("## "))

    def test_nested_ranges(self):
        lines = ["# Top"] + ["x"] * 100 + ["## Sub A"] + ["y"] * 40 + ["### Deep"] + ["z"] * 10 + ["## Sub B"] + ["w"] * 5
        path = self.write(os.path.join(self.task, "notes.md"), lines)
        rows = self.outline_of(self.view(path, lines))["file"]["content"].split("\n")[1:]
        total = len(lines)
        self.assertEqual(rows, ["L1-%d # Top" % total, "L102-153 ## Sub A", "L143-153 ### Deep", "L154-%d ## Sub B" % total])

    def test_other_keys_kept(self):
        lines = plan_text()
        path = self.write(os.path.join(self.task, "plan.md"), lines)
        p = self.read_payload(path, lines)
        p["tool_response"]["extra"] = {"a": 1}
        p["tool_response"]["file"]["other"] = "kept"
        new = self.outline_of(self.run_hook(json.dumps(p)).stdout)
        self.assertEqual(new["extra"], {"a": 1})
        self.assertEqual(new["file"]["other"], "kept")

    def test_no_output_cases(self):
        lines = plan_text()
        path = self.write(os.path.join(self.task, "plan.md"), lines)
        self.assertEqual(self.view(path, lines, offset=1), "")
        self.assertEqual(self.view(path, lines, limit=50), "")
        short = plan_text(100)
        self.assertEqual(self.view(self.write(os.path.join(self.task, "short.md"), short), short), "")
        edge = plan_text(150)
        self.assertEqual(self.view(self.write(os.path.join(self.task, "edge.md"), edge), edge), "")
        outside = self.write(os.path.join(self.tmp, "elsewhere.md"), lines)
        self.assertEqual(self.view(outside, lines), "")
        brief = self.write(os.path.join(self.task, "briefs", "implement-s1.md"), lines)
        self.assertEqual(self.view(brief, lines), "")
        txt = self.write(os.path.join(self.task, "log.txt"), lines)
        self.assertEqual(self.view(txt, lines), "")
        self.assertTrue(self.view(path, lines))      # control: the same payload does produce output

    def test_symlink_out_of_the_tasks_root_is_left_alone(self):
        lines = plan_text()
        real = self.write(os.path.join(self.tmp, "elsewhere.md"), lines)
        link = os.path.join(self.task, "link.md")
        os.symlink(real, link)
        self.assertEqual(self.view(link, lines), "")

    def test_setting_off(self):
        lines = plan_text()
        path = self.write(os.path.join(self.task, "plan.md"), lines)
        self.set_setting("outline_reads", "off")
        self.assertEqual(self.view(path, lines), "")
        self.set_setting("outline_reads", "on")
        self.assertTrue(self.view(path, lines))

    def test_heading_inside_a_fence_is_not_listed(self):
        lines = ["# Real"] + ["a"] * 60 + ["```", "# not a heading", "~~~", "# also not", "```"] + ["b"] * 60 \
            + ["## Second"] + ["c"] * 40
        path = self.write(os.path.join(self.task, "notes.md"), lines)
        content = self.outline_of(self.view(path, lines))["file"]["content"]
        self.assertNotIn("not a heading", content)
        self.assertNotIn("also not", content)
        self.assertIn("## Second", content)

    def test_no_heading_no_outline(self):
        lines = ["text %d" % i for i in range(200)]
        path = self.write(os.path.join(self.task, "flat.md"), lines)
        self.assertEqual(self.view(path, lines), "")

    def test_truncated_or_partial_content_is_left_alone(self):
        lines = plan_text()
        path = self.write(os.path.join(self.task, "plan.md"), lines)
        p = self.read_payload(path, lines)
        p["tool_response"]["file"]["truncatedByTokenCap"] = True
        self.assertEqual(self.run_hook(json.dumps(p)).stdout, "")
        p = self.read_payload(path, lines)
        p["tool_response"]["file"]["totalLines"] = 900
        self.assertEqual(self.run_hook(json.dumps(p)).stdout, "")

    def test_130_headings_keep_first_20_and_last_100(self):
        lines = []
        for k in range(1, 131):
            lines += ["## H%d" % k, "body"]
        path = self.write(os.path.join(self.task, "notes.md"), lines)
        rows = self.outline_of(self.view(path, lines))["file"]["content"].split("\n")[1:]
        self.assertEqual(len(rows), 121)
        self.assertEqual(rows[0], "L1-2 ## H1")
        self.assertEqual(rows[19], "L39-40 ## H20")
        self.assertEqual(rows[20], "… 10 headings (L41-60) not listed")
        self.assertEqual(rows[21], "L61-62 ## H31")
        self.assertEqual(rows[-1], "L259-260 ## H130")

    def test_long_preamble_and_lines_are_cut(self):
        lines = ["p%d " % i + "x" * 300 for i in range(30)] + ["## A"] + ["b"] * 150
        path = self.write(os.path.join(self.task, "notes.md"), lines)
        rows = self.outline_of(self.view(path, lines))["file"]["content"].split("\n")
        pre = rows[1:21]
        self.assertTrue(all(len(r) <= 200 for r in pre))
        self.assertEqual(rows[21], "\u2026 preamble L21-30 not shown")
        self.assertTrue(rows[22].startswith("L31-"), rows[22])


class GrepCompaction(Case):
    def bash(self, cmd, stdout, **resp):
        p = {"tool_name": "Bash", "tool_input": {"command": cmd},
             "tool_response": dict({"stdout": stdout, "stderr": "warn", "interrupted": False, "isImage": False}, **resp)}
        res = self.run_hook(json.dumps(p))
        self.assertEqual(res.returncode, 0, res.stderr)
        return res.stdout

    def compacted(self, cmd, stdout, **resp):
        out = self.bash(cmd, stdout, **resp)
        self.assertTrue(out, "expected a compacted view for %r" % cmd)
        h = json.loads(out)["hookSpecificOutput"]
        self.assertEqual(h["hookEventName"], "PostToolUse")
        new = h["updatedToolOutput"]
        self.assertLess(len(new["stdout"]), len(stdout))
        self.assertEqual(new["stderr"], "warn")
        self.assertEqual(new["interrupted"], False)
        return new["stdout"]

    def files(self, n_files=80, per=5, width=60):
        return "".join("src/f%02d.py:%d:%s\n" % (f, i + 1, "x" * width) for f in range(n_files) for i in range(per))

    def test_rg_over_80_files_is_grouped(self):
        out = self.files()
        self.assertGreater(len(out), 6000)
        text = self.compacted("rg -n foo", out)
        rows = text.split("\n")
        self.assertTrue(rows[0].startswith("[orch view: grep output compacted by the orch plugin; 400 lines in 80 files ("), rows[0])
        self.assertIn("ORCH_RAW=1", rows[0])
        self.assertIn("setting compact_grep", rows[0])
        self.assertEqual(rows[1], "src/f00.py (5 lines)")
        self.assertEqual(rows[2], "  1:" + "x" * 60)
        # 150 shown lines, 5 per file: 30 files shown, 50 omitted
        self.assertIn("\u2192 150 shown;", rows[0])
        self.assertEqual(rows.count("src/f29.py (5 lines)"), 1)
        self.assertNotIn("src/f30.py (5 lines)", rows)
        more = [r for r in rows if r.startswith("\u2026 50 more files not shown: ")]
        self.assertEqual(len(more), 1)
        self.assertTrue(more[0].startswith("\u2026 50 more files not shown: src/f30.py (5), src/f31.py (5)"))
        self.assertEqual(more[0].count("("), 40)
        self.assertIn("\u2026 and 10 more files", rows)

    def test_at_most_10_lines_per_file(self):
        out = "".join("a.py:%d:%s\n" % (i, "y" * 50) for i in range(1, 201)) + "b.py:1:" + "z" * 50 + "\n"
        rows = self.compacted("rg -n y", out).split("\n")
        self.assertEqual(rows[1], "a.py (200 lines)")
        self.assertEqual(rows[2:12], ["  %d:%s" % (i, "y" * 50) for i in range(1, 11)])
        self.assertEqual(rows[12], "b.py (1 lines)")

    def test_context_lines_and_separators(self):
        out = ""
        for f in range(60):
            out += "plugin/bin/orchlib/f%d.py-%d-ctx %s\nplugin/bin/orchlib/f%d.py:%d:hit %s\n--\n" % (f, 4, "c" * 100, f, 5, "h" * 100)
        self.assertGreater(len(out), 6000)
        rows = self.compacted("grep -rn -C 2 hit d", out).split("\n")
        self.assertIn("120 lines in 60 files", rows[0])    # separators are not counted
        self.assertEqual(rows[1], "plugin/bin/orchlib/f0.py (2 lines)")
        self.assertEqual(rows[2], "  4-ctx " + "c" * 100)
        self.assertEqual(rows[3], "  5:hit " + "h" * 100)
        self.assertNotIn("--", rows)

    def test_hyphenated_path_context_uses_the_path_just_seen(self):
        out = "".join("my-file-2-x.py:%d:%s\nmy-file-2-x.py-%d-%s\n" % (i, "a" * 100, i + 1, "b" * 100) for i in range(1, 60, 2))
        self.assertGreater(len(out), 6000)
        rows = self.compacted("rg -n -A1 a", out).split("\n")
        self.assertEqual(rows[1], "my-file-2-x.py (60 lines)")

    def test_single_file_grep_is_cut_and_capped(self):
        out = "".join("%d:%s\n" % (i, "w" * 80) for i in range(1, 301))
        rows = self.compacted("grep -n w f", out).split("\n")
        self.assertTrue(rows[0].startswith("[orch view: grep output compacted by the orch plugin; 300 lines ("), rows[0])
        self.assertEqual(len(rows), 1 + 150 + 1 + 1)       # header, 150 lines, "more lines", trailing newline
        self.assertEqual(rows[1], "1:" + "w" * 80)
        self.assertEqual(rows[151], "\u2026 150 more lines not shown")

    def test_unparsable_lines_ungroup(self):
        good = "".join("a/f%d.py:%d:%s\n" % (i % 7, i, "g" * 300) for i in range(60))      # 60 of 100 lines parse
        bad = "".join("no path here %d %s\n" % (i, "u" * 300) for i in range(40))
        out = good + bad
        self.assertGreater(len(out), 6000)
        rows = self.compacted("rg -n x", out).split("\n")
        self.assertTrue(rows[0].startswith("[orch view: grep output compacted by the orch plugin; 100 lines (%d characters)" % len(out)), rows[0])
        cut = lambda line: line[:200] + "\u2026[+%d chars]" % (len(line) - 200)
        self.assertEqual(rows[1], cut("a/f0.py:0:" + "g" * 300))      # in order, not grouped, each line cut
        self.assertEqual(rows[2], cut("a/f1.py:1:" + "g" * 300))
        self.assertEqual(rows[61], cut("no path here 0 " + "u" * 300))
        self.assertEqual(len(rows), 1 + 100 + 1)               # all 100 lines fit under the cap; trailing newline

    def test_a_few_unparsable_lines_stay_in_their_file(self):
        out = "".join("plugin/bin/orchlib/f%d.py:%d:%s\n" % (i % 30, i, "g" * 60) for i in range(95)) + "".join("odd line %d\n" % i for i in range(5))
        self.assertGreater(len(out), 6000)
        rows = self.compacted("rg -n x", out).split("\n")
        self.assertIn("100 lines in 30 files", rows[0])
        self.assertEqual(rows[1], "plugin/bin/orchlib/f0.py (4 lines)")      # 4 matches of f0 (i = 0, 30, 60, 90); the odd lines join f29, the last file

    def test_a_5000_character_line_is_cut_with_the_count(self):
        out = "big.txt:1:" + "q" * 5000 + "\n" + self.files(10, 10, 40)
        rows = self.compacted("rg -n q", out).split("\n")
        self.assertEqual(rows[1], "big.txt (1 lines)")
        self.assertEqual(rows[2], "  1:" + "q" * 200 + "\u2026[+4800 chars]")

    def test_last_pipeline_stage_decides(self):
        out = self.files()
        self.assertEqual(self.bash("grep -rn x . | wc -l", out), "")
        self.assertEqual(self.bash("rg -n foo | head -5", out), "")
        self.assertEqual(self.bash('echo "grep" ; ls', out), "")
        self.assertEqual(self.bash("rg foo; echo done", out), "")
        self.assertEqual(self.bash("rg foo || echo none", out), "")
        self.compacted("cd d && rg foo", out)
        self.compacted("ls | rg foo", out)
        self.compacted("FOO=1 command grep -rn foo .", out)
        self.compacted("rg foo 2>/dev/null", out)
        self.compacted("rg foo 2>&1", out)
        self.compacted("git -C repo grep -n foo", out)
        self.compacted("git -c core.quotepath=off -C repo grep -n foo", out)
        self.compacted("egrep -rn foo .", out)
        self.compacted("fgrep -rn foo .", out)

    def test_commands_that_are_not_a_plain_match_list(self):
        out = self.files()
        for cmd in ("grep -c x *", "grep --count x *", "rg --count-matches x", "rg -l x", "rg -rl x", "grep -rL x .",
                    "rg --files-with-matches x", "rg --files", "rg --json x", "grep -q x f", "rg --quiet x",
                    "rg --files-without-match x", "rg --heading x", "grep -rn x . > out.txt", "rg foo >> out.txt",
                    "rg foo > out.txt", "rg foo >/dev/null", "rg foo 1>out.txt", "rg foo &>out.txt", "rg foo>out.txt",
                    "rg foo &", "rg foo $(pwd)", "rg `pwd` x", "(rg foo)", "rg foo <<EOF\nx\nEOF", "ORCH_RAW=1 rg foo",
                    "rg foo; ORCH_RAW=1 true", "cat f", "ls -la", "python3 -c 'print(1)'"):
            self.assertEqual(self.bash(cmd, out), "", cmd)
        self.assertEqual(self.bash("rg 'foo", out), "")      # unbalanced quote
        self.assertEqual(self.bash("rg foo", out, isImage=True), "")
        self.assertTrue(self.bash("rg foo", out))            # control

    def test_flag_after_double_dash_is_a_path(self):
        self.compacted("rg -n foo -- -l", self.files())

    def test_size_threshold(self):
        line = "a.py:1:" + "x" * 52 + "\n"      # 60 characters
        self.assertEqual(len(line * 100), 6000)
        self.assertEqual(self.bash("rg foo", line * 100), "")      # at the limit: left alone
        self.assertTrue(self.bash("rg foo", line * 100 + "a.py:2:x\n"))

    def test_a_result_that_is_not_shorter_is_dropped(self):
        # 31 lines of exactly 200 characters, one per file: nothing is cut, and the view adds a header and file rows
        out = "".join("f%02d.py:1:" % i + "x" * 189 + "\n" for i in range(31))
        self.assertGreater(len(out), 6000)
        self.assertEqual(self.bash("rg foo", out), "")

    def test_setting_off(self):
        out = self.files()
        self.assertTrue(self.bash("rg foo", out))
        self.set_setting("compact_grep", "off")
        self.assertEqual(self.bash("rg foo", out), "")
        self.set_setting("outline_reads", "off")
        self.set_setting("compact_grep", "on")
        self.assertTrue(self.bash("rg foo", out))      # the two settings are independent

    def test_other_tool_keys_unchanged(self):
        out = self.files()
        p = {"tool_name": "Bash", "tool_input": {"command": "rg foo"},
             "tool_response": {"stdout": out, "stderr": "e", "interrupted": False, "isImage": False, "backgroundTaskId": "t1"}}
        new = json.loads(self.run_hook(json.dumps(p)).stdout)["hookSpecificOutput"]["updatedToolOutput"]
        self.assertEqual({k: v for k, v in new.items() if k != "stdout"},
                         {k: v for k, v in p["tool_response"].items() if k != "stdout"})

    # fix round 1

    def test_git_grep_with_a_revision_groups_by_revision_and_path(self):
        out = "".join("HEAD:plugin/bin/orchlib/f%d.py:%d:def run_%d(): return 'x'\n" % (f, i, i) for f in range(47) for i in range(1, 4))
        self.assertGreater(len(out), 6000)
        for cmd in ("git -C /x grep -n 'def ' HEAD -- plugin/bin/orchlib", "git grep -n x HEAD", "git grep -n x HEAD -- a b"):
            rows = self.compacted(cmd, out).split("\n")
            self.assertIn("141 lines in 47 files", rows[0], cmd)
            self.assertEqual(rows[1], "HEAD:plugin/bin/orchlib/f0.py (3 lines)")
            self.assertEqual(rows[2], "  1:def run_1(): return 'x'")
        out2 = "".join("%s:plugin/bin/orchlib/f%d.py:%d:def run_%d(): return 'x'\n" % (("main~2", "HEAD")[f % 2], f, i, i)
                       for f in range(47) for i in range(1, 4))
        self.assertIn("141 lines in 47 files", self.compacted("git grep -n x main~2 HEAD", out2).split("\n")[0])
        self.assertEqual(self.bash("git grep -n x $REV", out), "")      # a revision in a variable: prefix unknown

    def test_plain_grep_text_with_a_word_colon_number_is_not_a_revision(self):
        out = "".join("plugin/bin/orchlib/f%d.py:key:12:%s\n" % (f, "x" * 60) for f in range(30) for _ in range(4))
        rows = self.compacted("rg key", out).split("\n")
        self.assertIn("120 lines in 30 files", rows[0])
        self.assertEqual(rows[1], "plugin/bin/orchlib/f0.py (4 lines)")
        self.assertEqual(rows[2], "  key:12:" + "x" * 60)

    def test_a_file_named_with_a_date_is_a_file(self):
        out = ""
        for name, n in (("src/a.py", 30), ("2026-11-02-lesson.md", 5), ("src/b.py", 30), ("src/c.py", 30)):
            out += "".join("%s:%d:%s\n" % (name, i + 1, "y" * 60) for i in range(n))
        rows = self.compacted("rg -n y", out).split("\n")
        self.assertIn("95 lines in 4 files", rows[0])
        self.assertIn("2026-11-02-lesson.md (5 lines)", rows)
        self.assertIn("src/a.py (30 lines)", rows)
        first = "".join("%s:%d:%s\n" % ("2026-11-02-lesson.md", i + 1, "y" * 60) for i in range(5)) + self.files(60, 3, 60)
        rows = self.compacted("rg -n y", first).split("\n")
        self.assertEqual(rows[1], "2026-11-02-lesson.md (5 lines)")
        self.assertNotIn("(no path) (5 lines)", rows)
        ctx = "2026-11-02-lesson.md:3:hit " + "y" * 80 + "\n2026-11-02-lesson.md-4-ctx " + "y" * 80 + "\n"
        rows = self.compacted("rg -n -A1 y", ctx * 30).split("\n")
        self.assertEqual(rows[1], "2026-11-02-lesson.md (60 lines)")

    def test_single_file_output_stays_ungrouped_even_with_text_that_looks_like_a_path(self):
        out = "".join("%d:%s\n" % (i, "w" * 80) for i in range(1, 200)) + "".join("%d:foo:12:%s\n" % (i, "w" * 80) for i in range(200, 210))
        rows = self.compacted("grep -n w f", out).split("\n")
        self.assertTrue(rows[0].startswith("[orch view: grep output compacted by the orch plugin; 209 lines ("), rows[0])
        self.assertEqual(rows[1], "1:" + "w" * 80)

    def assert_ungrouped(self, cmd, out, first):
        rows = self.compacted(cmd, out).split("\n")
        self.assertRegex(rows[0], r"^\[orch view: grep output compacted by the orch plugin; \d+ lines \(", rows[0])
        self.assertNotIn(" files ", rows[0])
        self.assertEqual(rows[1], first)

    def test_single_file_time_led_lines_stay_ungrouped(self):
        out = "".join("%d:10:01:%02d ERROR %s\n" % (3 * i, i % 60, "w" * 60) for i in range(1, 600))
        self.assert_ungrouped("grep -n ERROR app.log", out, "3:10:01:01 ERROR " + "w" * 60)

    def test_single_file_iso_dated_context_lines_stay_ungrouped(self):
        hunks = []
        for h in range(40):
            base = 20 * h + 1
            hunks.append("".join("%d-2026-12-01T10:%02d:00Z note %s\n" % (base + k, k, "w" * 60) for k in range(5))
                         + "%d:2026-12-01T10:05:00Z x hit\n" % (base + 5)
                         + "".join("%d-2026-12-01T10:%02d:00Z note %s\n" % (base + 6 + k, k, "w" * 60) for k in range(5)))
        out = "--\n".join(hunks)
        self.assert_ungrouped("grep -n -C5 x log", out, "1-2026-12-01T10:00:00Z note " + "w" * 60)

    def test_git_grep_of_one_path_with_time_led_text_keeps_the_path(self):
        out = "".join("README.md:%d:10:30 %s\n" % (i, "w" * 80) for i in range(1, 120))
        rows = self.compacted("git grep -n foo README.md", out).split("\n")
        self.assertEqual(rows[1], "README.md (119 lines)")

    def test_output_that_is_not_a_match_list_is_left_alone(self):
        out = self.files()
        for cmd in ("git grep --name-only -e e", "git grep -O -e e", "git grep --open-files-in-pager -e e", "git grep -z -e e",
                    "rg --help", "grep --help", "rg --type-list", "rg --version", "rg -h", "rg -0 foo", "grep -Z foo f",
                    "grep -rZ foo .", "grep -z foo f", "egrep -Z foo f", "git grep -nO foo"):
            self.assertEqual(self.bash(cmd, out), "", cmd)
        # the same letters mean something else for the other tools
        self.compacted("git grep -n -h foo", out)
        self.compacted("grep -rnh foo .", out)
        self.compacted("rg -z foo", out)
        self.compacted("rg -A0 -n foo", out)

    # fix round 2

    def context_output(self, names, width=60):
        """grep -rn -C2 style output: two before-context lines, the match line, one after-context line, `--`."""
        return "".join("{0}-6-before {1}\n{0}-7-before {1}\n{0}:8:hit {1}\n{0}-9-after {1}\n--\n".format(n, "c" * width)
                       for n in names)

    def test_context_lines_of_names_with_dash_digits_group_by_file(self):
        for names in (["./2026-11-%02d-x.md" % i for i in range(1, 31)], ["notes/2026-11-%02d-x.md" % i for i in range(1, 31)],
                      ["2026-11-%02d-x.md" % i for i in range(1, 31)], ["src/v2-%d-migrate.py" % i for i in range(1, 31)]):
            out = self.context_output(names)
            self.assertGreater(len(out), 6000)
            rows = self.compacted("grep -rn -C2 hit .", out).split("\n")
            self.assertIn("120 lines in 30 files", rows[0], names[0])
            self.assertEqual(rows[1:6], ["%s (4 lines)" % names[0], "  6-before " + "c" * 60, "  7-before " + "c" * 60,
                                         "  8:hit " + "c" * 60, "  9-after " + "c" * 60])
            self.assertEqual(rows[6], "%s (4 lines)" % names[1])

    def test_context_text_holding_a_colon_number_stays_in_its_file(self):
        out = "".join("notes/2026-11-%02d-x.md-7-key:5:val %s\nnotes/2026-11-%02d-x.md:8:hit %s\n--\n" % (i, "c" * 60, i, "h" * 60)
                      for i in range(1, 41))
        rows = self.compacted("grep -rn -B1 hit .", out).split("\n")
        self.assertIn("80 lines in 40 files", rows[0])
        self.assertEqual(rows[1:4], ["notes/2026-11-01-x.md (2 lines)", "  7-key:5:val " + "c" * 60, "  8:hit " + "h" * 60])

    def test_git_grep_context_with_a_revision_takes_the_longest_known_path(self):
        # `HEAD:<path>-6-...` also reads as the file `HEAD` with text `<path>-6-...`; the longer known path wins
        out = self.context_output(["HEAD:plugin/v2-%d-f.py" % i for i in range(30)])
        rows = self.compacted("git grep -n -C2 hit HEAD", out).split("\n")
        self.assertIn("120 lines in 30 files", rows[0])
        self.assertEqual(rows[1:3], ["HEAD:plugin/v2-0-f.py (4 lines)", "  6-before " + "c" * 60])

    def test_rg_without_line_numbers_over_dated_names_groups_by_file(self):
        out = "".join("notes/2026-11-%02d-x.md:some text %s\n" % (i, "t" * 60) for i in range(1, 31) for _ in range(4))
        rows = self.compacted("rg foo notes", out).split("\n")
        self.assertIn("120 lines in 30 files", rows[0])
        self.assertEqual(rows[1:3], ["notes/2026-11-01-x.md (4 lines)", "  some text " + "t" * 60])

    def test_context_of_a_file_past_the_shown_cap_keeps_its_name(self):
        names = ["./2026-11-%02d-x%d.md" % (i % 28 + 1, i) for i in range(60)]
        # the output ends inside a file's before-context: no match line names that file, so its lines are not split
        # at a guessed `-NUM-` (`./2026`); they join the file before them
        cut = "./2026-12-01-y.md-6-before %s\n./2026-12-01-y.md-7-before %s\n" % ("c" * 60, "c" * 60)
        rows = self.compacted("grep -rn -C2 hit .", self.context_output(names) + cut).split("\n")
        self.assertIn("242 lines in 60 files", rows[0])
        more = [r for r in rows if r.startswith("… ")][0]
        self.assertIn("%s (6)" % names[-1], more)
        self.assertNotIn("./2026 ", "\n".join(rows))

    def test_rg_null_separator_and_headings_in_a_short_cluster_are_left_alone(self):
        out = self.files()
        for cmd in ("rg -n0 foo", "rg -in0 foo", "rg -0n foo", "rg -p foo", "rg -np foo", "rg --pretty foo"):
            self.assertEqual(self.bash(cmd, out), "", cmd)
        for cmd in ("rg -nA0 foo", "rg -m10 foo", "rg -C0 foo", "rg -tpy foo", "rg -e0 foo"):     # 0 and p as values
            self.compacted(cmd, out)

    # fix round 2 (F8): a file `x-N-…` beside a file `x`

    def test_a_file_named_as_another_plus_dash_number_keeps_its_name(self):
        a = "".join("a:%d:%s\n" % (i, "x" * 72) for i in range(1, 40))
        b = "".join("a-1-b.py:%d:%s\n" % (i, "y" * 72) for i in range(1, 40))
        for out in (a + b, b + a):
            for cmd in ("rg -n x", "grep -rn -C1 x ."):      # with context its lines could be context lines of `a`
                rows = self.compacted(cmd, out).split("\n")
                self.assertIn("78 lines in 2 files", rows[0], cmd)
                i = rows.index("a-1-b.py (39 lines)")
                self.assertEqual(rows[i + 1], "  1:" + "y" * 72)
                self.assertIn("a (39 lines)", rows)

    def test_a_file_named_as_another_plus_dash_number_with_context_lines(self):
        def groups(name, starts, width=60):
            return "".join("{0}-{1}-ctx {2}\n{0}:{3}:hit {2}\n".format(name, s, "c" * width, s + 1) for s in starts)
        notes = groups("notes", (4, 8, 12))
        draft = "notes-2-draft.md:1:hit %s\n" % ("d" * 60)       # a one-line file: no context lines of its own
        filler = "".join(groups("src/f%02d.py" % f, range(1, 30, 4)) for f in range(8))
        for out in (notes + draft + filler, draft + notes + filler):      # ugrep: no `--` between files
            rows = self.compacted("grep -rn -C1 hit .", out).split("\n")
            self.assertIn("135 lines in 10 files", rows[0])
            self.assertIn("notes (6 lines)", rows)
            self.assertIn("notes-2-draft.md (1 lines)", rows)

    def test_one_line_files_named_as_a_file_plus_rising_dash_numbers(self):
        out = "db/schema:3:CREATE %s\n" % ("s" * 60) + "".join(
            "db/schema-%d-%s.sql:1:CREATE %s\n" % (k, t, "s" * 60) for k, t in ((1, "users"), (2, "orders"), (3, "x")))
        out += "".join("src/f%02d.py:%d:CREATE %s\n" % (f, i, "s" * 60) for f in range(6) for i in range(1, 16))
        rows = self.compacted("grep -rn -C1 CREATE .", out).split("\n")
        self.assertIn("94 lines in 10 files", rows[0])
        for name in ("db/schema", "db/schema-1-users.sql", "db/schema-2-orders.sql", "db/schema-3-x.sql"):
            self.assertIn("%s (1 lines)" % name, rows)
        # grep counts lines from 1 with no leading zero: `v-0-…` and `v-07-…` are never line 0 or 7 of `v`
        for name, after in (("v-0-a.py", "v:1:"), ("v-07-a.py", "v:8:")):
            out = "%s:5:CREATE %s\n%sCREATE %s\n" % (name, "s" * 60, after, "s" * 60) + "".join(
                "src/f%02d.py:%d:CREATE %s\n" % (f, i, "s" * 60) for f in range(6) for i in range(1, 16))
            self.assertIn("%s (1 lines)" % name, self.compacted("grep -rn -C1 CREATE .", out).split("\n"))

    def test_one_false_path_from_context_text(self):
        out = self.context_output(["src/f%02d.py" % f for f in range(30)])
        out = out.replace("src/f05.py-7-before ", "src/f05.py-7-key:5:val ")
        rows = self.compacted("grep -rn -C2 hit .", out).split("\n")
        self.assertIn("120 lines in 30 files", rows[0])
        i = rows.index("src/f05.py (4 lines)")
        self.assertEqual(rows[i + 2], "  7-key:5:val " + "c" * 60)
        self.assertNotIn("src/f05.py-7-key", "\n".join(rows))

    def test_key_value_context_lines_with_no_separator_between_files(self):
        out = "".join("cfg/s{0:02d}.yml-1-name: svc-{0} {1}\ncfg/s{0:02d}.yml-2-image: img {1}\ncfg/s{0:02d}.yml:3:port: 80 {1}\n"
                      "cfg/s{0:02d}.yml-4-env: prod {1}\ncfg/s{0:02d}.yml-5-replicas: 2 {1}\n".format(f, "v" * 12)
                      for f in range(40))
        rows = self.compacted("grep -rn -C2 port .", out).split("\n")
        self.assertIn("200 lines in 40 files", rows[0])
        self.assertEqual(rows[1:7], ["cfg/s00.yml (5 lines)", "  1-name: svc-0 " + "v" * 12, "  2-image: img " + "v" * 12,
                                     "  3:port: 80 " + "v" * 12, "  4-env: prod " + "v" * 12, "  5-replicas: 2 " + "v" * 12])

    def test_unnumbered_context_lines_led_by_a_date(self):
        # rg off a terminal prints no line numbers: `path-2026-12-01T10:...` is a context line of `path`, not a file
        out = "".join("logs/a{0:02d}.log-2026-12-01T10:00:02Z load {1}\nlogs/a{0:02d}.log:2026-12-01T10:00:03Z ERROR boom {1}\n"
                      "logs/a{0:02d}.log-2026-12-01T10:00:04Z retry {1}\n--\n".format(f, "e" * 30) for f in range(40))
        for cmd in ("rg -C1 ERROR logs", "rg --context=1 ERROR logs", "rg --after 1 -B1 ERROR logs", "rg --passthru ERROR logs",
                    "grep -r -1 ERROR logs", "grep -ry ERROR logs", "git grep -W ERROR"):
            rows = self.compacted(cmd, out).split("\n")
            self.assertIn("120 lines in 40 files", rows[0], cmd)
            self.assertEqual(rows[1:3], ["logs/a00.log (3 lines)", "  2026-12-01T10:00:02Z load " + "e" * 30], cmd)

    def test_unnumbered_files_named_as_another_plus_dash_number(self):
        v2 = "".join("logs/v2:hit %s\n" % ("x" * 80) for _ in range(40))
        sib = "".join("logs/v2-1-x.py:hit %s\n" % ("y" * 80) for _ in range(40))
        for out in (v2 + sib, sib + v2):
            rows = self.compacted("rg hit logs", out).split("\n")      # no context asked: no line is a context line
            self.assertIn("80 lines in 2 files", rows[0])
            self.assertIn("logs/v2-1-x.py (40 lines)", rows)

    def test_a_cut_output_ending_inside_a_context_group(self):
        head = self.context_output(["src/f%02d.py" % f for f in range(30)], 300)
        head += "cfg/z.yml-1-name: a %s\ncfg/z.yml:2:port: 1 %s\n--\n" % ("z" * 40, "z" * 40)
        # Claude Code keeps the start of a long output; the cut line may end anywhere
        for tail in ("cfg/z.yml-20-name: b %s\ncfg/z.yml-21-ima" % ("z" * 40),
                     "cfg/z.yml-20-name: b %s\ncfg/z.y" % ("z" * 40),
                     "cfg/z.yml-20-name: b"):
            out = head + tail
            text = self.compacted("grep -rn -C2 port .", out, persistedOutputSize=len(out) + 9000)
            self.assertIn(" in 31 files", text.split("\n")[0], tail)
            self.assertNotIn("cfg/z.yml-20-name", text, tail)

    def test_a_cut_output_ending_at_the_first_match_of_a_file_named_as_another(self):
        out = self.context_output(["notes"] + ["src/f%02d.py" % f for f in range(30)], 300)
        out += "notes-2-draft.md-4-key: v %s\nnotes-2-draft.md-5-x %s\nnotes-2-draft.md:6:hi" % ("k" * 40, "k" * 40)
        rows = self.compacted("grep -rn -C2 hit .", out, persistedOutputSize=len(out) + 9000).split("\n")
        self.assertIn("126 lines in 32 files", rows[0])        # the cut line `…:6:hi` is not a whole line: not counted
        i = rows.index("notes-2-draft.md (2+ lines)")
        self.assertEqual(rows[i + 1:], ["  4-key: v " + "k" * 40, "  5-x " + "k" * 40, ""])
        self.assertIn("notes (4 lines)", rows)

    def test_a_cut_line_that_ends_before_its_number(self):
        # `c:` is the only line of `c`, cut before its line number: it does not make the output unnumbered (and, cut,
        # it is neither counted nor shown)
        out = self.context_output(["src/f%02d.py" % f for f in range(30)] + ["c-1-x.py"], 300) + "c:"
        rows = self.compacted("grep -rn -C2 hit .", out, persistedOutputSize=len(out) + 9000).split("\n")
        self.assertIn("124 lines in 31 files", rows[0])
        self.assertIn("c-1-x.py (4+ lines)", rows)
        self.assertFalse([r for r in rows if r.startswith("c (")], rows[-8:])

    # fix round 2 (F9): Claude Code passes a hook only the first 30,000 bytes of a longer stdout

    SAVED = "/home/u/.claude/projects/p/s/tool-results/b1.txt"

    def cut_payload(self, full, keep=30000, **extra):
        resp = {"stdout": full[:keep], "stderr": "", "interrupted": False, "isImage": False, "noOutputExpected": False,
                "persistedOutputPath": self.SAVED, "persistedOutputSize": len(full.encode("utf-8"))}
        resp.update(extra)
        return resp

    def view_of(self, cmd, resp):
        res = self.run_hook(json.dumps({"tool_name": "Bash", "tool_input": {"command": cmd}, "tool_response": resp}))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(res.stdout, "expected a view for %r" % cmd)
        return json.loads(res.stdout)["hookSpecificOutput"]["updatedToolOutput"]

    def test_a_cut_output_says_its_counts_cover_the_start(self):
        full = "".join("src/f%02d.py:%d:%s\n" % (f, i, "x" * 60) for f in range(70) for i in range(1, 13))
        resp = self.cut_payload(full)
        kept = resp["stdout"]
        self.assertFalse(kept.endswith("\n"))
        complete = kept.split("\n")[:-1]                 # the last line is cut short
        new = self.view_of("rg -n x", resp)
        self.assertEqual((new["persistedOutputPath"], new["persistedOutputSize"]), (self.SAVED, len(full)))
        rows = new["stdout"].split("\n")
        files = sorted(set(line.split(":")[0] for line in complete))
        self.assertTrue(rows[0].startswith(
            "[orch view: grep output compacted by the orch plugin; Claude Code passed it only the first 29.3KB of %.1fKB, so "
            "these counts cover that part: %d lines in %d files; the preview below may hold only the first rows "
            "(at most 10 per file, 150 in all), and a count marked + may go on past the cut;"
            % (len(full) / 1024.0, len(complete), len(files))), rows[0])
        self.assertIn("whole output: the file saved above (Read it with offset/limit); better, narrow the command first", rows[0])
        self.assertNotIn("ORCH_RAW", rows[0])
        self.assertNotIn("shown", rows[0])
        self.assertNotIn(self.SAVED, new["stdout"])      # Claude Code's own notice names the file, once
        open_file = complete[-1].split(":")[0]
        n = sum(1 for line in complete if line.startswith(open_file + ":"))
        omitted = [r for r in rows if r.startswith("… ") and "more files not shown" in r]
        self.assertTrue(omitted[0].endswith(", %s (%d+)" % (open_file, n)), omitted)     # the cut line is not counted
        self.assertNotIn("  " + kept.split("\n")[-1], rows)          # the cut line is not shown as a line
        self.assertEqual(sum(r.count("+") for r in rows[2:]), 1)
        # one file list right after the header: every file with its count, `+` on the open one
        counts = dict((f, sum(1 for line in complete if line.startswith(f + ":"))) for f in files)
        counts[open_file] = "%d+" % counts[open_file]
        self.assertEqual(rows[1], "files: " + ", ".join("%s (%s)" % (f, counts[f]) for f in files))

    def test_a_cut_line_is_not_read_as_a_whole_match(self):
        full = "".join("src/f%02d.py:%d:%s\n" % (f, i, "y" * 60) for f in range(3) for i in range(1, 200))
        for keep in range(29990, 30001):                 # the cut falls inside the path, the number or the text
            resp = self.cut_payload(full, keep)
            new = self.view_of("rg -n y", resp)["stdout"]
            complete = resp["stdout"].split("\n")[:-1]
            self.assertIn("%d lines in 2 files" % len(complete), new.split("\n")[0], keep)
            self.assertIn("src/f01.py (%d+ lines)" % (len(complete) - 199), new.split("\n"), keep)

    def test_a_cut_at_a_line_end_counts_the_last_line(self):
        full = "".join("src/f%02d.py:%d:%s\n" % (f, i, "z" * 60) for f in range(70) for i in range(1, 13))
        keep = full.rfind("\n", 0, 30000) + 1
        resp = self.cut_payload(full, keep)
        new = self.view_of("rg -n z", resp)["stdout"]
        self.assertIn("so these counts cover that part: %d lines in " % full[:keep].count("\n"), new.split("\n")[0])

    def test_a_cut_ungrouped_output(self):
        full = "".join("%d:%s\n" % (i, "w" * 80) for i in range(1, 700))      # one file: NUM:text, ungrouped
        resp = self.cut_payload(full)
        new = self.view_of("grep -n w f", resp)["stdout"]
        rows = new.split("\n")
        complete = resp["stdout"].split("\n")[:-1]
        self.assertTrue(rows[0].startswith("[orch view: grep output compacted by the orch plugin; Claude Code passed it only "
                                           "the first 29.3KB of %.1fKB, so these counts cover that part: %d lines; the "
                                           "preview below may hold only the first 150 rows;"
                                           % (len(full) / 1024.0, len(complete))), rows[0])
        self.assertIn("the file saved above", rows[0])
        self.assertNotIn("shown", rows[0])
        self.assertFalse(rows[1].startswith("files:"), rows[1])         # nothing is grouped: no file list
        self.assertEqual(rows[-2], "… %d more lines not shown" % (len(complete) - 150))
        self.assertNotIn(self.SAVED, new)

    def test_a_long_file_list_is_cut_at_1000_characters(self):
        full = "".join("src/pkg%03d/module_%03d.py:%d:%s\n" % (f, f, i, "q" * 40) for f in range(400) for i in range(1, 4))
        resp = self.cut_payload(full)
        rows = self.view_of("rg -n q", resp)["stdout"].split("\n")
        complete = resp["stdout"].split("\n")[:-1]
        nfiles = len(set(line.split(":")[0] for line in complete))
        line = rows[1]
        self.assertLessEqual(len(line), 1000)
        self.assertGreater(len(line), 900)
        self.assertTrue(line.startswith("files: src/pkg000/module_000.py (3), src/pkg001/module_001.py (3), "), line)
        m = re.search(r", \u2026 and (\d+) more files$", line)
        self.assertTrue(m, line[-60:])
        listed = line.count(".py (")
        self.assertEqual(listed + int(m.group(1)), nfiles)

    def test_uncut_headers_name_narrowing_before_orch_raw(self):
        full = self.files()
        for cmd, out in (("rg -n foo", full), ("grep -n w f", "".join("%d:%s\n" % (i, "w" * 80) for i in range(1, 700)))):
            head = self.compacted(cmd, out).split("\n")[0]
            self.assertIn("narrow the command first (a path, a tighter pattern)", head)
            self.assertTrue(head.index("narrow the command first") < head.index("ORCH_RAW=1"), head)
            self.assertIn("when every line is needed", head)
            self.assertTrue(head.endswith("with ORCH_RAW=1 in front (setting compact_grep)]"), head)
            self.assertIn("shown", head)

    def test_orch_raw_still_leaves_the_output_alone(self):
        self.assertEqual(self.bash("ORCH_RAW=1 rg -n foo", self.files()), "")

    def test_no_cut_wording_without_a_larger_whole_size(self):
        full = "".join("src/f%02d.py:%d:%s\n" % (f, i, "x" * 60) for f in range(70) for i in range(1, 13))
        for extra in ({"persistedOutputSize": "52680"}, {"persistedOutputSize": None}, {"persistedOutputSize": 30000},
                      {"persistedOutputSize": True}):
            resp = self.cut_payload(full, **extra)
            head = self.view_of("rg -n x", resp)["stdout"].split("\n")[0]
            self.assertIn("characters) → 150 shown;", head, extra)
            self.assertIn("ORCH_RAW=1", head, extra)
            self.assertNotIn("Claude Code passed", head, extra)
        resp = self.cut_payload(full)
        del resp["persistedOutputSize"], resp["persistedOutputPath"]
        self.assertNotIn("Claude Code passed", self.view_of("rg -n x", resp)["stdout"])


class FailOpen(Case):
    def test_malformed_stdin(self):
        for text in ("", "not json", "[]", "null", '{"tool_name": "Read"}', '{"tool_name":"Read","tool_input":3,"tool_response":4}'):
            res = self.run_hook(text)
            self.assertEqual((res.returncode, res.stdout), (0, ""), text)

    def test_other_tool(self):
        res = self.run_hook(json.dumps({"tool_name": "Write", "tool_input": {}, "tool_response": {}}))
        self.assertEqual((res.returncode, res.stdout), (0, ""))


if __name__ == "__main__":
    unittest.main()
