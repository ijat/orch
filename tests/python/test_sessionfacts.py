"""Session facts from Claude Code's registry files: live, twins, unknown, the unmanaged sessions of a repo's main
checkout, and what `orch project-agents list --json` adds from them. The liveness functions are mocked."""
import contextlib
import json
import os
import shutil
import unittest
from unittest import mock

import pa_testbase as base
from pa_testbase import record

from orchlib import merge, pa_store as store, paths, sessionfacts, usage

MAIN, OTHER, TWIN, KEYED = ["11111111-1111-4111-8111-%012d" % n for n in (1, 2, 3, 6)]
STARTED = 1767225600.0    # the fixtures' startedAt, in seconds
PIDS = (99990001, 99990002, 99990003, 99990004)


@contextlib.contextmanager
def alive(*pids, started=0.0, ps=True, rows=None):
    """Only `pids` are live, each process started at `started`; with ps=False their start times cannot be read. `rows`
    maps a pid to the (STAT, TTY) its `ps` row shows; a pid not in it has a row of only the start (an old `ps`)."""
    rows = rows or {}

    def facts(asked, timeout=5):
        return {p: usage.ProcFact(started, *rows.get(p, (None, None))) for p in asked if p in pids}
    with mock.patch.object(usage, "pid_alive", lambda pid: pid in pids), \
            mock.patch.object(usage, "proc_facts", facts if ps else lambda asked, timeout=5: None):
        yield


class Registry(base.PABase):
    def setUp(self):
        super().setUp()
        self.sessions = os.path.join(self.usage_home, "sessions")

    def clear(self):
        shutil.rmtree(self.sessions)
        os.makedirs(self.sessions)

    def put(self, number, drop=(), file=None, **fields):
        """Write `<number>.json`, an entry for pid `number`; `fields` replace its keys, `drop` removes some."""
        entry = {"pid": number, "sessionId": MAIN, "cwd": base.XDIR + "/main", "startedAt": int(STARTED * 1000),
                 "name": "probe"}
        entry.update(fields)
        for key in drop:
            del entry[key]
        with open(os.path.join(self.sessions, file or "%d.json" % number), "w", encoding="utf-8", newline="\n") as fh:
            json.dump(entry, fh)

    def ids(self, facts):
        return sorted(e.session_id for e in facts.live)


