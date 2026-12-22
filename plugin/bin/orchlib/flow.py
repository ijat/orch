"""spawn, return, end: the orchestrator's per-subagent transitions, one call each."""
import calendar
import datetime
import json
import os
import re
import shlex
import subprocess
import sys
import time

from . import cli
from . import journal as jr
from . import questions as qs
from . import status as st
from . import tiers
from .paths import (OrchError, TEMPLATES_DIR, TaskLock, agent_key, append_bytes, ends_with_newline, now, refresh_index, task_names,
                    warn_stderr, write_atomic)

ROLE_RE = re.compile(r"^[a-z][a-z0-9:_.-]*$")
AGENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9:_.-]*$")
TIER_RE = re.compile(r"^[a-z0-9.-]+/[a-z0-9]+$")
AGENT_ID_RE = re.compile(r"[a-z0-9]{6,64}")      # a subagent id, used with fullmatch
USAGE_STATES = {0: "OK", 1: "WARN", 2: "STOP", 3: "STALE", 4: "UNKNOWN"}
OUTCOMES = ("done", "blocked", "failed", "stopped")
END_OUTCOMES = ("merged", "declined", "failed_merge", "abandoned", "handed_to_user")
QUIET_FILES = ("status.md", "log.md", "journal.jsonl")
SKIP_DIRS = (".git", "node_modules", "__pycache__")
MAX_CHANGED = 15


def read_journal(task_dir):
    """[dict] of every parseable journal line (damaged lines are skipped, never fatal)."""
    path = os.path.join(task_dir, "journal.jsonl")
    out = []
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict):
                    out.append(rec)
    except OSError:
        pass
    return out


def kind_of(rec):
    return rec.get("kind") or rec.get("event")


def open_spawns(journal):
    """{role: index} of each role's latest journal `spawn` that no later `return` of that role has closed."""
    last_spawn, last_return = {}, {}
    for i, rec in enumerate(journal):
        k = kind_of(rec)
        if k == "spawn":
            last_spawn[rec.get("role")] = i
        elif k == "return":
            last_return[rec.get("role")] = i
    return {r: i for r, i in last_spawn.items() if r is not None and last_return.get(r, -1) < i}


def clock():
    """The current time as epoch seconds; ORCH_NOW (tests) fixes it."""
    return ts_epoch(now()) if os.environ.get("ORCH_NOW") else time.time()


def ts_epoch(ts):
    try:
        return calendar.timegm(datetime.datetime.strptime(ts, "%Y-%m-%dT%H:%MZ").timetuple())
    except (TypeError, ValueError):
        return None


def status_or_none(task_dir):
    path = cli.status_path(task_dir)
    return st.Status.load(path) if os.path.exists(path) else None


def program_of(status):
    return cli.program_info(status) if status else (False, None)


# -- spawn ---------------------------------------------------------------------------------------

def run_usage():
    """-> (code, 5h, 7d, line). Code 0 OK, 1 WARN, 2 STOP, 3 STALE, 4 UNKNOWN (also: the check could not run).
    Default: the in-process estimator (`orch usage`); ORCH_USAGE_CMD replaces it with a command."""
    override = os.environ.get("ORCH_USAGE_CMD")
    if override is None:
        from . import usage
        try:
            e = usage.safe_estimate()
            line, code = e.text(), e.code
        except Exception as exc:
            line, code = "state=UNKNOWN reason=%s" % type(exc).__name__, 4
        return (code,) + usage_values(line) + (line,)
    try:
        if os.name == "nt":   # POSIX rules would eat the `\` of a Windows path; "..." still groups a path with spaces
            argv = [t[1:-1] if len(t) > 1 and t[0] == t[-1] == '"' else t for t in shlex.split(override, posix=False)]
        else:
            argv = shlex.split(override)
        if not argv:
            raise OSError("ORCH_USAGE_CMD is empty")
        res = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30,
                             encoding="utf-8", errors="replace")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return 4, None, None, "state=UNKNOWN reason=usage check could not run (%s)" % exc
    lines = [l.strip() for l in res.stdout.splitlines() if l.strip()]
    line = lines[-1] if lines else "state=UNKNOWN reason=no output"
    code = res.returncode if res.returncode in USAGE_STATES else 4
    return (code,) + usage_values(line) + (line,)


def usage_values(line):
    """-> (5h, 7d) ints from a usage line (None when absent or not an integer)."""
    values = {}
    for key in ("5h", "7d"):
        m = re.search(r"(?:^|\s)%s=(\S+)" % key, line)
        values[key] = int(m.group(1)) if m and re.match(r"^\d+$", m.group(1)) else None
    return values["5h"], values["7d"]


