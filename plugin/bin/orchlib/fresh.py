"""orch fresh: the per-session "fresh start due" marker, and the size of the session it is about.

orch marks a boundary (plan approved, a milestone ended, a task ended, a task started) with `mark`; the orch-pane
reads the marker at a turn end (`orch fresh status`) and swaps a big, idle session for a fresh one, then clears it
(`orch fresh done`). `next_line` is what `orch checkpoint` and the boundary commands print so the agent ends its turn.

The marker is per session, in `<sessions.store_dir()>/fresh-due/<session id>.json`, not in status.md: the task-end
boundary's task is over by then. `{"due": {"key","task","boundary","milestone","at","told"} | null, "done": [keys]}`;
a key once done is never marked again. A marker older than EXPIRY_SECS is dropped unacted. The session's size is read
from the tail of its transcript (the last assistant row that is not a sidechain: input + cache read + cache creation).
"""
import json
import os

from . import sessions
from .paths import OrchError, require_write_allowed, write_atomic, writes_allowed

BOUNDARIES = ("approved", "milestone-end", "ended", "started")
OUTCOMES = ("swapped", "skipped", "offered", "expired")
EXPIRY_SECS = 3 * 3600
DONE_KEEP = 50
TAIL_MAX = 1024 * 1024
PRUNE_DAYS = 7
DIRNAME = "fresh-due"


# -- the session and the file --------------------------------------------------------------------------------

def session_id(arg=None):
    """The session id from `arg`, else CLAUDE_CODE_SESSION_ID; None when there is none or it is not a UUID (it names a file)."""
    text = (arg if arg is not None else os.environ.get("CLAUDE_CODE_SESSION_ID") or "").strip().lower()
    return text if sessions.UUID_RE.match(text) else None


def _folder():
    return os.path.join(sessions.store_dir(), DIRNAME)


def _path(sid):
    return os.path.join(_folder(), sid + ".json")


def _load(sid):
    """{"due": dict | None, "done": [str]}; anything unreadable or malformed reads as empty."""
    data = sessions._read(_path(sid)) or {}
    due = data.get("due")
    if not isinstance(due, dict) or not isinstance(due.get("key"), str):
        due = None
    done = data.get("done")
    done = [k for k in done if isinstance(k, str)] if isinstance(done, list) else []
    return {"due": due, "done": done[-DONE_KEEP:]}


