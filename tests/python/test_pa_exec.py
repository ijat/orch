"""`orch-pa-exec`, the launcher of a project agent's tab. Every run here gets a small made-up environment: nothing of the
runner's (a Luneterm tab, orch's data) reaches it."""
import ast
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
LAUNCHER = os.path.join(os.path.dirname(os.path.dirname(HERE)), "plugin", "bin", "orch-pa-exec")
AGENT = "pa-0123456789ab"
SHOW = ("import json, os, sys\n"
        "print(json.dumps([os.environ.get('ORCH_PROJECT_AGENT'), os.environ.get('ORCH_DIR'), sys.argv[1:]]))")
TOUCH = "import sys\nopen(sys.argv[1], 'w', newline='\\n').close()"


class LauncherBase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="orch-pa-exec-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env = {"PA_TEST_KEPT": "kept"}    # no LANG or LC_*: on POSIX the C locale, which Python tries to change
        if os.name == "nt":
            self.env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]    # Python does not start without it
        self.touched = os.path.join(self.tmp, "ran")

    def launch(self, *args, stdin=""):
        return subprocess.run([sys.executable, "-I", LAUNCHER] + list(args), input=stdin, capture_output=True,
                              encoding="utf-8", errors="replace", env=self.env, cwd=self.tmp, timeout=60)

    def python(self, code, *args, options=()):
        """The launcher's arguments for AGENT and a Python child running `code`."""
        return ["--agent", AGENT] + list(options) + ["--", sys.executable, "-c", code] + list(args)

    def shown(self, res):
        self.assertEqual((res.returncode, res.stderr), (0, ""))
        return json.loads(res.stdout)


