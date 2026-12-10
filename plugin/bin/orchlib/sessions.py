"""orch sessions: a small record of every terminal Claude Code session (setting `session_tracking`, default on).

`orch hook session` (SessionStart, UserPromptSubmit, Stop, SessionEnd) writes one JSON file per session,
`<data root>/sessions/<session id>.json` (`<ORCH_DIR>/.sessions/` when only ORCH_DIR is set, as settings.py does for its
file): directory 0700, files 0600, replaced atomically. The record is a cache that the transcripts could rebuild:
id, cwd, repo (git toplevel), transcript, pid, proc_started (Claude Code's startedAt, ms), started, last_active,
last_event, source, ended (the SessionEnd reason), title (Claude Code's name for the session), first_prompt and
last_prompt (each cut to 300 characters), hidden, task (`<repo>/<slug>` once the session drove an active task).
The user's text is stored cut short, in owner-only files.

Only `cli` sessions are recorded (a headless `-p` or SDK run is `sdk-cli`), and no subagent event. The hook always
exits 0 and writes nothing to stdout or stderr: a UserPromptSubmit hook's stdout becomes context and a Stop hook's
output can block the turn.

Readers: `orch sessions [--json] [--all] [--days N]`, `orch sessions hide|unhide <id or prefix>`.
"""
import datetime
import json
import os
import re
import stat
import subprocess
import sys
import unicodedata

from . import status as st
from .paths import OrchError, data_root, orch_root, require_write_allowed, task_names, user_home, write_atomic, writes_allowed

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
EVENTS = ("SessionStart", "UserPromptSubmit", "Stop", "SessionEnd")
PROMPT_CUT = 300
TITLE_CUT = 200
KEEP_DAYS = 60                  # SessionStart unlinks records idle longer than this
GIT_TIMEOUT = 5
# A prompt that is not the user's own: the fresh start's seed, a pane prompt, a plugin's message (the tests of
# plugin/hooks/pane/lib.ts lastUserTexts, verbatim).
SEED_START = "orch started this conversation fresh to save tokens"
PANE_START = "orch-pane: "
PLUGIN_MESSAGE_RE = re.compile(r"^The \S+ plugin sent a message:")
TIME_FORMATS = ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%MZ")


def store_dir():
    """Where the records live: under ORCH_DIR alone (a development copy) `<ORCH_DIR>/.sessions`, else `<data root>/sessions`."""
    if os.environ.get("ORCH_DATA"):
        return os.path.join(data_root(), "sessions")
    if os.environ.get("ORCH_DIR"):
        return os.path.join(os.environ["ORCH_DIR"], ".sessions")
    return os.path.join(data_root(), "sessions")


def claude_sessions_dir(env=None):
    """Claude Code's own session registry (`<home>/sessions/<pid>.json`); ORCH_USAGE_HOME moves it, as for usage.py."""
    env = os.environ if env is None else env
    return os.path.join(env.get("ORCH_USAGE_HOME") or os.path.join(user_home(), ".claude"), "sessions")


def enabled():
    """The setting `session_tracking`, read without any warning on stderr (the hook must print nothing)."""
    from . import settings
    default, allowed = settings.SETTINGS["session_tracking"]
    value = settings.load(warn=False).get("session_tracking")
    return (value if value in allowed else default) == "on"


# -- time ----------------------------------------------------------------------------------------------------

def _epoch(text):
    if not isinstance(text, str):
        return None
    for fmt in TIME_FORMATS:
        try:
            return datetime.datetime.strptime(text, fmt).replace(tzinfo=datetime.timezone.utc).timestamp()
        except ValueError:
            pass
    return None


def _now_text(env=None):
    """UTC `2026-01-02T03:04:05Z`; ORCH_NOW (a test's fixed clock) wins when it parses."""
    env = os.environ if env is None else env
    fixed = env.get("ORCH_NOW")
    if fixed and _epoch(fixed) is not None:
        return fixed
    return datetime.datetime.now(datetime.timezone.utc).strftime(TIME_FORMATS[0])


def _now_epoch(env=None):
    return _epoch(_now_text(env))


# -- files ---------------------------------------------------------------------------------------------------

