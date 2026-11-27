"""The terminal driver for project agents: Luneterm's control protocol 1, as amended (roadmap contract C3).

driver(env) gives a Luneterm, or an Unavailable that says why there is none; `available` tells them apart. A Luneterm
runs `$LUNETERM_BIN ctl …` with an argument list and a timeout. Each method returns the parsed result or raises a
TerminalError; what the CLI prints is untrusted input, and nothing it gets wrong ever becomes a value.

    status()                          {"protocol", "version", "instance", "control": "on"|"off"}
    tab_list()                        [Tab, …] in strip order
    tab_new(cwd, group, title, argv)  the new tab's id (group and title may be None)
    tab_close(tab_id, any_origin)     tab_focus(tab_id)    tab_group(tab_id, name)    tab_ungroup(tab_id)

Names go out as given: a caller makes a new one with clean_name, and passes one read from tab_list back unchanged
(Luneterm compares names exactly).
"""
import collections
import os
import re
import stat
import subprocess
import unicodedata

from .pa_store import BIDI_CONTROLS, clean_text, strict_json
from .paths import OrchError

INSTANCE_RE = re.compile(r"[A-Za-z0-9_-]{8,64}")
TIMEOUT = 5
MAX_STDOUT = 1 << 20
MAX_PROGRAM_WORDS = 256           # after `--`, the program word included
MAX_PROGRAM_BYTES = 64 * 1024     # the UTF-8 bytes of those words together
GROUP_CAP = 64
TITLE_CAP = 128
REASON_LIMIT = 300
EXIT_KINDS = {1: "failed", 2: "usage", 3: "control-off", 4: "no-instance", 5: "no-tab", 6: "refused"}

# `known` is False for an entry with a bad shape or a shared id: it counts as a tab and is never acted on. Only its id
# (None when that is unusable) is kept.
Tab = collections.namedtuple("Tab", "id known origin group title cwd active pid input_idle_ms")


class TerminalError(OrchError):
    """A call that gave no result. `kind` is one of EXIT_KINDS' names, or "exit" (any other code), "timeout",
    "bad-output", "not-run", or "invalid" (refused before the call); `reason` is one printable line."""

    def __init__(self, kind, command, reason):
        OrchError.__init__(self, "ctl %s: %s (%s)" % (command, reason, kind), 2)
        self.kind = kind
        self.reason = reason


class Unavailable(object):
    available = False

    def __init__(self, reason):
        self.reason = reason


def driver(env):
    """The terminal named by LUNETERM_BIN and LUNETERM_INSTANCE in `env` (no PATH search), else Unavailable."""
    path, instance = env.get("LUNETERM_BIN"), env.get("LUNETERM_INSTANCE")
    if not path:
        return Unavailable("LUNETERM_BIN is not set")
    if not os.path.isabs(path):
        return Unavailable("LUNETERM_BIN is not an absolute path")
    try:
        mode = os.stat(path).st_mode
    except (OSError, ValueError):
        return Unavailable("LUNETERM_BIN names no file")
    if not stat.S_ISREG(mode) or not os.access(path, os.X_OK):
        return Unavailable("LUNETERM_BIN is not an executable file")
    if not instance:
        return Unavailable("LUNETERM_INSTANCE is not set")
    if not INSTANCE_RE.fullmatch(instance):
        return Unavailable("LUNETERM_INSTANCE is not an instance token")
    return Luneterm(path, instance, env)


def clean_name(text, cap):
    """`text` as a group name (cap GROUP_CAP) or tab title (TITLE_CAP) Luneterm accepts: control characters, line
    separators, bidi controls and lone surrogates become spaces, runs of space one space, trimmed, at most `cap`
    characters. OrchError when nothing is left."""
    spaced = "".join(" " if ord(c) in BIDI_CONTROLS or unicodedata.category(c) in ("Cc", "Zl", "Zp", "Cs") else c
                     for c in text)
    name = " ".join(spaced.split())[:cap].rstrip()
    if not name:
        raise OrchError("a tab title or group name is empty once cleaned", 2)
    return name


def _is_id(value):
    return type(value) is int and 0 <= value < 2 ** 64


def _text_or_none(value):
    return value is None or isinstance(value, str)


def _int_or_none(value):
    return value is None or type(value) is int


TAB_SHAPE = (("origin", lambda v: v in ("user", "control")), ("group", _text_or_none),
             ("title", lambda v: isinstance(v, str)), ("cwd", _text_or_none),
             ("active", lambda v: type(v) is bool), ("pid", _int_or_none), ("input_idle_ms", _int_or_none))


def _unknown(tab_id):
    return Tab(tab_id, False, None, None, None, None, None, None, None)


def _tab(entry):
    if not isinstance(entry, dict) or not _is_id(entry.get("id")):
        return _unknown(None)
    if not all(key in entry and fits(entry[key]) for key, fits in TAB_SHAPE):
        return _unknown(entry["id"])
    return Tab(entry["id"], True, *[entry[key] for key, _ in TAB_SHAPE])