def usage_field(line, key):
    m = re.search(r"(?:^|\s)%s=(\S+)" % re.escape(key), line)
    return m.group(1) if m else "?"


def wait_status(task_dir):
    """The spawn's `usage wait:` line."""
    from . import usage
    try:
        pid = usage.wait_armed(usage.state_dir(), usage.wait_key(*task_names(task_dir)))
    except Exception:
        pid = None
    if pid:
        return "usage wait: armed (pid %d)" % pid
    return "usage wait: not armed — run in background: orch -t %s/%s usage wait" % task_names(task_dir)


# The briefs each briefed role is spawned on (file-name prefixes in TASK/briefs/); `orch brief` writes them.
BRIEF_PREFIXES = {"implementer": ("implement-", "fix-"), "code-reviewer": ("review-code-",),
                  "security-reviewer": ("review-security-",), "director": ("director-",)}
BRIEF_KINDS = {"implementer": "implement|fix", "code-reviewer": "review", "security-reviewer": "security", "director": "director"}


def brief_mtimes(task_dir, role):
    """mtimes of the briefs in TASK/briefs/ of the kinds `role` is spawned on."""
    prefixes = BRIEF_PREFIXES[role]
    out = []
    bdir = os.path.join(task_dir, "briefs")
    try:
        for name in os.listdir(bdir):
            if name.endswith(".md") and name.startswith(prefixes):
                try:
                    out.append(os.path.getmtime(os.path.join(bdir, name)))
                except OSError:
                    pass
    except OSError:
        pass
    return out


def brief_check(task_dir, journal, role, mode):
    """-> (why or None, newest matching brief mtime or None). `why` is the refusal text of a spawn of `role` that has no
    fresh brief. A brief is needed at all (any brief of the role's kinds); a *new* one is needed only when the role's
    previous spawn ended `done`: the brief that spawn used is spent, and a spawn that failed, stopped, was cut off or
    never ran (a failed `--reused` send, a replacement, a usage re-spawn) is repeated on the brief it already has.
    "New" means newer than the brief mtime the previous spawn line recorded (`brief_mtime`); a line without one
    (older line, `--no-brief` spawn) is compared with its own minute, journal times being minute-precise.
    A lite task's implementer is never checked: phase 1 has no plan to brief, phase 2 goes by message (LITE.md)."""
    if role not in BRIEF_PREFIXES or (role == "implementer" and mode == "lite"):
        return None, None
    mtimes = brief_mtimes(task_dir, role)
    newest = max(mtimes) if mtimes else None
    spawn = ret = None
    for rec in journal:
        if rec.get("role") == role and kind_of(rec) == "spawn":
            spawn, ret = rec, None
        elif rec.get("role") == role and kind_of(rec) == "return":
            ret = rec
    need = "no briefs/%s*.md" % "|".join(BRIEF_PREFIXES[role])
    hint = ("run `orch brief %s` first, or pass --no-brief \"<why>\" when `orch brief` cannot be used"
            % BRIEF_KINDS[role])
    if newest is None:
        return "no fresh brief for %s: %s exists — %s" % (role, need, hint), None
    if spawn is None or ret is None or ret.get("outcome") != "done":
        return None, newest
    seen = spawn.get("brief_mtime")
    floor = seen if isinstance(seen, (int, float)) else ts_epoch(spawn.get("ts"))
    if floor is None or (newest > floor if isinstance(seen, (int, float)) else newest >= floor):
        return None, newest
    return "no fresh brief for %s: its last run returned done and no brief of its kinds is newer — %s" % (role, hint), None


