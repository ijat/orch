"""The hook side of project agents: the push `ask` of `orch hook git-guard`, the note of each session's permission
mode that the class rule of `send` and `poll` reads, `orch hook project-agents`, the permission answer for orch's
two session tools, and `orch hook mode`, the writer the project-agents mod runs with the mode the engine reported.

It runs on every Bash call, so it loads only json, os, re, stat, sys, time and gitguard (clash only for a managed
session's push while the gate is on), and repeats what it needs of pa_store (a test keeps the directory and the record
rules equal). A session is managed when ORCH_PROJECT_AGENT is defined, with any
value, or when a record that parses names the payload's session id. Both signals are advisory against the agent they
gate: a settings file can empty the variable, and a record is a file the agent can delete.
"""
import json
import os
import re
import stat
import sys
import time

from . import gitguard

MARKER = "ORCH_PROJECT_AGENT"
AGENT_ID_RE = re.compile(r"pa-[0-9a-f]{12}")
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
KEY_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,47}")
MODE_RE = re.compile(r"[A-Za-z]{1,32}")
STATES = ("starting", "adopting", "working", "idle", "question", "closed")
SETTING_ON = ("auto", "offer")
# The one definition of the setting's default and allowed values (settings.SETTINGS reads them from here). The default is
# `auto` (D28); `effective` still turns it off outside a supported terminal (D26 R1). The hooks load this module on every
# Bash call, so it stays free of the store and the CLI.
DEFAULT = "auto"
VALUES = ("auto", "offer", "off")
# What terminal.driver() needs of the environment, repeated here for the same reason as pa_store's rules (a test keeps
# the two equal: the availability and the reason).
INSTANCE_RE = re.compile(r"[A-Za-z0-9_-]{8,64}")
# orch's two session tools (the hooks.json matcher names the same two) and the reasons shown with an answer for them.
OPEN_TOOL, SEND_TOOL = "mcp__orch__orch_open", "mcp__orch__orch_send"
ALLOW_REASON = "orch: a project-agents tool between sessions orch manages"
OFFER_REASON = "orch: opening a project agent (project_agents is offer)"
# The push predicate reads the command without its line continuations and quoting characters, so g''it, "git", \git,
# pu""sh and a word split by a backslash-newline are seen.
CONTINUATION_RE = re.compile(r"\\\r?\n")
QUOTING_RE = re.compile(r"[\"'\\]")
GIT_RE = re.compile("git", re.I | re.A)
PUSH_RE = re.compile(r"(?<![A-Za-z0-9_])push(?![A-Za-z0-9_])", re.I | re.A)
# The way past a clash check (D6): any command that names project-agents, check and override gets a dialog.
OVERRIDE_REASON = "orch: overriding a clash check needs your OK here"
AGENTS_RE = re.compile(r"project-agents", re.I | re.A)
CHECK_RE = re.compile(r"(?<![A-Za-z0-9_])check(?![A-Za-z0-9_])", re.I | re.A)
OVERRIDE_RE = re.compile(r"(?<![A-Za-z0-9_])override(?![A-Za-z0-9_])", re.I | re.A)
FACTS_SECONDS = 4    # the push dialog's time for its clash facts (D8)


def is_push(command):
    """Coarse and fail safe: `git` anywhere and `push` as a word of its own (`git log --grep=push` counts too)."""
    text = QUOTING_RE.sub("", CONTINUATION_RE.sub("", command))
    return bool(GIT_RE.search(text) and PUSH_RE.search(text))


def is_override(command):
    """Coarse and fail safe, as is_push: `project-agents`, the word `check` and the word `override` all in the command.
    A false positive costs a dialog; a miss costs the dialog only (the verb still needs the user's own press)."""
    text = QUOTING_RE.sub("", CONTINUATION_RE.sub("", command))
    return bool(AGENTS_RE.search(text) and CHECK_RE.search(text) and OVERRIDE_RE.search(text))


def root(env):
    """pa_store.root() for the environment `env`."""
    if env.get("ORCH_DATA"):
        return os.path.join(env["ORCH_DATA"], "project-agents")
    if env.get("ORCH_DIR"):
        return os.path.join(env["ORCH_DIR"], ".orch-project-agents")
    home = (env.get("HOME") if os.name == "nt" else None) or os.path.expanduser("~")    # as paths.user_home()
    return os.path.join(home, ".claude", "orch-data", "project-agents")


# -- the record signal -------------------------------------------------------------------------------------------

