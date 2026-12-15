"""orch fresh: the per-session "fresh start due" marker, the agent's decision on it, and the size of the session it is about.

orch marks a boundary (plan approved, a milestone ended, a task ended, a task started) or a checkpoint with `mark`. In a
big session `next_line` asks the agent for one recorded decision (`orch fresh decide clear|clear-cold|compact|keep`);
the orch-pane reads the marker (`orch fresh status`) and carries the decision out, then clears it (`orch fresh done`).
No decision = keep: the pane never starts fresh on size alone.

The marker is per session, in `<sessions.store_dir()>/fresh-due/<session id>.json`, not in status.md: the task-end
boundary's task is over by then. `{"due": {"key","task","boundary","milestone","at","told"[,"decision"]} | null, "done":
[keys]}`; a key once done is never marked again. A marker older than EXPIRY_SECS is dropped unacted, except one whose
decision is `clear-cold` (carried out on the user's next prompt once the cache is cold). The session's size is read from
the tail of its transcript (the last assistant row that is not a sidechain: input + cache read + cache creation).
"""
import json
import math
import os

from . import sessions
from .paths import OrchError, expanduser, require_write_allowed, write_atomic, writes_allowed

BOUNDARIES = ("approved", "milestone-end", "ended", "started", "checkpoint")
OUTCOMES = ("swapped", "skipped", "offered", "expired", "kept", "compacted")
ACTIONS = ("clear", "clear-cold", "compact", "keep")
REREAD_SHARE = 0.5      # D9: a clear is refused when re-reading the saved files plus the seed costs more than this share of the session
SEED_TOKENS = 200       # the fresh conversation's seed (about 800 characters) at 4 characters a token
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
    if due is not None and "decision" in due:
        decision = due["decision"]
        if not (isinstance(decision, dict) and decision.get("action") in ACTIONS):
            del due["decision"]         # old or malformed: undecided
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
    when nothing was written: no session, `fresh_boundary` off (a checkpoint ignores it: `fresh_checkpoint` only narrows
    what may be decided), writes not allowed, or the key already done. A checkpoint's key ends in the UTC minute."""
    sid = session_id(session)
    if sid is None or not writes_allowed() or (boundary != "checkpoint" and _setting("fresh_boundary") == "off"):
        return None
    key = "%s:%s" % (task_id, boundary) + (":M%s" % milestone if milestone is not None else "")
    if boundary == "checkpoint":
        key += ":" + sessions._now_text()[:16]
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


def _cold_clear(due):
    decision = due.get("decision")
    return isinstance(decision, dict) and decision.get("action") == "clear-cold"


def pending(sid):
    """The due marker (a dict) for the session, None when nothing is due. One older than EXPIRY_SECS is dropped unacted,
    unless its decision is `clear-cold` (it waits for the user's next prompt, however late)."""
    if sid is None:
        return None
    due = _load(sid)["due"]
    if due is None:
        return None
    if _expired(due) and not _cold_clear(due):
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


# -- what the agent is told ---------------------------------------------------------------------------------

def _mode(due):
    """`off`, `suggest` or `auto` for this marker: a checkpoint follows `fresh_checkpoint` (off narrows the choices, it does
    not silence the ask), a boundary follows `fresh_boundary`."""
    if due["boundary"] == "checkpoint":
        mode = _setting("fresh_checkpoint")
        return "auto" if mode == "off" else mode
    return _setting("fresh_boundary")


def _bar(due):
    return _setting("fresh_threshold_k") * 1000 if due["boundary"] == "checkpoint" else bar_tokens()


def _clear_allowed(due):
    return not (due["boundary"] == "checkpoint" and _setting("fresh_checkpoint") == "off")


