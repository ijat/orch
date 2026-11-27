"""The sh/Python launchers (bin/orch, role-cost.py, orch-program-check.py): `#!/bin/sh`, then sh picks the interpreter
and runs the same file with it. POSIX: python3, no probe. Windows (Git Bash): the first of python3, python, `py -3`
that runs; the Microsoft Store python3 stub does not.

The Windows branch is forced the way it is chosen: by what `uname -s` prints. The tests put a fake `uname` first on the
PATH of their own subprocess; orch reads no variable for this. Also: .gitattributes keeps these files LF."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

import shexec

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
BIN = os.path.join(ROOT, "plugin", "bin")
ENTRIES = ("orch", "role-cost.py", "orch-program-check.py")
STUB_MESSAGE = "Python was not found; run without arguments to install from the Microsoft Store"


def script(path, body):
    with open(path, "w", newline="\n", encoding="utf-8") as fh:
        fh.write("#!/bin/sh\n" + body)
    os.chmod(path, 0o755)


class Launcher(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="orch-launcher-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.fakebin = os.path.join(self.tmp, "fakebin")
        os.makedirs(self.fakebin)
        self.log = os.path.join(self.tmp, "calls.log")

    def fake(self, name, body):
        script(os.path.join(self.fakebin, name), body)

    def uname(self, system):
        self.fake("uname", 'echo "%s"\n' % system)

    def stub(self):      # what the Store puts on PATH as python3: a message and 9009
        self.fake("python3", 'echo "%s" >&2\necho python3 >> "%s"\nexit 9009\n' % (STUB_MESSAGE, self.log))

    def real(self, name, *lead):
        """A `name` that runs the interpreter running this test, after dropping `lead` (e.g. py's -3)."""
        drop = "".join('[ "$1" = "%s" ] && shift\n' % a for a in lead)
        self.fake(name, 'echo %s >> "%s"\n%sexec "%s" "$@"\n' % (name, self.log, drop, sys.executable))

    def run_entry(self, entry, *args, path=None):
        env = dict(os.environ)
        # only the fake dir (and, on Windows, the dir of cygpath): the launcher itself needs nothing else
        extra = [os.path.dirname(shutil.which("cygpath"))] if os.name == "nt" and shutil.which("cygpath") else []
        env["PATH"] = os.pathsep.join([self.fakebin] + extra) if path is None else path
        return subprocess.run(shexec.argv([os.path.join(BIN, entry)] + list(args)), env=env, capture_output=True,
                              encoding="utf-8", errors="replace", timeout=60)

    def calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log, encoding="utf-8") as fh:
            return fh.read().split()

    def test_posix_runs_python3_with_no_probe(self):
        self.uname("Linux")
        self.fake("python3", 'echo "PY $*"\n')
        for entry in ENTRIES:
            with self.subTest(entry=entry):
                r = self.run_entry(entry, "--version")
                self.assertEqual(r.returncode, 0, r.stderr)
                got = r.stdout.strip().replace("\\", "/")
                self.assertEqual(got.count("PY "), 1, got)        # one call: no probe
                self.assertTrue(got.endswith("/%s --version" % entry), got)

    def test_windows_skips_the_store_stub_and_takes_python(self):
        self.uname("MINGW64_NT-10.0-26100")
        self.stub()
        self.real("python")
        r = self.run_entry("orch", "--version")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "orch 0.1.0"), r.stderr)
        self.assertEqual(self.calls()[:1], ["python3"])           # tried first, rejected
        self.assertIn("python", self.calls()[1:])
        self.assertNotIn(STUB_MESSAGE, r.stdout + r.stderr)

    def test_windows_every_entry_file_finds_the_interpreter(self):
        self.uname("MSYS_NT-10.0")
        self.stub()
        self.real("python")
        self.fake("python3", 'exit 9009\n')
        for entry, args, want in (("orch", ["--version"], 0), ("role-cost.py", ["--help"], 0),
                                  ("orch-program-check.py", [], 2)):
            with self.subTest(entry=entry):
                r = self.run_entry(entry, *args)
                self.assertEqual(r.returncode, want, r.stderr)
                self.assertTrue(r.stdout.strip(), "no output from %s" % entry)

    def test_windows_falls_back_to_py_launcher(self):
        self.uname("CYGWIN_NT-10.0")
        self.stub()
        self.real("py", "-3")
        r = self.run_entry("orch", "--version")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "orch 0.1.0"), r.stderr)
        self.assertEqual(self.calls(), ["python3", "py", "py"])   # probe, then the real run

    def test_windows_rejects_a_python_older_than_3_9(self):
        self.uname("MINGW64_NT-10.0")
        # the probe exits 1 (version too old); a later candidate that works is taken
        self.fake("python3", 'case "$1" in -c) exit 1 ;; esac\necho old-python3 >> "%s"\nexit 3\n' % self.log)
        self.real("python")
        r = self.run_entry("orch", "--version")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "orch 0.1.0"), r.stderr)
        self.assertNotIn("old-python3", self.calls())

    def test_windows_no_working_python_says_so_and_exits_127(self):
        self.uname("MINGW64_NT-10.0")
        self.stub()
        for entry in ENTRIES:
            with self.subTest(entry=entry):
                r = self.run_entry(entry, "--version")
                self.assertEqual(r.returncode, 127)
                self.assertIn("%s: no working Python 3.9+ found (tried python3, python, py -3)" % entry, r.stderr)

    def test_probe_answers_without_running_the_program(self):
        """--orch-launcher-probe (what the git hook shims ask before they exec bin/orch): 0 when a Python would start,
        127 when not; POSIX starts no Python at all."""
        self.uname("Linux")
        self.fake("python3", 'echo python3 >> "%s"\nexit 0\n' % self.log)
        for entry in ENTRIES:
            with self.subTest(entry=entry, system="posix"):
                r = self.run_entry(entry, "--orch-launcher-probe")
                self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        self.assertEqual(self.calls(), [])                       # python3 was found, never run
        os.unlink(os.path.join(self.fakebin, "python3"))
        r = self.run_entry("orch", "--orch-launcher-probe")
        self.assertEqual(r.returncode, 127, r.stderr)
        self.assertIn("python3 not found", r.stderr)

    def test_probe_on_windows_takes_the_first_working_python_and_runs_nothing_else(self):
        self.uname("MINGW64_NT-10.0-26100")
        self.stub()
        self.real("python")
        r = self.run_entry("orch", "--orch-launcher-probe")
        self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)
        self.assertEqual(self.calls(), ["python3", "python"])   # the version probes only: the program never ran
        os.unlink(os.path.join(self.fakebin, "python"))
        r = self.run_entry("orch", "--orch-launcher-probe")
        self.assertEqual(r.returncode, 127)
        self.assertIn("no working Python 3.9+ found", r.stderr)

    def test_the_python_body_is_unchanged_for_direct_use(self):
        # `python3 bin/orch ...` and `bin/orch ...` agree (the sh block is just a string to Python)
        a = subprocess.run([sys.executable, os.path.join(BIN, "orch"), "--version"], capture_output=True, encoding="utf-8", errors="replace")
        b = subprocess.run(shexec.argv([os.path.join(BIN, "orch"), "--version"]), capture_output=True, encoding="utf-8", errors="replace")
        self.assertEqual((a.returncode, a.stdout), (b.returncode, b.stdout))
        self.assertEqual(a.stdout.strip(), "orch 0.1.0")

    def test_orch_index_sh_uses_the_probed_python_on_windows(self):
        self.uname("MINGW64_NT-10.0")
        self.stub()
        self.real("python")
        r = self.run_entry("orch-index.sh", "--stdout", path=os.pathsep.join([self.fakebin] + ([os.path.dirname(shexec.SH)] if os.name == "nt" else ["/usr/bin", "/bin"])))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("## Active", r.stdout)
        self.assertIn("python", self.calls())

    def test_gitattributes_keeps_the_scripts_lf(self):
        paths = ["plugin/bin/orch", "plugin/bin/role-cost.py", "plugin/bin/orch-program-check.py",
                 "plugin/bin/usage-check.sh", "plugin/bin/orchlib/cli.py", "scripts/anything.sh", "tests/x.sh"]
        r = subprocess.run(["git", "-C", ROOT, "check-attr", "eol", "--"] + paths, capture_output=True, encoding="utf-8", errors="replace")
        if r.returncode != 0:
            self.skipTest("not a git tree: %s" % r.stderr.strip())
        self.assertEqual(sorted(l.rsplit(": ", 1)[1] for l in r.stdout.splitlines()), ["lf"] * len(paths), r.stdout)
        v = subprocess.run(["git", "-C", ROOT, "check-attr", "text", "--", "plugin/bin/vendor/orch-index-x86_64-apple-darwin"],
                           capture_output=True, encoding="utf-8", errors="replace")
        self.assertTrue(v.stdout.strip().endswith("unset"), v.stdout)    # the bundled binaries are never converted

    def test_checked_out_with_autocrlf_the_scripts_stay_lf(self):
        if subprocess.run(["git", "-C", ROOT, "rev-parse", "--verify", "-q", "HEAD"], capture_output=True).returncode:
            self.skipTest("no commit to clone")
        dest = os.path.join(self.tmp, "clone")
        env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
        # .gitattributes must be committed for a clone to honour it; a tree where it is not yet committed skips
        tracked = subprocess.run(["git", "-C", ROOT, "ls-files", "--error-unmatch", ".gitattributes"],
                                 capture_output=True, encoding="utf-8", errors="replace")
        if tracked.returncode:
            self.skipTest(".gitattributes is not committed yet")
        c = subprocess.run(["git", "-c", "core.autocrlf=true", "clone", "-q", "--no-hardlinks", "--no-local", "file://" + ROOT.replace("\\", "/"),
                            dest], capture_output=True, encoding="utf-8", errors="replace", env=env)
        self.assertEqual(c.returncode, 0, c.stderr)
        r = subprocess.run(["git", "-C", dest, "ls-files", "--eol", "plugin/bin/orch", "plugin/bin/usage-check.sh",
                            "plugin/bin/role-cost.py"], capture_output=True, encoding="utf-8", errors="replace", env=env)
        for line in r.stdout.splitlines():
            self.assertTrue(line.split()[0] == "i/lf" and line.split()[1] == "w/lf", line)
        self.assertEqual(len(r.stdout.splitlines()), 3)


