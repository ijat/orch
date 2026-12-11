"""orch project-agents: the verbs over the project-agent store (pa_store.py), roadmap contract C2.

    orch project-agents status [ID]                 one line per record, then the terminal
    orch project-agents list --json                 every record, with what is derived from it
    orch project-agents open REPO [--task KEY] [--for TEXT | --for-file PATH] [--new] [--model M] [--effort E] [--caller SID]
    orch project-agents adopt SID [--task KEY] [--caller SID] [--check CK]
    orch project-agents adopt --confirm --session SID
    orch project-agents adopt --self [--task KEY]
    orch project-agents release ID (--owner SID | --all)
    orch project-agents close ID [--self | --force [--check CK]]
    orch project-agents focus ID
    orch project-agents forget ID [--check CK]
    orch project-agents report --session SID [--state S] [--question ask|permission --text T] [--reason R]
                               [--user-input] [--compacted] [--background on|off]
    orch project-agents take-task --session SID [--json]
    orch project-agents send TO (--text TEXT | --file PATH) [--caller SID]
    orch project-agents poll --session SID [--ack SEQ] --json
    orch project-agents clash REPO --for ACTION (--branch B | --agent ID | --session SID) [--caller SID] --json
    orch project-agents gate --json
    orch project-agents check ask|reply|list|override ...   clash checks (pa_check.py)

`list` adds what Claude Code's session files say (sessionfacts.py): "sessions" is `ok` or `unknown`, each agent is
live or not (null when unknown) and `twin` or not, and "unmanaged" lists the live sessions that are no agent's.
Neither `list` nor `status`'s records call a terminal.

`send` queues a message inside a pair only: a main session and an agent it owns or is the root of, or two agents of
which one owns the other; to a main session that is not running it still queues, and says so on stderr. `poll` hands the receiver one message at a time, until `--ack` of it, and only between
sessions of the same permission class (prompting or bypassing); anything else stays queued and is listed under `held`.
A session whose permission mode orch does not know yet writes no message and no first task (D24, exit 2): `poll` could
never hand it out. `poll --json` also prints "self": the polling session's own record as registry facts, or null.
A held message waits aside: the next one that may be handed out is, in seq order (the user's ruling Q26). `take-task`
keeps the same rule for an agent's first task: it is stamped with its opener's class when written, and handed out only
to a session of that class; otherwise it stays and is held.

While project agents are on, `forget`, `close --force` and `adopt SID` need `--check CK`: a clear (or overridden) clash
check, at most 10 minutes old, for that repo, action (forget, stop, adopt) and target (pa_check.consume, D10). Off, they
run as before and a given `--check` is ignored. A clear check lifts no other refusal.

`adopt SID` asks for a session the user opened: it stays `adopting` until that session runs `adopt --confirm` in its
own tab (`adopt --self` does both). `release --all` gives it back: nothing of it is closed.

Locking (D4): every read-modify-write runs under pa_store.lock(), which is never held across `git worktree add`,
`docs link` or `ctl tab new`. `open` reserves under the lock (phase A), makes the worktree and the tab without it
(phase B), then finishes or undoes under it (phase C). `close`, `focus`, `adopt --confirm` and `release --all` hold
it across their bounded `ctl` calls. `poll` reads without it and takes it only to ack, to append notices and to settle
the polling session's own due checks (pa_check.py).
"""
import json
import os
import re
import secrets
import shlex
import signal
import sys
import uuid

from . import clash, current, merge, pa_check, pa_gate, pa_store, pa_worktree, paths, sessionfacts, settings, terminal
from .paths import OrchError

DEFAULT_KEY = "general"
BIN = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # plugin/bin
PA_EXEC = os.path.join(BIN, "orch-pa-exec")
# The role text every opened agent starts with (D9): `--append-system-prompt-file` on a new and a resumed launch alike.
ROLE_FILE = os.path.join(os.path.dirname(BIN), "skills", "project-agents", "agent.md")
DATA_ROOT_VARS = ("ORCH_DIR", "ORCH_DATA")
MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:\[\]-]{0,79}")    # a new agent's --model (D12): never starts with a dash
EFFORTS = ("low", "medium", "high", "xhigh", "max")
TAB_ID_RE = re.compile(r"0|[1-9][0-9]{0,19}")    # the plain decimal Luneterm gives a tab
OFF_MESSAGE = "project agents are off: orch setting set project_agents auto"
NO_TERMINAL_MESSAGE = "project agents work only in a supported terminal (Luneterm): %s"


# -- list and status ---------------------------------------------------------------------------------------------

def _derived(rec, facts, live):
    return {"shown": pa_store.shown_state(rec), "twin": rec["session_id"] in facts.twins,
            "live": rec["session_id"] in live if facts.state == sessionfacts.OK else None,
            "close_blocked": rec.get("close_blocked")}


def cmd_list(ns):
    records, unreadable = pa_store.load_records()
    facts = sessionfacts.read()
    live = {entry.session_id for entry in facts.live}
    agents = [dict(records[i], derived=_derived(records[i], facts, live)) for i in sorted(records)]
    print(json.dumps({"v": 1, "sessions": facts.state, "agents": agents,
                      "unmanaged": sessionfacts.unmanaged(facts, records), "unreadable": unreadable},
                     separators=(",", ":")))
    return 0


def _line(rec):
    """One record as `status` shows it. The record's free text is cleaned before it reaches a terminal."""
    name = rec.get("name")
    owners = ", ".join(o["agent_id"] or o["session_id"] for o in rec["owners"])
    parts = [rec["id"], pa_store.clean_text(name) if isinstance(name, str) else "-", pa_store.shown_state(rec),
             "owners: %s" % (owners or "none")]
    blocked = rec.get("close_blocked")
    if isinstance(blocked, dict) and isinstance(blocked.get("why"), str):
        parts.append("close blocked: %s" % pa_store.clean_text(blocked["why"]))
    return "  ".join(parts)


def _driver_line():
    drv = terminal.driver(os.environ)
    if not drv.available:
        return "terminal: unavailable (%s)" % drv.reason
    try:
        st = drv.status()
    except terminal.TerminalError as exc:
        return "terminal: luneterm, no usable answer (%s)" % exc.reason
    return "terminal: luneterm %s, protocol %d, control %s%s" % (
        st["instance"], st["protocol"], st["control"],
        ", version %s" % pa_store.clean_text(st["version"], 40) if st["version"] else "")


def cmd_status(ns):
    if ns.id is not None:
        rec = pa_store.load_record(ns.id)
        if rec is None:
            raise OrchError("no readable record for %s" % ns.id, 2)
        print(_line(rec))
    else:
        records = pa_store.load_records()[0]
        for agent_id in sorted(records):
            print(_line(records[agent_id]))
        if not records:
            print("no project agents")
    print(_driver_line())
    return 0


# -- shared helpers ----------------------------------------------------------------------------------------------

def _caller(ns):
    """The calling session's id (C2): --caller, else CLAUDE_CODE_SESSION_ID; exit 2 before anything is read."""
    value = getattr(ns, "caller", None)
    if value is None:
        value = os.environ.get("CLAUDE_CODE_SESSION_ID")
    if not pa_store.is_uuid(value):
        raise OrchError("no caller session id (a UUID): pass --caller or run inside a Claude Code session", 2)
    return value


def _require_on():
    """Exit 2 unless project agents are on: the setting is not `off` and this process runs in a supported terminal
    (pa_gate.effective, the rule the hooks and the mod's gate verb use too)."""
    value, why, detail = pa_gate.effective(settings.load(), os.environ)
    if value == "off":
        raise OrchError(OFF_MESSAGE if why == "setting" else NO_TERMINAL_MESSAGE % detail, 2)


def _gate_on():
    """True while project agents are on (read once per call, as _require_on reads it)."""
    return pa_gate.effective(settings.load(), os.environ)[0] != "off"