def cmd_spawn(ns, extra):
    cli.require_write_allowed()
    task_dir = cli.get_task(ns)
    role = ns.role
    if not ROLE_RE.match(role):
        raise OrchError("bad role %r" % role, 1)
    if not AGENT_RE.match(ns.agent):
        raise OrchError("bad --agent %r" % ns.agent, 1)
    if ns.agent_id is not None and not AGENT_ID_RE.fullmatch(ns.agent_id):
        raise OrchError("bad --agent-id %r: it must be 6-64 lowercase letters and digits" % ns.agent_id, 2)
    if not TIER_RE.match(ns.tier):
        raise OrchError("--tier must look like sonnet/high, got %r" % ns.tier, 1)
    esc = ns.escalation if ns.escalation not in (None, "none") else None
    if ns.escalation not in (None, "none", "proactive", "post-failure"):
        raise OrchError("--escalation must be none, proactive or post-failure", 1)
    if ns.no_brief is not None and not ns.no_brief.strip():
        raise OrchError("--no-brief needs a reason (why no brief was written)", 1)
    if ns.reason is not None and not ns.tradeoff:
        raise OrchError("--reason needs --tradeoff (the tier_choice line records both)", 1)
    if esc:
        for flag, val in (("--from", ns.from_tier), ("--trigger", ns.trigger), ("--tradeoff", ns.tradeoff)):
            if not val:
                raise OrchError("--escalation %s needs --from, --trigger and --tradeoff (%s missing)" % (esc, flag), 1)
        if not TIER_RE.match(ns.from_tier):
            raise OrchError("--from must look like sonnet/high, got %r" % ns.from_tier, 1)
    basis = tiers.basis_text(ns.basis) if ns.basis else ""
    key = agent_key(ns.agent)
    if tiers.needs_basis(key):
        verdict = tiers.check_form(ns.agent, ns.tier, ns.basis)
        if not verdict.allow:
            raise OrchError(verdict.reason, 1)
    alts = [a.strip() for a in (ns.alt or "").split(",") if a.strip()]
    steps = None
    if ns.steps is not None and ns.steps.strip():
        items = [x.strip() for x in ns.steps.split(",") if x.strip()]
        steps = [int(x) for x in items] if items and all(re.match(r"^-?\d+$", x) for x in items) else items
    code, u5, u7, usage_line = run_usage()
    ts = now()
    repo, slug = task_names(task_dir)
    note = cli.one_line(ns.note) if ns.note else ""
    schema = jr.load_schema()
    from . import usage
    head = usage._wt_head(task_dir)      # the baseline of the first check-in's progress field; None when there is none
    live = []
    if code != 2:       # reads only; a STOP refuses first. check() itself passes over other roles and a --reused spawn
        from . import livewriter
        live = livewriter.check(task_dir, read_journal(task_dir), role, time.time(), reused=ns.reused)
    live = [x[:120] for x in live[:5]]
    with TaskLock(task_dir):
        status = status_or_none(task_dir)
        program, auto_ms = program_of(status)
        if code == 2:
            refused = "spawn refused: usage STOP (5h %s%%) est=%s line=%s" % (
                "?" if u5 is None else u5, usage_field(usage_line, "est"), usage_field(usage_line, "line"))
            cli.append_log(task_dir, cli.log_line(ts, "orchestrator", refused))
            raise OrchError("%s — %s" % (refused, usage_line), 2)

        brief_seen = None
        if ns.no_brief is None:
            why, brief_seen = brief_check(task_dir, read_journal(task_dir), role, (status.get("mode") if status else None) or "")
            if why:
                raise OrchError("spawn refused: %s" % why, 2)

        if status is not None:
            try:
                if cli.record_driver(status):
                    write_atomic(cli.status_path(task_dir), status.render())
            except OSError as exc:
                warn_stderr("driver_session not recorded: %s" % exc)

        if ns.reused:
            why = reuse_refusal(read_journal(task_dir), role, ns.tier, ts, auto_ms)
            if why:
                raise OrchError("reuse refused: %s; spawn fresh" % why, 1)

        def rec(kind, pairs):
            r, _ = jr.build_record(schema, kind, pairs, ts, repo, slug, program, auto_ms)
            return kind, jr.encode(r)

        out = []
        if ns.reason is not None:
            out.append(rec("tier_choice", [("role", "=", role), ("tier", "=", ns.tier), ("tradeoff", "=", ns.tradeoff),
                                          ("reason", "=", ns.reason), ("alternatives", ":=", json.dumps(alts))]))
        if esc:
            out.append(rec("escalation", [("role", "=", role), ("from", "=", ns.from_tier), ("to", "=", ns.tier),
                                         ("trigger", "=", ns.trigger), ("tradeoff", "=", ns.tradeoff),
                                         ("reason", "=", ns.reason or "%s escalation: %s" % (esc, ns.trigger)),
                                         ("alternatives", ":=", json.dumps(alts))]))
        out.append(rec("spawn", [("role", "=", role), ("agent", "=", ns.agent), ("tier", "=", ns.tier),
                                 ("steps", ":=", json.dumps(steps)), ("usage_5h", ":=", json.dumps(u5)),
                                 ("usage_7d", ":=", json.dumps(u7))] + ([("head", "=", head)] if head else [])
                                 + ([("session", "=", st.driver_session_id())] if st.driver_session_id() else [])
                                 + ([("reused", ":=", "true")] if ns.reused else [])
                                 + ([("agent_id", "=", ns.agent_id)] if ns.agent_id is not None else [])
                                 + ([("brief_mtime", ":=", json.dumps(brief_seen))] if brief_seen is not None else [])
                                 + ([("no_brief", "=", ns.no_brief.strip()[:200])] if ns.no_brief is not None and role in BRIEF_PREFIXES else [])
                                 + ([("basis", "=", basis[:tiers.BASIS_CLIP])] if basis else [])
                                 + ([("live_writer", ":=", json.dumps(live))] if live else [])))
        text = "spawned %s (%s, %s)%s%s" % (role, ns.agent, ns.tier, " steps %s" % ",".join(str(s) for s in steps) if steps else "",
                                          ": " + note if note else "")
        log = cli.log_line(ts, "orchestrator", text)
        for _, data in out:
            jr.append(os.path.join(task_dir, "journal.jsonl"), data)
        cli.append_log(task_dir, log)
        if live:
            cli.append_log(task_dir, cli.log_line(ts, "orchestrator", "live writer: %s" % "; ".join(live)))
    if code != 0:
        warn_stderr("usage %s: %s" % (USAGE_STATES[code], usage_line))
    if live:
        warn = "live writer: %s" % "; ".join(live)
        print(warn)
        sys.stderr.write(warn + "\n")
    print("usage: %s" % usage_line)
    print(wait_status(task_dir))
    print("journal %s" % ", ".join(k for k, _ in out))
    return 0


