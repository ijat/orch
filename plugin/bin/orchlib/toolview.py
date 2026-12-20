"""orch hook view: the PostToolUse hook that shortens two tool outputs (`updatedToolOutput`), on the early path.

Read (setting `outline_reads`): a whole-file Read (no offset, no limit) of a `.md` file under the tasks root with over
OUTLINE_MIN_LINES lines comes back as a table of contents: the preamble and one `L<start>-<end> <heading>` line per
`#`..`###` heading. A briefs/ file, a partial Read and anything that is not a plain text Read are left alone.
Bash (setting `compact_grep`): a command whose last pipeline stage is grep, egrep, fgrep, rg or git grep, with over
GREP_MIN_CHARS characters of stdout, comes back grouped by file (at most PER_FILE lines per file, GREP_SHOWN lines in
all, lines cut at LINE_CUT characters). `ORCH_RAW=1` anywhere in the command leaves the output alone. Claude Code passes a
hook only the start of a long stdout (persistedOutputSize > its length) and saves the whole: the header then says its
counts cover that start.

The hook fails open: any exception, or any doubt, prints nothing and exits 0, so the original output stands.
Imports before the decision: json, os, sys and settings.
"""
import json
import os
import re
import sys

OUTLINE_MIN_LINES = 150        # a whole-file Read at or under this is left alone
PREAMBLE_LINES = 20            # lines before the first heading that the outline keeps
CUT = 200                      # characters kept of a preamble line
MAX_HEADINGS = 120             # more headings than this: the first HEAD_KEEP and the last TAIL_KEEP
HEAD_KEEP = 20
TAIL_KEEP = 100

GREP_MIN_CHARS = 6000          # stdout at or under this is left alone
LINE_CUT = 200                 # characters kept of a grep line (its text part, when grouped)
GREP_SHOWN = 150               # lines shown in all
PER_FILE = 10                  # lines shown per file
OMITTED_NAMES = 40             # names listed after "more files not shown"
FILE_LIST_CHARS = 1000         # the file list line of a cut grep view
PARSE_FLOOR = 0.9              # share of lines that must carry a path to group
GREP_TOOLS = ("grep", "egrep", "fgrep", "rg")
# flags after which the output is not a list of matching lines (counts, file names, JSON, help, nothing), or is laid out
# so that the lines do not carry their file
DENY_LONG = ("--count", "--count-matches", "--files-with-matches", "--files-without-match", "--files", "--json",
             "--quiet", "--heading", "--null", "--null-data", "--name-only", "--open-files-in-pager", "--help",
             "--type-list", "--version", "--pretty")
# short letters, anywhere in a cluster such as `-rl`, per tool: count, list, quiet, and the null separators; rg's `-h` is
# its help (grep's and git grep's `-h` is no-filename, which stays); git grep's `-O` opens a pager.
DENY_SHORT = {"grep": "clLqZz", "rg": "clLqh", "git": "clLqOz"}
# rg's null separator `-0` and its `-p` (headings) are also common in values glued to a flag (`-A0`, `-m10`, `-tpy`): rg
# reads the rest of a cluster after a letter that takes a value as that value, so these count only before such a letter
# (`-n0` is `-n -0`; `-nA0` is `-n -A 0`).
RG_DENY_SWITCH = "0p"
RG_VALUE_SHORT = "ABCEMTdefgjmrt"     # rg 14.1.1 --help: the short flags that take a value
# flags that print context lines (`path-NUM-text`, `path-text`) beside the matches (a long one also by a prefix, as getopt
# takes it); in a short cluster A, B or C for every tool, a digit for grep and git grep (`-2` is -C 2), grep's y (ugrep's
# --any-line) and git grep's W (--function-context). A letter inside a value (`-eAB`) counts too: in doubt the output is
# taken to hold context lines, and known_paths keeps its checks for them.
CONTEXT_LONG = ("--context", "--after-context", "--before-context", "--passthru", "--passthrough", "--any-line",
                "--function-context")
CONTEXT_SHORT = {"grep": "ABCy0123456789", "rg": "ABC", "git": "ABCW0123456789"}

_HEADING = re.compile(r"^(#{1,3}) +(\S.*?)\s*$")
_FENCE = re.compile(r"^\s{0,3}(```|~~~)")