def _need_check(on, check_id, repo, action, flag, value):
    """D10: while the gate is `on`, the verb needs a clear (or overridden) clash check for (repo, action, target);
    exit 2 with the reason and the command that asks one. Call it under pa_store.lock(), after the record is loaded and
    before the first write; off, it does nothing and a given check is ignored."""
    if not on:
        return
    ask = "orch project-agents check ask %s --for %s %s %s --json" % (
        shlex.quote(repo), action, flag, shlex.quote(value))
    if check_id is None:
        raise OrchError("this needs a clear clash check: run `%s`, then pass --check <id>" % ask, 2)
    try:
        pa_check.consume(check_id, repo, action, {flag[2:]: value})
    except OrchError as exc:
        raise OrchError("%s; to get one run `%s`" % (exc, ask), 2)


def _main_checkout(path):
    """The main checkout of `path` (realpath), rechecked: it exists and is a git work tree; else exit 2."""
    if not isinstance(path, str) or not path or "\0" in path:
        raise OrchError("not a repository path: %.200r" % (path,), 2)
    full = os.path.realpath(os.path.abspath(path))
    if not os.path.isdir(full):
        raise OrchError("%s is not a directory" % full, 2)
    repo = current.git_root(full)
    if not repo or not os.path.isdir(repo):
        raise OrchError("%s is not in a git work tree" % full, 2)
    if merge.git(repo, "rev-parse", "--is-inside-work-tree").text != "true":
        raise OrchError("%s is not a git work tree" % repo, 2)
    return repo


def _own_repo():
    """The main checkout of this process's cwd, else the cwd itself (a main session outside git)."""
    cwd = os.path.realpath(os.getcwd())
    return current.git_root(cwd) or cwd


def _by_session(records, session_id):
    """The record whose session is `session_id`: one that is not closed first, else the first closed one."""
    found = [records[i] for i in sorted(records) if records[i]["session_id"] == session_id]
    open_ones = [r for r in found if r["state"] != "closed"]
    return (open_ones or found or [None])[0]


def _load(agent_id):
    rec = pa_store.load_record(agent_id)
    if rec is None:
        raise OrchError("no readable record for %.80s" % agent_id, 2)
    return rec


def _set_state(rec, state):
    rec["state"] = state
    rec["state_at"] = pa_store.timestamp()


def _block(rec, why, state="idle"):
    rec["close_blocked"] = {"why": why, "at": pa_store.timestamp()}
    if rec["state"] != "closed" and state:
        _set_state(rec, state)
    pa_store.write_record(rec)


def _finish_close(rec, reason):
    _set_state(rec, "closed")
    rec["closed_reason"] = reason
    rec["close_blocked"] = None
    rec["question"] = None
    pa_store.write_record(rec)
    pa_store.remove_file(pa_store.task_path(rec["id"]))


def _name(rec):
    name = rec.get("name")
    return name if isinstance(name, str) else rec["id"]


def _sender(records, session_id):
    rec = _by_session(records, session_id)
    return {"session_id": session_id, "agent_id": rec["id"] if rec else None,
            "name": _name(rec) if rec else "main session"}


def _group_name(root):
    return terminal.clean_name("orch: %s" % os.path.basename(root["repo_root"].rstrip("/\\")), terminal.GROUP_CAP)


# -- open --------------------------------------------------------------------------------------------------------

def _read_text(text, path):
    """The text given as an argument, or in the file `path`: at most 64 KiB of strict UTF-8, else exit 2."""
    if path is not None:
        try:
            with open(path, "rb") as fh:
                data = fh.read(pa_store.TASK_LIMIT + 1)
        except OSError as exc:
            raise OrchError("cannot read %s: %s" % (path, exc.strerror), 2)
        if len(data) > pa_store.TASK_LIMIT:
            raise OrchError("the text is over %d bytes (nothing was cut or written)" % pa_store.TASK_LIMIT, 2)
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise OrchError("the text is not valid UTF-8", 2)
    return pa_store.check_text(text)


def _read_for(ns):
    """The first task's text, None when not given or empty."""
    if ns.for_text is None and ns.for_file is None:
        return None
    return _read_text(ns.for_text, ns.for_file) or None


def _is_batch(path):
    return path.rstrip(". ").lower().endswith((".bat", ".cmd"))


def _executables():
    """(python, claude) for the tab's argv (D2'): absolute regular files, never a batch file; else exit 2."""
    python = sys.executable
    if not python or not os.path.isabs(python) or not os.path.isfile(python) or _is_batch(python):
        raise OrchError("this Python (%r) is not an absolute path to a program" % (python,), 2)
    if os.name == "nt":
        claude = paths.which("claude.exe")
        if claude is None:
            if paths.which("claude.cmd") or paths.which("claude"):
                raise OrchError("a native Claude Code install (claude.exe) is needed", 2)
            raise OrchError("claude.exe is not on PATH", 2)
    else:
        claude = paths.which("claude")
        if claude is None:
            raise OrchError("claude is not on PATH", 2)
    if not os.path.isabs(claude) or not os.path.isfile(claude) or _is_batch(claude):
        raise OrchError("a native Claude Code install (claude.exe) is needed" if os.name == "nt"
                        else "claude on PATH is not an absolute path to a program", 2)
    return python, claude


def _driver():
    """A Luneterm that answers protocol 1 with control on, for this instance; else exit 2."""
    drv = terminal.driver(os.environ)
    if not drv.available:
        raise OrchError("no usable terminal: %s" % drv.reason, 2)
    st = drv.status()
    if st["protocol"] != 1:
        raise OrchError("Luneterm speaks control protocol %d; orch needs 1" % st["protocol"], 2)
    if st["control"] != "on":
        raise OrchError("Luneterm's tab control is off", 2)
    if st["instance"] != drv.instance:
        raise OrchError("Luneterm answered for another instance", 2)
    return drv


def _role_file():
    """ROLE_FILE when it is a readable regular file, else exit 2: `open` makes nothing without the role text."""
    if not os.path.isfile(ROLE_FILE) or not os.access(ROLE_FILE, os.R_OK):
        raise OrchError("orch's role text for project agents is missing (%s); nothing opened" % ROLE_FILE, 2)
    return ROLE_FILE


def launch_argv(python, claude, agent_id, session_args, env=None):
    """The tab's argument list (D2'/D3): orch's launcher, the marker, the data-root variables the caller has set, then
    `claude` with `session_args` and the role file. Never a shell string, a positional prompt or task text."""
    env = os.environ if env is None else env
    argv = [python, "-I", PA_EXEC, "--agent", agent_id]
    for name in DATA_ROOT_VARS:
        if env.get(name):
            argv += ["--env", "%s=%s" % (name, env[name])]
    return argv + ["--", claude] + list(session_args) + ["--append-system-prompt-file", ROLE_FILE]


def _owner_entry(caller, my_repo, me):
    return {"session_id": caller, "repo_root": my_repo, "agent_id": me["id"] if me else None,
            "since": pa_store.timestamp()}


def _add_owner(rec, caller, my_repo, me):
    agent_id = me["id"] if me else None
    if not any(o["session_id"] == caller and o["agent_id"] == agent_id for o in rec["owners"]):
        rec["owners"].append(_owner_entry(caller, my_repo, me))


def _chain(records, caller):
    """(the caller's record, None for a main session; the caller's repo; the roots of its chain)."""
    me = _by_session(records, caller)
    my_repo = me["repo_root"] if me else _own_repo()
    roots = pa_store.roots(records, me) if me else []
    if not roots:    # a main session, or an agent adopted with --self that nobody shares yet: its own chain
        roots = [{"session_id": caller, "repo_root": my_repo}]
    return me, my_repo, roots


def _cap_check(records, roots, repo, key):
    limit = settings.get("project_agents_max")
    counted = sorted(i for i, r in records.items() if r["state"] != "closed" and r["terminal"]["by_orch"])
    if len(counted) >= limit:
        text = "project agent limit reached (%d/%d): %s" % (len(counted), limit, ", ".join(counted))
        pa_store.notice_roots(roots, "limit", None, "%s: %s" % (os.path.basename(repo), key), text)
        raise OrchError(text, 3)


def _reservation():
    """The token of one open's reservation: written only by phase A, so phase C and the undo can tell their own
    reservation from a later one, whatever state the agent has reported since."""
    return secrets.token_hex(8)


