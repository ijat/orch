"""orch status --json: read-only per-task progress for a pane beside the chat (the orch-pane mod).

Built on the dashboard's safe readers and `build_task` (same active-task set as `orch show`). Writes nothing:
no lock file, no index refresh. Anything missing reads as null or an empty list, never an error.
"""
import json
import os
import re
import sys

from . import dashboard as db
from . import pa_store
from . import plan as pl
from . import questions as qs
from . import sessions as ss
from . import status as st
from .paths import OrchError, decode_text, now, orch_root, tilde

SCHEMA = 1
SESSION_DAYS = 7             # the sessions list: recorded within this many days
SESSIONS_MAX = 50            # and at most this many, newest first
SESSION_KEYS = ("id", "title", "first_prompt", "last_prompt", "cwd", "repo", "live", "ended", "started", "last_active",
                "in_cwd", "this_session")
DRIVER_LINE_RE = re.compile(r"^- %s:[ \t]*(.*)$" % st.DRIVER_FIELD, re.M)
SUMMARY_MAX = 600
ITEM_MAX = 400
WEIGHT = {"S": 1, "M": 2, "L": 4}   # bin/orch-program-check.py's weights
DEFAULT_WEIGHT = WEIGHT["M"]
COMMENT_RE = re.compile(r"<!--.*?(?:-->|\Z)", re.S)
CTRL_KEEP_NL_RE = re.compile(r"[\x00-\x09\x0b-\x1f\x7f-\x9f  ]+")
STEP_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9])(\d+[a-z]?)(?![A-Za-z0-9])", re.I)
# a review fix round in a `last completed step` cell: `fix round 3`, `round 2`, `fix-r1`, `fix-m3-r1`, `r2`
FIX_ROUND_RE = re.compile(r"(?<![A-Za-z0-9])(?:fix[\s_-]*)?(?:m\d+[\s_-]*)?(?:round|r)[\s_-]*\d+(?![A-Za-z0-9])", re.I)
FIX_WORD_RE = re.compile(r"(?<![A-Za-z0-9])fix(?![A-Za-z0-9])", re.I)
SPAWN_MS_PREFIX_RE = re.compile(r"^m(\d+)-(.+)$", re.I)   # a spawn names a step `m10-11` for step 11 of milestone 10
HISTORY_MAX = 200            # newest answered and assumed questions in the questions block
FULL_BUDGET = 30000          # bytes of the printed (indent 1) JSON: a question list is full up to here,
HISTORY_FULL_BUDGET = 12000  # the history keeps options only on its newest few; the rest keep answer and topic
COMPACT_BUDGET = 45000       # compact up to here, minimal after (the open list and the history each)
QUESTIONS_BUDGET = 236000    # bytes of the printed questions block; the history gives way so the block stays under it
EXTRA_MAX = 20               # ids `--question-ids` takes in one call
LABEL_SAFETY = 1000          # a read-side guard only: `orch ask` refuses a label over questions.LABEL_MAX
QUESTION_STATUSES = ("open", "answered", "assumed", "withdrawn")
COUNT_KEYS = QUESTION_STATUSES + ("waiting", "not_needed")   # `open` counts the shown ones; the others split off it
OPEN_COUNT = {qs.SHOWN: "open", qs.HIDDEN: "waiting", qs.NOT_NEEDED: "not_needed"}
ASKED_RE = re.compile(r"^(.*?)\s+at\s+(\S+)$")
ALL_DONE_STATES = ("reviewing", "awaiting_merge")   # a review or the merge gate comes after the last step
STEP_ID_RE = re.compile(r"^(\d+)(.*)$")
MS_ROW_RE = re.compile(r"^M?(\d+)$")
ROADMAP_COLS = {"goal": "goal", "depends on": "depends", "mode": "mode", "review": "review", "merge": "merge",
                "you": "you", "size": "size", "confidence": "confidence"}


# -- text --------------------------------------------------------------------------------------------

def trim(text, limit):
    """Multi-line text: comments dropped, control characters (but newlines) become spaces, blank runs folded,
    cut at a line or word boundary at most `limit` characters long (with an ellipsis). None when empty."""
    if text is None:
        return None
    text = COMMENT_RE.sub("", str(text))
    text = CTRL_KEEP_NL_RE.sub(" ", text.replace("\r\n", "\n").replace("\r", "\n"))
    text = re.sub(r"\n\s*\n+", "\n\n", "\n".join(l.rstrip() for l in text.split("\n"))).strip()
    if not text:
        return None
    if len(text) <= limit:
        return text
    cut = text[:limit - 1]
    at = max(cut.rfind("\n"), cut.rfind(" "))
    if at > limit // 2:
        cut = cut[:at]
    return cut.rstrip() + "…"