def _on(name):
    """Whether the on/off setting is on (the default), without a stderr warning for a malformed file."""
    from . import settings
    default, allowed = settings.SETTINGS[name]
    value = settings.load(warn=False).get(name)
    return (value if value in allowed else default) == "on"


def _cut(text, n=CUT):
    return text if len(text) <= n else text[:n - 1] + "\u2026"


def headings(lines):
    """[(level, start, text)] for the `#`..`###` headings outside fenced code blocks; start is 1-based."""
    found, fence = [], None
    for i, line in enumerate(lines, 1):
        m = _FENCE.match(line)
        if m:
            if fence is None:
                fence = m.group(1)
            elif m.group(1) == fence:
                fence = None
            continue
        if fence is None:
            h = _HEADING.match(line)
            if h:
                found.append((len(h.group(1)), i, h.group(2)))
    return found


def outline(lines, name):
    """The text that replaces a whole-file Read of `lines`, or None when the file has no heading."""
    total = len(lines)
    heads = headings(lines)
    if not heads:
        return None
    rows = []
    for k, (level, start, text) in enumerate(heads):
        end = total
        for later in heads[k + 1:]:
            if later[0] <= level:
                end = later[1] - 1
                break
        rows.append((start, end, "L%d-%d %s %s" % (start, end, "#" * level, _cut(text))))
    out = ["[orch view: outline of %s, %d lines; whole-file Reads of big orch task files show this table of contents "
           "(setting outline_reads). Read a part with offset/limit from the line numbers below; plan.md also has "
           "orch plan --section/--step. Read with offset 1 and limit %d for the whole file.]" % (name, total, total)]
    out.extend(_cut(line) for line in lines[:min(heads[0][1] - 1, PREAMBLE_LINES)])
    if heads[0][1] - 1 > PREAMBLE_LINES:
        out.append("\u2026 preamble L%d-%d not shown" % (PREAMBLE_LINES + 1, heads[0][1] - 1))
    if len(rows) > MAX_HEADINGS:
        hidden = rows[HEAD_KEEP:len(rows) - TAIL_KEEP]
        out.extend(r[2] for r in rows[:HEAD_KEEP])
        out.append("\u2026 %d headings (L%d-%d) not listed" % (len(hidden), hidden[0][0], hidden[-1][1]))
        out.extend(r[2] for r in rows[len(rows) - TAIL_KEEP:])
    else:
        out.extend(r[2] for r in rows)
    return "\n".join(out)


def _in_tasks(path):
    from .paths import orch_root
    real = os.path.realpath(path)
    root = os.path.realpath(orch_root())
    if not real.lower().endswith(".md") or not real.startswith(root + os.sep):
        return False
    return "briefs" not in real[len(root) + 1:].split(os.sep)[:-1]


def view_read(payload):
    """The hookSpecificOutput for a Read payload, or None."""
    tool_input, resp = payload.get("tool_input"), payload.get("tool_response")
    if not isinstance(tool_input, dict) or not isinstance(resp, dict):
        return None
    if "offset" in tool_input or "limit" in tool_input or resp.get("type") != "text":
        return None
    file = resp.get("file")
    if not isinstance(file, dict) or not isinstance(file.get("content"), str):
        return None
    total = file.get("totalLines")
    path = tool_input.get("file_path")
    if type(total) is not int or total <= OUTLINE_MIN_LINES or not isinstance(path, str):
        return None
    if file.get("truncatedByTokenCap") or file.get("startLine", 1) != 1:
        return None
    if not _on("outline_reads") or not _in_tasks(path):
        return None
    lines = file["content"].split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if abs(len(lines) - total) > 1:      # the content is not the whole file: leave it
        return None
    text = outline(lines, os.path.basename(path))
    if text is None:
        return None
    new_file = dict(file, content=text, numLines=text.count("\n") + 1)
    return {"hookSpecificOutput": {"hookEventName": "PostToolUse",
                                   "updatedToolOutput": dict(resp, file=new_file)}}


