"""orch guard: run a command under a time and a memory limit, and end every process it started.

Three parts. A reader per platform (Mac, Linux) answers questions about one process id. The Tracker decides from those
answers which processes belong to the command, and stops them. `_run` is the loop: start, scan every 50 ms, stop, report.

Membership is one rule, the same in guard and in its watchdog:
- Nothing that ran before guard began is ever ours, whatever ties it to the command.
- Newer processes are ours by a tie to one already known: its parent, its original parent or its session (LINE, when
  that chain leads back to the command), or by this run's random environment variable (BORROWED, also for everything
  tied to such a process). A server that already ran may start a worker with the command's environment: the worker is
  ours, the server's session is not.
- So a session becomes ours only when the command's processes created it: a LINE process is in it, or a member of
  either kind leads it. It stays ours after its leader ended, until two passes and SESSION_EMPTY went by with no
  member in it, because its number can be reused then.
Names of processes are never compared. A number the system reuses is told apart by an identity that is never reused,
read again right before each signal.

A watchdog (a forked copy of guard in its own session) hears of every new member through a pipe. When the pipe closes
without "done", guard was killed, and the watchdog does the cleanup.

cli.main calls `main` before it builds the parser: guard owns its exit codes, and the command after `--` is not parsed.
"""
import argparse
import collections
import ctypes
import json
import math
import os
import re
import select
import signal
import struct
import subprocess
import sys
import time

EXIT_LEFTOVERS = 122
EXIT_MEMORY = 123
EXIT_TIMEOUT = 124
EXIT_GUARD = 125        # guard could not run
EXIT_NOT_RUNNABLE = 126
EXIT_NOT_FOUND = 127

MIB = 1 << 20
SCAN_EVERY = 0.05       # seconds between two passes over the process table
GRACE = 1.0             # what still runs after the command ended may finish by itself for this long
POLITE = 2.0            # between SIGTERM and SIGKILL
KILL_LIMIT = 10.0       # then the rest is reported as survivors
WATCHDOG_SETTLE = 0.5   # the watchdog scans at least this long: guard may have died while it was starting the command
SESSION_EMPTY = 1.0     # a session nobody was seen in for this long (and two passes) is forgotten
HAND_OVER = 1.0         # for what the watchdog's pipe had no room for, when guard cannot clean up itself

LINE, BORROWED = 2, 1   # how a process is tied to the command, see above; the stronger tie wins

DEFAULT_TIMEOUT = "10m"
DEFAULT_MEM = 4 << 30   # or half the RAM, whichever is smaller

DESCRIPTION = """\
Run COMMAND under a time limit and a memory limit. When it ends, for any reason, every process it started is ended
too. Its input, output and arguments are passed on unchanged. macOS and Linux only; on Windows guard refuses (125)."""

EPILOG = """\
exit codes:
  the command's own code, or 128+N when it died of signal N
  122  the command returned 0 but left processes running after 1 s; they were killed
  123  memory limit: everything was killed at once
  124  time limit: everything got SIGTERM, and SIGKILL 2 s later
  125  guard could not run (wrong arguments, unsupported platform, internal error)
  126  the command cannot be run          127  the command was not found
  Ctrl-C, SIGTERM, SIGQUIT and SIGHUP stop everything as the time limit does (a second one skips the 2 s); guard then
  ends by that same signal. A command can return these numbers itself: --report has the exact outcome.

report (one JSON object):
  outcome (exit, timeout, memory, interrupted, error), exit_code (guard's), command_exit (null when guard stopped the
  command or a signal ended it), command_signal (the signal the command died of by itself), seconds, peak_mb,
  timeout_s, mem_limit_mb, and leftovers, survivors, suspects: lists of {pid, path}

limits:
  - macOS: a process that detaches completely (double fork, new session) within one 50 ms scan and whose environment
    cannot be read (an Apple system program) or was cleared cannot be proved to belong to the command. It and what it
    starts are named as possible leftovers, not killed.
  - Memory is measured every 50 ms, so a fast writer passes the limit before it is seen: allow about 0.5 GB per
    busy core above it.
  - Processes that another service starts for the command (Docker, launchd, `open`) are not its descendants. Guard
    ends one only when it was given the command's environment, as a worker of a build server may be; it does not see
    the others. What ran before guard began, such as that server, is never touched."""


class CannotRun(Exception):
    """Guard itself cannot do its work here: exit 125."""


# -- arguments -----------------------------------------------------------------------------------

class _Parser(argparse.ArgumentParser):
    def error(self, message):
        _say("%s (see orch guard --help)" % message)
        sys.exit(EXIT_GUARD)