# -- reuse ---------------------------------------------------------------------------------------

REUSE_IDLE_MIN = 55    # stay inside the 1 h prompt cache (documented for the implementer; the reviewers assume the same)
REUSE_ROLES = ("implementer", "code-reviewer", "security-reviewer", "planner", "plan-reviewer", "director", "init")


def minutes_between(a, b):
    def parse(ts):
        ts = ts.rstrip("Z")
        return datetime.datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S" if ts.count(":") == 2 else "%Y-%m-%dT%H:%M")
    return (parse(b) - parse(a)).total_seconds() / 60.0


def reuse_refusal(journal, role, tier, ts, milestone):
    """Why the last returned `role` can't take the next work, or None when it can."""
    if role not in REUSE_ROLES:
        return "only the %s roles are reused" % ", ".join(REUSE_ROLES)
    if tier.startswith("haiku/"):
        return "haiku tiers are not reused"
    spawn = ret = None
    for rec in journal:
        if rec.get("role") == role and kind_of(rec) == "spawn":
            spawn, ret = rec, None
        elif rec.get("role") == role and kind_of(rec) == "return":
            ret = rec
    if spawn is None or ret is None:
        return "no returned %s to reuse" % role
    if ret.get("outcome") != "done":
        return "the last %s returned %s" % (role, ret.get("outcome") or "no outcome")
    if spawn.get("tier") != tier:
        return "the last %s ran at %s" % (role, spawn.get("tier"))
    if ret.get("milestone") != milestone:
        return "the last %s belongs to another milestone" % role
    try:
        idle = minutes_between(ret["ts"], ts)
    except (KeyError, TypeError, ValueError):
        return "its return time is unreadable"
    if idle > REUSE_IDLE_MIN:
        return "idle %d minutes, over %d" % (idle, REUSE_IDLE_MIN)
    return None


# -- return --------------------------------------------------------------------------------------

def last_spawn(journal, role):
    found = None
    for rec in journal:
        if kind_of(rec) == "spawn" and rec.get("role") == role:
            found = rec
    return found


def changed_files(task_dir, since):
    out = []
    for d, dirs, files in os.walk(task_dir):
        dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS)
        for f in sorted(files):
            rel = os.path.relpath(os.path.join(d, f), task_dir)
            if f.startswith(".") or rel in QUIET_FILES:
                continue
            try:
                if os.path.getmtime(os.path.join(d, f)) >= since:
                    out.append(rel)
            except OSError:
                continue
    return out


def contract_blocks(notes_path, wanted):
    """Every `contract-check: step <N>` block (the line and the list lines after it) for the wanted steps
    (None = all), verbatim. Returns (blocks, steps seen)."""
    try:
        with open(notes_path, encoding="utf-8", errors="replace") as fh:
            lines = fh.read().split("\n")
    except OSError:
        return [], set()
    head = re.compile(r"^\s*(?:#+\s*|[-*]\s+)?contract-check:\s*step\s+([A-Za-z0-9._-]*[A-Za-z0-9])")
    blocks, seen, i = [], set(), 0
    while i < len(lines):
        m = head.match(lines[i])
        if not m:
            i += 1
            continue
        j = i + 1
        while j < len(lines) and lines[j].strip() and not lines[j].startswith("#") and not head.match(lines[j]):
            j += 1
        seen.add(m.group(1))
        if wanted is None or m.group(1) in wanted:
            blocks.append("\n".join(lines[i:j]))
        i = j
    return blocks, seen