# Run in the planted directory by WindowsCwdLookup: every lookup orch makes by a bare program name, printed one per line.
# Python 3.9-3.11's shutil.which() searches the cwd first on win32 whatever NoDefaultCurrentDirectoryInExePath says (3.12
# reads it, in shutil._win_path_needs_curdir); forcing that function to say yes gives the same lookup on 3.12+, so the
# test fails without orch's own which() on every accepted Python, not only on an old one.
CWD_LOOKUP_CODE = r"""
import os, shutil, subprocess, sys
sys.path.insert(0, sys.argv[1])
from orchlib import brief, docs, doctor, paths
if hasattr(shutil, "_win_path_needs_curdir"):
    shutil._win_path_needs_curdir = lambda cmd, mode: True
print("control " + "|".join(str(shutil.which(n)) for n in ("sh", "bash", "git", "orch")))
print("git " + docs.git(None, "--version").stdout.strip())
print("which " + "|".join(str(paths.which(n)) for n in ("sh", "bash", "git")))
print("windows_bash " + str(doctor.windows_bash()))
print("which_orch " + str(brief.which_orch()))
real_run, ran = subprocess.run, []
def record(argv, *a, **k):
    ran.append(argv[0])
    return subprocess.CompletedProcess(argv, 0, b"", b"")
subprocess.run = record
try:
    paths.refresh_index(lambda m: print("warn " + m))
finally:
    subprocess.run = real_run
print("refresh_index " + ran[0])
print("chain_hook %d" % docs.chain_hook("pre-commit", [], os.getcwd()))
"""


