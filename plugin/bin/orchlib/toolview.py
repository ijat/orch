"""orch hook view: the PostToolUse hook that shortens two tool outputs (`updatedToolOutput`), on the early path.

Read (setting `outline_reads`): a whole-file Read (no offset, no limit) of a `.md` file under the tasks root with over
OUTLINE_MIN_LINES lines comes back as a table of contents: the preamble and one `L<start>-<end> <heading>` line per
`#`..`###` heading. A briefs/ file, a partial Read and anything that is not a plain text Read are left alone.
Bash (setting `compact_grep`): see the grep half below (a stub until it is written).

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


def view_bash(payload):
    """The grep half (step 2). Nothing yet."""
    return None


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
