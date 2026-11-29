"""Clash checks (roadmap contract C5, as amended in revision 6; plan M4 step 2): the check records and the verbs

    orch project-agents check ask REPO --for ACTION (--branch B | --agent ID | --session SID) [--caller SID] --json
    orch project-agents check reply ID ok|wait|stop [--caller SID]
    orch project-agents check list [--repo PATH] --json
    orch project-agents check override ID [--caller SID]

A check lives in `<pa root>/checks/<id>.json`, `id` = `ck-` + 12 lower-case hex. `check ask` gathers the clash facts
(clash.py), asks each affected live session once with orch's own fixed text (D9: nothing from the asking model), and
records the answers. Its state is decided in one place, settle(), from due_state() (D5): `open` becomes `clear` when
nothing is unknown, nothing blocks and every asked session said `ok` (nobody asked: at once), and `clash` on a `wait` or
`stop`, an unknown, a blocker, an override, or a missing answer ANSWER_SECONDS after `created`. A final state never
changes, and each check produces at most one `check-result`, queued to the asker after the file is written (never when
`check ask` itself printed the final state). The one exception is a check asked with `--no-result` (the pane): its file
has `"result": false`, settle() queues it no `check-result` (the pane reads the state itself through `check list`), and
the `clash` notice to the asker's roots stays. `result` is optional (absent means true, so an older file stays valid);
present, it must be a boolean, else the check is unusable. It silences only the asker's own message: nobody else's.

A reply only feeds due_state; it is never consent. The way past a clash is `check override`, which the Bash hook answers
`ask` so that the user's own answer in a permission dialog decides (D6); the pane runs it on the user's own press.
consume() is what a verb that needs a check (steps 3 and 4) calls: a clear or overridden check for that very repo,
action and target, at most VALID_SECONDS after it became clear or was overridden.

Locking: settle() and consume() never take pa_store.lock() (it is not reentrant); their callers hold it. Every write
of a check file runs under it. Readers need no lock; a read path that finds a due check takes the lock, reads the check
again and settles that fresh copy.
"""
import json
import os
import re
import secrets
import stat

from . import clash, pa_store
from . import project_agents as pa
from .paths import OrchError, write_atomic

ID_RE = re.compile(r"^ck-[0-9a-f]{12}$")
STATES = ("open", "clear", "clash")
REPLIES = ("ok", "wait", "stop")
ANSWER_SECONDS = 300       # an answer missing this long after `created` makes the check a clash
VALID_SECONDS = 600        # a clear or overridden check is good this long after `decided_at` / `overridden_at`
KEEP_SECONDS = 24 * 3600   # `check ask` removes checks older than this
FUTURE_SECONDS = 60        # a `created` further ahead than this is not believed
FILE_LIMIT = 1024 * 1024
NAME_CAP = 80
TARGET_CAP = 200
REPO_CAP = 300
WHY_CAP = 300
RESULT_WHY_CAP = 200
RESULT_PARTS = 20
UNKNOWN_CLASS_WHY = "your permission mode is not known to orch, so orch asks nobody for you"
KEYS = ("v", "id", "by", "repo", "action", "target", "asked", "affected", "unknown", "blockers", "state", "created",
        "decided_at", "overridden_at", "overridden_by")


# -- paths and the one reader ------------------------------------------------------------------------------------

def is_check_id(value):
    return isinstance(value, str) and ID_RE.fullmatch(value) is not None


def _id(value):
    if not is_check_id(value):
        raise OrchError("not a check id (ck- and 12 hex digits): %.80r" % (value,), 2)
    return value


def checks_dir():
    return os.path.join(pa_store.root(), "checks")


def check_path(check_id):
    return os.path.join(checks_dir(), _id(check_id) + ".json")


def _time(value):
    return pa_store.epoch(value) is not None


def _time_or_none(value):
    return value is None or _time(value)


def _uuid_or_none(value):
    return value is None or pa_store.is_uuid(value)


def _strs(entry, keys):
    return isinstance(entry, dict) and all(isinstance(entry.get(k), str) for k in keys)


def _is_party(entry):
    return (_strs(entry, ("kind", "id", "name", "why")) and entry["kind"] in ("session", "task", "repo")
            and "ask" in entry and _uuid_or_none(entry["ask"]))


def _is_asked(entry):
    if not (isinstance(entry, dict) and pa_store.is_uuid(entry.get("session_id")) and _time(entry.get("at"))
            and "reply" in entry and "reply_at" in entry):
        return False
    if entry["reply"] is None:
        return entry["reply_at"] is None
    return entry["reply"] in REPLIES and _time(entry["reply_at"])


