"""orch project-agents: the verbs over the project-agent store (pa_store.py), roadmap contract C2.

    orch project-agents status [ID]                 one line per record, then the terminal
    orch project-agents list --json                 every record, with what is derived from it
    orch project-agents open REPO [--task KEY] [--for TEXT | --for-file PATH] [--new] [--caller SID]
    orch project-agents close ID [--self | --force]
    orch project-agents focus ID
    orch project-agents forget ID
    orch project-agents report --session SID [--state S] [--question ask|permission --text T] [--reason R]
                               [--user-input] [--compacted]
    orch project-agents take-task --session SID

`list` adds what Claude Code's session files say (sessionfacts.py): "sessions" is `ok` or `unknown`, each agent is
live or not (null when unknown) and `twin` or not, and "unmanaged" lists the live sessions that are no agent's.
Neither `list` nor `status`'s records call a terminal.

Locking (D4): every read-modify-write runs under pa_store.lock(), which is never held across `git worktree add`,
`docs link` or `ctl tab new`. `open` reserves under the lock (phase A), makes the worktree and the tab without it
(phase B), then finishes or undoes under it (phase C). `close` and `focus` hold it across their bounded `ctl` calls.
"""
import json
import os
import sys
import uuid

from . import current, merge, pa_store, pa_worktree, paths, sessionfacts, settings, terminal
from .paths import OrchError

DEFAULT_KEY = "general"
BIN = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # plugin/bin
PA_EXEC = os.path.join(BIN, "orch-pa-exec")
DATA_ROOT_VARS = ("ORCH_DIR", "ORCH_DATA")
OFF_MESSAGE = "project agents are off: orch setting set project_agents auto"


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
    if settings.get("project_agents") == "off":
        raise OrchError(OFF_MESSAGE, 2)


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


def _sender(records, session_id):
    rec = _by_session(records, session_id)
    return {"session_id": session_id, "agent_id": rec["id"] if rec else None,
            "name": rec["name"] if rec else "main session"}


def _group_name(root):
    return terminal.clean_name("orch: %s" % os.path.basename(root["repo_root"].rstrip("/\\")), terminal.GROUP_CAP)


# -- open --------------------------------------------------------------------------------------------------------

def _read_for(ns):
    """The first task's text (None when not given): at most 64 KiB of strict UTF-8, else exit 2."""
    if ns.for_file is not None:
        try:
            with open(ns.for_file, "rb") as fh:
                data = fh.read(pa_store.TASK_LIMIT + 1)
        except OSError as exc:
            raise OrchError("cannot read %s: %s" % (ns.for_file, exc.strerror), 2)
        if len(data) > pa_store.TASK_LIMIT:
            raise OrchError("the task text is over %d bytes (nothing was cut or written)" % pa_store.TASK_LIMIT, 2)
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise OrchError("the task text is not valid UTF-8", 2)
    elif ns.for_text is not None:
        text = ns.for_text
        try:
            text.encode("utf-8")
        except UnicodeError:
            raise OrchError("the task text is not valid UTF-8", 2)
    else:
        return None
    return pa_store.check_text(text) if text else None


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
        raise OrchError("no terminal to open a tab in: %s" % drv.reason, 2)
    st = drv.status()
    if st["protocol"] != 1:
        raise OrchError("Luneterm speaks control protocol %d; orch needs 1" % st["protocol"], 2)
    if st["control"] != "on":
        raise OrchError("Luneterm's tab control is off", 2)
    if st["instance"] != drv.instance:
        raise OrchError("Luneterm answered for another instance", 2)
    return drv


def launch_argv(python, claude, agent_id, session_args, env=None):
    """The tab's argument list (D2'/D3): orch's launcher, the marker, the data-root variables the caller has set, then
    `claude` with `session_args`. Never a shell string, a positional prompt or task text."""
    env = os.environ if env is None else env
    argv = [python, "-I", PA_EXEC, "--agent", agent_id]
    for name in DATA_ROOT_VARS:
        if env.get(name):
            argv += ["--env", "%s=%s" % (name, env[name])]
    return argv + ["--", claude] + list(session_args)


def _owner_entry(caller, my_repo, me):
    return {"session_id": caller, "repo_root": my_repo, "agent_id": me["id"] if me else None,
            "since": pa_store.timestamp()}


def _add_owner(rec, caller, my_repo, me):
    agent_id = me["id"] if me else None
    if not any(o["session_id"] == caller and o["agent_id"] == agent_id for o in rec["owners"]):
        rec["owners"].append(_owner_entry(caller, my_repo, me))


def _cap_check(records, roots, repo, key):
    limit = settings.get("project_agents_max")
    counted = sorted(i for i, r in records.items() if r["state"] != "closed" and r["terminal"]["by_orch"])
    if len(counted) >= limit:
        text = "project agent limit reached (%d/%d): %s" % (len(counted), limit, ", ".join(counted))
        pa_store.notice_roots(roots, "limit", None, "%s: %s" % (os.path.basename(repo), key), text)
        raise OrchError(text, 3)


