"""resume: a packet for a fresh orchestrator session. Its one write is the driver_session field of status.md (when
CLAUDE_CODE_SESSION_ID is set), with the file times kept; the packet itself is read first."""
import glob
import os
import re
import subprocess
import time

from . import cli
from . import flow
from . import plan as pl
from . import questions as qs
from . import status as st
from .paths import OrchError, orch_root, resolve_task, task_names, tilde

BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")
RECENT_SECONDS = 15 * 60
MAX_LINES = 40
CHANGE_LINES = 8   # the most lines the changed answers take in the packet
# state -> what to do next (a suggestion; the session verifies it against the files first)
NEXT = {
    "planning": "plan.md missing or half-written: read log.md; no live planner -> `orch spawn planner` (tier from TIERS.md)",
    "awaiting_approval": "plan is written: summarise it for the user and ask at the plan gate; revisions go back to the planner",
    "implementing": "read the implementer row and notes.md; no live session -> `orch brief implement <next step>`, `orch spawn implementer`",
    "reviewing": "read review.md and review_round: no review yet -> `orch brief review`, spawn the reviewer; findings open -> fix round",
    "awaiting_merge": "check reviews and the final gate are current for the branch tip, then `orch merge`; ask only if it refuses",
    "paused_usage_limit": "arm `orch -t <task> usage wait --until-reset` in the background (RESET = exit 10), or check `orch usage`; "
                          "below the line -> `orch journal resume`, `orch set task_state=...`, continue the paused step",
    "paused_user": "the user paused it: ask before going on; resume only on their word (`orch journal resume`, `orch set task_state=...`)",
    "done": "finished: nothing to resume (retro.md, `orch end` already run or not needed)",
    "abandoned": "finished: nothing to resume",
}


def find_task(arg):
    """Absolute dir, <repo>/<slug>, or a bare slug that exactly one repo has."""
    if arg and "/" not in arg and os.sep not in arg and not os.path.isabs(arg) and not arg.startswith("~"):
        if arg in ("", ".", ".."):
            raise OrchError("bad task %r" % arg, 1)
        hits = sorted(glob.glob(os.path.join(glob.escape(orch_root()), "*", glob.escape(arg), "status.md")))
        dirs = [os.path.dirname(h) for h in hits]
        if len(dirs) == 1:
            return dirs[0]
        if len(dirs) > 1:
            raise OrchError("slug %r is ambiguous, use <repo>/<slug>: %s"
                            % (arg, ", ".join("%s/%s" % task_names(d) for d in dirs)), 1)
        raise OrchError("no task with slug %r under %s" % (arg, orch_root()), 1)
    return resolve_task(arg)