def _stdout_redirected(seg):
    """Whether the (quote-balanced) command text redirects stdout: an unquoted `>`, `>>`, `>|`, `&>` or `1>`.
    `2>` and the other descriptors above 1 are fine; `>&2` counts as a redirect (doubt)."""
    quote, i, n = None, 0, len(seg)
    while i < n:
        c = seg[i]
        if quote:
            if c == "\\" and quote == '"':
                i += 1
            elif c == quote:
                quote = None
        elif c == "\\":
            i += 1
        elif c in "'\"":
            quote = c
        elif c == ">":
            j = i
            while j > 0 and seg[j - 1].isdigit():
                j -= 1
            fd = seg[j:i]
            if j == 0 or seg[j - 1] in " \t":    # a word of digits alone is a descriptor: `2>`
                if not fd or fd == "1":
                    return True
            elif seg[j - 1] == "&" and j == i:
                return True
            else:
                return True        # `foo>out`: the word ends in `>`
        i += 1
    return False


def _denied_short(word, family):
    """Whether a short-flag word (`-rl`, `-n0`) holds a denied switch: a DENY_SHORT letter anywhere in it (a value glued
    to its flag may hold one too: no compaction, which is safe), or for rg a RG_DENY_SWITCH before its first letter
    that takes a value."""
    if any(ch in DENY_SHORT[family] for ch in word[1:]):
        return True
    if family == "rg":
        for ch in word[1:]:
            if ch in RG_DENY_SWITCH:
                return True
            if ch in RG_VALUE_SHORT:
                return False
    return False


def grep_command(cmd):
    """None unless the command's last pipeline stage is a plain grep-family search whose stdout is its matching lines;
    then (revs, context): the list of revision words that git grep puts in front of each path (`HEAD:path:12:text`),
    empty for the rest, and whether a flag asks for context lines (CONTEXT_LONG, CONTEXT_SHORT)."""
    if "ORCH_RAW=1" in cmd or "$(" in cmd or "`" in cmd or "<<" in cmd or cmd.rstrip().endswith("&"):
        return None
    import shlex
    from .gitrules import ASSIGN_RE, Unreadable, split_segments
    try:
        segs = split_segments(cmd)
        if any(spliced for _, spliced in segs):
            return None
        last = [text for text, _ in segs if text.strip()]
        if not last:
            return None
        last = last[-1]
        if _stdout_redirected(last):
            return None
        words = shlex.split(last)
    except (Unreadable, ValueError):
        return None
    k = 0
    while k < len(words) and ASSIGN_RE.match(words[k]):
        k += 1
    if k < len(words) and words[k] == "command":
        k += 1
    if k >= len(words):
        return None
    tool = os.path.basename(words[k])
    args = words[k + 1:]
    family = "grep" if tool in ("egrep", "fgrep") else tool
    if tool == "git":
        i = 0
        while i < len(args) and args[i] in ("-C", "-c", "--no-pager"):
            i += 1 if args[i] == "--no-pager" else 2
        if i >= len(args) or args[i] != "grep":
            return None
        args = args[i + 1:]
    elif tool not in GREP_TOOLS:
        return None
    revs, context = [], False
    for w in args:
        if w == "--":
            break
        if w.startswith("--"):
            name = w.split("=", 1)[0]
            if name in DENY_LONG:
                return None
            context = context or (len(name) > 2 and any(c.startswith(name) for c in CONTEXT_LONG))
        elif w.startswith("-") and len(w) > 1:
            if _denied_short(w, family):
                return None
            context = context or any(ch in CONTEXT_SHORT[family] for ch in w[1:])
        elif tool == "git" and "$" in w:
            return None           # a revision held in a variable: its prefix is not known
        elif tool == "git" and not re.search(r"\s", w):
            revs.append(w)        # the pattern, a revision or a path: only a line that starts with `<word>:` makes it a prefix
    return revs, context


_MATCH = re.compile(r"^((?:[A-Za-z]:[\\/])?.+?):(\d+):(.*)$", re.S)
_CONTEXT = re.compile(r"^(.+?)-(\d+)-(.*)$", re.S)
_COLON = re.compile(r"^((?:[A-Za-z]:[\\/])?[^\s:]+):(.*)$", re.S)
_NUM_ONLY = re.compile(r"^(\d+)([:-])(.*)$", re.S)