def _new_record(repo, key, caller, my_repo, me, root, instance, made):
    name = terminal.clean_name("%s: %s" % (os.path.basename(repo), key), terminal.TITLE_CAP)
    return {"v": 1, "id": pa_store.new_agent_id(), "repo_root": repo, "task": key, "session_id": str(uuid.uuid4()),
            "name": name, "origin": "opened", "cwd": made["path"],
            "worktree": {"path": made["path"], "branch": made["branch"], "base": made["base"]},
            "root": {"session_id": root["session_id"], "repo_root": root["repo_root"]},
            "terminal": {"kind": "luneterm", "instance": instance, "tab_id": None, "group": _group_name(root),
                         "prev_group": None, "by_orch": True, "reservation": _reservation()},
            "owners": [_owner_entry(caller, my_repo, me)], "state": "starting", "state_at": pa_store.timestamp(),
            "question": None, "user_input_at": None, "served_at": None, "compacted_at": None, "closed_reason": None,
            "close_blocked": None}


def _phase_a(ns, caller, repo, key, text, drv, um_before, moves):
    """Under the lock: C2's (1)-(7). Returns (printed result, None) when nothing is to be opened, else
    (None, (record reserved, how: "new"|"reopened", fresh session id or not)). A tab to move into a chain's group is
    appended to `moves` as (tab id, group), for the caller to do without the lock."""
    records = pa_store.load_records()[0]
    me, my_repo, roots = _chain(records, caller)
    if repo == my_repo:                                                                  # (1)
        raise OrchError("%s is the caller's own repo" % repo, 2)
    for root in roots:                                                                   # (2)
        if root.get("repo_root") == repo:
            return {"use": "root", "session_id": root["session_id"]}, None
    for above in pa_store.ancestors(records, me) if me else []:                         # (3)
        if above["repo_root"] == repo:
            return {"use": "agent", "id": above["id"]}, None
    pair = [records[i] for i in sorted(records) if records[i]["repo_root"] == repo and records[i]["task"] == key]
    live = [r for r in pair if r["state"] != "closed"]
    if live:                                                                             # (4)
        rec = live[0]
        _add_owner(rec, caller, my_repo, me)
        regroup = None
        if rec["root"] is None:    # adopted with --self: its first share names the chain, and its tab joins the group
            rec["root"] = {"session_id": roots[0]["session_id"], "repo_root": roots[0]["repo_root"]}
            if isinstance(rec["root"]["repo_root"], str):    # else write_record refuses it
                term = rec["terminal"]
                term["group"] = _group_name(rec["root"])
                if term["tab_id"] is not None and term.get("instance") == drv.instance:
                    regroup = (term["tab_id"], term["group"])
        pa_store.write_record(rec)
        if regroup:
            moves.append(regroup)
        if text:
            pa_store.queue_message(rec["session_id"], _sender(records, caller), "task", text)
        return {"use": "agent", "id": rec["id"]}, None
    if not pair and not ns.new and um_before:                               # (5): a record of this (repo, key) is reopened at (6) whoever is unmanaged here (D11)
        managed = {r["session_id"] for r in records.values()}
        um = [u for u in um_before if u["session_id"] not in managed]
        if um:
            print(json.dumps({"unmanaged": um}, separators=(",", ":")))
            named = pa_store.named_sessions(records)
            for u in um:
                if u.get("adoptable") is False:
                    sys.stderr.write("orch: session %s is part of project agent %s's chain, so adopt refuses it; "
                                     "open with --new for an agent of its own\n" % (u["session_id"],
                                                                                      named.get(u["session_id"])))
            return None, "unmanaged"
    _cap_check(records, roots, repo, key)
    if pair:                                                                             # (6)
        rec = pair[0]
        problem = pa_worktree.place_problem(rec)    # its own worktree, with no link or junction on the way (S1)
        if problem is not None:
            raise OrchError("%s not reopened: %s" % (rec["id"], problem), 2)
        if not os.path.isdir(rec["cwd"]):
            raise OrchError("%s's folder %s no longer exists; forget it, then open again" % (rec["id"], rec["cwd"]), 2)
        fresh = isinstance(rec["closed_reason"], str) and rec["closed_reason"].startswith("open-failed")
        root = rec["root"] or roots[0]
        rec["root"] = {"session_id": root["session_id"], "repo_root": root["repo_root"]}
        rec["terminal"] = {"kind": "luneterm", "instance": drv.instance, "tab_id": None,
                           "group": _group_name(rec["root"]), "prev_group": None, "by_orch": True,
                           "reservation": _reservation()}
        _add_owner(rec, caller, my_repo, me)
        _set_state(rec, "starting")
        rec.update({"closed_reason": None, "close_blocked": None, "question": None})
        how = "reopened"
    else:                                                                                # (7)
        root = roots[0]
        if not isinstance(root.get("repo_root"), str):
            raise OrchError("the caller's chain has no root repo; nothing opened", 2)
        made = pa_worktree.plan(repo, key, list(records.values()))
        if made["owner"] is not None:
            raise OrchError("%s already belongs to project agent %s" % (made["path"], made["owner"]), 2)
        rec = _new_record(repo, key, caller, my_repo, me, root, drv.instance, made)
        fresh = True
        how = "new"
    pa_store.write_record(rec)
    if text:
        pa_store.write_task(rec["id"], text, caller, me["id"] if me else None)    # stamped with the caller and its class (S2)
    return None, (rec, how, fresh)


def _ours(cur, rec):
    """Whether `cur` (read again) is still the reservation `rec` this call made: not closed, no tab yet, and the same
    session, instance and reservation token. Only what the agent cannot change is compared: its session may already
    report `working` or `idle` (Luneterm starts `claude` before `ctl tab new` answers)."""
    return (cur is not None and cur["state"] != "closed" and cur["terminal"]["tab_id"] is None
            and cur["session_id"] == rec["session_id"]
            and cur["terminal"].get("instance") == rec["terminal"]["instance"]
            and cur["terminal"].get("reservation") is not None
            and cur["terminal"].get("reservation") == rec["terminal"]["reservation"])


def _branch_exists(repo, branch):
    return merge.git(repo, "show-ref", "--verify", "--quiet", "refs/heads/" + branch).rc == 0


def _undo(rec, how, fresh, git_ran, why, unsure=False):
    """Phase B failed: take back what this call made (non-forcing), then drop or close the reservation.

    `git_ran`: this call's `git worktree add` ran (it may have failed after making the branch); without it nothing in
    git is this call's. `unsure`: `ctl tab new` gave no readable answer, so a tab may be running in the worktree; the
    worktree stays and the reservation is closed with `open-failed`, never dropped."""
    why = pa_store.clean_text(why, 200)
    left = None
    if how == "new" and git_ran and not unsure:
        wt = rec["worktree"]
        if os.path.lexists(wt["path"]) or _branch_exists(rec["repo_root"], wt["branch"]):
            left = pa_worktree.remove(rec)    # None when both went
    with pa_store.lock():
        cur = pa_store.load_record(rec["id"])
        if not _ours(cur, rec):
            pass                                      # closed or reopened meanwhile: that call's record stands
        elif how == "new" and left is None and not unsure:
            pa_store.remove_file(pa_store.record_path(rec["id"]))
            pa_store.remove_file(pa_store.task_path(rec["id"]))
        else:
            prefix = "open-failed" if (how == "new" or fresh) else "reopen-failed"
            _finish_close(cur, "%s: %s" % (prefix, why))
    if unsure:
        again = ("a reopen starts the same session id again, which Claude Code refuses (\"already in use\") if that "
                 "session did start" if (how == "new" or fresh) else "a reopen resumes the same session")
        sys.stderr.write("orch: a tab for %s may have opened in %s; close it by hand if it did. %s is closed; %s\n"
                         % (rec["id"], rec["cwd"], rec["id"], again))
    if left is not None:
        sys.stderr.write("orch: %s keeps %s (%s); orch project-agents forget %s removes it once git allows\n"
                         % (rec["id"], rec["worktree"]["path"], pa_store.clean_text(left, 200), rec["id"]))