def git(repo, *args):
    try:
        res = subprocess.run(["git", "-C", repo] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             timeout=15, encoding="utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError):
        return None
    return res.stdout.strip() if res.returncode == 0 else None


def rev(repo, name):
    if not BRANCH_RE.match(name or ""):
        return None
    return git(repo, "rev-parse", "--verify", "--quiet", "refs/heads/%s^{commit}" % name) or \
        git(repo, "rev-parse", "--verify", "--quiet", "%s^{commit}" % name)


def branch_line(status):
    repo = st.clean_value("repo", status.get("repo"))
    branch = st.clean_value("task_branch", status.get("task_branch")).value
    base = st.clean_value("base_branch", status.get("base_branch")).value
    if branch in ("unknown", "none"):
        return "branch: no task branch recorded (task_branch: %s)" % branch
    if repo.value == "unknown" or repo.missing or not os.path.isdir(repo.value):
        return "branch: %s (repo not found, nothing checked)" % branch
    tip = rev(repo.value, branch)
    if not tip:
        return "branch: %s does not exist in the repo yet" % branch
    base_tip = rev(repo.value, base)
    if not base_tip:
        return "branch: %s tip %s (base %s not found)" % (branch, tip[:10], base)
    ahead = git(repo.value, "rev-list", "--count", "%s..%s" % (base_tip, tip))
    return "branch: %s tip %s, %s commit(s) ahead of %s" % (branch, tip[:10], ahead if ahead is not None else "?", base)


def plan_line(task_dir):
    for name in ("plan.md", "roadmap.md"):
        path = os.path.join(task_dir, name)
        if os.path.exists(path):
            with open(path, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
            if name == "plan.md":
                parsed = pl.parse_plan(text)
                if parsed.legacy:
                    return "plan: %s (legacy format, no step blocks)" % path
                return "plan: %s (%d steps)" % (path, parsed.step_count())
            rows = len(re.findall(r"^\|\s*M?\d+\s*\|", text, re.M))
            return "plan: %s (roadmap, %d milestones)" % (path, rows)
    return "plan: none"


def last_activity(task_dir):
    times = []
    for name in ("status.md", "log.md", "journal.jsonl"):
        try:
            times.append(os.path.getmtime(os.path.join(task_dir, name)))
        except OSError:
            pass
    return max(times) if times else None


def age_text(seconds):
    m = int(max(0, seconds) // 60)
    if m < 90:
        return "%d min" % m
    if m < 60 * 48:
        return "%d h %d min" % (m // 60, m % 60)
    return "%d days" % (m // 1440)


INTERRUPTED_ROWS = 4    # roles listed before "… n more"
FILES_SHOWN = 5
HEX_RE = re.compile(r"^[0-9a-f]{7,40}$")


def _git_ts(ts):
    """A journal ts (`2026-03-01T10:00Z`) as a time git's --since reads, or None."""
    epoch = flow.ts_epoch(ts)
    return None if epoch is None else time.strftime("%Y-%m-%d %H:%M:%S +0000", time.gmtime(epoch))


def _changed_files(wt):
    """Paths `git status --porcelain -z` lists in worktree `wt` (a rename counts once, under its new name), or None when git
    fails. Not through `git()`: that strips the output, which would eat the first line's leading status space. -z also keeps
    names with spaces or non-ASCII characters unquoted."""
    try:
        res = subprocess.run(["git", "-C", wt, "status", "--porcelain", "-z"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode != 0:
        return None
    entries = res.stdout.decode("utf-8", "replace").split("\0")
    files, i = [], 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if len(entry) < 4:
            continue
        if entry[0] in "RC" or entry[1] in "RC":    # a rename or copy: the next entry is the old path
            i += 1
        files.append(entry[3:])
    return files


def _worktree_facts(status, spawn):
    """What the worktree shows since `spawn`: 'no worktree (<value>)', or 'N commit(s) since, M uncommitted[: first files]'.
    Read-only (rev-list and status --porcelain)."""
    value = st.clean_value("worktree", status.get("worktree")).value
    if value in st.WORKTREE_LITERALS or value.split(" (")[0] in st.WORKTREE_LITERALS:
        return "no worktree (%s)" % cli.clip(value, 40)
    wt = os.path.expanduser(value.split(" (sparse")[0].strip())
    if not os.path.isdir(wt):
        return "no worktree (%s not found)" % cli.clip(value, 60)
    head = spawn.get("head")
    if isinstance(head, str) and HEX_RE.match(head):
        n = git(wt, "rev-list", "--count", "%s..HEAD" % head)
        commits = "%s commit(s) since the spawn" % (n if n is not None else "?")
    else:
        since = _git_ts(spawn.get("ts"))
        n = git(wt, "rev-list", "--count", "--since=%s" % since, "HEAD") if since else None
        commits = "%s commit(s) since the spawn's time (its head was not recorded)" % (n if n is not None else "?")
    files = _changed_files(wt)
    if files is None:
        return "%s, uncommitted files unknown" % commits
    if not files:
        return "%s, no uncommitted files" % commits
    more = ", …" if len(files) > FILES_SHOWN else ""
    return "%s, %d uncommitted file(s): %s%s" % (commits, len(files), ", ".join(files[:FILES_SHOWN]), more)


def interrupted(task_dir, status):
    """Lines for roles still `in_progress` or `waiting` whose latest open spawn another session made (or recorded no
    session): the evidence in the worktree, to read before anything is spawned. [] when there are none."""
    try:
        rows = [(role, row) for role, row in status.roles() if row.get("state") in ("in_progress", "waiting")]
    except OrchError:
        return []
    if not rows:
        return []
    journal = flow.read_journal(task_dir)
    open_at = flow.open_spawns(journal)
    me = st.driver_session_id()
    out = []
    for role, row in rows:
        i = open_at.get(role)
        if i is None:
            continue
        spawn = journal[i]
        sid = spawn.get("session") if isinstance(spawn.get("session"), str) else None
        if sid is not None and sid == me:
            continue
        stops = [r for r in journal[i + 1:] if flow.kind_of(r) == "interrupt"]
        parts = ["  %s%s: started %s by %s" % (
            role, " (steps %s)" % ",".join(str(x) for x in spawn["steps"]) if spawn.get("steps") else "",
            spawn.get("ts") or "?", "session %s" % sid[:8] if sid else "session unknown")]
        parts.append(_worktree_facts(status, spawn))
        if stops:
            parts.append("%d interrupt(s), last %s %s" % (len(stops), stops[-1].get("ts") or "?", stops[-1].get("reason") or ""))
        mine = [l for l in cli.last_log_lines(task_dir, 400) if re.match(r"^- \S+ %s: " % re.escape(role), l)]
        out.append("; ".join(p.strip() if n else p for n, p in enumerate(parts)))
        out.append("    last log: %s" % (cli.clip(mine[-1], 120) if mine else "none from this role"))
    if not out:
        return []
    shown = out[:2 * INTERRUPTED_ROWS]
    if len(out) > len(shown):
        shown.append("  … (%d more role(s))" % ((len(out) - len(shown)) // 2))
    return ["interrupted: roles an earlier session left running; read the worktree, then continue them there (never restart):"] + shown


def packet(task_dir):
    status = cli.load_status(task_dir)
    repo, slug = task_names(task_dir)
    text = st.read_text_like_index(cli.status_path(task_dir))
    state = st.classify(text, task_dir)
    raw = status.get("task_state")
    head = ["task: %s/%s (%s)" % (repo, slug, tilde(task_dir))]
    state_line = "state: %s" % state
    if raw and raw.strip() != state:
        state_line += " (status.md says: %s)" % cli.clip(raw.strip(), 40)
    head.append("%s  mode: %s  shape: %s  milestone: %s" % (
        state_line, status.get("mode") or "unknown", status.get("shape") or "unknown", cli.clip(status.get("milestone") or "unknown", 40)))
    for name, label in (("repo", "repo"), ("base_branch", "base"), ("worktree", "worktree")):
        head.append("%s: %s" % (label, st.show_value(name, status.get(name))))
    head.append(branch_line(status))
    head.append(plan_line(task_dir))
    roles = []
    try:
        for role, row in status.roles():
            roles.append("  %s | %s | %s | %s" % (role, row.get("state", ""), cli.clip(row.get("step", ""), 30), cli.clip(row.get("notes", ""), 60)))
    except OrchError as exc:
        roles = ["  unreadable (%s)" % str(exc).split(";")[0]]
    inter = interrupted(task_dir, status)
    every = qs.load_questions(task_dir)
    opens, waiting = qs.split_open(every)
    qlines = [qs.count_line(len(opens), len(waiting))]
    for q in sorted(opens, key=qs.sort_key)[:4]:
        qlines.append("  Q%d (blocks %s): %s" % (q.n, q.fields.get("blocks", "all"), cli.clip(q.text, 90)))
    changes = [cli.clip(line, 140) for line in qs.change_lines(task_dir, every)]
    if len(changes) > CHANGE_LINES:
        more = len(changes) - CHANGE_LINES + 1
        changes = changes[:CHANGE_LINES - 1] + ["  … (%d more lines of changes; `orch checkpoint` lists them all)" % more]
    logs = ["log (last 8):"] + ["  " + cli.clip(l, 140) for l in cli.last_log_lines(task_dir, 8)]
    tail = []
    act = last_activity(task_dir)
    if act is not None:
        age = flow.clock() - act
        line = "last activity: %s ago" % age_text(age)
        if age < RECENT_SECONDS:
            line += " - another session may be active"
        tail.append(line)
    tail.append("suggested next (verify): %s" % NEXT.get(state, "read status.md and log.md"))
    # fixed parts first; role rows, questions and log lines give way when the packet would pass the cap
    fixed = len(head) + len(tail) + 1 + len(inter)
    room = MAX_LINES - fixed - len(qlines) - len(changes) - len(logs)
    if len(roles) > max(room, 3):
        roles = roles[:max(room, 3) - 1] + ["  … (%d more rows)" % (len(roles) - max(room, 3) + 1)]
    over = len(head) + 1 + len(roles) + len(inter) + len(qlines) + len(changes) + len(logs) + len(tail) - MAX_LINES
    if over > 0 and inter and len(logs) > 3:       # the interrupted section is the one to read: older log lines give way first
        drop = min(over, len(logs) - 3)
        logs = logs[:1] + logs[1 + drop:]
    out = head + ["roles:"] + roles + inter + qlines + changes + logs + tail
    return out[:MAX_LINES]


def session_packet(sid, rec, transcript, live=False, now=None):
    """The lines for a session that is not an orch task: who and where it was, what it changed, the user's last messages
    and the last reply, read from the transcript's tail. Read-only; a missing transcript says so."""
    from . import sessions as ss
    rec = rec or {}
    now = time.time() if now is None else now
    facts, reason = None, None
    if transcript:
        try:
            facts = ss.transcript_facts(transcript)
        except OSError as exc:
            reason = exc.strerror or type(exc).__name__
    cwd = rec.get("cwd") or (facts or {}).get("cwd")
    out = ["session %s \u2014 not an orch task" % sid]
    title = rec.get("title") or rec.get("first_prompt")
    if title:
        out.append("title: %s" % cli.clip(title, 100))
    branch = (facts or {}).get("branch")
    if cwd and os.path.isdir(cwd):
        branch = git(cwd, "rev-parse", "--abbrev-ref", "HEAD") or branch
    if cwd:
        out.append("folder: %s%s" % (tilde(cwd), " (branch %s)" % branch if branch else ""))
    started, active = ss._epoch(rec.get("started")), ss._epoch(rec.get("last_active"))
    if active is None and transcript:
        try:
            active = os.path.getmtime(transcript)
        except OSError:
            pass
    times = []
    if started is not None:
        times.append("started %s ago" % age_text(now - started))
    if active is not None:
        times.append("last active %s ago" % age_text(now - active))
    if times:
        out.append("; ".join(times))
    if live:
        out.append("live in another terminal: it is still open there; resuming it here would run two on one conversation")
    out.append("`/resume %s` returns to the full conversation" % sid)
    if cwd and os.path.isdir(cwd):
        files = _changed_files(cwd)
        if files is not None:
            more = ", \u2026" if len(files) > FILES_SHOWN else ""
            out.append("changes: %s" % ("%d uncommitted file(s): %s%s" % (len(files), ", ".join(files[:FILES_SHOWN]), more)
                                        if files else "no uncommitted files"))
    if facts is None:
        out.append("transcript: missing" if not transcript else "transcript: unreadable (%s)" % reason)
    else:
        if facts["users"]:
            out.append("your last messages:")
            for text in facts["users"]:
                lines = text.split("\n")
                out.append("  > " + lines[0])
                out.extend("    " + line for line in lines[1:])
        else:
            out.append("your last messages: none found in the last 8 MB of the transcript")
        if facts["reply"]:
            out.append("last reply:")
            lines = facts["reply"].split("\n")
            out.append("  > " + lines[0])
            out.extend("    " + line for line in lines[1:])
    out.append("carry on as a normal session: no task dir and no subagent pipeline, unless the user asks for an orch task")
    return out


def cmd_resume_session(ns):
    from . import sessionfacts
    from . import sessions as ss
    sid, rec, transcript = ss.find_session(ns.session_arg)
    if transcript is None and rec is not None and isinstance(rec.get("transcript"), str):
        transcript = rec["transcript"] if os.path.isfile(rec["transcript"]) else None
    facts = sessionfacts.read()
    live = facts.state == sessionfacts.OK and sid in {e.session_id for e in facts.live} \
        and sid != os.environ.get("CLAUDE_CODE_SESSION_ID")
    for line in session_packet(sid, rec, transcript, live):
        print(line)
    return 0


def cmd_resume(ns, extra):
    if getattr(ns, "session_arg", None):
        if ns.task_arg or getattr(ns, "task_sub", None) or ns.task:
            raise OrchError("resume takes a task or --session, not both", 1)
        return cmd_resume_session(ns)
    arg = ns.task_arg or getattr(ns, "task_sub", None) or ns.task
    if not arg:
        raise OrchError("resume needs a task: <repo>/<slug>, a unique slug, or an absolute dir", 1)
    task_dir = find_task(arg)
    try:
        atime_ns = os.stat(cli.status_path(task_dir)).st_atime_ns   # before the packet reads it
    except OSError:
        atime_ns = None
    for line in packet(task_dir):
        print(line)
    cli.record_driver_keep_times(task_dir, atime_ns)   # the one write: which session drives this task (times kept)
    return 0


def register(add):
    sp = add("resume", cmd_resume, "read-only packet for a fresh orchestrator session")
    sp.add_argument("task_arg", nargs="?", default=None, metavar="TASK")
    sp.add_argument("--session", dest="session_arg", default=None, metavar="ID",
                    help="a packet for a session that is not an orch task (an id, or a prefix of 8 or more characters)")