def _choices(due, mode):
    """(usage, actions, after) of the decision ask for this marker."""
    if _clear_allowed(due):
        usage = '`orch fresh decide clear|clear-cold|compact|keep --reason "<why>" [--saved <files>] [--keep "<text>"]`'
        actions = ("clear: fresh now, --saved = every file a resume re-reads (re-reading them must cost at most half this "
                   "session); clear-cold: the same, on the user's next prompt once the cache has expired; "
                   "compact: keep the --keep text, for talk no file holds (do not re-read what it holds); keep: carry on")
        after = "after clear or compact end your turn and spawn nothing; after clear-cold or keep carry on"
        if mode == "suggest":
            after += " (a clear or clear-cold becomes an offer to the user)"
    else:
        usage = '`orch fresh decide compact|keep --reason "<why>" [--keep "<text>"]`'
        actions = ("compact: keep the --keep text, for talk no file holds (do not re-read what it holds); keep: carry on; "
                   "a clear is off at checkpoints")
        after = "after compact end your turn and spawn nothing; after keep carry on"
    return usage, actions, after


def _ask(due, size, mode):
    boundary = due["boundary"]
    usage, actions, after = _choices(due, mode)
    lead = {"ended": "after any reply you owe the user (give the summary first), ",
            "approved": "after any reply you owe the user, "}.get(boundary, "")
    return ("next: %sdecide this %s boundary once (session %s): %s. %s. %s. No decision = keep"
            % (lead, boundary, size, usage, actions, after))


def _decided(due, size, mode):
    decision = due["decision"]
    action = decision["action"]
    wake = "" if due["boundary"] == "ended" else " and wakes you"
    if action == "clear-cold":
        who = "orch-pane offers the user a fresh start when this turn ends" if mode == "suggest" else \
            "orch-pane starts this session fresh on the user's next prompt once the cache has expired"
        return "next: clear-cold decided (%s, %s tokens): carry on; %s" % (due["boundary"], size, who)
    if action == "compact":
        return ("next: compact decided (%s, %s tokens): end your turn now and spawn nothing; orch-pane compacts keeping what "
                "you named" % (due["boundary"], size))
    tail = "orch-pane offers the user a fresh start" if mode == "suggest" else "orch-pane starts this session fresh" + wake
    return ("next: clear decided (%s, %s tokens): end your turn now and spawn nothing; %s" % (due["boundary"], size, tail))


def next_line(sid):
    """The `next:` line for the agent when a decision is due and the session is big (or its size is unknown); None when
    nothing is due. A due marker on a small session is cleared (`skipped`). Sets `told` on the marker."""
    if sid is None:
        return None
    due = pending(sid)
    if due is None:
        return None
    mode = _mode(due)
    if mode == "off":
        return None
    tokens = session_tokens(sid)
    if tokens is not None and tokens < _bar(due):
        if writes_allowed():
            done(sid, due["key"], "skipped")
        return None
    state = _load(sid)
    if writes_allowed() and state["due"] is not None and state["due"]["key"] == due["key"] and not state["due"].get("told"):
        state["due"]["told"] = True
        _save(sid, state)
    size = _k(tokens)
    if "decision" in due:
        return _decided(due, size, mode)
    return _ask(due, size, mode)


def _reask(due, size, mode):
    usage, actions, after = _choices(due, mode)
    return ("next: a clear-cold decided at the %s boundary is still pending (session %s; it waits for a cold cache): decide "
            "again to replace it, or carry on to keep it: %s. %s. %s" % (due["boundary"], size, usage, actions, after))


def checkpoint_line(sid, task_id=None):
    """What `orch checkpoint` prints in a session at or over `fresh_threshold_k`. Nothing due: it marks a `checkpoint`
    boundary (key `<task>:checkpoint:<UTC minute>`) and asks for the decision. A pending clear-cold (it never expires, and
    the cache stays warm while the agent works): the ask again on that marker, which a new decision replaces and no
    decision keeps. None when the size is unknown or below the bar, there is no task, another marker is due (one its
    setting turned off is replaced), or the mark was not written (no session, key already done)."""
    tokens = session_tokens(sid)
    if tokens is None or tokens < _setting("fresh_threshold_k") * 1000 or not task_id:
        return None
    due = pending(sid)
    mode = _mode(due) if due is not None else "off"
    if mode != "off":       # a marker its setting silences (`off`) is replaced by the checkpoint's own
        return _reask(due, _k(tokens), mode) if _cold_clear(due) else None
    if mark(task_id, "checkpoint", session=sid) is None:
        return None
    return next_line(sid)