# -- journal -----------------------------------------------------------------------------------------

def journal_facts(text):
    """(task_start request, last spawn dict or None, [(milestone, steps)] of every implementer spawn, each role's
    newest spawn by role) from journal.jsonl text; junk lines are skipped."""
    request, spawn, impl, by_role = None, None, [], {}
    for line in (text or "").split("\n"):
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if not isinstance(rec, dict):
            continue
        kind = rec.get("kind")
        if kind == "task_start" and request is None and isinstance(rec.get("request"), str):
            request = rec["request"]
        elif kind == "spawn":
            steps = rec.get("steps")
            if isinstance(steps, list):
                steps = [db.cell(s, 20) for s in steps if isinstance(s, (int, str)) and not isinstance(s, bool)]
                steps = [s for s in steps if s]
            else:
                steps = None
            ms = rec.get("milestone")
            spawn = {"ts": db.cell(rec.get("ts"), 32), "role": db.cell(rec.get("role"), 60),
                     "agent": db.cell(rec.get("agent"), 60), "tier": db.cell(rec.get("tier"), 40),
                     "steps": steps, "milestone": ms if db.is_int(ms) else None, "returned": False}
            if (spawn["role"] or "").lower().startswith("implementer") and steps:
                impl.append((spawn["milestone"], steps))
            if spawn["role"] is not None:
                by_role[spawn["role"]] = spawn
        elif kind == "return":
            returned = by_role.get(db.cell(rec.get("role"), 60))
            if returned is not None:
                returned["returned"] = True
    return request, spawn, impl, by_role


# -- plans -------------------------------------------------------------------------------------------

def plan_path(task_dir, program, ms_no):
    """The plan the task works from: plan.md, or in a program the unique m<NN>-*/plan.md of the milestone."""
    if not program:
        return os.path.join(task_dir, "plan.md")
    if ms_no is None:
        return None
    hits = [n for n in db.real_dirs(task_dir) if n.startswith("m%02d-" % ms_no)]
    return os.path.join(task_dir, hits[0], "plan.md") if len(hits) == 1 else None


def parse(text):
    if text is None:
        return None
    try:
        return pl.parse_plan(text)
    except Exception:
        return None


def summary_of(plan):
    if plan is None:
        return None
    sec = plan.find("summary")
    return trim(plan.body(sec), SUMMARY_MAX) if sec is not None else None


def step_order(steps):
    """Steps by (leading integer, suffix), so a revision's `6a` sits after `6` and before `7` (the plan parser
    only takes ids of digits plus an optional letter; plan order breaks ties)."""
    def key(item):
        i, s = item
        m = STEP_ID_RE.match(s.id)
        return (int(m.group(1)), m.group(2).lower(), i) if m else (float("inf"), "", i)
    return [s for _, s in sorted(enumerate(steps), key=key)]


def scan_rows(rows, ids):
    """(best, fixing): the position in `ids` of the furthest step an implementer row's `last completed step` cell
    names (-1 for none), and whether the newest implementer row (by its timestamp cell, then table order) names a
    fix round. A fix-round number is never a step id."""
    pos = {sid.lower(): i for i, sid in enumerate(ids)}
    best, newest = -1, None
    for n, (role, row) in enumerate(rows):
        if not role.lower().startswith("implementer"):
            continue
        cell = row.get("step") or ""
        if newest is None or (row.get("ts") or "", n) >= newest[0]:
            newest = ((row.get("ts") or "", n), cell)
        text = FIX_ROUND_RE.sub(" ", db.DATE_RE.sub(" ", cell))
        for tok in STEP_TOKEN_RE.findall(text):
            i = pos.get(tok.lower())
            if i is not None and i > best:
                best = i
    fixing = newest is not None and bool(FIX_ROUND_RE.search(newest[1]) or FIX_WORD_RE.search(newest[1]))
    return best, fixing


def steps_done(rows, ids, all_done=False):
    """Count of done steps, `ids` in step order (D4, fix round 1): every step up to the furthest one an
    implementer row's `last completed step` cell names. A fix-round number is never a step id. When the
    newest implementer row (by its timestamp cell, then table order) names a fix round, or `all_done`, every
    step is done; an older fix-round row (an earlier milestone's review, beside later part rows) is not."""
    if not ids:
        return None
    best, fixing = scan_rows(rows, ids)
    return len(ids) if all_done or fixing else best + 1


