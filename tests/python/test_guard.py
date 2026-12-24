"""orch guard: end to end through the launcher, and the tracker with a made-up process table.

Every process started here ends itself within 20 s and maps at most 200 MB, and carries a random tag in its arguments.
A leak check first sees the tag while the process runs, then sees it gone.
"""
import contextlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
BIN = os.path.join(os.path.dirname(os.path.dirname(HERE)), "plugin", "bin")
sys.path.insert(0, BIN)

from orchlib import cli, guard  # noqa: E402

LAUNCHER = os.path.join(BIN, "orch")
WINDOWS = os.name == "nt"

# argv: MODE TAG DIR. The alarm is set by each process itself: a forked child does not inherit it.
PAYLOAD = r'''
import json, os, signal, subprocess, sys, time
signal.alarm(20)
MODE, TAG, DIR = sys.argv[1:4]

def child(mode, **kw):
    return subprocess.Popen([sys.executable, __file__, mode, TAG + "-child", DIR], **kw)

def go():               # until the test has seen the processes
    while not os.path.exists(os.path.join(DIR, "go")):
        time.sleep(0.01)

def grow():             # 150 MB, slowly
    kept = []
    for _ in range(15):
        kept.append(os.urandom(10 << 20))
        time.sleep(0.03)
    time.sleep(15)

if MODE == "sleep":
    time.sleep(18)
elif MODE == "stubborn":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    open(os.path.join(DIR, "ready"), "w").close()
    time.sleep(18)
elif MODE == "grow":
    go(); grow()
elif MODE == "parent":
    child("sleep"); time.sleep(18)
elif MODE == "stubborn-parent":
    child("stubborn"); time.sleep(18)
elif MODE == "grow-child":
    child("grow").wait()
elif MODE in ("leave", "leave7"):
    child("sleep"); go(); sys.exit(7 if MODE == "leave7" else 0)
elif MODE == "leave-session":
    child("sleep", start_new_session=True); go()
elif MODE == "leave-session-no-env":
    child("sleep", start_new_session=True, env={}); go()
elif MODE == "wait":
    go()
elif MODE in ("daemon", "slow-daemon"):     # runs before guard; starts a worker with the environment the command hands it
    child("sleep")
    env = os.path.join(DIR, "env")
    while not os.path.exists(env):
        time.sleep(0.01)
    subprocess.Popen([sys.executable, __file__, "sleep", TAG + "-mate", DIR])      # newer than guard, not for the command
    with open(env) as fh:
        env = json.load(fh)
    if os.fork() == 0:
        signal.alarm(20)
        if MODE == "slow-daemon":
            time.sleep(0.3)     # several scans see it with the daemon's environment
        os.execve(sys.executable, [sys.executable, __file__, "sleep", TAG + "-worker", DIR], env)
    time.sleep(18)
elif MODE == "client":
    with open(os.path.join(DIR, "env.part"), "w") as fh:
        json.dump(dict(os.environ), fh)
    os.rename(fh.name, os.path.join(DIR, "env"))
    go()
elif MODE == "storm":
    for n in range(60):
        if os.fork() == 0:
            os.setsid()
            if os.fork():
                os._exit(0)
            signal.alarm(20)
            time.sleep(15 if n % 2 else 0.004)
            os._exit(0)
    time.sleep(15)
'''


def listed(tag):
    """[(pid, command line)] of every process with the tag in its arguments."""
    out = subprocess.run(["ps", "-axww", "-o", "pid=,command="], stdout=subprocess.PIPE, check=True).stdout
    rows = [line.split(None, 1) for line in out.decode("utf-8", "replace").splitlines()]
    return [(int(r[0]), r[1]) for r in rows if len(r) == 2 and tag in r[1]]


def until(check, seconds=15):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        found = check()
        if found:
            return found
        time.sleep(0.02)
    return check()