class Effect(LauncherBase):
    def test_the_marker_and_the_data_root_reach_the_program(self):
        res = self.launch(*self.python(SHOW, options=("--env", "ORCH_DIR=/tmp/a dir=x")))
        self.assertEqual(self.shown(res), [AGENT, "/tmp/a dir=x", []])
        self.assertEqual(self.shown(self.launch(*self.python(SHOW))), [AGENT, None, []])

    def test_nothing_else_is_added_or_removed(self):
        self.env.update(ORCH_PROJECT_AGENT="pa-ffffffffffff", ORCH_DIR="old")
        if os.name == "nt":
            child = [sys.executable, "-c", "import json, os\nprint(json.dumps(dict(os.environ)))"]
        else:
            child = ["/usr/bin/env"]    # prints exactly what it was given
        for pairs in ({}, {"ORCH_DIR": "new", "ORCH_DATA": "data"}):
            options = [part for name, value in pairs.items() for part in ("--env", "%s=%s" % (name, value))]
            res = self.launch("--agent", AGENT, *(options + ["--"] + child))
            self.assertEqual((res.returncode, res.stderr), (0, ""))
            got = json.loads(res.stdout) if os.name == "nt" else dict(
                line.split("=", 1) for line in res.stdout.splitlines())
            got.pop("__CF_USER_TEXT_ENCODING", None)    # a macOS framework Python sets it on loading
            if sys.version_info >= (3, 15):
                got.pop("LC_CTYPE", None)
            want = dict(self.env, ORCH_PROJECT_AGENT=AGENT, **pairs)
            differing = sorted(k for k in set(got) | set(want) if got.get(k) != want.get(k))
            self.assertEqual(differing, [], "variables that differ")    # names only, never values

    def test_a_locale_the_caller_set_is_kept(self):
        for name, value in (("LC_CTYPE", "C.UTF-8"), ("LC_CTYPE", "UTF-8"), ("LC_ALL", "C")):
            self.env = dict(self.env, **{name: value})
            res = self.launch(*self.python("import os, sys\nprint(os.environ.get(sys.argv[1]))", name))
            self.assertEqual((res.returncode, res.stdout.strip()), (0, value), name)
            del self.env[name]

    def test_arguments_come_through_verbatim(self):
        args = ["a b", 'say "hi"', "ends in a backslash\\", 'both\\"', "\\\\", "", "café — 日本",
                "--", "--agent", "x", "--env", "PATH=x", "%PATH%", "a&b|c^d", "$(x)", "line\nbreak", "\ttab"]
        self.assertEqual(self.shown(self.launch(*self.python(SHOW, *args)))[2], args)

    def test_the_exit_code_is_the_programs(self):
        self.assertEqual(self.launch(*self.python("raise SystemExit(7)")).returncode, 7)
        self.assertEqual(self.launch(*self.python("")).returncode, 0)
        if os.name == "nt":    # STATUS_CONTROL_C_EXIT, above the signed 32-bit range
            self.assertEqual(self.launch(*self.python("import os\nos._exit(0xC000013A - (1 << 32))")).returncode,
                             0xC000013A)

    def test_stdin_is_left_to_the_program(self):
        res = self.launch(*self.python("import sys\nprint(sys.stdin.read())"), stdin="typed text")
        self.assertEqual((res.returncode, res.stdout.strip()), (0, "typed text"))

    @unittest.skipIf(os.name == "nt", "Windows has no exec that keeps the process: the launcher waits (D2')")
    def test_the_program_replaces_the_launcher(self):
        with subprocess.Popen([sys.executable, "-I", LAUNCHER] + self.python("import os\nprint(os.getpid())"),
                              stdout=subprocess.PIPE, encoding="utf-8", env=self.env, cwd=self.tmp) as proc:
            out = proc.communicate(timeout=60)[0]
        self.assertEqual(int(out), proc.pid)

    def test_it_uses_the_standard_library_only(self):
        with open(LAUNCHER, encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
        names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                names.add("." * node.level + (node.module or ""))
        self.assertEqual(names, {"os", "re", "signal", "subprocess", "sys"})


class Refusals(LauncherBase):
    def refused(self, *args):
        res = self.launch(*args)
        self.assertEqual((res.returncode, res.stdout), (2, ""), args)
        lines = res.stderr.splitlines()
        self.assertEqual(len(lines), 1, res.stderr)
        self.assertTrue(lines[0].startswith("orch-pa-exec: "), lines[0])
        self.assertFalse(os.path.exists(self.touched), "ran: %r" % (args,))
        return lines[0]

    def file(self, name, text, mode=0o755):
        path = os.path.join(self.tmp, name)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.chmod(path, mode)
        return path

    def script(self, name):
        """A file that creates self.touched when run as this platform runs it."""
        if os.name == "nt":
            return self.file(name, '@echo off\ntype nul > "%s"\n' % self.touched)
        return self.file(name, "#!/bin/sh\n: > '%s'\n" % self.touched)

    def test_the_control_runs(self):
        res = self.launch("--agent", AGENT, "--", sys.executable, "-c", TOUCH, self.touched)
        self.assertEqual((res.returncode, res.stderr), (0, ""))
        self.assertTrue(os.path.exists(self.touched))

    def test_bad_options(self):
        run = ["--", sys.executable, "-c", TOUCH, self.touched]
        ok = ["--agent", AGENT]
        for options in ([], ["--agent", "pa-0123456789a"], ["--agent", "pa-0123456789abc"],
                        ["--agent", "pa-0123456789AB"], ["--agent", AGENT + "\n"], ["--agent", "../x"],
                        ["--agent", ""], ["--agent"], ["--agent=" + AGENT], ok + ok, ok + ["--env"],
                        ok + ["--env", "PATH=x"], ok + ["--env", "ORCH_PROJECT_AGENT=x"],
                        ok + ["--env", "orch_dir=x"], ok + ["--env", "ORCH_DIR="], ok + ["--env", "ORCH_DIR"],
                        ok + ["--env", "ORCH_DIR=a", "--env", "ORCH_DIR=b"], ok + ["--verbose", "1"],
                        ok + ["stray"]):
            self.refused(*(options + run))

    def test_no_program(self):
        ok = ["--agent", AGENT]
        self.refused(*ok)
        self.refused(*(ok + ["--"]))
        self.refused(*(ok + [sys.executable, "-c", TOUCH, self.touched]))    # no --
        self.refused()

    def test_a_program_that_is_not_an_absolute_file(self):
        name = "tool.exe" if os.name == "nt" else "tool"
        shutil.copy(self.script("source"), os.path.join(self.tmp, name))    # in the cwd, so a lookup would find it
        for program in (name, os.path.join(".", name), os.path.basename(sys.executable), "",
                        os.path.join(self.tmp, "missing"), self.tmp):
            self.assertIn("program", self.refused("--agent", AGENT, "--", program, "-c", TOUCH, self.touched))

    def test_a_batch_file(self):
        for name in ("a.cmd", "b.bat", "c.CMD", "d.Bat"):
            self.assertIn("batch", self.refused("--agent", AGENT, "--", self.script(name)))
        for suffix in (".", " ", ". ."):    # Windows opens a.cmd under these names too
            self.assertIn("batch", self.refused("--agent", AGENT, "--", self.script("e.cmd") + suffix))

    def test_a_file_that_cannot_be_run(self):
        path = self.file("plain.txt", "not a program\n", mode=0o644)
        self.assertIn("cannot run", self.refused("--agent", AGENT, "--", path))


if __name__ == "__main__":
    unittest.main()
