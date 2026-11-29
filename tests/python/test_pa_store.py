"""The project-agent store: where it lives, ids and paths, records, the chain walks, notices, and `orch project-agents
status` / `list --json` over records."""
import json
import os
import shutil
import unittest
from unittest import mock

import pa_testbase as base
from pa_testbase import aid, owner, record, uid

from orchlib import pa_gate
from orchlib import pa_store as store
from orchlib.paths import OrchError


def listing(top):
    """Every file and dir under `top`, to show that a refused call wrote nothing."""
    out = []
    for d, dirs, files in os.walk(top):
        out += [os.path.relpath(os.path.join(d, n), top) for n in dirs + files]
    return sorted(out)


class StoreBase(base.PABase):
    def put(self, *records):
        with store.lock():
            for rec in records:
                store.write_record(rec)

    def raw(self, name, text):
        os.makedirs(store.root(), exist_ok=True)
        with open(os.path.join(store.root(), name), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)

    def refused(self, code, fn, *args):
        with self.assertRaises(OrchError) as ctx:
            fn(*args)
        self.assertEqual(ctx.exception.code, code, str(ctx.exception))


class Where(StoreBase):
    def test_root_follows_the_settings_rule(self):
        self.assertEqual(store.root(), os.path.join(self.root, ".orch-project-agents"))
        data = os.path.join(self.tmp, "data")
        with mock.patch.dict(os.environ, {"ORCH_DATA": data}):
            self.assertEqual(store.root(), os.path.join(data, "project-agents"))
        del os.environ["ORCH_DIR"]
        self.assertEqual(store.root(), os.path.join(self.home, ".claude", "orch-data", "project-agents"))

    def test_a_development_copy_without_orch_dir_writes_nothing(self):
        del os.environ["ORCH_DIR"]
        before = listing(self.tmp)
        self.refused(1, store.lock)
        self.refused(1, store.write_record, record(1))
        self.refused(1, store.append_notice, uid(1), "limit", None, "", "text")
        self.assertEqual(listing(self.tmp), before)

    def test_the_subdirs_appear_on_the_first_write_only(self):
        self.assertFalse(os.path.exists(store.root()))
        store.load_records()
        store.read_notices(uid(1))
        self.assertFalse(os.path.exists(store.root()))
        with store.lock():
            store.append_notice(uid(1), "limit", None, "n", "t")
        self.assertEqual(sorted(os.listdir(store.root())), [".orch.lock", "notices"])


class Ids(StoreBase):
    BAD_AGENTS = ("../x", "pa-0123456789a", "pa-0123456789abc", "pa-0123456789AB", "pa-0123456789ab\n",
                  "pa-0123456789ab/..", "", None, 7)
    BAD_SESSIONS = ("../x", uid(1) + "\n", uid(1).upper().replace("-", "_"), "ABCDEF00-0000-4000-8000-000000000001",
                    uid(1) + "/..", "pa-0123456789ab", "", None, 7)

    def test_a_would_be_path_from_anything_else_raises_before_any_write(self):
        self.put(record(1))
        before = listing(self.root)
        for bad in self.BAD_AGENTS:
            for fn in (store.record_path, store.task_path, store.load_record):
                self.refused(2, fn, bad)
            self.refused(2, store.write_record, record(1, id=bad))
        for bad in self.BAD_SESSIONS:
            for fn in (store.inbox_dir, store.notices_path, store.mode_path, store.read_notices):
                self.refused(2, fn, bad)
            self.refused(2, store.append_notice, bad, "limit", None, "n", "t")
        self.refused(2, store.append_notice, uid(1), "limit", "../x", "n", "t")
        self.assertEqual(listing(self.root), before)

    def test_the_paths(self):
        top = store.root()
        self.assertEqual(store.record_path(aid(1)), os.path.join(top, aid(1) + ".json"))
        self.assertEqual(store.task_path(aid(1)), os.path.join(top, aid(1) + ".task"))
        self.assertEqual(store.inbox_dir(uid(2)), os.path.join(top, "inbox", uid(2)))
        self.assertEqual(store.notices_path(uid(2)), os.path.join(top, "notices", uid(2) + ".jsonl"))
        self.assertEqual(store.mode_path(uid(2)), os.path.join(top, "modes", uid(2)))

    def test_keys(self):
        for good in ("general", "a", "0-b", "a" * 48):
            self.assertTrue(store.is_key(good), good)
        for bad in ("", "-a", "A", "a_b", "a" * 49, "a\n", "a/b", None):
            self.assertFalse(store.is_key(bad), repr(bad))

    def test_a_new_id_is_not_one_already_used(self):
        self.put(record(1))
        self.raw(aid(2) + ".task", "t")
        hexes = [aid(1)[3:], aid(2)[3:], "0123456789ab"]
        with mock.patch("secrets.token_hex", side_effect=hexes) as made:
            self.assertEqual(store.new_agent_id(), "pa-0123456789ab")
        self.assertEqual(made.call_args_list, [mock.call(6)] * 3)
        self.assertTrue(store.is_agent_id(store.new_agent_id()))