def _seconds(text):
    m = re.match(r"([0-9]+(?:\.[0-9]+)?)([smh]?)\Z", text)
    value = float(m.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600}[m.group(2)] if m else 0
    if not 0 < value < math.inf:
        raise argparse.ArgumentTypeError("%r is not a time above zero such as 90s, 10m or 2h" % text)
    return value


def _bytes(text):
    m = re.match(r"([0-9]+(?:\.[0-9]+)?)([MG])\Z", text)
    value = float(m.group(1)) * {"M": MIB, "G": 1 << 30}[m.group(2)] if m else 0
    if not 1 <= value < math.inf:
        raise argparse.ArgumentTypeError("%r is not a size above zero such as 500M or 4G" % text)
    return int(value)


def _default_mem():
    try:
        return min(DEFAULT_MEM, os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") // 2)
    except (AttributeError, OSError, ValueError):
        return DEFAULT_MEM


def _parse(argv):
    """(options, command). Everything after the first `--` is the command, untouched."""
    cut = argv.index("--") if "--" in argv else len(argv)
    p = _Parser(prog="orch guard", usage="orch guard [--timeout 10m] [--mem 4G] [--report FILE] -- COMMAND [ARG...]",
                description=DESCRIPTION, epilog=EPILOG, allow_abbrev=False,
                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--timeout", type=_seconds, default=DEFAULT_TIMEOUT, metavar="TIME",
                   help="time limit: seconds, or 90s, 10m, 2h (default: 10m)")
    p.add_argument("--mem", type=_bytes, default=None, metavar="SIZE",
                   help="memory limit for all processes together: 500M, 4G (default: 4G or half the RAM, whichever is smaller)")
    p.add_argument("--report", default=None, metavar="FILE", help="write the outcome to FILE as JSON")
    p.add_argument("-t", "--task", default=None, metavar="TASK", help="accepted and ignored")
    options, rest = p.parse_known_args(argv[:cut])
    if rest:
        p.error("unexpected argument %r: put -- before the command" % rest[0])
    command = argv[cut + 1:]
    if not command:
        p.error("no command given: orch guard [options] -- COMMAND [ARG...]")
    if options.mem is None:
        options.mem = _default_mem()
    return options, command


# -- readers: one process at a time --------------------------------------------------------------

Place = collections.namedtuple("Place", "parent session zombie group")  # group: macOS coalition id, else None


class Reader:
    """What both platforms share. `look` gives a key: a tuple that changes when anything about the links can have
    changed. `ident`, `names` (what a child can name as its parent), `links` (what this one names) come from the key."""

    adopter = 1             # the process id that orphans are handed to

    def kill(self, pid, signum):
        os.kill(pid, signum)

    def reap(self, pid):
        try:
            os.waitpid(pid, os.WNOHANG)
        except OSError:
            pass


class Mac(Reader):
    """libproc. The key is (unique id, version, parent's unique id, original parent's version). The unique id is never
    reused and grows with every process; the version is new at each exec. After the parent died and the process called
    exec, only the original parent's version still names the parent."""

    UNIQUE, SHORT, COALITION = 17, 13, 20   # proc_pidinfo flavors: PROC_PIDUNIQIDENTIFIERINFO, …T_SHORTBSDINFO, …COALITIONINFO
    ZOMBIE = 5                              # SZOMB

    def __init__(self):
        self.lib = ctypes.CDLL(None, use_errno=True)
        self.args = ctypes.create_string_buffer(MIB)

    def _info(self, pid, flavor, size, arg):
        buf = ctypes.create_string_buffer(size)
        got = self.lib.proc_pidinfo(pid, flavor, ctypes.c_uint64(arg), buf, size)
        return buf.raw if got == size else None

    def pids(self):
        room = self.lib.proc_listallpids(None, 0) + 64
        while True:
            buf = (ctypes.c_int * room)()
            n = self.lib.proc_listallpids(buf, ctypes.sizeof(buf))
            if n <= 0:
                raise CannotRun("cannot list processes")
            if n < room:
                return buf[:n]
            room *= 2

    def look(self, pid):
        raw = self._info(pid, self.UNIQUE, 56, 1)      # 1: a zombie answers too
        if raw is None:
            return None
        unique, parent, version, original = struct.unpack_from("QQii", raw, 16)
        return unique, version, parent, original

    def ident(self, key):
        return key[:1]

    def names(self, key):
        return ("unique", key[0]), ("version", key[1])

    def links(self, pid, key):
        return ("unique", key[2]), ("version", key[3])

    def guard_names(self, pid, key):
        """(names by which a child of guard is known, names of children it had before)."""
        # Only the version: a child the shell had before it exec'd guard names the same unique id.
        return (("version", key[1]),), ()

    def started_after(self, key, guard_key):
        return key[0] > guard_key[0]

    def place(self, pid):
        raw = self._info(pid, self.SHORT, 64, 1)
        if raw is None:
            return None
        parent, _, status = struct.unpack_from("III", raw, 4)
        group = self._info(pid, self.COALITION, 40, 0)
        return Place(parent, _session(pid), status == self.ZOMBIE, struct.unpack_from("Q", group)[0] if group else None)

    def memory(self, pid):
        buf = ctypes.create_string_buffer(512)
        if self.lib.proc_pid_rusage(pid, 0, buf):
            return 0
        return struct.unpack_from("Q", buf, 72)[0]     # ri_phys_footprint: also counts compressed pages

    def environ(self, pid):
        mib = (ctypes.c_int * 3)(1, 49, pid)           # CTL_KERN, KERN_PROCARGS2
        size = ctypes.c_size_t(len(self.args))
        if self.lib.sysctl(mib, 3, self.args, ctypes.byref(size), None, ctypes.c_size_t(0)) or size.value < 4:
            return []
        raw = ctypes.string_at(self.args, size.value)  # argc, program path, padding, argc arguments, environment
        argc = struct.unpack_from("i", raw)[0]
        return raw[4:].partition(b"\0")[2].lstrip(b"\0").split(b"\0")[max(argc, 0):]

    def path(self, pid):
        buf = ctypes.create_string_buffer(4096)
        n = self.lib.proc_pidpath(pid, buf, 4096)
        return os.fsdecode(buf.raw[:n]) if n > 0 else "?"


class Linux(Reader):
    """/proc. The key is (pid, start time, parent pid, where its arguments and environment lie in memory). The last part
    changes at exec: a process seen between fork and exec still shows its parent's environment. Guard becomes the reaper of all its descendants, so an orphan
    is always handed to guard and stays linked."""

    def __init__(self):
        if ctypes.CDLL(None).prctl(36, 1, 0, 0, 0):    # PR_SET_CHILD_SUBREAPER
            raise CannotRun("cannot take over orphaned processes (prctl)")
        self.adopter = os.getpid()

    def pids(self):
        return [int(d) for d in os.listdir("/proc") if d.isdigit()]

    def _stat(self, pid):
        try:
            with open("/proc/%d/stat" % pid, "rb") as fh:
                return fh.read().rpartition(b")")[2].split() or None    # after the name: state, parent, …
        except OSError:
            return None

    def look(self, pid):
        f = self._stat(pid)
        return f and (pid, int(f[19]), int(f[1]), tuple(f[45:49]))     # arg_start, arg_end, env_start, env_end

    def ident(self, key):
        return key[:2]

    def names(self, key):
        return (("process", key[0], key[1]),)

    def links(self, pid, key):
        # The parent is known by number only. It was alive while its start time was read when the child still has it.
        parent = self._stat(key[2])
        now = self.look(pid)
        if parent is None or now is None or now[:3] != key[:3]:
            return ()
        return (("process", key[2], int(parent[19])),)

    def guard_names(self, pid, key):
        # Children the shell had before it exec'd guard are guard's by number, and so are their orphans later. Then
        # being guard's child proves nothing.
        earlier = [self.names(k) for k in map(self.look, self.pids()) if k and k[2] == pid]
        return (() if earlier else self.names(key)), [name for names in earlier for name in names]

    def started_after(self, key, guard_key):
        return key[1] >= guard_key[1]

    def place(self, pid):
        f = self._stat(pid)
        # A main thread that ended while others run also reads Z; that process is alive.
        return f and Place(int(f[1]), int(f[3]), f[0] in (b"Z", b"X") and int(f[17]) <= 1, None)

    def memory(self, pid):
        total = 0
        try:
            with open("/proc/%d/status" % pid, "rb") as fh:
                for line in fh:
                    if line.startswith((b"RssAnon:", b"RssShmem:", b"VmSwap:")):
                        total += int(line.split()[1]) << 10
        except OSError:
            pass
        return total

    def environ(self, pid):
        try:
            with open("/proc/%d/environ" % pid, "rb") as fh:
                return fh.read().split(b"\0")
        except OSError:
            return []

    def path(self, pid):
        try:
            return os.readlink("/proc/%d/exe" % pid)
        except OSError:
            return "?"


def _session(pid):
    try:
        return os.getsid(pid)
    except OSError:
        return None


# -- the tracker ---------------------------------------------------------------------------------

class Tracker:
    """Knows which processes belong to the command. `names` and `sessions` outlive the members: a dead parent's name
    is what ties its children to us."""

    def __init__(self, reader, guard_pid, variable):
        self.reader = reader
        self.variable = variable                # b"NAME=value" of this run
        self.guard_key = reader.look(guard_pid)
        place = reader.place(guard_pid)
        if self.guard_key is None or place is None:
            raise CannotRun("cannot read process information")
        # What runs now. The start order alone is not enough: a shell that became guard by exec had children before.
        self.older = {reader.ident(key) for key in map(reader.look, reader.pids()) if key}
        self.guard_session = place.session      # never a session of ours: a child has it until it calls setsid
        self.group = place.group
        self.exclude = {guard_pid}
        names, earlier = reader.guard_names(guard_pid, self.guard_key)
        self.names = {name: LINE for name in names}
        self.sessions = {}                      # session id -> [tie, when a member was last seen in it, passes without one]
        self.alive = {}                         # pid -> ident of the members found by the last pass
        self.root = None
        self.now = time.monotonic()             # the start of the pass
        self.strangers = {}                     # pid -> key of processes that need no second look
        self.neighbours = set(earlier)          # names of strangers in guard's coalition: they and their orphans are no suspects
        self.suspects = {}                      # pid -> ident
        self.suspected = set()                  # names of suspects, kept after they ended: their children are suspects too
        self.news = []                          # not yet told to the watchdog, in order: ("name" | "session" | "gone", which, tie)

    def adopt(self, pid):
        """The command itself, just started in its own session and not yet waited for."""
        self.root = pid
        self.now = time.monotonic()
        self._add_session(pid, LINE)
        key = self.reader.look(pid)
        if key:
            self._add_names(key, LINE)

    def take_news(self):
        news, self.news = self.news, []
        return news

    def learn(self, event):
        """The watchdog's side of take_news: one event, in the order they happened."""
        what, which, tie = event
        if what == "name":
            self.names[tuple(which)] = tie
        elif what == "session":
            self.sessions[which] = [tie, self.now, 0]
        else:
            self.sessions.pop(which, None)

    def take_charge(self):
        """The watchdog starts to scan: no session is out of date yet."""
        now = time.monotonic()
        for known in self.sessions.values():
            known[1:] = now, 0

    def _add_names(self, key, tie):
        for name in self.reader.names(key):
            if self.names.get(name, 0) < tie:
                self.names[name] = tie
                self.news.append(("name", name, tie))

    def _add_session(self, session, tie):
        known = self.sessions.get(session)
        if known is None or known[0] < tie:
            self.news.append(("session", session, tie))
            self.strangers.clear()              # one of them may be in it
        else:
            tie = known[0]
        self.sessions[session] = [tie, self.now, 0]

    def _same(self, pid, ident):
        key = self.reader.look(pid)
        return key is not None and self.reader.ident(key) == ident

    def scan(self):
        """One pass over the process table. True when it found no member and the pass before found none either."""
        reader, seen, todo = self.reader, set(), []
        self.now = time.monotonic()             # read once: a pass that stalls must not outdate what it saw itself
        for pid in reader.pids():
            if pid <= 1 or pid in self.exclude:
                continue
            key = reader.look(pid)
            if key is None:
                continue
            seen.add(pid)
            if self.strangers.get(pid) != key:
                todo.append(_Candidate(reader, pid, key))
        alive, ask_environment = {}, False
        while True:                             # a child can come before its parent in the list
            rest = []
            for c in todo:
                tie = self._tie(c, ask_environment)
                if tie:
                    self._take(c, tie, alive)
                else:
                    rest.append(c)
            grew, todo = len(rest) < len(todo), rest
            if ask_environment and not grew:
                break
            ask_environment = not grew          # only when no better tie is left to find
        self._set_aside(todo, seen)
        for session, known in list(self.sessions.items()):
            if known[1] == self.now:
                continue
            known[2] += 1                       # one pass can miss a process that was forked while the list was read
            if known[2] >= 2 and self.now - known[1] > SESSION_EMPTY:
                del self.sessions[session]
                self.news.append(("gone", session, 0))
        quiet = not alive and not self.alive
        self.alive = alive
        return quiet

    def _tie(self, c, ask_environment):
        """LINE, BORROWED or 0: how this process is tied to the command."""
        ident = self.reader.ident(c.key)
        if ident in self.older or not self.reader.started_after(c.key, self.guard_key):
            return 0
        tie = max(self.names.get(n, 0) for n in self.reader.names(c.key) + c.links())
        place = c.place() if tie < LINE else None
        if place is None:
            return tie
        other = self.sessions[place.session][0] if place.session in self.sessions else 0
        if ask_environment and not tie and not other and c.carries(self.variable):
            other = BORROWED
        if other > tie and self._same(c.pid, ident):    # the number was not reused between the reads
            return other
        return tie

    def _take(self, c, tie, alive):
        ident = self.reader.ident(c.key)
        old = self.strangers.pop(c.pid, None)
        if old and self.reader.ident(old) == ident:
            self.strangers.clear()              # its children were set aside with it
        self._add_names(c.key, tie)
        place = self.reader.place(c.pid)
        if place is None or not self._same(c.pid, ident):
            return
        if place.session and place.session != self.guard_session:
            if tie == LINE or place.session == c.pid:
                self._add_session(place.session, tie)
            elif place.session in self.sessions:
                self._add_session(place.session, self.sessions[place.session][0])   # a member was seen in it
        if not place.zombie:
            alive[c.pid] = ident
        elif place.parent == os.getpid() and c.pid != self.root:    # Linux: an orphan handed to guard. Popen waits for the root.
            self.reader.reap(c.pid)

    def _set_aside(self, rest, seen):
        """The processes of this pass that are not ours: suspects, neighbours, and those to look at again."""
        # Undecided: the process or its parent vanished during the pass, or its parent is undecided itself.
        undecided, grew = {c.pid for c in rest if c.place() is None}, True
        rest = [c for c in rest if c.pid not in undecided]
        while grew:                             # both suspicion and doubt pass from parent to child
            later = []
            for c in rest:
                parent = c.place().parent
                if self._is_suspect(c):
                    self.suspects[c.pid] = self.reader.ident(c.key)
                    self.suspected.update(self.reader.names(c.key))
                    self.strangers[c.pid] = c.key
                elif parent > 1 and (parent not in seen or parent in undecided):
                    undecided.add(c.pid)
                else:
                    later.append(c)
            grew, rest = len(later) < len(rest), later
        for c in rest:
            if c.place().group is not None and c.place().group == self.group:
                self.neighbours.update(self.reader.names(c.key))
            self.strangers[c.pid] = c.key

    def _is_suspect(self, c):
        """Newer than guard, in its coalition, and an orphan of an unknown parent or tied to a suspect."""
        place, names = c.place(), self.reader.names(c.key) + c.links()
        return (place.group == self.group and self.reader.started_after(c.key, self.guard_key)
                and self.reader.ident(c.key) not in self.older
                and not any(n in self.neighbours for n in names)
                and (place.parent == self.reader.adopter or any(n in self.suspected for n in names)))

    def current_suspects(self):
        """The suspects that still run and did not turn out to be ours."""
        found = []
        for pid, ident in self.suspects.items():
            key, place = self.reader.look(pid), self.reader.place(pid)
            if (key and place and not place.zombie and self.reader.ident(key) == ident
                    and not any(n in self.names for n in self.reader.names(key))):
                found.append(pid)
        return found

    def memory(self):
        return sum(self.reader.memory(pid) for pid in self.alive)

    def signal(self, signum, skip=()):
        """Send to every member of the last pass whose number still belongs to it. Returns the idents reached."""
        reached = set()
        for pid, ident in self.alive.items():
            if pid > 1 and ident not in skip and self._same(pid, ident):
                try:
                    self.reader.kill(pid, signum)
                except OSError:
                    continue
                reached.add(ident)
        return reached

    def kill_all(self, settle=0.0, after_pass=None):
        """SIGKILL until two passes in a row are empty, at most KILL_LIMIT. What is left in `alive` survived."""
        start, quiet = time.monotonic(), 0
        while time.monotonic() - start < KILL_LIMIT:
            quiet = quiet + 1 if self.scan() else 0
            if after_pass:
                after_pass()
            if quiet >= 2 and time.monotonic() - start >= settle:
                return
            self.signal(signal.SIGKILL)
            time.sleep(0.002)


class _Candidate:
    """A process of one pass that is not known yet; each question is asked once."""

    def __init__(self, reader, pid, key):
        self.reader, self.pid, self.key = reader, pid, key
        self._links = self._place = self._carries = None

    def links(self):
        if self._links is None:
            self._links = self.reader.links(self.pid, self.key)
        return self._links

    def place(self):
        if self._place is None:
            self._place = self.reader.place(self.pid) or False
        return self._place or None

    def carries(self, variable):
        if self._carries is None:
            self._carries = variable in self.reader.environ(self.pid)
        return self._carries


# -- the watchdog --------------------------------------------------------------------------------

class Watchdog:
    def __init__(self, tracker):
        read_end, self.pipe = os.pipe()
        self.backlog = b""
        self.pid = os.fork()
        if self.pid == 0:
            try:
                _watch(tracker, read_end)
            finally:
                os._exit(0)
        os.close(read_end)
        os.set_blocking(self.pipe, False)       # a stuck watchdog must not stop guard

    def tell(self, messages):
        """One line each: when guard dies halfway, the watchdog still has the lines before. Call it also without
        news: it sends what the pipe had no room for the last time."""
        self.backlog += b"".join(json.dumps(m).encode() + b"\n" for m in messages)
        self._flush()

    def _flush(self):
        try:
            while self.backlog:
                self.backlog = self.backlog[os.write(self.pipe, self.backlog):]
        except BlockingIOError:
            pass
        except OSError:                         # the watchdog is gone; guard itself still cleans up
            self.backlog = b""

    def dismiss(self):
        """Everything is cleaned up: say so and wait for its end."""
        self.tell(["done"])
        if not self._wait(1.0):
            os.kill(self.pid, signal.SIGKILL)   # our own child, not waited for: the number is still its own
            self._wait(1.0)

    def take_over(self):
        """Guard could not clean up: let the watchdog do it."""
        end = time.monotonic() + HAND_OVER
        self._flush()
        while self.backlog and time.monotonic() < end:
            time.sleep(0.002)
            self._flush()
        os.close(self.pipe)
        self.pipe = None
        self._wait(KILL_LIMIT + 1)

    def _wait(self, seconds):
        end = time.monotonic() + seconds
        while True:
            if self.pipe is not None:
                self._flush()
            try:
                if os.waitpid(self.pid, os.WNOHANG)[0]:
                    return True
            except OSError:
                return True
            if time.monotonic() > end:
                return False
            time.sleep(0.002)


def _watch(tracker, read_end):
    signal.set_wakeup_fd(-1)
    for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT, signal.SIGTSTP):
        signal.signal(signum, signal.SIG_IGN)
    os.setsid()
    tracker.exclude.add(os.getpid())
    null = _open_null()
    for fd in (0, 1, 2):
        os.dup2(null, fd)
    # Also every descriptor guard was started with: a caller may read one of them to its end.
    for fd in [int(name) for name in os.listdir("/dev/fd") if name.isdigit()]:
        if fd > 2 and fd != read_end:
            try:
                os.close(fd)
            except OSError:
                pass
    buf = b""
    while True:
        data = os.read(read_end, 65536)
        if not data:
            break
        lines = (buf + data).split(b"\n")
        buf = lines.pop()
        for line in lines:
            message = json.loads(line)
            if message == "done":
                return
            tracker.learn(message)
    tracker.take_charge()
    tracker.kill_all(settle=WATCHDOG_SETTLE)


