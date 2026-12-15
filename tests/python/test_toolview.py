"""orch hook view: the PostToolUse hook that shortens a whole-file Read of a big task .md file (and, from step 2,
long grep output). Runs the real launcher with ORCH_DIR and ORCH_DATA on a temp dir."""
import json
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
        self.assertTrue(rows[21].startswith("L31-"), rows[21])


class FailOpen(Case):
    def test_malformed_stdin(self):
        for text in ("", "not json", "[]", "null", '{"tool_name": "Read"}', '{"tool_name":"Read","tool_input":3,"tool_response":4}'):
            res = self.run_hook(text)
            self.assertEqual((res.returncode, res.stdout), (0, ""), text)

    def test_bash_stub(self):
        p = {"tool_name": "Bash", "tool_input": {"command": "grep -rn x ."},
             "tool_response": {"stdout": "a:1:x\n" * 5000, "stderr": ""}}
        res = self.run_hook(json.dumps(p))
        self.assertEqual((res.returncode, res.stdout), (0, ""))

    def test_other_tool(self):
        res = self.run_hook(json.dumps({"tool_name": "Write", "tool_input": {}, "tool_response": {}}))
        self.assertEqual((res.returncode, res.stdout), (0, ""))


if __name__ == "__main__":
    unittest.main()
