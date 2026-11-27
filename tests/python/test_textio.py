"""Text I/O: UTF-8 and "\\n" for every file, stream and subprocess text orch touches; a CRLF file written by another
tool still parses. The subprocess tests run bin/orch the way a Windows host runs it: no PYTHONUTF8, and a locale
whose text encoding is not UTF-8 (ASCII here; cp1252 there). PYTHONUTF8 must not be what makes them pass."""
import ast
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

import shexec

HERE = os.path.dirname(os.path.abspath(__file__))
BIN = os.path.join(os.path.dirname(os.path.dirname(HERE)), "plugin", "bin")
sys.path.insert(0, BIN)

from orchlib import findings, plan, status  # noqa: E402

ORCH = os.path.join(BIN, "orch")
DASH = "—"
ARROW = "→"


def narrow_env(**extra):
    """An environment whose default text encoding is not UTF-8, without PYTHONUTF8."""
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONUTF8", "PYTHONIOENCODING", "ORCH_DIR", "ORCH_DATA")}
    env.update(LC_ALL="C", LANG="C", PYTHONCOERCECLOCALE="0", PYTHONUTF8="0")
    env.update(extra)
    return env


class WrittenFiles(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="orch-textio-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, "home")
        self.root = os.path.join(self.tmp, "tasks")
        os.makedirs(self.home)
        self.env = narrow_env(HOME=self.home, USERPROFILE=self.home, ORCH_DIR=self.root, ORCH_NO_INDEX="1",
                              ORCH_NOW="2026-03-01T10:00Z", CLAUDE_CODE_SESSION_ID="")

    def orch(self, *argv, stdin=None):
        return subprocess.run(shexec.argv([ORCH] + list(argv)), env=self.env, input=stdin, capture_output=True,
                              timeout=60)

    def test_files_are_utf8_with_lf_and_the_streams_carry_utf8(self):
        r = self.orch("init", "t", "x", "--repo-path", "/home/u/p", "--base", "main", "--request", "r " + DASH)
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))
        r = self.orch("-t", "t/x", "log", "step %s done %s ok" % (DASH, ARROW))
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))
        r = self.orch("-t", "t/x", "append", "notes", "--as", "implementer", stdin=("body %s\r\nsecond\n" % ARROW).encode("utf-8"))
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))
        d = os.path.join(self.root, "t", "x")
        names = sorted(n for n in os.listdir(d) if os.path.isfile(os.path.join(d, n)))
        self.assertIn("log.md", names)
        for n in names:
            with open(os.path.join(d, n), "rb") as fh:
                data = fh.read()
            self.assertNotIn(b"\r", data, n)
            data.decode("utf-8")                                    # every file is valid UTF-8
        with open(os.path.join(d, "log.md"), "rb") as fh:
            self.assertIn(("step %s done %s ok" % (DASH, ARROW)).encode("utf-8"), fh.read())
        shown = self.orch("-t", "t/x", "show")
        self.assertEqual(shown.returncode, 0)
        self.assertNotIn(b"\r", shown.stdout)
        self.assertIn(DASH.encode("utf-8"), shown.stdout)           # stdout is UTF-8, not the ANSI code page

    def test_stderr_never_raises_on_an_unencodable_character(self):
        r = self.orch("-t", "t/x" + ARROW, "show")
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn(b"UnicodeEncodeError", r.stderr)