class Records(StoreBase):
    def test_a_record_round_trips(self):
        rec = record(1, worktree={"path": "/tmp/x/w", "branch": "pa/general", "base": "main"}, root=None,
                     owners=[], name="repo é")
        self.put(rec)
        self.assertEqual(store.load_record(aid(1)), rec)
        self.assertEqual(store.load_records(), ({aid(1): rec}, []))
        with open(store.record_path(aid(1)), "rb") as fh:
            data = fh.read()
        self.assertTrue(data.endswith(b"}\n") and b"\r" not in data)
        data.decode("utf-8")
        self.assertEqual(sorted(os.listdir(store.root())), [".orch.lock", aid(1) + ".json"])

    def bad_records(self):
        good = record(1)
        terminal = good["terminal"]
        changes = [
            {"v": True}, {"v": 2}, {"v": "1"}, {"id": aid(2)}, {"session_id": "x"}, {"session_id": uid(1) + "\n"},
            {"task": "Bad"}, {"state": "gone"}, {"state": ["idle"]}, {"owners": {}}, {"owners": ["x"]},
            {"owners": [{"session_id": "x", "agent_id": None}]}, {"owners": [{"session_id": uid(1)}]},
            {"owners": [owner(uid(1), agent_id="x")]}, {"root": {"session_id": uid(1)}}, {"root": "x"},
            {"root": {"session_id": "x", "repo_root": "/r"}}, {"repo_root": "rel"}, {"cwd": "rel"}, {"cwd": 3},
            {"cwd": base.DRIVE + "/tmp/\0x"}, {"terminal": None}, {"terminal": dict(terminal, by_orch=1)},
            {"terminal": dict(terminal, tab_id=True)}, {"terminal": dict(terminal, tab_id="1")},
            {"terminal": {"by_orch": True}}, {"worktree": {"path": "/p", "branch": "b"}},
            {"worktree": {"path": "/p", "branch": "b", "base": None}},
        ]
        texts = [json.dumps(dict(good, **c)) for c in changes]
        texts += [json.dumps({k: v for k, v in good.items() if k != missing}) for missing in ("root", "worktree")]
        whole = json.dumps(good)
        texts += [whole[:-1] + ', "state": "closed"}',                                # a duplicate key
                  whole.replace('"by_orch": true', '"by_orch": false, "by_orch": true'),
                  whole.replace('"question": null', '"question": NaN'),
                  whole.replace('"question": null', '"question": 1e999'),
                  "[1]", "null", "not json", "", "[" * 100000]
        return texts

    def test_a_record_that_does_not_parse_is_absent_and_listed_as_unreadable(self):
        name = aid(1) + ".json"
        for text in self.bad_records():
            self.raw(name, text)
            self.assertIsNone(store.load_record(aid(1)), text[:200])
            self.assertEqual(store.load_records(), ({}, [name]), text[:200])

    def test_the_good_record_of_those_cases_parses(self):
        self.raw(aid(1) + ".json", json.dumps(record(1)))
        self.assertEqual(store.load_record(aid(1)), record(1))

    def test_other_names(self):
        self.put(record(1))
        self.raw("notes.json", json.dumps(record(2)))
        self.raw(".%s.json.tmp-1" % aid(2), "{")
        self.raw(".hidden.json", "{")
        self.raw(aid(1) + ".task", "text")
        os.makedirs(os.path.join(store.root(), aid(3) + ".json"))
        records, unreadable = store.load_records()
        self.assertEqual((list(records), unreadable), ([aid(1)], ["notes.json", aid(3) + ".json"]))

    def test_a_store_that_cannot_be_listed_is_an_error(self):
        with open(store.root(), "wb"):    # a file where the directory belongs
            pass
        self.refused(3, store.load_records)

    def test_write_refuses_a_record_that_would_read_back_as_absent(self):
        for bad in (record(1, state="gone"), record(1, cwd="rel"), record(1, owners=None)):
            self.refused(3, store.write_record, bad)
        self.assertFalse(os.path.exists(store.root()))