def _close_stray_tab(drv, tab_id):
    """Close a tab this call opened for a reservation that is gone; the only-tab rule still holds."""
    try:
        tabs = drv.tab_list()
        if any(t.id == tab_id for t in tabs) and any(t.id != tab_id for t in tabs):
            drv.tab_close(tab_id)
    except terminal.TerminalError as exc:
        sys.stderr.write("orch: could not close tab %d: %s\n" % (tab_id, exc.reason))


def cmd_open(ns):
    caller = _caller(ns)
    _require_on()
    repo = _main_checkout(ns.repo)
    key = ns.task
    if not pa_store.is_key(key):
        raise OrchError("not a task key ([a-z0-9][a-z0-9-]{0,47}): %.80r" % (key,), 2)
    if ns.model is not None and not MODEL_RE.fullmatch(ns.model):
        raise OrchError("--model %.80r is not a model name (letters, digits and . _ : [ ] -, starting with a letter or digit, "
                        "at most 80 characters); nothing opened" % (ns.model,), 2)
    if ns.effort is not None and ns.effort not in EFFORTS:
        raise OrchError("--effort %.80r is not one of %s; nothing opened" % (ns.effort, ", ".join(EFFORTS)), 2)
    text = _read_for(ns)
    if text:    # D24: before the reservation, the owner edge, the worktree, the tab and the task file
        pa_store.require_known_class(caller)
    drv = _driver()
    python, claude = _executables()
    _role_file()
    um_before = None
    if not ns.new:    # outside the lock: this reads the session files and runs git
        um_before = sessionfacts.unmanaged_in_main_checkout(repo, pa_store.load_records()[0])
        if um_before is None:
            sys.stderr.write("orch: Claude Code's session files cannot be read; skipped the unmanaged-session check\n")

    moves = []
    with pa_store.lock():
        result, reserved = _phase_a(ns, caller, repo, key, text, drv, um_before, moves)
    for tab_id, group in moves:
        try:
            drv.tab_group(tab_id, group)
        except terminal.TerminalError as exc:    # the share stands; only the tab stays where it was
            sys.stderr.write("orch: could not move tab %d into %s: %s\n" % (tab_id, group, exc.reason))
    if result is not None:
        print(json.dumps(result, separators=(",", ":")))
        return 0
    if reserved == "unmanaged":
        return 4
    rec, how, fresh = reserved

    # phase B: no lock
    git_ran = False
    try:
        if how == "new":
            try:
                pa_worktree.create(repo, key)
            except pa_worktree.NothingMade:
                raise
            except OrchError:
                git_ran = True    # `git worktree add` ran and failed; it may have left the branch
                raise
            git_ran = True
        session = ["--session-id", rec["session_id"], "-n", rec["name"]] if fresh else ["--resume", rec["session_id"]]
        if fresh:    # a session that starts now takes the opener's model and effort; a resumed one keeps its own (D12)
            if ns.model is not None:
                session += ["--model", ns.model]
            if ns.effort is not None:
                session += ["--effort", ns.effort]
        tab_id = drv.tab_new(rec["cwd"], rec["terminal"]["group"], rec["name"],
                             launch_argv(python, claude, rec["id"], session))
    except OrchError as exc:
        unsure = isinstance(exc, terminal.TerminalError) and exc.kind in ("timeout", "bad-output")
        _undo(rec, how, fresh, git_ran, str(exc), unsure)
        raise OrchError("opening %s failed: %s" % (rec["id"], exc), 2)

    # phase C
    with pa_store.lock():
        cur = pa_store.load_record(rec["id"])
        stale = not _ours(cur, rec)
        if not stale:
            cur["terminal"]["tab_id"] = tab_id
            pa_store.write_record(cur)
    if stale:
        _close_stray_tab(drv, tab_id)
        raise OrchError("%s was closed or changed while its tab opened; the new tab was closed" % rec["id"], 2)
    print(json.dumps({"use": "agent", "id": rec["id"], "opened": how}, separators=(",", ":")))
    return 0


# -- adopt and release -------------------------------------------------------------------------------------------

def _own_tab_id():
    """This process's tab, from the variables Luneterm sets in it; else exit 2."""
    instance, tab = os.environ.get("LUNETERM_INSTANCE", ""), os.environ.get("LUNETERM_TAB_ID", "")
    if not (terminal.INSTANCE_RE.fullmatch(instance) and TAB_ID_RE.fullmatch(tab) and int(tab) < 2 ** 64):
        raise OrchError("this session is in no Luneterm tab: LUNETERM_INSTANCE and LUNETERM_TAB_ID are needed", 2)
    return int(tab)


def _shown_tab(drv, tab_id):
    """The tab as `tab list` shows it now; exit 2 when it is not there or its entry cannot be read."""
    for tab in drv.tab_list():
        if tab.id == tab_id and tab.known:
            return tab
    raise OrchError("tab %d is not in this terminal" % tab_id, 2)


def _live_session(session_id):
    """(cwd, main checkout) of a live session, from Claude Code's session files; else exit 2."""
    facts = sessionfacts.read()
    if facts.state != sessionfacts.OK:
        raise OrchError("Claude Code's session files cannot be read; nothing adopted", 2)
    cwds = {e.cwd for e in facts.live if e.session_id == session_id}
    if not cwds:
        raise OrchError("no live session has the id %s" % session_id, 2)
    if len(cwds) > 1:    # which folder, and so which repo, cannot be told
        raise OrchError("live processes in different folders share the session id %s; nothing adopted" % session_id, 2)
    cwd = cwds.pop()
    repo = _main_checkout(cwd)
    if merge.git(cwd, "rev-parse", "--is-inside-work-tree").text != "true":
        raise OrchError("%s is not in a git work tree" % cwd, 2)
    return cwd, repo


def _check_unnamed(records, session_id):
    """Exit 2 when any record, closed ones too, names the session: as its own, as an owner or as its root. Such a
    session is already part of a chain."""
    agent_id = pa_store.named_sessions(records).get(session_id)
    if agent_id is not None:
        raise OrchError("session %s is already named by project agent %s" % (session_id, agent_id), 2)


def _check_pair_free(records, repo, key):
    for agent_id in sorted(records):
        rec = records[agent_id]
        if rec["repo_root"] == repo and rec["task"] == key and rec["state"] != "closed":
            raise OrchError("project agent %s already has %s: %s" % (agent_id, repo, key), 2)


def _adopted_record(repo, key, session_id, cwd):
    """A record of a session the user opened, in no tab, chain or group yet."""
    return {"v": 1, "id": pa_store.new_agent_id(), "repo_root": repo, "task": key, "session_id": session_id,
            "name": terminal.clean_name("%s: %s" % (os.path.basename(repo), key), terminal.TITLE_CAP),
            "origin": "adopted", "cwd": cwd, "worktree": None, "root": None,
            "terminal": {"kind": "luneterm", "instance": None, "tab_id": None, "group": None, "prev_group": None,
                         "by_orch": False},
            "owners": [], "state": "adopting", "state_at": pa_store.timestamp(), "question": None,
            "user_input_at": None, "served_at": None, "compacted_at": None, "closed_reason": None,
            "close_blocked": None}