def _full(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _unique_keys(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate key")
        out[key] = value
    return out


def _finite(text):
    value = float(text)
    if value - value != 0:    # nan or an infinity
        raise ValueError("not a finite number")
    return value


def _absolute(value):
    return isinstance(value, str) and "\0" not in value and os.path.isabs(value)


def _is_owner(value):
    return (isinstance(value, dict) and _full(UUID_RE, value.get("session_id")) and "agent_id" in value
            and (value["agent_id"] is None or _full(AGENT_ID_RE, value["agent_id"])))


def _is_record(rec, agent_id):
    """pa_store.is_record."""
    if not isinstance(rec, dict) or "root" not in rec or "worktree" not in rec:
        return False
    owners, top, terminal, worktree = rec.get("owners"), rec["root"], rec.get("terminal"), rec["worktree"]
    return (type(rec.get("v")) is int and rec["v"] == 1
            and _full(AGENT_ID_RE, agent_id) and rec.get("id") == agent_id
            and _full(UUID_RE, rec.get("session_id"))
            and _full(KEY_RE, rec.get("task"))
            and rec.get("state") in STATES
            and isinstance(owners, list) and all(_is_owner(o) for o in owners)
            and (top is None or (isinstance(top, dict) and _full(UUID_RE, top.get("session_id"))
                                 and isinstance(top.get("repo_root"), str)))
            and _absolute(rec.get("repo_root")) and _absolute(rec.get("cwd"))
            and isinstance(terminal, dict) and type(terminal.get("by_orch")) is bool and "tab_id" in terminal
            and (terminal["tab_id"] is None or type(terminal["tab_id"]) is int)
            and (worktree is None or (isinstance(worktree, dict)
                                      and all(isinstance(worktree.get(k), str) for k in ("path", "branch", "base")))))


def _record_session(path, agent_id):
    """The session id of the record in `path`, None when it holds none that parses."""
    try:
        if not os.path.isfile(path):    # a FIFO or a device would block or never end
            return None
        with open(path, "rb") as fh:
            rec = json.loads(fh.read().decode("utf-8"), object_pairs_hook=_unique_keys, parse_float=_finite,
                             parse_constant=_finite)
    except (OSError, ValueError, RecursionError):
        return None
    return rec["session_id"] if _is_record(rec, agent_id) else None


def _recorded(session_id, base):
    """Whether a record in `base`, in any state, is of `session_id`. A store that exists but cannot be listed counts
    as one: fail closed, the cost is a dialog."""
    try:
        names = os.listdir(base)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    if not _full(UUID_RE, session_id):
        return False
    return any(_record_session(os.path.join(base, name), name[:-len(".json")]) == session_id
               for name in names if name.endswith(".json") and not name.startswith("."))


def _ask(reason):
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask",
                                   "permissionDecisionReason": reason}}


def _facts_cwd(payload):
    """The payload's cwd when it names a directory, else the hook's own (which Claude Code sets to the session's)."""
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and "\0" not in cwd and os.path.isabs(cwd) and os.path.isdir(cwd):
        return cwd
    return os.getcwd()


def _push_ask(payload, env):
    """gitguard.PUSH_ASK, with " Clash facts: <line>" added while the effective gate is on in `env` (D8). Off: today's
    answer exactly, and nothing is imported or run. The facts never decide the ask."""
    try:
        if effective(gitguard.load_settings(), env)[0] not in SETTING_ON:
            return gitguard.PUSH_ASK
        from . import clash    # only here: an ordinary Bash call never loads it
        deadline = time.monotonic() + FACTS_SECONDS
        line = clash.hook_line(_facts_cwd(payload), payload.get("session_id"), deadline)
    except BaseException as exc:
        line = " Clash facts unknown: %s" % type(exc).__name__
    return _ask(gitguard.PUSH_ASK["hookSpecificOutput"]["permissionDecisionReason"] + line)


def push_answer(payload, env):
    """gitguard.PUSH_ASK for a git push in a managed session (with the clash facts while the gate is on), else None.
    `payload` is the hook's parsed stdin, None when it could not be read; then, and on any error, only the variable can
    be read."""
    try:
        if payload is not None:
            tool_input = payload.get("tool_input")
            command = tool_input.get("command") if isinstance(tool_input, dict) else None
            if not isinstance(command, str) or not is_push(command):
                return None
            managed = MARKER in env or _recorded(payload.get("session_id"), root(env))
            return _push_ask(payload, env) if managed else None
    except BaseException:
        pass
    return gitguard.PUSH_ASK if MARKER in env else None


def bash_answer(payload, env):
    """The PreToolUse answer for a Bash call: one `ask` when the command is an override of a clash check (every
    session, whatever the setting) and/or a push in a managed session (both reasons in the one answer), else None. A
    failure in the push part falls back to the plain push ask, as gitguard.run does."""
    reasons = []
    try:
        tool_input = payload.get("tool_input") if isinstance(payload, dict) else None
        command = tool_input.get("command") if isinstance(tool_input, dict) else None
        if isinstance(command, str) and is_override(command):
            reasons.append(OVERRIDE_REASON)
    except BaseException:
        pass
    try:
        push = push_answer(payload, env)
    except BaseException:
        push = gitguard.PUSH_ASK if MARKER in env else None
    if push is not None:
        reasons.append(push["hookSpecificOutput"]["permissionDecisionReason"])
    return _ask(" ".join(reasons)) if reasons else None


# -- the gate: one rule for "project agents are on" ----------------------------------------------------------------