def _plausible(path):
    """A path holds no whitespace and no colon (past a drive letter), and is not digits only: that rules out a text
    holding `:5:` or `-5-`, and a line number read as a path (`3:10:01:01 ERROR`)."""
    return (not re.search(r"\s", path) and ":" not in re.sub(r"^[A-Za-z]:[\\/]", "", path)
            and not re.fullmatch(r"\d+", path))


def _single_file(body):
    """Whether the lines read as one file's `NUM:text` / `NUM-text` output: at least PARSE_FLOOR of the lines other
    than `--` start with a line number, and those numbers rise strictly, as grep prints one file. A dated file name
    (`2026-11-02-x.md:3:t`) repeats its leading number over its lines, so many files' output does not read as one."""
    lines = [line for line in body if line != "--"]
    nums = [int(m.group(1)) for m in map(_NUM_ONLY.match, lines) if m]
    return (bool(lines) and len(nums) / float(len(lines)) >= PARSE_FLOOR
            and all(a < b for a, b in zip(nums, nums[1:])))


_DRIVE = re.compile(r"^[A-Za-z]:[\\/]")
_PATH_END = re.compile(r":|-(?=\d+-)")      # where a known path may end: `path:`, `path:NUM:` or `path-NUM-`
_DASH_NUM = re.compile(r"-(?=\d+-)")
_DIGITS = re.compile(r"\d+")
_LINE_NUM = re.compile(r"[1-9]\d*:")       # a line number after `path:` (grep counts from 1, with no leading zero)
_NUM_COLON = re.compile(r"(\d+):")
_NUM_DASH = re.compile(r"(\d+)-")


def _first_colon_path(line):
    """The text before a line's first colon (past a drive letter) when it is a plausible path, else None. A path holds
    no colon, so on a `path:NUM:text` or `path:text` line this is the path, whatever the name or the text holds."""
    i = line.find(":", 2 if _DRIVE.match(line) else 0)
    if i <= 0:
        return None
    path = line[:i]
    return path if _plausible(path) else None


def _line_of(line, stem, n):
    """Whether `line` is line n of the file `stem`: `stem:n:` (a match) or `stem-n-` (a context line)."""
    return n > 0 and (line.startswith("%s:%d:" % (stem, n)) or line.startswith("%s-%d-" % (stem, n)))


def _numbered_line_of(line, path):
    """Whether `line` is a numbered line of the file `path`: `path:NUM:` or `path-NUM-`."""
    if not line.startswith(path) or len(line) <= len(path) or line[len(path)] not in ":-":
        return False
    m = _DIGITS.match(line, len(path) + 1)
    return m is not None and line[m.end():m.end() + 1] == line[len(path)]


def _in_group(body, i, path, stem, n, cut, memo):
    """Whether body[i], a line that names `path` and also reads as line n of `stem` (path is `stem-n-…`), lies in a
    context group of stem: the run of adjacent lines of stem around it whose numbers rise by one holds a match line
    `stem:m:` (grep and rg print a context line in one run with its match line), or, when the output was cut (`cut`),
    runs into the cut: its match line may be past it. The cut line is the last one and may end anywhere, so a run also
    reaches the cut when that line could start as its next. A neighbour that is a numbered line of `path` itself says
    no: the line is in path's own run. `memo` holds the answer for every line of a run already walked, so each line is
    walked once per stem."""
    if any(0 <= j < len(body) and _numbered_line_of(body[j], path) for j in (i - 1, i + 1)):
        return False
    if (stem, i) not in memo:
        lo = hi = i
        while lo > 0 and _line_of(body[lo - 1], stem, n - (i - lo) - 1):
            lo -= 1
        while hi + 1 < len(body) and _line_of(body[hi + 1], stem, n + (hi + 1 - i)):
            hi += 1
        found = any(body[j].startswith("%s:%d:" % (stem, n + j - i)) for j in range(lo, hi + 1))
        if cut and not found:
            after = n + hi + 1 - i
            found = hi == len(body) - 1 or (hi == len(body) - 2 and any(
                start.startswith(body[-1]) for start in ("%s:%d:" % (stem, after), "%s-%d-" % (stem, after))))
        for j in range(lo, hi + 1):
            memo[(stem, j)] = found
    return memo[(stem, i)]


