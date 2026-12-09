"""`orch hook interrupt`: the Interrupt hook (the user stopped the session's turn).

Journals one `interrupt` line (source, reason, via, prompt_id) on the task whose `driver_session` is the hook's
`session_id`, so a later resume can see that the stop happened. No such task (or more than one) writes nothing.
Reads the hook's JSON on stdin; prints nothing; always exits 0 and fails open (a bad input, no task, a refused write)."""
import json
import os
import sys

from . import infer
from . import journal as jr
from . import status as st
from .paths import TaskLock, now, orch_root, task_names, writes_allowed

FIELDS = ("source", "reason", "via", "prompt_id")
CLIP = 200


def _text(value):
    """A short one-line string for a journal field, or None when the payload has none."""
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())[:CLIP]
    return value or None


def record(payload):
    """Append the `interrupt` line for this hook payload; returns the task dir written to, or None."""
    if not isinstance(payload, dict):
        return None
    sid = payload.get("session_id")
    if not isinstance(sid, str) or not st.DRIVER_ID_RE.match(sid.strip()) or not writes_allowed():
        return None
    sid = sid.strip()
    mine = [d for d, _, driver in infer.candidates(orch_root()) if driver == sid]
    if len(mine) != 1:
        return None
    task_dir = mine[0]
    from .cli import program_info, status_path   # the cli module only when there is something to write
    repo, slug = task_names(task_dir)
    pairs = [(k, "=", _text(payload.get(k))) for k in FIELDS]
    pairs = [p for p in pairs if p[2] is not None]
    schema = jr.load_schema()
    with TaskLock(task_dir):
        spath = status_path(task_dir)
        program, auto_ms = program_info(st.Status.load(spath)) if os.path.exists(spath) else (False, None)
        rec, _ = jr.build_record(schema, "interrupt", pairs, now(), repo, slug, program, auto_ms)
        jr.append(os.path.join(task_dir, "journal.jsonl"), jr.encode(rec))
    return task_dir


def run(stdin=None):
    """The hook: always returns 0, prints nothing."""
    try:
        record(json.loads((stdin or sys.stdin).read()))
    except BaseException:  # fail open
        pass
    return 0