def _adopt_other(caller, session_id, key, check_id):
    if not pa_store.is_uuid(session_id):
        raise OrchError("not a session id (a UUID): %.80r" % (session_id,), 2)
    if session_id == caller:
        raise OrchError("that is the caller's own session; use adopt --self", 2)
    cwd, repo = _live_session(session_id)    # outside the lock: it runs `ps` and git
    with pa_store.lock():
        records = pa_store.load_records()[0]
        _check_unnamed(records, session_id)
        me, my_repo, roots = _chain(records, caller)
        above = pa_store.ancestors(records, me) if me else []
        if repo == my_repo:
            raise OrchError("%s is the caller's own repo" % repo, 2)
        if any(root.get("repo_root") == repo for root in roots):
            raise OrchError("%s is the repo of the main session of the caller's chain" % repo, 2)
        if any(rec["repo_root"] == repo for rec in above):
            raise OrchError("%s is the repo of an agent above the caller" % repo, 2)
        _check_pair_free(records, repo, key)
        root = roots[0]
        if not isinstance(root.get("repo_root"), str):
            raise OrchError("the caller's chain has no root repo; nothing adopted", 2)
        _need_check(True, check_id, repo, "adopt", "--session", session_id)    # D10; plain adopt runs only while on
        pa_store.require_known_class(caller)    # D24: before the record is written
        rec = _adopted_record(repo, key, session_id, cwd)
        rec["root"] = {"session_id": root["session_id"], "repo_root": root["repo_root"]}
        rec["terminal"]["group"] = _group_name(rec["root"])
        rec["owners"] = [_owner_entry(caller, my_repo, me)]
        pa_store.write_record(rec)
        sender = _sender(records, caller)
        told = "%s (session %s) adopted this session as project agent %s." % (pa_store.clean_text(sender["name"]),
                                                                             caller, rec["id"])
        pa_store.queue_message(session_id, sender, "adopted", told)
    print(json.dumps({"id": rec["id"], "state": rec["state"]}, separators=(",", ":")))
    return 0


def _adopt_self(caller, key):
    tab_id = _own_tab_id()
    drv = _driver()
    cwd, repo = _live_session(caller)
    tab = _shown_tab(drv, tab_id)
    with pa_store.lock():
        records = pa_store.load_records()[0]
        _check_unnamed(records, caller)
        _check_pair_free(records, repo, key)
        rec = _adopted_record(repo, key, caller, cwd)    # no owner, root or group move until a first share
        rec["terminal"].update({"instance": drv.instance, "tab_id": tab_id, "prev_group": tab.group})
        rec["state"] = "idle"
        pa_store.write_record(rec)
    print(json.dumps({"id": rec["id"], "state": rec["state"]}, separators=(",", ":")))
    return 0


def _adopt_confirm(session_id):
    """Run by the adopted session itself, in its tab: store the tab, move it into the chain's group, go `idle`."""
    if not pa_store.is_uuid(session_id):
        raise OrchError("not a session id (a UUID): %.80r" % (session_id,), 2)
    tab_id = _own_tab_id()
    drv = _driver()
    with pa_store.lock():
        rec = _by_session(pa_store.load_records()[0], session_id)
        if rec is None or rec["state"] != "adopting":
            raise OrchError("no project agent with session %s is waiting to be adopted" % session_id, 2)
        tab = _shown_tab(drv, tab_id)
        rec["terminal"].update({"kind": "luneterm", "instance": drv.instance, "tab_id": tab_id,
                                "prev_group": tab.group, "by_orch": False})
        if rec["root"]:
            rec["terminal"]["group"] = _group_name(rec["root"])
            drv.tab_group(tab_id, rec["terminal"]["group"])    # a failure leaves the record as it was
        _set_state(rec, "idle")
        pa_store.write_record(rec)
    return 0


def cmd_adopt(ns):
    if ns.confirm:
        if ns.session is None or any(v is not None for v in (ns.session_id, ns.task, ns.caller)):
            raise OrchError("adopt --confirm takes --session SID and nothing else", 2)
        _require_on()
        return _adopt_confirm(ns.session)
    if ns.session is not None:
        raise OrchError("--session goes with --confirm", 2)
    if ns.self == (ns.session_id is not None):
        raise OrchError("adopt takes a session id, or --self", 2)
    caller = _caller(ns)
    _require_on()
    key = DEFAULT_KEY if ns.task is None else ns.task
    if not pa_store.is_key(key):
        raise OrchError("not a task key ([a-z0-9][a-z0-9-]{0,47}): %.80r" % (key,), 2)
    return _adopt_self(caller, key) if ns.self else _adopt_other(caller, ns.session_id, key, ns.check)


def _restore_group(drv, rec):
    """Put a listed tab back in the group it had before adoption. A tab that is not listed is left alone; a listed one
    that cannot be moved raises (exit 2)."""
    term = rec["terminal"]
    tab_id = term["tab_id"]
    if tab_id is None:
        return
    if not drv.available or drv.instance != term.get("instance"):
        sys.stderr.write("orch: %s's tab is not in this terminal; its group was not changed\n" % rec["id"])
        return
    found = [t for t in drv.tab_list() if t.id == tab_id]
    if not found:
        return
    previous = term.get("prev_group")
    if not found[0].known or not (previous is None or isinstance(previous, str)):
        raise OrchError("tab %d cannot be moved back to its group; nothing changed" % tab_id, 2)
    if previous is None:
        drv.tab_ungroup(tab_id)
    else:
        drv.tab_group(tab_id, previous)    # exactly as `tab list` gave it


def _undelivered(session_id):
    """{sender session id: the seq of its first queued message} for the messages still in the session's inbox."""
    first = {}
    for msg in pa_store.pending_messages(session_id):    # lowest seq first
        sender = msg["from"]["session_id"]
        if sender != session_id:
            first.setdefault(sender, msg["seq"])
    return first


def cmd_release(ns):
    if ns.owner is not None and not pa_store.is_uuid(ns.owner):
        raise OrchError("not a session id (a UUID): %.80r" % (ns.owner,), 2)
    drv = terminal.driver(os.environ)
    with pa_store.lock():
        rec = _load(ns.id)
        if ns.owner is not None:
            kept = [o for o in rec["owners"] if o["session_id"] != ns.owner]
            if len(kept) == len(rec["owners"]):
                raise OrchError("%s is not an owner of %s" % (ns.owner, rec["id"]), 2)
            rec["owners"] = kept
            pa_store.write_record(rec)
            return 0
        if rec["origin"] != "adopted":
            raise OrchError("%s was not adopted; --all releases adopted agents only (close it instead)" % rec["id"], 2)
        _restore_group(drv, rec)    # first: when it fails, nothing has changed
        undelivered = _undelivered(rec["session_id"])
        pa_store.remove_inbox(rec["session_id"])
        pa_store.remove_file(pa_store.task_path(rec["id"]))
        pa_store.remove_file(pa_store.record_path(rec["id"]))
        name = rec.get("name")
        name = pa_store.clean_text(name) if isinstance(name, str) else rec["id"]
        # A notice, not a message: a message would carry the released session's class, which the sender's class
        # may hold for good. The notice is fixed text, so nothing is bridged.
        for receiver, seq in sorted(undelivered.items()):
            pa_store.append_notice(receiver, "held", rec["id"], name,
                                   "%s was released; your message %d was not delivered" % (name, seq))
    return 0


# -- close and focus ---------------------------------------------------------------------------------------------

def _live(facts, session_id):
    """True / False from the session files, None when they cannot tell."""
    if facts.state != sessionfacts.OK:
        return None
    return any(e.session_id == session_id for e in facts.live)