class Walks(StoreBase):
    def chain(self):
        main = uid(1)
        a = record(1, owners=[owner(main)])
        b = record(2, owners=[owner(a["session_id"], agent_id=a["id"])])
        c = record(3, owners=[owner(b["session_id"], agent_id=b["id"])])
        return {r["id"]: r for r in (a, b, c)}, a, b, c

    def ids(self, records):
        return [r["id"] for r in records]

    def test_a_chain(self):
        records, a, b, c = self.chain()
        self.assertEqual(store.roots(records, c), [{"session_id": uid(1), "repo_root": base.XDIR + "/main"}])
        self.assertEqual(self.ids(store.ancestors(records, c)), [b["id"], a["id"]])
        self.assertEqual(self.ids(store.descendants(records, a)), [b["id"], c["id"]])
        self.assertEqual(store.descendants(records, c), [])
        self.assertEqual(store.ancestors(records, a), [])

    def test_roots_are_unique_and_in_since_order(self):
        records, a, b, c = self.chain()
        a["owners"] = [owner(uid(1), since="2026-03-01T10:05:00Z"), owner(uid(2), since="2026-03-01T10:01:00Z")]
        b["owners"].append(owner(uid(1), since="2026-03-01T10:03:00Z"))
        b["owners"].append(owner(uid(3), since="2026-03-01T10:02:00Z"))
        self.assertEqual([r["session_id"] for r in store.roots(records, c)], [uid(2), uid(3), uid(1)])

    def test_a_missing_owner_ends_the_branch_and_the_root_field_stands_alone(self):
        records, a, b, c = self.chain()
        del records[a["id"]]
        b["root"] = {"session_id": uid(9), "repo_root": "/tmp/x/other"}
        self.assertEqual(store.roots(records, b), [b["root"]])
        self.assertEqual(store.ancestors(records, c), [b])
        b["root"] = None
        self.assertEqual(store.roots(records, b), [])

    def test_a_hand_made_owner_cycle_ends_every_walk(self):
        a = record(1)
        b = record(2)
        a["owners"] = [owner(b["session_id"], agent_id=b["id"])]
        b["owners"] = [owner(a["session_id"], agent_id=a["id"])]
        self.put(a, b)
        records = store.load_records()[0]
        self.assertEqual(store.roots(records, records[a["id"]]), [a["root"]])
        self.assertEqual(self.ids(store.ancestors(records, records[a["id"]])), [b["id"]])
        self.assertEqual(self.ids(store.descendants(records, records[a["id"]])), [b["id"]])
        a["owners"].append(owner(uid(5)))
        records = {a["id"]: a, b["id"]: b}
        self.assertEqual([r["session_id"] for r in store.roots(records, b)], [uid(5)])

    def test_an_agent_that_owns_itself(self):
        a = record(1)
        a["owners"] = [owner(a["session_id"], agent_id=a["id"])]
        records = {a["id"]: a}
        self.assertEqual((store.ancestors(records, a), store.descendants(records, a)), ([], []))