@unittest.skipIf(WINDOWS, "guard refuses on Windows")
class TestGuardEndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="orch-guard-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.tag = "guardtest-" + uuid.uuid4().hex
        self.addCleanup(self.sweep)
        self.payload = os.path.join(self.tmp, "payload.py")
        with open(self.payload, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(PAYLOAD)
        self.report_file = os.path.join(self.tmp, "report.json")

    def sweep(self):
        for pid, _ in listed(self.tag):
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGKILL)

    def mode(self, mode):
        return [sys.executable, self.payload, mode, self.tag, self.tmp]

    def argv(self, command, *options):
        return [sys.executable, LAUNCHER, "guard", "--report", self.report_file] + list(options) + ["--"] + list(command)

    def start(self, command, *options, **kw):
        p = subprocess.Popen(self.argv(command, *options), stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kw)
        self.addCleanup(p.stderr.close)
        self.addCleanup(p.stdout.close)
        return p

    def finish(self, p, data=None):
        """(exit status, stdout, stderr without suspects). A suspect can be any process of this machine that detached
        while the test ran, so only the report's list says something about them."""
        out, err = p.communicate(data, timeout=30)
        lines = [l for l in err.decode().splitlines(True) if "possible leftover" not in l]
        return p.returncode, out, "".join(lines)

    def run_guard(self, command, *options, data=None, **kw):
        return self.finish(self.start(command, *options, **kw), data)

    def report(self):
        with open(self.report_file, encoding="utf-8") as fh:
            return json.load(fh)

    def see_child(self):
        self.assertTrue(until(lambda: listed(self.tag + "-child")), "the grandchild never showed in the process list")

    def go(self):
        open(os.path.join(self.tmp, "go"), "wb").close()

    def assert_gone(self):
        self.assertEqual(listed(self.tag), [])

    # -- the command ends by itself

    def test_success_is_silent_and_output_intact(self):
        data = bytes(range(256)) * 4096
        rc, out, err = self.run_guard([sys.executable, "-c", "import shutil,sys,time;"
                                       "shutil.copyfileobj(sys.stdin.buffer, sys.stdout.buffer);sys.stdout.flush();time.sleep(.2)"],
                                      stdin=subprocess.PIPE, data=data)
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual(out, data)
        r = self.report()
        self.assertEqual((r["outcome"], r["exit_code"], r["command_exit"], r["command_signal"]), ("exit", 0, 0, None))
        self.assertEqual((r["leftovers"], r["survivors"], r["timeout_s"]), ([], [], 600))
        self.assertGreater(r["peak_mb"], 0)

    def test_failure_code_is_passed_on(self):
        rc, _, err = self.run_guard([sys.executable, "-c", "raise SystemExit(7)"])
        self.assertEqual((rc, err), (7, ""))

    def test_own_signal_death(self):
        rc, _, err = self.run_guard([sys.executable, "-c", "import os;os.kill(os.getpid(), 15)"])
        self.assertEqual((rc, err), (128 + 15, ""))
        r = self.report()
        self.assertEqual((r["outcome"], r["command_exit"], r["command_signal"]), ("exit", None, 15))

    def test_not_found_and_not_runnable(self):
        rc, _, err = self.run_guard([os.path.join(self.tmp, "missing")])
        self.assertEqual(rc, 127)
        self.assertRegex(err, r"\Aorch guard: cannot run [^\n]*missing[^\n]*\n\Z")
        self.assertEqual((self.report()["outcome"], self.report()["exit_code"]), ("error", 127))
        self.assertEqual(self.run_guard([self.payload])[0], 126)

    def test_usage_errors(self):
        marker = os.path.join(self.tmp, "ran")
        touch = ["--", sys.executable, "-c", "open(%r, 'w')" % marker]
        for args in (["ls"], [], ["--"], ["--timeout", "5"], ["--timeout", "0"] + touch, ["--timeout", "-5"] + touch,
                     ["--timeout", "5x"] + touch, ["--timeout", "nan"] + touch, ["--timeout", "9" * 400] + touch,
                     ["--mem", "0M"] + touch, ["--mem", "-1G"] + touch, ["--mem", "500"] + touch,
                     ["--mem", "4T"] + touch, ["--nope"] + touch, ["stray"] + touch,
                     ["--report", os.path.join(self.tmp, "no", "dir")] + touch):
            r = subprocess.run([sys.executable, LAUNCHER, "guard"] + args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual(r.returncode, 125, (args, r.stderr))
            self.assertTrue(r.stderr.startswith(b"orch guard: "), (args, r.stderr))
        self.assertFalse(os.path.exists(marker))

    def test_command_arguments_arrive_unchanged(self):
        show = [sys.executable, "-c", "import os,sys;print([os.fsencode(a) for a in sys.argv[1:]])"]
        args = ["-t", "x", "--", "--timeout", "0", "", "a b", b"\xff\xfe", "-h"]
        want = [os.fsencode(a) for a in args]
        for before in (["guard"], ["guard", "-t", "repo/task"], ["-t", "repo/task", "guard"], ["--task=repo/task", "guard"]):
            r = subprocess.run([sys.executable, LAUNCHER] + before + ["--"] + show + args, stdout=subprocess.PIPE)
            self.assertEqual((r.returncode, r.stdout.decode().strip()), (0, repr(want)), before)

    def test_help(self):
        r = subprocess.run([sys.executable, LAUNCHER, "guard", "--help"], stdout=subprocess.PIPE)
        text = r.stdout.decode()
        self.assertEqual(r.returncode, 0)
        for word in ("--timeout", "10m", "--mem", "4G", "--report", "122", "123", "124", "125", "126", "127",
                     "macOS and Linux only", "possible leftover", "0.5 GB", "Docker"):
            self.assertIn(word, text)

    # -- limits

    def test_timeout_stops_shell_and_grandchild(self):
        shell = ["/bin/sh", "-c", '"$@" & wait', "sh"] + self.mode("parent")
        p = self.start(shell, "--timeout", "4")
        self.see_child()
        rc, _, err = self.finish(p)
        self.assertEqual(rc, 124, err)
        self.assertRegex(err, r"\Aorch guard: time limit of 4s [^\n]*--timeout[^\n]*\n\Z")
        self.assert_gone()
        r = self.report()
        self.assertEqual((r["outcome"], r["command_exit"], r["command_signal"]), ("timeout", None, None))

    def test_timeout_kills_what_ignores_sigterm(self):
        p = self.start(self.mode("stubborn-parent"), "--timeout", "4")
        self.see_child()
        self.assertEqual(self.finish(p)[0], 124)
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "ready")))
        self.assertGreaterEqual(self.report()["seconds"], 6)
        self.assert_gone()

    def test_memory_limit(self):
        for mode in ("grow", "grow-child"):
            with self.subTest(mode):
                p = self.start(self.mode(mode), "--mem", "80M")
                self.assertTrue(until(lambda: listed(self.tag + ("-child" if mode == "grow-child" else ""))))
                self.go()
                rc, _, err = self.finish(p)
                self.assertEqual(rc, 123, err)
                self.assertRegex(err, r"\Aorch guard: memory limit of 80 MB [^\n]*--mem[^\n]*\n\Z")
                self.assert_gone()
                self.assertEqual(self.report()["outcome"], "memory")
                self.assertGreaterEqual(self.report()["peak_mb"], 80)     # rounded
                os.unlink(os.path.join(self.tmp, "go"))

    # -- leftovers

    def check_leftover(self, mode, code, command_exit):
        p = self.start(self.mode(mode))
        self.see_child()
        pids = [pid for pid, line in listed(self.tag + "-child")]
        self.go()
        rc, _, err = self.finish(p)
        self.assertEqual(rc, code, err)
        self.assert_gone()
        r = self.report()
        self.assertEqual((r["outcome"], r["command_exit"], r["exit_code"]), ("exit", command_exit, code))
        self.assertEqual([x["pid"] for x in r["leftovers"]], pids)
        self.assertIn("ython", r["leftovers"][0]["path"])
        self.assertIn("pid %d %s" % (pids[0], r["leftovers"][0]["path"]), err)

    def test_grandchild_outlives_its_parent(self):
        self.check_leftover("leave", 122, 0)

    def test_leftover_in_a_new_session(self):
        self.check_leftover("leave-session", 122, 0)

    def test_leftover_in_a_new_session_without_environment(self):
        self.check_leftover("leave-session-no-env", 122, 0)

    def test_the_commands_failure_wins_over_leftovers(self):
        self.check_leftover("leave7", 7, 7)

    def test_storm_of_detaching_children(self):
        p = self.start(self.mode("storm"), "--timeout", "3")
        self.assertTrue(until(lambda: len(listed(self.tag)) > 10))
        self.assertEqual(self.finish(p)[0], 124)
        self.assert_gone()

    # -- a server that ran before guard

    def check_older_server(self, stop, mode="daemon"):
        server = subprocess.Popen(self.mode(mode), start_new_session=True)
        self.addCleanup(server.wait)
        self.addCleanup(server.kill)
        self.see_child()
        p = self.start(self.mode("client"))
        for tag in ("-mate", "-worker"):
            self.assertTrue(until(lambda: listed(self.tag + tag)), tag)
        worker = [pid for pid, _ in listed(self.tag + "-worker")]
        stop(p)
        self.assertTrue(until(lambda: not listed(self.tag + "-worker"), 10))
        time.sleep(guard.WATCHDOG_SETTLE)
        self.assertIsNone(server.poll())
        self.assertEqual([len(listed(self.tag + tag)) for tag in ("-child", "-mate")], [1, 1])
        return p, worker

    def test_older_server_is_left_alone_and_its_worker_for_the_command_ends(self):
        for mode in ("daemon", "slow-daemon"):
            with self.subTest(mode):
                p, worker = self.check_older_server(lambda p: self.go(), mode)
                rc, _, err = self.finish(p)
                self.assertEqual(rc, 122, err)
                self.assertEqual([x["pid"] for x in self.report()["leftovers"]], worker)
                self.sweep()
                for name in ("go", "env"):
                    os.unlink(os.path.join(self.tmp, name))

    def test_older_server_is_left_alone_by_the_watchdog(self):
        p, _ = self.check_older_server(lambda p: p.send_signal(signal.SIGKILL))
        self.assertEqual(p.wait(10), -signal.SIGKILL)

    # -- guard itself is stopped

    def test_signals_to_guard(self):
        for signum in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signum):
                p = self.start(self.mode("parent"))
                self.see_child()
                p.send_signal(signum)
                rc, _, err = self.finish(p)
                self.assertEqual(rc, -signum, err)
                self.assertIn("interrupted by %s" % signal.Signals(signum).name, err)
                self.assert_gone()
                self.assertEqual((self.report()["outcome"], self.report()["exit_code"]), ("interrupted", 128 + signum))

    def test_second_signal_skips_the_polite_wait(self):
        p = self.start(self.mode("stubborn-parent"))
        self.see_child()
        self.assertTrue(until(lambda: os.path.exists(os.path.join(self.tmp, "ready"))))
        started = time.monotonic()
        p.send_signal(signal.SIGTERM)
        time.sleep(0.3)
        p.send_signal(signal.SIGTERM)
        self.assertEqual(self.finish(p)[0], -signal.SIGTERM)
        self.assertLess(time.monotonic() - started, guard.POLITE)
        self.assert_gone()

    def test_sigkill_of_guard(self):
        p = self.start(self.mode("parent"))
        self.see_child()
        p.send_signal(signal.SIGKILL)
        self.assertEqual(p.wait(10), -signal.SIGKILL)
        self.assertTrue(until(lambda: not listed(self.tag), 10), listed(self.tag))

    def test_nohup_and_ctrl_z(self):
        p = self.start(self.mode("wait"), preexec_fn=lambda: signal.signal(signal.SIGHUP, signal.SIG_IGN))
        self.assertTrue(until(lambda: [l for _, l in listed(self.tag) if LAUNCHER not in l]))
        p.send_signal(signal.SIGHUP)
        p.send_signal(signal.SIGTSTP)
        time.sleep(0.2)
        self.go()
        self.assertEqual(self.finish(p)[::2], (0, ""))

    def test_internal_error_still_cleans_up(self):
        # Once: guard cleans up itself. Always: it cannot, and the watchdog does.
        code = ("import os, sys; sys.path.insert(0, %r)\n"
                "from orchlib import guard\n"
                "me, real, n = os.getpid(), guard.Tracker.scan, [0]\n"
                "def scan(self):\n"
                "    if os.getpid() == me and os.path.exists(%r):\n"
                "        n[0] += 1\n"
                "        if n[0] == 1 or %%r: raise RuntimeError('made up')\n"
                "    return real(self)\n"
                "guard.Tracker.scan = scan\n"
                "sys.exit(guard.main(sys.argv[1:]))\n" % (BIN, os.path.join(self.tmp, "go")))
        for always in (False, True):
            with self.subTest(always=always):
                p = subprocess.Popen([sys.executable, "-c", code % always, "--report", self.report_file, "--"]
                                     + self.mode("parent"), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                self.see_child()
                self.go()
                rc, _, err = self.finish(p)
                self.assertEqual(rc, 125, err)
                self.assertIn("internal error: RuntimeError: made up", err)
                self.assert_gone()
                self.assertEqual(self.report()["outcome"], "error")
                os.unlink(os.path.join(self.tmp, "go"))

    # -- callers

    def test_reader_of_a_pipe_gets_end_of_file(self):
        """The leftover and the watchdog hold neither guard's output nor another descriptor the caller passed on."""
        read_end, write_end = os.pipe()
        self.addCleanup(os.close, read_end)
        p = self.start(self.mode("leave-session"), pass_fds=(write_end,))
        os.close(write_end)
        self.see_child()
        self.go()
        self.assertEqual(p.wait(20), 122)
        ended = time.monotonic()
        self.assertEqual((p.stdout.read(), os.read(read_end, 1)), (b"", b""))
        self.assertLess(time.monotonic() - ended, 1)

    def test_closed_standard_streams(self):
        """Guard's own pipes must not take the numbers of streams the caller closed."""
        line = '"$@" <&- >&-'
        r = subprocess.run(["/bin/sh", "-c", line, "sh"] + self.argv([sys.executable, "-c", "import time;time.sleep(.5)"]),
                           stderr=subprocess.PIPE)
        self.assertEqual((r.returncode, self.report()["outcome"]), (0, "exit"), r.stderr)

    def test_exit_code_when_nobody_can_read_stderr(self):
        slow = [sys.executable, "-c", "import time;time.sleep(15)"]
        for command, options, code in ((slow, ("--timeout", "0.5"), 124), ([os.path.join(self.tmp, "missing")], (), 127),
                                       (slow, ("--timeout", "x"), 125)):
            argv = self.argv(command, *options)
            with self.subTest(code=code, stderr="closed"):
                self.assertEqual(subprocess.run(["/bin/sh", "-c", '"$@" 2>&-', "sh"] + argv).returncode, code)
                if code != 125:
                    self.assertEqual(self.report()["exit_code"], code)      # the message did not land in the report
            with self.subTest(code=code, stderr="no reader"):
                read_end, write_end = os.pipe()
                os.close(read_end)
                try:
                    self.assertEqual(subprocess.run(argv, stderr=write_end).returncode, code)
                finally:
                    os.close(write_end)

    def test_interrupted_with_stderr_closed_ends_by_the_signal(self):
        p = subprocess.Popen(["/bin/sh", "-c", 'exec "$@" 2>&-', "sh"] + self.argv(self.mode("parent")))
        self.see_child()
        p.send_signal(signal.SIGINT)
        self.assertEqual(p.wait(20), -signal.SIGINT)
        self.assert_gone()

    def test_a_child_the_shell_already_had_is_left_alone(self):
        line = '%s "%s" sleep "%s-child" "%s" >/dev/null 2>&1 & exec "$@"' % (sys.executable, self.payload, self.tag, self.tmp)
        p = subprocess.Popen(["/bin/sh", "-c", line, "sh"] + self.argv(self.mode("wait")), stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE)
        # The shell's own line holds the tag too, until it became guard and the payload.
        before = until(lambda: [pid for pid, l in listed(self.tag + "-child") if 'exec "$@"' not in l])
        self.assertEqual(len(before), 1)
        self.go()
        rc, _, err = self.finish(p)
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual([pid for pid, _ in listed(self.tag + "-child")], before)
        self.assertNotIn(before[0], [x["pid"] for x in self.report()["suspects"]])


class FakeMac(guard.Mac):
    """A made-up process table with macOS's links. Guard is pid 100; processes are Proc entries by pid."""

    def __init__(self):
        self.table, self.order, self.killed, self.on_kill, self.on_place = {}, [], [], None, None
        self.add(100, unique=10, version=10, ppid=90, session=90)

    def add(self, pid, unique, version=None, parent=0, original=0, ppid=1, session=None, group=7, env=()):
        self.table[pid] = dict(key=(unique, version or unique, parent, original), ppid=ppid, session=session or pid,
                               group=group, env=list(env))

    def pids(self):
        return self.order or list(self.table)

    def look(self, pid):
        return self.table[pid]["key"] if pid in self.table else None

    def place(self, pid):
        if self.on_place:
            self.on_place(pid)
        p = self.table.get(pid)
        return p and guard.Place(p["ppid"], p["session"], False, p["group"])

    def environ(self, pid):
        return self.table[pid]["env"] if pid in self.table else []

    def memory(self, pid):
        return 0

    def kill(self, pid, signum):
        self.killed.append(pid)
        del self.table[pid]
        if self.on_kill:
            self.on_kill(pid)


@unittest.skipIf(WINDOWS, "guard refuses on Windows")
class TestTracker(unittest.TestCase):
    def setUp(self):
        self.os = FakeMac()
        self.tracker = guard.Tracker(self.os, 100, b"MARK=1")
        self.os.add(200, unique=20, parent=10, original=10, ppid=100)
        self.tracker.adopt(200)

    def test_reused_pid_is_not_signalled(self):
        self.tracker.scan()
        self.assertEqual(list(self.tracker.alive), [200])
        self.os.add(200, unique=99, ppid=1, session=300)
        self.assertEqual(self.tracker.signal(signal.SIGKILL), set())
        self.assertEqual(self.os.killed, [])
        self.tracker.scan()
        self.assertEqual(self.tracker.alive, {})

    def test_pid_reused_between_two_reads_ties_nobody(self):
        """The environment read belongs to a new process, the identity to the old one."""
        self.os.add(300, unique=30, ppid=1, session=300)

        def swap(pid):
            if pid == 300:
                self.os.add(300, unique=31, ppid=1, session=300, env=[b"MARK=1"])
        self.os.on_place = swap
        self.tracker.scan()
        self.assertNotIn(("unique", 30), self.tracker.names)

    def test_child_listed_before_its_parent(self):
        self.os.add(201, unique=21, parent=20, original=20, ppid=200, session=201)
        self.os.add(202, unique=22, parent=21, original=21, ppid=201, session=202)
        self.os.order = [202, 201, 200, 100]
        self.tracker.scan()
        self.assertEqual(sorted(self.tracker.alive), [200, 201, 202])

    def test_dead_parents_name_still_ties(self):
        self.os.add(201, unique=21, version=21, parent=20, original=20, ppid=200, session=201)
        self.tracker.scan()
        del self.os.table[201]
        self.tracker.scan()
        # reparented and exec'd: only the original parent's version is left
        self.os.add(202, unique=22, version=40, parent=1, original=21, ppid=1, session=202)
        self.tracker.scan()
        self.assertIn(202, self.tracker.alive)

    def test_parent_vanished_during_the_pass_is_looked_at_again(self):
        self.os.add(300, unique=30, parent=29, original=29, ppid=290, session=300)
        self.os.add(301, unique=31, parent=3, original=3, ppid=1, session=301, group=8)
        self.tracker.scan()
        self.assertNotIn(300, self.tracker.alive)
        self.assertEqual((300 in self.tracker.strangers, 301 in self.tracker.strangers), (False, True))
        self.os.table[300]["env"] = [b"MARK=1"]
        self.tracker.scan()
        self.assertIn(300, self.tracker.alive)

    def test_unlinked_orphan_is_a_suspect_and_never_signalled(self):
        self.os.add(300, unique=30, parent=1, original=29, ppid=1)              # same coalition, parent never seen
        self.os.add(301, unique=31, parent=1, original=29, ppid=1, group=8)     # another terminal app
        self.os.add(302, unique=5, parent=1, original=4, ppid=1)                # older than guard
        self.os.add(303, unique=33, parent=9, original=9, ppid=304)             # child of a neighbour …
        self.os.add(304, unique=9, parent=1, original=1, ppid=1)
        self.tracker.scan()
        self.os.table[303].update(ppid=1)                                       # … whose parent ends
        del self.os.table[304]
        self.tracker.scan()
        self.assertEqual(self.tracker.current_suspects(), [300])
        self.tracker.signal(signal.SIGTERM)
        self.tracker.kill_all()
        self.assertEqual(self.os.killed[1:], [])
        self.assertIn(300, self.os.table)

    def test_member_that_keeps_forking_ends_in_an_empty_table(self):
        left = [40]

        def fork(pid):
            if left[0]:
                left[0] -= 1
                n = 40 - left[0]
                self.os.add(200 + n, unique=20 + n, parent=19 + n, original=19 + n, ppid=1, session=200 + n)
        self.os.on_kill = fork
        self.tracker.kill_all()
        self.assertEqual((left, sorted(self.os.table), self.tracker.alive), ([0], [100], {}))

    def test_refused_kill_is_a_survivor(self):
        def refuse(pid, signum):
            raise PermissionError
        self.os.kill = refuse
        with mock.patch.object(guard, "KILL_LIMIT", 0.1):
            self.tracker.kill_all()
        self.assertEqual(list(self.tracker.alive), [200])

    def test_reused_session_number_ties_nobody(self):
        del self.os.table[200]
        with mock.patch.object(guard, "SESSION_EMPTY", 0.01):
            time.sleep(0.02)
            self.tracker.scan()
            self.assertIn(200, self.tracker.sessions)       # one pass proves nothing
            self.tracker.scan()
        self.assertNotIn(200, self.tracker.sessions)
        self.os.add(200, unique=80, parent=3, original=3, ppid=1)
        self.os.add(400, unique=81, parent=80, original=80, ppid=200, session=200)
        self.tracker.scan()
        self.assertEqual(self.tracker.alive, {})

    def older_server(self, leader_gone):
        """A tracker that began while a server (400), its child (401) and a process with a later number than guard's (402:
        guard's shell had it before it became guard) already ran."""
        self.os.add(400, unique=4, session=390 if leader_gone else 400)
        self.os.add(401, unique=5, parent=4, original=4, ppid=400, session=self.os.table[400]["session"])
        self.os.add(402, unique=12, ppid=1, env=[b"MARK=1"])
        command = self.os.table.pop(200)
        self.tracker = guard.Tracker(self.os, 100, b"MARK=1")
        self.os.table[200] = command
        self.tracker.adopt(200)
        return self.os.table[400]["session"]

    def test_worker_of_an_older_server_ties_only_itself_and_what_it_starts(self):
        for leader_gone in (False, True):
            with self.subTest(leader_gone=leader_gone):
                self.setUp()
                session = self.older_server(leader_gone)
                self.os.add(410, unique=41, parent=4, original=4, ppid=400, session=session, env=[b"MARK=1"])
                self.os.add(411, unique=42, parent=4, original=4, ppid=400, session=session)        # not for the command
                self.os.add(412, unique=43, parent=41, original=41, ppid=410, session=session)      # the worker's child
                self.os.add(413, unique=44, parent=41, original=41, ppid=410, session=413)          # … in its own session
                self.os.add(414, unique=45, parent=1, original=39, ppid=1, session=413)             # … and one found only by it
                self.tracker.scan()
                self.tracker.scan()
                self.assertEqual(sorted(self.tracker.alive), [200, 410, 412, 413, 414])
                self.assertNotIn(session, self.tracker.sessions)
                self.tracker.kill_all()
                self.assertEqual(sorted(self.os.killed), [200, 410, 412, 413, 414])

    def test_worker_that_leaves_the_servers_session_does_not_bring_it_along(self):
        session = self.older_server(True)
        self.os.add(410, unique=41, parent=4, original=4, ppid=400, session=410, env=[b"MARK=1"])
        self.os.add(412, unique=43, parent=41, original=41, ppid=410, session=session)      # forked before its setsid
        self.os.add(411, unique=42, parent=4, original=4, ppid=400, session=session)
        for _ in range(3):
            self.tracker.scan()
        self.assertEqual(sorted(self.tracker.alive), [200, 410, 412])

    def test_nothing_older_than_guard_is_ours_by_any_tie(self):
        for tie in ({"parent": 20}, {"original": 20}, {"session": 200}, {"env": [b"MARK=1"]}):
            with self.subTest(tie):
                self.setUp()
                self.older_server(False)
                for pid, unique in ((400, 4), (402, 12)):
                    self.os.add(pid, **dict(dict(unique=unique), **tie))
                self.tracker.scan()
                self.assertEqual(list(self.tracker.alive), [200])
                self.assertNotIn(400, self.tracker.current_suspects())

    def test_session_of_the_command_whose_leader_was_never_seen(self):
        """A dead leader is no hindrance when the member descends from the command."""
        self.os.add(301, unique=31, parent=20, original=20, ppid=200, session=300, env=[b"MARK=1"])
        self.os.add(302, unique=32, parent=1, original=30, ppid=1, session=300)
        self.os.order = [302, 301, 200, 100]
        self.tracker.scan()
        self.assertEqual(sorted(self.tracker.alive), [200, 301, 302])

    def test_stalled_pass_keeps_the_sessions_it_saw(self):
        with mock.patch.object(guard, "SESSION_EMPTY", 0.01):
            self.os.on_place = lambda pid: time.sleep(0.02)
            self.tracker.scan()
            self.tracker.scan()
            self.assertIn(200, self.tracker.sessions)
            del self.os.table[200]
            self.os.add(300, unique=30, parent=1, original=29, ppid=1, session=200)     # reparented, exec'd, parent unseen
            self.tracker.scan()
        self.assertEqual(list(self.tracker.alive), [300])

    def test_watchdog_learns_what_guard_knows(self):
        """Events are applied in order: a session forgotten and seen again is known, one forgotten last is not."""
        other = guard.Tracker(self.os, 100, b"MARK=1")
        self.os.add(201, unique=21, parent=20, original=20, ppid=200, session=201)
        with mock.patch.object(guard, "SESSION_EMPTY", 0.0):
            self.tracker.scan()
            for back in (True, False):
                del self.os.table[201]
                self.tracker.scan()
                self.tracker.scan()
                self.assertNotIn(201, self.tracker.sessions)
                if back:
                    self.os.add(201, unique=22, parent=20, original=20, ppid=200, session=201)
                    self.tracker.scan()
                    self.assertIn(201, self.tracker.sessions)
        for event in json.loads(json.dumps(self.tracker.take_news())):
            other.learn(event)
        self.assertEqual(other.names, self.tracker.names)
        self.assertEqual({s: k[0] for s, k in other.sessions.items()}, {s: k[0] for s, k in self.tracker.sessions.items()})

    def test_child_of_a_suspect_is_a_suspect_too(self):
        for order in ([100, 200, 300, 301, 302], [302, 301, 300, 200, 100]):
            with self.subTest(order):
                self.setUp()
                self.os.add(300, unique=30, parent=1, original=29, ppid=1)
                self.os.add(301, unique=31, parent=30, original=30, ppid=300, session=300)
                self.os.add(302, unique=32, parent=31, original=31, ppid=301, session=300)
                self.os.order = order
                self.tracker.scan()
                self.assertEqual(sorted(self.tracker.current_suspects()), [300, 301, 302])
                self.os.order = []
                del self.os.table[300]
                self.os.table[301].update(ppid=1, key=(31, 50, 1, 30))      # reparented and exec'd
                self.tracker.scan()
                self.assertEqual(sorted(self.tracker.current_suspects()), [301, 302])
                self.tracker.kill_all()
                self.assertEqual(self.os.killed, [200])

    def test_child_is_undecided_while_its_parent_is(self):
        self.os.add(300, unique=30, parent=29, original=29, ppid=290)       # 290 vanished during the pass
        self.os.add(301, unique=31, parent=30, original=30, ppid=300, session=300)
        self.tracker.scan()
        self.assertEqual(self.tracker.current_suspects(), [])
        self.os.table[300].update(ppid=1)
        self.tracker.scan()
        self.assertEqual(sorted(self.tracker.current_suspects()), [300, 301])

    def test_guards_own_session_is_never_ours(self):
        self.os.table[200]["session"] = 90          # between fork and setsid
        self.os.add(301, unique=31, parent=3, original=3, ppid=90, session=90)
        self.tracker.scan()
        self.assertEqual(list(self.tracker.alive), [200])


@unittest.skipIf(WINDOWS, "guard refuses on Windows")
class TestWatchdogPipe(unittest.TestCase):
    """The guard side of the pipe, without a watchdog process."""

    def setUp(self):
        self.read_end, write_end = os.pipe()
        os.set_blocking(write_end, False)
        self.watchdog = guard.Watchdog.__new__(guard.Watchdog)
        self.watchdog.pipe, self.watchdog.backlog, self.watchdog.pid = write_end, b"", os.getpid()    # nobody to wait for
        self.addCleanup(os.close, self.read_end)
        self.events = [["name", ["unique", n], guard.LINE] for n in range(20000)]

    def lines(self, data):
        return [json.loads(line) for line in data.splitlines()]

    def test_every_pass_sends_what_did_not_fit(self):
        run = guard._Run(None, ["x"])
        run.watchdog, run.tracker = self.watchdog, mock.Mock(take_news=mock.Mock(side_effect=[self.events] + [[]] * 1000))
        run._tell_watchdog()
        self.assertTrue(self.watchdog.backlog)
        data = b""
        while self.watchdog.backlog:
            data += os.read(self.read_end, 1 << 20)
            run._tell_watchdog()
        os.close(self.watchdog.pipe)
        while True:
            more = os.read(self.read_end, 1 << 20)
            if not more:
                break
            data += more
        self.assertEqual(self.lines(data), self.events)

    def test_take_over_sends_the_rest_first(self):
        got = []

        def read():
            while True:
                data = os.read(self.read_end, 65536)
                if not data:
                    return
                got.append(data)
        self.watchdog.tell(self.events)
        self.assertTrue(self.watchdog.backlog)
        reader = threading.Thread(target=read)
        reader.start()
        self.watchdog.take_over()
        reader.join(10)
        self.assertEqual(self.lines(b"".join(got)), self.events)

    def test_take_over_does_not_wait_for_a_stuck_watchdog(self):
        self.watchdog.tell(self.events)
        started = time.monotonic()
        with mock.patch.object(guard, "HAND_OVER", 0.1):
            self.watchdog.take_over()
        self.assertLess(time.monotonic() - started, 2)


class TestGuardWithoutAPlatform(unittest.TestCase):
    def test_refuses_elsewhere_before_anything_starts(self):
        said = []
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(guard.sys, "platform", "win32"), \
                mock.patch.object(guard, "_Run") as run, mock.patch.object(guard, "_say", said.append):
            path = os.path.join(tmp, "report")
            self.assertEqual(cli.main(["guard", "--report", path, "--", "x"]), 125)
            self.assertFalse(os.path.exists(path))
        run.assert_not_called()
        self.assertIn("macOS and Linux only", said[0])

    def test_listed_as_a_command(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["commands"]), 0)
        self.assertIn("guard", out.getvalue().split())


if __name__ == "__main__":
    unittest.main()