def cmd_close(ns):
    if ns.self and hasattr(signal, "SIGHUP"):
        # D7 (2): the tab close below hangs up this very process; ignore SIGHUP for the rest of the run so it still
        # reaches _finish_close. Windows has no SIGHUP, so nothing changes there.
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
    facts = sessionfacts.read()    # outside the lock: it runs `ps`
    drv = terminal.driver(os.environ)
    gate = _gate_on()    # D10: --force, or a plain close of a busy record, is a stop and needs a check
    with pa_store.lock():
        records = pa_store.load_records()[0]
        rec = records.get(ns.id) if pa_store.is_agent_id(ns.id) else None
        if rec is None:
            raise OrchError("no readable record for %.80s" % ns.id, 2)
        if rec["state"] == "closed":
            raise OrchError("%s is already closed" % rec["id"], 2)
        busy = [d["id"] for d in pa_store.busy_below(records, rec)]
        if busy and not ns.force:
            raise OrchError("%s has busy agents below it: %s" % (rec["id"], ", ".join(busy)), 2)
        on = gate and (ns.force or (not ns.self and pa_store.busy(rec)))
        _need_check(on, ns.check, rec["repo_root"], "stop", "--agent", rec["id"])
        term = rec["terminal"]
        if ns.self:
            if rec["origin"] == "adopted" and rec["served_at"] is None:
                raise OrchError("%s was adopted and has served nothing yet; it does not close itself" % rec["id"], 2)
            if (os.environ.get("LUNETERM_INSTANCE") != term.get("instance") or term["tab_id"] is None
                    or os.environ.get("LUNETERM_TAB_ID") != "%d" % term["tab_id"]):
                _block(rec, "tab-mismatch")
                raise OrchError("%s: this is not the record's tab; nothing closed" % rec["id"], 2)
        reason = "self" if ns.self else "force" if ns.force else "user"
        tab_id = term["tab_id"]
        tabs = None
        if drv.available and drv.instance == term.get("instance") and tab_id is not None:
            tabs = drv.tab_list()
        if tabs is None or not any(t.id == tab_id and t.known for t in tabs):
            if rec["state"] in pa_store.PENDING_STATES:
                _finish_close(rec, reason)
            elif _live(facts, rec["session_id"]) is not False:
                _block(rec, "tab-missing", state=None)
                raise OrchError("%s: its tab is not in this terminal and its session may be live; nothing closed"
                                % rec["id"], 2)
            else:
                _finish_close(rec, "tab-gone")
            return 0
        if not any(t.id != tab_id for t in tabs):
            _block(rec, "last-tab")
            raise OrchError("%s's tab is the terminal's last one; it is not closed" % rec["id"], 2)
        drv.tab_close(tab_id, any_origin=not term["by_orch"])
        _finish_close(rec, reason)
        if ns.self:
            pa_store.notice_roots(pa_store.roots(records, rec), "closed-idle", rec["id"], rec["name"],
                                  "%s closed itself while idle" % rec["name"])
    return 0


def cmd_focus(ns):
    drv = terminal.driver(os.environ)
    with pa_store.lock():
        rec = _load(ns.id)
        if rec["state"] == "closed":
            raise OrchError("%s is closed" % rec["id"], 2)
        if not drv.available:
            raise OrchError("no terminal: %s" % drv.reason, 2)
        if drv.instance != rec["terminal"].get("instance") or rec["terminal"]["tab_id"] is None:
            raise OrchError("%s's tab is not in this terminal" % rec["id"], 2)
        drv.tab_focus(rec["terminal"]["tab_id"])
    return 0


# -- forget ------------------------------------------------------------------------------------------------------

def cmd_forget(ns):
    on = _gate_on()
    with pa_store.lock():
        rec = _load(ns.id)
        if rec["state"] != "closed":
            raise OrchError("%s is not closed; close it first" % rec["id"], 2)
        _need_check(on, ns.check, rec["repo_root"], "forget", "--agent", rec["id"])
        reason = pa_worktree.check_forget(rec) or pa_worktree.remove(rec)
        if reason is not None:
            raise OrchError("%s not forgotten: %s" % (rec["id"], reason), 2)
        pa_store.remove_file(pa_store.record_path(rec["id"]))
        pa_store.remove_file(pa_store.task_path(rec["id"]))
        pa_store.remove_inbox(rec["session_id"])
    return 0


# -- report and take-task ----------------------------------------------------------------------------------------

def _session_record(records, session_id):
    if not pa_store.is_uuid(session_id):
        raise OrchError("not a session id (a UUID): %.80r" % (session_id,), 2)
    rec = _by_session(records, session_id)
    if rec is None:
        raise OrchError("no project agent has session %s" % session_id, 2)
    return rec


def cmd_report(ns):
    state = ns.state
    if ns.background not in (None, "on", "off"):
        raise OrchError("--background takes on or off", 2)
    if ns.question is not None:
        if state not in (None, "question"):
            raise OrchError("--question goes with --state question", 2)
        state = "question"
        if ns.text is None:
            raise OrchError("--question needs --text", 2)
    elif state == "question":
        raise OrchError("--state question needs --question ask|permission and --text", 2)
    elif ns.text is not None:
        raise OrchError("--text goes with --question", 2)
    if ns.reason is not None and state != "closed":
        raise OrchError("--reason goes with --state closed", 2)
    if state is None and not ns.user_input and not ns.compacted and ns.background is None:
        raise OrchError("report needs --state, --question, --user-input, --compacted or --background", 2)
    with pa_store.lock():
        records = pa_store.load_records()[0]
        rec = _session_record(records, ns.session)
        if rec["state"] == "closed" and (state != "closed" or ns.user_input or ns.compacted):
            raise OrchError("%s is closed; it takes only --state closed" % rec["id"], 2)
        if rec["state"] == "closed":
            return 0    # D7 (1): a second closed report keeps the first closed_reason
        now = pa_store.timestamp()
        if ns.user_input:
            rec["user_input_at"] = now
        if ns.compacted:
            rec["compacted_at"] = now
        if ns.background is not None:
            rec["background"] = ns.background == "on"    # D21: the session's own background work; read by `held`
        asked = None
        if state == "question":
            asked = pa_store.clean_text(ns.text)
        if state is not None and rec["state"] == "adopting" and state != "closed":
            pass    # until `adopt --confirm` the state stays `adopting` (confirm needs it); a question is still passed on
        elif state is not None:
            if state != "question":
                rec["question"] = None
            if state == "closed":
                rec["closed_reason"] = pa_store.clean_text(ns.reason, 200) if ns.reason is not None else None
                rec["close_blocked"] = None
            if state == "question":
                rec["question"] = {"kind": ns.question, "text": asked, "at": now}
            if rec["state"] != state or state == "question":
                _set_state(rec, state)
        pa_store.write_record(rec)
        if state == "closed":
            pa_store.remove_file(pa_store.task_path(rec["id"]))
        if asked is not None:
            pa_store.notice_roots(pa_store.roots(records, rec), "question", rec["id"], rec["name"],
                                  "%s: %s" % (ns.question, asked))
            sender = {"session_id": rec["session_id"], "agent_id": rec["id"], "name": rec["name"]}
            text = "%s is asking (%s): %s" % (rec["name"], ns.question, asked)
            if pa_store.session_class(rec["session_id"]) is None:    # D24: the roots keep the notice
                sys.stderr.write("orch: %s's question was not sent to its owners: this session's permission mode is "
                                 "not known to orch yet\n" % rec["id"])
            else:
                for sid in dict.fromkeys(o["session_id"] for o in rec["owners"]):
                    pa_store.queue_message(sid, sender, "message", text)
    return 0


TASK_HELD = {"class": "permission classes differ", "class-unknown": "a permission class is unknown",
             "unreadable": "its file has no permission class stamp or cannot be read"}


def cmd_take_task(ns):
    """Print the agent's first task once and delete it, only when the session's class is known and equals the class
    the opener had when it was written (S2: the class rule the inbox keeps). Otherwise the file stays for a later
    take-task, nothing is printed, stderr says why and each root gets one `held` notice (D9)."""
    if not pa_store.is_uuid(ns.session):
        raise OrchError("not a session id (a UUID): %.80r" % (ns.session,), 2)
    with pa_store.lock():
        records = pa_store.load_records()[0]
        rec = _by_session(records, ns.session)
        there, task = pa_store.read_task(rec["id"]) if rec else (False, None)
        if not there:
            return 0
        mine = pa_store.session_class(rec["session_id"])
        reason = "unreadable" if task is None else _classes_hold(mine, task["class"])
        if reason is None:
            pa_store.remove_file(pa_store.task_path(rec["id"]))
        else:
            written = " (written %s)" % pa_store.clean_text(task["at"], 40) if task else ""
            pa_store.notice_roots(pa_store.roots(records, rec), "held", rec["id"], _name(rec),
                                  "the first task for %s%s is held: %s" % (_name(rec), written, TASK_HELD[reason]),
                                  dedupe=True)
    if reason is not None:
        sys.stderr.write("orch: %s's first task is held (%s); it stays for a later take-task\n"
                         % (rec["id"], TASK_HELD[reason]))
        return 0
    if ns.json:    # the mod re-checks the stamped class against the session's mode when the prompt is submitted (S1)
        print(json.dumps({"text": task["text"], "class": task["class"], "from": task["from"]}, separators=(",", ":")))
    else:
        sys.stdout.write(task["text"])
    return 0