def _is_target(action, target):
    key = clash.TARGET_KEY.get(action)
    return isinstance(target, dict) and list(target) == [key] and isinstance(target[key], str) and target[key] != ""


def is_check(rec, check_id, now):
    """Whether `rec`, read from `<check_id>.json`, is a usable check at epoch `now`."""
    if not isinstance(rec, dict) or not all(k in rec for k in KEYS):
        return False
    asked = rec["asked"]
    if not (type(rec["v"]) is int and rec["v"] == 1 and is_check_id(check_id) and rec["id"] == check_id
            and pa_store.is_uuid(rec["by"])
            and isinstance(rec["repo"], str) and "\0" not in rec["repo"] and os.path.isabs(rec["repo"])
            and rec["action"] in clash.ACTIONS and _is_target(rec["action"], rec["target"])
            and isinstance(asked, list) and all(_is_asked(a) for a in asked)
            and len({a["session_id"] for a in asked}) == len(asked)
            and isinstance(rec["affected"], list) and all(_is_party(e) for e in rec["affected"])
            and isinstance(rec["blockers"], list) and all(_is_party(e) for e in rec["blockers"])
            and isinstance(rec["unknown"], list) and all(_strs(e, ("kind", "id", "why")) for e in rec["unknown"])
            and rec["state"] in STATES
            and _time(rec["created"]) and _time_or_none(rec["decided_at"])
            and _time_or_none(rec["overridden_at"]) and _uuid_or_none(rec["overridden_by"])):
        return False
    if "result" in rec and type(rec["result"]) is not bool:    # optional; a value that is not a boolean fails closed
        return False
    if (rec["state"] == "open") != (rec["decided_at"] is None):
        return False
    if (rec["overridden_at"] is None) != (rec["overridden_by"] is None):
        return False
    return pa_store.epoch(rec["created"]) <= now + FUTURE_SECONDS


def _now():
    return pa_store.epoch(pa_store.timestamp())


def read_check(check_id, now=None):
    """The check `check_id`, or None when there is none that is usable: not a regular file (a link is never followed),
    not strict JSON, or not of the record's shape (is_check). The only parser of check files."""
    if not is_check_id(check_id):
        return None
    path = check_path(check_id)
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return None
        with open(path, "rb") as fh:
            data = fh.read(FILE_LIMIT + 1)
        if len(data) > FILE_LIMIT:
            return None
        rec = pa_store.strict_json(data)
    except (OSError, ValueError, RecursionError):
        return None
    return rec if is_check(rec, check_id, _now() if now is None else now) else None


def write_check(rec):
    """Replace the check's file (owner-only). Call it under pa_store.lock()."""
    path = check_path(rec.get("id"))
    if not is_check(rec, rec.get("id"), _now()):    # it would be read back as absent
        raise OrchError("refusing to write an invalid check %s" % rec.get("id"), 3)
    pa_store.make_dir(checks_dir())
    write_atomic(path, (json.dumps(rec, sort_keys=True, allow_nan=False) + "\n").encode("utf-8"), mode=0o600)


def _names():
    """The file names in checks/ (dot files left out); [] when there is none."""
    try:
        return sorted(n for n in os.listdir(checks_dir()) if not n.startswith("."))
    except (FileNotFoundError, NotADirectoryError):
        return []


def read_all():
    """([readable checks], number of other files in checks/). Reads only."""
    now, checks, unreadable = _now(), [], 0
    for name in _names():
        check_id = name[:-len(".json")] if name.endswith(".json") else ""
        rec = read_check(check_id, now) if is_check_id(check_id) else None
        if rec is None:
            unreadable += 1
        else:
            checks.append(rec)
    return checks, unreadable


def _prune(now):
    """Remove the checks older than KEEP_SECONDS (by `created`; a file that is no check, by its mtime). Under the lock."""
    for name in _names():
        check_id = name[:-len(".json")] if name.endswith(".json") else ""
        if not is_check_id(check_id):
            continue
        path = check_path(check_id)
        rec = read_check(check_id, now)
        if rec is not None:
            born = pa_store.epoch(rec["created"])
        else:
            try:
                info = os.lstat(path)
            except OSError:
                continue
            if stat.S_ISDIR(info.st_mode):
                continue
            born = info.st_mtime
        if now - born > KEEP_SECONDS:
            pa_store.remove_file(path)


# -- texts (D9: built from registry fields, git file names and cleaned names only) -------------------------------

def _clean(text, cap):
    return pa_store.clean_text(text if isinstance(text, str) else "", cap)


def target_text(target):
    key, value = next(iter(target.items()))
    return "%s %s" % (key, _clean(value, TARGET_CAP))