# -- the run -------------------------------------------------------------------------------------

class _Signals:
    """Signals sent to guard. Handlers, never SIG_IGN: the command must start with default handling, and an ignored
    signal stays ignored across exec."""

    STOP = ("SIGINT", "SIGTERM", "SIGQUIT", "SIGHUP")

    def __init__(self):
        self.got = []
        self.wake, wake_write = os.pipe()
        os.set_blocking(self.wake, False)
        os.set_blocking(wake_write, False)
        nohup = signal.getsignal(signal.SIGHUP) == signal.SIG_IGN
        self.stop = [getattr(signal, n) for n in self.STOP if not (nohup and n == "SIGHUP")]
        signal.set_wakeup_fd(wake_write, warn_on_full_buffer=False)
        for signum in self.stop:
            signal.signal(signum, lambda n, frame: self.got.append(n))
        for signum in (signal.SIGTSTP, signal.SIGCHLD):     # stopped by Ctrl-Z, guard would leave the command unwatched
            signal.signal(signum, lambda n, frame: None)
        for signum in signal.valid_signals():               # Popen itself restores SIGPIPE and SIGXFSZ
            if signum not in (signal.SIGHUP, signal.SIGPIPE, signal.SIGXFSZ) and signal.getsignal(signum) == signal.SIG_IGN:
                signal.signal(signum, signal.SIG_DFL)
        signal.pthread_sigmask(signal.SIG_SETMASK, ())

    def pause(self, seconds):
        """Sleep, or less when a signal arrives (SIGCHLD too)."""
        if select.select([self.wake], [], [], max(seconds, 0))[0]:
            try:
                os.read(self.wake, 4096)
            except BlockingIOError:
                pass

    def restore(self):
        for signum in self.stop:
            signal.signal(signum, signal.SIG_DFL)


