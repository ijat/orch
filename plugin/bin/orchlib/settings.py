"""orch setting get|set NAME [VALUE]: orch's own switches, in one small JSON file (settings.json).

The file is `<data root>/settings.json` (~/.claude/orch-data/settings.json). Under ORCH_DATA it moves with the data root;
under ORCH_DIR alone (a development copy told where to write) it is `<ORCH_DIR>/.orch-settings.json`, so a scratch run
never reads or writes the real one. A missing file, a missing key or a malformed file means the default (a malformed file
also prints one warning line to stderr); no command here fails because of the file's content. A bad value given to
`set` exits 1, 2 for the project_agent* settings.
"""
import json
import os
import re

from . import pa_gate
from .paths import OrchError, data_root, require_write_allowed, warn_stderr, write_atomic


class IntRange(object):
    """The allowed values of an integer setting: a JSON integer (never a bool) from low to high."""

    def __init__(self, low, high):
        self.low, self.high = low, high

    def __contains__(self, value):
        return type(value) is int and self.low <= value <= self.high

    def parse(self, text):
        """The integer a decimal string in range stands for, else None."""
        if text is None or not re.fullmatch(r"[0-9]{1,9}", text) or int(text) not in self:
            return None
        return int(text)


# name -> (default, allowed values: a tuple of strings, or an IntRange stored as a JSON integer)
SETTINGS = {
    "mythos_review": ("off", ("on", "off")),
    # Keep agent docs out of repos: the managed CLAUDE.md block carries the rule text, the git guard acts (orch docs).
    "agent_docs": ("off", ("on", "off")),
    # Whether the memory skill has already offered the global auto-memory switch (it offers it once).
    "memory_global_offered": ("no", ("yes", "no")),
    # Whether orch may open and message agents in other repos (orch project-agents).
    "project_agents": (pa_gate.DEFAULT, pa_gate.VALUES),    # one definition, shared with the hooks (pa_gate.effective)
    # How many agents orch may have open at once, and the idle minutes after which one is closed.
    "project_agents_max": (6, IntRange(1, 20)),
    "project_agent_idle_min": (30, IntRange(5, 1440)),
    # Fresh start (a session's own cleanup): when the pane may swap a big, cold session for a fresh one seeded from the task.
    "fresh_resume": ("auto", ("off", "suggest", "auto")),        # at a resumed session's start
    "fresh_checkpoint": ("auto", ("off", "suggest", "auto")),    # at an orchestrator checkpoint (fresh_when_idle)
    "fresh_adhoc": ("on", ("on", "off")),                        # the no-task button (never automatic)
    "fresh_threshold_k": (250, IntRange(50, 900)),               # "big" = this many thousand tokens or more
    # Fresh start at a task boundary (plan approved, milestone end, task end, task start): `orch fresh`, acted on by the pane.
    "fresh_boundary": ("auto", ("off", "suggest", "auto")),
    "fresh_boundary_k": (100, IntRange(50, 900)),                # "big" at a boundary (lower than the checkpoint's bar)
    # Where orch's instructions reach a session: SessionStart's additionalContext, or the CLAUDE.md block (install-instructions).
    "instructions": ("inject", ("inject", "file")),
    # Whether orch records every terminal session (orch hook session; orch sessions): one small file per session.
    "session_tracking": ("on", ("on", "off")),
    # Whether the artifacts of merged tasks are erased 30 days after the task ended (orch prune --auto, started from a session start at most once a day; .md files stay).
    "artifact_autoprune": ("on", ("on", "off")),
    # Whether orch shortens two tool outputs (orch hook view): a whole-file Read of a big task .md file to its outline, and long grep output.
    "outline_reads": ("on", ("on", "off")),
    "compact_grep": ("on", ("on", "off")),
}
BAD_VALUE_EXITS_2 = ("project_agents", "project_agents_max", "project_agent_idle_min")


def settings_path():
    if os.environ.get("ORCH_DATA"):
        return os.path.join(data_root(), "settings.json")
    if os.environ.get("ORCH_DIR"):
        return os.path.join(os.environ["ORCH_DIR"], ".orch-settings.json")
    return os.path.join(data_root(), "settings.json")


def load(warn=True):
    """The file's object, {} when it is missing or malformed (one warning line for a malformed one)."""
    path = settings_path()
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        if warn:
            warn_stderr("%s is not readable (%s); using the defaults" % (path, str(exc).splitlines()[0] if str(exc) else type(exc).__name__))
        return {}
    if not isinstance(data, dict):
        if warn:
            warn_stderr("%s is not a JSON object; using the defaults" % path)
        return {}
    return data


def get(name):
    """The setting's value: the stored one when it is allowed, else the default."""
    default, allowed = SETTINGS[name]
    value = load().get(name)
    return value if value in allowed else default


def _known(name):
    if name not in SETTINGS:
        raise OrchError("unknown setting %r (known: %s)" % (name, ", ".join(sorted(SETTINGS))), 1)


def update(values=None, delete=()):
    """Write settings.json with `values` set and the keys in `delete` removed, keeping every other key. Behind
    `setting set` and orch's own records (not user-settable names); a refused write raises OrchError."""
    require_write_allowed()
    data = load()
    data.update(values or {})
    for key in delete:
        data.pop(key, None)
    path = settings_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    write_atomic(path, (json.dumps(data, indent=2, sort_keys=True) + "\n").encode("utf-8"))


def _parse(name, text):
    """The value to store for `set NAME TEXT`; OrchError (nothing written) when the setting does not allow it."""
    allowed = SETTINGS[name][1]
    code = 2 if name in BAD_VALUE_EXITS_2 else 1
    if isinstance(allowed, IntRange):
        value = allowed.parse(text)
        if value is None:
            raise OrchError("setting %s must be an integer from %d to %d (got %r)"
                            % (name, allowed.low, allowed.high, text), code)
        return value
    if text not in allowed:
        raise OrchError("setting %s must be one of: %s (got %r)" % (name, " | ".join(allowed), text), code)
    return text


def cmd_setting(ns, extra):
    _known(ns.name)
    if ns.action == "get":
        if ns.value is not None:
            raise OrchError("setting get takes only a name", 1)
        print(get(ns.name))
        return 0
    value = _parse(ns.name, ns.value)
    update({ns.name: value})
    print(value)
    return 0


def register(add):
    sp = add("setting", cmd_setting, "read or change one of orch's own switches (settings.json): get NAME | set NAME VALUE")
    sp.add_argument("action", choices=["get", "set"])
    sp.add_argument("name")
    sp.add_argument("value", nargs="?", default=None)