# -- send and poll -----------------------------------------------------------------------------------------------

def _owns(rec, session_id, agent):
    """Whether `rec` names that session as a direct owner, as the agent `agent` (a record) or as a main session."""
    agent_id = agent["id"] if agent else None
    return any(o["session_id"] == session_id and o["agent_id"] == agent_id for o in rec["owners"])


def _is_pair(records, a_sid, a, b_sid, b):
    """C2: one session is a direct owner or a root of the other's record (`a` and `b` are their records, None for a
    main session). Two agents are a pair by direct ownership only; two main sessions never are."""
    if a_sid == b_sid or (a is None and b is None):
        return False
    if a and b:
        return _owns(b, a_sid, a) or _owns(a, b_sid, b)
    main_sid, rec = (a_sid, b) if a is None else (b_sid, a)
    return _owns(rec, main_sid, None) or any(root["session_id"] == main_sid for root in pa_store.roots(records, rec))


def _warn_not_running(receiver, rec, facts):
    """Say on stderr that the main session `receiver` is not running, so nothing reads its inbox now, and which main
    sessions that own the sender (`rec`, None for a main session) are. Nothing when the session files cannot tell."""
    if _live(facts, receiver) is not False:
        return
    sids = dict.fromkeys(o["session_id"] for o in rec["owners"] if o["agent_id"] is None) if rec else {}
    running = [s for s in sids if s != receiver and _live(facts, s)]
    also = "; your owners that are running: %s" % ", ".join(running) if running else ""
    sys.stderr.write("orch: main session %s is not running; the message waits until it is resumed%s\n" % (receiver, also))


def cmd_send(ns):
    caller = _caller(ns)
    _require_on()
    to_agent = pa_store.is_agent_id(ns.to)
    if not (to_agent or pa_store.is_uuid(ns.to)):
        raise OrchError("send takes an agent id or a session id, not %.80r" % (ns.to,), 2)
    text = _read_text(ns.text, ns.file)
    with pa_store.lock():
        records = pa_store.load_records()[0]
        them = records.get(ns.to) if to_agent else _by_session(records, ns.to)
        receiver = them["session_id"] if them else None if to_agent else ns.to
        if receiver is None or not _is_pair(records, caller, _by_session(records, caller), receiver, them):
            raise OrchError("this session and %s are not a pair of orch's; nothing sent (use SendMessage)" % ns.to, 5)
        msg = pa_store.queue_message(receiver, _sender(records, caller), "message", text)
    if them is None:
        _warn_not_running(receiver, _by_session(records, caller), sessionfacts.read())    # outside the lock: it runs `ps`
    print(json.dumps({"queued": True, "seq": msg["seq"], "state": them["state"] if them else "main"},
                     separators=(",", ":")))
    return 0


def _sorted(session_id, rec, facts, pending, mine=False):
    """(the messages poll may hand out now, in seq order; [(message, reason)] for the ones it holds). `mine`: the
    session's class as the caller read it (None when unknown); read here when not given."""
    if facts.state == sessionfacts.OK and session_id in facts.twins:
        return [], [(m, "twin") for m in pending]
    if rec and rec["state"] == "closed":    # a closed agent's messages wait for its reopen
        return [], []
    if mine is False:
        mine = pa_store.session_class(session_id)
    deliverable, held = [], []
    for msg in pending:
        reason = _hold_reason(mine, msg)
        if reason is None:
            deliverable.append(msg)
        else:    # it waits aside; a later one may still be handed out
            held.append((msg, reason))
    return deliverable, held


def _ack(session_id, seq, facts):
    """Delete message `seq` when it is the one poll hands out now; a seq that is not queued is a no-op, and so is
    one poll holds now (its receiver's class changed after it was handed out: it comes again); a later one exits 2."""
    with pa_store.lock():
        rec = _by_session(pa_store.load_records()[0], session_id)
        pending = pa_store.pending_messages(session_id)
        msg = next((m for m in pending if m["seq"] == seq), None)
        if msg is None:
            return
        deliverable = _sorted(session_id, rec, facts, pending)[0]
        if not any(m["seq"] == seq for m in deliverable):
            sys.stderr.write("orch: message %d is held now, so it was not acked; it stays queued and comes again\n"
                             % seq)
            return
        if deliverable[0]["seq"] != seq:
            raise OrchError("message %d is not the next one (%d); ack in order" % (seq, deliverable[0]["seq"]), 2)
        if msg["kind"] in ("message", "task") and rec:
            rec["served_at"] = pa_store.timestamp()
            pa_store.write_record(rec)
        pa_store.remove_message(session_id, seq)


def _classes_hold(receiver_class, sender_class):
    """None when text from a sender of `sender_class` may reach a receiver of `receiver_class`: both known and equal.
    Else "class-unknown" or "class"."""
    if receiver_class is None or sender_class not in pa_store.CLASS_NAMES:
        return "class-unknown"
    return None if sender_class == receiver_class else "class"


def _hold_reason(receiver_class, msg):
    """None when `msg` may be handed to a receiver of that class, else "class" or "class-unknown"."""
    return _classes_hold(receiver_class, msg["from"]["class"])


def _held(msg, reason):
    # `at` and the sender's session id with the seq make the message's identity: the mod keys what it shows by it (D16)
    return {"seq": msg["seq"], "at": msg["at"], "from": {"name": msg["from"]["name"], "session_id": msg["from"]["session_id"]},
            "reason": reason}


def _roots_of(records, session_id):
    """The roots of the session's chain; the session itself when it is a main session or an agent with no root."""
    rec = _by_session(records, session_id)
    return (pa_store.roots(records, rec) if rec else []) or [{"session_id": session_id}]


def _notify(roots, kind, rec, text):
    """One notice per root, once (D9)."""
    with pa_store.lock():
        pa_store.notice_roots(roots, kind, rec["id"] if rec else None, _name(rec) if rec else "", text, dedupe=True)


def _notify_held(records, session_id, rec, held):
    """One `held` notice per held message, to the roots of the receiver and of that message's sender, once (D9)."""
    receiver = _name(rec) if rec else "session %s" % session_id
    with pa_store.lock():
        for msg, reason in held:
            why = "permission classes differ" if reason == "class" else "a permission class is unknown"
            text = "message %d held, %s: from %s to %s" % (msg["seq"], why, msg["from"]["name"], receiver)
            pa_store.notice_roots(_roots_of(records, session_id) + _roots_of(records, msg["from"]["session_id"]),
                                  "held", rec["id"] if rec else None, receiver if rec else "", text, dedupe=True)


def _self_facts(records, rec, cls):
    """D6: the polling session's own record as registry facts only, or None when no record names it. `cls`: its class as
    poll read it."""
    if rec is None:
        return None
    return {"id": rec["id"], "state": rec["state"], "shown": pa_store.shown_state(rec), "origin": rec["origin"],
            "task": os.path.lexists(pa_store.task_path(rec["id"])), "class": cls,
            "busy": bool(pa_store.busy_below(records, rec)),
            "served": rec["served_at"] is not None,
            "owners": [{"session_id": o["session_id"], "agent_id": o["agent_id"]} for o in rec["owners"]]}


def cmd_poll(ns):
    session_id = ns.session
    if not pa_store.is_uuid(session_id):
        raise OrchError("not a session id (a UUID): %.80r" % (session_id,), 2)
    facts = sessionfacts.read()    # outside the lock: it runs `ps`
    if ns.ack is not None:
        _ack(session_id, ns.ack, facts)
    pa_check.settle_for_poll(session_id)    # its own due checks first, so their check-result goes out in this poll
    records = pa_store.load_records()[0]
    rec = _by_session(records, session_id)
    pending = pa_store.pending_messages(session_id)
    # One read of the mode file serves the judgement, `self.class` and `mode`: the mod's delivery check (S1) lets a prompt in
    # only when `mode` is the one the engine reported for it, so the answer it gets was judged on that very mode.
    mode = pa_store.session_mode(session_id)
    mine = pa_store.CLASSES.get(mode)
    deliverable, held = _sorted(session_id, rec, facts, pending, mine)
    if facts.state == sessionfacts.OK and session_id in facts.twins:    # said even with nothing queued, as before
        _notify(_roots_of(records, session_id), "twin", rec,
                "two live processes use session %s; orch delivers nothing to it" % session_id)
    elif held:
        _notify_held(records, session_id, rec, held)
    out = {"inbox": deliverable[:1], "notices": pa_store.read_notices(session_id),
           "held": [_held(m, reason) for m, reason in held], "self": _self_facts(records, rec, mine),
           "mode": mode}
    if facts.state != sessionfacts.OK:
        out["sessions"] = facts.state    # no twin check was possible
    print(json.dumps(out, separators=(",", ":")))
    return 0