def cmd_return(ns, extra):
    cli.require_write_allowed()
    task_dir = cli.get_task(ns)
    role = ns.role
    if not ROLE_RE.match(role):
        raise OrchError("bad role %r" % role, 1)
    if ns.outcome is not None and ns.outcome not in OUTCOMES:
        raise OrchError("--outcome must be one of: %s" % " ".join(OUTCOMES), 1)
    for flag, val in (("--tokens", ns.tokens), ("--tool-uses", ns.tool_uses), ("--duration-ms", ns.duration_ms)):
        if val is not None and val < 0:
            raise OrchError("%s must be >= 0" % flag, 1)
    row = None
    status = status_or_none(task_dir)
    if status:
        try:
            row = dict(status.roles()).get(role)
        except OrchError:
            row = None
    outcome = ns.outcome
    if outcome is None:
        state = row["state"] if row else None
        if state in OUTCOMES[:3]:
            outcome = state
        elif row is None:
            raise OrchError("no %s row in status.md to read the outcome from; pass --outcome" % role, 1)
        else:
            raise OrchError("row not final — did it checkpoint? (%s is %s; pass --outcome to override)" % (role, state or "empty"), 1)
    ts = now()
    repo, slug = task_names(task_dir)
    schema = jr.load_schema()
    journal = read_journal(task_dir)
    spawn = last_spawn(journal, role)
    with TaskLock(task_dir):
        program, auto_ms = program_of(status_or_none(task_dir))
        pairs = [("role", "=", role), ("agent", ":=", json.dumps(spawn.get("agent") if spawn else None)),
                 ("outcome", "=", outcome),
                 ("tokens", ":=", json.dumps(ns.tokens)), ("tool_uses", ":=", json.dumps(ns.tool_uses)),
                 ("duration_ms", ":=", json.dumps(ns.duration_ms))]
        r, _ = jr.build_record(schema, "return", pairs, ts, repo, slug, program, auto_ms)
        jr.append(os.path.join(task_dir, "journal.jsonl"), jr.encode(r))
    if spawn is None:
        warn_stderr("no earlier spawn line for %s (agent recorded as null)" % role)
    print("return %s: %s" % (role, outcome))
    if row:
        print("row: %s | step: %s | note: %s" % (row.get("state", ""), row.get("step", "") or "-", row.get("notes", "") or "-"))
        m = re.search(r"\bneed:\s*(.*)$", row.get("notes", ""))
        if outcome == "blocked" and m:
            print("need: %s" % m.group(1).strip())
    since = ts_epoch(spawn.get("ts")) if spawn else None
    if since is not None:
        files = changed_files(task_dir, since)
        if files:
            shown = files[:MAX_CHANGED]
            print("changed since spawn (%s): %s%s" % (spawn["ts"], ", ".join(shown),
                                                       " (+%d more)" % (len(files) - len(shown)) if len(files) > len(shown) else ""))
        else:
            print("changed since spawn (%s): nothing in the task dir" % spawn["ts"])
    if spawn and str(spawn.get("tier", "")).startswith("haiku/"):
        steps = spawn.get("steps")
        wanted = set(str(s) for s in steps) if isinstance(steps, list) and steps else None
        blocks, seen = contract_blocks(os.path.join(task_dir, "notes.md"), wanted)
        for b in blocks:
            print(b)
        if wanted:
            for s in sorted(wanted - seen):
                print("no contract-check block in notes.md for step %s" % s)
        elif not blocks:
            print("no contract-check block in notes.md")
    cli.fresh_tell()    # the idle point after a busy wait is announced (D8)
    return 0


# -- end -----------------------------------------------------------------------------------------

def norm_text(text):
    return re.sub(r"\s+", " ", text).strip()


def retro_is_template(task_dir):
    path = os.path.join(task_dir, "retro.md")
    if not os.path.exists(path):
        return "retro.md is missing"
    with open(os.path.join(TEMPLATES_DIR, "retro.md"), encoding="utf-8") as fh:
        tpl = fh.read().replace("<task-slug>", task_names(task_dir)[1])
    with open(path, encoding="utf-8", errors="replace") as fh:
        if norm_text(fh.read()) == norm_text(tpl):
            return "retro.md is still the template"
    return None


# -- follow-up ------------------------------------------------------------------------------------

FOLLOW_SEVERITIES = ("should-fix", "nit")
OPTIONAL_SECURITY_SEVERITY = "low"        # only for an S<n> finding marked `- fix: optional` (D3)


def follow_ups_path(task_dir):
    return os.path.join(os.path.dirname(os.path.abspath(task_dir)), "follow-ups.md")


def cell(text):
    return re.sub(r"\s+", " ", text.replace("|", "/")).strip()