def known_paths(body, prefixes=(), cut=False, context=True):
    """The paths that the lines name: the first-colon path of every line (behind a git grep revision from `prefixes`,
    kept in the path). grep and rg print every file that has context lines on at least one match line, so a context
    line's path is among these. A context line whose text holds a colon (`a.md-7-x:5:y`) names a false one, `a.md-7-x`:
    another named path, `-N-` and more. Without context lines (`context` False) every named path is a file. Otherwise,
    when that other path's lines carry numbers (`a.md:5:`), it is dropped only when every line that names it lies in a
    context group of that path as its line N (`_in_group`): a real file `a-1-b.py` beside a file `a` is kept, as its
    lines all read as line 1 of `a`, so they sit beside each other, not in a run of rising numbers that holds a match
    line of `a`; a number with a leading zero is no line number. When its lines carry no numbers (`rg` off a terminal),
    `-N-` is text (`app.log-2026-12-01T10:00:02Z load`), the false path has no group to show, and it is dropped."""
    names = {}
    for i, line in enumerate(body):
        path = None
        for prefix in prefixes:
            if line.startswith(prefix + ":"):
                rest = _first_colon_path(line[len(prefix) + 1:])
                if rest:
                    path = prefix + ":" + rest
                    break
        path = path or _first_colon_path(line)
        if path:
            names.setdefault(path, []).append(i)
    if not context:
        return set(names)
    memo, numbered = {}, {}

    def false(path, rows):
        for m in _DASH_NUM.finditer(path):
            stem, num = path[:m.start()], _DIGITS.match(path, m.end()).group()
            if stem not in names:
                continue
            if stem not in numbered:    # the cut line may end before its number
                numbered[stem] = all(_LINE_NUM.match(body[i], len(stem) + 1) for i in names[stem]
                                     if not (cut and i == len(body) - 1))
            if not numbered[stem]:
                return True
            if num[0] != "0" and all(_in_group(body, i, path, stem, int(num), cut, memo) for i in rows):
                return True
        return False

    return {path for path, rows in names.items() if not false(path, rows)}


def _known_reading(line, known, longest):
    """(path, num, sep, text) for the longest known path that the line starts with, followed by `:NUM:`, `:` or `-NUM-`;
    None when no known path fits."""
    ends = []
    for m in _PATH_END.finditer(line):
        if m.start() > longest:
            break
        ends.append(m.start())
    for i in reversed(ends):
        path = line[:i]
        if path not in known:
            continue
        if line[i] == "-":
            m = _NUM_DASH.match(line, i + 1)
            return (path, int(m.group(1)), "-", line[m.end():])
        m = _NUM_COLON.match(line, i + 1)
        if m:
            return (path, int(m.group(1)), ":", line[m.end():])
        return (path, None, ":", line[i + 1:])
    return None


def parse_line(line, last, prefixes=(), known=frozenset(), longest=None):
    """(path, num, sep, text) for a grep output line, ("--",) for a separator, None for a line that carries no path.
    path is None for `NUM:text` (one file, no name); num is None for `path:text`; sep is ":" or "-" (context).
    A line that starts with one of `prefixes` + ":" (git grep's revision) is read after it and keeps it in its path.
    `known` (known_paths) decides first, longest path first: a `-` or `:` inside a name (`2026-11-02-x.md-7-t`,
    `src/v2-1-x.py`) cannot end it there. A `-NUM-` split is only trusted for a known path; the other readings below are
    for lines that no known path fits (a path with whitespace, `NUM:text`)."""
    if line == "--":
        return ("--",)
    if known:
        p = _known_reading(line, known, max(len(k) for k in known) if longest is None else longest)
        if p:
            return p
    if last and line.startswith(last) and len(line) > len(last):
        rest = line[len(last):]
        if rest[0] in ":-":
            m = re.match(r"^(\d+)" + re.escape(rest[0]) + r"(.*)$", rest[1:], re.S)
            if m:
                return (last, int(m.group(1)), rest[0], m.group(2))
    for prefix in prefixes:
        if line.startswith(prefix + ":") and len(line) > len(prefix) + 1:
            p = parse_line(line[len(prefix) + 1:], None, ())
            if p and len(p) == 4 and p[0] is not None:
                return (prefix + ":" + p[0],) + p[1:]
    # A numbered reading with a plausible path first (`2026-11-02-x.md:3:t` is a file); then `NUM:text` (one file, no
    # name: `5:foo:12:bar`); then `path:text`; with no plausible reading at all, the earliest path end. A plausible
    # `path-NUM-text` whose path no match line named is a guess (`./2026-11-02-x.md-7-t` read as `./2026`): no reading.
    found = []
    for rx, sep in ((_MATCH, ":"), (_CONTEXT, "-")):
        m = rx.match(line)
        if m and _plausible(m.group(1)):
            if sep == "-":
                continue
            return (m.group(1), int(m.group(2)), sep, m.group(3))
        if m:
            found.append((len(m.group(1)), (m.group(1), int(m.group(2)), sep, m.group(3))))
    m = _NUM_ONLY.match(line)
    if m:
        return (None, int(m.group(1)), m.group(2), m.group(3))
    m = _COLON.match(line)
    if m:
        found.append((len(m.group(1)), (m.group(1), None, ":", m.group(2))))
        if _plausible(m.group(1)):
            return found[-1][1]
    if not found:
        return None
    return min(found, key=lambda f: f[0])[1]