def stored_value(settings):
    """(the setting's value before the terminal rule, whether settings.json holds an allowed value for the key): the
    stored value when it is one of VALUES exactly (a string), else DEFAULT. `settings` is the settings object (as
    gitguard.load_settings() or settings.load() return it)."""
    value = settings.get("project_agents") if isinstance(settings, dict) else None
    if type(value) is str and value in VALUES:
        return value, True
    return DEFAULT, False


def terminal_problem(env):
    """None when `env` names a supported terminal (as terminal.driver(env).available: LUNETERM_BIN an absolute path to
    an executable regular file, LUNETERM_INSTANCE a valid token; no process is run), else terminal's one-line reason."""
    path, instance = env.get("LUNETERM_BIN"), env.get("LUNETERM_INSTANCE")
    if not path:
        return "LUNETERM_BIN is not set"
    if not os.path.isabs(path):
        return "LUNETERM_BIN is not an absolute path"
    try:
        mode = os.stat(path).st_mode
    except (OSError, ValueError):
        return "LUNETERM_BIN names no file"
    if not stat.S_ISREG(mode) or not os.access(path, os.X_OK):
        return "LUNETERM_BIN is not an executable file"
    if not instance:
        return "LUNETERM_INSTANCE is not set"
    if not INSTANCE_RE.fullmatch(instance):
        return "LUNETERM_INSTANCE is not an instance token"
    return None


def effective(settings, env):
    """(value, reason, detail): the effective `project_agents` value `auto|offer|off`, then why it is `off`: None when
    it is not, "setting" when the setting is off, "no-terminal" with the terminal's reason as detail when the setting
    is on and `env` names no supported terminal (roadmap D26 R1). The one reader every gate uses."""
    value, _stored = stored_value(settings)
    if value == "off":
        return "off", "setting", None
    problem = terminal_problem(env)
    if problem is not None:
        return "off", "no-terminal", problem
    return value, None, None


# -- mode notes --------------------------------------------------------------------------------------------------

def note_mode(payload, settings=None):
    """Write the session's permission mode to `modes/<session id>` when it differs from what is there. Only with
    project_agents not off, and only from a payload of the session itself (a subagent's mode is not the session's).
    `settings` is gitguard.load_settings() when the caller has read it. Never raises: no hook answer depends on it."""
    try:
        session_id, mode = payload.get("session_id"), payload.get("permission_mode")
        if "agent_id" in payload or not _full(UUID_RE, session_id) or not _full(MODE_RE, mode):
            return
        if settings is None:
            settings = gitguard.load_settings()
        if effective(settings, os.environ)[0] not in SETTING_ON:
            return
        path = os.path.join(root(os.environ), "modes", session_id)
        data = (mode + "\n").encode("ascii")
        if os.path.isfile(path):
            with open(path, "rb") as fh:
                if fh.read(len(data) + 1) == data:
                    return
        from .paths import write_atomic, writes_allowed    # a heavier import: only when there is a mode to write
        if writes_allowed():
            os.makedirs(os.path.dirname(path), exist_ok=True)
            write_atomic(path, data)
    except BaseException:
        pass


# -- the session tools -------------------------------------------------------------------------------------------

def tool_answer(payload, settings, env=None):
    """The PreToolUse answer for orch's two session tools, None to give none: only for exactly those names, called by
    the session itself, with project_agents on (effective(): the setting and a supported terminal in `env`, os.environ
    by default). `auto` allows both; `offer` asks before an open and allows a send. The call's input is not read."""
    if not isinstance(payload, dict) or "agent_id" in payload:
        return None
    tool, setting = payload.get("tool_name"), effective(settings, os.environ if env is None else env)[0]
    if tool not in (OPEN_TOOL, SEND_TOOL) or setting not in SETTING_ON:
        return None
    ask = setting == "offer" and tool == OPEN_TOOL
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask" if ask else "allow",
                                   "permissionDecisionReason": OFFER_REASON if ask else ALLOW_REASON}}


def run(stdin=None, stdout=None):
    """`orch hook project-agents`: note the caller's mode, then print tool_answer's answer or nothing. `stdin` is a
    binary stream. Always returns 0; after any error nothing is printed, which leaves the call to the permission
    check."""
    try:
        data = (sys.stdin.buffer if stdin is None else stdin).read()
        payload = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_keys, parse_float=_finite,
                             parse_constant=_finite)
        settings = gitguard.load_settings()
        note_mode(payload, settings)
        answer = tool_answer(payload, settings)
        if answer is not None:
            out = sys.stdout if stdout is None else stdout
            out.write(json.dumps(answer) + "\n")
            out.flush()
    except BaseException:    # never an `allow` on doubt
        pass
    return 0


def mode_run(stdin=None):
    """`orch hook mode`: the mod's way to give orch the permission mode the engine reported for its own session. Reads
    one JSON object (duplicate keys refused, as run() reads) and passes it to note_mode, the only writer of `modes/`
    and the only validation. Prints nothing; always returns 0, after any error too."""
    try:
        data = (sys.stdin.buffer if stdin is None else stdin).read()
        payload = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_keys, parse_float=_finite,
                             parse_constant=_finite)
        if isinstance(payload, dict):
            note_mode(payload)
    except BaseException:
        pass
    return 0