def check_optional_security(ns, finding):
    """`--severity low` parks a security finding, and only one the security reviewer marked `- fix: optional`
    (a low with no exploit path and no exposed data); every other low is routed. Exit 1 otherwise."""
    from . import findings as fd       # findings imports this module
    what = "--severity low parks a security finding marked `- fix: optional`"
    if not re.match(r"^S\d+$", finding):
        raise OrchError("%s; %r is not an S<n> id (a code review finding is a should-fix or a nit)" % (what, finding), 1)
    c = fd.context(ns)
    path = fd.review_path(c, True)
    if not os.path.isfile(path):
        raise OrchError("%s; no %s in %s" % (what, os.path.basename(path), c.review_dir), 1)
    parsed = fd.parse(path, True, lenient_heads=True)
    f = next((x for x in parsed.findings if x.id == finding), None)
    if f is None:
        raise OrchError("%s; %s is not in %s" % (what, finding, path), 1)
    if not f.fix_optional:
        raise OrchError("%s; %s is not (severity %s, fix %s): route it to a fix, or have the security reviewer mark it "
                        "in the file if it has no exploit path and exposes no data"
                        % (what, finding, f.sev_raw or "unknown", f.fix_raw or "not marked"), 1)


def cmd_follow_up(ns, extra):
    cli.require_write_allowed()
    task_dir = cli.get_task(ns)
    text = st.single_line(ns.text, "follow-up text")
    if not text:
        raise OrchError("follow-up text is empty", 1)
    finding = st.single_line(ns.finding, "--finding")
    if not finding:
        raise OrchError("--finding is empty", 1)
    if ns.severity == OPTIONAL_SECURITY_SEVERITY:
        check_optional_security(ns, finding)
    elif ns.severity not in FOLLOW_SEVERITIES:
        raise OrchError("--severity must be one of: %s (or %s for a security finding marked `- fix: optional`)"
                        % (", ".join(FOLLOW_SEVERITIES), OPTIONAL_SECURITY_SEVERITY), 1)
    fpath = st.single_line(ns.file, "--file") if ns.file is not None else ""
    ts = now()
    repo, slug = task_names(task_dir)
    schema = jr.load_schema()
    path = follow_ups_path(task_dir)
    row = "| %s | %s | %s | %s | %s | %s |\n" % (ts, cell(slug), cell(finding), ns.severity, cell(fpath) or "-", cell(text))
    with TaskLock(task_dir):
        program, auto_ms = program_of(status_or_none(task_dir))
        pairs = [("finding", "=", finding), ("severity", "=", ns.severity), ("file", ":=", json.dumps(fpath or None)),
                 ("text", "=", text)]
        rec, _ = jr.build_record(schema, "follow_up", pairs, ts, repo, slug, program, auto_ms)
        data = jr.encode(rec)
        if not os.path.exists(path):
            try:
                with open(os.path.join(TEMPLATES_DIR, "follow-ups.md"), encoding="utf-8") as fh:
                    head = fh.read()
            except OSError as exc:
                raise OrchError("cannot read the follow-ups template: %s" % exc, 3)
            try:
                with open(path, "x", encoding="utf-8", newline="\n") as fh:      # exclusive: another task may have just made it
                    fh.write(head.replace("<repo-name>", repo).rstrip("\n") + "\n")
            except FileExistsError:
                pass
        append_row(path, row)
        jr.append(os.path.join(task_dir, "journal.jsonl"), data)
    print("follow-up %s (%s) -> %s" % (finding, ns.severity, path))
    return 0


def append_row(path, row):
    prefix = b"" if ends_with_newline(path) else b"\n"
    append_bytes(path, prefix + row.encode("utf-8"))


def rounds_of(status):
    m = re.match(r"^\s*(\d+)\s*/", (status.get("review_round") or "") if status else "")
    return int(m.group(1)) if m else None


def base_red_merges(journal):
    """The `base_red` final_gate lines that were the latest gate line when a merge was journaled, each once, in order
    (one merge writes both an auto_merge and a merge_point line; a program has one gate line per merge point)."""
    gate, used = None, []
    for r in journal:
        k = kind_of(r)
        if k == "final_gate":
            gate = r
        elif k in ("auto_merge", "merge_point") and gate is not None and gate.get("verdict") == "base_red":
            if not any(g is gate for g in used):
                used.append(gate)
    return used


def red_base_line(journal):
    """The digest line for merges that used `base_red` (distinct failures: count and up to 3 names, and the base shas), or None.
    A hand-written line may carry anything: a value that is not a list of strings counts as no failures."""
    used = base_red_merges(journal)
    if not used:
        return None
    names, bases = [], []
    for g in used:
        fails = g.get("failures")
        for e in fails if isinstance(fails, list) else []:
            if isinstance(e, str) and e not in names:
                names.append(e)
        base = str(g.get("base_sha"))[:9]
        if base not in bases:
            bases.append(base)
    return ("merged on a red base (%s): %d failure(s) also red there: %s%s"
            % (", ".join(bases), len(names), "; ".join(cli.clip(n, 60) for n in names[:3]),
               " (+%d more)" % (len(names) - 3) if len(names) > 3 else ""))