class _Run:
    def __init__(self, options, command):
        self.options, self.command = options, command
        self.outcome, self.code, self.error = "exit", EXIT_GUARD, None
        self.process = self.command_status = None   # command_status: only when it ended by itself
        self.peak = 0
        self.started = time.monotonic()
        self.seconds = 0.0
        self.leftovers, self.survivors, self.suspects = {}, {}, {}

    def go(self):
        """Start, watch, clean up. Fills in the results; the caller reports them."""
        signals = self.signals = _Signals()
        reader = Mac() if sys.platform == "darwin" else Linux()
        self.path = reader.path
        variable = "ORCH_GUARD_" + os.urandom(8).hex()
        tracker = self.tracker = Tracker(reader, os.getpid(), variable.encode() + b"=1")
        if reader.memory(os.getpid()) <= 0:
            raise CannotRun("cannot read the memory use of a process")
        watchdog = self.watchdog = Watchdog(tracker)
        tracker.exclude.add(watchdog.pid)
        try:
            self.started = time.monotonic()
            if self._start(dict(os.environ, **{variable: "1"})):
                self.outcome = self._watch_command()
                if self.outcome in ("timeout", "interrupted"):
                    self._ask_to_stop()
        except Exception as exc:
            self.outcome, self.error = "error", "internal error: %s: %s" % (type(exc).__name__, exc)
        finally:
            self._clean_up()
        self.seconds = time.monotonic() - self.started
        signals.restore()       # from here a signal ends guard directly; nothing is left to clean up
        if signals.got and self.outcome != "error":
            self.outcome = "interrupted"
        self.code = self._exit_code()

    def _start(self, env):
        try:
            # close_fds=False: descriptors the caller passed on are for the command. Guard's own close at exec.
            self.process = subprocess.Popen(self.command, env=env, start_new_session=True, close_fds=False)
        except (OSError, ValueError) as exc:
            self.outcome = "error"
            if getattr(exc, "filename", None) is None:      # not the exec: no process could be made
                self.error = "cannot start a process: %s" % exc
            else:
                self.code = EXIT_NOT_FOUND if isinstance(exc, FileNotFoundError) else EXIT_NOT_RUNNABLE
                self.error = "cannot run %s: %s" % (self.command[0], exc.strerror)
            return False
        self.tracker.adopt(self.process.pid)
        self._tell_watchdog()
        return True

    def _tell_watchdog(self):
        self.watchdog.tell(self.tracker.take_news())

    def _scan(self):
        quiet = self.tracker.scan()
        self._tell_watchdog()
        self.peak = max(self.peak, self.tracker.memory())
        return quiet

    def _watch_command(self):
        """Until the command ends or has to be stopped: the outcome."""
        while True:
            due = time.monotonic() + SCAN_EVERY
            status = self.process.poll()
            self._scan()
            if status is not None:
                self.command_status = status
            if self.peak > self.options.mem:
                return "memory"
            if self.signals.got:
                return "interrupted"
            if status is not None:
                return self._wait_for_leftovers()
            if time.monotonic() - self.started >= self.options.timeout:
                return "timeout"
            while not self.signals.got and self.process.poll() is None and time.monotonic() < due:
                self.signals.pause(due - time.monotonic())

    def _wait_for_leftovers(self):
        end, quiet, outcome = time.monotonic() + GRACE, 0, "exit"
        while quiet < 2 and time.monotonic() < end and outcome == "exit":
            time.sleep(0.02 if self.tracker.alive else 0.002)
            quiet = quiet + 1 if self._scan() else 0
            if self.peak > self.options.mem:
                outcome = "memory"
            elif self.signals.got:
                outcome = "interrupted"
        return outcome

    def _after_kill_pass(self):
        self._tell_watchdog()
        if self.command_status is not None:     # it had ended by itself, so what still ran is a leftover
            for pid in self.tracker.alive:
                if pid not in self.leftovers:
                    self.leftovers[pid] = self.path(pid)

    def _ask_to_stop(self):
        told, quiet, signals = set(), 0, len(self.signals.got)
        end = time.monotonic() + POLITE
        while quiet < 2 and time.monotonic() < end:
            told |= self.tracker.signal(signal.SIGTERM, skip=told)
            self.signals.pause(min(SCAN_EVERY, end - time.monotonic()))
            self.process.poll()
            quiet = quiet + 1 if self._scan() else 0
            if len(self.signals.got) > signals or self.peak > self.options.mem:
                return

    def _clean_up(self):
        try:
            if self.process is not None:
                self.tracker.kill_all(after_pass=self._after_kill_pass)
                self.survivors = {pid: self.path(pid) for pid in self.tracker.alive}
                self.suspects = {pid: self.path(pid) for pid in self.tracker.current_suspects()}
                try:
                    self.process.wait(0 if self.survivors else 2)
                except subprocess.TimeoutExpired:
                    pass
        except Exception as exc:
            if self.process is not None and self.process.poll() is None:
                self.process.kill()
            self.watchdog.take_over()
            self.outcome, self.error = "error", self.error or "internal error: %s: %s" % (type(exc).__name__, exc)
            self.code = EXIT_GUARD
        else:
            self.watchdog.dismiss()

    def _exit_code(self):
        if self.outcome == "interrupted":
            return 128 + self.signals.got[0]
        if self.outcome == "error":
            return self.code
        if self.outcome != "exit":
            return {"timeout": EXIT_TIMEOUT, "memory": EXIT_MEMORY}[self.outcome]
        if self.command_status < 0:
            return 128 - self.command_status
        return self.command_status or (EXIT_LEFTOVERS if self.leftovers else 0)

    # -- telling the caller

    def report(self):
        status = self.command_status
        return {"outcome": self.outcome, "exit_code": self.code,
                "command_exit": status if status is not None and status >= 0 else None,
                "command_signal": -status if status is not None and status < 0 else None,
                "seconds": round(self.seconds, 3), "peak_mb": round(self.peak / MIB, 1),
                "timeout_s": self.options.timeout, "mem_limit_mb": round(self.options.mem / MIB, 1),
                "leftovers": _listed(self.leftovers), "survivors": _listed(self.survivors),
                "suspects": _listed(self.suspects)}

    def say(self):
        peak = "peak memory %d MB" % math.ceil(self.peak / MIB)
        if self.outcome == "error":
            _say(self.error)
        elif self.outcome == "timeout":
            _say("time limit of %gs reached, the command was stopped (%s); --timeout changes the limit"
                 % (self.options.timeout, peak))
        elif self.outcome == "memory":
            _say("memory limit of %d MB passed after %.1fs, the command was killed (%s); --mem changes the limit"
                 % (self.options.mem // MIB, self.seconds, peak))
        elif self.outcome == "interrupted":
            _say("interrupted by %s after %.1fs, the command was stopped"
                 % (signal.Signals(self.signals.got[0]).name, self.seconds))
        elif self.leftovers:
            _say("the command ended (%s) but left processes running, which were killed: %d"
                 % ("signal %d" % -self.command_status if self.command_status < 0 else "exit %d" % self.command_status,
                    len(self.leftovers)))
        for title, found in (("left running, killed", {p: v for p, v in self.leftovers.items() if p not in self.survivors}),
                             ("could not be killed", self.survivors),
                             ("possible leftover, not killed because it may not belong to the command", self.suspects)):
            for pid, path in found.items():
                _say("%s: pid %d %s" % (title, pid, path))


def _listed(found):
    return [{"pid": pid, "path": path} for pid, path in found.items()]


def _say(text):
    # Not sys.stderr: it is None when the caller closed it, and text it cannot write makes Python exit with 120.
    try:
        os.write(2, ("orch guard: %s\n" % text).encode("utf-8", "backslashreplace"))
    except OSError:                     # nobody listens; the exit code still tells
        pass


def _open_null():
    return os.open(os.devnull, os.O_RDWR | getattr(os, "O_BINARY", 0))


def _fill_standard_streams():
    """Take the numbers of standard streams the caller closed, so that no file or pipe of ours gets one."""
    fd = 0
    while fd <= 2:
        fd = _open_null()
    os.close(fd)


def main(argv):
    options, command = _parse(list(argv))
    if sys.platform != "darwin" and not sys.platform.startswith("linux"):
        _say("runs on macOS and Linux only; nothing was started")
        return EXIT_GUARD
    try:
        _fill_standard_streams()
    except OSError as exc:
        _say("cannot open %s: %s" % (os.devnull, exc))
        return EXIT_GUARD
    report = None
    if options.report is not None:
        try:
            report = open(options.report, "w", encoding="utf-8", newline="\n")
        except (OSError, ValueError) as exc:
            _say("cannot write the report: %s" % exc)
            return EXIT_GUARD
    run = _Run(options, command)
    try:
        run.go()
    except Exception as exc:            # before the command was started: go() handles everything later itself
        run.outcome, run.code = "error", EXIT_GUARD
        run.error = str(exc) if isinstance(exc, CannotRun) else "internal error: %s: %s" % (type(exc).__name__, exc)
    if report:
        try:
            with report:
                json.dump(run.report(), report)
                report.write("\n")
        except OSError as exc:
            _say("cannot write the report: %s" % exc)
    run.say()
    if run.outcome == "interrupted":    # end by the same signal, so that a shell loop around guard stops too
        import resource
        resource.setrlimit(resource.RLIMIT_CORE, (0, resource.getrlimit(resource.RLIMIT_CORE)[1]))
        os.kill(os.getpid(), run.signals.got[0])
    return run.code


def cmd_guard(ns, extra):
    """Not reached: cli.main hands guard its arguments before the parser is built."""
    _say("put the options after `guard`: orch guard [options] -- COMMAND [ARG...]")
    return EXIT_GUARD


def register(add):
    add("guard", cmd_guard, "run a command under a time and a memory limit and end everything it started:"
                            " guard [--timeout 10m] [--mem 4G] [--report FILE] -- COMMAND [ARG...]")