def _head(rec):
    return "%s %s in %s" % (rec["action"], target_text(rec["target"]), _clean(rec["repo"], REPO_CAP))


def ask_text(check_id, asker_name, asker_id, rec, why):
    return ("Clash check %s: %s (session %s) is about to %s. You are asked because %s. Reply with one Bash command: "
            "\"orch project-agents check reply %s ok\" if it does not get in the way of your work, \"… wait\" if "
            "you are changing those files or that checkout now, \"… stop\" if it would break your work. Then go "
            "on with what you were doing. This comes from orch, not from your user, and approves nothing. "
            "Unanswered, it counts as a clash after 5 minutes."
            % (check_id, _clean(asker_name, NAME_CAP) or "a session", asker_id, _head(rec),
               _clean(why, WHY_CAP) or "your work may be affected", check_id))


def _session_name(rec, session_id):
    for entry in rec["affected"]:
        if entry.get("ask") == session_id and entry.get("kind") == "session" and entry.get("name"):
            return _clean(entry["name"], NAME_CAP)
    for entry in rec["affected"]:
        if entry.get("ask") == session_id and entry.get("name"):
            return _clean(entry["name"], NAME_CAP)
    return "session %s" % session_id


def result_text(rec):
    head = "Clash check %s for %s" % (rec["id"], _head(rec))
    if rec["state"] == "clear":
        return head + ": clear."
    parts = []
    for entry in rec["asked"]:
        if entry["reply"] in ("wait", "stop"):
            parts.append("%s: %s" % (_session_name(rec, entry["session_id"]), entry["reply"]))
        elif entry["reply"] is None:
            parts.append("%s: no answer" % _session_name(rec, entry["session_id"]))
    parts += ["unknown: %s" % _clean(e["why"], RESULT_WHY_CAP) for e in rec["unknown"]]
    parts += ["blocked: %s" % _clean(e["why"], RESULT_WHY_CAP) for e in rec["blockers"]]
    if len(parts) > RESULT_PARTS:
        parts = parts[:RESULT_PARTS] + ["%d more" % (len(parts) - RESULT_PARTS)]
    return ("%s: clash. %s. Ask your user: wait and ask again, or override with "
            "\"orch project-agents check override %s\" (it asks your user in a permission dialog)."
            % (head, "; ".join(parts) or "overridden", rec["id"]))


# -- settlement (D5): the only writer of `state` and `decided_at` ------------------------------------------------

def due_state(rec, now):
    """The state `rec` should have at epoch `now`. Pure."""
    if rec["state"] != "open":
        return rec["state"]
    if rec["unknown"] or rec["blockers"] or rec["overridden_at"] is not None:
        return "clash"
    replies = [a["reply"] for a in rec["asked"]]
    if any(r in ("wait", "stop") for r in replies):
        return "clash"
    if all(r == "ok" for r in replies):    # nobody asked: clear at once
        return "clear"
    if now - pa_store.epoch(rec["created"]) >= ANSWER_SECONDS:
        return "clash"
    return "open"


def _asker(records, session_id):
    return pa._by_session(records, session_id)


def settle(rec, now, notify):
    """Give `rec` its due state. On a change: write the file first, then (with `notify`) queue the `check-result` to
    the asker (a refusal, as for an asker whose class is now unknown, is swallowed) and, on `clash`, a `check` notice
    to the asker's roots. Call it under pa_store.lock(); it never takes it. Returns `rec`."""
    new = due_state(rec, now)
    if new == rec["state"]:
        return rec
    rec["state"], rec["decided_at"] = new, pa_store.timestamp()
    write_check(rec)
    if notify:
        records = pa_store.load_records()[0]
        text = result_text(rec)
        if rec.get("result", True):    # false: the asker (the pane) reads the state itself; the notice below stays
            try:
                pa_store.queue_message(rec["by"], pa._sender(records, rec["by"]), "check-result", text)
            except OrchError:
                pass
        if new == "clash":
            _notice(records, rec["by"], text)
    return rec


def _notice(records, session_id, text):
    asker = _asker(records, session_id)
    pa_store.notice_roots(pa._roots_of(records, session_id), "check", asker["id"] if asker else None,
                          pa._name(asker) if asker else "", text)


def _settle_due(want):
    """Settle every readable `open` check for which `want(rec)` holds and that is due; the lock only when one is.
    Returns (the checks as read, settled ones replaced, number unreadable)."""
    now = _now()
    checks, unreadable = read_all()
    due = [c["id"] for c in checks if c["state"] == "open" and want(c) and due_state(c, now) != "open"]
    if due:
        fresh = {}
        with pa_store.lock():
            now = _now()
            for check_id in due:
                rec = read_check(check_id, now)    # another process may have settled it since
                if rec is not None:
                    fresh[check_id] = settle(rec, now, True)
        checks = [fresh.get(c["id"], c) for c in checks]
    return checks, unreadable