def digest(task_dir, outcome, rounds, final):
    """The `orch end` output: at most 25 lines in all."""
    journal = read_journal(task_dir)
    out = ["ended: %s (task_state %s); review rounds %s" % (outcome, final, "?" if rounds is None else "%d/3" % rounds)]
    merges = [r for r in journal if kind_of(r) in ("auto_merge", "merge_point")]
    for r in merges[-3:]:
        if kind_of(r) == "auto_merge":
            out.append("merge (auto): %s into %s; revert: %s" % (str(r.get("sha"))[:12], r.get("base"), r.get("revert")))
        else:
            line = "merge point%s: %s" % (" M%s" % r["milestone"] if r.get("milestone") is not None else "", str(r.get("sha"))[:12])
            if "backmerge" in r and r.get("backmerge") is None:
                line += " — backmerge: null: task branch not caught up — next merge point will ask"
            elif r.get("tree_equal") is False:
                line += " — back-merge changed the tree — next review covers the difference"
            out.append(line)
    if not merges:
        out.append("merges: none journaled")
    red = red_base_line(journal)
    if red is not None:
        out.append(red)
    assumed = [r for r in journal if kind_of(r) == "assumed_decision"]
    if assumed:
        out.append("assumed decisions: %d" % len(assumed))
        by_n = dict((q.n, q) for q in qs.load_questions(task_dir))

        def changed_to(r):
            """The user's later answer to an assumed question, when it differs from the assumed one."""
            m = re.match(r"^Q(\d+):", str(r.get("question")))
            q = by_n.get(int(m.group(1))) if m else None
            return q.answer if q is not None and q.status == "answered" and q.answer != str(r.get("decision")) else None

        for r in sorted(assumed, key=lambda r: changed_to(r) is None)[:3]:      # the changed ones first
            new = changed_to(r)
            out.append("  %s (%s, reversible %s)%s" % (cli.clip(str(r.get("decision") if new is None else new), 70),
                                                      r.get("role"), str(r.get("reversible")).lower(),
                                                      "" if new is None else " (changed by the user)"))
    else:
        out.append("assumed decisions: none")
    opens, waiting = qs.split_open(qs.load_questions(task_dir))
    out.append(qs.count_line(len(opens), len(waiting)))
    for q in opens[:3]:
        out.append("  Q%d (blocks %s): %s" % (q.n, q.fields.get("blocks", "all"), cli.clip(q.text, 80)))
    sec = [r for r in journal if kind_of(r) == "auto_security"]
    if sec:
        for r in sec[-3:]:
            areas = r.get("areas") if isinstance(r.get("areas"), list) else []
            out.append("security: %s (rule %s; areas %s)" % ("ran" if r.get("ran") else "skipped", r.get("rule"), ", ".join(map(str, areas)) or "-"))
    else:
        out.append("security: no auto_security line")
    ups = [r for r in journal if kind_of(r) == "follow_up"]
    if ups:
        out.append("follow-ups parked: %d (%s)" % (len(ups), follow_ups_path(task_dir)))
        for r in ups[:3]:
            out.append("  %s %s: %s" % (r.get("finding"), r.get("severity"), cli.clip(str(r.get("text")), 70)))
    returns = [r for r in journal if kind_of(r) == "return"]
    toks = [r["tokens"] for r in returns if isinstance(r.get("tokens"), int) and not isinstance(r.get("tokens"), bool)]
    if toks:
        out.append("agent tokens reported: %d over %d returns (reported context sizes, not spend)" % (sum(toks), len(returns)))
    spawns = [r for r in journal if kind_of(r) == "spawn"]
    if spawns:
        def pair(key):
            a, b = spawns[0].get(key), spawns[-1].get(key)
            return "%s%%→%s%%" % ("?" if a is None else a, "?" if b is None else b)
        out.append("usage at first→last spawn: 5h %s, 7d %s" % (pair("usage_5h"), pair("usage_7d")))
    else:
        out.append("usage: no spawn lines")
    return out[:25]


