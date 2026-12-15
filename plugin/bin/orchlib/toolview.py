"""orch hook view: the PostToolUse hook that shortens two tool outputs (`updatedToolOutput`), on the early path.

Read (setting `outline_reads`): a whole-file Read (no offset, no limit) of a `.md` file under the tasks root with over
OUTLINE_MIN_LINES lines comes back as a table of contents: the preamble and one `L<start>-<end> <heading>` line per
`#`..`###` heading. A briefs/ file, a partial Read and anything that is not a plain text Read are left alone.
Bash (setting `compact_grep`): a command whose last pipeline stage is grep, egrep, fgrep, rg or git grep, with over
GREP_MIN_CHARS characters of stdout, comes back grouped by file (at most PER_FILE lines per file, GREP_SHOWN lines in
all, lines cut at LINE_CUT characters). `ORCH_RAW=1` anywhere in the command leaves the output alone.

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
PARSE_FLOOR = 0.9              # share of lines that must carry a path to group
GREP_TOOLS = ("grep", "egrep", "fgrep", "rg")
# flags after which the output is not a list of matching lines (counts, file names, JSON, nothing), or is laid out so
# that the lines do not carry their file
DENY_LONG = ("--count", "--count-matches", "--files-with-matches", "--files-without-match", "--files", "--json",
             "--quiet", "--heading", "--null", "--null-data")
DENY_SHORT = "clLq"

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


def is_grep_command(cmd):
    """Whether the command's last pipeline stage is a plain grep-family search whose stdout is its matching lines."""
    if "ORCH_RAW=1" in cmd or "$(" in cmd or "`" in cmd or "<<" in cmd or cmd.rstrip().endswith("&"):
        return False
    import shlex
    from .gitrules import ASSIGN_RE, Unreadable, split_segments
    try:
        segs = split_segments(cmd)
        if any(spliced for _, spliced in segs):
            return False
        last = [text for text, _ in segs if text.strip()]
        if not last:
            return False
        last = last[-1]
        if _stdout_redirected(last):
            return False
        words = shlex.split(last)
    except (Unreadable, ValueError):
        return False
    k = 0
    while k < len(words) and ASSIGN_RE.match(words[k]):
        k += 1
    if k < len(words) and words[k] == "command":
        k += 1
    if k >= len(words):
        return False
    tool = os.path.basename(words[k])
    args = words[k + 1:]
    if tool == "git":
        i = 0
        while i < len(args) and args[i] in ("-C", "-c", "--no-pager"):
            i += 1 if args[i] == "--no-pager" else 2
        if i >= len(args) or args[i] != "grep":
            return False
        args = args[i + 1:]
    elif tool not in GREP_TOOLS:
        return False
    for w in args:
        if w == "--":
            break
        if w.startswith("--"):
            if w.split("=", 1)[0] in DENY_LONG:
                return False
        elif w.startswith("-") and len(w) > 1 and any(ch in DENY_SHORT for ch in w[1:]):
            return False
    return True


_MATCH = re.compile(r"^((?:[A-Za-z]:[\\/])?.+?):(\d+):(.*)$", re.S)
_CONTEXT = re.compile(r"^(.+?)-(\d+)-(.*)$", re.S)
_COLON = re.compile(r"^((?:[A-Za-z]:[\\/])?[^\s:]+):(.*)$", re.S)
_NUM_ONLY = re.compile(r"^(\d+)([:-])(.*)$", re.S)


