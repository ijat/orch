"""Windows code paths, driven on any OS by patching os.name (no Windows-only module is imported)."""
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "plugin", "bin"))
from orchlib import dashboard, paths, usage  # noqa: E402


class WindowsPids(unittest.TestCase):
    def test_pid_alive_never_calls_os_kill(self):
        # os.kill(pid, 0) terminates the process on Windows.
        with mock.patch.object(usage.os, "name", "nt"), mock.patch.object(usage.os, "kill") as kill, \
                mock.patch.object(usage, "_pid_alive_nt", return_value=True) as probe:
            self.assertTrue(usage.pid_alive(1234))
            self.assertFalse(usage.pid_alive(0))
            self.assertFalse(usage.pid_alive("x"))
        self.assertEqual(kill.call_count, 0)
        self.assertEqual(probe.call_count, 1)

    def test_probe_error_reads_as_dead(self):
        with mock.patch.object(usage.os, "name", "nt"), \
                mock.patch.object(usage, "_pid_alive_nt", side_effect=AttributeError):
            self.assertFalse(usage.pid_alive(1234))

    def test_ps_is_not_run(self):
        with mock.patch.object(usage.os, "name", "nt"), mock.patch.object(usage, "pid_alive", return_value=True), \
                mock.patch.object(usage.subprocess, "run") as run:
            self.assertIsNone(usage.proc_starts([1234]))
            self.assertIs(usage.proc_start(1234), usage.PS_UNKNOWN)
            self.assertTrue(usage.is_wait_proc(1234))
        self.assertEqual(run.call_count, 0)


class WindowsRead(unittest.TestCase):
    def test_read_file_without_o_nofollow_still_refuses_symlinks(self):
        import tempfile
        d = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, d)
        real, link = os.path.join(d, "a.md"), os.path.join(d, "b.md")
        with open(real, "wb") as fh:
            fh.write(b"x\r\ny")
        os.symlink(real, link)
        import types
        fake = types.SimpleNamespace(**{k: getattr(os, k) for k in dir(os) if not k.startswith("__") and k != "O_NOFOLLOW"})
        with mock.patch.object(dashboard, "os", fake):
            self.assertEqual(dashboard.read_file(real), b"x\r\ny")
            self.assertIsNone(dashboard.read_file(link))


class WindowsIndex(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"ORCH_NO_INDEX": ""})
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_index_script_runs_through_bash(self):
        warns = []
        with mock.patch.object(paths.os, "name", "nt"), mock.patch.object(paths, "which", return_value="B"), \
                mock.patch.object(paths.subprocess, "run") as run:
            run.return_value.returncode = 0
            paths.refresh_index(warns.append)
        self.assertEqual(run.call_args[0][0], ["B", os.path.join(paths.BIN_DIR, "orch-index.sh")])
        self.assertEqual(warns, [])

    def test_no_bash_is_a_warning(self):
        warns = []
        with mock.patch.object(paths.os, "name", "nt"), mock.patch.object(paths, "which", return_value=None), \
                mock.patch.object(paths.subprocess, "run") as run:
            paths.refresh_index(warns.append)
        self.assertEqual(run.call_count, 0)
        self.assertEqual(warns, ["index not refreshed: no bash on PATH"])


class WindowsExecLookup(unittest.TestCase):
    """paths.which on Windows never answers from the cwd (Python 3.9-3.11's shutil.which puts it first there)."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="orch-which-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo, self.bin = os.path.join(self.tmp, "repo"), os.path.join(self.tmp, "bin")
        for d in (self.repo, self.bin):
            os.makedirs(d)
            with open(os.path.join(d, "sh.BAT"), "w", encoding="utf-8", newline="\n") as fh:
                fh.write("x\n")
        here = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, here)
        path = os.pathsep.join(["", ".", "sub", self.repo, '"%s"' % self.bin, self.bin])
        env = mock.patch.dict(os.environ, {"PATH": path, "PATHEXT": os.pathsep.join([".EXE", ".BAT"])})
        env.start()
        self.addCleanup(env.stop)

    def test_the_cwd_and_relative_entries_are_never_searched(self):
        with mock.patch.object(paths.os, "name", "nt"):
            self.assertEqual(paths.exec_path_dirs(), [self.bin])
            self.assertEqual(paths.which("sh"), os.path.join(self.bin, "sh.BAT"))
            self.assertIsNone(paths.which("git"))

    def test_only_the_cwd_holds_it_is_not_found(self):
        os.unlink(os.path.join(self.bin, "sh.BAT"))
        with mock.patch.object(paths.os, "name", "nt"):
            self.assertIsNone(paths.which("sh"))


if __name__ == "__main__":
    unittest.main()