def _new_record(repo, key, caller, my_repo, me, root, instance, made):
    name = terminal.clean_name("%s: %s" % (os.path.basename(repo), key), terminal.TITLE_CAP)
    return {"v": 1, "id": pa_store.new_agent_id(), "repo_root": repo, "task": key, "session_id": str(uuid.uuid4()),
            "name": name, "origin": "opened", "cwd": made["path"],
            "worktree": {"path": made["path"], "branch": made["branch"], "base": made["base"]},
            "root": {"session_id": root["session_id"], "repo_root": root["repo_root"]},
            "terminal": {"kind": "luneterm", "instance": instance, "tab_id": None, "group": _group_name(root),
                         "prev_group": None, "by_orch": True},
            "owners": [_owner_entry(caller, my_repo, me)], "state": "starting", "state_at": pa_store.timestamp(),
            "question": None, "user_input_at": None, "served_at": None, "compacted_at": None, "closed_reason": None,
            "close_blocked": None}


def _phase_a(ns, caller, repo, key, text, drv, um_before):
    """Under the lock: C2's (1)-(7). Returns (printed result, None) when nothing is to be opened, else
    (None, (record reserved, how: "new"|"reopened", fresh session id or not))."""
    records = pa_store.load_records()[0]
    me = _by_session(records, caller)
    my_repo = me["repo_root"] if me else _own_repo()
    roots = pa_store.roots(records, me) if me else [{"session_id": caller, "repo_root": my_repo}]
    if not roots:    # an agent adopted with --self that nobody shares yet: it stands for its own chain
        roots = [{"session_id": caller, "repo_root": my_repo}]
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
        if rec["root"] is None:
            rec["root"] = {"session_id": roots[0]["session_id"], "repo_root": roots[0]["repo_root"]}
        pa_store.write_record(rec)
        if text:
            pa_store.queue_message(rec["session_id"], _sender(records, caller), "task", text)
        return {"use": "agent", "id": rec["id"]}, None
    if not ns.new and um_before:                                            # (5)
        managed = {r["session_id"] for r in records.values()}
        um = [u for u in um_before if u["session_id"] not in managed]
        if um:
            print(json.dumps({"unmanaged": um}, separators=(",", ":")))
            return None, "unmanaged"
    _cap_check(records, roots, repo, key)
    if pair:                                                                             # (6)
        rec = pair[0]
        if not os.path.isdir(rec["cwd"]):
            raise OrchError("%s's folder %s no longer exists; forget it, then open again" % (rec["id"], rec["cwd"]), 2)
        fresh = isinstance(rec["closed_reason"], str) and rec["closed_reason"].startswith("open-failed")
        root = rec["root"] or roots[0]
        rec["root"] = {"session_id": root["session_id"], "repo_root": root["repo_root"]}
        rec["terminal"] = {"kind": "luneterm", "instance": drv.instance, "tab_id": None,
                           "group": _group_name(rec["root"]), "prev_group": None, "by_orch": True}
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
        pa_store.write_task(rec["id"], text)
    return None, (rec, how, fresh)


def _ours(cur, rec):
    """Whether `cur` (read again) is still the reservation `rec` this call made."""
    return (cur is not None and cur["state"] == "starting" and cur["terminal"]["tab_id"] is None
            and cur["state_at"] == rec["state_at"] and cur["session_id"] == rec["session_id"]
            and cur["terminal"].get("instance") == rec["terminal"]["instance"])


def _branch_exists(repo, branch):
    return merge.git(repo, "show-ref", "--verify", "--quiet", "refs/heads/" + branch).rc == 0


def _undo(rec, how, fresh, made_worktree, why):
    """Phase B failed: take back what this call made (non-forcing), then drop or close the reservation."""
    why = pa_store.clean_text(why, 200)
    left = None
    if how == "new":
        wt = rec["worktree"]
        if made_worktree or os.path.lexists(wt["path"]) or _branch_exists(rec["repo_root"], wt["branch"]):
            left = pa_worktree.remove(rec)    # None when both went
    with pa_store.lock():
        cur = pa_store.load_record(rec["id"])
        if not _ours(cur, rec):
            return
        if how == "new" and left is None:
            pa_store.remove_file(pa_store.record_path(rec["id"]))
            pa_store.remove_file(pa_store.task_path(rec["id"]))
            return
        prefix = "open-failed" if (how == "new" or fresh) else "reopen-failed"
        _finish_close(cur, "%s: %s" % (prefix, why))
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
    text = _read_for(ns)
    drv = _driver()
    python, claude = _executables()
    um_before = None
    if not ns.new:    # outside the lock: this reads the session files and runs git
        um_before = sessionfacts.unmanaged_in_main_checkout(repo, pa_store.load_records()[0])
        if um_before is None:
            sys.stderr.write("orch: Claude Code's session files cannot be read; skipped the unmanaged-session check\n")

    with pa_store.lock():
        result, reserved = _phase_a(ns, caller, repo, key, text, drv, um_before)
    if result is not None:
        print(json.dumps(result, separators=(",", ":")))
        return 0
    if reserved == "unmanaged":
        return 4
    rec, how, fresh = reserved

    # phase B: no lock
    made_worktree = False
    try:
        if how == "new":
            pa_worktree.create(repo, key)
            made_worktree = True
        session = ["--session-id", rec["session_id"], "-n", rec["name"]] if fresh else ["--resume", rec["session_id"]]
        tab_id = drv.tab_new(rec["cwd"], rec["terminal"]["group"], rec["name"],
                             launch_argv(python, claude, rec["id"], session))
    except OrchError as exc:
        _undo(rec, how, fresh, made_worktree, str(exc))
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