def cmd_end(ns, extra):
    cli.require_write_allowed()
    task_dir = cli.get_task(ns)
    outcome = ns.outcome
    if outcome not in END_OUTCOMES:
        raise OrchError("OUTCOME must be one of: %s" % " | ".join(END_OUTCOMES), 1)
    problem = retro_is_template(task_dir)
    if problem and not ns.force:
        raise OrchError("%s — write the retro first (or --force)" % problem, 1)
    ts = now()
    repo, slug = task_names(task_dir)
    schema = jr.load_schema()
    enum = st.task_state_enum()
    final = "abandoned" if outcome == "abandoned" else "done"
    with TaskLock(task_dir):
        if not ns.force and any(kind_of(r) == "task_end" for r in read_journal(task_dir)):
            raise OrchError("task already ended (task_end is in the journal); --force to write another", 2)
        status = status_or_none(task_dir)
        program, auto_ms = program_of(status)
        rounds = rounds_of(status)
        r, _ = jr.build_record(schema, "task_end", [("outcome", "=", outcome), ("rounds", ":=", json.dumps(rounds))],
                               ts, repo, slug, program, auto_ms)
        data = jr.encode(r)
        changed = []
        if status is not None:
            changed = cli.apply_sets(status, ["task_state=%s" % final], False, enum)
        jr.append(os.path.join(task_dir, "journal.jsonl"), data)
        if changed:
            write_atomic(cli.status_path(task_dir), status.render())
        cli.append_log(task_dir, cli.log_line(ts, "orchestrator", "task ended: %s" % outcome))
    if changed:
        refresh_index(warn_stderr)
    from . import taskmap  # here: taskmap imports this module
    taskmap.build_project(task_dir, warn_stderr)
    marked = cli.fresh_mark("%s/%s" % (repo, slug), "ended")
    for line in digest(task_dir, outcome, rounds, final if status is not None else "no status.md"):
        print(line)
    if marked:
        cli.fresh_tell()
    return 0


def register(add):
    sp = add("spawn", cmd_spawn, "usage pre-flight + tier_choice/escalation/spawn journal lines")
    sp.add_argument("role")
    sp.add_argument("--agent", required=True)
    sp.add_argument("--tier", required=True, help="<model>/<effort>")
    sp.add_argument("--steps", default=None, help="comma list of step ids")
    sp.add_argument("--reason", default=None)
    sp.add_argument("--alt", default=None, help="comma list of alternatives considered")
    sp.add_argument("--tradeoff", default=None)
    sp.add_argument("--escalation", default=None, help="none | proactive | post-failure")
    sp.add_argument("--from", dest="from_tier", default=None)
    sp.add_argument("--trigger", default=None)
    sp.add_argument("--note", default=None)
    sp.add_argument("--basis", default=None,
                    help='why the tier is above the role\'s default or at effort max, the text of the prompt\'s `basis:` line: user | "<quote>", '
                         'signal | <token>, rule | <token>, failure | <token>, lesson | <scope>/<name>, claude-md | <path> | "<quote>"; '
                         'required above the default or at effort max (form and token table are checked here, a user quote by the hook)')
    sp.add_argument("--no-brief", dest="no_brief", default=None, metavar="WHY",
                    help="implementer, code-reviewer, security-reviewer and director are refused without a brief of their kind "
                         "(a newer one after a run that returned done; a lite task's implementer is not checked); this skips that "
                         "check and journals WHY (the fallback when `orch brief` cannot be used)")
    sp.add_argument("--reused", action="store_true",
                    help="next work goes to the last implementer, code-reviewer or security-reviewer by SendMessage; refused unless its cache is still warm")
    sp.add_argument("--agent-id", dest="agent_id", default=None, metavar="ID",
                    help="the subagent id this spawn's work goes to (the one a --reused send goes to), recorded as agent_id on the spawn "
                         "line so `orch usage wait` reads that agent's transcript directly")

    sp = add("return", cmd_return, "journal a subagent return and print what it left behind")
    sp.add_argument("role")
    sp.add_argument("--outcome", default=None, help="done | blocked | failed | stopped (default: the role's row)")
    sp.add_argument("--tokens", type=int, default=None)
    sp.add_argument("--tool-uses", dest="tool_uses", type=int, default=None)
    sp.add_argument("--duration-ms", dest="duration_ms", type=int, default=None)

    sp = add("follow-up", cmd_follow_up, "park a should-fix, a nit or an optional security low in the repo's follow-ups.md (and a follow_up journal line)")
    sp.add_argument("text")
    sp.add_argument("--finding", required=True)
    sp.add_argument("--severity", required=True, help="should-fix | nit | low (a security finding marked `- fix: optional`)")
    sp.add_argument("--file", default=None)

    sp = add("end", cmd_end, "task_end line, final state, digest")
    sp.add_argument("outcome")
    sp.add_argument("--force", action="store_true")

    from . import usage  # here, not at the top: usage's handler imports cli lazily too
    usage.register(add)