def cmd_gate(ns):
    """The effective value of `project_agents` in this process's environment (pa_gate.effective), with its parts: the
    setting before the terminal rule, whether settings.json holds a value for it, and the terminal. It reads the
    settings file and the environment only: no `ctl` call, no `ps`, no registry read, nothing written."""
    stored = settings.load(warn=False)
    value, why, detail = pa_gate.effective(stored, os.environ)
    setting, was_stored = pa_gate.stored_value(stored)
    problem = pa_gate.terminal_problem(os.environ)
    print(json.dumps({"v": 1, "value": value, "setting": setting, "stored": was_stored,
                      "terminal": "luneterm" if problem is None else None, "why": why, "detail": detail},
                     separators=(",", ":")))
    return 0


# -- clash ---------------------------------------------------------------------------------------------------------

def cmd_clash(ns):
    """The clash facts for one action (clash.py); reads only, works whatever the gate."""
    repo = _main_checkout(ns.repo)
    target = clash.parse_target(ns.action, ns.branch, ns.agent, ns.session)
    asker = ns.caller if ns.caller is not None else os.environ.get("CLAUDE_CODE_SESSION_ID")
    if ns.caller is not None and not pa_store.is_uuid(ns.caller):
        raise OrchError("not a session id (a UUID): %.80r" % (ns.caller,), 2)
    print(json.dumps(clash.facts(repo, ns.action, target, asker if pa_store.is_uuid(asker) else None),
                     separators=(",", ":")))
    return 0


# -- registration ------------------------------------------------------------------------------------------------

def cmd_project_agents(ns, extra):
    return ns.verb_handler(ns)


def register(add):
    sp = add("project-agents", cmd_project_agents,
             "sessions orch runs in other repos: status | list | open | adopt | release | close | focus | forget | "
             "report | take-task | send | clash | check | poll")
    verbs = sp.add_subparsers(dest="verb", metavar="VERB", parser_class=type(sp))
    verbs.required = True

    def verb(name, handler, help_text):
        parser = verbs.add_parser(name, help=help_text, allow_abbrev=False)
        parser.set_defaults(verb_handler=handler)
        return parser

    verb("status", cmd_status, "one line per record").add_argument("id", nargs="?", default=None, metavar="ID")
    verb("list", cmd_list, "every record as JSON").add_argument("--json", action="store_true", required=True)

    p = verb("open", cmd_open, "open (or share, or reopen) an agent in another repo")
    p.add_argument("repo", metavar="REPO")
    p.add_argument("--task", default=DEFAULT_KEY, metavar="KEY")
    text = p.add_mutually_exclusive_group()
    text.add_argument("--for", dest="for_text", default=None, metavar="TEXT")
    text.add_argument("--for-file", dest="for_file", default=None, metavar="PATH")
    p.add_argument("--new", action="store_true")
    p.add_argument("--model", default=None, metavar="MODEL", help="the model of a new session (not a resume)")
    p.add_argument("--effort", default=None, metavar="LEVEL", help="the effort of a new session (not a resume)")
    p.add_argument("--caller", default=None, metavar="SESSION_ID")

    p = verb("close", cmd_close, "close an agent's tab")
    p.add_argument("id", metavar="ID")
    how = p.add_mutually_exclusive_group()
    how.add_argument("--self", action="store_true")
    how.add_argument("--force", action="store_true")
    p.add_argument("--check", default=None, metavar="CHECK_ID",
                   help="a clear clash check (check ask --for stop --agent ID); needed for --force, or a close of a busy agent, while "
                        "project agents are on, ignored while off")

    p = verb("adopt", cmd_adopt, "manage a session the user opened")
    p.add_argument("session_id", nargs="?", default=None, metavar="SESSION_ID")
    how = p.add_mutually_exclusive_group()
    how.add_argument("--confirm", action="store_true")
    how.add_argument("--self", action="store_true")
    p.add_argument("--session", default=None, metavar="SESSION_ID")
    p.add_argument("--task", default=None, metavar="KEY")
    p.add_argument("--caller", default=None, metavar="SESSION_ID")
    p.add_argument("--check", default=None, metavar="CHECK_ID",
                   help="a clear clash check (check ask --for adopt --session SID); needed for adopt SESSION_ID "
                        "while project agents are on, ignored while off")

    p = verb("release", cmd_release, "drop one owner of an agent, or give an adopted session back")
    p.add_argument("id", metavar="ID")
    what = p.add_mutually_exclusive_group(required=True)
    what.add_argument("--owner", default=None, metavar="SESSION_ID")
    what.add_argument("--all", action="store_true")

    verb("focus", cmd_focus, "bring an agent's tab to the front").add_argument("id", metavar="ID")
    p = verb("forget", cmd_forget, "remove a closed agent's record, worktree and branch")
    p.add_argument("id", metavar="ID")
    p.add_argument("--check", default=None, metavar="CHECK_ID",
                   help="a clear clash check (check ask --for forget --agent ID); needed while project agents are "
                        "on, ignored while off")

    p = verb("report", cmd_report, "an agent's own session reports its state")
    p.add_argument("--session", required=True, metavar="SESSION_ID")
    p.add_argument("--state", choices=["working", "idle", "question", "closed"], default=None)
    p.add_argument("--question", choices=["ask", "permission"], default=None)
    p.add_argument("--text", default=None)
    p.add_argument("--reason", default=None)
    p.add_argument("--user-input", dest="user_input", action="store_true")
    p.add_argument("--compacted", action="store_true")
    p.add_argument("--background", default=None, metavar="on|off",
                   help="whether the session has background work in flight (D21: an idle agent with it counts as busy "
                        "to its owners)")

    p = verb("take-task", cmd_take_task, "print an agent's first task once, to a session of its opener's class")
    p.add_argument("--session", required=True, metavar="SESSION_ID")
    p.add_argument("--json", action="store_true", help='print {"text", "class"}: the opener\'s class stamp with the text')

    p = verb("send", cmd_send, "queue a message for an agent or its main session")
    p.add_argument("to", metavar="TO")
    body = p.add_mutually_exclusive_group(required=True)
    body.add_argument("--text", default=None)
    body.add_argument("--file", default=None, metavar="PATH")
    p.add_argument("--caller", default=None, metavar="SESSION_ID")

    p = verb("gate", cmd_gate, "whether project agents are on here, and why not, as JSON")
    p.add_argument("--json", action="store_true", required=True)

    p = verb("clash", cmd_clash, "who an action (merge, push, forget, stop, adopt) could hurt, as JSON; reads only")
    p.add_argument("repo", metavar="REPO")
    p.add_argument("--for", dest="action", required=True, choices=clash.ACTIONS)
    p.add_argument("--branch", default=None, metavar="BRANCH")
    p.add_argument("--agent", default=None, metavar="AGENT_ID")
    p.add_argument("--session", default=None, metavar="SESSION_ID")
    p.add_argument("--caller", default=None, metavar="SESSION_ID")
    p.add_argument("--json", action="store_true", required=True)

    pa_check.register(verb)

    p = verb("poll", cmd_poll, "a session's next message and its notices, as JSON")
    p.add_argument("--session", required=True, metavar="SESSION_ID")
    p.add_argument("--ack", type=int, default=None, metavar="SEQ")
    p.add_argument("--json", action="store_true", required=True)