def implemented_to_end(impl, ids, program, ms_no):
    """True when an implementer spawn (of this milestone, in a program) was given the last step."""
    last = ids[-1].lower()
    for ms, steps in impl:
        if program and ms is not None and ms != ms_no:
            continue
        if last in (s.lower() for s in steps):
            return True
    return False


def held_steps(spawn_steps, ids, ms_no):
    """The spawn's step ids as the plan names them: `m10-11` is plan step `11` when the prefix names this milestone
    (any milestone, outside a program). An id the plan does not have stays as the spawn wrote it."""
    known = {sid.lower(): sid for sid in ids}
    out = []
    for s in spawn_steps:
        hit = known.get(s.lower())
        if hit is None:
            m = SPAWN_MS_PREFIX_RE.match(s)
            if m and (ms_no is None or int(m.group(1)) == ms_no):
                hit = known.get(m.group(2).lower())
        out.append(hit if hit is not None else s)
    return out


def hold(rows, ids, program, ms_no, spawn, by_role):
    """(held, current) for a plan's step `ids` (D4, fix round 1). A running implementer's step is never done on the
    rows' high-water mark alone (Luneterm: row 15 while the spawn reworks step 11). Every unreturned implementer
    spawn in `by_role` (the newest spawn of each role, so parallel implementers and a later spawn of another role
    all count) that has a working row (`in_progress`/`waiting`) of the same role holds its steps. Within the spawn's
    step list, steps up to the role's `last completed step` are done when that step is in the list (a multi-step
    spawn part way through); otherwise every step of the spawn is held. A spawn whose role names no implementer row
    matches any working one. `held` is the set of lowercase plan ids; `current` the spawns' step ids as the plan
    names them (None when no spawn is held or resting as the newest one). The newest spawn left unreturned beside
    a finished row (the plan gate, a task at rest) holds nothing, but still lists its steps."""
    known = {sid.lower(): i for i, sid in enumerate(ids)}
    impl_rows = [(r, row) for r, row in rows if r.lower().startswith("implementer")]
    spawns = list((by_role or {}).values())
    if spawn is not None and all(spawn is not s for s in spawns):
        spawns.append(spawn)
    held, current, seen, touched = set(), [], set(), False

    def add(names):
        for c in names:
            if c.lower() not in seen:
                seen.add(c.lower())
                current.append(c)

    for sp in spawns:
        if not ((sp["role"] or "").lower().startswith("implementer") and not sp["returned"] and sp["steps"]
                and (not program or sp["milestone"] is None or sp["milestone"] == ms_no)):
            continue
        names = held_steps(sp["steps"], ids, ms_no)
        mine = [(r, row) for r, row in impl_rows if r.lower() == sp["role"].lower()] or impl_rows
        if any(row.get("state") in ("in_progress", "waiting") for _, row in mine):
            listed = [c.lower() for c in names if c.lower() in known]
            best, fixing = scan_rows(mine, ids)
            mine_held = set(c for c in listed if known[c] > best) \
                if best >= 0 and not fixing and ids[best].lower() in listed else set(listed)
            held |= mine_held
            add(c for c in names if c.lower() not in known or c.lower() in mine_held)
            touched = True
        elif sp is spawn:
            add(names)
            touched = True
    return held, (current if touched else None)


def steps_block(task_dir, program, ms_no, rows, spawn, state=None, impl=(), by_role=None):
    path = plan_path(task_dir, program, ms_no)
    out = {"plan": None, "total": None, "done": None, "percent": None, "current": None, "items": []}
    if path is None:
        return out
    plan = parse(db.read_text(path, db.MAX_PLAN))
    if plan is None:
        return out
    out["plan"] = tilde(path)
    steps = step_order(plan.real_steps())
    if not steps:
        out["drafting"] = True   # a plan with no real step: still the template, or empty
        return out
    ids = [s.id for s in steps]
    all_done = state in ALL_DONE_STATES or (state == "awaiting_approval" and implemented_to_end(impl, ids, program, ms_no))
    done = steps_done(rows, ids, all_done)
    held, current = hold(rows, ids, program, ms_no, spawn, by_role)
    known = {sid.lower(): i for i, sid in enumerate(ids)}
    flags = [i < done and s.id.lower() not in held for i, s in enumerate(steps)]
    if current is not None:   # a step that is done is not also current
        current = [c for c in current if c.lower() not in known or not flags[known[c.lower()]]]
    cur = set(s.lower() for s in current or [])
    done = sum(flags)
    out.update(total=len(steps), done=done, percent=int(100.0 * done / len(steps) + 0.5), current=current)
    out["items"] = [{"id": s.id, "title": db.cell(s.title, 200), "done": flags[i], "current": s.id.lower() in cur,
                     "summary": trim(s.field_text("do"), ITEM_MAX)} for i, s in enumerate(steps)]
    return out