def _cut_text(text, n=LINE_CUT):
    return text if len(text) <= n else "%s\u2026[+%d chars]" % (text[:n], len(text) - n)


def _kb(size):
    return "%.1fKB" % (size / 1024.0)       # as Claude Code writes sizes in its own notice


def _file_list(entries):
    """One line naming the files of a cut grep output with their line counts (`+`: may go on past the cut), at most
    FILE_LIST_CHARS characters; shortened, it ends `\u2026 and N more files`."""
    parts = ["%s (%d%s)" % e for e in entries]
    line = "files: " + ", ".join(parts)
    if len(line) <= FILE_LIST_CHARS:
        return line
    kept = []
    for part in parts:
        rest = len(parts) - len(kept) - 1
        if len("files: " + ", ".join(kept + [part]) + ", \u2026 and %d more files" % rest) > FILE_LIST_CHARS:
            break
        kept.append(part)
    return "files: " + "".join(k + ", " for k in kept) + "\u2026 and %d more files" % (len(parts) - len(kept))


def compact_grep(stdout, prefixes=(), cut=None, context=True):
    """The shortened text for a grep's stdout, or None when it is not shorter. `cut`: the size in bytes of the whole
    output when Claude Code passed only its start (persistedOutputSize). It then shows the view inside its own notice,
    which names the file holding the whole output, so the header says that the counts cover the start only and points
    there without repeating the path; the last line, which may end early, is neither counted nor shown (known_paths still
    reads it), and the count of its file is marked `+`. `context`: the output may hold context lines (False: the command
    asks for none)."""
    lines = stdout.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    lines = [line.rstrip("\r") for line in lines]
    tail = lines.pop() if cut and lines and not stdout.endswith("\n") else None
    body = [line for line in lines if line.strip()]
    if not body:
        return None
    parsed, last = [], None
    single = _single_file(body)    # one file's output stays ungrouped whatever its text looks like
    known = set() if single else known_paths(body + [tail] if tail and tail.strip() else body, prefixes, bool(cut), context)
    longest = max((len(k) for k in known), default=0)
    for line in body:
        p = None if single else parse_line(line, last, prefixes, known, longest)
        parsed.append(p)
        if p and len(p) == 4 and p[0] is not None:
            last = p[0]
    with_path = sum(1 for p in parsed if p and (len(p) == 1 or p[0] is not None))
    chars = len(stdout)
    if cut:
        part = ("Claude Code passed it only the first %s%s, so these counts cover that part: "
                % (_kb(len(stdout.encode("utf-8", "replace"))), " of %s" % _kb(cut) if type(cut) is int else ""))
        original = ("whole output: the file saved above (Read it with offset/limit); better, narrow the command first "
                    "(a path, a tighter pattern)")
    else:
        original = ("to see more: narrow the command first (a path, a tighter pattern); when every line is needed, run "
                    "the same command with ORCH_RAW=1 in front")
    if with_path / float(len(body)) >= PARSE_FLOOR:
        groups, order, open_file = {}, [], None
        for line, p in zip(body, parsed):
            if p and p[0] == "--" and len(p) == 1:
                continue
            if p is None or p[0] is None:    # a line with no path: it belongs to the file before it
                p = (order[-1] if order else "(no path)", None, None, line)
            if p[0] not in groups:
                groups[p[0]] = []
                order.append(p[0])
            groups[p[0]].append(p)
            open_file = p[0]
        more = lambda path: "+" if cut and path == open_file else ""    # its lines may go on past the cut
        total = sum(len(g) for g in groups.values())
        out, shown, k = [], 0, 0
        while k < len(order) and shown < GREP_SHOWN:
            path = order[k]
            rows = groups[path][:min(PER_FILE, GREP_SHOWN - shown)]
            out.append("%s (%d%s lines)" % (path, len(groups[path]), more(path)))
            for _, num, sep, text in rows:
                out.append("  %s%s" % ("" if num is None else "%d%s" % (num, sep), _cut_text(text)))
            shown += len(rows)
            k += 1
        rest = order[k:]
        if rest:
            names = ", ".join("%s (%d%s)" % (r, len(groups[r]), more(r)) for r in rest[:OMITTED_NAMES])
            out.append("\u2026 %d more files not shown: %s" % (len(rest), names))
            if len(rest) > OMITTED_NAMES:
                out.append("\u2026 and %d more files" % (len(rest) - OMITTED_NAMES))
        if cut:
            head = ("[orch view: grep output compacted by the orch plugin; %s%d lines in %d files; the preview below may "
                    "hold only the first rows (at most %d per file, %d in all), and a count marked + may go on past the "
                    "cut; lines cut at %d characters; %s (setting compact_grep)]"
                    % (part, total, len(order), PER_FILE, GREP_SHOWN, LINE_CUT, original))
            out.insert(0, _file_list([(path, len(groups[path]), more(path)) for path in order]))
        else:
            head = ("[orch view: grep output compacted by the orch plugin; %d lines in %d files (%d characters) \u2192 %d "
                    "shown; lines cut at %d characters, at most %d per file; %s (setting compact_grep)]"
                    % (total, len(order), chars, shown, LINE_CUT, PER_FILE, original))
    else:
        out = [_cut_text(line) for line in lines[:GREP_SHOWN]]
        shown = len(out)
        if len(lines) > shown:
            out.append("\u2026 %d more lines not shown" % (len(lines) - shown))
        if cut:
            head = ("[orch view: grep output compacted by the orch plugin; %s%d lines; the preview below may hold only the "
                    "first %d rows; lines cut at %d characters; %s (setting compact_grep)]"
                    % (part, len(lines), GREP_SHOWN, LINE_CUT, original))
        else:
            head = ("[orch view: grep output compacted by the orch plugin; %d lines (%d characters) \u2192 %d shown; "
                    "lines cut at %d characters; %s (setting compact_grep)]" % (len(lines), chars, shown, LINE_CUT, original))
    text = "\n".join([head] + out) + "\n"
    return text if len(text) < len(stdout) else None


