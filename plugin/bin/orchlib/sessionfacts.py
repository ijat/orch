"""What Claude Code's own session registry says about the sessions on this machine (roadmap contract C2, "Session
facts"): which are live, their cwd and name, twins (one session id in two live processes), or that it cannot tell.

The files (`<Claude home>/sessions/<pid>.json`) are Claude Code's, internal and undocumented, and untrusted input:
they are read as usage.live_sessions reads them, the `.key` files beside them never, and a registry that gives no
usable entry is `unknown`, never "no sessions".
"""
import collections
import glob
import json
import os
import stat

from . import current, merge, usage
from .pa_store import clean_text, is_uuid, named_sessions

OK, UNKNOWN = "ok", "unknown"
NAME_LIMIT = 200
GIT_TIMEOUT = 10

Entry = collections.namedtuple("Entry", "pid session_id cwd name")
Facts = collections.namedtuple("Facts", "state live twins")    # live: Entry tuple; twins: frozenset of session ids


def _entry(path):
    """(Entry, its startedAt in epoch seconds or None, its `kind` or None, its `entrypoint` or None) for one registry
    file, None when it holds no usable entry."""
    try:
        if not stat.S_ISREG(os.stat(path).st_mode):    # a FIFO would block
            return None
        with open(path, "rb") as fh:
            data = json.loads(fh.read().decode("utf-8"))
        pid, session_id, cwd = data["pid"], data["sessionId"], data["cwd"]
        if type(pid) is not int or pid <= 0 or not is_uuid(session_id):
            return None
        if not isinstance(cwd, str) or "\0" in cwd or not os.path.isabs(cwd):
            return None
        # a lone surrogate names no directory; Windows' fsencode lets one through, strict UTF-8 does not
        cwd.encode("utf-8") if os.name == "nt" else os.fsencode(cwd)
        name = data.get("name")
        name = clean_text(name, NAME_LIMIT) if isinstance(name, str) else ""
        kind, entrypoint = data.get("kind"), data.get("entrypoint")
        return (Entry(pid, session_id, cwd, name), usage._registry_epoch(data),
                kind if isinstance(kind, str) else None, entrypoint if isinstance(entrypoint, str) else None)
    except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
        return None


NO_TTY = ("??", "?", "-")    # `ps`'s tty column for a process with no controlling terminal (macOS, Linux, other)


def gone(fact, kind, entrypoint=None):
    """Whether `ps` positively shows the process is no session any more: it is exiting (STAT has `E`, the state of a
    process whose terminal went away under it) or a zombie or dead one (STAT starts `Z` or `X`), or it is a terminal
    session (`kind` interactive and `entrypoint` cli: a claude run in a terminal) with no controlling terminal. Claude
    Code writes `kind: interactive` for every session that is not a background or daemon one, so a `claude -p` run from
    a script, an SDK app or an IDE host has it too, with another `entrypoint` (sdk-cli) and no terminal while working:
    only the entrypoint tells a terminal session from those. A fact that was not read (None, no STAT or TTY) and a
    kind or entrypoint that is not known say nothing: False, so an unsure reading never turns a live pid dead."""
    if fact is None:
        return False
    stat = fact.stat
    if stat and ("E" in stat or stat[0] in "ZX"):
        return True
    return kind == "interactive" and entrypoint == "cli" and fact.tty in NO_TTY


def read(timeout=None):
    """The live sessions. An entry with `startedAt` is live only while its pid's process started by then (pid reuse)
    and `ps` does not show it as gone (see `gone`); one without it, while its pid is. `timeout` (seconds) bounds the
    one `ps` run; None keeps usage.proc_facts's own limit. A `ps` that times out reads as unusable, so the pids are
    judged as alive as they are."""
    folder = os.path.join(usage.home_dir(), "sessions")
    paths = sorted(glob.glob(os.path.join(glob.escape(folder), "*.json")))
    found = [e for e in map(_entry, paths) if e is not None]
    if not found:
        return Facts(UNKNOWN, (), frozenset())
    pids = [entry.pid for entry, started, _, _ in found if started is not None]
    facts = usage.proc_facts(pids) if timeout is None else usage.proc_facts(pids, timeout=timeout)
    live = []
    for entry, started, kind, entrypoint in found:
        if started is not None and facts is not None:
            fact = facts.get(entry.pid)
            alive = usage.started_by(fact.start if fact is not None else None, started) and not gone(fact, kind, entrypoint)
        else:
            alive = usage.pid_alive(entry.pid)
        if alive:
            live.append(entry)
    by_session = {}
    for entry in live:
        by_session.setdefault(entry.session_id, set()).add(entry.pid)
    return Facts(OK, tuple(live), frozenset(s for s, found_in in by_session.items() if len(found_in) > 1))


def _listing(entries, records):
    """The entries whose session no record has as its own, one per session id, as [{session_id, name, cwd}]. One that
    a record names as an owner or a root (a main session that owns agents elsewhere) also has `"adoptable": false`:
    `adopt` refuses it."""
    managed = {rec["session_id"] for rec in records.values()}
    named = named_sessions(records)
    out = {}
    for entry in entries:
        if entry.session_id not in managed and entry.session_id not in out:
            item = {"session_id": entry.session_id, "name": entry.name, "cwd": entry.cwd}
            if entry.session_id in named:
                item["adoptable"] = False
            out[entry.session_id] = item
    return list(out.values())


def unmanaged(facts, records):
    """Every live unmanaged session on this machine, or None when the registry is unknown."""
    return _listing(facts.live, records) if facts.state == OK else None


def _linked_worktrees(repo):
    """The real paths of the repo's linked worktrees (git lists the main one first), None when git fails."""
    res = merge.git(repo, "worktree", "list", "--porcelain", timeout=GIT_TIMEOUT)
    if not res.ok:
        return None
    listed = [line[len("worktree "):] for line in res.out.split("\n") if line.startswith("worktree ")]
    return [os.path.realpath(path) for path in listed[1:]] if listed else None


def _within(path, tops):
    """Whether the real path `path` is one of `tops` or lies under one (samefile too, for a case-insensitive disk)."""
    while True:
        if any(path == top or current.same_dir(path, top) for top in tops):
            return True
        parent = os.path.dirname(path)
        if parent == path:
            return False
        path = parent


def unmanaged_in_main_checkout(repo, records, facts=None):
    """The live unmanaged sessions whose cwd is in `repo`'s main checkout (`repo` is its root) and in none of its
    linked worktrees, as [{session_id, name, cwd}]. None when that cannot be told: the registry is unknown or git
    fails."""
    facts = facts or read()
    if facts.state != OK:
        return None
    linked = _linked_worktrees(repo)
    if linked is None:
        return None
    main = [os.path.realpath(repo)]
    here = []
    for entry in facts.live:
        cwd = os.path.realpath(entry.cwd)
        if _within(cwd, main) and not _within(cwd, linked):
            here.append(entry)
    return _listing(here, records)