def dashboard_done(task_dir, program, ms_no, rows, jtext, done):
    """The dashboard's `steps_done` (a high-water integer) less the steps a running implementer holds, so the dashboard
    and `orch status --json` agree on a task (F3). Unchanged when nothing runs or the plan cannot be read."""
    try:
        path = plan_path(task_dir, program, ms_no)
        plan = parse(db.read_text(path, db.MAX_PLAN)) if path else None
        steps = step_order(plan.real_steps()) if plan is not None else []
        if not steps or not done:
            return done
        ids = [s.id for s in steps]
        _, spawn, _, by_role = journal_facts(jtext)
        held, _ = hold(rows, ids, program, ms_no, spawn, by_role)
        return done - sum(1 for i, sid in enumerate(ids) if sid.lower() in held and i < done)
    except Exception:
        return done


# -- roadmap -----------------------------------------------------------------------------------------

def roadmap_table(text):
    """Rows of the first table whose header's first cell is `M`: [{n, goal, …}] (missing columns None)."""
    if text is None:
        return []
    text = COMMENT_RE.sub("", text)
    cols, rows = None, []
    for line in text.split("\n"):
        s = line.strip()
        if not s.startswith("|"):
            if cols is not None:
                break
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if cols is None:
            if cells and cells[0] == "M":
                cols = [ROADMAP_COLS.get(c.lower()) for c in cells]
            continue
        m = MS_ROW_RE.match(cells[0]) if cells else None
        if not m:
            continue
        row = {"n": int(m.group(1))}
        for key in ROADMAP_COLS.values():
            row[key] = None
        for i, key in enumerate(cols):
            if key and i < len(cells):
                row[key] = db.cell(cells[i], 2000)
        rows.append(row)
    return rows


def milestones_block(task_dir, ms_no, journal):
    rows = roadmap_table(db.read_text(os.path.join(task_dir, "roadmap.md"), db.MAX_PLAN))
    done_set = set(str(m) for m in journal.milestones_done)
    items = []
    for r in rows:
        state = "done" if str(r["n"]) in done_set else ("current" if r["n"] == ms_no else "pending")
        gates = " · ".join("%s: %s" % (k, r[k]) for k in ("review", "merge", "you", "size") if r[k] and r[k] != "-")
        goal = trim(r["goal"], ITEM_MAX)
        summary = "\n".join(x for x in (goal, gates) if x) or None
        items.append(dict(r, goal=db.cell(r["goal"], ITEM_MAX), state=state, summary=summary))
    return {"done": sum(1 for i in items if i["state"] == "done"), "total": len(items) or None, "items": items}


def overall(program, steps, milestones):
    if not program:
        p = steps["percent"]
        return {"percent": p, "estimate": False, "basis": "steps"}
    out = {"percent": None, "estimate": True, "basis": "milestone size (S=1 M=2 L=4)"}
    items = (milestones or {}).get("items") or []
    if not items:
        return out
    total = done = 0.0
    for it in items:
        w = WEIGHT.get((it["size"] or "").strip().upper(), DEFAULT_WEIGHT)
        total += w
        if it["state"] == "done":
            done += w
        elif it["state"] == "current" and steps["total"] and steps["done"] is not None:
            done += w * steps["done"] / steps["total"]
    out["percent"] = max(0, min(100, int(100.0 * done / total + 0.5)))
    return out


# -- questions ---------------------------------------------------------------------------------------

def json_cell(value, limit):
    """`db.cell`, then clipped to `limit` bytes as printed: `json.dumps` writes a non-ASCII character as up to 12 bytes,
    so a limit in characters does not bound the output."""
    text = db.cell(value, limit)
    if text is None or len(json.dumps(text)) - 2 <= limit:
        return text
    kept, used = [], len(json.dumps("\u2026")) - 2
    for ch in text:
        used += len(json.dumps(ch)) - 2
        if used > limit:
            break
        kept.append(ch)
    return "".join(kept).rstrip() + "\u2026"


def show_if_entry(q):
    """`show_if` for the pane: the same labels the parent's options carry, whatever the detail level (the pane
    matches an answer or a draft against them), clamped to the limits `orch ask` enforces."""
    return [{"id": "Q%d" % n, "any": [db.cell(x, LABEL_SAFETY) for x in labels[:qs.MAX_ANY]]}
            for n, labels in q.conditions()[:qs.MAX_CONDITIONS]]