def _save(sid, state):
    state = {"due": state["due"], "done": state["done"][-DONE_KEEP:]}
    os.makedirs(_folder(), mode=0o700, exist_ok=True)
    write_atomic(_path(sid), (json.dumps(state, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8"), mode=0o600)


def _setting(name):
    from . import settings
    return settings.get(name)


# -- the marker ----------------------------------------------------------------------------------------------

def mark(task_id, boundary, milestone=None, session=None):
    """Mark `boundary` of `task_id` (`<repo>/<slug>`) as a fresh-start point for this session. Returns the key, or None
    when nothing was written: no session, `fresh_boundary` off, writes not allowed, or the key already done."""
    sid = session_id(session)
    if sid is None or not writes_allowed() or _setting("fresh_boundary") == "off":
        return None
    key = "%s:%s" % (task_id, boundary) + (":M%s" % milestone if milestone is not None else "")
    state = _load(sid)
    if key in state["done"]:
        return None
    state["due"] = {"key": key, "task": task_id, "boundary": boundary, "milestone": milestone,
                    "at": sessions._now_text(), "told": False}
    try:
        _save(sid, state)
    except OSError:
        return None
    return key


def _expired(due):
    at = sessions._epoch(due.get("at"))
    return at is None or sessions._now_epoch() - at > EXPIRY_SECS


def done(sid, key, outcome):
    """Clear the marker when its key is `key` and remember the key as done (the last DONE_KEEP). An unknown key is only
    remembered. `outcome` is one of OUTCOMES."""
    if outcome not in OUTCOMES:
        raise OrchError("outcome must be one of: %s (got %r)" % (" | ".join(OUTCOMES), outcome), 1)
    state = _load(sid)
    if state["due"] is not None and state["due"]["key"] == key:
        state["due"] = None
    state["done"] = [k for k in state["done"] if k != key] + [key]
    _save(sid, state)


def pending(sid):
    """The due marker (a dict) for the session, None when nothing is due. One older than EXPIRY_SECS is dropped unacted."""
    if sid is None:
        return None
    due = _load(sid)["due"]
    if due is None:
        return None
    if _expired(due):
        if writes_allowed():        # a development copy told nowhere to write only reads
            try:
                done(sid, due["key"], "expired")
            except (OSError, OrchError):
                pass
        return None
    return due


# -- the session's size --------------------------------------------------------------------------------------

def session_tokens(sid):
    """Tokens in the session's context: input + cache read + cache creation of the last assistant row that is not a
    sidechain, read from the transcript's tail (at most TAIL_MAX bytes). None when unreadable or no such row."""
    if sid is None:
        return None
    try:
        _, _, path = sessions.find_session(sid)
        if path is None:
            return None
        with open(path, "rb") as fh:
            size = os.fstat(fh.fileno()).st_size
            offset = max(0, size - TAIL_MAX)
            fh.seek(offset)
            data = fh.read()
    except (OSError, OrchError):
        return None
    lines = data.decode("utf-8", errors="replace").split("\n")
    if offset > 0:
        lines = lines[1:]       # the first line of a tail read from the middle is cut
    for line in reversed(lines):
        if '"usage"' not in line or '"assistant"' not in line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("type") != "assistant" or row.get("isSidechain"):
            continue
        message = row.get("message")
        usage = message.get("usage") if isinstance(message, dict) else None
        if not isinstance(usage, dict):
            continue
        total = sum(v for v in (usage.get("input_tokens"), usage.get("cache_read_input_tokens"),
                                usage.get("cache_creation_input_tokens")) if type(v) is int)
        if total > 0:       # a synthetic row (an interrupt notice) carries no usage: not the context's size
            return total
    return None


def bar_tokens():
    return _setting("fresh_boundary_k") * 1000


def _k(tokens):
    return "?K" if tokens is None else "%dK" % round(tokens / 1000)


# -- what the agent is told ----------------------------------------------------------------------------------

def next_line(sid):
    """The `next:` line for the agent when a fresh start is due and the session is big (or its size is unknown); None when
    nothing is due. A due marker on a small session is cleared (`skipped`). Sets `told` on the marker."""
    mode = _setting("fresh_boundary")
    if sid is None or mode == "off":
        return None
    due = pending(sid)
    if due is None:
        return None
    tokens = session_tokens(sid)
    if tokens is not None and tokens < bar_tokens():
        if writes_allowed():
            done(sid, due["key"], "skipped")
        return None
    state = _load(sid)
    if writes_allowed() and state["due"] is not None and state["due"]["key"] == due["key"] and not state["due"].get("told"):
        state["due"]["told"] = True
        _save(sid, state)
    size = _k(tokens)
    boundary = due["boundary"]
    if mode == "suggest":
        return "next: this session is %s at a boundary; the user may start fresh from orch-pane; carry on" % size
    if boundary in ("approved", "ended"):
        tail = "orch-pane starts this session fresh" + ("" if boundary == "ended" else " and wakes you")
        return ("next: after any reply you owe the user, end your turn now and spawn nothing; a fresh start is due "
                "(%s, %s tokens): %s" % (boundary, size, tail))
    return ("next: a fresh start is due (%s, %s tokens): end your turn now and spawn nothing; "
            "orch-pane starts this session fresh and wakes you" % (boundary, size))


def checkpoint_line(sid):
    """What `orch checkpoint` prints when nothing is due and the session is at or over `fresh_threshold_k`: the agent's own
    choice between a fresh start and a compaction. None when the size is unknown or below the bar."""
    tokens = session_tokens(sid)
    if tokens is None or tokens < _setting("fresh_threshold_k") * 1000:
        return None
    if _setting("fresh_checkpoint") == "off":       # fresh_when_idle would answer `off`: only the compaction is left
        return ("next: this session is %s: call mcp__orch__compact_when_idle with what to keep if useful talk is not in the "
                "task files, then end the turn" % _k(tokens))
    return ("next: this session is %s: call mcp__orch__fresh_when_idle (everything needed is in the task files) or "
            "compact_when_idle with what to keep, then end the turn" % _k(tokens))


# -- housekeeping --------------------------------------------------------------------------------------------

def prune_files(days=PRUNE_DAYS, now=None):
    """Unlink the marker files not modified for `days` (regular `<uuid>.json` files directly in fresh-due/). Returns the count."""
    if not writes_allowed():
        return 0
    folder = _folder()
    now = sessions._now_epoch() if now is None else now
    gone = 0
    try:
        with os.scandir(folder) as it:
            names = sorted(e.name for e in it if e.name.endswith(".json") and sessions.UUID_RE.match(e.name[:-5])
                           and e.is_file(follow_symlinks=False))
    except OSError:
        return 0
    for name in names:
        path = os.path.join(folder, name)
        try:
            if now - os.lstat(path).st_mtime > days * 86400:
                os.unlink(path)
                gone += 1
        except OSError:
            pass
    return gone


# -- the command ---------------------------------------------------------------------------------------------

def cmd_fresh(ns, extra):
    if ns.session is not None and session_id(ns.session) is None:
        raise OrchError("bad session id %r: give the full session id" % ns.session, 1)
    sid = session_id(ns.session)
    if ns.action == "status":
        if ns.key is not None or ns.outcome is not None:
            raise OrchError("usage: orch fresh status [--session ID] [--json] | orch fresh done KEY --outcome swapped|skipped|offered [--session ID]", 1)
        due = pending(sid)
        tokens = session_tokens(sid) if due is not None else None
        bar = bar_tokens()
        if ns.json:
            print(json.dumps({"session": sid, "due": due, "tokens": tokens, "bar": bar}, ensure_ascii=False))
        elif sid is None:
            print("due: none (no session)")
        elif due is None:
            print("due: none")
        else:
            print("due: %s (%s, %s tokens, bar %dK, %s)" % (due["key"], due["boundary"], _k(tokens), bar // 1000,
                                                           "told" if due.get("told") else "not told"))
        return 0
    if ns.json or not ns.key or ns.outcome not in ("swapped", "skipped", "offered"):
        raise OrchError("usage: orch fresh done KEY --outcome swapped|skipped|offered [--session ID]", 1)
    if sid is None:
        raise OrchError("no session: give --session ID or run inside a session (CLAUDE_CODE_SESSION_ID)", 1)
    require_write_allowed()
    done(sid, ns.key, ns.outcome)
    print("done: %s (%s)" % (ns.key, ns.outcome))
    return 0


def register(add):
    sp = add("fresh", cmd_fresh, "the fresh-start-due marker of this session: status [--json] | done KEY --outcome swapped|skipped|offered")
    sp.add_argument("action", choices=["status", "done"])
    sp.add_argument("key", nargs="?", default=None)
    sp.add_argument("--outcome", default=None)
    sp.add_argument("--session", default=None, help="session id (default: CLAUDE_CODE_SESSION_ID)")
    sp.add_argument("--json", action="store_true")