def parse_line(line, last):
    """(path, num, sep, text) for a grep output line, ("--",) for a separator, None for a line that carries no path.
    path is None for `NUM:text` (one file, no name); num is None for `path:text`; sep is ":" or "-" (context)."""
    if line == "--":
        return ("--",)
    if last and line.startswith(last) and len(line) > len(last):
        rest = line[len(last):]
        if rest[0] in ":-":
            m = re.match(r"^(\d+)" + re.escape(rest[0]) + r"(.*)$", rest[1:], re.S)
            if m:
                return (last, int(m.group(1)), rest[0], m.group(2))
    m = _NUM_ONLY.match(line)
    if m:
        return (None, int(m.group(1)), m.group(2), m.group(3))
    found = []
    for rx, sep, numbered in ((_MATCH, ":", True), (_CONTEXT, "-", True), (_COLON, ":", False)):
        m = rx.match(line)
        if m:
            found.append((len(m.group(1)), (m.group(1), int(m.group(2)) if numbered else None, sep,
                                            m.group(3) if numbered else m.group(2))))
    if not found:
        return None
    # A path holds no whitespace and no colon (past a drive letter): that rules out a text that holds `:5:` or `-5-`.
    # Among the plausible readings the first of the order above wins (`a-b-2-c.py:5:t` is a match line); with none
    # plausible, the earliest path end.
    for _, reading in found:
        if not re.search(r"\s", reading[0]) and ":" not in re.sub(r"^[A-Za-z]:[\\/]", "", reading[0]):
            return reading
    return min(found, key=lambda f: f[0])[1]


def _cut_text(text, n=LINE_CUT):
    return text if len(text) <= n else "%s\u2026[+%d chars]" % (text[:n], len(text) - n)


def compact_grep(stdout):
    """The shortened text for a grep's stdout, or None when it is not shorter."""
    lines = stdout.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    lines = [line.rstrip("\r") for line in lines]
    body = [line for line in lines if line.strip()]
    if not body:
        return None
    parsed, last = [], None
    for line in body:
        p = parse_line(line, last)
        parsed.append(p)
        if p and len(p) == 4 and p[0] is not None:
            last = p[0]
    with_path = sum(1 for p in parsed if p and (len(p) == 1 or p[0] is not None))
    chars = len(stdout)
    if with_path / float(len(body)) >= PARSE_FLOOR:
        groups, order = {}, []
        for line, p in zip(body, parsed):
            if p and p[0] == "--" and len(p) == 1:
                continue
            if p is None or p[0] is None:    # a line with no path: it belongs to the file before it
                p = (order[-1] if order else "(no path)", None, None, line)
            if p[0] not in groups:
                groups[p[0]] = []
                order.append(p[0])
            groups[p[0]].append(p)
        total = sum(len(g) for g in groups.values())
        out, shown, k = [], 0, 0
        while k < len(order) and shown < GREP_SHOWN:
            path = order[k]
            rows = groups[path][:min(PER_FILE, GREP_SHOWN - shown)]
            out.append("%s (%d lines)" % (path, len(groups[path])))
            for _, num, sep, text in rows:
                out.append("  %s%s" % ("" if num is None else "%d%s" % (num, sep), _cut_text(text)))
            shown += len(rows)
            k += 1
        rest = order[k:]
        if rest:
            names = ", ".join("%s (%d)" % (r, len(groups[r])) for r in rest[:OMITTED_NAMES])
            out.append("\u2026 %d more files not shown: %s" % (len(rest), names))
            if len(rest) > OMITTED_NAMES:
                out.append("\u2026 and %d more files" % (len(rest) - OMITTED_NAMES))
        head = ("[orch view: grep output compacted by the orch plugin; %d lines in %d files (%d characters) \u2192 %d shown; "
                "lines cut at %d characters, at most %d per file; original: run the same command with ORCH_RAW=1 in front, "
                "or narrow it (setting compact_grep)]" % (total, len(order), chars, shown, LINE_CUT, PER_FILE))
    else:
        out = [_cut_text(line) for line in lines[:GREP_SHOWN]]
        shown = len(out)
        if len(lines) > shown:
            out.append("\u2026 %d more lines not shown" % (len(lines) - shown))
        head = ("[orch view: grep output compacted by the orch plugin; %d lines (%d characters) \u2192 %d shown; "
                "lines cut at %d characters; original: run the same command with ORCH_RAW=1 in front, "
                "or narrow it (setting compact_grep)]" % (len(lines), chars, shown, LINE_CUT))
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
    if "ORCH_RAW=1" in cmd or not _on("compact_grep") or not is_grep_command(cmd):
        return None
    text = compact_grep(stdout)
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