def _first_line(data):
    lines = data.decode("utf-8", "replace").splitlines()
    return clean_text(lines[0], REASON_LIMIT) if lines else ""


class Luneterm(object):
    available = True
    kind = "luneterm"

    def __init__(self, path, instance, env=None):
        self.path = path
        self.instance = instance
        self.env = env    # the caller's environment; None: this process's

    def _call(self, words):
        """The JSON object `ctl <words>` prints on success."""
        command = " ".join(words[:2])
        argv = [self.path, "ctl"] + words
        if any(not isinstance(w, str) or "\0" in w for w in argv):
            raise TerminalError("invalid", command, "an argument is not a string without NUL")
        env = dict(os.environ if self.env is None else self.env, LUNETERM_INSTANCE=self.instance)
        try:
            res = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=TIMEOUT, env=env)
        except subprocess.TimeoutExpired:
            raise TerminalError("timeout", command, "no answer within %d s" % TIMEOUT)
        except (OSError, ValueError) as exc:
            raise TerminalError("not-run", command, clean_text(str(exc), REASON_LIMIT))
        if res.returncode != 0:
            raise TerminalError(EXIT_KINDS.get(res.returncode, "exit"), command,
                                _first_line(res.stderr) or "exit %d" % res.returncode)
        if len(res.stdout) > MAX_STDOUT:
            raise TerminalError("bad-output", command, "more than %d bytes of output" % MAX_STDOUT)
        try:
            out = strict_json(res.stdout)    # strict UTF-8, one value, no duplicate key
        except (ValueError, RecursionError):
            out = None
        if not isinstance(out, dict):
            raise TerminalError("bad-output", command, "the output is not one JSON object")
        return out

    def _check_instance(self, out, command):
        # self.instance matches INSTANCE_RE (driver), so equality covers the shape.
        if out.get("instance") != self.instance:
            raise TerminalError("bad-output", command, "the answer is not from this instance")

    def _answer(self, words, key, asked=None):
        """The id under `key` in the answer: a JSON integer, and `asked` when one was."""
        out = self._call(words)
        value = out.get(key)
        if not _is_id(value) or (asked is not None and value != asked):
            raise TerminalError("bad-output", " ".join(words[:2]), "no usable %r in the answer" % key)
        return value

    def _id_word(self, tab_id, command):
        if not _is_id(tab_id):
            raise TerminalError("invalid", command, "not a tab id")
        return "%d" % tab_id

    def status(self):
        out = self._call(["status"])
        self._check_instance(out, "status")
        if type(out.get("protocol")) is not int or out.get("control") not in ("on", "off"):
            raise TerminalError("bad-output", "status", "no usable protocol and control in the answer")
        version = out.get("version")
        return {"protocol": out["protocol"], "version": version if isinstance(version, str) else "",
                "instance": out["instance"], "control": out["control"]}

    def tab_list(self):
        out = self._call(["tab", "list"])
        self._check_instance(out, "tab list")
        if not isinstance(out.get("tabs"), list):
            raise TerminalError("bad-output", "tab list", "no list of tabs in the answer")
        tabs = [_tab(entry) for entry in out["tabs"]]
        count = collections.Counter(t.id for t in tabs if t.id is not None)
        return [_unknown(t.id) if count[t.id] > 1 else t for t in tabs]

    def tab_new(self, cwd, group, title, argv):
        """A background tab running `argv`, whose first word is an executable's absolute path (never a batch file)."""
        argv = list(argv)
        self._check_program(argv)
        words = ["tab", "new", "--cwd", cwd]
        if group is not None:
            words += ["--group", group]
        if title is not None:
            words += ["--title", title]
        return self._answer(words + ["--"] + argv, "id")

    @staticmethod
    def _check_program(argv):
        try:
            size = sum(len(word.encode("utf-8")) for word in argv)
        except (AttributeError, UnicodeError):
            raise TerminalError("invalid", "tab new", "an argument is not text")
        if not argv or len(argv) > MAX_PROGRAM_WORDS or size > MAX_PROGRAM_BYTES:
            raise TerminalError("invalid", "tab new", "the program needs 1 to %d words of at most %d bytes together"
                                % (MAX_PROGRAM_WORDS, MAX_PROGRAM_BYTES))
        if not os.path.isabs(argv[0]) or argv[0].rstrip(". ").lower().endswith((".bat", ".cmd")):
            raise TerminalError("invalid", "tab new", "the program must be an absolute path and no batch file")

    def tab_close(self, tab_id, any_origin=False):
        words = ["tab", "close", self._id_word(tab_id, "tab close")]
        if any_origin is True:
            words.append("--any-origin")
        return self._answer(words, "closed", tab_id)

    def tab_focus(self, tab_id):
        return self._answer(["tab", "focus", self._id_word(tab_id, "tab focus")], "focused", tab_id)

    def tab_group(self, tab_id, name):
        return self._answer(["tab", "group", self._id_word(tab_id, "tab group"), name], "id", tab_id)

    def tab_ungroup(self, tab_id):
        return self._answer(["tab", "ungroup", self._id_word(tab_id, "tab ungroup")], "id", tab_id)