class Busy(StoreBase):
    def at(self, state, state_at):
        rec = record(1, state=state, state_at=state_at)
        return store.shown_state(rec), store.busy(rec)

    def test_a_pending_state_is_busy_until_it_stalls(self):
        os.environ["ORCH_NOW"] = "2026-03-01T10:02Z"
        for state in ("starting", "adopting"):
            self.assertEqual(self.at(state, "2026-03-01T10:00:01Z"), (state, True))
            self.assertEqual(self.at(state, "2026-03-01T10:00:00Z"), ("stalled", False))
            self.assertEqual(self.at(state, "2026-03-01T09:00Z"), ("stalled", False))
            for unreadable in ("yesterday", None, 5):
                self.assertEqual(self.at(state, unreadable), ("stalled", False))

    def test_the_other_states(self):
        old = "2026-01-01T00:00:00Z"
        for state, busy in (("working", True), ("question", True), ("idle", False), ("closed", False)):
            self.assertEqual(self.at(state, old), (state, busy))

    def test_held_is_an_idle_record_with_background_exactly_true(self):
        """D21: a held record is idle and `background` is the boolean true; `busy` itself is unchanged."""
        for value, held in ((True, True), (False, False), ("yes", False), (1, False), (None, False)):
            self.assertEqual(store.held(record(1, background=value)), held, value)
        self.assertFalse(store.held(record(1)))    # the key is missing
        for state in ("working", "question", "closed"):
            rec = record(1, state=state, background=True)
            self.assertFalse(store.held(rec), state)
        self.assertFalse(store.busy(record(1, background=True)))

    def test_busy_below_counts_busy_and_held_descendants(self):
        a = record(1)
        b = record(2, owners=[owner(a["session_id"], agent_id=a["id"])])
        c = record(3, owners=[owner(b["session_id"], agent_id=b["id"])])
        records = {r["id"]: r for r in (a, b, c)}
        self.assertEqual(store.busy_below(records, a), [])
        b["background"] = True
        self.assertEqual([d["id"] for d in store.busy_below(records, a)], [aid(2)])    # a held child
        b["background"] = False
        c["background"] = True
        self.assertEqual([d["id"] for d in store.busy_below(records, a)], [aid(3)])    # held at depth 2
        c["state"] = "working"
        self.assertEqual([d["id"] for d in store.busy_below(records, a)], [aid(3)])
        c["state"], c["background"] = "closed", True    # a stale flag on a closed record
        self.assertEqual(store.busy_below(records, a), [])

    def test_the_time_is_written_to_the_second(self):
        del os.environ["ORCH_NOW"]
        stamp = store.timestamp()
        self.assertRegex(stamp, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(self.at("starting", stamp), ("starting", True))


class Notices(StoreBase):
    def add(self, text, kind="question", **kw):
        with store.lock():
            return store.append_notice(uid(1), kind, aid(1), "repo1: general", text, **kw)

    def test_the_line_has_the_contract_shape(self):
        self.add("hello")
        with open(store.notices_path(uid(1)), "rb") as fh:
            data = fh.read()
        self.assertTrue(data.endswith(b"\n"))
        self.assertEqual(json.loads(data.decode("utf-8")), {
            "v": 1, "seq": 1, "at": base.core.DEFAULT_NOW, "kind": "question", "agent": aid(1),
            "name": "repo1: general", "text": "hello"})

    def test_the_file_keeps_its_last_100_lines_and_seq_keeps_rising(self):
        for n in range(1, 106):
            self.assertEqual(self.add("t%d" % n)["seq"], n)
        kept = store.read_notices(uid(1))
        self.assertEqual([e["seq"] for e in kept], list(range(6, 106)))
        self.assertEqual(kept[-1]["text"], "t105")
        with open(store.notices_path(uid(1)), "rb") as fh:
            self.assertEqual(fh.read().count(b"\n"), 100)

    def test_dedupe_appends_once(self):
        for kind in ("held", "twin"):
            self.assertIsNotNone(self.add("same", kind=kind, dedupe=True))
            self.assertIsNone(self.add("same", kind=kind, dedupe=True))
            self.assertIsNotNone(self.add("other", kind=kind, dedupe=True))
        self.assertEqual([(e["kind"], e["text"]) for e in store.read_notices(uid(1))],
                         [("held", "same"), ("held", "other"), ("twin", "same"), ("twin", "other")])
        with store.lock():
            self.assertIsNotNone(store.append_notice(uid(1), "held", aid(2), "n", "same", dedupe=True))
        self.assertIsNotNone(self.add("same", kind="held"))    # no dedupe asked

    def test_dedupe_compares_the_cleaned_text(self):
        long = "x" * 400
        self.assertIsNotNone(self.add(long, kind="held", dedupe=True))
        self.assertIsNone(self.add(long + "\n", kind="held", dedupe=True))

    def test_text_and_name_are_cleaned_then_cut(self):
        bidi = "".join(map(chr, [0x061C, 0x200E, 0x200F] + list(range(0x202A, 0x202F)) + list(range(0x2066, 0x206A))))
        self.assertEqual(store.clean_text("a\x00b\nc\td\x1b\x7f\x9be" + bidi + "f é ‍"), "abcdef é ‍")
        with store.lock():
            entry = store.append_notice(uid(1), "limit", None, "n\x1b[2J", "\n" + "y" * 500)
        self.assertEqual((entry["agent"], entry["name"], entry["text"]), (None, "n[2J", "y" * 300))

    def test_a_line_that_does_not_parse_is_skipped(self):
        self.add("one")
        with open(store.notices_path(uid(1)), "ab") as fh:
            fh.write(b'not json\n{"v":1,"seq":true}\n{"v":1,"seq":9,"seq":10}\n')
        self.assertEqual(self.add("two")["seq"], 2)
        self.assertEqual([e["text"] for e in store.read_notices(uid(1))], ["one", "two"])

    def test_an_unknown_kind_writes_nothing(self):
        self.refused(3, store.append_notice, uid(1), "other", None, "n", "t")
        self.assertFalse(os.path.exists(store.root()))


class Verbs(StoreBase):
    EMPTY = '{"v":1,"sessions":"unknown","agents":[],"unmanaged":null,"unreadable":[]}\n'

    def setUp(self):
        super().setUp()
        sessions = os.path.join(self.usage_home, "sessions")    # an empty registry: the sessions are unknown
        shutil.rmtree(sessions)
        os.makedirs(sessions)

    def test_list_of_nothing(self):
        out, err = self.ok("project-agents", "list", "--json")
        self.assertEqual((out, err), (self.EMPTY, ""))
        self.assertFalse(os.path.exists(store.root()))

    def test_list_adds_what_is_derived_and_names_unreadable_files(self):
        blocked = {"why": "last-tab", "at": "2026-03-01T10:00:00Z"}
        self.put(record(2, state="starting", state_at="2026-03-01T09:00:00Z"), record(1, close_blocked=blocked))
        self.raw(aid(3) + ".json", "{")
        got = json.loads(self.ok("project-agents", "list", "--json")[0])
        self.assertEqual([a["id"] for a in got["agents"]], [aid(1), aid(2)])
        self.assertEqual(got["agents"][0]["derived"],
                         {"shown": "idle", "twin": False, "live": None, "close_blocked": blocked})
        self.assertEqual(got["agents"][1]["derived"]["shown"], "stalled")
        self.assertEqual(got["agents"][1]["state"], "starting")    # derived, never written
        self.assertEqual({k: v for k, v in got["agents"][0].items() if k != "derived"},
                         record(1, close_blocked=blocked))
        self.assertEqual(got["unreadable"], [aid(3) + ".json"])
        self.assertEqual(store.load_record(aid(2)), record(2, state="starting", state_at="2026-03-01T09:00:00Z"))

    def test_status(self):
        out = self.ok("project-agents", "status")[0].splitlines()
        self.assertEqual(out[0], "no project agents")
        self.assertTrue(out[1].startswith("terminal: "), out)    # the driver line (step 5)
        child = record(2, owners=[owner(uid(1001), agent_id=aid(1))], name="two\x1b[2J\nlines",
                       close_blocked={"why": "tab-mismatch", "at": "x"})
        self.put(record(1), child)
        lines = self.ok("project-agents", "status")[0].splitlines()[:-1]
        self.assertEqual(lines, [
            "%s  repo1: general  idle  owners: %s" % (aid(1), uid(1)),
            "%s  two[2Jlines  idle  owners: %s  close blocked: tab-mismatch" % (aid(2), aid(1))])
        self.assertEqual(self.ok("project-agents", "status", aid(2))[0].splitlines()[0], lines[1])

    def test_status_refuses_an_id_without_a_record(self):
        self.refuse(2, "project-agents", "status", aid(1))
        self.refuse(2, "project-agents", "status", "../x")
        self.raw(aid(1) + ".json", "{")
        self.refuse(2, "project-agents", "status", aid(1))

    def test_usage_errors(self):
        self.refuse(1, "project-agents")
        self.refuse(1, "project-agents", "list")
        self.refuse(1, "project-agents", "nope")


class Isolation(StoreBase):
    def test_nothing_of_the_runner_reaches_a_test(self):
        for name in base.SCRUB:
            self.assertNotIn(name, os.environ)
        for name in ("LUNETERM_BIN", "ORCH_USAGE_HOME", "GIT_CONFIG_GLOBAL"):
            self.assertTrue(os.environ[name].startswith(self.tmp + os.sep), name)
        self.assertEqual(self.ok("setting", "get", "project_agents")[0], "auto\n")

    def test_make_repo(self):
        repo = self.make_repo()
        self.assertEqual(self.git(repo, "branch", "--show-current"), "main")
        self.assertEqual(self.git(repo, "rev-list", "--count", "HEAD"), "1")


class RemoveInbox(StoreBase):
    """remove_inbox never removes what a link (a symlink, or a Windows junction) points at (F6)."""

    def outside(self):
        target = os.path.join(self.tmp, "outside")
        os.makedirs(target)
        with open(os.path.join(target, "keep.json"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("{}")
        return target

    def test_an_inbox_that_is_a_link_goes_and_its_target_stays(self):
        target = self.outside()
        os.makedirs(os.path.dirname(store.inbox_dir(uid(1))))
        os.symlink(target, store.inbox_dir(uid(1)))
        with store.lock():
            store.remove_inbox(uid(1))
        self.assertFalse(os.path.lexists(store.inbox_dir(uid(1))))
        self.assertEqual(os.listdir(target), ["keep.json"])

    def test_a_junction_is_treated_as_a_link(self):
        """A directory standing in for a junction (islink is False for one, is_link True): the files seen through it
        stay, and only the link is removed."""
        inbox = store.inbox_dir(uid(1))
        os.makedirs(inbox)
        with open(os.path.join(inbox, "1.json"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("{}")
        with mock.patch.object(store, "is_link", side_effect=lambda p: p == inbox), \
                mock.patch.object(store, "remove_link") as gone:
            with store.lock():
                store.remove_inbox(uid(1))
        gone.assert_called_once_with(inbox)
        self.assertEqual(os.listdir(inbox), ["1.json"])

    def test_an_entry_that_links_to_a_directory_goes_and_its_target_stays(self):
        target = self.outside()
        inbox = store.inbox_dir(uid(1))
        os.makedirs(inbox)
        os.symlink(target, os.path.join(inbox, "1.json"))
        with store.lock():
            store.remove_inbox(uid(1))
        self.assertFalse(os.path.lexists(inbox))
        self.assertEqual(os.listdir(target), ["keep.json"])

    def queue(self, session_id=None):
        with store.lock():
            return store.queue_message(session_id or uid(1), {"session_id": uid(2), "agent_id": None, "name": "m"},
                                       "message", "x")

    def test_the_seq_counter_stays_and_the_next_message_does_not_reuse_a_seq(self):
        pa_gate.note_mode({"session_id": uid(2), "permission_mode": "default"})
        for _ in range(3):
            self.queue()
        for seq in (1, 2, 3):
            with store.lock():
                store.remove_message(uid(1), seq)
        with store.lock():
            store.remove_inbox(uid(1))
        self.assertEqual(os.listdir(store.inbox_dir(uid(1))), [".next"])
        self.assertEqual(store.pending_messages(uid(1)), [])
        self.assertEqual(self.queue()["seq"], 4)    # the old code: 1

    def test_without_a_counter_the_highest_file_decides(self):
        inbox = store.inbox_dir(uid(1))
        os.makedirs(inbox)
        for seq in (5, 6):
            with open(os.path.join(inbox, "%d.json" % seq), "w", encoding="utf-8", newline="\n") as fh:
                fh.write("{}")
        with store.lock():
            store.remove_inbox(uid(1))
        self.assertEqual(os.listdir(inbox), [".next"])
        with open(os.path.join(inbox, ".next"), encoding="ascii") as fh:
            self.assertEqual(fh.read(), "7\n")

    def test_a_counter_below_the_highest_file_is_raised(self):
        inbox = store.inbox_dir(uid(1))
        os.makedirs(inbox)
        with open(os.path.join(inbox, ".next"), "w", encoding="ascii", newline="\n") as fh:
            fh.write("2\n")
        with open(os.path.join(inbox, "9.json"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("{}")
        with store.lock():
            store.remove_inbox(uid(1))
        with open(os.path.join(inbox, ".next"), encoding="ascii") as fh:
            self.assertEqual(fh.read(), "10\n")

    def test_an_inbox_that_never_held_a_message_is_removed(self):
        inbox = store.inbox_dir(uid(1))
        os.makedirs(inbox)
        with store.lock():
            store.remove_inbox(uid(1))
        self.assertFalse(os.path.lexists(inbox))


if __name__ == "__main__":
    unittest.main()