def view_bash(payload):
    """The hookSpecificOutput for a Bash payload, or None."""
    tool_input, resp = payload.get("tool_input"), payload.get("tool_response")
    if not isinstance(tool_input, dict) or not isinstance(resp, dict) or resp.get("isImage") is True:
        return None
    stdout, cmd = resp.get("stdout"), tool_input.get("command")
    if not isinstance(stdout, str) or len(stdout) <= GREP_MIN_CHARS or not isinstance(cmd, str):
        return None
    if "ORCH_RAW=1" in cmd or not _on("compact_grep"):
        return None
    found = grep_command(cmd)
    if found is None:
        return None
    prefixes, context = found
    size = resp.get("persistedOutputSize")    # a long output comes cut to its start (30,000 bytes by default)
    text = compact_grep(stdout, prefixes, size if type(size) is int and size > len(stdout) else None, context)
    if text is None:
        return None
    return {"hookSpecificOutput": {"hookEventName": "PostToolUse",
                                   "updatedToolOutput": dict(resp, stdout=text)}}


def run(stdin=None, stdout=None):
    """The hook: always returns 0."""
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    try:
        payload = json.loads(stdin.read())
        tool = payload.get("tool_name")
        out = view_read(payload) if tool == "Read" else view_bash(payload) if tool == "Bash" else None
        if out is not None:
            stdout.write(json.dumps(out) + "\n")
            stdout.flush()
    except BaseException:  # fail open
        pass
    return 0
