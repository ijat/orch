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

from .paths import OrchError, TaskLock, data_root, is_link, now, remove_link, require_write_allowed, write_atomic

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


def held(rec):
    """D21: an idle agent whose own session reports background work in flight (`background` is exactly true). Not
    `busy` (the state list is unchanged); its owners count it as busy below them (`busy_below`)."""
    return rec.get("state") == "idle" and rec.get("background") is True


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


def named_sessions(records):
    """{session id: the first agent id (sorted) whose record names it}, for every session a record names, closed ones
    too: as its own, as an owner or as its root. Such a session is part of a chain, and `adopt` refuses it."""
    named = {}
    for agent_id in sorted(records):
        rec = records[agent_id]
        sids = [rec["session_id"]] + [o["session_id"] for o in rec["owners"]]
        if rec["root"]:
            sids.append(rec["root"]["session_id"])
        for sid in sids:
            named.setdefault(sid, agent_id)
    return named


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


def busy_below(records, rec):
    """D21: the descendants of `rec` that are busy or held. Every idle act an opener takes because nothing below it is
    busy reads this: poll's `self.busy` and `close`'s refusal."""
    return [d for d in descendants(records, rec) if busy(d) or held(d)]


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


def notice_roots(root_entries, kind, agent, name, text, dedupe=False):
    """append_notice for every root in [{session_id, …}] (once per session id). Call it under lock()."""
    seen = set()
    for entry in root_entries:
        sid = entry.get("session_id") if isinstance(entry, dict) else None
        if is_uuid(sid) and sid not in seen:
            seen.add(sid)
            append_notice(sid, kind, agent, name, text, dedupe)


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


# -- task files, permission classes and the inbox ----------------------------------------------------------------

TASK_LIMIT = 64 * 1024              # bytes of UTF-8, for a first task and a message alike
MESSAGE_KINDS = ("message", "task", "adopted", "check", "check-result")
CLASSES = {"default": "prompting", "acceptEdits": "prompting", "plan": "prompting", "auto": "prompting",
           "bypassPermissions": "bypassing"}    # D11 as revised: anything else is unknown
CLASS_NAMES = ("prompting", "bypassing")
UNKNOWN_CLASS = "unknown"           # a message's `from.class` when the sender's mode was not known as it was sent
SEQ_RE = re.compile(r"[0-9]{1,18}")
MESSAGE_NAME_RE = re.compile(r"([1-9][0-9]{0,17})\.json")
MESSAGE_FILE_LIMIT = 8 * TASK_LIMIT    # JSON escapes make up to 6 bytes of one byte of text


def check_text(text):
    """`text` when it is at most TASK_LIMIT bytes of UTF-8, else OrchError 2 (nothing is ever truncated)."""
    try:
        size = len(text.encode("utf-8"))
    except (AttributeError, UnicodeError):
        raise OrchError("the text is not valid UTF-8", 2)
    if size > TASK_LIMIT:
        raise OrchError("the text is %d bytes; at most %d are allowed (nothing was cut or written)" % (size, TASK_LIMIT), 2)
    return text


UNKNOWN_MODE_MESSAGE = ("this session's permission mode is not known to orch yet (orch learns it from its hooked tool "
                        "calls); nothing was sent")


def require_known_class(session_id):
    """The session's class (`prompting` or `bypassing`), else OrchError 2 (D24): text from a session of unknown class
    could never be handed out by the read side, so no writer queues it."""
    cls = session_class(session_id)
    if cls is None:
        raise OrchError(UNKNOWN_MODE_MESSAGE, 2)
    return cls


def write_task(agent_id, text, opener_session_id, opener_agent_id=None):
    """Write the agent's first-task file, stamped with the opener's permission class as it is now (`unknown` when its
    mode is not known) and with who the opener is, so the reply goes to it and not to an older owner of a reopened
    agent: `{"v":1,"at","class","from":{"session_id","agent_id"},"text"}`. The class rule of the inbox holds for it
    too: take-task hands it only to a session of that class (S2). An opener whose class is unknown writes nothing (D24, exit 2). Call it under
    lock()."""
    cls = require_known_class(_session(opener_session_id))
    sender = {"session_id": opener_session_id, "agent_id": opener_agent_id}
    task = {"v": 1, "at": timestamp(), "class": cls, "from": sender, "text": check_text(text)}
    make_dir(root())
    write_atomic(task_path(agent_id), (json.dumps(task, sort_keys=True) + "\n").encode("utf-8"))