class Read(Registry):
    def test_the_fixture_registry(self):
        with alive(*PIDS):
            facts = sessionfacts.read()
        self.assertEqual(facts.state, "ok")
        self.assertEqual(self.ids(facts), [MAIN, OTHER, TWIN, TWIN])
        self.assertEqual(facts.twins, frozenset([TWIN]))
        first = [e for e in facts.live if e.session_id == MAIN]
        self.assertEqual(first, [sessionfacts.Entry(99990001, MAIN, base.XDIR + "/main", "probe")])

    def test_the_key_file_is_never_opened(self):
        key = os.path.join(self.sessions, "99990006.abc123.key")
        self.assertTrue(os.path.isfile(key))
        real_open = open

        def guarded(path, *args, **kwargs):
            if str(path).endswith(".key"):
                raise AssertionError("a .key file was opened")
            return real_open(path, *args, **kwargs)

        with mock.patch("builtins.open", guarded):
            with self.assertRaises(AssertionError):
                sessionfacts._entry(key)    # the guard bites when the file is read
            with alive(99990006, *PIDS):
                self.assertNotIn(KEYED, self.ids(sessionfacts.read()))

    def test_only_live_entries_count_and_a_twin_needs_two(self):
        with alive(99990001, 99990003):
            facts = sessionfacts.read()
        self.assertEqual((self.ids(facts), facts.twins), ([MAIN, TWIN], frozenset()))
        with alive():
            self.assertEqual(sessionfacts.read(), sessionfacts.Facts("ok", (), frozenset()))

    def test_the_same_pid_twice_is_no_twin(self):
        self.clear()
        self.put(101)
        self.put(101, file="copy.json")
        with alive(101):
            self.assertEqual(sessionfacts.read().twins, frozenset())

    def test_a_reused_pid_is_not_the_session(self):
        self.clear()
        self.put(101)
        with alive(101, started=STARTED + usage.START_SLACK):
            self.assertEqual(len(sessionfacts.read().live), 1)
        with alive(101, started=STARTED + usage.START_SLACK + 1):
            self.assertEqual(sessionfacts.read().live, ())

    def test_without_startedAt_or_ps_the_pid_alone_decides(self):
        self.clear()
        self.put(101, drop=("startedAt",))
        with alive(101, started=STARTED + 100):
            self.assertEqual(len(sessionfacts.read().live), 1)
        self.put(101)
        with alive(101, ps=False):
            self.assertEqual(len(sessionfacts.read().live), 1)
        with alive(ps=False):
            self.assertEqual(sessionfacts.read().live, ())

    def test_an_unusable_entry_is_skipped(self):
        self.clear()
        self.put(101)
        bad = [{"sessionId": "not-a-uuid"}, {"sessionId": MAIN + "\n"}, {"sessionId": 5}, {"cwd": "rel/dir"},
               {"cwd": ""}, {"cwd": None}, {"cwd": base.DRIVE + "/tmp/\0x"}, {"cwd": base.DRIVE + "/tmp/\ud800"},
               {"pid": "102"},
               {"pid": True}, {"pid": 0}, {"pid": -1}, {"startedAt": 10 ** 400}]
        for n, fields in enumerate(bad):
            self.put(200 + n, **dict({"sessionId": OTHER}, **fields))
        for key in ("pid", "sessionId", "cwd"):
            self.put(300, drop=(key,), file="no-%s.json" % key)
        os.makedirs(os.path.join(self.sessions, "dir.json"))
        for name, text in (("list.json", "[1]"), ("text.json", '"x"'), ("deep.json", "[" * 100000)):
            with open(os.path.join(self.sessions, name), "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
        everyone = [101, 102, 0, -1, 300] + list(range(200, 200 + len(bad)))
        with alive(*everyone):
            facts = sessionfacts.read()
        self.assertEqual((facts.state, self.ids(facts)), ("ok", [MAIN]))

    def test_the_name(self):
        self.clear()
        self.put(101, drop=("name",))
        self.put(102, name=7)
        self.put(103, name="a\x1b[2J\n‮b" + "c" * 300)
        with alive(101, 102, 103):
            names = [e.name for e in sessionfacts.read().live]
        self.assertEqual(names[:2], ["", ""])
        self.assertEqual(names[2], ("a[2Jb" + "c" * 300)[:200])

    def test_unknown(self):
        unknown = sessionfacts.Facts("unknown", (), frozenset())
        self.clear()
        with alive(*PIDS):
            self.assertEqual(sessionfacts.read(), unknown)    # empty
            with open(os.path.join(self.sessions, "99990005.json"), "w", encoding="utf-8", newline="\n") as fh:
                fh.write("{")
            self.assertEqual(sessionfacts.read(), unknown)    # only unparsable files
            self.put(99990001, sessionId="x")
            self.assertEqual(sessionfacts.read(), unknown)    # nothing usable: a changed format is not "no sessions"
            shutil.rmtree(self.sessions)
            self.assertEqual(sessionfacts.read(), unknown)    # no directory

    def test_a_home_with_pattern_characters(self):
        home = os.path.join(self.tmp, "a[1]" if os.name == "nt" else "a[1]*")    # no `*` in a Windows name
        os.makedirs(os.path.join(home, "sessions"))
        self.sessions = os.path.join(home, "sessions")
        self.put(101)
        with mock.patch.dict(os.environ, {"ORCH_USAGE_HOME": home}), alive(101):
            self.assertEqual(self.ids(sessionfacts.read()), [MAIN])


class Liveness(Registry):
    """D8: `ps` shows a process gone (exiting, dead) or an interactive session with no terminal. The rows are the ones
    the live run read (live-run.md L1, L4, notes.md): `?Es ??` and `?E ??` for a closed tab's stuck claude, `R+ ttys001` for
    a session in a terminal, `Ss ??` for the tool shell. Each case is one pid in one registry file."""
    ROWS = [
        # (STAT, TTY, kind, live)
        ("?Es", "??", "interactive", False), ("?E", "??", "interactive", False), ("SEs", "ttys003", "interactive", False),
        ("?Es", "??", None, False), ("Z", "??", "interactive", False), ("Z+", "ttys001", None, False),
        ("X", "ttys001", None, False),
        ("S", "??", "interactive", False), ("S", "?", "interactive", False), ("S", "-", "interactive", False),
        ("R+", "ttys001", "interactive", True), ("S", "ttys003", "interactive", True), ("S", "pts/0", "interactive", True),
        ("S", "??", "headless", True), ("Ss", "??", None, True), ("R+", "ttys001", None, True),
        # a session with no terminal that is not a terminal one: the measured `claude -p` row (S1), kind interactive,
        # entrypoint sdk-cli, `ps` `Ss ??`; it is live whatever its tty, and gone when it is exiting
        ("Ss", "??", "interactive", True, "sdk-cli"), ("S", "?", "interactive", True, "sdk-cli"),
        ("Ss", "??", "interactive", True, None), ("Ss", "??", "interactive", True, "cli-ide"),
        ("?Es", "??", "interactive", False, "sdk-cli"),
    ]

    def one(self, stat, tty, kind, entrypoint="cli", **alive_kw):
        """Each pid's file is written as Claude Code writes it: a `kind`, and for an interactive one the entrypoint."""
        self.clear()
        fields = {} if kind is None else {"kind": kind}
        if entrypoint is not None and kind is not None:
            fields["entrypoint"] = entrypoint
        self.put(101, **fields)
        with alive(101, rows={101: (stat, tty)} if stat is not None else None, **alive_kw):
            return len(sessionfacts.read().live) == 1

    def test_each_row(self):
        for stat, tty, kind, live, *entry in self.ROWS:
            self.assertEqual(self.one(stat, tty, kind, *entry), live, (stat, tty, kind, entry))

    def test_a_headless_claude_run_without_a_terminal_stays_live_and_asked(self):
        """S1: `claude -p` (no terminal, kind interactive, entrypoint sdk-cli, `ps` `Ss ??`) is a live session: the asked
        set keeps it, the unmanaged list shows it, and a second process of its id is a twin."""
        repo = self.make_repo()
        self.clear()
        self.put(101, cwd=repo, kind="interactive", entrypoint="sdk-cli")
        self.put(102, cwd=repo, kind="interactive", entrypoint="sdk-cli")
        with alive(101, 102, rows={101: ("Ss", "??"), 102: ("Ss", "??")}):
            facts = sessionfacts.read()
            self.assertEqual(([e.pid for e in facts.live], facts.twins), ([101, 102], frozenset([MAIN])))
            self.assertEqual([s["session_id"] for s in sessionfacts.unmanaged_in_main_checkout(repo, {})], [MAIN])

    def test_a_row_without_stat_and_tty_or_no_ps_reads_as_before(self):
        for kind in ("interactive", None):
            self.assertTrue(self.one(None, None, kind), kind)    # a row of only the start (an old `ps`)
            self.assertTrue(self.one("?Es", "??", kind, ps=False), kind)    # `ps` unusable: the pid decides
        self.assertTrue(self.one("S", "??", "interactive", ps=False))

    def test_gone_reads_nothing_it_was_not_told(self):
        self.assertFalse(sessionfacts.gone(None, "interactive"))
        self.assertFalse(sessionfacts.gone(usage.ProcFact(0.0, None, None), "interactive", "cli"))
        self.assertFalse(sessionfacts.gone(usage.ProcFact(0.0, "", ""), "interactive", "cli"))
        self.assertFalse(sessionfacts.gone(usage.ProcFact(0.0, "S", "??"), "Interactive", "cli"))    # a kind it does not know
        self.assertFalse(sessionfacts.gone(usage.ProcFact(0.0, "S", "??"), 3, "cli"))
        self.assertFalse(sessionfacts.gone(usage.ProcFact(0.0, "S", "??"), "interactive"))    # no entrypoint: not a terminal one
        self.assertFalse(sessionfacts.gone(usage.ProcFact(0.0, "S", "??"), "interactive", "sdk-cli"))
        self.assertFalse(sessionfacts.gone(usage.ProcFact(0.0, "S", "??"), "interactive", "CLI"))
        self.assertTrue(sessionfacts.gone(usage.ProcFact(0.0, "S", "??"), "interactive", "cli"))

    def test_a_kind_that_is_not_text_is_no_kind(self):
        self.clear()
        self.put(101, kind=["interactive"], entrypoint="cli")
        with alive(101, rows={101: ("S", "??")}):
            self.assertEqual(len(sessionfacts.read().live), 1)

    def test_a_live_pid_and_a_stuck_one_of_one_session_are_no_twins(self):
        """L4: a resumed agent and the stuck process of its closed tab."""
        self.clear()
        self.put(101, kind="interactive", entrypoint="cli")
        self.put(102, kind="interactive", entrypoint="cli")
        with alive(101, 102, rows={101: ("?Es", "??"), 102: ("S+", "ttys004")}):
            facts = sessionfacts.read()
        self.assertEqual(([e.pid for e in facts.live], facts.twins), ([102], frozenset()))
        with alive(101, 102, rows={101: ("S+", "ttys003"), 102: ("S+", "ttys004")}):
            self.assertEqual(sessionfacts.read().twins, frozenset([MAIN]))    # two real ones still are

    def test_the_listing_leaves_out_a_stuck_session(self):
        """L1: the closed tab's claude is in the repo and is not listed as unmanaged."""
        repo = self.make_repo()
        self.clear()
        self.put(101, cwd=repo, kind="interactive", entrypoint="cli")
        self.put(102, cwd=repo, kind="interactive", entrypoint="cli", sessionId=OTHER)
        with alive(101, 102, rows={101: ("?Es", "??"), 102: ("S+", "ttys004")}):
            self.assertEqual([s["session_id"] for s in sessionfacts.unmanaged_in_main_checkout(repo, {})], [OTHER])
            self.assertEqual([s["session_id"] for s in sessionfacts.unmanaged(sessionfacts.read(), {})], [OTHER])

    def test_one_ps_run_and_an_entry_without_startedAt_is_not_asked_about(self):
        self.clear()
        self.put(101, kind="interactive", entrypoint="cli")
        self.put(102, kind="interactive", entrypoint="cli", drop=("startedAt",))
        seen = []

        def facts(asked, timeout=5):
            seen.append(list(asked))
            return {p: usage.ProcFact(0.0, "?Es", "??") for p in asked}
        with mock.patch.object(usage, "pid_alive", lambda pid: True), mock.patch.object(usage, "proc_facts", facts):
            live = sessionfacts.read().live
        self.assertEqual((seen, [e.pid for e in live]), ([[101]], [102]))    # the one without startedAt: the pid rule


class Unmanaged(Registry):
    def setUp(self):
        super().setUp()
        self.repo = self.make_repo()
        self.clear()

    def found(self, records=None, repo=None):
        with alive(*range(100, 120)):
            got = sessionfacts.unmanaged_in_main_checkout(repo or self.repo, records or {})
        return None if got is None else sorted(s["session_id"] for s in got)

    def test_a_session_in_the_repo_is_listed_until_a_record_names_it(self):
        self.put(101, cwd=self.repo)
        with alive(101):
            self.assertEqual(sessionfacts.unmanaged_in_main_checkout(self.repo, {}),
                             [{"session_id": MAIN, "name": "probe", "cwd": self.repo}])
        rec = record(1, session_id=MAIN)
        self.assertEqual(self.found({rec["id"]: rec}), [])
        other = record(1)    # its owners and root are other sessions' ids, not this one's
        self.assertEqual(self.found({other["id"]: other}), [MAIN])

    def test_where_the_session_is(self):
        sub = os.path.join(self.repo, "src", "deep")
        os.makedirs(sub)
        inside = os.path.join(self.repo, ".claude", "worktrees", "pa-x")
        outside = os.path.join(self.tmp, "side")
        self.git(self.repo, "worktree", "add", "-q", inside, "-b", "pa/x")
        self.git(self.repo, "worktree", "add", "-q", outside, "-b", "side")
        os.makedirs(os.path.join(inside, "sub"))
        cases = [(self.repo, True), (sub, True), (os.path.join(self.repo, "gone"), True), (inside, False),
                 (os.path.join(inside, "sub"), False), (outside, False), (self.tmp, False),
                 (self.make_repo("elsewhere"), False), (self.repo + "-sibling", False)]
        for cwd, listed in cases:
            self.put(101, cwd=cwd)
            self.assertEqual(self.found(), [MAIN] if listed else [], cwd)

    def test_a_link_to_the_repo_counts(self):
        link = os.path.join(self.tmp, "link")
        paths.link_dir(self.repo, link)    # on Windows a junction, which needs no privilege
        self.put(101, cwd=link)
        self.assertEqual(self.found(), [MAIN])
        self.assertEqual(self.found(repo=link), [MAIN])

    def test_a_twin_is_listed_once(self):
        self.put(101, cwd=self.tmp)    # the first entry is elsewhere
        self.put(102, cwd=self.repo)
        self.put(103, cwd=self.repo)
        with alive(101, 102, 103):
            got = sessionfacts.unmanaged_in_main_checkout(self.repo, {})
        self.assertEqual(got, [{"session_id": MAIN, "name": "probe", "cwd": self.repo}])

    def test_an_unknown_registry_is_none(self):
        self.assertIsNone(self.found())

    def test_a_git_failure_is_none(self):
        self.put(101, cwd=self.repo)
        self.assertIsNone(self.found(repo=os.path.join(self.tmp, "nowhere")))
        with mock.patch.object(merge, "_exec", return_value=(124, "", "git timed out")) as run:
            self.assertIsNone(self.found())
        self.assertEqual(run.call_args[0][1], 10)
        self.assertEqual(run.call_args[0][0][3:], ["worktree", "list", "--porcelain"])

    def test_the_callers_git_variables_do_not_redirect_it(self):
        self.put(101, cwd=self.repo)
        other = self.make_repo("elsewhere")
        with mock.patch.dict(os.environ, {"GIT_DIR": os.path.join(other, ".git")}):
            self.assertEqual(self.found(), [MAIN])


class Listing(Registry):
    def list(self):
        return json.loads(self.ok("project-agents", "list", "--json")[0])

    def put_records(self):
        with store.lock():
            for rec in (record(1, session_id=MAIN), record(2, session_id=TWIN), record(3)):
                store.write_record(rec)

    def test_list_says_who_is_live_who_is_a_twin_and_who_is_unmanaged(self):
        self.put_records()
        with alive(*PIDS):
            got = self.list()
        self.assertEqual(got["sessions"], "ok")
        self.assertEqual([(a["derived"]["live"], a["derived"]["twin"]) for a in got["agents"]],
                         [(True, False), (True, True), (False, False)])
        self.assertEqual(got["unmanaged"], [{"session_id": OTHER, "name": "probe", "cwd": base.XDIR + "/other"}])

    def test_list_with_an_unknown_registry(self):
        self.put_records()
        self.clear()
        got = self.list()
        self.assertEqual((got["sessions"], got["unmanaged"]), ("unknown", None))
        self.assertEqual([(a["derived"]["live"], a["derived"]["twin"]) for a in got["agents"]], [(None, False)] * 3)

    def test_list_leaves_out_a_stuck_unmanaged_session(self):
        """L1: the closed tab's claude (`?Es ??`) is no unmanaged session in `list --json` and the pane."""
        self.put_records()
        with alive(*PIDS, rows={99990002: ("?Es", "??")}):
            self.put(99990002, kind="interactive", entrypoint="cli", sessionId=OTHER, cwd=base.XDIR + "/other")
            got = self.list()
        self.assertEqual(got["unmanaged"], [])

    def test_nothing_live_is_not_unknown(self):
        got = self.list()    # unmocked: the fixtures' pids belong to no process
        self.assertEqual((got["sessions"], got["unmanaged"]), ("ok", []))


if __name__ == "__main__":
    unittest.main()