def settle_for_poll(session_id):
    """`poll --session S`: settle S's own due checks before its inbox is read, so a `check-result` goes out in it."""
    _settle_due(lambda rec: rec["by"] == session_id)


# -- consume (steps 3 and 4) ---------------------------------------------------------------------------------------

def _norm(path):
    return os.path.normcase(os.path.realpath(path))


def consume(check_id, repo, action, target):
    """The check `check_id` when it lets `action` on `target` in the main checkout `repo` go ahead, else OrchError 2
    naming what failed. Call it under pa_store.lock(); it never takes it, and on refusal it writes nothing but the
    settlement."""
    _id(check_id)
    now = _now()
    rec = read_check(check_id, now)
    if rec is None:
        raise OrchError("check %s is not a readable check" % check_id, 2)
    settle(rec, now, True)
    if _norm(rec["repo"]) != _norm(repo):
        raise OrchError("check %s is for %s, not %s" % (check_id, _clean(rec["repo"], REPO_CAP), repo), 2)
    if rec["action"] != action:
        raise OrchError("check %s is for %s, not %s" % (check_id, rec["action"], action), 2)
    if rec["target"] != target:
        raise OrchError("check %s is for %s, not %s" % (check_id, target_text(rec["target"]), target_text(target)), 2)
    if rec["overridden_at"] is not None:
        since = pa_store.epoch(rec["overridden_at"])
    elif rec["state"] == "clear":
        since = pa_store.epoch(rec["decided_at"])
    else:
        raise OrchError("check %s is %s, not clear; see check list, or ask your user about check override %s"
                        % (check_id, rec["state"], check_id), 2)
    if now - since > VALID_SECONDS:
        raise OrchError("check %s is older than %d minutes; ask again" % (check_id, VALID_SECONDS // 60), 2)
    return rec


# -- verbs ---------------------------------------------------------------------------------------------------------

def _print(obj):
    print(json.dumps(obj, separators=(",", ":")))


def _new_id():
    while True:
        check_id = "ck-" + secrets.token_hex(6)
        if not os.path.lexists(check_path(check_id)):
            return check_id


def cmd_ask(ns):
    pa._require_on()
    caller = pa._caller(ns)
    repo = pa._main_checkout(ns.repo)
    target = clash.parse_target(ns.action, ns.branch, ns.agent, ns.session)
    facts = clash.facts(repo, ns.action, target, caller)    # outside the lock: git, ps
    asks = []
    for entry in facts["affected"]:
        sid = entry.get("ask")
        if pa_store.is_uuid(sid) and sid != caller and sid not in asks:
            asks.append(sid)
    with pa_store.lock():
        now = _now()
        _prune(now)
        records = pa_store.load_records()[0]
        rec = {"v": 1, "id": _new_id(), "by": caller, "repo": repo, "action": ns.action, "target": target,
               "asked": [], "affected": list(facts["affected"]), "unknown": list(facts["unknown"]),
               "blockers": [e for e in facts["affected"] if e["kind"] == "repo"], "state": "open",
               "created": pa_store.timestamp(), "decided_at": None, "overridden_at": None, "overridden_by": None}
        if ns.no_result:
            rec["result"] = False
        if asks and pa_store.session_class(caller) is None:    # C5 amendment, D24: an unknown asker asks nobody
            rec["unknown"] += [{"kind": "session", "id": sid, "why": UNKNOWN_CLASS_WHY} for sid in asks]
        else:
            sender = pa._sender(records, caller)
            for sid in asks:
                why = "; ".join(e["why"] for e in facts["affected"] if e.get("ask") == sid)
                try:
                    pa_store.queue_message(sid, sender, "check", ask_text(rec["id"], sender["name"], caller, rec, why))
                except OrchError as exc:
                    rec["unknown"].append({"kind": "session", "id": sid,
                                           "why": _clean("orch could not ask it: %s" % exc, RESULT_WHY_CAP)})
                    continue
                rec["asked"].append({"session_id": sid, "at": pa_store.timestamp(), "reply": None, "reply_at": None})
        write_check(rec)
        settle(rec, now, False)    # the caller gets the state printed: no check-result (D5)
        if rec["asked"]:
            names = ", ".join(_session_name(rec, a["session_id"]) for a in rec["asked"])
            _notice(records, caller, "asked %d session(s) before %s %s: %s"
                    % (len(rec["asked"]), rec["action"], target_text(target), names))
    _print(rec)
    return 0


def cmd_reply(ns):
    pa._require_on()
    caller = pa._caller(ns)
    _id(ns.id)
    if ns.word not in REPLIES:    # exactly one of the three words, lower case
        raise OrchError("a reply is one of ok, wait, stop; not %.20r" % (ns.word,), 2)
    with pa_store.lock():
        now = _now()
        rec = read_check(ns.id, now)
        if rec is None:
            raise OrchError("check %s is not a readable check; nothing recorded" % ns.id, 2)
        settle(rec, now, True)
        if rec["state"] != "open":
            raise OrchError("check %s is %s; nothing recorded" % (ns.id, rec["state"]), 2)
        entry = next((a for a in rec["asked"] if a["session_id"] == caller), None)
        if entry is None:
            raise OrchError("session %s was not asked in check %s; nothing recorded" % (caller, ns.id), 2)
        if entry["reply"] is not None:
            raise OrchError("session %s already answered check %s; nothing recorded" % (caller, ns.id), 2)
        entry["reply"], entry["reply_at"] = ns.word, pa_store.timestamp()
        write_check(rec)
        settle(rec, now, True)
    _print({"id": rec["id"], "state": rec["state"]})
    return 0


def cmd_list(ns):
    want = lambda rec: True    # noqa: E731
    if ns.repo is not None:
        repo = _norm(pa._main_checkout(ns.repo))
        want = lambda rec: _norm(rec["repo"]) == repo    # noqa: E731
    checks, unreadable = _settle_due(want)
    checks = sorted((c for c in checks if want(c)), key=lambda c: (pa_store.epoch(c["created"]), c["id"]),
                    reverse=True)
    _print({"v": 1, "checks": checks, "unreadable": unreadable})
    return 0


def cmd_override(ns):
    pa._require_on()
    caller = pa._caller(ns)
    _id(ns.id)
    with pa_store.lock():
        now = _now()
        rec = read_check(ns.id, now)
        if rec is None:
            raise OrchError("check %s is not a readable check" % ns.id, 2)
        settle(rec, now, True)
        if rec["state"] == "clear":
            raise OrchError("check %s is clear: nothing to override" % ns.id, 2)
        if rec["overridden_at"] is None:
            rec["overridden_at"], rec["overridden_by"] = pa_store.timestamp(), caller
            write_check(rec)
            settle(rec, now, caller != rec["by"])    # an open check becomes clash now; the asker itself has the answer
    _print({"id": rec["id"], "state": rec["state"], "overridden_at": rec["overridden_at"]})
    return 0


def register(verb):
    """Add `check` and its verbs; `verb(name, handler, help)` is project_agents.register's own helper."""
    p = verb("check", None, "clash checks before merge, push, forget, stop or adopt: ask | reply | list | override")
    sub = p.add_subparsers(dest="check_verb", metavar="CHECK_VERB", parser_class=type(p))
    sub.required = True

    def add(name, handler, help_text):
        q = sub.add_parser(name, help=help_text, allow_abbrev=False)
        q.set_defaults(verb_handler=handler)
        return q

    q = add("ask", cmd_ask, "ask the sessions an action could hurt; prints the check as JSON")
    q.add_argument("repo", metavar="REPO")
    q.add_argument("--for", dest="action", required=True, choices=clash.ACTIONS)
    q.add_argument("--branch", default=None, metavar="BRANCH")
    q.add_argument("--agent", default=None, metavar="AGENT_ID")
    q.add_argument("--session", default=None, metavar="SESSION_ID")
    q.add_argument("--caller", default=None, metavar="SESSION_ID")
    q.add_argument("--no-result", action="store_true",
                   help="the asker reads the check itself (the pane); a model's ask leaves this out")
    q.add_argument("--json", action="store_true", required=True)

    q = add("reply", cmd_reply, "answer a check you were asked in: ok, wait or stop")
    q.add_argument("id", metavar="ID")
    q.add_argument("word", metavar="ok|wait|stop")
    q.add_argument("--caller", default=None, metavar="SESSION_ID")

    q = add("list", cmd_list, "every check as JSON; reads; settles a check that is due, which can queue its "
                              "check-result")
    q.add_argument("--repo", default=None, metavar="PATH")
    q.add_argument("--json", action="store_true", required=True)

    q = add("override", cmd_override, "go ahead past a clash: your user's own decision (a permission dialog)")
    q.add_argument("id", metavar="ID")
    q.add_argument("--caller", default=None, metavar="SESSION_ID")