def _read(path):
    """A record file's dict, None when it is not a regular file holding a JSON object (never follows a link)."""
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return None
        with open(path, "rb") as fh:
            data = json.loads(fh.read().decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _write(path, rec):
    folder = os.path.dirname(path)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    write_atomic(path, (json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8"), mode=0o600)


def _record_names(folder):
    """The `<uuid>.json` regular files of the store (names), never following a link, never recursing."""
    try:
        with os.scandir(folder) as it:
            return sorted(e.name for e in it if e.name.endswith(".json") and UUID_RE.match(e.name[:-5])
                          and e.is_file(follow_symlinks=False))
    except OSError:
        return []


def load_all(max_age_days=None):
    """Every record, newest activity first; [] when tracking is off. `max_age_days` drops the older ones."""
    if not enabled():
        return []
    folder = store_dir()
    now = _now_epoch()
    out = []
    for name in _record_names(folder):
        rec = _read(os.path.join(folder, name))
        if rec is None or rec.get("id") != name[:-5]:
            continue
        if max_age_days is not None:
            at = _epoch(rec.get("last_active"))
            if at is not None and now - at > max_age_days * 86400:
                continue
        out.append(rec)
    out.sort(key=lambda r: (_epoch(r.get("last_active")) or 0, r.get("started") or ""), reverse=True)
    return out


def prune(days=KEEP_DAYS, now=None):
    """Unlink the records idle for more than `days` (last_active, else the file's mtime); only regular `<uuid>.json`
    files directly in the store, never a link or another name, never recursing. Returns how many went."""
    folder = store_dir()
    now = _now_epoch() if now is None else now
    gone = 0
    for name in _record_names(folder):
        path = os.path.join(folder, name)
        try:
            rec = _read(path) or {}
            at = _epoch(rec.get("last_active"))
            if at is None:
                at = os.lstat(path).st_mtime
            if now - at > days * 86400:
                os.unlink(path)
                gone += 1
        except OSError:
            pass
    return gone


def resolve(text):
    """The full id for an id or a unique prefix of at least 4 characters among the stored records."""
    text = (text or "").strip().lower()
    names = [n[:-5] for n in _record_names(store_dir())]
    if text in names:
        return text
    found = [n for n in names if len(text) >= 4 and n.startswith(text)]
    if len(found) == 1:
        return found[0]
    raise OrchError("%s session record matches %r" % ("more than one" if found else "no", text), 1)


def hide(session, on=True):
    """Set a record's `hidden` flag (an id or a unique prefix); returns the full id."""
    require_write_allowed()
    sid = resolve(session)
    path = os.path.join(store_dir(), sid + ".json")
    rec = _read(path)
    if rec is None:
        raise OrchError("session record %s is not readable" % sid, 1)
    rec["hidden"] = bool(on)
    _write(path, rec)
    return sid


# -- the hook ------------------------------------------------------------------------------------------------

def _clean(text, limit):
    """One line without control characters, cut to `limit`."""
    text = " ".join(text.split())
    return "".join(c for c in text if unicodedata.category(c) not in ("Cc", "Cf"))[:limit]


def _pid(env):
    value = env.get("CLAUDE_PID", "")
    return int(value) if value.isdigit() and 0 < int(value) < 2 ** 31 else None


def _registry(pid, env):
    """Claude Code's `<pid>.json` as a dict (None when missing or not for that pid)."""
    if pid is None:
        return None
    data = _read(os.path.join(claude_sessions_dir(env), "%d.json" % pid))
    return data if data is not None and data.get("pid") == pid else None


def _toplevel(cwd):
    try:
        res = subprocess.run(["git", "-C", cwd, "rev-parse", "--show-toplevel"], stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=GIT_TIMEOUT)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    top = res.stdout.decode("utf-8", "replace").strip() if res.returncode == 0 else ""
    return os.path.realpath(top) if top and os.path.isabs(top) else None


def is_own_prompt(text):
    """A prompt the pane or a plugin submitted (the fresh start's seed, `orch-pane: `, a plugin's message)."""
    text = text.strip()
    return text.startswith(SEED_START) or text.startswith(PANE_START) or bool(PLUGIN_MESSAGE_RE.match(text))


def _task_of(sid):
    """`<repo>/<slug>` when exactly one active task's driver_session is this session, else None."""
    from . import infer
    mine = [d for d, _, driver in infer.candidates(orch_root()) if driver == sid]
    return "%s/%s" % task_names(mine[0]) if len(mine) == 1 else None


def upsert(payload, env=None):
    """Merge this hook payload into the session's record; returns the record, None when nothing is to be recorded
    (not a `cli` session, a subagent event, a bad id, tracking off, a development copy told nowhere to write)."""
    env = os.environ if env is None else env
    if not isinstance(payload, dict):
        return None
    sid, event = payload.get("session_id"), payload.get("hook_event_name")
    if not isinstance(sid, str) or not st.DRIVER_ID_RE.match(sid.strip()) or event not in EVENTS:
        return None
    sid = sid.strip()
    if not UUID_RE.match(sid) or payload.get("agent_id") or payload.get("agent_type"):
        return None
    pid = _pid(env)
    reg = _registry(pid, env)
    mine = reg is not None and reg.get("sessionId") == sid      # at a resumed start the file still names the earlier id
    entrypoint = env.get("CLAUDE_CODE_ENTRYPOINT") or (reg.get("entrypoint") if mine else None)
    if entrypoint != "cli" or not writes_allowed() or not enabled():
        return None
    path = os.path.join(store_dir(), sid + ".json")
    rec = _read(path) or {}
    rec["id"] = sid
    at = _now_text(env)
    rec.setdefault("started", at)
    rec["last_active"], rec["last_event"] = at, event
    if pid is not None:
        rec["pid"] = pid
    if reg is not None and isinstance(reg.get("startedAt"), (int, float)) and not isinstance(reg.get("startedAt"), bool):
        rec["proc_started"] = reg["startedAt"]
    if mine and isinstance(reg.get("name"), str) and reg["name"].strip():
        rec["title"] = _clean(reg["name"], TITLE_CUT)
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and os.path.isabs(cwd) and "\0" not in cwd:
        if event == "SessionStart" or cwd != rec.get("cwd") or "repo" not in rec:
            rec["repo"] = _toplevel(cwd)
        rec["cwd"] = cwd
    if isinstance(payload.get("transcript_path"), str):
        rec["transcript"] = payload["transcript_path"][:1024]
    rec.setdefault("hidden", False)
    if event == "SessionEnd":
        reason = payload.get("reason")
        rec["ended"] = _clean(reason, 40) if isinstance(reason, str) and reason.strip() else "other"
    else:
        rec["ended"] = None
    if event == "SessionStart":
        source = payload.get("source")
        if isinstance(source, str):
            rec["source"] = _clean(source, 40)
    elif event == "UserPromptSubmit":
        prompt = payload.get("prompt")
        if isinstance(prompt, str) and prompt.strip() and not is_own_prompt(prompt):
            rec["last_prompt"] = _clean(prompt, PROMPT_CUT)
            if not rec.get("first_prompt"):
                rec["first_prompt"] = rec["last_prompt"]
    elif event == "Stop" and not rec.get("task"):
        task = _task_of(sid)
        if task:
            rec["task"] = task
    _write(path, rec)
    if event == "SessionStart":
        prune(KEEP_DAYS, _epoch(at))
    return rec


def run(stdin=None, env=None):
    """The hook: always returns 0, prints nothing."""
    try:
        upsert(json.loads((stdin or sys.stdin).read()), env)
    except BaseException:  # fail open
        pass
    return 0


# -- readers -------------------------------------------------------------------------------------------------

def all_drivers(root=None):
    """The `driver_session` ids of every task dir, finished tasks included."""
    import glob
    from . import current
    root = root or orch_root()
    out = set()
    for sf in glob.glob(os.path.join(glob.escape(root), "*", "*", "status.md")):
        try:
            sid = current.field(st.read_text_like_index(sf), st.DRIVER_FIELD)
        except OSError:
            continue
        if sid:
            out.add(sid)
    return out


def _inside(path, root):
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:
        return False


def view(records, live, drivers=(), this_session=None, cwd=None):
    """The records with `live`, `replaced`, `in_cwd`, `this_session` and `orchestrated` added (copies).

    `live`: the live sessions (sessionfacts.Entry tuples), None when the registry could not be read.
    `replaced`: of the records sharing one `pid` and `proc_started` (one process, several sessions: /clear, a fresh
    start, an in-session /resume), only the current one is not replaced. The current one is the session the live
    registry names for that pid when it is among them, else the one with the latest `last_active`; a record without
    `pid` or `proc_started` is never replaced. `orchestrated`: the record has a `task` or its id drives a task."""
    live = tuple(live or ())
    live_ids = {e.session_id for e in live}
    live_by_pid = {e.pid: e.session_id for e in live}
    groups = {}
    for rec in records:
        if isinstance(rec.get("pid"), int) and rec.get("proc_started") is not None:
            groups.setdefault((rec["pid"], rec["proc_started"]), []).append(rec)
    replaced = set()
    for (pid, _), group in groups.items():
        if len(group) < 2:
            continue
        ids = {r["id"] for r in group}
        current_id = live_by_pid.get(pid)
        if current_id not in ids:
            current_id = max(group, key=lambda r: (_epoch(r.get("last_active")) or 0, r.get("started") or "", r["id"]))["id"]
        replaced.update(ids - {current_id})
    here = os.path.realpath(cwd) if cwd else None
    drivers = set(drivers)
    out = []
    for rec in records:
        item = dict(rec)
        top = rec.get("repo") or rec.get("cwd")
        item["live"] = rec["id"] in live_ids
        item["replaced"] = rec["id"] in replaced
        item["in_cwd"] = None if here is None or not isinstance(top, str) else _inside(here, os.path.realpath(top))
        item["this_session"] = bool(this_session) and rec["id"] == this_session
        item["orchestrated"] = bool(rec.get("task")) or rec["id"] in drivers
        out.append(item)
    return out


def age_text(rec, now=None):
    at = _epoch(rec.get("last_active"))
    if at is None:
        return "?"
    secs = max(0, int((_now_epoch() if now is None else now) - at))
    for size, unit in ((86400, "d"), (3600, "h"), (60, "m")):
        if secs >= size:
            return "%d%s" % (secs // size, unit)
    return "%ds" % secs


def cmd_sessions(ns, extra):
    words = list(ns.words)
    if words and words[0] in ("hide", "unhide"):
        if len(words) != 2 or ns.json or ns.all or ns.days is not None:
            raise OrchError("usage: orch sessions %s <session id or prefix>" % words[0], 1)
        print(hide(words[1], words[0] == "hide"))
        return 0
    if words:
        raise OrchError("usage: orch sessions [--json] [--all] [--days N] | orch sessions hide|unhide <id>", 1)
    from . import sessionfacts
    days = ns.days if ns.days is not None else (None if ns.all else 7)
    records = load_all(days)
    facts = sessionfacts.read()
    rows = view(records, facts.live if facts.state == sessionfacts.OK else None,
                all_drivers() if records else (), os.environ.get("CLAUDE_CODE_SESSION_ID"), os.getcwd())
    if not ns.all:
        rows = [r for r in rows if not r.get("hidden") and not r["replaced"] and not r["orchestrated"]]
    if ns.json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
        return 0
    now = _now_epoch()
    for r in rows:
        state = "live" if r["live"] else ("ended" if r.get("ended") else "idle")
        label = r.get("title") or r.get("first_prompt") or ""
        flags = "".join((" (this session)" if r["this_session"] else "", " (hidden)" if r.get("hidden") else "",
                         " (replaced)" if r["replaced"] else "", " (task %s)" % r["task"] if r.get("task") else ""))
        print("%s  %-5s %4s  %s%s  %s" % (r["id"], state, age_text(r, now), label[:60], flags, r.get("cwd") or ""))
    return 0


def register(add):
    sp = add("sessions", cmd_sessions, "list the recorded terminal sessions (non-task by default): [--json] [--all] [--days N]; hide|unhide ID")
    sp.add_argument("words", nargs="*", metavar="hide|unhide ID")
    sp.add_argument("--json", action="store_true")
    sp.add_argument("--all", action="store_true", help="also hidden, replaced and task-driving sessions, any age")
    sp.add_argument("--days", type=int, default=None, help="only sessions active in the last N days (default 7)")
