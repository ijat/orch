"""The project-agent store: paths, ids, records, the registry lock, the chain walks and the notices.

Everything lives in one directory (root()). A path is joined only from an orch-made agent id or a UUID that matches in
full. A file here is untrusted input: a record that does not parse is absent (listed as unreadable) and never used.
Readers need no lock (files are replaced atomically, names starting with `.` are skipped); every read-modify-write
runs under lock(), which is not reentrant, so the helpers here never take it themselves.
"""
import datetime
import json
import math
import os
import re
import secrets
import stat
import unicodedata

from .paths import OrchError, TaskLock, data_root, now, require_write_allowed, write_atomic

AGENT_ID_RE = re.compile(r"pa-[0-9a-f]{12}")
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
KEY_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")

STATES = ("starting", "adopting", "working", "idle", "question", "closed")
PENDING_STATES = ("starting", "adopting")    # waiting for the session's first sign; stalled after STALL_SECONDS
BUSY_STATES = PENDING_STATES + ("working", "question")
STALL_SECONDS = 120
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

NOTICE_KINDS = ("question", "limit", "closed-idle", "held", "twin", "check")
NOTICE_KEEP = 100
TEXT_LIMIT = 300
BIDI_CONTROLS = frozenset([0x061C, 0x200E, 0x200F] + list(range(0x202A, 0x202F)) + list(range(0x2066, 0x206A)))


# -- paths and ids -----------------------------------------------------------------------------------------------

def root():
    """`<ORCH_DATA>/project-agents`; under ORCH_DIR alone `<ORCH_DIR>/.orch-project-agents`; else under the data root
    (the rule settings.settings_path follows)."""
    if not os.environ.get("ORCH_DATA") and os.environ.get("ORCH_DIR"):
        return os.path.join(os.environ["ORCH_DIR"], ".orch-project-agents")
    return os.path.join(data_root(), "project-agents")


