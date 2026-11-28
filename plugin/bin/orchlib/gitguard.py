"""`orch hook git-guard`: the PreToolUse hook on the Bash tool. It refuses git commands which bypass or loosen the
agent-docs hooks, and the commands that would turn the agent-docs switch off (agents never skip hooks; a human who
must can run the command themselves), and it asks the user before a `git push` of a project agent (pa_gate.py).

Reads the PreToolUse JSON on stdin. Exit 2 and one stderr message when blocked, else exit 0, with the `ask` answer on
stdout for such a push. The refusals act only when the `agent_docs` setting is `on`, and fail open: unreadable JSON, or
any surprise, allows the call (the git hooks still check content at commit and push). The push answer reads no setting;
in a session that has ORCH_PROJECT_AGENT it is also the answer to unreadable input and to any error on its way. It also
notes the session's permission mode while `project_agents` is not `off`. A command that names `project-agents`, `check`
and `override` (the way past a clash check) gets an `ask` in every session, whatever the setting (D6); while
`project_agents` is on, the push `ask` also carries the clash facts of the branch (D8).

The decision is per command line (gitrules.py): a line that runs no git is allowed, except an `AGENTDOCS_ALLOW=`
assignment and the switch-off commands `orch docs disable` / `orch setting set agent_docs off`, refused anywhere. A line
with a git word in any position (behind timeout, time, !, xargs, if/then, { }, for/do, a subshell, `bash -c`/`eval`,
a `$(...)` or backticks) is refused when any of its commands holds a risky word:
  - `--no-verify` or an abbreviation of it, as text anywhere in a command (a quoted message, `x=--no-verify`, a
    substitution's output source); `-n` (or a short-flag group holding n) beside `commit` in one command, or from an
    assignment value or a substitution on a line with a `commit` word
  - `hookspath` (any case) as text; an `agentdocs.` or `alias.` key at the start of a word or after `=` (reads and
    --unset of `git config` excepted)
  - an assignment, export, unset, `env -u` of HOME, XDG_CONFIG_HOME, GIT_CONFIG*, GIT_EXEC_PATH, PATH, PYTHON*, ORCH_BIN,
    ORCH_DATA, ORCH_DIR, ORCH_DOCS_PRIVATE, AGENTDOCS_ALLOW or CLAUDECODE; `env -i`, `env -`,
    `exec -c` (also `-cl`, `-a NAME -c`), `sudo -i`, `setpriv --reset-env`, `sudo` before a git word (each starts git
    with an empty or reset environment)
Data, never checked: heredoc bodies (`<<`, `<<-`; except the `$(...)`/backticks of an unquoted one, which run),
comments, and the arguments of `echo`/`grep` unless that command sits inside a `$(...)`, backticks or a subshell. The
strings of `bash -c`/`sh -c`/`eval`/`env -S` and a `$(...)` inside a quoted word are also read as command lines. A line
that cannot be read (an unclosed quote, an unterminated heredoc) is judged on its raw words, fail closed. Over-blocking is accepted; the message
says the user can run the command. Known gap: a script or a sourced file that runs git is not read."""
import os
import sys


def settings_file():
    """Where settings.json is: the same rule as settings.settings_path(), repeated here so the switch-off path does not
    import the rest of orch (a test keeps the two equal)."""
    if os.environ.get("ORCH_DATA"):
        return os.path.join(os.environ["ORCH_DATA"], "settings.json")
    if os.environ.get("ORCH_DIR"):
        return os.path.join(os.environ["ORCH_DIR"], ".orch-settings.json")
    home = (os.environ.get("HOME") if os.name == "nt" else None) or os.path.expanduser("~")   # as paths.user_home()
    return os.path.join(home, ".claude", "orch-data", "settings.json")


# Here and not in pa_gate, so that it can still be given when that module is what fails.
PUSH_ASK = {"hookSpecificOutput": {
    "hookEventName": "PreToolUse", "permissionDecision": "ask",
    "permissionDecisionReason": "orch: this session is a project agent; a git push needs your OK here"}}


def load_settings():
    """settings.json's object when it names a switch a hook reads, else {} (as for a missing or malformed file)."""
    try:
        with open(settings_file(), encoding="utf-8") as fh:
            text = fh.read()
        if '"agent_docs"' not in text and '"project_agents"' not in text:
            return {}
        import json
        data = json.loads(text)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def switch_on(settings=None):
    """True only when settings.json holds agent_docs = "on"; a missing or malformed file is off."""
    return (load_settings() if settings is None else settings).get("agent_docs") == "on"


def run():
    payload, settings = None, {}
    try:
        import json
        payload = json.load(sys.stdin)
    except BaseException:
        pass
    try:
        settings = load_settings()
        from . import pa_gate
        pa_gate.note_mode(payload, settings)
    except BaseException:   # never changes the answer
        pass
    try:
        if switch_on(settings):
            from . import gitrules
            cmd = payload.get("tool_input", {}).get("command", "")
            bad = gitrules.reasons(cmd) if isinstance(cmd, str) else []
            if bad:
                sys.stderr.write(gitrules.message(bad) + "\n")
                return 2    # a refusal wins: no push answer
    except BaseException:   # fail open
        pass
    try:
        from . import pa_gate
        answer = pa_gate.bash_answer(payload, os.environ)
    except BaseException:
        answer = PUSH_ASK if "ORCH_PROJECT_AGENT" in os.environ else None
    if answer is not None:
        sys.stdout.write(json.dumps(answer) + "\n")
    return 0