# -- close and focus ---------------------------------------------------------------------------------------------

def _live(facts, session_id):
    """True / False from the session files, None when they cannot tell."""
    if facts.state != sessionfacts.OK:
        return None
    return any(e.session_id == session_id for e in facts.live)


def cmd_close(ns):
    facts = sessionfacts.read()    # outside the lock: it runs `ps`
    drv = terminal.driver(os.environ)
    with pa_store.lock():
        records = pa_store.load_records()[0]
        rec = records.get(ns.id) if pa_store.is_agent_id(ns.id) else None
        if rec is None:
            raise OrchError("no readable record for %.80s" % ns.id, 2)
        if rec["state"] == "closed":
            raise OrchError("%s is already closed" % rec["id"], 2)
        busy = [d["id"] for d in pa_store.descendants(records, rec) if pa_store.busy(d)]
        if busy and not ns.force:
            raise OrchError("%s has busy agents below it: %s" % (rec["id"], ", ".join(busy)), 2)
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
    with pa_store.lock():
        rec = _load(ns.id)
        if rec["state"] != "closed":
            raise OrchError("%s is not closed; close it first" % rec["id"], 2)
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
    if state is None and not ns.user_input and not ns.compacted:
        raise OrchError("report needs --state, --question, --user-input or --compacted", 2)
    with pa_store.lock():
        records = pa_store.load_records()[0]
        rec = _session_record(records, ns.session)
        if rec["state"] == "closed" and (state != "closed" or ns.user_input or ns.compacted):
            raise OrchError("%s is closed; it takes only --state closed" % rec["id"], 2)
        now = pa_store.timestamp()
        if ns.user_input:
            rec["user_input_at"] = now
        if ns.compacted:
            rec["compacted_at"] = now
        asked = None
        if state is not None:
            if state != "question":
                rec["question"] = None
            if state == "closed":
                rec["closed_reason"] = pa_store.clean_text(ns.reason, 200) if ns.reason is not None else None
                rec["close_blocked"] = None
            if state == "question":
                asked = pa_store.clean_text(ns.text)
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
            for sid in dict.fromkeys(o["session_id"] for o in rec["owners"]):
                pa_store.queue_message(sid, sender, "message", text)
    return 0


def cmd_take_task(ns):
    with pa_store.lock():
        records = pa_store.load_records()[0]
        if not pa_store.is_uuid(ns.session):
            raise OrchError("not a session id (a UUID): %.80r" % (ns.session,), 2)
        rec = _by_session(records, ns.session)
        text = pa_store.take_task(rec["id"]) if rec else None
    if text:
        sys.stdout.write(text)
    return 0


# -- registration ------------------------------------------------------------------------------------------------

def cmd_project_agents(ns, extra):
    return ns.verb_handler(ns)


def register(add):
    sp = add("project-agents", cmd_project_agents,
             "sessions orch runs in other repos: status | list | open | close | focus | forget | report | take-task")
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
    p.add_argument("--caller", default=None, metavar="SESSION_ID")

    p = verb("close", cmd_close, "close an agent's tab")
    p.add_argument("id", metavar="ID")
    how = p.add_mutually_exclusive_group()
    how.add_argument("--self", action="store_true")
    how.add_argument("--force", action="store_true")

    verb("focus", cmd_focus, "bring an agent's tab to the front").add_argument("id", metavar="ID")
    verb("forget", cmd_forget, "remove a closed agent's record, worktree and branch").add_argument("id", metavar="ID")

    p = verb("report", cmd_report, "an agent's own session reports its state")
    p.add_argument("--session", required=True, metavar="SESSION_ID")
    p.add_argument("--state", choices=["working", "idle", "question", "closed"], default=None)
    p.add_argument("--question", choices=["ask", "permission"], default=None)
    p.add_argument("--text", default=None)
    p.add_argument("--reason", default=None)
    p.add_argument("--user-input", dest="user_input", action="store_true")
    p.add_argument("--compacted", action="store_true")

    verb("take-task", cmd_take_task, "print an agent's first task once").add_argument(
        "--session", required=True, metavar="SESSION_ID")