def question_entry(q, state, detail="full", tight=False, shrink=None):
    """One question for the pane, with its visibility `state` (questions.visibility). `detail` shrinks an entry once
    the list's byte budget is spent: `full`; `compact` (no options, clipped text and answer); `minimal` (id, status, a
    short text, group and blocks only); and, for the answered history only, `history` (no options, reversible, blocks or
    asker, but the answer, its time and the topic: the pane shows and searches them on every page). Every key is always
    present, so a consumer reads all four the same way.
    `old_answers` (the replaced ones, oldest first) and `changed` are empty and null on a minimal entry, as `answer` is.
    A label is never clipped (`orch ask` refuses one over LABEL_MAX, and an answer is the label as written); the text
    limits are generous, and `fit`'s byte budget bounds the payload. `tight` is a `history` entry the budget has no room
    for at the usual clips: answer, topic and text stay, shortened to a fixed number of printed bytes, and so does
    a `minimal` entry's every field, since nothing budgets those. `shrink` is a byte limit for the text and each
    explanation (and old answer) of a full entry too large for its list (labels stay whole)."""
    full = detail == "full"
    asked_by = asked = answer = answered = changed = None
    old = []
    if detail != "minimal":
        if detail != "history":
            m = ASKED_RE.match(q.fields.get("asked by", ""))
            if m:
                asked_by, asked = db.cell(m.group(1), 60), db.cell(m.group(2), 32)
        cut = (lambda v: json_cell(v, 48)) if tight else (lambda v: db.cell(v, {"full": 1000, "history": 160, "compact": 50}[detail]))
        raw = q.fields.get("answer", "")
        if raw:
            m = qs.ANSWER_RE.match(raw)
            answer, answered = (cut(m.group(1)), db.cell(m.group(2), 32)) if m else (cut(raw), None)
        changed = db.cell(q.fields.get("changed"), 32)
        old_cut = (lambda v: json_cell(v, shrink)) if shrink else cut
        old = [{"answer": old_cut(x["answer"]), "at": db.cell(x.get("at"), 32), "until": db.cell(x.get("until"), 32),
                "via": db.cell(x.get("via"), 10), "void": db.cell(x.get("void"), 40)} for x in q.old_answers() or []]
    long_text = (lambda v: json_cell(v, shrink)) if shrink else (lambda v: db.cell(v, 2000))
    options = [{"label": db.cell(o.label, LABEL_SAFETY), "text": long_text(o.text), "kind": o.kind,
                "recommended": o.recommended} for o in q.option_details()] if full else []
    text_max = {"full": 2000, "history": 80, "compact": 100, "minimal": 60}[detail]
    if tight:
        text, topic, group = json_cell(q.text, 30), json_cell(q.fields.get("topic"), 24), json_cell(q.fields.get("group"), 16)
    elif detail == "minimal":
        text, topic, group = json_cell(q.text, text_max), None, json_cell(q.fields.get("group"), 60)
    else:
        text, topic, group = (long_text(q.text) if full else db.cell(q.text, text_max), db.cell(q.fields.get("topic"), {"full": 80, "history": 60, "compact": 40}[detail]),
                              db.cell(q.fields.get("group"), 60))
    return {"id": "Q%d" % q.n, "n": q.n, "status": q.status or None, "text": text, "topic": topic, "group": group,
            "reversible": db.cell(q.fields.get("reversible"), 10) if detail != "history" else None,
            "multi": q.multi,
            "blocks": (json_cell if detail == "minimal" else db.cell)(q.fields.get("blocks"), 60) if detail != "history" else None,
            "asked_by": asked_by, "asked": asked,
            "options": options, "answer": answer, "answered": answered, "detail": detail,
            "old_answers": old, "changed": changed, "show_if": show_if_entry(q), "visibility": state}


def printed_size(value):
    """What the byte budgets count for `value`: its size indented by one, six levels deep, as an entry sits in the
    block. The status JSON itself prints with no indentation, so this is never less than the bytes printed."""
    text = json.dumps(value, indent=1)
    return len(text) + 6 * text.count("\n")