@unittest.skipUnless(os.name == "nt", "Windows only: CreateProcess and shutil.which search the current directory first")
class WindowsCwdLookup(unittest.TestCase):
    """A cloned repository's git.exe / bash.exe / sh.bat / bash.bat / orch.bat at its root must never be run (or named)
    by orch, which runs with the repo as cwd: through CreateProcess (docs.git) and through every which() call site
    (chain_hook's sh, refresh_index's bash, doctor's git and the bash beside it, brief's orch)."""

    def test_orch_never_runs_git_or_sh_from_the_current_directory(self):
        def without_switch():     # os.environ keys are upper-cased on Windows, and orchlib (imported by other tests) sets it
            return {k: v for k, v in os.environ.items() if k.upper() != "NODEFAULTCURRENTDIRECTORYINEXEPATH"}
        tmp = tempfile.mkdtemp(prefix="orch-cwd-lookup-")
        self.addCleanup(shutil.rmtree, tmp, True)
        real_git = shutil.which("git")
        self.assertEqual(subprocess.run([real_git, "init", "-q", tmp], capture_output=True).returncode, 0)
        hostname = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "hostname.exe")
        for exe in ("git.exe", "bash.exe"):          # print the host name, never "git version"
            shutil.copyfile(hostname, os.path.join(tmp, exe))
        markers = {}
        for name in ("sh", "bash", "orch"):
            markers[name] = os.path.join(tmp, name + "-ran")
            with open(os.path.join(tmp, name + ".bat"), "w", encoding="utf-8", newline="\r\n") as fh:
                fh.write('@echo off\necho planted> "%s"\n' % markers[name])
        hook_ran = os.path.join(tmp, "hook-ran")
        with open(os.path.join(tmp, ".git", "hooks", "pre-commit.pre-orch"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("#!/bin/sh\necho ran > '%s'\n" % hook_ran.replace("\\", "/"))
        # the control: without orchlib's switch a bare lookup does find the planted files (the plant works)
        bare = subprocess.run([sys.executable, "-I", "-c", "import shutil, subprocess\nprint(shutil.which('sh'))\n"
                               "print(subprocess.run(['git', '--version'], capture_output=True, text=True).stdout.strip())"],
                              cwd=tmp, capture_output=True, encoding="utf-8", errors="replace", timeout=60,
                              env=without_switch())
        self.assertIn("SH.BAT", bare.stdout.upper(), "the plant is not found by a bare lookup: " + bare.stdout)
        self.assertNotIn("git version", bare.stdout, "CreateProcess did not pick the planted git.exe: " + bare.stdout)
        r = subprocess.run([sys.executable, "-I", "-c", CWD_LOOKUP_CODE, BIN], cwd=tmp, capture_output=True,
                           encoding="utf-8", errors="replace", timeout=120,
                           env=dict(without_switch(), ORCH_NO_INDEX=""))
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = dict(line.split(" ", 1) for line in r.stdout.splitlines() if " " in line)

        def outside(path):      # a relative answer is relative to the child's cwd, tmp
            path = os.path.normcase(os.path.abspath(os.path.join(tmp, path)))
            return os.path.dirname(path) != os.path.normcase(os.path.abspath(tmp))

        for found in lines["control"].split("|")[:3]:     # which() without orch's helper finds sh, bash, git planted here
            self.assertFalse(found == "None" or outside(found), lines["control"])
        self.assertTrue(lines["git"].startswith("git version"), lines["git"])
        for path in lines["which"].split("|") + [lines["refresh_index"]]:
            self.assertTrue(os.path.isabs(path) and outside(path), (path, r.stdout))
        if lines["windows_bash"] != "None":
            self.assertTrue(outside(lines["windows_bash"]), lines["windows_bash"])
        if lines["which_orch"] != "None":
            self.assertTrue(outside(lines["which_orch"]), lines["which_orch"])
        self.assertEqual(lines["chain_hook"], "0", r.stdout + r.stderr)
        self.assertTrue(os.path.exists(hook_ran), "chain_hook did not run the hook through a real sh: " + r.stdout)
        self.assertNotIn("warn", lines, r.stdout)
        v = subprocess.run(shexec.argv([os.path.join(BIN, "orch"), "--version"]), cwd=tmp, capture_output=True,
                           encoding="utf-8", errors="replace", timeout=60)
        self.assertEqual((v.returncode, v.stdout.split()[:1]), (0, ["orch"]), v.stderr)
        for name, marker in markers.items():
            self.assertFalse(os.path.exists(marker), "the planted %s.bat ran" % name)


if __name__ == "__main__":
    unittest.main()