def remove_file(path):
    """Delete one store file; a missing one is fine. Call it under lock()."""
    require_write_allowed()
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def _task_from(value):
    """A task file's `from` as {"session_id", "agent_id"}; None when it has none (written by an older orch) or an odd one."""
    if not isinstance(value, dict) or not is_uuid(value.get("session_id")):
        return None
    agent_id = value.get("agent_id")
    if agent_id is not None and not is_agent_id(agent_id):
        return None
    return {"session_id": value["session_id"], "agent_id": agent_id}


def read_task(agent_id):
    """(there, task) for the agent's first-task file: (False, None) when there is none; (True, None) when it is there
    but is no regular file or does not hold write_task's stamped shape (such a file is held, never handed out); else
    (True, {"at", "class", "from", "text"}), an odd class made `unknown` and an odd `from` None. It only reads: the taker deletes it."""
    path = task_path(agent_id)
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):    # a link, FIFO or folder: never followed or opened
            return True, None
        with open(path, "rb") as fh:
            data = fh.read(MESSAGE_FILE_LIMIT + 1)
    except FileNotFoundError:
        return False, None
    except OSError:
        return True, None
    if len(data) > MESSAGE_FILE_LIMIT:
        return True, None
    try:
        task = strict_json(data)
        if not (isinstance(task, dict) and type(task.get("v")) is int and task["v"] == 1
                and isinstance(task.get("at"), str) and isinstance(task.get("class"), str)):
            return True, None
        text = check_text(task["text"])
    except (ValueError, KeyError, TypeError, RecursionError, OrchError):
        return True, None
    return True, {"at": task["at"], "class": task["class"] if task["class"] in CLASS_NAMES else UNKNOWN_CLASS,
                  "from": _task_from(task.get("from")), "text": text}


def _kept_next(path):
    """The seq the inbox in dir `path` must hand out next: the larger of a valid `.next` and the highest regular
    message file + 1. None when neither exists (nothing to keep). A link or an odd entry carries no seq."""
    nxt = None
    next_path = os.path.join(path, ".next")
    try:
        if stat.S_ISREG(os.lstat(next_path).st_mode):
            with open(next_path, "rb") as fh:
                text = fh.read(32).decode("ascii").strip()
            if SEQ_RE.fullmatch(text):
                nxt = int(text)
    except (OSError, UnicodeError):
        pass
    for name in os.listdir(path):
        match = MESSAGE_NAME_RE.fullmatch(name)
        if match is None:
            continue
        try:
            regular = stat.S_ISREG(os.lstat(os.path.join(path, name)).st_mode)
        except OSError:
            continue
        if regular:
            nxt = max(nxt or 1, int(match.group(1)) + 1)
    return nxt


def remove_inbox(session_id):
    """Delete the messages in the session's inbox, never its seq counter (D15: `.next` holds the next seq, never
    reused, so a message queued after a release or a forget cannot be mistaken for an earlier one with the same
    seq). Keeps the dir with only `.next` when the inbox ever held a message; a link at the path goes, its target
    stays. Call it under lock()."""
    path = inbox_dir(session_id)
    require_write_allowed()
    if is_link(path):                   # a symlink, or a Windows junction (islink is False for one): never its target
        remove_link(path)
        return
    if os.path.lexists(path) and not os.path.isdir(path):
        os.unlink(path)
        return
    if not os.path.isdir(path):
        return
    keep = _kept_next(path)
    for name in os.listdir(path):
        full = os.path.join(path, name)
        if name == ".next" and keep is not None and os.path.isfile(full) and not is_link(full):
            continue                    # rewritten below
        if is_link(full):
            remove_link(full)
        elif os.path.isdir(full):
            raise OrchError("unexpected directory in %s; nothing more removed" % path, 3)
        else:
            os.unlink(full)
    if keep is None:
        os.rmdir(path)
    else:
        write_atomic(os.path.join(path, ".next"), ("%d\n" % keep).encode("ascii"))


def session_mode(session_id):
    """The mode in the session's mode file (pa_gate.note_mode) when it is one of CLASSES' names, else None."""
    try:
        path = mode_path(session_id)
        if not stat.S_ISREG(os.stat(path).st_mode):    # a FIFO would block
            return None
        with open(path, "rb") as fh:
            mode = fh.read(64).decode("ascii").strip()
    except (OSError, UnicodeError, OrchError):
        return None
    return mode if mode in CLASSES else None