def _full(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def is_agent_id(value):
    return _full(AGENT_ID_RE, value)


def is_uuid(value):
    return _full(UUID_RE, value)


def is_key(value):
    return _full(KEY_RE, value)


def _agent(value):
    if not is_agent_id(value):
        raise OrchError("not a project agent id: %.80r" % (value,), 2)
    return value


def _session(value):
    if not is_uuid(value):
        raise OrchError("not a session id (a UUID): %.80r" % (value,), 2)
    return value


def record_path(agent_id):
    return os.path.join(root(), _agent(agent_id) + ".json")


def task_path(agent_id):
    return os.path.join(root(), _agent(agent_id) + ".task")


def inbox_dir(session_id):
    return os.path.join(root(), "inbox", _session(session_id))


def notices_path(root_session_id):
    return os.path.join(root(), "notices", _session(root_session_id) + ".jsonl")


def mode_path(session_id):
    return os.path.join(root(), "modes", _session(session_id))


def new_agent_id():
    """An id no record or task file uses. Call it under lock() and write the record before releasing it."""
    while True:
        agent_id = "pa-" + secrets.token_hex(6)
        if not os.path.lexists(record_path(agent_id)) and not os.path.lexists(task_path(agent_id)):
            return agent_id


def make_dir(path):
    """Create a directory of the store (root() and its inbox/, notices/, modes/ appear on their first write)."""
    require_write_allowed()
    os.makedirs(path, exist_ok=True)


def lock():
    """The one registry lock (blocking, not reentrant). Never hold it across git or a tab being opened."""
    make_dir(root())
    return TaskLock(root())


# -- time and text -----------------------------------------------------------------------------------------------

def timestamp():
    """Now, UTC to the second (the stall rule counts seconds). ORCH_NOW (tests, minute form) wins."""
    if os.environ.get("ORCH_NOW"):
        return now()
    return datetime.datetime.now(datetime.timezone.utc).strftime(TIME_FORMAT)


def epoch(text):
    """The epoch seconds of a stored time (to the second, or ORCH_NOW's minute form), else None."""
    if not isinstance(text, str):
        return None
    for form in (TIME_FORMAT, "%Y-%m-%dT%H:%MZ"):
        try:
            parsed = datetime.datetime.strptime(text, form)
        except ValueError:
            continue
        return parsed.replace(tzinfo=datetime.timezone.utc).timestamp()
    return None


def clean_text(text, limit=TEXT_LIMIT):
    """`text` without control characters (Unicode Cc) and bidi controls, then cut to `limit` characters."""
    return "".join(c for c in text if ord(c) not in BIDI_CONTROLS and unicodedata.category(c) != "Cc")[:limit]


# -- strict JSON -------------------------------------------------------------------------------------------------

def _unique_keys(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate key")
        out[key] = value
    return out


def _finite(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("not a finite number")
    return value


def strict_json(data):
    """Parse UTF-8 JSON bytes; ValueError (or RecursionError) on a duplicate key or a number JSON cannot write."""
    return json.loads(data.decode("utf-8"), object_pairs_hook=_unique_keys, parse_float=_finite,
                      parse_constant=_finite)


# -- records -----------------------------------------------------------------------------------------------------

def _absolute(value):
    return isinstance(value, str) and "\0" not in value and os.path.isabs(value)


def _is_owner(value):
    return (isinstance(value, dict) and is_uuid(value.get("session_id")) and "agent_id" in value
            and (value["agent_id"] is None or is_agent_id(value["agent_id"])))


def _is_root(value):
    return value is None or (isinstance(value, dict) and is_uuid(value.get("session_id"))
                             and isinstance(value.get("repo_root"), str))


def _is_terminal(value):
    return (isinstance(value, dict) and type(value.get("by_orch")) is bool and "tab_id" in value
            and (value["tab_id"] is None or type(value["tab_id"]) is int))


def _is_worktree(value):
    return value is None or (isinstance(value, dict)
                             and all(isinstance(value.get(k), str) for k in ("path", "branch", "base")))


def is_record(rec, agent_id):
    """Whether `rec`, read from `<agent_id>.json`, is a usable record."""
    if not isinstance(rec, dict) or not all(k in rec for k in ("root", "worktree")):
        return False
    owners = rec.get("owners")
    return (type(rec.get("v")) is int and rec["v"] == 1
            and is_agent_id(agent_id) and rec.get("id") == agent_id
            and is_uuid(rec.get("session_id"))
            and is_key(rec.get("task"))
            and rec.get("state") in STATES
            and isinstance(owners, list) and all(_is_owner(o) for o in owners)
            and _is_root(rec["root"])
            and _absolute(rec.get("repo_root")) and _absolute(rec.get("cwd"))
            and _is_terminal(rec.get("terminal"))
            and _is_worktree(rec["worktree"]))


def _read_record(path, agent_id):
    """The record in `path`, None when it is not one; FileNotFoundError when there is no file."""
    try:
        if not stat.S_ISREG(os.stat(path).st_mode):    # a FIFO or a device would block or never end
            return None
        with open(path, "rb") as fh:
            rec = strict_json(fh.read())
    except FileNotFoundError:
        raise
    except (OSError, ValueError, RecursionError):
        return None
    return rec if is_record(rec, agent_id) else None


def load_record(agent_id):
    """The agent's record, or None when it has none that parses."""
    try:
        return _read_record(record_path(agent_id), agent_id)
    except FileNotFoundError:
        return None


def load_records():
    """({agent id: record}, [names of the .json files that are not records]). A store that exists but cannot be listed
    is an error, never "no agents" (the cap counts records)."""
    base = root()
    try:
        names = sorted(os.listdir(base))
    except FileNotFoundError:
        return {}, []
    except OSError as exc:
        raise OrchError("cannot read the project agent store %s: %s" % (base, exc.strerror), 3)
    records, unreadable = {}, []
    for name in names:
        if name.startswith(".") or not name.endswith(".json"):
            continue
        agent_id = name[:-len(".json")]
        try:
            rec = _read_record(os.path.join(base, name), agent_id) if is_agent_id(agent_id) else None
        except FileNotFoundError:    # removed since the listing
            continue
        if rec is None:
            unreadable.append(name)
        else:
            records[agent_id] = rec
    return records, unreadable


def write_record(rec):
    """Replace the record's file. Call it under lock()."""
    agent_id = rec.get("id")
    path = record_path(agent_id)
    if not is_record(rec, agent_id):    # it would be read back as absent
        raise OrchError("refusing to write an invalid record for %s" % agent_id, 3)
    data = (json.dumps(rec, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
    make_dir(root())
    write_atomic(path, data)


# -- state and chain walks ---------------------------------------------------------------------------------------

def shown_state(rec):
    """The record's state, or `stalled` (derived, never written) for a pending one STALL_SECONDS after `state_at`.
    A pending record whose `state_at` cannot be read counts as stalled: nothing shows that it is fresh."""
    state = rec["state"]
    if state not in PENDING_STATES:
        return state
    since = epoch(rec.get("state_at"))
    if since is None or epoch(timestamp()) - since >= STALL_SECONDS:
        return "stalled"
    return state


def busy(rec):
    return shown_state(rec) in BUSY_STATES


def _walk_up(records, rec):
    """(the agent records above `rec` nearest first, the main-session owner entries met on the way)."""
    seen, above, mains = {rec["id"]}, [], []
    queue = [rec]
    while queue:
        for owner in queue.pop(0)["owners"]:
            agent_id = owner["agent_id"]
            if agent_id is None:
                mains.append(owner)
            elif agent_id not in seen:
                seen.add(agent_id)
                if agent_id in records:    # a missing or unparsable record ends its branch
                    above.append(records[agent_id])
                    queue.append(records[agent_id])
    return above, mains


def roots(records, rec):
    """The main sessions at the top of `rec`'s chains, as [{session_id, repo_root}] in `since` order, once each;
    [rec's root] when the owners lead to none ([] when it has no root either)."""
    mains = _walk_up(records, rec)[1]
    out, seen = [], set()
    for owner in sorted(mains, key=lambda o: o["since"] if isinstance(o.get("since"), str) else ""):
        if owner["session_id"] not in seen:
            seen.add(owner["session_id"])
            out.append({"session_id": owner["session_id"], "repo_root": owner.get("repo_root")})
    if out:
        return out
    return [dict(rec["root"])] if rec["root"] else []


def ancestors(records, rec):
    """The agent records above `rec`: its agent owners, theirs, and so on."""
    return _walk_up(records, rec)[0]


def descendants(records, rec):
    """The records whose owners name `rec`, followed down: the agents it opened or shares, directly or further."""
    below = {}
    for agent_id in sorted(records):
        for owner in records[agent_id]["owners"]:
            if owner["agent_id"] is not None:
                below.setdefault(owner["agent_id"], []).append(records[agent_id])
    seen, out = {rec["id"]}, []
    queue = [rec["id"]]
    while queue:
        for child in below.get(queue.pop(0), []):
            if child["id"] not in seen:
                seen.add(child["id"])
                out.append(child)
                queue.append(child["id"])
    return out


# -- notices -----------------------------------------------------------------------------------------------------

def _notice_lines(path):
    try:
        if not stat.S_ISREG(os.stat(path).st_mode):    # as for records
            return []
        with open(path, "rb") as fh:
            data = fh.read()
    except FileNotFoundError:
        return []
    return [line for line in data.split(b"\n") if line]


def _notice(line):
    try:
        entry = strict_json(line)
    except (ValueError, RecursionError):
        return None
    if isinstance(entry, dict) and entry.get("v") == 1 and type(entry.get("seq")) is int:
        return entry
    return None


def read_notices(root_session_id):
    """The retained notices of one root session, oldest first; a line that does not parse is left out."""
    return [e for e in map(_notice, _notice_lines(notices_path(root_session_id))) if e is not None]


def append_notice(root_session_id, kind, agent, name, text, dedupe=False):
    """Append a notice to the root's file, which keeps its last NOTICE_KEEP lines. Call it under lock(). With
    `dedupe`, nothing is written when a retained line has the same kind, agent and text. Returns the new notice,
    None when deduplicated."""
    path = notices_path(root_session_id)
    if kind not in NOTICE_KINDS:
        raise OrchError("unknown notice kind %.40r" % (kind,), 3)
    if agent is not None:
        _agent(agent)
    name, text = clean_text(name or ""), clean_text(text)
    lines = _notice_lines(path)
    entries = [e for e in map(_notice, lines) if e is not None]
    if dedupe and any((e.get("kind"), e.get("agent"), e.get("text")) == (kind, agent, text) for e in entries):
        return None
    entry = {"v": 1, "seq": entries[-1]["seq"] + 1 if entries else 1, "at": timestamp(), "kind": kind,
             "agent": agent, "name": name, "text": text}
    lines = lines[-(NOTICE_KEEP - 1):] + [json.dumps(entry, separators=(",", ":")).encode("utf-8")]
    make_dir(os.path.dirname(path))
    write_atomic(path, b"".join(line + b"\n" for line in lines))
    return entry