# -- the decision --------------------------------------------------------------------------------------------

def _saved_paths(saved):
    """Absolute paths of `saved` (each a path, or a comma-joined list of them); a missing one or a directory is refused."""
    paths = []
    for item in saved or []:
        for part in str(item).split(","):
            part = part.strip()
            if part:
                paths.append(os.path.abspath(expanduser(part)))
    for path in paths:
        if not os.path.exists(path):
            raise OrchError("--saved: no such file: %s; nothing written" % path, 1)
        if os.path.isdir(path):
            raise OrchError("--saved: %s is a directory; name the files a resume must read; nothing written" % path, 1)
    return paths


def _journal(due, decision, tokens):
    """Append a `fresh_decision` line to the marker's task journal when its task dir exists. Never raises."""
    try:
        from . import cli, journal as jr, status as st
        from .paths import TaskLock, orch_root, now
        repo, _, slug = str(due.get("task") or "").partition("/")
        task_dir = os.path.join(orch_root(), repo, slug)
        if not repo or not slug or not os.path.isdir(task_dir):
            return
        pairs = [("boundary", "=", due["boundary"]), ("action", "=", decision["action"]), ("reason", "=", decision["reason"]),
                 ("saved", ":=", json.dumps(decision["saved"])),
                 ("tokens", ":=", json.dumps(tokens)), ("reread_tokens", ":=", json.dumps(decision.get("reread_tokens")))]
        if decision.get("keep"):
            pairs.append(("keep", "=", decision["keep"]))
        schema = jr.load_schema()
        with TaskLock(task_dir):
            spath = cli.status_path(task_dir)
            program, auto_ms = cli.program_info(st.Status.load(spath)) if os.path.exists(spath) else (False, None)
            rec, _ = jr.build_record(schema, "fresh_decision", pairs, now(), repo, slug, program, auto_ms)
            jr.append(os.path.join(task_dir, "journal.jsonl"), jr.encode(rec))
    except Exception as exc:
        from .paths import warn_stderr
        warn_stderr("fresh decision journal: %s" % (str(exc).splitlines()[0] if str(exc) else type(exc).__name__))


def decide(sid, action, reason, saved=None, keep=None):
    """Record the agent's decision on the due marker (the last one wins); `keep` closes the marker as `kept`. Raises OrchError
    (exit 1, nothing written) on a bad argument, nothing due, or a clear whose re-read costs more than REREAD_SHARE of the
    session (D9). Returns the decision dict."""
    if action not in ACTIONS:
        raise OrchError("action must be one of: %s (got %r)" % (" | ".join(ACTIONS), action), 1)
    reason = (reason or "").strip()
    if not reason:
        raise OrchError("--reason is required: say why", 1)
    keep = (keep or "").strip() or None
    if action == "compact" and keep is None:
        raise OrchError("compact needs --keep: what the compaction must keep", 1)
    if sid is None:
        raise OrchError("no session: give --session ID or run inside a session (CLAUDE_CODE_SESSION_ID)", 1)
    due = pending(sid)
    if due is None:
        raise OrchError("nothing due: no fresh-start marker for this session", 1)
    tokens = session_tokens(sid)
    paths, reread = [], None
    if action in ("clear", "clear-cold"):
        if not _clear_allowed(due):
            raise OrchError("%s is off at a checkpoint (fresh_checkpoint is off): decide compact or keep" % action, 1)
        if not saved:
            raise OrchError("%s needs --saved: the files a resume must re-read" % action, 1)
        paths = _saved_paths(saved)
        if not paths:
            raise OrchError("%s needs --saved: the files a resume must re-read" % action, 1)
        reread = math.ceil(sum(os.path.getsize(p) for p in paths) / 4) + SEED_TOKENS
        if tokens is None or reread > tokens * REREAD_SHARE:
            raise OrchError("%s refused: re-read ~%dK vs session %s; a clear is worth it only when re-reading what it needs "
                            "costs at most %d%% of the session (save more of the state in files, or compact or keep)"
                            % (action, math.ceil(reread / 1000), _k(tokens), round(REREAD_SHARE * 100)), 1)
    decision = {"action": action, "reason": reason, "saved": paths, "keep": keep, "at": sessions._now_text(),
                "reread_tokens": reread, "tokens": tokens}
    if action == "keep":
        done(sid, due["key"], "kept")
    else:
        state = _load(sid)
        state["due"]["decision"] = decision
        _save(sid, state)
    _journal(due, decision, tokens)
    return decision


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