class CrlfFiles(unittest.TestCase):
    """A task file saved with CRLF by another tool reads the same as its LF twin."""

    def write(self, name, text, crlf):
        path = os.path.join(self.tmp, name)
        with open(path, "wb") as fh:
            fh.write((text.replace("\n", "\r\n") if crlf else text).encode("utf-8"))
        return path

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="orch-crlf-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_status_plan_and_findings(self):
        with open(os.path.join(BIN, "..", "skills", "orchestrate", "templates", "status.md"), encoding="utf-8") as fh:
            stext = fh.read()
        lf, crlf = self.write("s-lf.md", stext, False), self.write("s-crlf.md", stext, True)
        self.assertEqual(status.read_text_like_index(lf), status.read_text_like_index(crlf))
        with open(crlf, "rb") as fh:
            raw = fh.read()
        self.assertEqual(status.Status.load(crlf).render(), raw)     # orch edits a CRLF status.md in place, line ends kept
        with open(os.path.join(BIN, "..", "skills", "orchestrate", "templates", "plan.md"), encoding="utf-8") as fh:
            ptext = fh.read()
        pa = plan.parse_file(self.write("p-lf.md", ptext, False))
        pb = plan.parse_file(self.write("p-crlf.md", ptext, True))
        self.assertEqual(pa.text, pb.text)
        self.assertEqual([s.id for s in pa.steps], [s.id for s in pb.steps])
        rtext = "# Review\n\n## Round 1\n\n### F1: a thing\n\n- severity: should-fix\n- file: x.py:1\n\nbody\n"
        fa = findings.parse(self.write("r-lf.md", rtext, False))
        fb = findings.parse(self.write("r-crlf.md", rtext, True))
        self.assertEqual(fa.lines, fb.lines)


class NoImplicitEncoding(unittest.TestCase):
    """Lasting rule for plugin/bin/orchlib and the entry files: no text open() without an encoding (the default is the
    ANSI code page on Windows), no text write without newline="\\n" (CRLF on Windows), no text=True subprocess."""
    FILES = None

    def sources(self):
        out = []
        lib = os.path.join(BIN, "orchlib")
        for n in sorted(os.listdir(lib)):
            if n.endswith(".py"):
                out.append(os.path.join(lib, n))
        out += [os.path.join(BIN, n) for n in ("orch", "role-cost.py", "orch-program-check.py")]
        return out

    @staticmethod
    def mode_of(call):
        if len(call.args) > 1 and isinstance(call.args[1], ast.Constant):
            return call.args[1].value
        for kw in call.keywords:
            if kw.arg == "mode" and isinstance(kw.value, ast.Constant):
                return kw.value.value
        return "r"

    def test_scan(self):
        self.assertEqual(self.scan(self.sources()), [])

    def test_scan_tests(self):
        """The tests open files the same way (the fixtures they write are read back by orch)."""
        paths = [os.path.join(HERE, n) for n in sorted(os.listdir(HERE)) if n.endswith(".py") and n != "test_textio.py"]
        self.assertEqual(self.scan(paths), [])

    def scan(self, paths):
        bad = []
        for path in paths:
            with open(path, encoding="utf-8") as fh:
                tree = ast.parse(fh.read(), path)
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                f = node.func
                kws = {k.arg for k in node.keywords}
                if None in kws:                                     # open(..., **opts): a binary/text switch, read by eye
                    kws |= {"encoding", "newline"}
                name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""
                owner = f.value.id if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) else ""
                where = "%s:%d" % (os.path.relpath(path, BIN), node.lineno)
                if (name == "open" and owner in ("", "io")) or (name == "fdopen" and owner == "os"):
                    mode = self.mode_of(node) if name == "open" else (
                        node.args[1].value if len(node.args) > 1 and isinstance(node.args[1], ast.Constant) else "r")
                    if "b" in str(mode):
                        continue
                    if "encoding" not in kws:
                        bad.append("%s: text open without encoding" % where)
                    if any(c in str(mode) for c in "wax") and "newline" not in kws:
                        bad.append("%s: text write without newline" % where)
                if name == "open" and owner == "os":
                    # a bare os.open fd is a text-mode CRT fd on Windows: os.write on it turns "\n" into "\r\n"
                    if "O_BINARY" not in ast.dump(node):
                        bad.append("%s: os.open without O_BINARY" % where)
                if owner == "subprocess":
                    for k in node.keywords:
                        if k.arg in ("text", "universal_newlines") and getattr(k.value, "value", None) is True:
                            bad.append("%s: subprocess text=True without encoding" % where)
        return bad


if __name__ == "__main__":
    unittest.main()