def session_class(session_id):
    """`prompting` or `bypassing` from the session's mode file (pa_gate.note_mode), None when unknown."""
    return CLASSES.get(session_mode(session_id))


def _next_seq(folder):
    seq = 1
    try:
        with open(os.path.join(folder, ".next"), "rb") as fh:
            text = fh.read(32).decode("ascii").strip()
        if SEQ_RE.fullmatch(text):
            seq = int(text)
    except (OSError, UnicodeError):
        pass
    try:
        names = os.listdir(folder)
    except FileNotFoundError:
        names = []
    for name in names:
        stem = name[:-len(".json")] if name.endswith(".json") else ""
        if SEQ_RE.fullmatch(stem):
            seq = max(seq, int(stem) + 1)
    return seq


def queue_message(receiver_session_id, sender, kind, text):
    """Write `inbox/<receiver>/<seq>.json` (D9: `.next` holds the next seq, never reused). `sender` is
    {session_id, agent_id, name}; its class is read from its mode file now, and a sender whose class is unknown
    writes nothing (D24, exit 2). Call it under lock(). Returns the message."""
    folder = inbox_dir(receiver_session_id)
    if kind not in MESSAGE_KINDS:
        raise OrchError("unknown message kind %.40r" % (kind,), 3)
    sid = _session(sender.get("session_id"))
    agent = sender.get("agent_id")
    if agent is not None:
        _agent(agent)
    check_text(text)
    cls = require_known_class(sid)
    make_dir(folder)
    seq = _next_seq(folder)
    msg = {"v": 1, "seq": seq, "at": timestamp(), "kind": kind, "text": text,
           "from": {"session_id": sid, "agent_id": agent, "name": clean_text(sender.get("name") or ""),
                    "class": cls}}
    write_atomic(os.path.join(folder, "%d.json" % seq), (json.dumps(msg, sort_keys=True) + "\n").encode("utf-8"))
    write_atomic(os.path.join(folder, ".next"), ("%d\n" % (seq + 1)).encode("ascii"))
    return msg


def _message(path, seq):
    """The message in `path` with only its known keys (the sender's name cleaned, an odd class made `unknown`), or None
    when the file does not hold message `seq`."""
    try:
        if not stat.S_ISREG(os.stat(path).st_mode):    # as for records
            return None
        with open(path, "rb") as fh:
            data = fh.read(MESSAGE_FILE_LIMIT + 1)
        if len(data) > MESSAGE_FILE_LIMIT:
            return None
        msg = strict_json(data)
        sender = msg["from"]
        if not (type(msg["v"]) is int and msg["v"] == 1 and type(msg["seq"]) is int and msg["seq"] == seq
                and msg["kind"] in MESSAGE_KINDS and isinstance(msg["at"], str)
                and is_uuid(sender["session_id"]) and isinstance(sender["name"], str)
                and (sender["agent_id"] is None or is_agent_id(sender["agent_id"]))):
            return None
        check_text(msg["text"])
        cls = sender["class"] if sender["class"] in CLASS_NAMES else UNKNOWN_CLASS
        return {"v": 1, "seq": seq, "at": msg["at"], "kind": msg["kind"], "text": msg["text"],
                "from": {"session_id": sender["session_id"], "agent_id": sender["agent_id"],
                         "name": clean_text(sender["name"]), "class": cls}}
    except (OSError, ValueError, KeyError, TypeError, RecursionError, OrchError):
        return None


def pending_messages(session_id):
    """The session's queued messages, lowest seq first. A file that is not a message is left out."""
    folder = inbox_dir(session_id)
    try:
        names = os.listdir(folder)
    except (FileNotFoundError, NotADirectoryError):
        return []
    found = []
    for name in names:
        match = MESSAGE_NAME_RE.fullmatch(name)
        msg = _message(os.path.join(folder, name), int(match.group(1))) if match else None
        if msg is not None:
            found.append(msg)
    return sorted(found, key=lambda m: m["seq"])


def remove_message(session_id, seq):
    """Delete one queued message (D9: an acked one goes). Call it under lock()."""
    remove_file(os.path.join(inbox_dir(session_id), "%d.json" % seq))