def fit(questions, states, skip=0, tail=None, full_budget=FULL_BUDGET, total=None):
    """Entries in order: full while the list has spent under FULL_BUDGET bytes, compact up to COMPACT_BUDGET, then
    minimal. Nothing is dropped, so at 200 questions the list is still complete and bounded. A full entry that would
    pass the budget (a question with huge options) gives way to the next level, unless it is the first of the window.
    `skip` moves the window of full entries: the first `skip` entries are minimal and the budgets start at the next
    one. With `tail` (the history), every entry after the full ones takes that detail instead of compact and minimal;
    an entry takes the tight clips once the list would otherwise pass `total` bytes with every later entry tight."""
    out, used = [], 0
    level = lambda: "full" if used < full_budget else tail or ("compact" if used < COMPACT_BUDGET else "minimal")   # noqa: E731
    reserve = [printed_size(question_entry(q, states[q.n], tail, True)) for q in questions] \
        if tail and total is not None else []
    later = sum(reserve)
    for i, q in enumerate(questions):
        later -= reserve[i] if reserve else 0
        state = states[q.n]
        if i < skip:
            out.append(question_entry(q, state, "minimal"))
            continue
        detail = level()
        entry = question_entry(q, state, detail)
        size = printed_size(entry)
        if detail == "full" and used > 0 and used + size > full_budget:
            used = full_budget
            detail = level()
            entry = question_entry(q, state, detail)
            size = printed_size(entry)
        if detail == "full" and size > full_budget:      # the first of the window, whole but for its longest texts
            entry = question_entry(q, state, "full", shrink=max(120, full_budget // (len(entry["options"]) + 1) // 2))
            size = printed_size(entry)
        if reserve and used + size + later > total:
            entry = question_entry(q, state, tail, tight=True)
            size = printed_size(entry)
        used += size
        out.append(entry)
    return out


def extra_entries(wanted, states):
    """The questions `--question-ids` names, each in full. Past FULL_BUDGET bytes in all, the ones over an equal share
    have their longest texts shortened, as the first entry of a full list does."""
    out = [question_entry(q, states[q.n]) for q in wanted]
    if sum(map(printed_size, out)) > FULL_BUDGET:
        share = FULL_BUDGET // len(out)
        for i, q in enumerate(wanted):
            if printed_size(out[i]) > share:
                out[i] = question_entry(q, states[q.n], shrink=max(120, share // (len(out[i]["options"]) + 1) // 2))
    return out


def empty_questions():
    return {"counts": dict.fromkeys(COUNT_KEYS, 0), "groups": [], "open_group": None, "open": [],
            "history": [], "history_total": 0}


def questions_block(task_dir, group=None, skip=0, ids=None):
    """Counts by status and by group, the open questions of one group in full (the group of the first shown open
    question by sort_key, or `group`; full from the `skip`-th on; hidden and not-needed ones are listed too, flagged by
    `visibility`), and the newest HISTORY_MAX answered or assumed ones. With `ids`, `extra` also holds those questions
    (any status; one the file lacks is skipped) in full, inside the same byte budget."""
    out = empty_questions()
    if ids is not None:
        out["extra"] = []
    data = db.read_file(os.path.join(task_dir, "questions.md"))
    if data is None:
        return out
    every = qs.parse(st.split_lines(decode_text(data)))
    label = lambda q: q.fields.get("group") or qs.UNGROUPED   # noqa: E731
    states = qs.visibility(every)
    opens = sorted((q for q in every if q.status == "open"), key=qs.sort_key)
    by_group = {}
    for q in every:
        status = OPEN_COUNT[states[q.n]] if q.status == "open" else q.status or "unknown"
        out["counts"][status] = out["counts"].get(status, 0) + 1
        by_group.setdefault(label(q), dict.fromkeys(COUNT_KEYS, 0))
        by_group[label(q)][status] = by_group[label(q)].get(status, 0) + 1
    shown = [label(q) for q in opens if states[q.n] == qs.SHOWN]
    first = shown + [label(q) for q in opens if states[q.n] == qs.HIDDEN]
    names = sorted(by_group, key=lambda g: (first.index(g) if g in first else len(first), g))
    out["groups"] = [{"group": None if g == qs.UNGROUPED else g, "label": g, "counts": by_group[g]} for g in names]
    chosen = group if group is not None else (shown[0] if shown else None)
    out["open_group"] = chosen
    if chosen is not None:
        out["open"] = fit([q for q in opens if label(q) == chosen], states, skip)
    if ids is not None:   # before the history, which gets what the budget has left
        by_n = dict((q.n, q) for q in every)
        out["extra"] = extra_entries([by_n[n] for n in ids if n in by_n], states)
    done = [q for q in every if q.status in ("answered", "assumed")]
    out["history_total"] = len(done)

    def when(q):
        m = qs.ANSWER_RE.match(q.fields.get("answer", "")) or ASKED_RE.match(q.fields.get("asked by", ""))
        return (m.group(2) if m else "", q.n)
    out["history"] = fit(sorted(done, key=when, reverse=True)[:HISTORY_MAX], states, tail="history",
                         full_budget=HISTORY_FULL_BUDGET, total=max(0, QUESTIONS_BUDGET - printed_size(out)))
    return out


# -- scope -------------------------------------------------------------------------------------------

def inside(path, root):
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:
        return False


def in_cwd(cwd, status):
    if cwd is None:
        return None
    for name in ("repo", "worktree"):
        c = st.clean_value(name, status.get(name))
        if c.value in ("unknown",) + st.WORKTREE_LITERALS or c.missing or not os.path.isabs(c.value):
            continue
        if inside(cwd, os.path.realpath(c.value)):
            return True
    return False


def this_session(session, status):
    """null without --session; else true only when the task's driver_session is exactly that id."""
    if session is None:
        return None
    return bool(session) and status.get(st.DRIVER_FIELD) == session


def driver_of(status):
    """The task's driving session id when it is a lowercase UUID, else null (a project agent's task agents match it)."""
    v = status.get(st.DRIVER_FIELD)
    return v if v and pa_store.UUID_RE.fullmatch(v) else None


def live_reader():
    """The live sessions (sessionfacts.Entry tuples), or None when the registry is unknown: read on the first call, and
    the same answer after it, so one status call reads the registry once. Nothing here ever fails the call."""
    seen = []

    def read():
        if not seen:
            try:
                from . import sessionfacts
                facts = sessionfacts.read()
                seen.append(facts.live if facts.state == sessionfacts.OK else None)
            except Exception:
                seen.append(None)
        return seen[0]
    return read


# -- the data ----------------------------------------------------------------------------------------

KEYS = ("id", "repo", "slug", "task_dir", "repo_path", "worktree", "in_cwd", "this_session", "driver",
        "driver_live", "state", "state_words",
        "mode", "shape", "program", "milestone", "milestone_no", "summary", "updated", "last_log", "questions_open", "questions",
        "running", "steps", "milestones", "overall", "error")


def build(repo, slug, d, text, state, cwd, question_group=None, question_skip=0, session=None, question_ids=None,
          live=None):
    jtext = db.read_text(os.path.join(d, "journal.jsonl"))
    journal = db.Journal(jtext, "%s/%s" % (repo, slug))
    base, _ = db.build_task(repo, slug, d, text, state, journal)
    status = st.Status(text.encode("utf-8", "surrogateescape"))
    repo_c = st.clean_value("repo", status.get("repo"))
    t = dict.fromkeys(KEYS)
    t.update({k: base[k] for k in ("id", "repo", "slug", "task_dir", "worktree", "state", "state_words", "mode",
                                   "shape", "milestone", "updated", "last_log", "questions_open")})
    t["repo_path"] = None if repo_c.value == "unknown" else repo_c.value
    t["running"] = {"roles": [], "last_spawn": None, "spawns": []}
    t["steps"] = {"plan": None, "total": None, "done": None, "percent": None, "current": None, "items": []}
    t["overall"] = {"percent": None, "estimate": False, "basis": "steps"}
    t["questions"] = empty_questions()
    try:
        t["questions"] = questions_block(d, question_group, question_skip, question_ids)
    except Exception as exc:
        t["error"] = db.cell("%s: %s" % (type(exc).__name__, exc), 200)
    try:
        t["in_cwd"] = in_cwd(cwd, status)
        t["this_session"] = this_session(session, status)
        t["driver"] = driver_of(status)
        entries = live() if t["driver"] and live else None
        t["driver_live"] = None if entries is None else any(e.session_id == t["driver"] for e in entries)
        try:
            rows = status.roles()
        except OrchError:
            rows = []
        program = base["shape"] == "roadmap" or db.stat_regular(os.path.join(d, "roadmap.md")) is not None
        m = re.match(r"^M?(\d+)\b", status.get("milestone") or "")
        ms_no = int(m.group(1)) if m else None
        t["program"], t["milestone_no"] = program, ms_no
        request, spawn, impl, by_role = journal_facts(jtext)
        roadmap = parse(db.read_text(os.path.join(d, "roadmap.md"), db.MAX_PLAN)) if program else None
        plan = None if program else parse(db.read_text(os.path.join(d, "plan.md"), db.MAX_PLAN))
        t["summary"] = summary_of(roadmap if program else plan) or trim(request, SUMMARY_MAX)
        running = [r for r in base["roles"] if r["state"] in ("in_progress", "waiting")
                   and not (r["role"] or "").startswith("orchestrator")]
        # parallel agents: last_spawn is only the newest, so each running role also gets its own
        t["running"] = {"roles": running, "last_spawn": spawn,
                        "spawns": [by_role[r["role"]] for r in running if r["role"] in by_role]}
        ms_rows = db.rows_of_milestone(rows, journal, ms_no) if program else rows
        t["steps"] = steps_block(d, program, ms_no, ms_rows, spawn, state, impl, by_role)
        t["milestones"] = milestones_block(d, ms_no, journal) if program else None
        t["overall"] = overall(program, t["steps"], t["milestones"])
    except Exception as exc:   # one odd task never takes the list down
        t["error"] = db.cell("%s: %s" % (type(exc).__name__, exc), 200)
    return t


def sessions_list(drivers, cwd, session, live):
    """The terminal sessions that are not orch tasks (the session store, `orch sessions`): recorded in the last week, not
    hidden, not replaced by a newer session of the same process, with no `task` and not the `driver_session` of any task
    (finished ones too). Newest first. [] with tracking off, no store or a registry that cannot be read; a corrupt
    record is skipped, and nothing here ever fails the call."""
    try:
        records = ss.load_all(SESSION_DAYS)
        if not records:
            return []
        rows = ss.view(records, live(), drivers, session, cwd)
        out = []
        for r in rows:
            if r.get("hidden") or r["replaced"] or r["orchestrated"]:
                continue
            item = {k: r.get(k) for k in SESSION_KEYS}
            item["live"] = bool(item["live"])
            item["this_session"] = r["this_session"] if session is not None else None
            out.append(item)
        return out[:SESSIONS_MAX]
    except Exception:
        return []


def compute(root, cwd=None, question_group=None, question_skip=0, session=None, question_ids=None):
    cwd = os.path.realpath(cwd) if cwd else None
    found, drivers, live = [], set(), live_reader()
    for repo, slug, d in db.task_dirs(root):
        text = db.read_text(os.path.join(d, "status.md"))
        if text is None:
            continue
        driver = DRIVER_LINE_RE.search(text)
        if driver and driver.group(1).strip():
            drivers.add(driver.group(1).strip())    # every task's driver, finished ones too: such a session is no loose one
        state = st.classify(text.replace("\r\n", "\n").replace("\r", "\n"), d)
        if state in db.FINISHED:
            continue
        mtimes = [i.st_mtime for i in (db.stat_regular(os.path.join(d, n)) for n in ("status.md", "log.md")) if i]
        found.append((-(max(mtimes) if mtimes else 0), "%s/%s" % (repo, slug),
                      build(repo, slug, d, text, state, cwd, question_group, question_skip, session, question_ids, live)))
    found.sort(key=lambda f: (f[0], f[1]))
    return {"schema": SCHEMA, "generated": now(), "cwd": cwd, "tasks": [f[2] for f in found],
            "sessions": sessions_list(drivers, cwd, session, live)}


def parse_question_ids(raw):
    """[n] from `--question-ids Q7,Q12`, repeats dropped; None without the flag."""
    if raw is None:
        return None
    ids = list(dict.fromkeys(qs.parse_qid(x) for x in raw.split(",")))
    if len(ids) > EXTRA_MAX:
        raise OrchError("--question-ids takes at most %d ids" % EXTRA_MAX, 1)
    return ids


def cmd_status(ns, extra):
    if getattr(ns, "task_sub", None) or ns.task:
        raise OrchError("status lists every active task; -t is not supported", 1)
    if not ns.json_out:
        raise OrchError("status needs --json", 1)
    data = compute(orch_root(), ns.cwd, ns.question_group, ns.question_skip, ns.session,
                   parse_question_ids(ns.question_ids))
    sys.stdout.write(json.dumps(data, indent=0) + "\n")   # no indentation: the pane reads it, and it is bounded
    return 0


def register(add):
    sp = add("status", cmd_status, "read-only JSON of each active task's progress (for the orch-pane mod)")
    sp.add_argument("--json", dest="json_out", action="store_true")
    sp.add_argument("--question-group", default=None,
                    help="return this group's open questions in full (default: the group of the first shown open question; "
                         "%s names the ones with no group)" % qs.UNGROUPED)
    sp.add_argument("--question-skip", type=int, default=0, metavar="N",
                    help="in that group, the first N open questions come as minimal entries and the full ones start at "
                         "the next (the pane's way to read the options of a question past the first ~50)")
    sp.add_argument("--question-ids", default=None, metavar="Q7,Q12",
                    help="also return these questions (at most %d, any status) in full, as `questions.extra` of every task "
                         "that has them" % EXTRA_MAX)
    sp.add_argument("--cwd", default=None, help="mark tasks whose repo or worktree holds this directory (in_cwd)")
    sp.add_argument("--session", default=None, metavar="ID",
                    help="mark tasks whose driver_session is this Claude Code session id (this_session; null without the flag)")