USAGE = ("usage: orch fresh status [--session ID] [--json] | orch fresh done KEY --outcome swapped|skipped|offered|kept|compacted "
         "[--session ID] | orch fresh decide clear|clear-cold|compact|keep --reason TEXT [--saved P[,P...]] [--keep TEXT] [--session ID]")


def cmd_fresh(ns, extra):
    if ns.session is not None and session_id(ns.session) is None:
        raise OrchError("bad session id %r: give the full session id" % ns.session, 1)
    sid = session_id(ns.session)
    if ns.action != "decide" and (ns.reason is not None or ns.saved or ns.keep is not None):
        raise OrchError(USAGE, 1)
    if ns.action == "status":
        if ns.key is not None or ns.outcome is not None:
            raise OrchError(USAGE, 1)
        due = pending(sid)
        tokens = session_tokens(sid) if due is not None else None
        bar = _bar(due) if due is not None else bar_tokens()
        if ns.json:
            print(json.dumps({"session": sid, "due": due, "tokens": tokens, "bar": bar}, ensure_ascii=False))
        elif sid is None:
            print("due: none (no session)")
        elif due is None:
            print("due: none")
        else:
            decision = due.get("decision")
            print("due: %s (%s, %s tokens, bar %dK, %s%s)" % (due["key"], due["boundary"], _k(tokens), bar // 1000,
                                                              "told" if due.get("told") else "not told",
                                                              ", decided: " + decision["action"] if decision else ""))
        return 0
    if ns.action == "decide":
        if ns.json or ns.outcome is not None or not ns.key:
            raise OrchError(USAGE, 1)
        require_write_allowed()
        decision = decide(sid, ns.key, ns.reason, ns.saved, ns.keep)
        extra = ""
        if decision["reread_tokens"] is not None:
            extra = " (re-read ~%dK vs session %s)" % (math.ceil(decision["reread_tokens"] / 1000), _k(decision["tokens"]))
        print("decided: %s%s" % (decision["action"], extra))
        return 0
    if ns.json or not ns.key or ns.outcome not in ("swapped", "skipped", "offered", "kept", "compacted"):
        raise OrchError(USAGE, 1)
    if sid is None:
        raise OrchError("no session: give --session ID or run inside a session (CLAUDE_CODE_SESSION_ID)", 1)
    require_write_allowed()
    done(sid, ns.key, ns.outcome)
    print("done: %s (%s)" % (ns.key, ns.outcome))
    return 0


def register(add):
    sp = add("fresh", cmd_fresh, "the fresh-start-due marker of this session: status [--json] | done KEY --outcome ... | "
                                 "decide clear|clear-cold|compact|keep --reason TEXT [--saved P[,P...]] [--keep TEXT]")
    sp.add_argument("action", choices=["status", "done", "decide"])
    sp.add_argument("key", nargs="?", default=None, help="done: the marker's key; decide: the action")
    sp.add_argument("--outcome", default=None)
    sp.add_argument("--reason", default=None, help="decide: why (journaled)")
    sp.add_argument("--saved", action="append", default=None, help="decide clear|clear-cold: the files a resume must re-read (comma-separated or repeated)")
    sp.add_argument("--keep", default=None, help="decide compact: what the compaction keeps")
    sp.add_argument("--session", default=None, help="session id (default: CLAUDE_CODE_SESSION_ID)")
    sp.add_argument("--json", action="store_true")
